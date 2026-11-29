"""Re-audit frozen edits from aligned, unprompted local reads. Never pick keywords after hearing.

No media or decoder is opened by this module. "stable_script" describes a possible
independent wording of the anchor, not attested speech or an edited subtitle. Only
an accepted in-cut anchor may go to the ordinary separate semantic and playback checks.
"""
from collections import Counter
from copy import deepcopy
from math import isfinite
import re

from backend.services import editorial_hearing as h
from backend.services.final_caption_alignment import signature


def _number(x):
    return type(x) in (float,int) and isfinite(x)


def validated_windows(windows):
    if (not isinstance(windows,list) or len(windows)!=2
            or not all(isinstance(v,dict) for v in windows)):
        raise ValueError('two input windows required')
    identity=[]
    for w in windows:
        a,b=w.get('start'),w.get('end')
        if (w.get('hinted') is not False or not _number(a) or not _number(b) or not 0<=a<b
                or not isinstance(w.get('words'),list) or len(w['words'])>2200):
            raise ValueError('invalid read window')
        prev=a-.001
        for word in w['words']:
            x,y,p=(word.get(k) for k in ('start','end','prob'))
            if (not all(map(_number,(x,y,p))) or not a-.001<=x<y<=b+.001 or x<prev-.001
                    or not 0<=p<=1 or not isinstance(word.get('text'),str) or not 0<len(word['text'])<=600):
                raise ValueError('invalid word clock')
            prev=x
        identity.append((a,b))
    if identity[0]==identity[1]:raise ValueError('duplicate read window')
    return windows


def _stable(views):
    if views[0][0]!=views[1][0] or len(views[0][0])<2:return False
    # Only compare independently observed characters, keeping times and probabilities.
    # This is not a confidence or CER score; it cannot authorize a lexical replacement.
    for i in (0,1):
        marks=views[i][1]
        if (not marks or min(v[2] for v in marks)<.55 or sum(v[2] for v in marks)/len(marks)<.80):return False
    return all(abs(a[0]-b[0])<=.30 and abs(a[1]-b[1])<=.30 for a,b in zip(views[0][1],views[1][1]))


def _proof_spelling(term,status,windows,working,spans,fold):
    """Normalize *only* an in-cut immutable word's equivalent surface for each read.

    A canonical target that was already equal needs no rewrite. A real unit, operator,
    name change, dropped number, or token that contains additional speech is not eligible.
    Keep every nonempty token's original clock rather than assigning clocks to new letters.
    """
    if status.get('status')!='confirmed_here':return
    times=status.get('times')
    if not isinstance(times,list) or len(times)!=2:return
    for i,(win,span) in enumerate(zip(windows,times)):
        if not isinstance(span,(list,tuple)) or len(span)!=2:return
        x,y=span
        if not h._kept(x,y,spans):return
        tokens=win['words'];ix=[n for n,v in enumerate(tokens) if x-1e-6<=v['start'] and v['end']<=y+1e-6]
        if not ix or ix!=list(range(ix[0],ix[-1]+1)):return
        chosen=[tokens[n] for n in ix]
        if abs(chosen[0]['start']-x)>1e-6 or abs(chosen[-1]['end']-y)>1e-6:return
        raw=''.join(v['text'] for v in chosen)
        if fold(raw)!=fold(term) or h.normalize(raw)==h.normalize(term):continue
        # The audit can recover equivalent formatting, but cannot replace a word by its
        # phonetic spelling. Even affirmative evidence never invents a different identifier.
        parts=[fold(v['text']) for v in chosen]
        if (not all(parts) or ''.join(parts)!=fold(term)
                or h.normalize(''.join(parts))!=h.normalize(term)):continue
        for n,t in zip(ix,parts):working[i][n]=dict(working[i][n],text=t)



MAX_NAMES=12


