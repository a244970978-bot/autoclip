"""Offline, conservative LR-ASD active regions on an already-selected shot.

I/O and preprocessing match DeepTalk-ASD f33d15e0bf2a565a82e25936dca7e67d9eaf8066
(LR_ASD_ONNX and speaker_detector/lrasd_onnx.py, no-five-landmarks path).
Only the three approved, hash-pinned ONNX graphs run. Raw logits are not
calibrated probabilities. No downloads, identity database or voiceprint model.
"""
import hashlib
import math
from collections import Counter
from functools import lru_cache
from pathlib import Path

import numpy as np

FPS = 25
SPF = 640
ROOT = Path(__file__).resolve().parents[2] / '.local/prepared/lr-asd-postcut'
PINS = {
    'audio_frontend': (929016, 'a1b55df7105fb730196b527f3e5c8d39f4ab38013a21d01c15404e870a8a5cb3'),
    'visual_frontend': (1603451, 'af8e213b148d573008c14068ebb6255779b2cce1fef56416e276bd5f49ca6e29'),
    'av_backend': (832913, '13ec6c03885e104b7bca0f30b0574f0e3ffc896ca6a7b9d71e75ca413c75eb55'),
}


def _weights(folder):
    chunks = []
    for name, (size, sha) in PINS.items():
        p = folder / (name + '.onnx')
        if p.is_symlink() or p.stat().st_size != size:
            raise ValueError('asd_weights_mismatch')
        data = p.read_bytes()
        if hashlib.sha256(data).hexdigest() != sha:
            raise ValueError('asd_weights_mismatch')
        chunks.append(data)
    return tuple(chunks)


@lru_cache(maxsize=1)
def _sessions(chunks):
    import onnxruntime as ort

    ort.disable_telemetry_events()
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    return tuple(ort.InferenceSession(b, sess_options=options, providers=['CPUExecutionProvider']) for b in chunks)


@lru_cache(maxsize=1)
def _mfcc_kernels():
    # python_speech_features defaults: 26 triangular mel filters, DCT-II ortho, L=22.
    mel = np.linspace(0, 2595*np.log10(1+8000/700), 28)
    edge = np.floor(513 * 700 * (10**(mel/2595)-1) / 16000).astype(int)
    banks = np.zeros((257, 26))
    for i, (a, b, c) in enumerate(zip(edge, edge[1:], edge[2:])):
        banks[a:b, i] = np.arange(b-a)/(b-a)
        banks[b:c, i] = np.arange(c-b, 0, -1)/(c-b)
    k = np.arange(13)
    dct = np.cos(np.pi/26 * (np.arange(26)[:, None]+.5) * k) * np.sqrt(2/26)
    dct[:, 0] /= np.sqrt(2)
    return banks, dct, 1 + 11*np.sin(np.pi*k/22)


def _mfcc(pcm, nframes):
    # Upstream input is signed PCM16, not unit-amplitude floats. No Hamming window.
    raw = np.clip(np.rint(pcm * 32768), -32768, 32767).astype(np.float64)
    raw[1:] -= .97 * raw[:-1]
    n = 1 + max(0, math.ceil((len(raw)-400)/160))
    raw = np.pad(raw, (0, (n-1)*160+400-len(raw)))
    spec = np.abs(np.fft.rfft(np.lib.stride_tricks.sliding_window_view(raw, 400)[::160], 512))**2 / 512
    banks, dct, lift = _mfcc_kernels()
    eps = np.finfo(float).eps
    bands = spec @ banks
    energy = spec.sum(axis=1)
    feats = (np.log(np.where(bands == 0, eps, bands)) @ dct) * lift
    feats[:, 0] = np.log(np.where(energy == 0, eps, energy))
    return feats[np.arange(nframes*4) % len(feats)].astype(np.float32)[None, ...]


