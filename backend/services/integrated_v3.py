"""One offline V3 workflow. The first transcription grid doubles as one real read, not two."""
import json
import math
import os
from pathlib import Path
import re
import stat

from backend.services.caption_acoustic_revision import MODEL_REVISIONS, _words, windows
from backend.services.final_caption_alignment import signature
from backend.services.local_captions import CaptionError, atomic, digest, srt_body

PIPELINE='integrated_v3_1'
MODEL='large-v3'
MAX_GRID=48*1024**2


def _info(data,job):
    return dict(version=1,project=data['id'],job=job['id'],source=data['source_sha256'],
                model=MODEL,model_revision=MODEL_REVISIONS[MODEL],duration=data['info']['duration'])


def _join(left,right,start,nominal,lo,hi):
    """Locate a shared word or a common unbroken boundary before choosing either window's text."""
    def mid(w):return (w['start']+w['end'])/2
    def lex(w):return ''.join(c for c in w['text'].casefold() if c.isalnum())
    A=[(i,w) for i,w in enumerate(left) if i>=start and lo<=mid(w)<=hi]
    B=[(i,w) for i,w in enumerate(right) if lo<=mid(w)<=hi]
    pairs=[]
    for i,x in A:
        hits=[(j,y) for j,y in B if lex(x) and lex(x)==lex(y) and max(abs(x[k]-y[k]) for k in ('start','end'))<=.30]
        if len(hits)!=1:continue
        j,y=hits[0]
        if sum(lex(v)==lex(y) and max(abs(v[k]-y[k]) for k in ('start','end'))<=.30 for _,v in A)!=1:continue
        pairs.append((abs((mid(x)+mid(y))/2-nominal),i+1,j+1))
    if pairs:
        _,i,j=min(pairs);return i,j,'shared_word'
    # Do not splice *inside* a word of either read. Try the closest common boundary.
    points=sorted({max(lo,min(hi,nominal)),lo,hi,*[w[k] for _,w in A+B for k in ('start','end') if lo<=w[k]<=hi]})
    for q in sorted(points,key=lambda val:(abs(nominal-val),val)):
        if not any(w['start']<q<w['end'] for _,w in A+B):
            return sum(mid(w)<q for w in left),sum(mid(w)<q for w in right),'common_boundary'
    # Two incompatible dense re-decodes. Do not silently join guessed words or export.
    raise CaptionError('invalid_subtitles')


def _cues(rows,duration,*,seams=None):
    """Each shared word is present once, including when the neighboring ASRs shift its timestamp."""
    buf=[];result=[];start=0
    def flush():
        if not buf:return
        a=round(min(w['start'] for w in buf),3);b=min(math.floor(duration*1000)/1000,round(max(v['end'] for v in buf),3))
        text=''.join(v['text'] for v in buf)
        if result and a<result[-1]['end'] and a<b:
            # Adjacent real words with overlapping ASR clocks belong to a single cue,
            # not two competing subtitles. Do not invent a midpoint, or drop a word.
            r=result[-1];r['end']=max(r['end'],b);r['text']+=text
        elif a<b:result.append(dict(start=a,end=b,text=text))
        buf.clear()
    for n,(a,b,items) in enumerate(rows):
        stop=len(items);following=0
        if n+1<len(rows):
            x,y,next_words=rows[n+1]
            stop,following,how=_join(items,next_words,start,(n+1)*20,x,b)
            if seams is not None:seams.append({'at':(n+1)*20,'basis':how})
        if stop<start:raise CaptionError('invalid_subtitles')
        for v in items[start:stop]:
            if buf and (v['start']-buf[-1]['end']>.70 or v['end']-buf[0]['start']>5.
                        or sum(len(w['text']) for w in buf)+len(v['text'])>28):flush()
            buf.append(v)
            if re.search(r'[。！？；!?;]$',v['text']):flush()
        start=following
    flush()
    if not result:raise CaptionError('empty_subtitles')
    return result


