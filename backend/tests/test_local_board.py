"""Isolated project board: imports wait behind the owned worker and never use private media."""
import io
import time

import pytest
from fastapi.testclient import TestClient
from backend.tests.test_local_captions import workspace, fixture_media, project, wait_job  # noqa: F401
from backend.services.local_captions import CaptionError, atomic

def source_bytes(fixture_media):return fixture_media[0].read_bytes()

def test_multiple_files_are_separate_durable_projects_no_decode_at_import(workspace, fixture_media):
    from backend.services.local_board import Board
    ws=workspace;board=Board(ws);b=source_bytes(fixture_media)
    # Another live task must not be touched to make room.
    ws.active={'pid':'f'*32,'job':'e'*32}
    try:
        first=board.ingest(io.BytesIO(b),'one.mp4','a'*32,'');other=board.ingest(io.BytesIO(b),'two.mp4','b'*32,'')
        assert first['project_id']!=other['project_id']
        assert first['state']==other['state']=='waiting'
        assert board.ingest(io.BytesIO(b),'one.mp4','a'*32,'')==first
        with pytest.raises(CaptionError):board.ingest(io.BytesIO(b+b'Z'),'one.mp4','a'*32,'')
        assert [k['id'] for k in board.projects()['projects']]==[other['project_id'],first['project_id']]
        assert board.tick() is False and ws.active['pid']=='f'*32
        assert not ws.load(first['project_id'])['jobs']
    finally:ws.active=None
    restarted=Board(ws)
    assert restarted.cancel(other['project_id'])['state']=='cancelled'
    ws.profile='fixture'
    assert restarted.tick()
    d=ws.load(first['project_id']);j=d['jobs'][0]
    assert j['one_click'] is True and j['pipeline']=='integrated_v3_1' and d['board']['job_id']==j['id']
    assert not restarted.tick()
    atomic(ws.path(d['id'])/'metadata'/('job-'+j['id'])/'result.json',dict(status='failed',error='cancelled',seconds=0))
    wait_job(ws,d['id'],j['id'])
    assert not restarted.tick() and ws.load(other['project_id'])['jobs']==[]

def test_card_rubric_uses_evidence_not_position_or_views():
    from backend.services.local_board import rubric
    assert rubric({'relevance':2,'novelty':1,'evidence':2,'payoff':1,'independence':2})==(4,['relevance','evidence','independence'])
    assert rubric({'evidence':2})==(None,[])
    assert rubric({'relevance':True,'novelty':1,'evidence':2,'payoff':1,'independence':2})==(None,[])

def install_field(ws,monkeypatch,*,good=True):
    from backend.tests import test_editorial_openings as op
    from backend.tests.test_frozen_term_field import playable_setup
    from backend.services.frozen_term_field import finish_frozen
    from backend.services.editorial_preselection import CONTEXT_KEYS
    prev=op.run
    def candidate(*a,**kw):
        c,stages,rows=prev(*a,**kw);c['id']='T01';c['title']='合成标题'
        c['selection'].update(criteria=dict(relevance=2,novelty=1,evidence=2,payoff=1,independence=2),reason='具体例子支持说明。')
        return c,stages,rows
    with monkeypatch.context() as mp:
        mp.setattr(op,'run',candidate)
        c,d,r,w,a=playable_setup()
    def reviewer(*args,**kwargs):return dict(dict.fromkeys(CONTEXT_KEYS,good),reason='具体例子收束。')
    final=finish_frozen(r,d,{c['id']:(w,a)},reviewer)
    pid='c'*32;jid='d'*32;final['pipeline']='integrated_v3_1'
    data=dict(d,id=pid,name='case.mp4',status='ready',revision=1,jobs=[dict(
        id=jid,kind='analyze',status='completed',one_click=True,subtitle_sha256=d['subtitle_sha256'],editing_request=r['editing_request'],
        hearing_policy=final['hearing_policy'],hearing_model='large-v3',pipeline='integrated_v3_1')])
    (ws.projects/pid).mkdir()
    ws.put(data);atomic(ws.path(pid)/'metadata'/('job-'+jid)/'chapters.json',final)
    return pid,jid,data,final


def test_real_sealed_cards_hide_restore_only_that_cut_and_reject_new_run(workspace,monkeypatch):
    from backend.services.local_board import Board,is_removed
    ws=workspace;board=Board(ws);pid,jid,d,report=install_field(ws,monkeypatch)
    c=board.cards(pid)['cards'][0]
    assert c['title']=='合成标题' and c['highlight']==report['chapters'][0]['selection']['evidence']['claim']['quote']
    assert c['stars']==4 and c['duration']>0 and c['primary'] and c['preview_url'].endswith('/T01?play=1')
    assert board.visibility(pid,jid,'T01',True)['hidden'] and is_removed(ws,pid,jid,'T01')
    assert Board(ws).cards(pid)['hidden_count']==1 and ws.load(pid)==d
    assert not board.visibility(pid,jid,'T01',False)['hidden']
    other=dict(d['jobs'][0],id='e'*32,status='queued');d['jobs'].append(other);ws.put(d)
    assert board.cards(pid)['cards']==[]
    with pytest.raises(CaptionError):board.visibility(pid,jid,'T01',True)


