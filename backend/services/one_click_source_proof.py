"""Whole-source audio first. Never edit captions from machine evidence; no remote backends."""
from bisect import bisect_left,bisect_right
import re

from backend.services.caption_acoustic_revision import build_revision,valid_revision
from backend.services.caption_proof_workspace import MAX_REPORT,proof_carrier,read_proof
from backend.services.caption_term_review import vocabulary
from backend.services.local_captions import CaptionError,atomic,digest


def find_source_proof(project,data,*,model_name='small'):
    seen=set()
    for j in reversed(data.get('jobs',[])):
        if not isinstance(j,dict) or not isinstance(j.get('id'),str) or not re.fullmatch(r'[a-f0-9]{32}',j['id']):continue
        if (not proof_carrier(j) or (j.get('proof_model','small') if j.get('kind')=='proofread' else j.get('hearing_model','small'))!=model_name or j.get('status')!='completed' or j.get('subtitle_sha256')!=data['subtitle_sha256']
                or j.get('id') in seen):continue
        jid=j['id'];seen.add(jid)
        try:
            proof=read_proof(project,data,jid)
            if model_name=='large-v3':
                # Standalone legacy V3 comparisons do not save a glossary fingerprint. Their
                # neutral audio remains reusable only when the *current* protected vocabulary
                # would give exactly the same row decisions, including proposals and manual edits.
                from backend.services.caption_acoustic_revision import _compare,_form
                names,_=vocabulary(project/'metadata');bank=[_form(n) for n in names if len(n)>=2]
                cues=data['cues']
                for i,(c,r) in enumerate(zip(cues,proof['rows'],strict=True)):
                    ev=r.get('evidence',{}).get('windows')
                    observed=[_form(c['text'])]+[_form(w['reading']) for w in ev or []]
                    protected=any(k in val for k in bank for val in observed)
                    overlap=(i>0 and cues[i-1]['end']>c['start']) or (i+1<len(cues) and cues[i+1]['start']<c['end'])
                    if _compare(c,ev,overlap,protected)!=r:break
                else:return proof,jid
                continue
            return proof,jid
        except CaptionError:continue  # Corrupt, stale, unbound or partial is not reusable evidence.
    return None,None


def prepare_source_proof(project,data,job,task,run,progress,*,builder=build_revision):
    if (job.get('kind')!='analyze' or job.get('one_click') is not True or job.get('hearing_policy')!='opening_claim_v1'
            or job.get('rehear_from') or task.get('polish_input') is not None):return None,None
    jid=job['id'];folder=project/'metadata'/('job-'+jid)
    video=project/'raw/input.mp4';sub=project/'raw/input.srt'
    if (not re.fullmatch(r'[a-f0-9]{32}',jid) or project.name!=data['id'] or project.is_symlink()
            or folder.is_symlink() or folder.parent.is_symlink() or not folder.is_dir()
            or sub.parent.is_symlink() or sub.is_symlink() or video.is_symlink()):raise CaptionError('revision_conflict')
    if digest(sub)!=data['subtitle_sha256']:raise CaptionError('subtitles_changed')
    from backend.services.integrated_v3 import source_model,reusable_grid
    model=source_model(job)
    prior,origin=find_source_proof(project,data,model_name=model)
    if prior is None:
        terms,_=vocabulary(project/'metadata')
        options={}
        if model!='small':
            options['model_name']=model
            cache=reusable_grid(project,data)
            if cache:
                from backend.services.editorial_hearing import HearingSession
                session=HearingSession(video,data,run,model_name=model,terms=terms)
                options['decoder']=lambda a,b:cache[a,b] if (a,b) in cache else session.decoder(a,b)
        prior=builder(video,data,run,terms=terms,progress=lambda d,t:progress(d,t,'proofread'),**options)
        if not valid_revision(prior,data,expected_model=model):raise CaptionError('revision_conflict')
        if digest(sub)!=data['subtitle_sha256']:raise CaptionError('subtitles_changed')
        artifact=folder/'acoustic-revision.json'
        atomic(artifact,prior)
        if artifact.stat().st_size>MAX_REPORT:
            artifact.unlink();raise CaptionError('revision_conflict')
        origin=jid; mode='generated'
    else:mode='reused'
    counts=prior['counts']
    # The ordinary chapter/report/checkpoint contains references and totals, NOT alternative words.
    return prior,dict(version=1,mode=mode,proof_job=origin,checksum=prior['checksum'],model=prior['model'],
        source=data['source_sha256'],subtitle=data['subtitle_sha256'],cue_hash=prior['cue_hash'],
        covered_cues=len(prior['rows']),needs_listener=counts['review'],equivalent_pending=counts['proposed'],applied=0)


def _ranges(values):
    result=[]
    for i,val in enumerate(values,1):
        if not val:continue
        if result and result[-1][1]==i-1:result[-1][1]=i
        else:result.append([i,i])
    return result


def annotate_source_reading(call,proof):
    if proof is None:return call
    rows=proof['rows'];byid={r['id']:r for r in rows};starts=[r['start'] for r in rows]
    def audited(system,p,**kw):
        groups=None
        if p.get('stage')=='read' and isinstance(p.get('rows'),list):
            groups=[[byid[x[0]]] for x in p['rows']]
        elif p.get('stage') in ('screen','screen_recover') and isinstance(p.get('units'),list):
            # Unit times are rounded to hundredths in the existing model wire protocol. This
            # flag is a caution, never an acoustic pass; include intersecting boundary cues.
            groups=[rows[bisect_left(starts,u[1]-.006):bisect_right(starts,u[2]+.006)] for u in p['units']]
        if groups is None:return call(system,p,**kw)
        info=dict(applied=0,needs_listener=_ranges([any(r['status'] in ('review','proposed') for r in g) for g in groups]),
                  retained_user_words=_ranges([any(r['status']=='protected_manual' for r in g) for g in groups]))
        guide=(' source_review 仅标注从 1 起算的行或单元编号区间：needs_listener 是本地全片双窗仍需听审的地方，'
               'retained_user_words 是保留的人工修订。未自动替换原稿。照读给定字幕；不要猜改专名、金额或否定，'
               '也不要只为避开疑难词而删去条件或降低选题标准。后面另有实际片段的原声核验。')
        return call(system+guide,dict(p,source_review=info),**kw)
    return audited
