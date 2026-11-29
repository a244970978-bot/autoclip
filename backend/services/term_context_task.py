"""Explicit, bounded review of named terms. Never a transcription, edit, approval or export."""
import re

from backend.services.caption_term_review import vocabulary
from backend.services.final_caption_alignment import signature
from backend.services.local_captions import CaptionError

MODELS=('small','large-v3')


def validate(data, revision, items, model):
    from backend.services.contextual_terms import orthographic
    if model not in MODELS:raise CaptionError('model_unavailable')
    if revision!=data['revision'] or data['status']!='ready':raise CaptionError('revision_conflict')
    if not isinstance(items,list) or not 1<=len(items)<=4:raise CaptionError('invalid_subtitles')
    cues={c['id']:c for c in data['cues']}
    out=[]; seen=set()
    for item in items:
        if not isinstance(item,dict) or set(item)!={'cue_id','term'}:raise CaptionError('invalid_subtitles')
        cid=item['cue_id'];term=item['term']
        if (not isinstance(cid,str) or cid not in cues or not isinstance(term,str)
                or not 2<=len(term.strip())<=32 or not all(ch.isalnum() or ch in ' -·.' for ch in term)
                or sum(ch.isalnum() for ch in orthographic(term))<2 or not any(ch.isalpha() for ch in term) or (cid,term.strip()) in seen):raise CaptionError('invalid_subtitles')
        seen.add((cid,term.strip()));out.append({'cue_id':cid,'term':term.strip()})
    a=min(cues[i['cue_id']]['start'] for i in out); b=max(cues[i['cue_id']]['end'] for i in out)
    if not (0<=a<b<=data['info']['duration'] and b-a<=20):raise CaptionError('analysis_range')
    return out,a,b


def bounds(a,b,duration):
    # Share the two unprompted context reads across adjacent targets. Never scan the film.
    short=(max(0.,a-17),min(duration,b+17)); wide=(max(0.,a-26),min(duration,b+26))
    if short==wide:short=(max(0.,a-2),min(duration,b+2))
    return [tuple(round(x,6) for x in s) for s in (short,wide)]


def term_parts(term):
    # Decide the pieces from the requested spelling, never from a decoder result.
    # A supported part is a listening aid, not a vote for the complete name.
    from backend.services.studio.cjk_segment import break_units
    from backend.services.contextual_terms import orthographic
    strokes=[]
    for group in re.findall(r'[A-Za-zＡ-Ｚａ-ｚ0-9０-９]+|[\u3400-\u9fff]+',term):
        if re.match(r'[\u3400-\u9fff]',group):strokes.extend(break_units(group))
        else:strokes.append(group)
    whole=orthographic(term)
    out=list(dict.fromkeys(p for p in strokes if 2<=len(orthographic(p))<len(whole) and not p.isdecimal()))
    return out[:6]


def build(project,data,job,run,*,decoder=None,progress=lambda *_:None):
    from backend.services.contextual_terms import diagnose_term
    from backend.services.term_sound_hint import sound_location_hint
    from backend.services.caption_acoustic_revision import MODEL_REVISIONS
    from backend.services.editorial_hearing import HearingSession
    p=job['term_request'];model=p['model']
    items,a,b=validate(data,p['revision'],p['items'],model)
    names,aliases=vocabulary(project/'metadata')
    windows=bounds(a,b,data['info']['duration'])
    if max(abs(x-y) for x,y in zip(*windows))<.75:raise CaptionError('analysis_range')
    decode=decoder or HearingSession(project/'raw/input.mp4',data,run,model_name=model,terms=()).decoder
    readings=[]
    for i,(lo,hi) in enumerate(windows):
        progress(i,2);words=decode(lo,hi)
        if not isinstance(words,list) or len(words)>3000:raise CaptionError('worker_failed')
        readings.append({'start':lo,'end':hi,'hinted':False,'words':words})
    cues=[c for c in data['cues'] if c['end']>windows[1][0] and c['start']<windows[1][1]]
    byid={c['id']:c for c in cues}; entries=[]
    for item in items:
        cue=byid[item['cue_id']];term=item['term']
        r=diagnose_term(term,cue,cues,readings,aliases=aliases,registered_terms=names,origin='registered' if term in names else 'candidate',
                        revision=data['revision'])
        # Display only local readings of this row; surrounding audio remains available for manual listening.
        heard=[''.join(w['text'] for w in v['words'] if cue['start']-.12<=(w['start']+w['end'])/2<cue['end']+.12)[:480] for v in readings]
        parts=[];sound_hint=None
        if r['status']!='confirmed_here':
            # A separate, optional seek marker has no effect on the exact-word verdict or spelling.
            sound_hint=sound_location_hint(term,cue,readings,registered_terms=names)

            for part in term_parts(term):
                sub=diagnose_term(part,cue,cues,readings,origin='candidate',revision=data['revision'])
                parts.append({'part':part,'status':sub['status'],'times':sub['times']})
        entries.append(dict(parts=parts,sound_hint=sound_hint,cue_id=cue['id'],term=term,source=[cue['start'],cue['end']],heard=heard,verdict=r))
    progress(2,2)
    out=dict(version=2,model_revision=MODEL_REVISIONS[model],project=data['id'],job=job['id'],source=data['source_sha256'],sub=data['subtitle_sha256'],
             revision=data['revision'],model=model,lexicon=signature([names,aliases]),windows=windows,items=entries)
    out['checksum']=signature(out);return out