def registered_context(rows, context_cues, cuts, windows, terms, aliases=None, revision=None):
    """Bounded diagnostic for stored spellings and known mistakes; never amend captions.

    Candidate cuts can contain thousands of source words, but a single hearing anchor is
    bounded. Names across neighboring caption rows retain their real multi-row interval;
    no inferred per-character timestamps or neighboring cut substitutions.
    """
    from backend.services.contextual_terms import diagnose_term,orthographic
    alias=dict(aliases or {})
    names=list(dict.fromkeys(t for t in terms if isinstance(t,str) and 2<=len(t)<=60))
    variants={n:tuple(dict.fromkeys(orthographic(x) for x in (n,*[w for w,t in alias.items() if t==n]) if x)) for n in names}
    # Match registered ASCII names only as whole identifiers, not "AI" inside "OpenAI".
    raw=[];owner=[]
    for i,c in enumerate(rows):
        f=orthographic(c['text']);raw.append(f);owner.extend([i]*len(f))
    txt=''.join(raw);targets=[];seen=set()
    for name,forms in variants.items():
        for word in forms:
            start=0
            while word and (a:=txt.find(word,start))>=0:
                b=a+len(word);start=a+1
                if ((a and re.fullmatch('[a-z0-9]',word[0]) and re.fullmatch('[a-z0-9]',txt[a-1]))
                        or (b<len(txt) and re.fullmatch('[a-z0-9]',word[-1]) and re.fullmatch('[a-z0-9]',txt[b]))):continue
                i,j=owner[a],owner[b-1];key=(name,i,j)
                if key in seen:continue
                seen.add(key);targets.append((name,i,j,word!=orthographic(name)))
    msg={'version':1,'status':'no_targets' if not targets else 'checked','total':len(targets),'items':[],'gate_ok':True}
    if not targets:return msg,None
    if len(targets)>MAX_NAMES:msg.update(status='truncated',gate_ok=False)
    try:
        validated_windows(windows);spans=h._spans(cuts);working=deepcopy([w['words'] for w in windows])
        for name,i,j,is_alias in targets[:MAX_NAMES]:
            source=rows[i:j+1]
            target=source[0] if i==j else dict(id='interval:'+signature([q['id'] for q in source])[:20],start=source[0]['start'],end=source[-1]['end'],text=''.join(q['text'] for q in source))
            outcome=diagnose_term(name,target,context_cues,windows,kept_spans=spans,aliases=alias,
                                  registered_terms=names,origin='registered',revision=revision)
            q={k:outcome[k] for k in ('status','times','nearby_cue_ids','suggestion')}
            q.update(cue_id=source[0]['id'],term=name,source=[target['start'],target['end']])
            msg['items'].append(q)
            # Even if the sound supports the supplied correct term, the retained subtitle
            # still says the *wrong* spelling until the user confirms a new revision.
            if q['status']!='confirmed_here' or is_alias:msg['gate_ok']=False
            if not is_alias:_proof_spelling(name,outcome,windows,working,spans,orthographic)
    except (ValueError,KeyError,TypeError,IndexError):
        return dict(msg,status='unavailable',gate_ok=False),None
    return msg,working


def inspect_anchor(keywords, rows, context_cues, cuts, windows, terms, *, aliases=None, revision=None):
    from backend.services.contextual_terms import diagnose_term,orthographic
    validated_windows(windows)
    if (not rows or not cuts or any(not (v['start']<=rows[0]['start'] and rows[-1]['end']<=v['end']) for v in windows)):
        raise ValueError('uncovered anchor')
    spans=h._spans(cuts);raw=[v['words'] for v in windows]
    views=[h._view(words,rows,cuts) for words in raw]
    out={'eligible':False,'stable_script':_stable(views),'reason':'no_fixed_words','term_states':{},
         'fixed_terms':0,'distinct_target_occurrences':0,'local_hypothesis':None}
    if out['stable_script']:
        out['local_hypothesis']=views[0][0]  # local only, not a caption/correction.
    if keywords is None:return out
    txt,literals=h._literals(keywords,rows,terms)
    # Map a guarded acronym back to its source spelling; quantities/logic retain the
    # original dedicated matcher even when not suitable as lexical names.
    catalogue={h.normalize(t):t for t in (*keywords,*terms) if isinstance(t,str) and t.strip()}
    names={h.normalize(t) for t in terms if isinstance(t,str)}
    named,working=registered_context(rows,context_cues,cuts,windows,terms,aliases,revision)
    working=working or deepcopy(raw);counts=Counter();checked=0;unresolved_names=0
    for word,a,b in dict.fromkeys(literals):
        if word not in catalogue:continue
        relevant=[v for v in rows if a<=v['start'] and v['end']<=b]
        if not relevant:raise ValueError('missing frozen source rows')
        target=(relevant[0] if len(relevant)==1 else
                dict(id='interval:'+signature([v['id'] for v in relevant])[:20],start=a,end=b,text=''.join(v['text'] for v in relevant)))
        result=diagnose_term(catalogue[word],target,context_cues,windows,kept_spans=spans,
                             origin='registered' if word in names else 'candidate',revision=revision,registered_terms=terms)
        counts[result['status']]+=1;checked+=1
        if word in names and result['status']!='confirmed_here':unresolved_names+=1
        _proof_spelling(catalogue[word],result,windows,working,spans,orthographic)
    views=[h._view(v,rows,cuts) for v in working]
    result=h._judge(txt,literals,views,spans,working) if all(v[0] for v in views) else 'audio_unavailable'
    if result in ('audio_unavailable','keyword_mismatch','keyword_uncertain'):
        result=h._edge_reason(literals,views,working,spans) or result
    if result=='matched' and (unresolved_names or not named['gate_ok']):result='keyword_uncertain'
    return dict(out,eligible=result=='matched',reason=result,reads=sum(bool(x[0]) for x in views),
                term_states=dict(counts),fixed_terms=len(keywords),distinct_target_occurrences=checked,
                equivalence_applied=working!=raw,work_hash=signature(working),named_context=named)


