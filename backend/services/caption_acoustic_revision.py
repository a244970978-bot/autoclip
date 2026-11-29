"""Two staggered, unprompted local original-audio reads, *before* editorial selection.

This is a private revision proposal, never a transcript writer. Agreement between two
contexts of one recognizer is not ground truth. Lexical changes need human review; only
explicit equivalent written forms can be proposed for a scoped automatic copy.
"""
from collections import Counter
import math
from pathlib import Path
import re
import sys
import unicodedata

from backend.services.editorial_hearing import HearingSession
from backend.services.final_caption_alignment import signature
from backend.services.local_captions import CaptionError, digest

VERSION = 'source_acoustic_revision_1'
MODEL = 'whisper_small_local_two_contexts'
# Version 1 = the historical pinned small pipeline. Never rewrite a v1 receipt in place.
MODEL_REVISIONS = {'small': '536b0662742c02347bc0e980a01041f333bce120',
                   'large-v3': 'edaa852ec7e145841d8ffdb056a99866b5f0a478'}
LARGE_MODEL = 'whisper_large_v3_local_two_contexts'
LARGE_VERSION = 'source_acoustic_revision_2'


def model_binding(name):
    if name == 'small':
        return {'version': VERSION, 'model': MODEL}
    if name == 'large-v3':
        return {'version': LARGE_VERSION, 'model': LARGE_MODEL,
                'model_name': name, 'model_revision': MODEL_REVISIONS[name]}
    raise CaptionError('model_unavailable')


STATES = ('unchanged', 'protected_manual', 'review', 'proposed')
EQUIVALENTS = {'其它': '其他', '帐单': '账单', '帐本': '账本', '帐户': '账户', '帐号': '账号'}
CRITICAL = re.compile(r'[a-zA-Z0-9+%‰￥¥$零〇一二两三四五六七八九十百千万亿兆负正不没未非否无仅只必限条件]|'
                      r'名字|品牌|科技|集团|公司|大学|医院|先生|女士|老师|教授|董事|经理|主任|总裁')
MIN_P, MEAN_P = .55, .80


def _number(x):
    return type(x) in (float, int) and math.isfinite(x)


def _form(t):
    t = unicodedata.normalize('NFKC', t)
    if sys.platform == 'darwin':
        from backend.services.local_emphasis import simplified
        t = simplified(t)
    return ''.join(c for c in t if c.isalnum() or c in '%‰+-.$￥¥')


def _binding(data, model_name):
    rows, duration = data['cues'], data['info']['duration']
    if not _number(duration) or not 0 < duration <= 86400 or not rows or len(rows) > 120000:
        raise ValueError('invalid transcript scope')
    if not all(re.fullmatch(r'[a-f0-9]{64}', data[k]) for k in ('source_sha256','subtitle_sha256')):
        raise ValueError('invalid source binding')
    ids = set(); last = 0
    for c in rows:
        if (not isinstance(c['id'],str) or c['id'] in ids or
            not all(_number(x) for x in (c['start'],c['end'])) or
            not 0 <= last <= c['start'] < c['end'] <= duration or
            not isinstance(c['text'],str) or not c['text'] or len(c['text']) > 2000):
            raise ValueError('invalid source cue')
        ids.add(c['id']); last = c['start']
    return {**model_binding(model_name),
            **{k: data[k] for k in ('source_sha256','subtitle_sha256')},
            'cue_hash': signature([[c['id'],c['start'],c['end'],c['text'],c.get('original_text',c['text'])]
                                   for c in rows])}


def windows(duration):
    """20s stride, five seconds of nearby audio on each side, second grid offset by 10s."""
    groups = []
    for offset in (0., -10.):
        group = []
        while offset < duration:
            win = (round(max(0.,offset-5),6), round(min(duration,offset+25),6))
            if win[0] < win[1] and win not in group: group.append(win)
            offset += 20
        groups.append(group)
    return groups


def _best(group, c, duration):
    a,b = c['start'],c['end']
    good = [w for w in group if w[0] <= a and w[1] >= b]
    def margin(w):
        # At the physical source boundaries there is no further context to request.
        return min(a-w[0] if w[0] else 60., w[1]-b if w[1] < duration else 60.)
    return max(good,key=margin) if good else None


def _words(raw,a,b):
    if not isinstance(raw,list) or len(raw)>2200: raise ValueError('invalid local decode')
    out = []; prior = a - .002
    for w in raw:
        x,y,p = w['start'],w['end'],w['prob']
        if (not all(map(_number,(x,y,p))) or not a-.002 <= x < y <= b+.002
            or x < prior-.002 or not 0 <= p <= 1 or not isinstance(w['text'],str)
            or not w['text'] or len(w['text']) > 600):
            raise ValueError('invalid timed word')
        out.append({'text':w['text'],'start':x,'end':y,'prob':p}); prior=x
    return out


def _part(win, raw, cue):
    a,b=cue['start'],cue['end']
    inside=[w for w in raw if a <= (w['start']+w['end'])/2 < b and _form(w['text'])]
    return {'start':win[0],'end':win[1], 'words':inside, 'reading':''.join(w['text'] for w in inside)}


