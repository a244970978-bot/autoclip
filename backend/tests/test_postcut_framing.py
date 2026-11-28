"""Final visual configuration must not change a single editorial cut."""
import pytest


def test_context_composition_and_ambiguous_group():
    from backend.services.postcut_framing import group_camera, speaker_camera
    observation = dict(ok=True, faces=[], shoulders=[[.27,.53,.10],[.77,.55,.12]])
    faces = [[[.27,.4,.06,.09,1,.1],[.76,.44,.07,.1,1,.1]]] * 25
    group = group_camera(faces, [observation]*4)
    def visible(k,x):
        l=k['focus_x']*(1-1/k['punch']);return l <= x <= l+1/k['punch']
    assert 1.1 < group['punch'] < 1.61 and all(visible(group,x) for x in (.22,.83))
    assert not group_camera([[]]*25, [])
    speaker=speaker_camera(dict(x=.78,y=.47,w=.05,h=.09), observation)
    assert 1.5 < speaker['punch'] <= 1.65 and visible(speaker,.78) and not visible(speaker,.27)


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
