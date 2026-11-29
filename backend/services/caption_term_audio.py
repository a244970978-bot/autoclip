"""Two constrained on-device listens of an already locked cut. No audio artifacts or uploads."""
from __future__ import annotations

import json
import math
from numbers import Real
from pathlib import Path
import re
import unicodedata

from backend.services.final_caption_alignment import cut_spec, offsets
from backend.services.local_captions import CaptionError, digest

HZ = 16_000
MAX_SECONDS = 160
MAX_SCENES = 30
MAX_TERMS = 1000
TERM = re.compile(r'[A-Za-z0-9\u3400-\u9fff]{2,25}\Z')
UPPER = re.compile(r'[A-Z]{2,6}\Z')
HAN = re.compile(r'[\u3400-\u9fff]+\Z')
ORG_TAIL = re.compile(r'(?:有限责任公司|股份有限公司|有限公司|科技公司|集团公司|科技|公司|集团|学院|大学|中心)$')


def _load_model():
    from faster_whisper import WhisperModel
    root = Path(__file__).resolve().parents[2]
    model = root / '.local/downloads/whisper'
    pins = json.loads((root/'backend/assets/local_captions/runtime-pins.json').read_text())['whisper_files']
    if (not pins or model.is_symlink() or
            not all((model/f).is_file() and not (model/f).is_symlink() and digest(model/f) == h for f,h in pins.items())):
        raise CaptionError('model_changed')
    return WhisperModel(str(model), device='cpu', compute_type='int8', cpu_threads=4, local_files_only=True)


def _read_pcm(video, spec, clock, run):
    """Decode the half-open retained intervals only, using the caption track's rendered-frame clock."""
    import numpy as np
    from backend.utils.ffmpeg_utils import get_ffmpeg_path
    samples = np.empty(round(clock[-1]*HZ), dtype='<f4')
    for i, (_,a,b,tempo) in enumerate(spec):
        left, right = (round(x*HZ) for x in clock[i:i+2])
        count = right-left
        p = run([get_ffmpeg_path(), '-nostdin','-v','error','-protocol_whitelist','file,pipe',
                 '-ss',str(a),'-i',str(video),'-map','0:a:0','-af',
                 f'atrim=duration={b-a:.8f},asetpts=PTS-STARTPTS,atempo={tempo},apad',
                 '-t',str(count/HZ),'-ac','1','-ar',str(HZ),'-f','f32le','pipe:1'],
                check=True, capture_output=True, timeout=50)
        if not 4*(count-2) <= len(p.stdout) <= 4*(count+2) or len(p.stdout)%4:
            raise ValueError('incomplete locked audio')
        buf = np.frombuffer(p.stdout, dtype='<f4')[:count]
        samples[left:left+len(buf)] = buf
        samples[left+len(buf):right] = 0
    return samples


def _vocabulary(terms):
    if not isinstance(terms,(list,tuple)) or len(terms)>MAX_TERMS:
        raise ValueError('invalid local vocabulary count')
    return list(dict.fromkeys(x for x in terms if isinstance(x,str) and TERM.fullmatch(x) and not x.isdecimal()))


def _scope(terms, texts, words):
    """Offer a small, relevant spelling list, not an unbounded dictionary or user-provided instructions."""
    from backend.services.caption_glossary import syllable
    from backend.services.local_caption_relisten import norm
    data = [norm(x) for x in [*texts, ''.join(w['text'] for w in words)] if x]
    joined = ' '.join(data)
    # Each position maps to one normalized character; syllable matches must stay in one contiguous utterance.
    sounds = [tuple(syllable(c) if HAN.fullmatch(c) else c for c in part) for part in data]
    ranked = []
    for n,term in enumerate(_vocabulary(terms)):
        value = norm(term)
        if value and value in joined:
            rank = 0
        elif HAN.fullmatch(value):
            stem = ORG_TAIL.sub('',value)
            if len(stem)<2: continue
            key = tuple(map(syllable,stem))
            if not any(key == row[i:i+len(key)] for row in sounds for i in range(len(row)-len(key)+1)):
                continue
            rank = 1
        elif UPPER.fullmatch(term):
            # A small acronym can be transcribed phonetically. It is a hint ONLY:
            # the independent, unprompted audio evidence is never manufactured here.
            rank = 2
        else:
            continue
        ranked.append((rank,n,term))
    out, budget = [], 0
    for _,_,term in sorted(ranked):
        if budget + len(term) + 1 <= 95 and len(out)<12:
            out.append(term)
            budget += len(term)+1
    return out


