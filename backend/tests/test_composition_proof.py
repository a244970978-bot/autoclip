"""Synthetic witnesses only; a proof is never an export camera or approval."""
from copy import deepcopy
import json

import pytest

from backend.services.composition_proof import load_proof, save_proof
from backend.services.final_caption_alignment import VERSION, cut_spec, signature
from backend.services.local_captions import atomic
from backend.services.postcut_framing import apply_framing, binding, camera


@pytest.fixture
def parent(tmp_path):
    jid = '1'*32
    folder = tmp_path.resolve()/'metadata'/('job-'+jid)
    folder.mkdir(parents=True)
    data = dict(source_sha256='2'*64, subtitle_sha256='3'*64, info=dict(width=960,height=540,duration=60), cues=[])
    scene = dict(id='edit-1', start=21., end=25.)
    chapter = dict(id='T02', scenes=[scene], second_pass=dict(edit_hash='4'*64,passed=True))
    bound = binding(data,jid,chapter)
    face = dict(x=.32,y=.41,w=.04,h=.07)
    boxes = [[.25,.36,.35,.64] for _ in range(5)]
    normal = camera(.28/.90,.30,.5,960/560)
    shot = dict(**scene,punch=1.,focus_x=.5,focus_y=.5,framing_windows=[dict(kind='speaker',start=1.,end=2.,**normal)])
    atomic(folder/'postcut-framing-T02.json', dict(**bound,settings=[shot]))
    atomic(folder/'final-caption-clock-T02.json',
           dict(version=VERSION,source=bound['source'],sub=bound['captions'],job=jid,clip=chapter['id'],
                spec=signature(cut_spec([scene])),complete=True,checked=1,fixes=[]))
    evidence = dict(bindings=bound,scene_id=scene['id'],start=1.,end=2.,source_start=22.,
                    source_size=[960,540],face=face,body_samples=boxes)
    return (folder, data, jid, chapter, dict(scenes=[scene])), evidence


def test_small_native_preview_does_not_change_or_approve_draft(parent):
    args, m = parent
    base = deepcopy(args[-1])
    expected = save_proof(*args,m)
    assert expected == load_proof(*args)
    assert set(expected) == {'scene_id','start','end','punch','focus_x','focus_y','crop_width','crop_height','body_share'}
    assert .26 < expected['body_share'] < .40 and 260 < expected['crop_width'] < 310
    assert 3 < expected['punch'] < 3.3 and expected['crop_height'] < 190
    assert args[-1] == base and apply_framing(*args)['scenes'][0]['framing_windows'][0]['punch'] < 1.72
    assert all('approval' not in f.name for f in args[0].iterdir())
    m['body_samples'][0] = None
    assert save_proof(*args,m) == expected  # exactly four of five is enough


@pytest.mark.parametrize('bad', ['missing','other_person','nan','size','clock','source','edit','count','group','signed_crop',
                                'symlink','drift','multi','absent_clock','ambiguous','traversal','unchecked','partial','unsafe'])
def test_proof_fails_closed(parent,bad):
    args, m = parent
    folder, data, jid, chapter, draft = args
    save_proof(*args,m)
    path = folder/'composition-preview-T02.json'
    record = json.loads(path.read_text())
    m = record['measurement']
    if bad == 'missing': m['body_samples'][:2] = [None,None]
    elif bad == 'other_person': m['face']['x'] = .7
    elif bad == 'nan': m['body_samples'][2][3] = float('nan')
    elif bad == 'size': data['info']['height'] = 500
    elif bad == 'clock': m['source_start'] += .01
    elif bad == 'source': data['source_sha256'] = '5'*64
    elif bad == 'edit': chapter['second_pass']['edit_hash'] = '5'*64
    elif bad == 'count': m['body_samples'].append(m['body_samples'][0])
    elif bad == 'multi': m['body_samples'][1] = [m['body_samples'][0],m['body_samples'][1]]
    elif bad == 'ambiguous': m['body_samples'][1] = False
    elif bad == 'unsafe': m['face']['x'] -= .23; m['body_samples'] = [[.01,.36,.13,.64]]*5
    elif bad == 'partial': m['end'] += .25
    elif bad == 'drift': draft['scenes'] = [dict(draft['scenes'][0],tempo=1.10)]
    elif bad == 'traversal': chapter['id'] = '../T02'
    elif bad == 'unchecked': chapter['second_pass']['passed'] = False
    elif bad == 'absent_clock': (folder/'final-caption-clock-T02.json').unlink()
    elif bad == 'signed_crop': record['punch'] = 4
    elif bad == 'group':
        f = folder/'postcut-framing-T02.json'
        normal = json.loads(f.read_text())
        normal['settings'][0]['framing_windows'][0].update(kind='group',punch=1.55)
        atomic(f,normal)
        record['seal']['framing'] = signature(normal)  # A genuine group crop still cannot authorize this.
    elif bad == 'symlink': path.rename(folder/'orig'); path.symlink_to(folder/'orig')
    if bad != 'symlink': path.write_text(json.dumps(record))
    assert load_proof(*args) is None


def test_forged_speaker_window_cannot_replace_a_missing_receipt(parent):
    args,m = parent
    (args[0]/'postcut-framing-T02.json').unlink()
    args[-1]['scenes'][0]['framing_windows'] = [dict(kind='speaker',start=1.,end=2.,punch=1.7,focus_x=.5,focus_y=.5)]
    with pytest.raises(ValueError): save_proof(*args,m)
    assert not (args[0]/'composition-preview-T02.json').exists()


def test_symlinked_job_ancestor_cannot_alias_the_proof(parent):
    args, m = parent
    folder, *other = args
    save_proof(*args,m)
    alias = folder.parent.parent/'alias'
    alias.symlink_to(folder.parent.parent, target_is_directory=True)
    indirect = alias/'metadata'/folder.name
    assert load_proof(indirect,*other) is None
    with pytest.raises(ValueError): save_proof(indirect,*other,m)
