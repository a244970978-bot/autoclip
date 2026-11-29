"""Locate a predeclared term on the source clock. A private review aid, never a cut approval.

Two *unhinted*, distinct source windows must be supplied by the caller. Exact words in a
nearby cue can help a listener seek; they cannot fill a hole in the actual retained cut.
Acoustic tokens have start/end times but no per-character clock. Never invent one.
"""
from collections import Counter
from functools import lru_cache
from statistics import median
import math
import re
import sys

from backend.services.caption_glossary import syllable

# Dots and ASCII spaces may separate individually pronounced letters. A different
# number, sign, hyphen, disfluency or clause boundary is never a spelling equivalent.
_INITIALS = re.compile(r'(?<![a-z0-9])(?:[a-z][. ]{1,2}){1,11}[a-z](?![a-z0-9])')
_HAN = re.compile(r'[\u3400-\u9fff]')
_ALNUM = re.compile(r'[a-z0-9]')
MAX_GAP = .55
CLOCK_TOL = 1e-6
MAX_WINDOW = 210


@lru_cache(maxsize=4096)
def _fold(ch):
    if ch=='\u3000':return ' '
    if 0xff01 <= ord(ch) <= 0xff5e:ch=chr(ord(ch)-0xfee0)
    if 'A'<=ch<='Z':return ch.lower()
    if sys.platform=='darwin' and _HAN.fullmatch(ch):
        from backend.services.local_emphasis import simplified
        return simplified(ch)
    return ch


def _form(raw):
    folded=[]; owners=[]
    for i,ch in enumerate(raw):
        v=_fold(ch);folded.extend(v);owners.extend([i]*len(v))
    s=''.join(folded);omit=set()
    for m in _INITIALS.finditer(s):
        a,b=m.span()
        omit.update(i for i in range(a,b) if s[i] in '. ')
        # In a dotted abbreviation the optional final dot is not a sentence
        # joining license. Permit it only at the end or directly before Han.
        if '.' in m[0] and s[b:b+1]=='.' and (b+1==len(s) or _HAN.fullmatch(s[b+1:b+2])):
            omit.add(b)
    return ''.join(ch for i,ch in enumerate(s) if i not in omit),[j for i,j in enumerate(owners) if i not in omit]


def orthographic(text):
    """Written form only. Keeps lexical separators, negation, numbers, units and model symbols."""
    return _form(text)[0]


def _positions(text,term):
    i=text.find(term)
    while i>=0:
        b=i+len(term)
        if (not (i and _ALNUM.fullmatch(term[0]) and _ALNUM.fullmatch(text[i-1]))
            and not (b<len(text) and _ALNUM.fullmatch(term[-1]) and _ALNUM.fullmatch(text[b]))):
            yield i,b
        i=text.find(term,i+1)


def _number(x):return type(x) in (float,int) and math.isfinite(x)


def _range(a,b):
    if not (_number(a) and _number(b) and 0<=a<b):raise ValueError('invalid source interval')
    return a,b


def _cue(c):
    if not isinstance(c,dict) or not isinstance(c.get('id'),str) or not c['id'] or len(c['id'])>600:
        raise ValueError('invalid cue')
    _range(c.get('start'),c.get('end'))
    if not isinstance(c.get('text'),str) or len(c['text'])>6000:raise ValueError('invalid cue text')


def _view(r):
    if not isinstance(r,dict) or r.get('hinted') is not False:raise ValueError('unprompted readings required')
    a,b=_range(r.get('start'),r.get('end')); words=r.get('words')
    if b-a>MAX_WINDOW or not isinstance(words,(list,tuple)) or len(words)>6500:
        raise ValueError('invalid time window')
    chunks=[]; wordids=[]; clock=[];last=a
    for w in words:
        if not isinstance(w,dict):raise ValueError('invalid ASR token')
        x,y=_range(w.get('start'),w.get('end')); p=w.get('prob'); t=w.get('text')
        if (not _number(p) or not 0<=p<=1 or x<last-.002 or x<a-.003 or y>b+.003
                or not isinstance(t,str) or not 0<len(t)<=256):
            raise ValueError('invalid timed ASR token')
        last=x;wordids.extend([len(clock)]*len(t));clock.append((x,y,p));chunks.append(t)
    raw=''.join(chunks)
    if len(raw)>48000:raise ValueError('excessive window text')
    s,indices=_form(raw)
    return dict(s=s,ids=[wordids[i] for i in indices],clock=clock)


