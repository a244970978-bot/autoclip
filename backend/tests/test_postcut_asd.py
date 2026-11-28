"""Synthetic, non-identifying tests; no model download, network, or real media."""
import numpy as np
import pytest

from backend.services import postcut_asd as asd


def test_mfcc_shape_dtype_wrap_and_unscaled_silence():
    t = np.arange(16000) / 16000
    raw = np.sin(2*np.pi*400*t).astype('f4') / 3
    fs = asd._mfcc(raw, 25)
    assert fs.shape == (1, 100, 13) and fs.dtype == np.float32
    assert np.isfinite(fs).all() and fs[0, 10, 0] > 10
    silence = asd._mfcc(np.zeros_like(raw), 25)
    np.testing.assert_allclose(silence[...,0], np.log(np.finfo(float).eps))
    np.testing.assert_allclose(silence[...,1:], 0, atol=1e-9)
    # 1 second produces 99 raw windows; upstream wraps the first for the very last slot.
    np.testing.assert_array_equal(fs[:,0,:], fs[:,-1,:])


def test_audio_visual_win_requires_true_sync_and_separable_competitors():
    hi = np.ones(25)*2
    candidate = [hi, hi-3, hi-1]
    assert asd._winner({1:candidate, 2:[hi-2,hi-1,hi-1]}) == 1
    assert asd._winner({1:candidate, 2:[hi-.1,hi-1,hi-1]}) is None
    assert asd._winner({1:[hi,hi,hi-1]}) is None
    assert asd._winner({1:[hi,hi-1,hi]}) is None
    turn = hi.copy()
    turn[-9:] = -1
    assert asd._winner({1:[turn,turn-2,turn-2]}) is None


def test_crossing_or_occlusion_does_not_reuse_other_identity():
    def b(x):
        return (x,.45,.15,.2,.95,.21)
    tracks = asd._tracks([[b(.35),b(.55)],[b(.42),b(.475)], [b(.455)]])
    assert len(tracks) > 2
    assert not any(len(tr)==3 for tr in tracks)


def test_tamper_blocks_before_inference_and_audio_mismatch_is_rejected(tmp_path):
    with pytest.raises(ValueError, match='alignment'):
        asd.active_regions(['one'], [[]], np.zeros(6000,'f4'), model_dir=tmp_path)
    (tmp_path/'audio_frontend.onnx').write_bytes(b'bad')
    with pytest.raises(ValueError, match='weights_mismatch'):
        asd.active_regions(['one'], [[]], np.zeros(640,'f4'), model_dir=tmp_path)


def test_real_prepared_models_run_both_controls_on_synthetic_faces_only(tmp_path):
    from PIL import Image
    if not all((asd.ROOT/(key+'.onnx')).is_file() for key in asd.PINS):
        pytest.skip('optional fixed LR-ASD artifacts not prepared locally')
    n = 51
    im = tmp_path/'grid.png'
    yy,xx = np.mgrid[:240,:320]
    Image.fromarray(np.uint8(20+180*((xx//4+yy//4)%2))).save(im)
    pcm = np.sin(2*np.pi*440*np.arange(n*640)/16000).astype('f4') * .2
    faces = [[[.40,.4,.24,.37,.99,.9], [.72,.42,.20,.31,.96,.6]] for _ in range(n)]
    audit = {}
    assert asd.active_regions([im]*n, faces, pcm, audit=audit) == []
    assert audit['engines'] == 3 and audit['scored_windows'] == 2 and audit['scored_tracks'] == 4
    assert audit['accepted_windows'] == 0
    faces[5] = []
    audit = {}
    asd.active_regions([im]*n, faces, np.zeros_like(pcm), audit=audit)
    assert audit['scored_tracks'] == 0 and audit['reasons']['quiet'] == 2


def test_one_frame_mfcc_independent_direct_dft_and_cosine_reference():
    # A separate, slow, scalar-formula reference for the 25-ms upstream rectangular window.
    import math
    t = np.arange(640)
    samples = (np.sin(.027*t)*11500 + np.cos(.127*t)*6000).astype(np.int16)
    got = asd._mfcc(samples.astype(np.float32)/32768, 1)[0, 0]
    data = samples[:400].astype(float)
    data[1:] = samples[1:400] - .97*samples[:399]
    power = []
    for k in range(257):
        angle = -2*math.pi*k*np.arange(400)/512
        power.append((np.dot(data,np.cos(angle))**2 + np.dot(data,np.sin(angle))**2) / 512)
    edges = [int(513*(700*math.expm1(i/27*math.log1p(8000/700)))/16000) for i in range(28)]
    logs = []
    for a,b,c in zip(edges,edges[1:],edges[2:]):
        energy = sum(power[i]*max(0, min((i-a)/(b-a), (c-i)/(c-b))) for i in range(257))
        logs.append(math.log(energy))
    expect = [math.log(sum(power))]
    for k in range(1,13):
        cos_sum = sum(v*math.cos(math.pi*k*(i+.5)/26) for i,v in enumerate(logs))
        expect.append(cos_sum * math.sqrt(2/26) * (1+11*math.sin(math.pi*k/22)))
    np.testing.assert_allclose(got, expect, rtol=2e-6, atol=4e-5)
