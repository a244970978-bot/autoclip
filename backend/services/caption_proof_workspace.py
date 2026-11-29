"""Private full-transcript acoustic review. A checked copy, never an in-place overwrite."""
import copy
import json
import os
from pathlib import Path
import re
import shutil
import stat
import uuid

from backend.services.local_captions import CaptionError, atomic, digest

MAX_REPORT=48 * 1024**2


def proof_carrier(job):
    # A completed independent proof or the *producer* of a whole-source analysis proof.
    # A normal analysis, a locked reread or an analysis only referencing a prior job owns no proof.
    return (job.get('kind')=='proofread' or
            (job.get('kind')=='analyze' and job.get('one_click') is True and not job.get('rehear_from')
             and job.get('hearing_policy')=='opening_claim_v1'
             and isinstance(job.get('source_proof_checksum'),str)
             and re.fullmatch(r'[a-f0-9]{64}',job['source_proof_checksum']) is not None))


def load_result(ws,data,jid):
    return read_proof(ws.path(data['id']), data, jid)


def read_proof(project,data,jid):
    from backend.services.caption_acoustic_revision import valid_revision
    if not isinstance(jid,str) or not re.fullmatch(r'[a-f0-9]{32}',jid):raise CaptionError('not_found')
    owner=next((j for j in data['jobs'] if j['id']==jid and proof_carrier(j) and j['status']=='completed'
                and j.get('subtitle_sha256')==data['subtitle_sha256']),None)
    if owner is None:
        raise CaptionError('revision_conflict')
    if project.name!=data['id'] or project.is_symlink():raise CaptionError('revision_conflict')
    folder=project/'metadata'/('job-'+jid)
    if folder.is_symlink() or folder.parent.is_symlink():raise CaptionError('revision_conflict')
    try:
        fd=os.open(folder/'acoustic-revision.json',os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,'rb') as f:
            st=os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_size>MAX_REPORT:raise ValueError
            receipt=json.loads(f.read(MAX_REPORT+1))
        from backend.services.integrated_v3 import source_model
        name=owner.get('proof_model','small') if owner['kind']=='proofread' else source_model(owner)
        if (not valid_revision(receipt,data,expected_model=name) or (name=='large-v3' and owner['kind']=='proofread' and
                receipt['checksum']!=owner.get('proof_checksum')) or (owner['kind']=='analyze' and
                receipt['checksum']!=owner['source_proof_checksum'])):raise ValueError
        return receipt
    except (OSError,ValueError,TypeError,KeyError,RecursionError) as exc:
        raise CaptionError('revision_conflict') from exc


def visible(receipt,data):
    from backend.services.caption_acoustic_revision import MODEL_REVISIONS
    # Production callers validate the job, receipt, model identity and exact source before projection.
    model=receipt.get('model_name','small')
    options=[]
    for r in receipt['rows']:
        kind='safe' if r['status']=='proposed' else 'review'
        after=r.get('after') if kind=='safe' else None
        if (kind=='review' and r['status']=='review' and r['reason'] in
                ('protected_content','lexical_change_needs_listener')):
            # These are unchecked alternatives for a human listener only. Never borrow
            # text from disagreeing, truncated, neighboring or low-confidence windows.
            evidence=r.get('evidence',{}).get('windows',[])
            if len(evidence)==2:
                after=evidence[0]['reading']
        if isinstance(after,str) and after.strip() and after!=r['before']:
            options.append(dict(id=r['id'],start=r['start'],end=r['end'],before=r['before'],
                                after=after,kind=kind))
    rows=receipt['rows']
    selectable_review=sum(v['kind']=='review' for v in options)
    return dict(revision=data['revision'],model_name=model,model_revision=MODEL_REVISIONS[model],rows=options,total=len(rows),
                no_replacement_count=sum(r['status']=='review' for r in rows)-selectable_review,
                matched_current_count=sum(r['status']=='unchanged' and r['reason']=='two_reads_agree' for r in rows),
                protected_manual_count=sum(r['status']=='protected_manual' for r in rows),
                suggested_count=sum(v['kind']=='safe' for v in options),
                review_count=selectable_review)


def make_copy(ws,pid,jid,revision,ids):
    with ws.lock:
        ws.idle(); data=ws.load(pid)
        if revision!=data['revision'] or not isinstance(ids,list) or not ids or len(ids)!=len(set(ids)):
            raise CaptionError('revision_conflict')
        receipt=load_result(ws,data,jid)
        checked=visible(receipt,data)
        opts={r['id']:r for r in checked['rows']}
        if any(i not in opts for i in ids):raise CaptionError('invalid_subtitles')
        chosen={i:opts[i] for i in ids}
        if any(len(r['after'])>2000 or any(x in r['after'] for x in ('\x00','\r','\n\n')) for r in chosen.values()):
            raise CaptionError('invalid_subtitles')
        origin=ws.path(pid);raw=origin/'raw'; video=raw/'input.mp4'; srt=raw/'input.srt'; original=raw/'asr-original.srt'
        if (raw.is_symlink() or any(f.is_symlink() or not f.is_file() for f in (video,srt,original))
                or digest(video)!=data['source_sha256'] or digest(srt)!=data['subtitle_sha256']
                or digest(original)!=data['original_srt_sha256']):
            raise CaptionError('source_changed')
        ws.space(video.stat().st_size+64*1024**2)
        new_id=uuid.uuid4().hex; target=ws.projects/new_id
        try:
            (target/'raw').mkdir(parents=True)
            shutil.copyfile(video,target/'raw/input.mp4')
            if digest(target/'raw/input.mp4')!=data['source_sha256']:raise CaptionError('source_changed')
            shutil.copyfile(original,target/'raw/asr-original.srt')
            new=copy.deepcopy(data)
            new.update(id=new_id,name=Path(data['name']).stem+'（听写校订副本）.mp4',jobs=[],plan_hash=None,
                       acoustic_origin=dict(project=pid,job=jid,revision=revision,subtitle=data['subtitle_sha256'],
                                           checksum=receipt['checksum'],model_name=checked['model_name'],
                                           model_revision=checked['model_revision']))
            # Preserve both the unchanged parent revision and the selected edit ledger.
            ws.save_captions(new)
            new['revision']+=1
            for c in new['cues']:
                if c['id'] in chosen:
                    if c['text']!=c['original_text']:raise CaptionError('revision_conflict')
                    c['text']=chosen[c['id']]['after']
            for name in ('glossary.json','ime-term-inbox.json'):
                file=origin/'metadata'/name
                if file.is_file() and not file.is_symlink() and file.stat().st_size<=2*1024**2:
                    shutil.copyfile(file,target/'metadata'/name)
            atomic(target/'metadata/acoustic-origin.json',dict(**new['acoustic_origin'],choices=list(chosen.values())))
            ws.save_captions(new); ws.put(new)
            return {'id':new_id,'revision':new['revision'],'changed':len(chosen)}
        except BaseException:
            shutil.rmtree(target,ignore_errors=True)
            raise