def _tracks(faces):
    """Track all plausible faces, including sub-threshold competitors. Never join a crossing."""
    tracks = []
    for frame, row in enumerate(faces):
        valid = []
        for seen in row:
            if len(seen) < 6:
                raise ValueError('asd_bad_face')
            x, y, w, h, conf, mouth = map(float, seen[:6])
            if not np.isfinite([x, y, w, h, conf, mouth]).all() or not (0 < w <= 1 and 0 < h <= 1):
                raise ValueError('asd_bad_face')
            if conf >= .4:
                valid.append((x, y, w, h, conf, mouth))
        matches = {}
        for ix, f in enumerate(valid):
            for k, track in enumerate(tracks):
                prev_at, prev = next(reversed(track.items()))
                if frame-prev_at > 3:
                    continue
                if not .68 < f[2]/prev[2] < 1.47 or not .68 < f[3]/prev[3] < 1.47:
                    continue
                if math.hypot((f[0]-prev[0])/prev[2], (f[1]-prev[1])/prev[3]) < .65:
                    matches.setdefault(ix, []).append(k)
        counts = Counter(k for group in matches.values() for k in group)
        for ix, f in enumerate(valid):
            options = matches.get(ix, [])
            if len(options) == 1 and counts[options[0]] == 1:
                tracks[options[0]][frame] = f
            else:
                tracks.append({frame: f})
    return tracks


def _face_sequence(images, track, lo, hi):
    from PIL import Image
    w, h = images[0].size
    values = [track.get(i) for i in range(lo, hi)]
    present = [i for i, f in enumerate(values) if f is not None]
    if not present or len(present) < .90 * len(values) or present[0] != 0 or present[-1] != len(values)-1:
        return None
    arr = np.array([values[i] for i in present])
    if (np.min(arr[:, 2]*w) < 32 or np.min(arr[:, 3]*h) < 32 or np.min(arr[:, 4]) < .75
            or np.mean(arr[:, 5] > 0) < .85
            or (len(present)>1 and np.max(np.diff(present)) > 2)):
        return None
    seq = []
    for i, image in enumerate(images):
        # Only a single missing observation may be interpolated, on the actual source frame.
        f = values[i] if values[i] is not None else (np.array(values[i-1])+values[i+1])/2
        x, y, bw, bh = f[:4]
        l, t, r, b = round((x-bw/2)*w), round((y-bh/2)*h), round((x+bw/2)*w), round((y+bh/2)*h)
        if l < 0 or t < 0 or r > w or b > h:
            return None
        norm = image.crop((l,t,r,b)).resize((224,224), Image.Resampling.BILINEAR)
        seq.append(np.asarray(norm.crop((56,112,168,224))))
    crops = np.stack(seq)
    if float(np.median(np.std(crops, axis=(1, 2)))) < 6.0:
        return None
    # A clearly visible stationary listener is a useful negative candidate, not
    # an unresolved competitor. Movement is required only of the proposed winner.
    moves = np.percentile(arr[:, 5], 90) - np.percentile(arr[:, 5], 10) >= .025
    return crops[None].astype(np.float32), np.median(arr[:, :4], axis=0), bool(moves)


def _winner(stats):
    """Prefer unknown. Thresholds are conservative editing rules, not identity confidence."""
    if not stats:
        return None
    order = sorted(stats, key=lambda k: np.median(stats[k][0]), reverse=True)
    a, silent, shifted = stats[order[0]]
    if (np.median(a) < .8 or np.mean(a > 0) < .8 or np.median(a-silent) < .5
            or np.median(a-shifted) < .25 or np.mean(a > shifted) < .65):
        return None
    for k in order[1:]:
        diff = a-stats[k][0]
        if np.median(diff) < .7 or np.mean(diff > 0) < .85:
            return None
    # Do not turn a within-window handoff into a close-up for the whole window.
    if any(np.mean(z > 0) < .65 for z in np.array_split(a, 3)):
        return None
    return order[0]


