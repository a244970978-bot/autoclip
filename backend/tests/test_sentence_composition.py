"""Synthetic per-frame evidence. A one-second preview is never a sentence proof."""
from copy import deepcopy
import hashlib
import json
import pytest

from backend.services.final_caption_alignment import cut_spec, signature, VERSION
from backend.services.local_captions import atomic, CaptionError
from backend.services.postcut_framing import binding


@pytest.fixture
def example(tmp_path):
    from backend.services import sentence_composition as sc
    jid='a'*32; folder=tmp_path.resolve()/'metadata'/('job-'+jid);folder.mkdir(parents=True)
    scene=dict(id='s',start=10.,end=22.,first='c1',last='c2',tempo=1.10)
    chapter=dict(id='T02',scenes=[scene],second_pass=dict(edit_hash='d'*64,passed=True))
    cues=[dict(id='c1',text='Previous. A full ',start=11.,end=13.8),dict(id='c2',text='sentence. Next.',start=13.8,end=17.)]
    data=dict(info=dict(width=960,height=540,duration=40),cues=cues,source_sha256='b'*64,subtitle_sha256='c'*64)
    draft=dict(scenes=[dict(scene,punch=1.,framing_windows=[])])
    atomic(folder/'final-caption-clock-T02.json', dict(version=VERSION,source=data['source_sha256'],sub=data['subtitle_sha256'],
           job=jid,clip='T02',spec=signature(cut_spec([scene])),complete=True,checked=2,fixes=[]))
    text=hashlib.sha256(b'afullsentence').hexdigest()
    bounds=dict(first='c1',begin=10,last='c2',stop=9,reads=[[12.,15.97,text],[12.03,15.98,text]],reviews=['context','complete'],context_hash=sc.sentence_context_hash(data,'c1','c2'))
    speaker=8; a=50; b=150; box=[.25,.36,.35,.64]
    bodies=[[i,*box] for i in range(a,b,5)]
    frames=[[i,speaker,.32,.41,.04,.07,[1,[[.97,.97,0.,.29]]]] for i in range(a,b)]
    proof=dict(bindings=binding(data,jid,chapter),scene_id='s',size=[960,540],epoch=10.,first_frame=a,stop_frame=b,
               bounds=bounds,windows=[[i,i+25,speaker,1.95,.9,.43,[1.9]] for i in range(a,b,25)],
               bodies=bodies,frames=frames,measured_crop=sc.sentence_camera((960,540),bodies))
    return (folder,data,jid,chapter,draft),proof


def test_sentence_stays_one_locked_shot_without_touching_previous_preview_or_plan(example):
    from backend.services.sentence_composition import save_sentence_proof,load_sentence_proof
    args,m=example; folder=args[0]; prev=folder/'composition-preview-T02.json'; prev.write_bytes(b'older one-second receipt')
    before=deepcopy(args[-1]); p=save_sentence_proof(*args,m)
    assert p==load_sentence_proof(*args) and p['whole_sentence'] and (p['start'],p['end'])==(2.,6.)
    assert .26<p['body_share']<.4 and p['foreground_share']==.29 and args[-1]==before
    assert prev.read_bytes()==b'older one-second receipt' and len(list(folder.iterdir()))==3


@pytest.mark.parametrize('bad', ['gap','swap','jump','cross_cut','short','letter','stale_cue','punct_only','semantic','audio_partial',
                                 'alter_clock','outside_margin','overlap','block_swap','negative','shift','missing_body','wrong_body',
                                 'foreground','outlier','wrong_crop','epoch','end_of_cut','wrong_scene','repeated_cue','falsify','symlink','unrelated','two_faces','two_masks','rival_in_mask'])
