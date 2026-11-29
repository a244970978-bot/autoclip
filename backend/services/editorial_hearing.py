"""Pre-finalist hearing gate. Fresh, unprompted on-device decodes of the retained opening and claim.

No user dictionary, transcript text or expected keywords are given to Whisper. The two differently
contextualized reads are the same model, not independent witnesses. A manual edit is a new spelling
to test at its actual time, never a bypass. Raw audio/decoder text stay in this job's memory.
"""
from difflib import SequenceMatcher
import math
from pathlib import Path
import re
from subprocess import SubprocessError

from backend.core.project_cancellation import JobStopped, ProjectDeleted, ServiceRestarted
from backend.services.editorial_polish import reviewed_order_hash
from backend.services.editorial_spoken_forms import LOGIC, SPECIAL, canonical_parts, normalize
from backend.services.final_caption_alignment import signature
from backend.services.local_captions import CaptionError

VERSION='anchor_audio_1'
ROLES=('opening','claim')
END=re.compile(r'[。！？!?][”’」』"]*\s*$')
VAGUE={'这个','那个','就是','所以','然后','因为','其实','我们','他们','这个事情','怎么说','我觉得','就是说','非常重要'}
REASONS={'matched','keyword_mismatch','keyword_uncertain','keyword_outside_cut','context_mismatch','audio_unavailable','invalid_anchor','invalid_keywords'}


def anchor_rows(chapter,data):
    """Cover every retained hook cue, or the initial natural clause, and the exact cited claim."""
    source=data['cues'];idx={c['id']:i for i,c in enumerate(source)}
    cuts=chapter['scenes']; kept=set();start=[]
    if not cuts:raise ValueError('empty cut')
    for s in cuts:
        a,b=idx[s['first']],idx[s['last']]
        if a>b or b-a>400:raise ValueError('invalid scene')
        kept.update(c['id'] for c in source[a:b+1])
    if chapter.get('mode')=='hook_first':
        for s in cuts:
            if s['role']!='hook':break
            start.extend(source[idx[s['first']]:idx[s['last']]+1])
    elif chapter.get('mode')=='source_order':
        # Prefer the complete first clause. ASR can lack punctuation: in that case read a
        # substantial *initial* speech run, never search later for an easier quote.
        chars=0
        for s in cuts:
            for row in source[idx[s['first']]:idx[s['last']]+1]:
                if start and (row['start']-start[-1]['end']>=1.25 and chars>=7):break
                start.append(row);chars+=len(normalize(row['text']))
                if chars>=7 and (END.search(row['text']) or chars>=34 or row['end']-start[0]['start']>=8):break
            if chars>=7:break
    else:raise ValueError('unknown edit mode')
    ev=chapter['selection']['evidence']['claim']; a,b=idx[ev['first']],idx[ev['last']]
    core=source[a:b+1]
    if (not start or not core or ev['start']!=core[0]['start'] or ev['end']!=core[-1]['end']
        or ev['quote']!=' '.join(r['text'] for r in core)
        or any(r['id'] not in kept for r in core)):raise ValueError('claim not retained or stale')
    result={'opening':start,'claim':core}
    for rows in result.values():
        if (len(rows)>75 or len(set(r['id'] for r in rows))!=len(rows)
            or rows[-1]['end']-rows[0]['start']>40 or any(not 0<=r['start']<r['end'] for r in rows)
            or any(l['start']>=r['start'] for l,r in zip(rows,rows[1:]))):raise ValueError('invalid anchor range')
    return result


def _binding(chapter,data,anchors,keywords):
    return dict(version=VERSION,chapter_id=chapter['id'],source_sha256=data['source_sha256'],
                subtitle_sha256=data['subtitle_sha256'],edit_hash=reviewed_order_hash(chapter['scenes']),
                anchor_hash=signature({k:[[r['id'],r['start'],r['end'],r['text']] for r in v] for k,v in anchors.items()}),
                keyword_hash=signature(keywords))


def _times(rows):
    return {'first':rows[0]['id'],'last':rows[-1]['id'],'start':rows[0]['start'],'end':rows[-1]['end'],
            'manual_cues':sum(c.get('original_text',c['text'])!=c['text'] for c in rows)}


