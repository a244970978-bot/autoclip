"""Only synthetic data; the deeper review must not promote weak single-frame matches."""
import numpy as np
import pytest


def test_continuous_winner_includes_both_controls_and_other_faces():
    from backend.services.postcut_deep_asd import confirmed
    hi=np.ones(25)*2
    pos=[hi,hi-2,hi-1]; other=[hi-2,hi-1,hi]
    data={l:{0:pos,1:other} for l in [0,25,50]}
    motion={l:{0:True,1:False} for l in data}
    assert confirmed(data,motion)==[(0,0),(25,0),(50,0)]
    # No winner at the bridge: an isolated match on either side is not a shot.
    for bridge in ([hi,hi,hi-1],[hi,hi-2,hi],[hi-1.9,hi-2,hi-2]):
        assert confirmed({**data,25:{0:bridge,1:other}},motion)==[]
    assert confirmed({**data,25:{0:pos,1:pos}},motion)==[]
    assert confirmed(data,{**motion,25:{0:False,1:False}})==[]


def test_three_audio_conditions_share_video_and_six_context_lengths():
    from backend.services import postcut_deep_asd as deep
    calls=[]
    class Visual:
        def run(self,args,inputs):
            n=inputs['visual_feature'].shape[1];calls.append(n)
            return [np.zeros(n)]
    class Audio:
        def run(self,args,inputs):
            f=inputs['audio_feature'][0,:,0];return [f.reshape(-1,4).mean(axis=1)]
    class Fused:
        def run(self,args,inputs):
            return [inputs['audio_embed']+inputs['visual_embed']]
    n=150
    rng=np.random.default_rng(42)
    pcm=(rng.normal(size=640*n)*np.linspace(.01,.2,640*n)).astype(np.float32)
    scores=deep._ensemble(np.ones((n,2,2),np.uint8),pcm,(Audio(),Visual(),Fused()))
    assert scores.shape==(3,n) and all(i*25 in calls for i in range(1,7))
    assert np.all(scores[0]>scores[1]) and not np.all(scores[0]==scores[2])


def test_deep_keeps_incomplete_competitor_wide_and_only_one_unbroken_region(tmp_path, monkeypatch):
    from backend.services import postcut_deep_asd as deep
    from PIL import Image
    im=tmp_path/'generated.png'; yy,xx=np.mgrid[:200,:300]
    Image.fromarray(np.uint8(20+175*((xx//4+yy//4)%2))).save(im)
    n=100; pcm=np.ones(640*n,dtype='f4')*.3
    faces=[[(.3,.45,.18,.3,.99,.13+.08*(i%2)),(.7,.45,.17,.3,.99,.20)] for i in range(n)]
    fake=object()
    monkeypatch.setattr(deep.base,'_weights',lambda _:fake)
    monkeypatch.setattr(deep.base,'_sessions',lambda _:fake)
    old=deep._crop
    def crop(*args):
        ret=old(*args)
        if ret:
            frames,box,moving=ret
            return np.zeros_like(frames)+round(100*box[0]),box,moving
    monkeypatch.setattr(deep,'_crop',crop)
    def score(vis,pcm,sessions):
        assert sessions is fake and len(pcm)==len(vis)*640
        target=2 if vis.max()==30 else -3
        return np.array([[target]*len(vis),[target-2]*len(vis),[target-1]*len(vis)])
    monkeypatch.setattr(deep,'_ensemble',score)
    assert len(deep.active_regions([im]*n,faces,pcm))==4
    # Add an unresolved visible face in scene second 2; remaining single second cannot survive.
    faces[29].append((.9,.5,.09,.1,.91,.19))
    audit={};out=deep.active_regions([im]*n,faces,pcm,audit=audit)
    assert [w['start'] for w in out]==[2,3]
    assert audit['scored_windows']==3 and audit['accepted_windows']==2


def test_bound_review_is_read_only_and_stale_inputs_are_refused(tmp_path,monkeypatch):
    from backend.services import postcut_deep_asd as deep, postcut_framing as framing
    from backend.services.local_captions import CaptionError,digest
    raw=tmp_path/'raw';raw.mkdir()
    for name in ('input.mp4','input.srt'):(raw/name).write_bytes(b'synthetic')
    jid='2'*32;pid='3'*32
    scene=dict(id='s1',start=1.,end=6.,tempo=1.)
    ch=dict(id='T01',mode='hook_first',scenes=[scene],second_pass=dict(edit_hash='abc'))
    data=dict(id=pid,source_sha256=digest(raw/'input.mp4'),subtitle_sha256=digest(raw/'input.srt'),
              info=dict(width=640,height=360))
    class Workspace:
        def path(self,p):assert p==pid;return tmp_path
        def load(self,p):return data
        def _analysis_result(self,d,j):return None,dict(chapters=[ch]) if j==jid else None
        def primary_pick(self,d,r):return True
        def _preview_draft(self,d,r,c):return bool(c['second_pass']['edit_hash'])
    ws=Workspace()
    def compare(v,s,run,size,*,region_analyzer):
        assert s==scene and region_analyzer is deep.active_regions
        return {'check':'compared'}
    monkeypatch.setattr(framing,'analyze_shot',compare)
    def review(cid='T01',i=0):return deep.review_candidate_scene(ws,pid,jid,cid,i,None)
    assert review()=={'binding':{'version':framing.V,'source':data['source_sha256'],'captions':data['subtitle_sha256'],
                                 'job':jid,'clip':'T01','edit':'abc','cuts':[['s1',1.,6.,1.]],'scene_index':0},
                       'config':{'check':'compared'}}
    for cid,i in [('T02',0),('T01',-1),('../T01',0)]:
        with pytest.raises(CaptionError):review(cid,i)
    assert not list(tmp_path.glob('**/*.json'))
    def changed(*a,**kw):
        scene['start']=1.2
        return {'check':'compared'}
    monkeypatch.setattr(framing,'analyze_shot',changed)
    with pytest.raises(CaptionError):review()
    (raw/'input.srt').write_bytes(b'changed')
    with pytest.raises(CaptionError):review()