def test_missing_sentence_evidence_never_returns_a_crop(example,bad):
    from backend.services.sentence_composition import load_sentence_proof,save_sentence_proof
    args,m=example
    if bad=='gap':m['frames'].pop(47)
    elif bad=='swap':m['frames'][32][1]=7
    elif bad=='jump':m['frames'][33][2]=.60
    elif bad=='cross_cut':args[-1]['scenes'][0]['end']=15.
    elif bad=='short':m['stop_frame']=75
    elif bad=='letter':m['bounds']['begin']+=1
    elif bad=='stale_cue':args[1]['cues'][1]['text']='Something else'
    elif bad=='punct_only':m['bounds']['begin']=-1
    elif bad=='semantic':m['bounds']['reviews']=['complete']
    elif bad=='audio_partial':m['bounds']['reads'][1][0]=11.80
    elif bad=='alter_clock':(args[0]/'final-caption-clock-T02.json').unlink()
    elif bad=='outside_margin':m['bounds']['reads'][0][0]=12.51
    elif bad=='overlap':m['windows'][1][0]-=1
    elif bad=='block_swap':m['windows'][1][2]+=1
    elif bad=='negative':m['windows'][1][4]=-.1
    elif bad=='shift':m['windows'][1][5]=0
    elif bad=='missing_body':m['bodies'].pop(5)
    elif bad=='wrong_body':m['bodies'][1][1]=.76
    elif bad=='foreground':
        for f in m['frames']:f[-1][1][0][-1]=.11
    elif bad=='outlier':m['frames'][44][-1][1][0][-1]=.03
    elif bad=='two_faces':m['frames'][55][-1][0]=2
    elif bad=='two_masks':m['frames'][55][-1][1].append([.95,.97,.01,.30])
    elif bad=='rival_in_mask':m['frames'][55][-1][1][0][2]=.54
    elif bad=='wrong_crop':m['measured_crop']['focus_x']+=.01
    elif bad=='epoch':m['epoch']-=1
    elif bad=='end_of_cut':m['epoch']+=10
    elif bad=='wrong_scene':m['scene_id']='different'
    elif bad=='repeated_cue':args[1]['cues'][1]['id']='c1'
    elif bad=='unrelated':m['bindings']['edit']='a'*64
    elif bad in ('falsify','symlink'):
        save_sentence_proof(*args,m); p=args[0]/'sentence-composition-T02.json'
        if bad=='falsify':
            r=json.loads(p.read_text()); r['measurement']['frames'][3][1]+=1;atomic(p,r)
        else:p.rename(p.with_suffix('.copy')); p.symlink_to(p.with_suffix('.copy'))
        assert load_sentence_proof(*args) is None
        return
    with pytest.raises((ValueError,CaptionError)):save_sentence_proof(*args,m)
    assert load_sentence_proof(*args) is None


def test_unique_instance_in_physical_crop_not_a_two_person_combined_box():
    from backend.services.sentence_composition import mask_witness
    seen=dict(ok=True,maskok=True,faces=[[.2,.3,.5,.66],[.65,.3,.8,.6]],
              masks=[dict(face=.98,other_faces=[.96,.05],area=.31),dict(face=.01,other_faces=[.02,.99],area=.18)])
    assert mask_witness(seen,[.35,.48,.30,.36])==[1,[[.98,.96,.05,.31],[.01,.02,.99,.18]]]
    seen['masks'][0]['other_faces'][1]=.63
    with pytest.raises(ValueError):mask_witness(seen,[.35,.48,.30,.36])


def test_predefined_overlapping_sentence_sweep_must_include_every_window_and_exact_tail(example):
    from backend.services.sentence_composition import save_sentence_proof,load_sentence_proof
    args,m=example
    # Make the final stride shorter. The last 25 frames must still be tested.
    m['windows']=[[i,i+25,8,2.1,1.1,.55,[1.8]] for i in range(50,126,15)]
    assert save_sentence_proof(*args,m)['whole_sentence']
    m['stop_frame']+=1
    m['frames'].append([150,*deepcopy(m['frames'][-1][1:])])
    m['bodies'].append([150,*m['bodies'][-1][1:]])
    m['windows'].append([126,151,8,1.9,1.0,.54,[1.7]])
    assert save_sentence_proof(*args,m)==load_sentence_proof(*args)
    for excluded in (0,2,-1):
        wrong=deepcopy(m)
        wrong['windows'].pop(excluded)
        with pytest.raises(ValueError):save_sentence_proof(*args,wrong)
    for field,value in ((0,124),(2,9),(5,.09)):
        wrong=deepcopy(m);wrong['windows'][4][field]=value
        with pytest.raises(ValueError):save_sentence_proof(*args,wrong)
