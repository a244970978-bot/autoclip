"""Retime only strongly matched existing captions using the *finished cut's* local audio."""
import hashlib
import json
import math
from pathlib import Path
import re
from subprocess import SubprocessError

from backend.core.project_cancellation import JobStopped, ProjectDeleted
from backend.services.candidate_receipts import receipt_file
from backend.services.local_captions import atomic, CaptionError
from backend.services.local_caption_relisten import norm
from backend.services.studio.audio import scene_duration
from backend.services.studio.models import Scene

VERSION = 'cut_audio_v1'


def signature(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def cut_spec(scenes):
    return [[s['id'], float(s['start']), float(s['end']), float(s.get('tempo', 1))] for s in scenes]


def offsets(spec):
    clock = [0]
    for name, start, end, tempo in spec:
        scene = Scene(id=name, start=start, end=end, tempo=tempo)
        clock.append(clock[-1] + round(30 * scene_duration(scene)))
    return [f / 30 for f in clock]


def decode(video, spec, run):
    """Produce PCM only in memory; each cut has the same tempo and padded frame duration as Studio."""
    from backend.services.local_captions import digest
    from backend.utils.ffmpeg_utils import get_ffmpeg_path
    from faster_whisper import WhisperModel
    import numpy as np
    base = Path(__file__).resolve().parents[2]
    model = base / '.local/downloads/whisper'
    pins = json.loads((base / 'backend/assets/local_captions/runtime-pins.json').read_text())['whisper_files']
    if not pins or not all((model / f).is_file() and digest(model / f) == h for f,h in pins.items()):
        raise CaptionError('model_changed')
    clock = offsets(spec)
    if clock[-1] > 160:
        return None
    cuts = []
    for n, (name, a, b, tempo) in enumerate(spec):
        count = round(clock[n+1]*16000)-round(clock[n]*16000)
        pcm = run([get_ffmpeg_path(), '-nostdin','-v','error','-protocol_whitelist','file,pipe',
                   '-ss',str(a),'-i',str(video),'-map','0:a:0','-af',
                   f'atrim=duration={b-a:.8f},asetpts=PTS-STARTPTS,atempo={tempo},apad',
                   '-t',str(count/16000),'-ac','1','-ar','16000','-f','f32le','pipe:1'],
                  check=True,capture_output=True,timeout=50)
        buf=np.frombuffer(pcm.stdout,'<f4')[:count]
        if count-len(buf)>2: return None
        cuts.append(np.pad(buf,(0,count-len(buf))))
    wave=np.concatenate(cuts)
    asr=WhisperModel(str(model),device='cpu',compute_type='int8',cpu_threads=4,local_files_only=True)
    reads=[]
    for size,guard in [(8,1.2),(12,1.8)]:
        words=[]
        for start in range(0,math.ceil(clock[-1]),size):
            a=max(0,start-guard); b=min(clock[-1], start+size+guard)
            segs,_=asr.transcribe(wave[round(a*16000):round(b*16000)],language='zh',beam_size=5,temperature=0,
                                 word_timestamps=True,condition_on_previous_text=False,vad_filter=False)
            for seg in segs:
                for w in seg.words or []:
                    if start<=a+(w.start+w.end)/2<start+size:
                        words.append((a+w.start,a+w.end,w.word,w.probability))
        reads.append(words)
    return reads


def adjustments(data, chapter, spec, reads):
    """Match whole cue strings to whole decoded words twice; refuse repeated/ambiguous/edited lines."""
    rows=data['cues']; ids={c['id']: i for i,c in enumerate(rows)}
    clock=offsets(spec); fixes=[]; checked=0
    def locate(words, text, a,b,lo,hi,*,side=None):
        ws=[(x,y,norm(w),p) for x,y,w,p in words if lo<=x<y<=hi and x>a-.5 and y<b+.5 and norm(w)]
        hits=[]
        for i in range(len(ws)):
            found=''
            for j in range(i,len(ws)):
                x,y,word,prob=ws[j]
                if prob<.78 or (j>i and (x < ws[j-1][1]-.02 or x-ws[j-1][1]>.32)): break
                found+=word
                if not text.startswith(found): break
                if found==text:
                    if side is None or j>i:
                        hits.append((ws[i][0],y))
                    break
        if len(hits)==1:
            start,end=hits[0]
            if side=='start' and abs(start-a)<=.44 and end<=b+.12:return start
            if side=='end' and abs(end-b)<=.44 and start>=a-.12:return end
            if side is None and max(abs(start-a),abs(end-b))<=.44:return hits[0]
        return None
    for n,(s,(_,a,b,tempo)) in enumerate(zip(chapter['scenes'],spec)):
        rows_here=rows[ids[s['first']]:ids[s['last']]+1]
        for i,c in enumerate(rows_here):
            if not a-1e-7<=c['start']<c['end']<=b+1e-7 or c['text']!=c.get('original_text',c['text']):continue
            text=norm(c['text'])
            if len(text)<2: continue
            left,right=clock[n]+(c['start']-a)/tempo,clock[n]+(c['end']-a)/tempo
            prev=max(clock[n], clock[n]+(rows_here[i-1]['end']-a)/tempo) if i else clock[n]
            nxt=min(clock[n+1], clock[n]+(rows_here[i+1]['start']-a)/tempo) if i+1<len(rows_here) else clock[n+1]
            checked+=1
            pair=[locate(words,text,left,right,clock[n],clock[n+1]) for words in reads]
            x,y=left,right
            if len(pair)==2 and all(pair):
                if abs(pair[0][0]-pair[1][0])<=.095:x=(pair[0][0]+pair[1][0])/2
                if abs(pair[0][1]-pair[1][1])<=.095:y=(pair[0][1]+pair[1][1])/2
            else:
                # ASR may disagree about one word. Never retime the whole line from that.
                # A single boundary needs two matching whole ASR tokens covering >=60%
                # and >=3 characters of that edge, absent in either adjacent cue.
                nearby=[norm(z['text']) for z in rows_here[max(0,i-1):i]+rows_here[i+1:i+2]]
                for side in ('start','end'):
                    for size in range(len(text)-1,max(3,math.ceil(len(text)*.6))-1,-1):
                        anchor=text[:size] if side=='start' else text[-size:]
                        if text.count(anchor)!=1 or any(anchor in z for z in nearby):continue
                        edge=[locate(w,anchor,left,right,clock[n],clock[n+1],side=side) for w in reads]
                        if len(edge)==2 and all(t is not None for t in edge) and abs(edge[0]-edge[1])<=.065:
                            if side=='start':x=sum(edge)/2
                            else:y=sum(edge)/2
                            break
            # Do not move an adjacent cue to make room. An unconfirmed boundary stays put.
            if not prev<=x<min(right,nxt):x=left
            if not max(left,prev)<y<=nxt:y=right
            if y-x<.095 or max(abs(x-left),abs(y-right))<.035:continue
            fixes.append([n,c['id'],round(a+(x-clock[n])*tempo,5),round(a+(y-clock[n])*tempo,5)])
    return checked,fixes


def build_review(jobdir,data,jid,chapter,video,run,*,decoder=decode):
    spec=cut_spec(chapter['scenes'])
    try:reads=decoder(video,spec,run)
    except (JobStopped,ProjectDeleted,CaptionError): raise
    except (OSError,ValueError,RuntimeError,ImportError,SubprocessError):reads=None
    complete=isinstance(reads,list) and len(reads)==2 and all(isinstance(v,list) and v for v in reads)
    checked,fixes=adjustments(data,chapter,spec,reads) if complete else (0,[])
    # Store no ASR alternatives, audio or generated wording. A cue may only be timed in its retained shot.
    evidence=dict(version=VERSION,source=data['source_sha256'],sub=data['subtitle_sha256'],job=jid,clip=chapter['id'],
                  spec=signature(spec),complete=complete,checked=checked,fixes=fixes)
    atomic(receipt_file(jobdir,chapter['id'],'final-caption-clock'),evidence)
    return {'complete':complete,'checked':checked,'aligned':len(fixes)}


def load_review(jobdir,data,jid,cid,scenes):
    try:
        path = receipt_file(jobdir,cid,'final-caption-clock',read=True)
        if path.is_symlink() or not path.is_file() or path.stat().st_size>131072:return None
        r=json.loads(path.read_text())
        spec=cut_spec(scenes)
        if (r['complete'] is not True or any(r[k]!=v for k,v in {'version':VERSION,'source':data['source_sha256'],
                'sub':data['subtitle_sha256'],'job':jid,'clip':cid,'spec':signature(spec)}.items())
                or type(r['checked'])!=int or type(r['fixes'])!=list or not 0<=len(r['fixes'])<=r['checked']):return None
        rows={c['id']:c for c in data['cues']};seen=set()
        for n,k,a,b in r['fixes']:
            if type(n)!=int or not 0<=n<len(spec) or (n,k) in seen:return None
            c=rows[k]; _,left,right,tempo=spec[n]
            if (not left<=a<b<=right or not left-.000001<=c['start']<c['end']<=right+.000001
                    or c['text']!=c.get('original_text',c['text'])
                    or max(abs(a-c['start']),abs(b-c['end']))>.441*tempo):return None
            seen.add((n,k))
        return {**r,'token':f'{jid}:{cid}:{signature(r)}'}
    except (OSError,ValueError,KeyError,TypeError,IndexError):return None


TOKEN = re.compile(r'([a-f0-9]{32}):([TR][0-9]{2}):[a-f0-9]{64}')