def as_hearing(chapter,data,keywords,model,evaluated):
    anchors=h.anchor_rows(chapter,data)
    if model not in ('small','large-v3') or set(evaluated)!=set(anchors):raise ValueError('invalid hearing field')
    outcomes={k:{**h._times(v),'key_count':len(keywords[k]),'reads':evaluated[k]['reads'],
                 'reason':evaluated[k]['reason'],'passed':evaluated[k]['eligible'],'named_context':evaluated[k]['named_context']} for k,v in anchors.items()}
    passed=all(v['passed'] for v in outcomes.values())
    r=dict(h._binding(chapter,data,anchors,keywords),matcher_revision=h.MATCHER_REVISION,model=model,
           model_revision='local_small_pinned' if model=='small' else 'edaa852ec7e145841d8ffdb056a99866b5f0a478',
           passed=passed,reason='matched' if passed else 'anchor_rejected',anchors=outcomes,keywords=keywords,
           local_surface_policy='source_bound_orthography_1',evidence_hash=signature({k:v['work_hash'] for k,v in evaluated.items()}))
    r['checksum']=signature(r)
    if not h.bound_hearing(r,chapter,data,keywords=keywords):raise ValueError('hearing receipt not bound')
    return r


def finish_frozen(report,data,frozen,call,progress=lambda *x:None):
    """Independent context/final review only; no alternate hook, word selection or full-film pass.

    frozen[cid] = (original keyword map or None, exact precomputed acoustic receipt or None).
    The field must match completely before any model is asked to decide.
    """
    from backend.services.editorial_openings import valid_opening,request_hash
    from backend.services.editorial_preselection import (_binding as review_binding, _review, _field, _stamp, _words, verified, POLICY)
    from backend.services.editorial_finalists import rank_finalists
    from backend.services.local_captions import CaptionWorkspace
    chapters=report['chapters'];req=report['editing_request']
    ids=[c['id'] for c in chapters]
    if (not 1<=len(ids)<=30 or len(ids)!=len(set(ids)) or set(ids)!=set(frozen) or not request_hash(req)
            or report.get('reading',{}).get('reused') is not False):raise ValueError('frozen field changed')
    for c in chapters:
        if not valid_opening(c,req) or CaptionWorkspace._preview_draft(data,report,c) is None:raise ValueError('edit not validated')
        words,r=frozen[c['id']]
        if words is None:
            if r is not None:raise ValueError('unbound speech')
        elif (_words(words,h.anchor_rows(c,data))!=words or not h.bound_hearing(r,c,data,keywords=words)
              or r.get('model')!='large-v3'):raise ValueError('speech does not match frozen edit')
    eligible=[];out=[];heard=0;pos={c['id']:i for i,c in enumerate(data['cues'])}
    for i,c in enumerate(chapters):
        progress(i,len(chapters),'frozen_hearing');words,receipt=frozen[c['id']]
        if words is None:
            r=dict(review_binding(data,c,req),passed=False,context_passed=False,status='keywords_unconfirmed',
                   audio=None,reason='此剪序原先未锁定可核验的关键词；没有在回听后补挑。')
        else:
            def route(s,p,**kw):
                if p.get('stage')=='preselection_keywords' and 'retry' not in p:return words
                if p.get('stage')!='heard_context':raise ValueError('unexpected inference during frozen hearing')
                return call(s,p,**kw)
            r=_review(data,c,req,route,lambda _c,_k:receipt,pos,lambda:progress(i,len(chapters),'hearing_context'))
            if h.valid_hearing(receipt,c,data,keywords=words):heard+=1
        r['seal']=_stamp(r);item=dict(c,preselection_review=r);out.append(item)
        if verified(item,data,req):eligible.append(item)
    ranking=rank_finalists(eligible,data['cues'],call,editing_request=req)
    ranking.update(hearing_policy=POLICY,field=_field(eligible));ranking['seal']=_stamp(ranking)
    return dict(report,chapters=out,hearing_model='large-v3',hearing_policy=POLICY,keyword_policy='salient_terms_v2',
                hearing_summary=dict(attempted=len(chapters),audio_passed=heard,qualified=len(eligible)),
                final_review=ranking,recommended=None,selection=dict(report['selection'],eligible=len(eligible)))


