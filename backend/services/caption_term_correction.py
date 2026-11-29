"""Term spellings are candidates, not evidence of what somebody said.

Use only two re-decodes of the *same* retained scene on its source clock. The
first must be unprompted, the second from a distinct windowing/context pass.
The caller owns that provenance (or supplies {words, hinted} envelopes).
This module cannot modify input captions, infer missing speech, or move a cue.
"""
from collections import defaultdict
from functools import lru_cache
import math
import re
import sys
import unicodedata

from backend.services.caption_glossary import syllable


_HAN = re.compile(r'[\u3400-\u9fff]{3,25}\Z')
_LATIN = re.compile(r'[A-Za-z]{2,18}\Z', re.ASCII)
_SHORT = {'AI','AR','VR','GPU','CPU','LLM','API','GPT','NLP','ASR','OCR'}
# Unlike 爱/哎, these two-syllable spellings are plausible letter names. Still
# require the letters themselves in both reads, surrounded by matching speech.
_AI = {'诶爱','诶艾','欸爱','欸艾','哎艾'}
_SENSITIVE = frozenset('零〇一二两三四五六七八九十百千万亿点几不没无未非勿别否')
_MIN_TARGET = .80


@lru_cache(maxsize=8192)
def _char(ch):
    if sys.platform == 'darwin' and '\u3400' <= ch <= '\u9fff':
        from backend.services.local_emphasis import simplified
        ch = simplified(ch)
    return ''.join(c for c in unicodedata.normalize('NFKC',ch).casefold() if c.isalnum())


def _norm(s):
    return ''.join(_char(c) for c in s)


def _boundary(s, i):
    return i < 0 or i >= len(s) or not (s[i].isascii() and s[i].isalnum())


def _phonetic(s):
    return tuple(syllable(c) for c in s)


def _dictionary(terms, supplied):
    names, by_alias, by_sound = set(), defaultdict(set), defaultdict(set)
    if isinstance(terms,str):
        terms=terms.splitlines()
    if not isinstance(terms,(list,tuple,set,frozenset)) or len(terms)>3000:
        return names,by_alias,by_sound
    pairs=[]
    for line in terms:
        if not isinstance(line,str) or len(line)>120:
            continue
        parts=[w.strip() for w in line.split('=>')]
        name=parts[-1]
        if len(parts)>2 or not (_HAN.fullmatch(name) or (_LATIN.fullmatch(name) and
                (len(name)>=4 or name in _SHORT))):
            continue
        names.add(name)
        if len(parts)==2: pairs.append((parts[0], name))
    if isinstance(supplied,dict) and len(supplied)<=3000:
        pairs.extend((a,b) for a,b in supplied.items() if isinstance(a,str) and isinstance(b,str))
    if 'AI' in names:
        pairs.extend((alias,'AI') for alias in _AI | {'阿姨'})
    for alias,name in pairs:
        if name in names and alias not in names and 2<=len(alias)<=30 and all(
                c not in _SENSITIVE and not c.isdigit() for c in alias+name):
            by_alias[alias].add(name)
    for name in names:
        if _HAN.fullmatch(name):
            by_sound[_phonetic(name)].add(name)
    return names,by_alias,by_sound


def _proposals(text,names,aliases,by_sound):
    candidates=defaultdict(set)
    for old,targets in aliases.items():
        for m in re.finditer(re.escape(old),text):
            if old.isascii() and not (_boundary(text,m.start()-1) and _boundary(text,m.end())):
                continue
            candidates[m.span()].update(targets)
    for m in re.finditer(r'[\u3400-\u9fff]+',text):
        for width in {len(k) for k in by_sound}:
            for a in range(m.start(),m.end()-width+1):
                old=text[a:a+width]
                hits=by_sound.get(_phonetic(old),())
                for new in hits:
                    changes=[(x,y) for x,y in zip(old,new) if x!=y]
                    if len(changes)==1 and all(ch not in _SENSITIVE for ch in changes[0]):
                        candidates[a,a+width].add(new)
    for name in names:
        if not _LATIN.fullmatch(name):
            continue
        # Ignore case; allow A I / A.I., never bridge punctuation between phrases.
        sep=r'[ .]{0,2}' if name.isupper() else ''
        pattern=r'(?<![A-Za-z0-9])'+sep.join(name)+r'(?![A-Za-z0-9])'
        for m in re.finditer(pattern,text,re.IGNORECASE|re.ASCII):
            a,b=m.span()
            if '.' in m[0] and text[b:b+1]=='.' and b+1<len(text) and '\u3400'<=text[b+1]<='\u9fff':
                b+=1
            if text[a:b]!=name:
                candidates[a,b].add(name)
    for (a,b),targets in candidates.items():
        if len(targets)!=1 or text[a:b] in names:
            continue
        # Another dictionary term wholly or partly overlapping this source
        # spelling is grounds to abstain (don't erase a correctly spelled name).
        if any(x<b and a<x+len(n) for n in names for x in _positions(text,n)):
            continue
        yield a,b,next(iter(targets))


def _positions(haystack,needle):
    i=haystack.find(needle)
    while i!=-1:
        yield i
        i=haystack.find(needle,i+1)


def _words(reading,first):
    if isinstance(reading,dict):
        if type(reading.get('hinted')) is not bool or (first and reading['hinted']):
            return None
        reading=reading.get('words')
    if not isinstance(reading,(list,tuple)) or not 0<len(reading)<=6000:
        return None
    out=[]
    for w in reading:
        if not isinstance(w,dict) or not isinstance(w.get('text'),str) or len(w['text'])>128:
            return None
        a,b,p=(w.get(k) for k in ('start','end','prob'))
        if not all(type(x) in (float,int) and math.isfinite(x) for x in (a,b,p)) or a<0 or b<a or not 0<=p<=1:
            return None
        word=_norm(w['text'])
        if word and a<b:
            out.append((a,b,p,word))
    return out