def active_regions(frames, faces, pcm, model_dir=None, *, audit=None):
    """25-fps file paths + aligned normalized face observations + mono 16 kHz float PCM.
    Returns relative seconds and normalized face boxes only for stable winning windows.
    Undersampled, occluded, ambiguous, or silent intervals return no active region.
    audit (optional dict) contains only counts, not face geometry or speech.
    """
    from PIL import Image

    frames, faces = list(frames), list(faces)
    pcm = np.asarray(pcm, dtype=np.float32)
    if (len(faces) != len(frames) or pcm.ndim != 1 or not np.isfinite(pcm).all()
            or np.max(np.abs(pcm), initial=0) > 1.001 or abs(len(pcm)-SPF*len(frames)) > SPF*2):
        raise ValueError('asd_frame_audio_alignment')
    audio, visual, backend = _sessions(_weights(Path(model_dir) if model_dir else ROOT))
    counts = dict(engines=3, scored_tracks=0, scored_windows=0, accepted_windows=0)
    reasons = Counter()
    tracks = _tracks(faces)
    blocks = []
    # A small fractional terminal frame is not evidence. No filling with synthetic speech.
    n = min(len(frames), len(pcm)//SPF)
    for lo in range(0, n, FPS):
        hi = min(lo+FPS, n)
        if hi-lo < 20:
            reasons['short'] += 1
            continue
        clip = pcm[lo*SPF:hi*SPF]
        visible = {k:v for k,v in enumerate(tracks) if any(i in v for i in range(lo,hi))}
        if not visible or len(visible)>8:
            reasons['missing_or_unstable_faces'] += 1
            continue
        if np.mean(clip*clip) < 1e-5:
            reasons['quiet'] += 1
            continue
        images = []
        for name in frames[lo:hi]:
            with Image.open(name) as im:
                images.append(im.convert('L'))
        if any(im.size != images[0].size for im in images):
            raise ValueError('asd_mixed_frame_dimensions')
        boxes, stats, motion = {}, {}, {}
        all_accounted = True
        features = _mfcc(clip, hi-lo)
        ae = [audio.run(None, {'audio_feature': f})[0] for f in
              (features, _mfcc(np.zeros_like(clip), hi-lo), np.roll(features, (hi-lo)*2, axis=1))]
        for k, track in visible.items():
            seq = _face_sequence(images, track, lo, hi)
            if seq is None:
                all_accounted = False
                continue
            crops, boxes[k], motion[k] = seq
            ve = visual.run(None, {'visual_feature': crops})[0]
            scores = [backend.run(None, {'audio_embed': x, 'visual_embed': ve})[0].reshape(-1) for x in ae]
            if any(len(z) != hi-lo or not np.isfinite(z).all() for z in scores):
                raise ValueError('asd_invalid_model_output')
            counts['scored_tracks'] += 1
            stats[k] = scores
        counts['scored_windows'] += bool(stats)
        winner = _winner(stats) if all_accounted else None
        if winner is not None and not motion[winner]:
            reasons['no_visible_articulation'] += 1
            continue
        if winner is None:
            reasons['unresolved_competitor' if not all_accounted else 'no_distinct_winner'] += 1
        else:
            blocks.append((lo, hi, winner, boxes[winner]))
    result = []
    # At least two adjacent supported windows on the same uninterrupted track.
    for i,(lo,hi,k,box) in enumerate(blocks):
        if not ((i>0 and blocks[i-1][1:3] == (lo,k)) or
                (i+1 < len(blocks) and blocks[i+1][0] == hi and blocks[i+1][2] == k)):
            reasons['isolated_window'] += 1
            continue
        result.append(dict(start=lo/FPS, end=hi/FPS, **dict(zip(('x','y','w','h'), map(float,box)))))
    counts['accepted_windows'] = len(result)
    if audit is not None:
        audit.update(counts, reasons=dict(reasons))
    return result