def test_rejected_candidate_does_not_receive_stars_or_playback_url(workspace,monkeypatch):
    from backend.services.local_board import Board
    pid,jid,_,_=install_field(workspace,monkeypatch,good=False)
    result=Board(workspace).cards(pid)
    assert {k:v for k,v in result.items() if k!='review'}==dict(project_id=pid,job_id=jid,state='empty',hidden_count=0,cards=[])


def test_limits_invalid_source_and_busy_item_cancellation_require_observed_job(workspace,fixture_media,monkeypatch):
    from backend.services import local_board as api
    ws=workspace;b=api.Board(ws);good=source_bytes(fixture_media)
    with pytest.raises(CaptionError):b.ingest(io.BytesIO(b'bad'),'broken.mp4','a'*32)
    assert ws.listing()==[] and not list(ws.root.glob('.board-upload-*'))
    first=b.ingest(io.BytesIO(good),'ok.mp4','a'*32)
    monkeypatch.setattr(api,'LIMIT',1)
    with pytest.raises(CaptionError,match='queue_full'):b.ingest(io.BytesIO(good),'another.mp4','b'*32)
    with pytest.raises(CaptionError):b.cancel(first['project_id'],'c'*32)
    ws.profile='fixture';b.tick();doc=ws.load(first['project_id']);job=doc['jobs'][0]
    for wrong in (None,'f'*32):
        with pytest.raises(CaptionError,match='revision_conflict'):b.cancel(doc['id'],wrong)
    assert b.cancel(doc['id'],job['id'])['state']=='transcribing'
    atomic(ws.path(doc['id'])/'metadata'/('job-'+job['id'])/'result.json',dict(status='failed',error='cancelled',seconds=0))
    done=wait_job(ws,doc['id'],job['id']);assert done['status']=='cancelled'


def test_http_route_import_projects_get_and_origin_protection(workspace,fixture_media,monkeypatch):
    from backend.services.local_board import Board
    from backend.local_captions_app import create_caption_app
    # Exercise production routes without invoking real inference. The independent
    # scheduler test below covers the running handoff using the fake file broker.
    monkeypatch.setattr(Board,'start',lambda self:None)
    app=create_caption_app(workspace)
    url='http://127.0.0.1:19784';headers={'Origin':url,'X-Autoclip-Local':'1'}
    with TestClient(app,base_url=url,client=('127.0.0.1',12345)) as client:
        files={'video':('sample.mp4',source_bytes(fixture_media),'video/mp4')}
        assert client.post('/api/board/import',data={'token':'d'*32},files=files).status_code==403
        assert client.get('/api/board/projects').json()['projects']==[]
        v=client.post('/api/board/import',data={'token':'d'*32},files=files,headers=headers)
        assert v.status_code==200 and v.json()['state']=='waiting'
        pid=v.json()['project_id']
        r=client.get('/api/board/projects').json()['projects'][0]
        assert r['id']==pid and not {'jobs','cues','draft','source_sha256'} & set(r)
        assert client.get('/api/board/projects/'+pid+'/cards').json()['cards']==[]
        stop=client.post('/api/board/projects/'+pid+'/cancel',json={},headers=headers)
        assert stop.status_code==200 and stop.json()['state']=='cancelled'


def test_scheduler_auto_dispatches_next_fifo_after_first_end_without_get(workspace,fixture_media):
    from backend.services.local_board import Board
    b=Board(workspace);workspace.profile='fixture';payload=source_bytes(fixture_media)
    ids=[b.ingest(io.BytesIO(payload), 'demo.mp4', n*32)['project_id'] for n in ('a','b')]
    b.start()
    def eventually(pid):
        for _ in range(100):
            jobs=workspace.load(pid)['jobs']
            if jobs and jobs[0]['status']=='running':return jobs[0]
            time.sleep(.04)
        pytest.fail('expected serial dispatch')
    try:
        for i,pid in enumerate(ids):
            j=eventually(pid)
            if not i:assert workspace.load(ids[1])['jobs']==[]
            if i:assert workspace.load(ids[0])['jobs'][0]['status']=='failed'
            atomic(workspace.path(pid)/'metadata'/('job-'+j['id'])/'result.json',dict(status='failed',error='model_unavailable',seconds=.1))
            wait_job(workspace,pid,j['id'])
    finally:b.close()
    assert all(len(workspace.load(pid)['jobs'])==1 for pid in ids)
    assert all(x['state']=='failed' and x['error']=='model_unavailable' for x in b.projects()['projects'])