def _touch(v,a,b):
    idx=v['ids'][a:b]
    ws=v['clock'][idx[0]:idx[-1]+1]
    if any(not -.15 <= y[0]-x[1] <= MAX_GAP for x,y in zip(ws,ws[1:])):return None
    p=[v['clock'][k][2] for k in idx]
    return (min(z[0] for z in ws),max(z[1] for z in ws),min(p)>=.55 and sum(p)/len(p)>=.76)


def _hits(v,term):
    hits=[]
    for a,b in _positions(v['s'],term):
        t=_touch(v,a,b)
        if t is not None:hits.append((a,b,*t))
    return hits


def _han_name(s):
    return 3<=len(s)<=32 and all(_HAN.fullmatch(c) for c in s)


def _one_sound_change(old,name):
    if len(old)!=len(name) or not _han_name(name) or not _han_name(old):return False
    diffs=[(x,y) for x,y in zip(old,name) if x!=y]
    return len(diffs)==1 and syllable(diffs[0][0])==syllable(diffs[0][1])


def _near_spellings(s,name):
    if not _han_name(name):return
    for m in re.finditer(r'[\u3400-\u9fff]+',s):
        for a in range(m.start(),m.end()-len(name)+1):
            b=a+len(name)
            if _one_sound_change(s[a:b],name):yield a,b


def _dictionary(names):
    if not isinstance(names,(tuple,list,set,frozenset)) or len(names)>3000:raise ValueError('invalid local terms')
    return {orthographic(n) for n in names if isinstance(n,str) and 2<=len(n)<=60}


def _possible(v,term,aliases):
    # An explicit local alias or a single differing, same-sounding Han character
    # is a reason to listen, NOT evidence the speaker used a particular name.
    for alias in aliases:
        if _hits(v,alias):return True
    return any(_touch(v,a,b) is not None for a,b in _near_spellings(v['s'],term))


def _in(r,a,b):return r[0]-CLOCK_TOL<=a<b<=r[1]+CLOCK_TOL


def _local_aliases(aliases,k):
    if aliases in ((),None):return []
    if not isinstance(aliases,dict) or len(aliases)>3000:raise ValueError('invalid alias map')
    known=set()
    for a,target in aliases.items():
        if not isinstance(a,str) or not isinstance(target,str) or not (2<=len(a)<=60 and 2<=len(target)<=60):continue
        if orthographic(target)==k:
            x=orthographic(a)
            if x!=k and len(x)>=2:known.add(x)
    if len(known)>60:raise ValueError('too many aliases for one term')
    return sorted(known)


def _suggest(c,name,k,aliases,registered,views,hits,origin,revision):
    if origin not in ('registered','manual') or c.get('manually_reviewed') or c.get('original_text',c['text'])!=c['text']:
        return None
    text=c['text']; flat,rawmap=_form(text)
    # Only a whole known spelling/explicit local alias at one unique location.
    # Never invent an automatically editable spelling from a phonetic similarity.
    matches=set()
    for form in [k,*aliases]:
        for lo,hi in _positions(flat,form):
            matches.add((lo,hi))
    # Locate a possible misspelling without requiring the user to write a special
    # case for every name. A same-sound source spelling is only a locator. Both
    # *unhinted* readings still must spell the actual registered term, in the very
    # same source interval, with matching context on each side.
    if k in registered:
        matches.update(_near_spellings(flat,k))
    if len(matches)!=1:return None
    a,b=matches.pop();i,j=rawmap[a],rawmap[b-1]+1
    if text[i:j]==name:return None
    # Numeric/negative qualifiers, their units and model symbols must not be
    # rewritten by an alias. Keep optional corrections limited to names, not facts.
    old=flat[a:b]
    if old!=k:
        # Do not use the correction mechanism to reinterpret units, model codes
        # or negations, even when both strings happen to contain the same numeral.
        if old in registered or re.search(
            r'[0-9零〇一二两三四五六七八九十百千万亿+%‰#$/负正不没未无非仅否-]|必须|至少|除外|上限|下限',old+k
        ):return None
    l,r=flat[max(0,a-2):a],flat[b:b+2]
    if len(l)!=2 or len(r)!=2 or not all(c.isalnum() for c in l+r):return None
    for v,h in zip(views,hits):
        x,y=h[:2]
        if (v['s'][max(0,x-2):x]!=l or v['s'][y:y+2]!=r or
            not (flank:=_touch(v,x-2,y+2)) or not flank[2]):return None
    return {'before':text,'after':text[:i]+name+text[j:],'cue_id':c['id'],'revision':revision}


