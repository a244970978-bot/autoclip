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


def load_result(ws,data,jid):
    return read_proof(ws.path(data['id']), data, jid)


def read_proof(project,data,jid):
    from backend.services.caption_acoustic_revision import valid_revision
    if not isinstance(jid,str) or not re.fullmatch(r'[a-f0-9]{32}',jid):raise CaptionError('not_found')
    if not any(j['id']==jid and j['kind']=='proofread' and j['status']=='completed'
               and j.get('subtitle_sha256')==data['subtitle_sha256'] for j in data['jobs']):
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
        if not valid_revision(receipt,data):raise ValueError
        return receipt
    except (OSError,ValueError,TypeError,KeyError,RecursionError) as exc:
        raise CaptionError('revision_conflict') from exc


def visible(receipt,data):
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
    return dict(revision=data['revision'],rows=options,total=len(receipt['rows']),
                suggested_count=sum(v['kind']=='safe' for v in options),
                review_count=sum(v['kind']=='review' for v in options))


def make_copy(ws,pid,jid,revision,ids):
    with ws.lock:
        ws.idle(); data=ws.load(pid)
        if revision!=data['revision'] or not isinstance(ids,list) or not ids or len(ids)!=len(set(ids)):
            raise CaptionError('revision_conflict')
        receipt=load_result(ws,data,jid)
        opts={r['id']:r for r in visible(receipt,data)['rows']}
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
                       acoustic_origin=dict(project=pid,job=jid,revision=revision,subtitle=data['subtitle_sha256']))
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