def test_no_bound_report_fails_closed_not_completed_empty(workspace,monkeypatch):
    from backend.services.local_board import Board
    pid,jid,_,_=install_field(workspace,monkeypatch)
    (workspace.path(pid)/'metadata'/('job-'+jid)/'chapters.json').unlink()
    assert Board(workspace).cards(pid)['state']=='failed'

def test_bad_manifest_is_not_dispatched_and_other_project_remains_available(workspace,fixture_media):
    from backend.services.local_board import Board
    board=Board(workspace);bad=workspace.projects/('0'*32);bad.mkdir()
    manifest=bad/'caption-project.json';manifest.write_text('{broken')
    v=board.ingest(io.BytesIO(source_bytes(fixture_media)),'test.mp4','a'*32)
    states={p['id']:p['state'] for p in board.projects()['projects']}
    assert states=={bad.name:'failed',v['project_id']:'waiting'} and manifest.read_text()=='{broken'


def test_racing_retry_publishes_exactly_one_project(workspace,fixture_media):
    from concurrent.futures import ThreadPoolExecutor
    from backend.services.local_board import Board
    board=Board(workspace);b=source_bytes(fixture_media)
    def upload(_):return board.ingest(io.BytesIO(b),'sample.mp4','0'*32)['project_id']
    with ThreadPoolExecutor(max_workers=2) as t:ids=list(t.map(upload,range(2)))
    assert len(set(ids))==1 and len(workspace.listing())==1 and not workspace.load(ids[0])['jobs']


def test_missing_disk_space_leaves_no_queued_placeholder(workspace,fixture_media,monkeypatch):
    from backend.services.local_board import Board
    b=Board(workspace)
    def no_space(*_):raise CaptionError('disk_full')
    monkeypatch.setattr(workspace,'space',no_space)
    with pytest.raises(CaptionError,match='disk_full'):b.ingest(io.BytesIO(source_bytes(fixture_media)),'full.mp4','3'*32)
    assert b.projects()['projects']==[] and not list(workspace.root.glob('.board-upload-*'))

def test_queue_never_calls_unplayable_finished_analysis_ready(workspace,monkeypatch):
    from backend.services.local_board import Board
    pid,jid,data,r=install_field(workspace,monkeypatch,good=False)
    r['hearing_summary']=dict(attempted=1,audio_passed=0,qualified=0)
    atomic(workspace.path(pid)/'metadata'/('job-'+jid)/'chapters.json',r)
    board=Board(workspace)
    row=board.projects()['projects'][0]
    assert row['state']=='empty'
    assert row['playable_count']==0
    assert row['review']==dict(attempted=1,audio_passed=0,qualified=0,reason='speech_unconfirmed')
    assert board.cards(pid)['cards']==[]
    # A new live attempt supersedes the prior empty result, without restarting any task.
    data['jobs'].append(dict(data['jobs'][0],id='e'*32,status='running'))
    workspace.put(data)
    row=board.projects()['projects'][0]
    assert row['state']=='analyzing' and 'review' not in row


def test_genuine_completed_candidate_is_still_ready(workspace,monkeypatch):
    from backend.services.local_board import Board
    pid,*_=install_field(workspace,monkeypatch)
    board=Board(workspace)
    row=board.projects()['projects'][0]
    assert row['state']=='ready' and row['playable_count']==1
    assert board.cards(pid)['cards']

def test_keyword_failure_is_viewable_but_never_a_verified_recommendation(workspace,monkeypatch):
    from backend.services.local_board import Board
    pid,jid,d,r=install_field(workspace,monkeypatch,good=False)
    d['info'].update(width=768,height=432)
    workspace.put(d)
    # The cleaned body's own source, time and meaning checks are intact.
    # Only the sound-keyword review is unconfirmed; do not forge a passing seal.
    r['chapters'][0]['preselection_review']['status']='speech_unconfirmed'
    atomic(workspace.path(pid)/'metadata'/('job-'+jid)/'chapters.json',r)
    board=Board(workspace);result=board.cards(pid)
    assert len(result['cards'])==1
    card=result['cards'][0]
    assert card['preview_status']=='unverified' and card['primary'] is False
    assert card['stars'] is None and card['scores']=={}
    assert workspace.candidate_preview(pid,jid,'T01')['preview_status']=='unverified'
    assert workspace.load(pid)==d
    assert board.projects()['projects'][0]['unverified_count']==1
    # Missing coverage or invalid scene times still cannot become playable.
    r['reading']['coverage']['complete']=False
    atomic(workspace.path(pid)/'metadata'/('job-'+jid)/'chapters.json',r)
    assert board.cards(pid)['cards']==[]
