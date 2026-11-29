"""Pronunciation-only seek points for a word already under review. Never an edit or admission."""
import ctypes as ct
from functools import lru_cache
import re
import unicodedata

from backend.services.caption_glossary import _core
from backend.services.contextual_terms import _contexts, _dictionary, _in, _range, orthographic

_HAN = re.compile(r'[\u3400-\u9fff]{3,12}\Z')
# A seek hint for a proper name should not reinterpret a condition, numeral or sign.
_GUARD = re.compile(r'[零〇一二三四五六七八九十百千万亿两不没未无非否仅负正]|除外|至少|至多|上限|下限')


@lru_cache(maxsize=4096)
def _tones(text):
    """Whole phrase, tone-preserving Mandarin syllables. Unavailable/ambiguous layout: abstain."""
    api = _core()
    if api is None:
        return None
    lib, transform = api
    raw = lib.CFStringCreateWithCString(None, text.encode(), 0x08000100)
    if not raw:
        return None
    mutable = lib.CFStringCreateMutableCopy(None, 0, raw)
    try:
        buf = ct.create_string_buffer(256)
        if (not mutable or not lib.CFStringTransform(mutable, None, transform, False)
                or not lib.CFStringGetCString(mutable, buf, len(buf), 0x08000100)):
            return None
        form = unicodedata.normalize('NFC', buf.value.decode().lower())
        # Apple occasionally separates syllables with an apostrophe.
        parts = tuple(re.split(r"[\s'’]+", form.strip()))
        return parts if (len(parts) == len(text) and all(
            p.isalpha() and all('LATIN' in unicodedata.name(c, '') for c in p) for p in parts)) else None
    finally:
        if mutable:
            lib.CFRelease(mutable)
        lib.CFRelease(raw)


def _possibilities(v, key, sound):
    text, ids, clock = v['s'], v['ids'], v['clock']
    n = len(key)
    hits = []
    for i in range(len(text) - n + 1):
        j = i + n
        spelling = text[i:j]
        if (not _HAN.fullmatch(spelling) or _GUARD.search(spelling)
                or sum(a != b for a, b in zip(key, spelling)) > 1
                or (spelling != key and _tones(spelling) != sound)):
            continue
        # ASR gives tokens, not per-character time. Do not trim either boundary of a token.
        if (i and ids[i-1] == ids[i]) or (j < len(ids) and ids[j-1] == ids[j]):
            # A partial/repeated hit is not a licence to pick another, easier occurrence.
            hits.append(None)
            continue
        first, last = ids[i], ids[j-1]
        ws = clock[first:last+1]
        if (any(not -.05 <= y[0]-x[1] <= .40 for x, y in zip(ws, ws[1:]))
                or max(w[1] for w in ws)-min(w[0] for w in ws) > 6):
            hits.append(None)
            continue
        probs = [w[2] for w in ws]
        hits.append((spelling, min(w[0] for w in ws), max(w[1] for w in ws), min(probs), sum(probs)/len(probs)))
        if len(hits) > 1:
            break
    return hits


def sound_location_hint(term, cue, readings, *, registered_terms=(), kept_spans=None):
    """Return two actual source ranges for optional listening, otherwise None.

    Caller preselects the term and supplies two independent *window settings* (not two
    independent witnesses). Call only after ordinary confirmation fails. A hint has no
    spelling authority: never use it for subtitle replacement, ranking or export.
    Invalid/hinted/duplicate input windows raise ValueError, as in diagnose_term.
    """
    if not isinstance(term, str):
        raise ValueError('invalid term')
    key = orthographic(term)
    if not _HAN.fullmatch(key) or _GUARD.search(key):
        return None
    views, _, _ = _contexts(cue, [], readings)
    if kept_spans is not None:
        if not isinstance(kept_spans, (list, tuple)) or len(kept_spans) > 100:
            raise ValueError('invalid cuts')
        kept_spans = [_range(*span) for span in kept_spans]
    sound = _tones(key)
    if sound is None:
        return None
    possibilities = [_possibilities(v, key, sound) for v in views]
    if any(len(hits) != 1 or hits[0] is None for hits in possibilities):
        return None
    x, y = (hits[0] for hits in possibilities)
    # The alternate must agree across the windows, or one must contain the requested spelling.
    if x[0] != y[0] and key not in (x[0], y[0]):
        return None
    if x[0] == y[0] == key:
        # Exact orthography belongs to the ordinary word checker, not a phonetic exception.
        return None
    if (max(abs(x[i]-y[i]) for i in (1, 2)) > .35
            or any(h[3] < .25 or h[4] < .65 for h in (x, y))
            or not any(h[3] >= .45 and h[4] >= .72 for h in (x, y))):
        return None
    # A sound elsewhere in the broad context may refer to a different person/subject.
    if any(h[2] <= cue['start'] or h[1] >= cue['end']
           or h[1] < cue['start']-1.25 or h[2] > cue['end']+1.25 for h in (x, y)):
        return None
    if kept_spans is not None and not any(all(_in(span, h[1], h[2]) for h in (x, y)) for span in kept_spans):
        return None
    if any(k != key and len(k) == len(key) and _HAN.fullmatch(k) and _tones(k) == sound
           for k in _dictionary(registered_terms)):
        return None
    return {'kind': 'same_sound_near_cue', 'review_only': True, 'spelling_confirmed': False,
            'times': [[x[1], x[2]], [y[1], y[2]]]}