def checked(workspace,data,jid):
    from backend.services.caption_acoustic_revision import MODEL_REVISIONS
    from backend.services.editorial_read_cache import _dir
    import json,os,stat
    if not isinstance(jid,str) or not re.fullmatch('[a-f0-9]{32}',jid):raise CaptionError('not_found')
    j=next((v for v in data['jobs'] if v['id']==jid and v['kind']=='term_context'),None)
    if not j or j.get('status')!='completed' or j.get('subtitle_sha256')!=data['subtitle_sha256']:raise CaptionError('revision_conflict')
    project=workspace.path(data['id']);req=j['term_request']
    try:
        with _dir(project.parent.parent) as rt,_dir('projects',rt) as ps,_dir(data['id'],ps) as pr,_dir('metadata',pr) as meta,_dir('job-'+jid,meta) as folder:
            fd=os.open('term-context.json',os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW,dir_fd=folder)
            with os.fdopen(fd,'rb') as f:
                st=os.fstat(f.fileno());assertion=stat.S_ISREG(st.st_mode) and st.st_size<=512*1024
                if not assertion:raise ValueError
                r=json.loads(f.read(512*1024+1))
        names,aliases=vocabulary(project/'metadata')
        if (not isinstance(r,dict) or r.get('checksum')!=j.get('term_checksum')
                or r['checksum']!=signature({k:v for k,v in r.items() if k!='checksum'})
                or r.get('version') not in (1,2)
                or (r['version']==2 and r.get('model_revision')!=MODEL_REVISIONS[req['model']])
                or (r['version']==1 and ('model_revision' in r or any('sound_hint' in e for e in r['items'])))
                or any(r[k]!=v for k,v in dict(project=data['id'],revision=data['revision'],job=jid,
                    sub=data['subtitle_sha256'],source=data['source_sha256'],model=req['model'],lexicon=signature([names,aliases])).items())
                or req['revision']!=r['revision'] or req['items']!=[{k:e[k] for k in ('cue_id','term')} for e in r['items']]):raise ValueError
        if r['version']==2:
            # Old v1 reports have no model-revision claim or sound-only field.
            from backend.services.contextual_terms import _range,_in
            if len(r['windows'])!=2:raise ValueError
            for e in r['items']:
                h=e['sound_hint']
                if h is None:continue
                if (not isinstance(h,dict) or set(h)!={'kind','review_only','spelling_confirmed','times'}
                    or h['kind']!='same_sound_near_cue' or h['review_only'] is not True or h['spelling_confirmed'] is not False
                    or e['verdict']['status']=='confirmed_here' or len(h['times'])!=2):raise ValueError
                times=[_range(*span) for span in h['times']]
                if not all(_in(w,*t) for w,t in zip(r['windows'],times)):raise ValueError
                a,b=_range(*e['source'])
                if (max(abs(x-y) for x,y in zip(*times))>.35 or
                    any(y<=a or x>=b or x<a-1.25 or y>b+1.25 for x,y in times)):raise ValueError
        from backend.services.term_source_stamp import capture
        if r.get('source_stamp') != capture(project):raise ValueError
        return r
    except (OSError,ValueError,TypeError,KeyError,AttributeError,RecursionError) as ex:raise CaptionError('revision_conflict') from ex