def _support(words,cue,left,target,right,context):
    lo,hi=cue['start'],cue['end']
    local=[w for w in words if context[0]-.4 <= (w[0]+w[1])/2 <= context[1]+.4]
    flat=''.join(w[3] for w in local); full=left+target+right
    hits=list(_positions(flat,full))
    if len(hits)!=1 or not full:
        return None
    seq=[n for n,w in enumerate(local) for _ in w[3]]
    first=hits[0];a=first+len(left);b=a+len(target)
    # Don't recognize AI inside a word like "chair", even when the cue is cropped.
    if target.isascii() and not (_boundary(flat,a-1) and _boundary(flat,b)):
        return None
    core=local[seq[a]:seq[b-1]+1]; whole=local[seq[first]:seq[first+len(full)-1]+1]
    if (min(w[2] for w in core)<_MIN_TARGET or min(w[2] for w in whole)<.55
            or any(not -.10<=t[0]-s[1]<=.65 for s,t in zip(whole,whole[1:]))
            or core[0][0]<lo-.18 or core[-1][1]>hi+.18
            or not lo<=(core[0][0]+core[-1][1])/2<=hi):
        return None
    return core[0][0],core[-1][1]


def _neighbours(cues,index,lo,hi):
    if not 0<index<len(cues)-1:
        return None
    prev,following=cues[index-1],cues[index+1]
    if not all(isinstance(c,dict) and isinstance(c.get('text'),str) and len(c['text'])<=500
               and all(type(c.get(k)) in (int,float) and math.isfinite(c[k]) for k in ('start','end'))
               and c['start']<c['end'] for c in (prev,following)):
        return None
    if not (0<=lo-prev['end']<=.32 and 0<=following['start']-hi<=.32):
        return None
    prefix,suffix=_norm(prev['text'])[-2:],_norm(following['text'])[:2]
    if len(prefix)<2 or len(suffix)<2:
        return None
    return prefix,suffix,(max(prev['start'],lo-2.5),min(following['end'],hi+2.5))


def _technical_use(cues,index,a,b):
    """阿姨 is an ordinary noun. Two ASR votes alone are NOT a spelling rule."""
    cue=cues[index]; left,right=cue['text'][:a],cue['text'][b:]
    # Preserve actual punctuation: "阿姨，模型..." may be addressing a person.
    for offset in (-1,1):
        other=index+offset
        if not 0<=other<len(cues):
            continue
        row=cues[other]
        if not (isinstance(row,dict) and isinstance(row.get('text'),str)
                and all(type(row.get(k)) in (int,float) and math.isfinite(row[k]) for k in ('start','end'))
                and row['start']<row['end']):
            continue
        gap=cue['start']-row['end'] if offset<0 else row['start']-cue['end']
        if 0<=gap<=.32:
            if offset<0: left=row['text'][-20:]+left
            else: right+=row['text'][:20]
    left=''.join(left.split())[-24:];right=''.join(right.split())[:24]
    if re.search(r'我家|我们家|家里|邻居|亲戚|妈妈|亲妈|爸爸|舅舅|叔叔|家政|保洁|保姆|照顾|做饭|带孩子|这位|那位|这名|那名',
                 left+right):
        return False
    return bool(re.match(r'大?模型|算法|算力|芯片|智能体|语音识别|推理引擎',right)
                or re.search(r'生成式$|人工智能(?:的)?(?:英文)?(?:缩写|简称)(?:是|叫)?$',left))


def suggest_fixes(cues,terms,readings,*,supported_aliases=None):
    """Return at most one high-evidence spelling patch per cue; before is exact raw text."""
    if not isinstance(readings,(list,tuple)) or len(readings)!=2 or readings[0] is readings[1]:
        return []
    ws=[_words(r,i==0) for i,r in enumerate(readings)]
    if not all(ws):
        return []
    names,aliases,phonetic=_dictionary(terms,supported_aliases)
    fixes=[]
    for index,cue in enumerate(cues):
        if not isinstance(cue,dict) or not isinstance(cue.get('id'),str):
            continue
        text=cue.get('text');lo,hi=cue.get('start'),cue.get('end')
        if (not isinstance(text,str) or not 1<=len(text)<=500 or cue.get('original_text',text)!=text
                or not all(type(t) in (int,float) and math.isfinite(t) for t in (lo,hi)) or not 0<=lo<hi):
            continue
        safe=[]
        for a,b,name in _proposals(text,names,aliases,phonetic):
            if name=='AI' and text[a:b]=='阿姨' and not _technical_use(cues,index,a,b):
                continue
            left,right,target=_norm(text[:a]),_norm(text[b:]),_norm(name)
            if text.count(text[a:b])!=1:
                continue
            context=(lo,hi)
            if len(left)+len(right)<2:
                # ASR can put an abbreviation in its own cue. Require a real
                # word on *both* sides, contiguous on this scene's source clock,
                # and still bind the matched term itself to the middle cue.
                neighbour=_neighbours(cues,index,lo,hi)
                if not neighbour:
                    continue
                prefix,suffix,context=neighbour
                left,right=prefix+left,right+suffix
            hits=[_support(words,cue,left,target,right,context) for words in ws]
            if all(hits) and all(abs(x-y)<=.40 for x,y in zip(*hits)):
                safe.append(dict(cue=cue['id'],before=text,after=text[:a]+name+text[b:],terms=[name]))
        if len(safe)==1: fixes.extend(safe)
    return fixes