def _compare(cue, evidence, overlap, registered):
    base = {'id':cue['id'],'start':cue['start'],'end':cue['end'],'before':cue['text']}
    def result(status,reason,**extra):
        return dict(base,status=status,reason=reason,**extra)
    if cue.get('original_text',cue['text']) != cue['text'] or cue.get('manually_reviewed') is True:
        return result('protected_manual','preserve_revision')
    if overlap: return result('review','overlapping_source_cues')
    if not evidence: return result('review','no_distinct_cover')
    base['evidence'] = {'windows': evidence}
    words = [x['words'] for x in evidence]
    if any(not ws for ws in words):return result('review','insufficient_audio')
    forms = [_form(x['reading']) for x in evidence]
    if (not forms[0] or forms[0]!=forms[1]):return result('review','different_readings')
    times = []
    for ws in words:
        if (ws[0]['start'] < cue['start']-.14 or ws[-1]['end'] > cue['end']+.14 or
            ws[0]['start']>cue['start']+.75 or ws[-1]['end']<cue['end']-.75):
            return result('review','uncertain_edges')
        chars = [(w['start'],w['end'],w['prob']) for w in ws for _ in _form(w['text'])]
        if not chars or min(v[2] for v in chars)<MIN_P or sum(v[2] for v in chars)/len(chars)<MEAN_P:
            return result('review','low_confidence')
        times.append(chars)
    if (len(times[0])!=len(times[1]) or
        any(abs((a+b-c-d)/2)>.28 for (a,b,_),(c,d,_) in zip(*times))):
        return result('review','timing_disagreement')
    old = _form(cue['text']); new = forms[0]
    if old==new:return result('unchanged','two_reads_agree')
    if (registered or CRITICAL.search(old) or CRITICAL.search(new)):
        return result('review','protected_content')
    after=cue['text']
    for orig, replacement in EQUIVALENTS.items():after=after.replace(orig,replacement)
    if after!=cue['text'] and _form(after)==new:
        return result('proposed','equivalent_written_form',after=after)
    # Evidence is only an ASR suggestion; no 'after' to apply for meaning-bearing substitutions.
    return result('review','lexical_change_needs_listener')


def build_revision(video,data,run,*,progress=None,terms=None,decoder=None,checkpoint=None,model_name='small'):
    """Return a report; never change media, original captions, or active project. progress(done,total).
    Optional checkpoint(done,total) is a write-only notification, not trusted text to resume from.
    decoder(window_start,window_end) is solely a synthetic test seam; production uses pinned Whisper.
    """
    binding=_binding(data,model_name); duration=data['info']['duration']; cues=data['cues']
    path=Path(video)
    if not path.is_file() or digest(path)!=binding['source_sha256']:raise CaptionError('source_changed')
    session=HearingSession(path,data,run,decoder=decoder,terms=terms,model_name=model_name)
    bank=tuple(dict.fromkeys(_form(s) for s in session.terms if isinstance(s,str) and len(s)>=2))
    groups=windows(duration); todo=list(dict.fromkeys(groups[0]+groups[1]))
    reads={}; total=len(todo); nwords=0
    if progress:progress(0,total)
    for i,(a,b) in enumerate(todo,1):
        reads[a,b]=_words(session.decoder(a,b),a,b); nwords+=len(reads[a,b])
        if progress:progress(i,total)
        if checkpoint:checkpoint(i,total)
    if not nwords: raise CaptionError('empty_subtitles')
    out=[]
    for i,c in enumerate(cues):
        overlap=(i>0 and cues[i-1]['end']>c['start']) or (i+1<len(cues) and cues[i+1]['start']<c['end'])
        pair=[_best(group,c,duration) for group in groups]
        evidence=None
        if all(pair) and max(abs(a-b) for a,b in zip(*pair))>=1.:
            evidence=[_part(w,reads[w],c) for w in pair]
        texts=[_form(c['text'])]+([_form(w['reading']) for w in evidence] if evidence else [])
        registered=any(k in t for k in bank for t in texts)
        row=_compare(c,evidence,overlap,registered);out.append(row)
    if digest(path)!=binding['source_sha256']:raise CaptionError('source_changed')
    counts=Counter(r['status'] for r in out)
    report={**binding,'coverage':{'source_duration':duration,'windows_planned':total,'windows_decoded':total,
                                'cues':len(cues)},'rows':out,
            'counts':{k:counts[k] for k in STATES}}
    report['checksum']=signature(report)
    return report


def valid_revision(receipt,data,*,expected_model='small'):
    """Validate source text/times, planned grids, per-word evidence, allowed edits and totals."""
    try:
        if (not isinstance(receipt,dict) or any(receipt.get(k)!=v for k,v in _binding(data,expected_model).items())
                or (expected_model=='small' and ('model_revision' in receipt or 'model_name' in receipt))):return False
        if receipt['checksum']!=signature({k:v for k,v in receipt.items() if k!='checksum'}):return False
        duration=data['info']['duration'];groups=windows(duration);total=len(set(groups[0]+groups[1]))
        cues=data['cues'];rows=receipt['rows']
        if (len(rows)!=len(cues) or receipt['coverage']!={'source_duration':duration,'windows_planned':total,
             'windows_decoded':total,'cues':len(cues)}):return False
        for i,(r,c) in enumerate(zip(rows,cues)):
            ev=r.get('evidence',{}).get('windows')
            pair=[_best(g,c,duration) for g in groups]
            if ev is not None:
                if not all(pair) or max(abs(a-b) for a,b in zip(*pair))<1. or len(ev)!=2:return False
                for w,win in zip(ev,pair):
                    if (w['start'],w['end'])!=win or _part(win,_words(w['words'],*win),c)!=w:return False
            overlap=(i>0 and cues[i-1]['end']>c['start']) or (i+1<len(cues) and cues[i+1]['start']<c['end'])
            if r!=_compare(c,ev,overlap,r['reason']=='protected_content'):return False
        counts=Counter(r['status'] for r in rows)
        return receipt['counts']=={k:counts[k] for k in STATES}
    except (ValueError,TypeError,IndexError,KeyError,OverflowError,AttributeError):return False