def _listen(asr, wave, offset, *, terms=None):
    from backend.services.local_emphasis import simplified
    kw = dict(language='zh', beam_size=5, temperature=0, word_timestamps=True,
              condition_on_previous_text=terms is None, vad_filter=False,
              hallucination_silence_threshold=1.2)
    if terms:
        kw['initial_prompt'] = '相关术语：' + '、'.join(terms) + '。'
    segs,_ = asr.transcribe(wave, **kw)
    words = []
    for seg in segs:
        for w in seg.words or []:
            if (not isinstance(w.word, str) or not w.word.strip() or not all(
                    isinstance(v,Real) and not isinstance(v,bool) and math.isfinite(v) for v in (w.start,w.end,w.probability))
                    or not 0 <= w.start < w.end <= len(wave)/HZ+.00001 or not 0 <= w.probability <= 1):
                continue
            words.append(dict(start=offset+float(w.start),end=offset+float(w.end),
                              text=simplified(unicodedata.normalize('NFKC', w.word.strip())),prob=float(w.probability)))
    return words


def _source_words(words, left, right, a, b, tempo):
    out=[]
    for w in words:
        if not left<=w['start']<w['end']<=right: continue
        begin,end = a+(w['start']-left)*tempo,a+(w['end']-left)*tempo
        # The final few milliseconds may be frame/audio padding: do not infer a word there.
        if end>b+.000001: continue
        out.append(dict(w,start=begin,end=min(end,b)))
    return out


def decode_term_readings(video, draft, cues, terms, run, *, model_name="small"):
    """Return (scene_index, full source cue rows, [neutral, hinted] words, scoped terms).

    The neutral pass hears the assembled sequence with preceding speech as context and no vocabulary.
    A second listen uses the scene and its neighboring audio from the same assembled cut. Only complete
    words entirely in that scene are mapped to source time. Two passes use the same ASR, not independent models.
    A retained scene with no matching terms still returns its neutral words, an empty hinted read and empty scope.
    """
    vocab = _vocabulary(terms)
    if not vocab: return []
    scenes = draft['scenes']
    if not 1 <= len(scenes) <= MAX_SCENES: raise ValueError('invalid locked scene count')
    spec = cut_spec(scenes)
    if not all(math.isfinite(a) and math.isfinite(b) and 0<=a<b and .9<=t<=1.18 for _,a,b,t in spec):
        raise ValueError('invalid locked audio range')
    clock = offsets(spec)
    if not 0 < clock[-1] <= MAX_SECONDS: raise ValueError('invalid locked cut duration')
    rows = [[c for c in cues if a-.000001<=c['start']<c['end']<=b+.000001] for _,a,b,_ in spec]
    if not any(rows): return []
    from backend.services.postcut_model import load
    asr = load(model_name)
    wave = _read_pcm(video,spec,clock,run)
    neutral = _listen(asr,wave,0)
    results = []
    for i,(_,a,b,tempo) in enumerate(spec):
        if not rows[i]: continue
        left,right = clock[i:i+2]
        first = _source_words(neutral,left,right,a,b,tempo)
        scoped = _scope(vocab, [c['text'] for c in rows[i]], first)
        if not scoped:
            results.append((i,rows[i],[first,[]],[]))
            continue
        L = max(0,round((left-5)*HZ)); R = min(len(wave),round((right+5)*HZ))
        prompted = _listen(asr,wave[L:R],L/HZ,terms=scoped)
        second = _source_words(prompted,left,right,a,b,tempo)
        results.append((i,rows[i],[first,second],scoped))
    return results