def covering_pair(rows, grid_reads, duration, *, before=1.5, after=1.5):
    """Pick two longer decodes on geometry alone, not on which reading agrees with a term.

    Return None when both grids do not cover the entire unchanged anchor plus flanks.
    The private caller is responsible for binding the complete grid to this source/model.
    """
    a,b=rows[0]['start'],rows[-1]['end']
    if not all(map(_number,(a,b,duration,before,after))) or not 0<=a<b<=duration or min(before,after)<0:
        raise ValueError('invalid original scope')
    keys=set();groups={'grid1':[],'grid2':[]}
    for v in grid_reads:
        g=v['grid'];lo,hi=v['interval']
        if g not in groups or not _number(lo) or not _number(hi) or not 0<=lo<hi<=duration+.001 or (g,lo,hi) in keys:
            raise ValueError('invalid source grids')
        keys.add((g,lo,hi))
        if lo<=max(0,a-before)+1e-6 and hi>=min(duration,b+after)-1e-6:
            groups[g].append(v)
    def margin(v):
        lo,hi=v['interval']
        return min(a-lo if lo>0 else 210,hi-b if hi<duration-.001 else 210)
    options=[(u,v) for u in groups['grid1'] for v in groups['grid2']
             if max(abs(l-r) for l,r in zip(u['interval'],v['interval']))>=.75]
    if not options:return None
    # Unique after tie breaking; depends only on which audio regions were decoded.
    selected=min(options,key=lambda p:(-min(map(margin,p)),-sum(map(margin,p)),*p[0]['interval'],*p[1]['interval']))
    return validated_windows([{'start':v['interval'][0],'end':v['interval'][1],
                               'hinted':v['hinted'],'words':v['words']} for v in selected])


def valid_named_context(v):
    """Validate optional bounded metadata. Its absence in an older receipt is not a pass claim."""
    try:
        if (not isinstance(v,dict) or v['version']!=1 or type(v['gate_ok'])!=bool
                or type(v['total'])!=int or not 0<=v['total'] or not isinstance(v['items'],list)
                or len(v['items'])>min(MAX_NAMES,v['total'])):return False
        status=v['status']
        if status=='no_targets':return v['total']==0 and not v['items'] and v['gate_ok']
        if (status not in ('checked','unavailable','truncated') or v['total']<1 or
            (status=='checked' and len(v['items'])!=v['total']) or
            (status=='truncated' and not (v['total']>MAX_NAMES and len(v['items'])==MAX_NAMES)) or
            (status!='checked' and v['gate_ok'])):return False
        allowed={'confirmed_here','nearby_time','clipped','phonetic_review','ambiguous','unstable','no_evidence'}
        for q in v['items']:
            times=q['times'];near=q['nearby_cue_ids'];source=q['source'];suggest=q['suggestion']
            if (not isinstance(q['cue_id'],str) or not q['cue_id'] or not isinstance(q['term'],str)
                or not 2<=len(q['term'])<=60 or q['status'] not in allowed or not isinstance(near,list)
                or not all(isinstance(x,str) and x for x in near) or not isinstance(times,list) or len(times) not in (0,2)
                or any(not isinstance(t,(list,tuple)) or len(t)!=2 or not all(map(_number,t)) or not 0<=t[0]<t[1]
                       for t in [source,*times])
                or (v['gate_ok'] and q['status']!='confirmed_here')):return False
            if q['status']=='confirmed_here' and (len(times)!=2 or any(not source[0]-1e-6<=a<b<=source[1]+1e-6 for a,b in times)):return False
            if suggest is not None and (not isinstance(suggest,dict) or suggest.get('cue_id')!=q['cue_id']
                    or not all(isinstance(suggest.get(k),str) and len(suggest[k])<=6000 for k in ('before','after'))
                    or q['status']!='confirmed_here'):return False
        return True
    except (TypeError,ValueError,KeyError):return False