def first_transcript(video,subtitle,data,job,jobdir,run,progress,*,decoder=None):
    from backend.services.editorial_hearing import HearingSession
    if job.get('pipeline')!=PIPELINE or job.get('hearing_model')!=MODEL:raise CaptionError('model_unavailable')
    d=data['info']['duration']
    if not 0<d<=86400 or not math.isfinite(d):raise CaptionError('analysis_range')
    if digest(video)!=data['source_sha256']:raise CaptionError('source_changed')
    session=HearingSession(video,data,run,model_name=MODEL,terms=(),decoder=decoder)
    spans=windows(d)[0];rows=[];progress(0,len(spans))
    for i,(a,b) in enumerate(spans,1):
        rows.append([a,b,_words(session.decoder(a,b),a,b)]);progress(i,len(spans))
    seams=[];body=srt_body(_cues(rows,d,seams=seams))
    if digest(video)!=data['source_sha256']:raise CaptionError('source_changed')
    # Stage the subtitle next to the destination, not at the user's original pathname.
    tmp=jobdir/'initial.srt';tmp.write_text(body,encoding='utf-8')
    record=dict(_info(data,job),subtitle=digest(tmp),rows=rows,seams=seams)
    record['checksum']=signature(record);f=jobdir/'initial-grid.json';atomic(f,record)
    if f.stat().st_size>MAX_GRID:raise CaptionError('analysis_range')
    os.replace(tmp,subtitle)
    return record['checksum']


def reusable_grid(project,data):
    """Never treat an old small grid or a stale subtitle as V3. Invalid caches are non-evidence."""
    from backend.services.editorial_read_cache import _dir
    for j in reversed(data.get('jobs',[])):
        if (j.get('kind')!='transcribe' or j.get('pipeline')!=PIPELINE or j.get('hearing_model')!=MODEL
            or j.get('status')!='completed' or not re.fullmatch(r'[a-f0-9]{32}',str(j.get('id')))
            or j.get('subtitle_sha256')!=data['subtitle_sha256'] or not j.get('grid_checksum')):continue
        try:
            with _dir(project.parent.parent) as root,_dir('projects',root) as ps,_dir(data['id'],ps) as p,_dir('metadata',p) as m,_dir('job-'+j['id'],m) as job:
                fd=os.open('initial-grid.json',os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=job)
                with os.fdopen(fd,'rb') as f:
                    s=os.fstat(f.fileno())
                    if not stat.S_ISREG(s.st_mode) or not 0<s.st_size<=MAX_GRID:continue
                    v=json.loads(f.read(MAX_GRID+1))
            if (v.get('checksum')!=j['grid_checksum'] or v.pop('checksum')!=signature(v)
                or any(v.get(k)!=x for k,x in _info(data,j).items()) or v['subtitle']!=data['subtitle_sha256']):continue
            spans=windows(data['info']['duration'])[0]
            if [r[:2] for r in v['rows']]!=[list(t) for t in spans]:continue
            return {(a,b):_words(ws,a,b) for a,b,ws in v['rows']}
        except (OSError,KeyError,ValueError,TypeError,IndexError,AttributeError,RecursionError):continue
    return {}


def source_model(job):
    if job.get('pipeline') is None:return 'small'
    if job['pipeline']!=PIPELINE or job.get('hearing_model')!=MODEL:raise CaptionError('revision_conflict')
    return MODEL


def vocabulary_key(path):
    from backend.services.caption_term_review import vocabulary
    return signature(vocabulary(path/'metadata'))


def _copy_source(src, dest, ws):
    """APFS clone if available. Never hard-link: external writes must not alter both projects."""
    from shutil import copyfile
    import sys
    if src.is_symlink() or src.parent.is_symlink() or not src.is_file():raise CaptionError('source_changed')
    copied=False
    if sys.platform=='darwin':
        import ctypes
        clone=getattr(ctypes.CDLL(None,use_errno=True),'clonefile',None)
        if clone is not None:
            clone.argtypes=[ctypes.c_char_p,ctypes.c_char_p,ctypes.c_uint32];clone.restype=ctypes.c_int
            copied=clone(os.fsencode(src),os.fsencode(dest),1)==0 # CLONE_NOFOLLOW
    if not copied:
        ws.space(src.stat().st_size+64*1024**2)
        copyfile(src,dest)
    if dest.is_symlink() or not dest.is_file():raise CaptionError('source_changed')


