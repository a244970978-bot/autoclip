"""Final visual configuration must not change a single editorial cut."""
import pytest


def pose_fixture(size, x=.65, y=.36):
    # Uniformly scale the same upper body in a normalized source picture.
    pt=lambda u,v: [x+u*size,y+v*size]
    face=dict(x=x,y=y,w=.10*size,h=.18*size)
    pose=[pt(0,0),pt(-.105,.125),pt(.105,.125),pt(-.10,.365),pt(.10,.365)]
    return face,[dict(upper_bodies=[pose]) for _ in range(5)]


def test_two_subject_sizes_get_different_zooms_for_same_upper_body_share():
    from backend.services.postcut_framing import speaker_camera
    zooms=[]
    for size in (.8,1.16):
        face, observations=pose_fixture(size)
        shot=speaker_camera(face,observations,(1920,1080))
        z=shot['punch']; zooms.append(z)
        # Expected visible shoulder/hip envelope, not just face area.
        assert .28 < .25*.46*size**2*z*z < .38
        l=shot['focus_x']*(1-1/z); t=shot['focus_y']*(1-1/z)
        assert l < face['x']-.105*size < face['x']+.105*size < l+1/z
        assert t < face['y']-.09*size < face['y']+.365*size < t+1/z
    assert zooms[0] > zooms[1]+.4


def test_speaker_share_never_free_guesses_or_upscales_a_low_resolution_face():
    from backend.services.postcut_framing import speaker_camera
    face, observations=pose_fixture(.8)
    assert speaker_camera(face,[dict(shoulders=[[.65,.5,.21]])]*5,(1920,1080)) is None
    both=[dict(upper_bodies=v['upper_bodies']*2) for v in observations]
    assert speaker_camera(face,both,(1920,1080)) is None
    assert speaker_camera(face,[*observations[:2],{},{},{}],(1920,1080)) is None
    assert speaker_camera(face,observations,(480,270))['punch']==1
    assert speaker_camera(face,observations,(960,540))['punch'] < speaker_camera(face,observations,(1920,1080))['punch']


def test_context_composition_and_ambiguous_group():
    from backend.services.postcut_framing import group_camera, speaker_camera
    observation = dict(ok=True, faces=[], shoulders=[[.27,.53,.10],[.77,.55,.12]])
    faces = [[[.27,.4,.06,.09,1,.1],[.76,.44,.07,.1,1,.1]]] * 25
    group = group_camera(faces, [observation]*4)
    def visible(k,x):
        l=k['focus_x']*(1-1/k['punch']);return l <= x <= l+1/k['punch']
    assert 1.1 < group['punch'] < 1.61 and all(visible(group,x) for x in (.22,.83))
    assert not group_camera([[]]*25, [])
    # Two plausible shoulder clusters alone are not a target-speaker upper body.
    assert speaker_camera(dict(x=.78,y=.47,w=.05,h=.09),[observation]*5,(960,540)) is None


def test_framing_config_cannot_reference_another_order_or_leak_a_previous_shot(tmp_path):
    from backend.services.postcut_framing import binding, apply_framing
    import json
    s=dict(id='s',start=3.,end=8.);base=dict(scenes=[dict(s,punch=1)])
    data=dict(source_sha256='src',subtitle_sha256='sub');c=dict(id='T01',second_pass={'edit_hash':'edit'})
    record=dict(**binding(data,'j',c),settings=[dict(id='s',start=3.,end=8.,punch=1.3,focus_x=.5,focus_y=.6,framing_windows=[])])
    (tmp_path/'postcut-framing.json').write_text(json.dumps(record))
    got=apply_framing(tmp_path,data,'j',c,base)
    assert got['scenes'][0]['punch']==1.3 and base['scenes'][0]['punch']==1
    for other in [dict(c,id='T02'),dict(c,second_pass={'edit_hash':'changed'})]:
        assert apply_framing(tmp_path,data,'j',other,base)==base
    record['settings'][0]['framing_windows']=[dict(start=4,end=9,punch=1.6,focus_x=.6,focus_y=.7)]
    (tmp_path/'postcut-framing.json').write_text(json.dumps(record))
    assert apply_framing(tmp_path,data,'j',c,base)==base


def test_short_lived_edge_person_keeps_that_interval_safe_without_hiding_the_whole_cut():
    from backend.services.postcut_framing import WIDE, context_windows, compose_windows
    frames=[[[.55,.48,.10,.12,1,.1],[.77,.48,.10,.12,1,.1]] for _ in range(225)]
    for frame in frames[:50]:
        frame.append([.03,.5,.06,.1,1,.1])
    geo=[dict(ok=True,faces=[],shoulders=[]) for _ in frames[::5]]
    group=context_windows(frames,geo,9,dict(WIDE,punch=1.09))
    assert group and all(w['start']>=3 and w['punch']>1.5 for w in group)
    who=dict(kind='speaker',start=5,end=7,punch=1.64,focus_x=.85,focus_y=.6)
    out=compose_windows(WIDE,group,[who],9)
    assert sum(z['end']-z['start'] for z in out if z['kind']=='speaker')==2
    assert all(l['end']<=r['start'] for l,r in zip(out,out[1:]))


