"""Pre-finalist hearing gate. Fresh, unprompted on-device decodes of the retained opening and claim.

No user dictionary, transcript text or expected keywords are given to Whisper. The two differently
contextualized reads are the same model, not independent witnesses. A manual edit is a new spelling
to test at its actual time, never a bypass. Raw audio/decoder text stay in this job's memory.

A protected word must fit completely inside the retained source audio for this occurrence.
'keyword_outside_cut' means a matching sound is not fully kept, not that the caption is wrong.
'keyword_cue_timing' means a matching sound is kept but cannot be attributed to this cue.
Neither reason counts as a pass or changes the edit; ambiguous duplicates remain unconfirmed.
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
MATCHER_REVISION=3
CLOCK_EPS=1e-6  # input/output second rounding, not acoustic tolerance
ROLES=('opening','claim')
END=re.compile(r'[。！？!?][”’」』"]*\s*$')
VAGUE={'这个','那个','就是','所以','然后','因为','其实','我们','他们','这个事情','怎么说','我觉得','就是说','非常重要'}
REASONS={'matched','keyword_mismatch','keyword_uncertain','keyword_outside_cut','keyword_cue_timing','context_mismatch','audio_unavailable','invalid_anchor','invalid_keywords'}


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


def _anchor_cuts(chapter,role,rows,data):
    """Use this occurrence of the opening, not a later complete replay of the same sentence."""
    pos={row['id']:i for i,row in enumerate(data['cues'])}
    ids={pos[row['id']] for row in rows}; last=pos[rows[-1]['id']]
    chosen=[]
    for i,scene in enumerate(chapter['scenes']):
        if role=='opening' and chapter['mode']=='hook_first' and scene['role']!='hook':break
        a,b=pos[scene['first']],pos[scene['last']]
        if any(a<=j<=b for j in ids):chosen.append(dict(scene,_edit_index=i))
        if role=='opening' and chapter['mode']=='source_order' and a<=last<=b:break
    return chosen


def _spans(cuts):
    # Only touch-contiguous source intervals that are also adjacent in the *edit* may
    # support one phrase. A reorder or a removed gap cannot be crossed for evidence.
    spans=[];prior=None
    for i,scene in enumerate(cuts):
        idx=scene.get('_edit_index',i)
        a,b=scene['start'],scene['end']
        if not all(type(x) in (int,float) and math.isfinite(x) for x in (a,b)) or not 0<=a<b:
            raise ValueError('invalid source interval')
        if spans and idx==prior+1 and abs(spans[-1][1]-a)<=CLOCK_EPS:spans[-1]=(spans[-1][0],b)
        else:spans.append((a,b))
        prior=idx
    return spans


def _kept(a,b,spans):
    return any(l-CLOCK_EPS<=a<b<=r+CLOCK_EPS for l,r in spans)


def _chunks(words):
    for w in words:
        x,y,p=w['start'],w['end'],w['prob']
        if (all(type(k) in (int,float) and math.isfinite(k) for k in (x,y,p))
            and x<y and 0<=p<=1 and isinstance(w['text'],str)):
            yield w['text'],(x,y,p)


def _view(words,rows,cuts):
    spans=_spans(cuts)
    return canonical_parts((txt,(x,y,p)) for txt,(x,y,p) in _chunks(words)
                           if _kept(x,y,spans)
                           and any(c['start']<=(x+y)/2<c['end'] for c in rows))


def _occurrences(view,key):
    s,times=view
    for m in re.finditer(re.escape(key),s):
        tt=times[m.start():m.end()]
        if (tt and min(p[2] for p in tt)>=.40 and sum(p[2] for p in tt)/len(tt)>=.66):
            yield tt


def _locate(view,literal,spans=None):
    key,a,b=literal;hits=[]
    for tt in _occurrences(view,key):
        start=min(v[0] for v in tt);end=max(v[1] for v in tt)
        if not all(a<=(x+y)/2<b for x,y,_ in tt) or start<a-.70 or end>b+.70:continue
        if spans is not None and not _kept(start,end,spans):continue
        hits.append((start,end))
    return hits


def _edge_reason(literals,views,decoded,spans):
    """Diagnostic only. Never promote a word from context or infer which nearby speaker said it.

    Two high-confidence timed occurrences must agree on location and class. An ambiguous
    duplicate, a missing word, or disagreement keeps the ordinary unconfirmed result.
    """
    if len(decoded)!=2 or len(views)!=2:return None
    wide=[canonical_parts(_chunks(words)) for words in decoded]
    reasons=set()
    for literal in literals:
        key=literal[0]
        located=[_locate(view,literal,spans) for view in views]
        if all(located):continue
        if any(located):return None
        pair=[]
        for v in wide:
            hits=list(_occurrences(v,key))
            if len(hits)!=1:return None
            x=min(k[0] for k in hits[0]);y=max(k[1] for k in hits[0])
            pair.append((x,y,_kept(x,y,spans)))
        (x,y,kept),(u,v,other)=pair
        if max(abs(x-u),abs(y-v))>.25 or kept!=other:return None
        # "Inside" means inside a retained span, NOT proven to belong to this cue.
        reasons.add('keyword_cue_timing' if kept else 'keyword_outside_cut')
    if 'keyword_outside_cut' in reasons:return 'keyword_outside_cut'
    return 'keyword_cue_timing' if reasons else None


def _judge(txt,literals,views,spans=None,decoded=None):
    # Compare whole-anchor context as a guard against cherry-picked keyword matches.
    # It is *additional* to the exact protected, preselected string and timing checks.
    wide=None if decoded is None else [canonical_parts(_chunks(raw)) for raw in decoded]
    for word,a,b in literals:
        hits=[_locate(v,(word,a,b),spans) for v in views]
        if wide is not None:
            # A cue mask can hide speech between subtitle spans. Removing that speech
            # may not concatenate two unrelated syllables into a "heard" keyword.
            for i,raw in enumerate(wide):
                actual={(min(t[0] for t in ts),max(t[1] for t in ts)) for ts in _occurrences(raw,word)}
                hits[i]=[span for span in hits[i] if span in actual]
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
    def __init__(self,video,data,run,*,decoder=None,terms=None,aliases=None,model_name='small'):
        if model_name not in ('small','large-v3'):raise CaptionError('model_unavailable')
        self.model_name=model_name
        self.video,self.data,self.run=video,data,run
        self.decoder=decoder or self._read;self.model=None;self.cache={}
        if terms is None:
            p=Path(video)
            if p.name=='input.mp4' and p.parent.name=='raw':
                from backend.services.caption_term_review import vocabulary
                terms,aliases=vocabulary(p.parent.parent/'metadata')
        self.terms=tuple(terms or ());self.aliases=dict(aliases or {})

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
            views=[];decoded=[];spans=[];cuts=[];ranges=[]
            try:
                cuts=_anchor_cuts(chapter,role,rows,data);spans=_spans(cuts)
                a,b=rows[0]['start'],rows[-1]['end'];duration=data['info']['duration']
                ranges=[(max(0,a-2.8),min(duration,b+2.3)),(max(0,a-6.1),min(duration,b+5.6))]
                if ranges[0]!=ranges[1]:
                    decoded=[self._words(x,y) for x,y in ranges]
                    views=[_view(words,rows,cuts) for words in decoded]
            except (JobStopped,ProjectDeleted,ServiceRestarted,CaptionError):raise
            except (ValueError,TypeError,OSError,RuntimeError,SubprocessError,ImportError):pass
            from backend.services.frozen_term_field import registered_context
            windows=[dict(start=x,end=y,hinted=False,words=v) for (x,y),v in zip(ranges,decoded)]
            left,right=(min(w['start'] for w in windows),max(w['end'] for w in windows)) if windows else (rows[0]['start'],rows[-1]['end'])
            nearby=[v for v in data['cues'] if v['start']<right and v['end']>left]
            named,working=registered_context(rows,nearby,cuts,windows,self.terms,self.aliases,data.get('revision'))
            if working is not None and working!=decoded:
                decoded=working
                views=[_view(words,rows,cuts) for words in decoded]
            count=sum(bool(v[0]) for v in views)
            reason=_judge(txt,literals,views,spans,decoded) if count==2 else 'audio_unavailable'
            if reason in ('keyword_mismatch','keyword_uncertain','audio_unavailable'):
                reason=_edge_reason(literals,views,decoded,spans) or reason
            if reason=='matched' and not named['gate_ok']:reason='keyword_uncertain'
            outcomes[role]={**details,'reads':count,'passed':reason=='matched','reason':reason,'named_context':named}
        passed=all(a['passed'] for a in outcomes.values())
        receipt={**bound,'matcher_revision':MATCHER_REVISION,'model':self.model_name,'model_revision':(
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
        if not isinstance(receipt,dict) or receipt.get('matcher_revision')!=MATCHER_REVISION:return False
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
            if 'named_context' in item:
                from backend.services.frozen_term_field import valid_named_context
                n=item['named_context']
                if not valid_named_context(n) or (item['passed'] and not n['gate_ok']):return False
            if item['passed']:
                if item['reads']!=2 or not isinstance(keys,dict) or item['key_count']!=len(keys[role]):return False
                _literals(keys[role],rows,())
        passed=all(item['passed'] for item in verified.values())
        return receipt['passed'] is passed and receipt['reason']==('matched' if passed else 'anchor_rejected')
    except (TypeError,IndexError,KeyError,ValueError,OverflowError):return False


def valid_hearing(receipt,chapter,data,keywords=None):
    return bound_hearing(receipt,chapter,data,keywords) and receipt['passed'] is True
