from backend.services import postcut_framing as f


def test_only_other_eligible_candidates_of_the_board_receive_steady_speaker_checks(tmp_path):
    from backend.services.editorial_preselection import POLICY
    data={'board':{'version':1},'info':{'duration':30}};job={'id':'j','pipeline':'integrated_v3_1',
        'one_click':True,'hearing_policy':POLICY,'hearing_model':'large-v3'}
    chapters=[{'id':'T01'},{'id':'T02'},{'id':'T03'},{'id':'T04'}]
    for c in chapters:c['scenes']=[dict(id='s',start=0,end=3)]
    report={'chapters':chapters,'editing_request':'fixture','hearing_policy':POLICY,'scope':[0,30]};seen=[];ev=[]
    def writer(folder,d,j,c,video,run,*,steady_sentence):
        assert steady_sentence and folder==tmp_path and d is data and j==job['id'];seen.append(c['id'])
    def verify(c,d,r):return c['id']!='T03'
    def playable(d,r,c):return None if c['id']=='T04' else {'scenes':c['scenes']}
    kw=dict(check=verify,preview=playable,writer=writer,clock=lambda *a,**k:None,terms=lambda *a,**k:None,checkpoint=lambda:None)
    f.frame_board_alternatives(tmp_path,data,job,report,{'chapter_id':'T01'},None,None,lambda *a:ev.append(a),**kw)
    assert seen==['T02'] and ev[-1][:2]==(1,1)
    for unavailable,legacy,pick in [({},job,{'chapter_id':'T01'}),(data,{}, {'chapter_id':'T01'}),(data,job,None)]:
        f.frame_board_alternatives(tmp_path,unavailable,legacy,report,pick,None,None,lambda *_:None,**kw)
    assert seen==['T02']


def test_each_eligible_alternative_uses_the_same_v3_cache_and_its_own_checked_clock(tmp_path,monkeypatch):
    from backend.services import final_caption_alignment as clock,caption_term_review as terms
    from backend.services import local_hearing_model as large,postcut_model as models
    from backend.services.editorial_preselection import POLICY
    job={'id':'j','pipeline':'integrated_v3_1','one_click':True,'hearing_policy':POLICY,'hearing_model':'large-v3'}
    data={'id':'p','board':{'version':1},'info':{'duration':30},'cues':[dict(id='a',text='合成示例',start=0.,end=3.)],
          'source_sha256':'src','subtitle_sha256':'sub','jobs':[job]}
    chapters=[dict(id=f'T{n:02}',scenes=[dict(id=f's{n}',start=0.,end=3.,first='a',last='a')]) for n in range(1,23)]
    report={'scope':[0,30],'editing_request':'fixture','hearing_policy':POLICY,'chapters':chapters}
    loads=[];audited=[];seen=[];progress=[]
    monkeypatch.setattr(large,'load_large_v3',lambda:loads.append(1) or object())
    def decode(video,spec,run,*,model_name):
        models.load(model_name);audited.append(spec[0][0])
        return [] if spec[0][0]=='s3' else [[(.1,2.9,'合成示例',.99)]]*2
    monkeypatch.setattr(clock,'decode',decode)
    from backend.services import caption_term_audio as a
    monkeypatch.setattr(a,'decode_term_readings',lambda *args,model_name: (models.load(model_name) and []))
    kw=dict(check=lambda c,*a:c['id']!='T02',preview=lambda d,r,c:dict(scenes=c['scenes']),
            writer=lambda *a,**k:seen.append(a[3]['id']),checkpoint=lambda:None)
    with models.shared_model():
        primary=models.load('large-v3') # the winner has already been checked
        f.frame_board_alternatives(tmp_path,data,job,report,{'chapter_id':'T01'},None,None,lambda *a:progress.append(a),**kw)
        assert models.load('large-v3') is primary
    assert loads==[1] and len(audited)==len(seen)==f.BOARD_ALTERNATIVE_LIMIT<20
    assert 'T01' not in seen and 'T02' not in seen
    for cid in seen:
        scene=next(c['scenes'] for c in chapters if c['id']==cid)
        check=clock.load_review(tmp_path,data,'j',cid,scene)
        assert bool(check)==(cid!='T03') # unverified timestamps never become checked
        assert terms.load_review(tmp_path,data,'j',cid,scene)['status']=='unavailable'
    assert not list(tmp_path.glob('*-T01.json')) and not list(tmp_path.glob('*-T02.json'))
    stages=[e[2] for e in progress];assert 'speaker_frame' in stages and 'postcut_captions' in stages


def test_alternative_second_pass_cancellation_and_legacy_isolation(tmp_path,monkeypatch):
    import pytest
    from backend.services.editorial_preselection import POLICY
    from backend.core.project_cancellation import JobStopped
    job=dict(id='j',one_click=True,pipeline='integrated_v3_1',hearing_policy=POLICY,hearing_model='large-v3')
    data=dict(board={'version':1},info={'duration':30})
    report={'hearing_policy':POLICY,'scope':[0,30],'chapters':[{'id':'T01'},{'id':'T02','scenes':[dict(id='s',start=0.,end=3.)]}],'editing_request':'request'}
    seen=[];ticks=[]
    def stop():
        ticks.append(1)
        if len(ticks)==3:raise JobStopped()
    kw=dict(check=lambda *a:True,preview=lambda *a:dict(scenes=[dict(id='s',start=0.,end=3.)]),
            writer=lambda *a,**k:seen.append('camera'),checkpoint=stop,clock=lambda *a,**k:seen.append('clock'),
            terms=lambda *a,**k:seen.append('terms'))
    def run(d,j,r):f.frame_board_alternatives(tmp_path,d,j,r,{'chapter_id':'T01'},None,None,lambda *a:None,**kw)
    for d,j,r in [({},job,report),(data,dict(job,hearing_model='small'),report),(data,job,dict(report,scope=[5,30]))]:
        run(d,j,r)
    assert seen==ticks==[]
    with pytest.raises(JobStopped):run(data,job,report)
    assert 'camera' in seen and 'terms' not in seen