def test_renderer_applies_group_and_speaker_crops_on_the_final_shot_clock():
    import shutil, subprocess
    import numpy as np
    from backend.services.studio.models import Scene
    from backend.services.local_emphasis import animated_filter
    ff=shutil.which('ffmpeg')
    if not ff: pytest.skip('requires installed ffmpeg')
    scene=Scene(id='cut',start=17,end=20,framing_windows=[
        dict(kind='group',start=.5,end=1.5,punch=1.32,focus_x=.5,focus_y=.5),
        dict(kind='speaker',start=1.5,end=2.5,punch=1.64,focus_x=1,focus_y=.7)])
    inp='color=black:s=160x90:r=30,drawbox=x=0:y=0:w=20:h=90:color=white:t=fill'
    pixels=subprocess.check_output([ff,'-v','error','-f','lavfi','-i',inp,'-filter_complex',
              animated_filter(scene,160,90)+'[out]','-map','[out]','-frames:v','90','-pix_fmt','gray','-f','rawvideo','pipe:1'])
    fields=np.frombuffer(pixels,dtype=np.uint8).reshape(90,90,160)
    counts=[int((f[44]>150).sum()) for f in fields]
    assert counts[0]>=18 and 0 < counts[29] < counts[0] and counts[60]==0 and counts[-1]==counts[0]


def test_existing_group_or_legacy_receipts_never_acquire_larger_speaker_zoom(tmp_path):
    from backend.services.postcut_framing import binding, apply_framing, LEGACY
    import json
    base=dict(scenes=[dict(id='locked', start=4.,end=6.,punch=1)])
    data=dict(source_sha256='src',subtitle_sha256='sub')
    ch=dict(id='T02',second_pass=dict(edit_hash='order'))
    shot=dict(id='locked',start=4.,end=6.,punch=1.32,focus_x=.5,focus_y=.5,framing_windows=[])
    receipt=dict(**binding(data,'j',ch),settings=[shot])
    path=tmp_path/'postcut-framing.json'
    # Legacy group shot still applies, but raising the speaker cap never widens the old trust boundary.
    path.write_text(json.dumps(dict(receipt,version=LEGACY)))
    assert apply_framing(tmp_path,data,'j',ch,base)['scenes'][0]['punch']==1.32
    shot['framing_windows']=[dict(kind='speaker',punch=2.2,start=0.,end=2.,focus_x=.5,focus_y=.5)]
    path.write_text(json.dumps(dict(receipt,version=LEGACY)))
    assert apply_framing(tmp_path,data,'j',ch,base)==base
    path.write_text(json.dumps(receipt))
    assert apply_framing(tmp_path,data,'j',ch,base)['scenes'][0]['framing_windows'][0]['punch']==2.2
    shot['framing_windows'][0]['kind']='group'
    path.write_text(json.dumps(receipt))
    assert apply_framing(tmp_path,data,'j',ch,base)==base


def test_nearby_windows_can_hold_still_but_not_if_the_body_leaves_safe_area():
    from backend.services.postcut_framing import speaker_camera
    face,geo=pose_fixture(1)
    first=speaker_camera(face,geo,(1920,1080))
    face,geo=pose_fixture(1.01)
    assert speaker_camera(face,geo,(1920,1080),previous=first)==first
    face,geo=pose_fixture(1,x=.25)
    changed=speaker_camera(face,geo,(1920,1080),previous=first)
    assert changed['focus_x']<first['focus_x']
    face,geo=pose_fixture(1,x=.05)
    assert speaker_camera(face,geo,(1920,1080)) is None


def test_full_scale_decode_peaks_do_not_disable_speaker_analysis(tmp_path, monkeypatch):
    """A legal decoded float peak above 1 must not invalidate an entire locked cut."""
    import shutil
    import subprocess
    from pathlib import Path
    from types import SimpleNamespace

    import numpy as np
    from backend.services import postcut_asd, postcut_framing
    from backend.utils import ffmpeg_utils

    ff = shutil.which('ffmpeg')
    if not ff:
        pytest.skip('requires installed ffmpeg')
    # Unclipped synthetic float source: ensure the real decoder really overshoots.
    tone = 'aevalsrc=1.04*sin(2*PI*400*t):s=16000:d=2'
    wav = tmp_path / 'float.wav'
    subprocess.run([ff, '-v', 'error', '-f', 'lavfi', '-i', tone, '-c:a', 'pcm_f32le', str(wav)], check=True)
    floating = subprocess.check_output([ff, '-v', 'error', '-i', str(wav), '-f', 'f32le', '-'])
    assert np.max(np.abs(np.frombuffer(floating, '<f4'))) > 1.01
    monkeypatch.setattr(postcut_framing, 'TOOLS', tmp_path)
    monkeypatch.setattr(ffmpeg_utils, 'get_ffmpeg_path', lambda: ff)
    for name in ('local-mouth-observations', 'local-scene-observations'):
        (tmp_path / name).touch()
    (tmp_path / 'lr-asd-postcut').mkdir()
    # No faces: the real input validator runs, no model downloads or fake winners.
    monkeypatch.setattr(postcut_asd, '_weights', lambda _: None)
    monkeypatch.setattr(postcut_asd, '_sessions', lambda _: (None, None, None))

    def local_run(cmd, **kwargs):
        if cmd[0] == ff and '-q:v' not in cmd:
            return subprocess.run(cmd, **kwargs)
        if cmd[0] == ff:
            for n in range(50):
                Path(cmd[-1] % n).touch()
            return SimpleNamespace(stdout=b'')
        if Path(cmd[0]).name == 'local-mouth-observations':
            return SimpleNamespace(stdout=b'1 1 0\n' * (len(cmd)-1))
        assert Path(cmd[0]).name == 'local-scene-observations'
        return SimpleNamespace(stdout=b'{"ok":true,"faces":[],"shoulders":[]}\n' * (len(cmd)-1))

    cut = postcut_framing.analyze_shot(wav, dict(id='test', start=0., end=2.), local_run, (960, 540))
    assert cut['check'] == 'compared'
    assert cut['audit']['reasons'] == {'missing_or_unstable_faces': 2}
    assert cut['framing_windows'] == []
