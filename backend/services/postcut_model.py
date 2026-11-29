"""Use one verified, explicitly selected local recognizer for the finished edit."""
from contextlib import contextmanager
from contextvars import ContextVar

from backend.services.local_captions import CaptionError

_active = ContextVar('postcut_asr', default=None)


def binding(name):
    from backend.services.caption_acoustic_revision import MODEL_REVISIONS
    if name not in ('large-v3', 'small'):
        raise CaptionError('model_unavailable')
    return {'name': name, 'revision': MODEL_REVISIONS[name]}


@contextmanager
def shared_model():
    """A lazy worker-local cache. Drop the reference as soon as this candidate is finished."""
    token = _active.set({})
    try:
        yield
    finally:
        _active.reset(token)


def load(name):
    binding(name)
    cache = _active.get()
    if cache is not None and name in cache:
        return cache[name]
    if name == 'large-v3':
        from backend.services.local_hearing_model import load_large_v3
        model = load_large_v3()
    else:
        from backend.services.caption_term_audio import _load_model
        model = _load_model()
    if cache is not None:
        cache[name] = model
    return model


def compatible(receipt, data, jid):
    # Old diagnostic jobs may have used large-v3 for one stage only: no
    # retroactive V3 label for an unmarked post-cut sidecar.
    job = next((j for j in data.get('jobs', ()) if j.get('id') == jid), {})
    actual = receipt.get('postcut_asr')
    if job.get('kind') == 'feedback':
        return actual == binding('large-v3')
    if job.get('pipeline') == 'integrated_v3_1':
        return job.get('hearing_model') == 'large-v3' and actual == binding('large-v3')
    if actual is None:
        return True
    return any(actual == binding(name) for name in ('large-v3', 'small'))
