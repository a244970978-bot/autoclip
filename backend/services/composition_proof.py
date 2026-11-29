"""Local preview-only, low-resolution composition proof. Never a Draft or export setting."""
import json
import math
import re
import stat
from pathlib import Path
from statistics import median

from backend.services.candidate_receipts import receipt_file
from backend.services.final_caption_alignment import cut_spec, load_review, signature
from backend.services.local_captions import atomic
from backend.services.postcut_framing import SPEAKER_CAP, apply_framing, binding, camera

VERSION = 'preview_composition_1'
ERRORS = (OSError, ValueError, KeyError, TypeError, IndexError, OverflowError, RuntimeError)


def require(condition):
    if not condition:
        raise ValueError('invalid preview composition proof')


def number(value):
    require(type(value) in (int, float) and math.isfinite(value))
    return value


def proof_path(folder, jid, cid, *, sentence=False):
    folder = Path(folder)
    require(re.fullmatch(r'[0-9a-f]{32}', jid) and re.fullmatch(r'[TR][0-9]{2}', cid))
    require(folder.is_absolute() and '..' not in folder.parts and folder.is_dir()
            and folder.name == 'job-' + jid and folder.parent.name == 'metadata')
    # The media worker can stat its trusted checkout, not the user's home above
    # it. Check every component *from that root*; use realpath for external roots.
    root = Path(__file__).absolute().parents[2]
    if folder.is_relative_to(root):
        current = folder
        while True:
            require(not current.is_symlink() and current.is_dir())
            if current == root:
                break
            current = current.parent
    else:
        require(folder.resolve(strict=True) == folder)
    p = folder / (('sentence-composition-' if sentence else 'composition-preview-') + cid + '.json')
    require(not p.is_symlink())
    if p.exists():
        meta = p.stat()
        require(stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1 and meta.st_size <= (512*1024 if sentence else 8192))
    return p


def context(folder, data, jid, chapter, draft):
    cid = chapter['id']
    p = proof_path(folder, jid, cid)
    bound = binding(data, jid, chapter)
    require(chapter['second_pass']['passed'] is True
            and all(re.fullmatch(r'[a-f0-9]{64}', bound[k]) for k in ('source', 'captions', 'edit')))
    duration = number(data['info']['duration'])
    size = [data['info'][k] for k in ('width', 'height')]
    require(all(type(n) is int and 1 <= n <= 32768 for n in size))
    spec = cut_spec(draft['scenes'])
    require(spec == cut_spec(chapter['scenes']) and len({s[0] for s in spec}) == len(spec)
            and all(0 <= number(a) < number(b) <= duration and .9 <= number(t) <= 1.18 for _, a, b, t in spec))
    f = receipt_file(folder, cid, 'postcut-framing')
    require(not f.is_symlink() and f.is_file() and f.stat().st_nlink == 1 and f.stat().st_size <= 100000)
    framing = json.loads(f.read_text())
    require(all(framing[k] == v for k, v in bound.items()))
    live = apply_framing(folder, data, jid, chapter, draft)
    require(live is not draft)
    alignment = load_review(folder, data, jid, cid, draft['scenes'])
    require(alignment and alignment['checked'] > 0)
    seal = dict(version=VERSION, parent=bound, spec=signature(spec), size=size,
                framing=signature(framing), clock=alignment['token'])
    return p, seal, live['scenes']


def projection(seal, scenes, measurement):
    # One exactly located supported second, with five 5-Hz upper-body observations
    # in frame order. None is missing; false/arrays of boxes are not a single person.
    keys = {'bindings', 'scene_id', 'start', 'end', 'source_start', 'source_size', 'face', 'body_samples'}
    require(set(measurement) == keys and measurement['bindings'] == seal['parent']
            and measurement['source_size'] == seal['size']
            and all(type(n) is int for n in measurement['source_size']))
    scene = next((s for s in scenes if s['id'] == measurement['scene_id']), None)
    require(scene is not None)
    a, b = number(measurement['start']), number(measurement['end'])
    require(0 <= a < b <= scene['end'] - scene['start'] + 1e-7 and abs(b-a-1) < 1e-7
            and abs(number(measurement['source_start'])-scene['start']-a) < 1e-7)
    windows = [w for w in scene.get('framing_windows') or [] if w['kind'] == 'speaker'
               and w['start'] <= a and b <= w['end']]
    require(len(windows) == 1)
    face = measurement['face']
    require(set(face) == set('xywh'))
    x, y, w, h = (number(face[k]) for k in 'xywh')
    require(w > 0 and h > 0 and 0 <= x-w/2 < x+w/2 <= 1 and 0 <= y-h/2 < y+h/2 <= 1)
    samples = measurement['body_samples']
    require(type(samples) is list and len(samples) == 5)
    boxes = []
    for box in samples:
        if box is None:
            continue
        require(type(box) is list and len(box) == 4)
        l, t, r, bot = map(number, box)
        require(0 <= l <= x-w/2 < x+w/2 <= r <= 1 and 0 <= t <= y-h/2 < y+h/2 < bot <= 1)
        boxes.append((l, t, r, bot))
    require(len(boxes) >= 4)
    areas = [(r-l)*(bot-t) for l, t, r, bot in boxes]
    require(max(areas) <= 1.75*min(areas))
    l, t = min(z[0] for z in boxes), min(z[1] for z in boxes)
    r, bot = max(z[2] for z in boxes), max(z[3] for z in boxes)
    side = max(math.sqrt(median(areas)*3), (r-l)/.90, (bot-t)/.90)
    cx, cy = (l+r)/2, (t+bot)/2
    width, height = seal['size']
    cap = max(1, min(SPEAKER_CAP, max(width,height)/560, min(width,height)/315))
    normal = camera(side, cx, cy, cap)
    # The normal ASD-authorized crop must point to this measured person, not a
    # different plausible face in the same second. No group/legacy fallbacks.
    require(all(abs(windows[0][k] - v) <= .00002 for k, v in normal.items()))
    crop = camera(side, cx, cy, 6.)
    z = crop['punch']
    left, top = (1-1/z)*crop['focus_x'], (1-1/z)*crop['focus_y']
    margin = .047/z
    require(left+margin <= l < r <= left+1/z-margin and top+margin <= t < bot <= top+1/z-margin)
    require(all(.26 <= area*z*z <= .40 for area in areas))
    cw, ch = round(width/z), round(height/z)
    require(min(cw,ch) >= 108 and max(cw,ch) >= 192 and z > normal['punch'])
    return dict(scene_id=scene['id'], start=a, end=b, **crop,
                crop_width=cw, crop_height=ch, body_share=round(median(areas)*z*z, 6))


def save_proof(jobdir, data, jid, chapter, draft, evidence):
    """Trusted local measurement writer only. No HTTP input, no export path."""
    p, seal, scenes = context(jobdir, data, jid, chapter, draft)
    result = projection(seal, scenes, evidence)
    atomic(p, dict(seal=seal, measurement=evidence))
    return result


def load_proof(jobdir, data, jid, chapter, draft):
    """Fail closed; rebind both parent receipts and recompute, never trust a saved crop."""
    try:
        p = proof_path(jobdir, jid, chapter['id'])
        if not p.is_file():
            return None
        record = json.loads(p.read_text())
        _, seal, scenes = context(jobdir, data, jid, chapter, draft)
        require(set(record) == {'seal', 'measurement'} and record['seal'] == seal)
        return projection(seal, scenes, record['measurement'])
    except ERRORS:
        return None