_CONTEXT_TRIM='，。！？；：、,.!?;:「」『』“”‘’（）()《》" '


def _contexts(cue,context_cues,readings):
    _cue(cue)
    if not isinstance(context_cues,(tuple,list)) or len(context_cues)>1000:raise ValueError('invalid nearby cues')
    for c in context_cues:_cue(c)
    if len({c['id'] for c in context_cues})!=len(context_cues):raise ValueError('duplicate cue IDs')
    for c in context_cues:
        if c['id']==cue['id'] and any(c[k]!=cue[k] for k in ('text','start','end')):
            raise ValueError('target and nearby cue snapshots disagree')
    if not isinstance(readings,(tuple,list)) or len(readings)!=2:raise ValueError('two readings required')
    views=[_view(r) for r in readings];x,y=readings
    if max(abs(x['start']-y['start']),abs(x['end']-y['end']))<.75:raise ValueError('distinct windows required')
    lo,hi=max(x['start'],y['start']),min(x['end'],y['end'])
    if not lo<=cue['start']<cue['end']<=hi:raise ValueError('both windows must contain the complete source cue')
    return views,lo,hi


def _neighbour_clock(cues,target,views,lo,hi,excluded):
    # Select source phrases before looking at either decode. Compare whole distinctive
    # neighbors, not single easy fragments, duplicates, overlapping or target-bearing cues.
    phrases={c['id']:orthographic(c['text']).strip(_CONTEXT_TRIM) for c in cues}
    counts=Counter(phrases.values()); chosen={'before':[],'after':[]}
    for c in cues:
        a,b=c['start'],c['end'];s=phrases[c['id']]
        if not lo<=a<b<=hi or c['id']==target['id'] or (excluded and excluded in s):continue
        side='before' if b<=target['start'] else 'after' if a>=target['end'] else None
        if side is None or (side=='before' and target['start']-b>18) or (side=='after' and a-target['end']>18):continue
        if (not 4<=len(s)<=36 or not s.isalnum() or len(set(s))<3 or counts[s]!=1
                or any(d['id']!=c['id'] and a<d['end'] and d['start']<b for d in cues)):continue
        # A phrase inside a longer monitored source cue is also not unique.
        if any(id_!=c['id'] and s in phrase for id_,phrase in phrases.items()):continue
        chosen[side].append((a,b,s))
    accepted={'before':[],'after':[]};coverage={}
    for k,rows in chosen.items():
        selected=sorted(rows,reverse=(k=='before'))[:5];coverage[k]=len(selected)
        for a,b,s in selected:
            hits=[_hits(v,s) for v in views]
            if any(len(h)!=1 for h in hits):continue
            left,right=hits[0][0],hits[1][0]
            if (not left[4] or not right[4] or
                max(abs(left[j]-right[j]) for j in (2,3))>.30):continue
            # Stricter than detecting the target word itself. Weak evidence is not
            # evidence of a clock problem. Do not synthesize per-character timestamps.
            strong=True
            for v,h in zip(views,(left,right)):
                probs=[v['clock'][i][2] for i in set(v['ids'][h[0]:h[1]])]
                if min(probs)<.80 or sum(probs)/len(probs)<.90:strong=False
            if not strong:continue
            onset=(left[2]+right[2])/2-a;offset=(left[3]+right[3])/2-b
            if abs(onset-offset)>.55 or max(abs(onset),abs(offset))>8:continue
            accepted[k].append((onset+offset)/2)
    offsets=accepted['before']+accepted['after']
    mid=round(median(offsets),3) if offsets else None
    spread=round(max(offsets)-min(offsets),3) if offsets else None
    enough=all(accepted.values()) and len(offsets)>=3
    if not enough:kind='insufficient'
    elif spread<=.50 and max(map(abs,offsets))<=.50:kind='aligned_flanks'
    elif spread<=.50 and min(map(abs,offsets))>=.85:kind='coherent_offset'
    else:kind='mixed'
    return dict(kind=kind,before=len(accepted['before']),after=len(accepted['after']),
                median_offset=mid,spread=spread,coverage=coverage)