def _literals(keys,rows,terms):
    txt,owners=canonical_parts((row['text'],(row['start'],row['end'],1)) for row in rows)
    if not isinstance(keys,list) or not 1<=len(keys)<=5:raise ValueError('missing semantic keywords')
    selected=[]
    for word in keys:
        if not isinstance(word,str) or not 1<=len(word)<=36:raise ValueError('invalid keyword')
        w=normalize(word)
        if not (2<=len(w)<=32 and w not in VAGUE and w in txt):raise ValueError('ungrounded keyword')
        selected.append(w)
    required=list(selected)
    required.extend(m.group() for m in SPECIAL.finditer(txt))
    required.extend(t for t in {normalize(t) for t in terms} if len(t)>=2 and t in txt)
    # A negation/condition must be attached to its operand, not merely present somewhere.
    required.extend(txt[m.start():min(len(txt),m.end()+2)] for m in LOGIC.finditer(txt))
    literals=[]
    for word in dict.fromkeys(required):
        for m in re.finditer(re.escape(word),txt):
            literals.append((word,owners[m.start()][0],owners[m.end()-1][1]))
    return txt,literals


def _class_context(s):
    return [m.group() for m in LOGIC.finditer(s)]


def _view(words,rows,cuts):
    a,b=rows[0]['start'],rows[-1]['end'];chunks=[]
    for w in words:
        x,y,p=w['start'],w['end'],w['prob']
        if not all(type(k) in (int,float) and math.isfinite(k) for k in (x,y,p)) or not x<y or not 0<=p<=1:continue
        mid=(x+y)/2
        if (not a-.16<=mid<=b+.16 or not any(s['start']-.08<=mid<=s['end']+.08 for s in cuts)
            or not any(c['start']-.20<=mid<=c['end']+.20 for c in rows)):continue
        chunks.append((w['text'],(x,y,p)))
    return canonical_parts(chunks)


def _locate(view,literal):
    s,times=view;key,a,b=literal;hits=[]
    for m in re.finditer(re.escape(key),s):
        tt=times[m.start():m.end()];start,end=tt[0][0],tt[-1][1]
        if not a-.25<=(start+end)/2<=b+.25 or start<a-.70 or end>b+.70:continue
        if min(p[2] for p in tt)<.40 or sum(p[2] for p in tt)/len(tt)<.66:continue
        hits.append((start,end))
    return hits


def _judge(txt,literals,views):
    # Compare whole-anchor context as a guard against cherry-picked keyword matches.
    # It is *additional* to the exact protected, preselected string and timing checks.
    for word,a,b in literals:
        hits=[_locate(v,(word,a,b)) for v in views]
        if any(word not in s for s,_ in views):return 'keyword_mismatch'
        if any(not h for h in hits):return 'keyword_uncertain'
        if not any(abs(x[0]-y[0])<=.65 and abs(x[1]-y[1])<=.65 for x in hits[0] for y in hits[1]):
            return 'keyword_uncertain'
    for s,_ in views:
        ratio=SequenceMatcher(None,txt,s,autojunk=False).ratio()
        if ratio<.68 or _class_context(s)!=_class_context(txt):return 'context_mismatch'
        # Do not allow an additional number/English identifier to silently change a claim.
        if SPECIAL.findall(s)!=SPECIAL.findall(txt):return 'context_mismatch'
    return 'matched'