def route(ws,pid,brief):
    """From one main button. Preserve historical/manual captions in their own project."""
    from backend.services.editorial_request import make_request
    from copy import deepcopy
    from shutil import rmtree
    import uuid
    req=make_request(brief)
    with ws.lock:
        original=ws.load(pid);p=ws.path(pid);data=original
        parent_vocab=vocabulary_key(p)
        def matches_grid(j):
            return (j.get('pipeline')==PIPELINE and j.get('hearing_model')==MODEL and j.get('kind')=='transcribe')
        if data['cues'] and not (data.get('transcript_model',{}).get('name')==MODEL and
                any(matches_grid(j) and data['transcript_model'].get('source_job')==j.get('id') and
                    j.get('status')=='completed' and j.get('grid_checksum') for j in data['jobs'])):
            # Scope includes parent revision/edited cues and vocabulary, never another project's equivalent file.
            origin=dict(parent=pid,source=data['source_sha256'],revision=data['revision'],
                        subtitle=data['subtitle_sha256'],lexicon=parent_vocab,pipeline=PIPELINE)
            existing=[]
            for item in ws.listing():
                if item['id']==pid:continue
                other=ws.load(item['id'])
                if (other.get('v3_origin')==origin and other['revision']==1 and other['source_sha256']==origin['source']
                        and vocabulary_key(ws.path(other['id']))==parent_vocab):existing.append(other)
            if existing:
                if len(existing)!=1:raise CaptionError('revision_conflict')
                data=existing[0]
            else:
                ws.idle();ws.space(512*1024**2)
                # The input video is copy-on-write or copied into a new folder. Do not copy old ASR,
                # exports, reports, presets, permissions, approval hash, user-edited captions or logs.
                dest=ws.projects/uuid.uuid4().hex
                try:
                    (dest/'raw').mkdir(parents=True);(dest/'metadata').mkdir()
                    inp=p/'raw/input.mp4';out=dest/'raw/input.mp4'
                    _copy_source(inp,out,ws)
                    if digest(out)!=origin['source'] or digest(inp)!=origin['source']:raise CaptionError('source_changed')
                    for fname in ('glossary.json','ime-term-inbox.json'):
                        src=p/'metadata'/fname
                        if src.exists():
                            if src.is_symlink() or not src.is_file() or src.stat().st_size>65536:raise CaptionError('revision_conflict')
                            (dest/'metadata'/fname).write_bytes(src.read_bytes())
                    if vocabulary_key(dest)!=origin['lexicon']:raise CaptionError('revision_conflict')
                    from backend.services.studio.models import Draft,Scene
                    draft=Draft(id='captions',title='AutoClip',subtitles=True,original_audio=True,language='source',aspect='original',layout='fit',
                                scenes=[Scene(id='s1',start=0,end=min(data['info']['duration'],30))]).model_dump()
                    data=dict(id=dest.name,name=Path(data['name']).stem+'（V3）.mp4',info=deepcopy(data['info']),
                              source_sha256=origin['source'],v3_origin=origin,status='imported',revision=1,cues=[],jobs=[],plan_hash=None,draft=draft)
                    ws.put(data)
                    return {'project_id':data['id'],'job':ws.one_click(data['id'],brief=brief)}
                except BaseException:
                    rmtree(dest,ignore_errors=True);raise
        dest_id=data['id']
        if not ws.active:
            # The UI follows the latest one-click or its exact ASR→analysis handoff. Never
            # return an older matching A hidden behind a more recent B/failed/cancelled job.
            recent=next((j for j in reversed(data['jobs']) if j.get('one_click') is True),None)
            if (recent and recent.get('pipeline')==PIPELINE and recent.get('hearing_model')==MODEL
                    and recent.get('kind')=='analyze' and recent.get('status')=='completed'
                    and not recent.get('rehear_from') and recent.get('hearing_policy')=='opening_claim_v1'
                    and recent.get('editing_request')==req and recent.get('workflow_lexicon')==vocabulary_key(ws.path(dest_id))
                    and recent.get('subtitle_sha256')==data.get('subtitle_sha256')):
                base=ws.path(dest_id)/'raw'
                if (base.is_symlink() or (base/'input.mp4').is_symlink() or (base/'input.srt').is_symlink()
                        or digest(base/'input.mp4')!=data['source_sha256']):raise CaptionError('source_changed')
                if digest(base/'input.srt')!=data['subtitle_sha256']:raise CaptionError('subtitles_changed')
                match,report=ws._analysis_result(data,recent['id'])
                if match and report and report.get('reading',{}).get('coverage',{}).get('complete'):
                    return {'project_id':dest_id,'job':recent}
        return {'project_id':dest_id,'job':ws.one_click(dest_id,brief=brief)}
