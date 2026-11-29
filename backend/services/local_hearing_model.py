"""Optional pinned CPU comparison model. No aliases, configurable endpoints, or downloads."""
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import stat

from backend.services.local_captions import CaptionError

ROOT=Path(__file__).resolve().parents[2]
MANIFEST=ROOT/'docs/local-first/proposals/LARGE_V3_LOCAL_REHEAR.json'
MANIFEST_SHA256='7400b7448ef391c38594cc6fe98f94b02f613879bda9115ce24cf514dd58ec2a'
RELATIVE=Path('.local/downloads/whisper-large-v3-ct2')


def proposal():
    if MANIFEST.is_symlink() or not MANIFEST.is_file():raise CaptionError('model_unavailable')
    raw=MANIFEST.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=MANIFEST_SHA256:raise CaptionError('model_changed')
    return json.loads(raw)


def _verified(stack,folder,files):
    if folder.is_symlink():raise CaptionError('model_changed')
    if not folder.is_dir():raise CaptionError('model_unavailable')
    expected={f['name'] for f in files}
    if {p.name for p in folder.iterdir()}-expected:raise CaptionError('model_changed')
    handles={}
    for f in files:
        name=f['name'];p=folder/name
        if p.is_symlink():raise CaptionError('model_changed')
        if not p.exists():raise CaptionError('model_unavailable')
        flags=os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
        stream=stack.enter_context(os.fdopen(os.open(p,flags),'rb'))
        st=os.fstat(stream.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_size!=f['bytes']:raise CaptionError('model_changed')
        h=(hashlib.sha256() if 'lfs_sha256' in f else
           hashlib.sha1(b'blob '+str(st.st_size).encode('ascii')+b'\0'))
        for piece in iter(lambda:stream.read(4*1024*1024),b''):h.update(piece)
        if (h.hexdigest()!=f.get('lfs_sha256',f['git_blob_sha1'])
                or os.fstat(stream.fileno()).st_mtime_ns!=st.st_mtime_ns):raise CaptionError('model_changed')
        stream.seek(0);handles[name]=stream
    return handles


def _folder():
    folder=ROOT
    for part in RELATIVE.parts:
        folder=folder/part
        if folder.is_symlink():raise CaptionError('model_changed')
    return folder


def large_v3_presence():
    """Filesystem metadata only; do not load, hash or open model files from status polling."""
    try:
        folder=_folder()
        if not folder.exists():return 'not_prepared'
        if not folder.is_dir():return 'invalid'
        files=proposal()['files']; names={p.name for p in folder.iterdir()}
        if names-{f['name'] for f in files}:return 'invalid'
        for f in files:
            p=folder/f['name']
            if p.name not in names:return 'not_prepared'
            st=p.lstat()
            if not stat.S_ISREG(st.st_mode) or st.st_size!=f['bytes']:return 'invalid'
        return 'present_unverified'
    except (KeyError,TypeError,ValueError,OSError):
        return 'invalid'


def verify_large_v3():
    """Explicit full digest check. This is too expensive to use as a status polling call."""
    folder=_folder()
    with ExitStack() as stack:_verified(stack,folder,proposal()['files'])
    return folder


def load_large_v3(constructor=None):
    folder=_folder()
    with ExitStack() as stack:
        files=_verified(stack,folder,proposal()['files'])
        if constructor is None:
            from faster_whisper import WhisperModel as constructor
        # CT2 accepts file objects. Keep the same verified descriptors; never resolve a Hub model name.
        # faster-whisper 1.2.1 may otherwise fetch a tokenizer if a path vanishes between checks.
        # Supplying both mandatory non-empty buffers prevents that fallback regardless of user cache.
        files['preprocessor_config.json']=files['preprocessor_config.json'].read()
        files['tokenizer.json']=files['tokenizer.json'].read()
        return constructor(str(folder),device='cpu',compute_type='int8',cpu_threads=4,local_files_only=True,files=files)