class HearingSession:
    def __init__(self,video,data,run,*,decoder=None,terms=None,model_name='small'):
        if model_name not in ('small','large-v3'):raise CaptionError('model_unavailable')
        self.model_name=model_name
        self.video,self.data,self.run=video,data,run
        self.decoder=decoder or self._read;self.model=None;self.cache={}
        if terms is None:
            p=Path(video)
            if p.name=='input.mp4' and p.parent.name=='raw':
                from backend.services.caption_term_review import vocabulary
                terms,_=vocabulary(p.parent.parent/'metadata')
        self.terms=tuple(terms or ())

    def _read(self,a,b):
        from backend.services.caption_term_audio import _listen, _load_model,HZ
        from backend.utils.ffmpeg_utils import get_ffmpeg_path
        import numpy as np
        if self.model is None:
            if self.model_name=='large-v3':
                from backend.services.local_hearing_model import load_large_v3
                self.model=load_large_v3()
            else:
                self.model=_load_model()
        result=self.run([get_ffmpeg_path(),'-nostdin','-v','error','-protocol_whitelist','file,pipe',
            '-ss',str(a),'-i',str(self.video),'-map','0:a:0','-t',str(b-a),'-vn','-sn','-dn','-ac','1',
            '-ar',str(HZ),'-f','f32le','pipe:1'],capture_output=True,check=True,timeout=65)
        pcm=np.frombuffer(result.stdout,'<f4')
        if len(pcm)<max(1,round((b-a-.15)*HZ)):raise ValueError('incomplete hearing range')
        return _listen(self.model,pcm,a)  # no prompt/keywords on either pass

    def _words(self,a,b):
        key=(round(a,6),round(b,6))
        if key not in self.cache:self.cache[key]=self.decoder(*key)
        return self.cache[key]

    def audit(self,chapter,keywords):
        data=self.data
        try: anchors=anchor_rows(chapter,data)
        except (KeyError,TypeError,ValueError,IndexError):
            return {'version':VERSION,'passed':False,'reason':'invalid_anchor'}
        bound=_binding(chapter,data,anchors,keywords)
        outcomes={}
        for role,rows in anchors.items():
            keys=keywords.get(role) if isinstance(keywords,dict) else None
            details={**_times(rows),'reads':0,'key_count':len(keys) if isinstance(keys,list) else 0,'passed':False}
            try: txt,literals=_literals(keys,rows,self.terms)
            except (ValueError,TypeError):outcomes[role]={**details,'reason':'invalid_keywords'};continue
            views=[]
            try:
                a,b=rows[0]['start'],rows[-1]['end'];duration=data['info']['duration']
                ranges=[(max(0,a-2.8),min(duration,b+2.3)),(max(0,a-6.1),min(duration,b+5.6))]
                decoded = []
                if ranges[0]!=ranges[1]:
                    decoded=[self._words(x,y) for x,y in ranges]
                    views=[_view(words,rows,chapter['scenes']) for words in decoded]
            except (JobStopped,ProjectDeleted,ServiceRestarted,CaptionError):raise
            except (ValueError,TypeError,OSError,RuntimeError,SubprocessError,ImportError):pass
            count=sum(bool(v[0]) for v in views)
            reason=_judge(txt,literals,views) if count==2 else 'audio_unavailable'
            if reason=='keyword_mismatch':
                # Diagnostic only: neighboring audio must NEVER qualify a cut.
                outside=[normalize(''.join(w['text'] for w in stream)) for stream in decoded]
                missing=[w for w,_,_ in literals if any(w not in s for s,_ in views)]
                if missing and all(w in s for w in missing for s in outside):
                    reason='keyword_outside_cut'
            outcomes[role]={**details,'reads':count,'passed':reason=='matched','reason':reason}
        passed=all(a['passed'] for a in outcomes.values())
        receipt={**bound,'matcher_revision':2,'model':self.model_name,'model_revision':(
                 'edaa852ec7e145841d8ffdb056a99866b5f0a478' if self.model_name=='large-v3' else 'local_small_pinned'),
                 'passed':passed,'reason':'matched' if passed else 'anchor_rejected',
                 'anchors':outcomes,'keywords':keywords}
        receipt['checksum']=signature(receipt)
        return receipt


def make_auditor(video,data,run,*,model_name='small'):
    return HearingSession(video,data,run,model_name=model_name).audit


def audit_candidate(video,chapter,data,run,*,session=None,keywords=None):
    return (session or HearingSession(video,data,run)).audit(chapter,keywords)


def bound_hearing(receipt,chapter,data,keywords=None):
    try:
        if not isinstance(receipt,dict):return False
        keys=receipt['keywords'];anchors=anchor_rows(chapter,data)
        if keywords is not None and keys!=keywords:return False
        if any(receipt.get(k)!=v for k,v in _binding(chapter,data,anchors,keys).items()):return False
        if receipt['checksum']!=signature({k:v for k,v in receipt.items() if k!='checksum'}):return False
        verified=receipt['anchors']
        if set(verified)!=set(ROLES):return False
        for role,rows in anchors.items():
            item=verified[role]
            if (item['reason'] not in REASONS or item['passed'] is not (item['reason']=='matched')
                or any(item.get(k)!=v for k,v in _times(rows).items()) or type(item['reads']) is not int
                or not 0<=item['reads']<=2): return False
            if item['passed']:
                if item['reads']!=2 or not isinstance(keys,dict) or item['key_count']!=len(keys[role]):return False
                _literals(keys[role],rows,())
        passed=all(item['passed'] for item in verified.values())
        return receipt['passed'] is passed and receipt['reason']==('matched' if passed else 'anchor_rejected')
    except (TypeError,IndexError,KeyError,ValueError,OverflowError):return False


def valid_hearing(receipt,chapter,data,keywords=None):
    return bound_hearing(receipt,chapter,data,keywords) and receipt['passed'] is True