def neighbor_clock(cues,target,readings,*,exclude_term=None):
    """Local clock clues from *other* complete cues. No retiming (offset = heard minus subtitle).
    Enough for a pattern: at least one unique phrase each side and at least three in total,
    independently timed in both windows. Counts are not an overall synchronization metric.
    """
    views,lo,hi=_contexts(target,cues,readings)
    return _neighbour_clock(cues,target,views,lo,hi,orthographic(exclude_term) if exclude_term else '')


def diagnose_term(term,cue,context_cues,readings,*,kept_spans=None,aliases=(),origin='registered',revision=None,registered_terms=()):
    """Inspect one frozen occurrence in two local decodes without reading/writing any files.

    Timestamps in all inputs/results are absolute source seconds. Context cue IDs are
    navigation hints, not a replacement mapping. kept_spans are actual uninterrupted
    source/edit intervals, not the union of disjoint or reordered scenes.
    """
    _cue(cue)
    if (not isinstance(term,str) or not 2<=len(term)<=60 or term!=term.strip()
            or not all(ch.isprintable() for ch in term)):raise ValueError('invalid term')
    key=orthographic(term)
    if len(key)<2 or not any(ch.isalnum() for ch in key):raise ValueError('invalid normalized term')
    forms=_local_aliases(aliases,key);registered=_dictionary(registered_terms)
    views,lo,hi=_contexts(cue,context_cues,readings)
    if kept_spans is not None:
        if not isinstance(kept_spans,(list,tuple)) or len(kept_spans)>100:raise ValueError('invalid cuts')
        kept_spans=[_range(*span) for span in kept_spans]
    base=dict(cue_id=cue['id'],original_range=[cue['start'],cue['end']],revision=revision,origin=origin,
              suggestion=None,times=[],nearby_cue_ids=[],context_clock=_neighbour_clock(context_cues,cue,views,lo,hi,key))
    def result(status,**kw):return dict(base,**dict(status=status,**kw))
    hits=[_hits(v,key) for v in views]
    if not any(hits):
        if any(_possible(v,key,forms) for v in views):return result('phonetic_review')
        return result('no_evidence')
    if any(len(k)>1 for k in hits):return result('ambiguous')
    if not all(hits):return result('unstable')
    pair=[u[0] for u in hits]
    if not all(u[4] for u in pair) or max(abs(pair[0][i]-pair[1][i]) for i in (2,3))>.35:
        return result('unstable')
    times=[[u[2],u[3]] for u in pair]
    full=lambda interval:all(_in(interval,*t) for t in times)
    in_cue=full((cue['start'],cue['end']))
    if in_cue:
        # A phonetic tie between independently registered spellings cannot be
        # settled by pronunciation or an ASR's preferred orthography.
        if key in registered and _han_name(key):
            sound=tuple(map(syllable,key))
            if any(other!=key and len(other)==len(key) and _han_name(other)
                   and tuple(map(syllable,other))==sound for other in registered):
                return result('ambiguous',times=times)
        if kept_spans is not None and not any(full(z) for z in kept_spans):
            return result('clipped',times=times)
        return result('confirmed_here',times=times,suggestion=_suggest(cue,term,key,forms,registered,views,pair,origin,revision))
    nearby=[c['id'] for c in context_cues if c['id']!=cue['id'] and full((c['start'],c['end']))]
    if len(nearby)==1 and all(b<=cue['start'] or a>=cue['end'] for a,b in times):
        return result('nearby_time',times=times,nearby_cue_ids=nearby)
    return result('ambiguous',times=times)
