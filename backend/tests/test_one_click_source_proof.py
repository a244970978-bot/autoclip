"""Synthetic receipts only: fresh one-click cannot screen before whole-source listening."""
from copy import deepcopy
import pytest

from backend.services.caption_acoustic_revision import build_revision
from backend.services.local_captions import CaptionError,atomic,digest
from backend.tests.test_local_captions import workspace,fixture_media,project  # noqa: F401


def fixture(tmp):
    pid='a'*32; jid='b'*32;proj=tmp/'projects'/pid
    raw=proj/'raw';raw.mkdir(parents=True);v=raw/'input.mp4';v.write_bytes(b'not a real video: decoder seam')
    sub=raw/'input.srt';sub.write_bytes(b'synthetic')
    tag='测试词。';d=dict(id=pid,source_sha256=digest(v),subtitle_sha256=digest(sub),revision=2,
              info={'duration':31},cues=[dict(id='c01',text=tag,start=5.,end=6.),dict(id='c02',text='人工修订。',original_text='旧字。',start=24.,end=25.)],jobs=[])
    j=dict(id=jid,kind='analyze',one_click=True,hearing_policy='opening_claim_v1');f=proj/'metadata'/('job-'+jid);f.mkdir(parents=True)
    def decoder(a,b):return [dict(start=row['start']+.01,end=row['end']-.01,prob=.95,text=row['text']) for row in d['cues'] if a<=row['start']<row['end']<=b]
    def build(video,data,run,*,terms,progress):
        return build_revision(video,data,run,terms=terms,decoder=decoder,progress=progress)
    return proj,d,j,f,build


def test_fresh_listen_then_reuse_exact_receipt_without_touching_text(tmp_path):
    from backend.services import one_click_source_proof as m
    from backend.services.caption_proof_workspace import read_proof
    proj,d,job,folder,build=fixture(tmp_path);before=deepcopy(d['cues']);events=[]
    report,summary=m.prepare_source_proof(proj,d,job,{'polish_input':None},None,lambda *r:events.append(r),builder=build)
    assert d['cues']==before and summary['mode']=='generated' and summary['applied']==0
    assert summary['proof_job']==job['id'] and summary['checksum']==report['checksum'] and events[0][-1]=='proofread'
    assert not any(k in summary for k in ('rows','text','reading','words'))
    d['jobs']=[dict(job,status='completed',source_proof_checksum=report['checksum'],subtitle_sha256=d['subtitle_sha256'])]
    assert read_proof(proj,d,job['id'])==report
    new=dict(job,id='c'*32);(proj/'metadata'/('job-'+new['id'])).mkdir()
    reused,ref=m.prepare_source_proof(proj,d,new,{},None,lambda *_:None,builder=lambda *a,**kw:pytest.fail('redundant decoding'))
    assert ref['mode']=='reused' and ref['proof_job']==job['id'] and reused==report
    assert not (proj/'metadata'/('job-'+new['id'])/'acoustic-revision.json').exists()
    rr=deepcopy(d);rr['cues'][0]['text']='另一个字'
    with pytest.raises(CaptionError):read_proof(proj,rr,job['id'])
    d['jobs'][0]['source_proof_checksum']='0'*64
    with pytest.raises(CaptionError):read_proof(proj,d,job['id'])


def test_prior_manual_proof_and_bounded_manual_or_locked_analysis(tmp_path):
    from backend.services import one_click_source_proof as m
    proj,d,job,folder,build=fixture(tmp_path)
    r=build(proj/'raw/input.mp4',d,None,terms=[],progress=lambda *_:None)
    atomic(folder/'acoustic-revision.json',r)
    d['jobs']=[dict(id=job['id'],kind='proofread',status='completed',subtitle_sha256=d['subtitle_sha256'])]
    new=dict(job,id='c'*32);(proj/'metadata'/('job-'+new['id'])).mkdir()
    args=(proj,d,new,{},None,lambda *_:None)
    reused,ref=m.prepare_source_proof(*args,builder=lambda *a,**kw:pytest.fail('duplicate'))
    assert ref['mode']=='reused' and reused==r
    for j,task in ((dict(new,one_click=False),{}),(dict(new,rehear_from=job['id']),{}),(new,{'polish_input':{'chapters':[]}})):
        assert m.prepare_source_proof(proj,d,j,task,None,lambda *_:None,builder=lambda *_:pytest.fail())==(None,None)


def test_suspect_words_do_not_enter_editors_prompt_as_verified_transcript(tmp_path):
    from backend.services import one_click_source_proof as m
    proj,d,job,folder,build=fixture(tmp_path)
    r=build(proj/'raw/input.mp4',d,None,terms=[],progress=lambda *_:None)
    r['rows'][0].update(status='review',after='不应传作原话',reason='protected_content')
    calls=[]
    def inspect(sys,p,**kw):calls.append(p);return {}
    f=m.annotate_source_reading(inspect,r)
    raw={'stage':'read','rows':[[x['id'],x['text']] for x in d['cues']]}
    f('test',raw);f('test',dict(stage='screen',units=[[1,5,6,'测试词。'],[2,24,25,'人工修订。']]))
    assert 'source_review' not in raw and calls[0]['rows']==raw['rows']
    assert calls[0]['source_review']['needs_listener']==[[1,1]] and calls[1]['source_review']['needs_listener']==[[1,1]]
    assert '不应传作原话' not in str(calls) and calls[0]['source_review']['applied']==0


def test_worker_orders_full_sound_before_model_and_shares_same_bound_receipt_with_rescue(tmp_path,monkeypatch):
    import json,os,sys
    from contextlib import contextmanager
    from backend import local_captions_worker as worker
    from backend.services import (one_click_source_proof as src,reassembly_runtime as runtime,
                                  editorial_selection as selection,editorial_polish as polish,
                                  editorial_stable_passages as stable,local_captions as captions)
    proj,d,j,folder,build=fixture(tmp_path)
    j['editing_request']={'version':1,'text':'完整的测试观点'}
    atomic(folder/'task.json',dict(job=j,project=d,scope=[0,31],polish_input=None))
    monkeypatch.setenv('AUTOCLIP_DATA_DIR',str(tmp_path))
    monkeypatch.setattr(sys,'argv',['test',str(folder/'task.json'),str(os.getppid())])
    monkeypatch.setattr(sys,'addaudithook',lambda *_:None)
    monkeypatch.setattr(worker.signal,'signal',lambda *_:None)
    from types import SimpleNamespace
    monkeypatch.setattr(worker.threading,'Thread',lambda *a,**kw:SimpleNamespace(start=lambda:None))
    real=src.prepare_source_proof;trace=[];captured={}
    def prepare(*a,**k):
        p,s=real(*a,**k,builder=build)
        trace.append('full_audio');captured.update(receipt=p);return p,s
    monkeypatch.setattr(src,'prepare_source_proof',prepare)
    @contextmanager
    def model(_):
        assert (folder/'acoustic-revision.json').is_file()
        trace.append('open_text_model')
        def call(sys,p,**k):
            assert p['rows']==[[s['id'],s['text']] for s in d['cues']] and p['source_review']['applied']==0
            trace.append('current_text_with_caution')
        yield call
    monkeypatch.setattr(runtime,'local_model',model)
    def select(cues,scope,duration,call,measure,progress,**options):
        call('synthetic',{'stage':'read','rows':[[s['id'],s['text']] for s in cues]},schema={},max_tokens=10)
        return dict(chapters=[{'id':'T01'}])
    monkeypatch.setattr(selection,'select_edits',select)
    monkeypatch.setattr(polish,'polish_report',lambda batch,*a,**kw:dict(batch,hearing_summary={'qualified':0,'attempted':1}))
    monkeypatch.setattr(captions.CaptionWorkspace,'primary_pick',lambda *a:None)
    def rescue(r,data,p,*rest):
        assert p is captured['receipt'];trace.append('same_full_evidence');return {'chapters':[]}
    monkeypatch.setattr(stable,'propose_stable_passages',rescue)
    assert worker.main()==0
    assert trace==['full_audio','open_text_model','current_text_with_caution','same_full_evidence']
    out=json.loads((folder/'chapters.json').read_text());result=json.loads((folder/'result.json').read_text())
    assert result['source_proof_checksum']==captured['receipt']['checksum']==out['source_acoustic_review']['checksum']
    assert out['acoustic_passage_review']['proof_job']==j['id'] and 'rows' not in out['source_acoustic_review']


def test_persisted_broker_completion_is_readable_at_the_existing_editor_route(workspace,project):
    from fastapi.testclient import TestClient
    from backend.local_captions_app import create_caption_app
    from backend.tests.test_local_captions import wait_job
    from backend.services.caption_proof_workspace import proof_carrier
    pid=project['id'];p=workspace.path(pid);workspace.profile='synthetic-broker'
    raw=p/'raw/input.mp4'
    def decoder(a,b):
        return [dict(start=r['start']+.1,end=r['end']-.1,prob=.95,text=r['text'])
                for r in project['cues'] if a<=r['start'] and r['end']<=b]
    receipt=build_revision(raw,project,None,terms=[],decoder=decoder,model_name='large-v3')
    job=workspace.one_click(pid,brief='比较测试');jid=job['id']
    folder=p/'metadata'/('job-'+jid)
    atomic(folder/'acoustic-revision.json',receipt)
    atomic(folder/'result.json',dict(status='completed',seconds=1,source_proof_checksum=receipt['checksum']))
    done=wait_job(workspace,pid,jid)
    assert done['status']=='completed' and proof_carrier(done) and done['source_proof_checksum']==receipt['checksum']
    base='http://127.0.0.1:19784'
    with TestClient(create_caption_app(workspace),base_url=base,client=('127.0.0.1',1234)) as cli:
        pre=workspace.load(pid);seen=cli.get(f'/api/projects/{pid}/proofread/{jid}')
        assert seen.status_code==200 and seen.json()['total']==len(project['cues'])
        assert 'evidence' not in seen.json() and workspace.load(pid)==pre
        other=workspace.edit_captions(pid,pre['revision'],[{'id':pre['cues'][0]['id'],'text':'独立新修订'}])
        assert other['revision']>pre['revision'] and cli.get(f'/api/projects/{pid}/proofread/{jid}').status_code!=200


def test_locked_field_drops_previous_generated_proof_claim(tmp_path,monkeypatch):
    from backend.tests.test_editorial_rehear import fixture as failed_fixture
    from backend.services.editorial_rehear import failed_field
    d,p,jid,report=failed_fixture(monkeypatch,tmp_path)
    report['source_acoustic_review']=dict(mode='generated',proof_job=jid)
    atomic(p/'metadata'/('job-'+jid)/'chapters.json',report)
    assert 'source_acoustic_review' not in failed_field(p,d,jid)


def test_invalid_completion_is_not_reused_and_partial_new_result_is_not_published(tmp_path):
    from backend.services import one_click_source_proof as m
    proj,d,old,f,build=fixture(tmp_path)
    broken=build(proj/'raw/input.mp4',d,None,terms=[],progress=lambda *_:None)
    broken['coverage']['windows_decoded']-=1
    atomic(f/'acoustic-revision.json',broken)
    d['jobs']=[dict(old,source_proof_checksum=broken['checksum'],status='completed',subtitle_sha256=d['subtitle_sha256'])]
    new=dict(old,id='c'*32);newdir=proj/'metadata'/('job-'+new['id']);newdir.mkdir()
    assert m.find_source_proof(proj,d)==(None,None)
    with pytest.raises(CaptionError,match='revision_conflict'):
        m.prepare_source_proof(proj,d,new,{},None,lambda *_:None,builder=lambda *a,**kw:broken)
    assert not (newdir/'acoustic-revision.json').exists()
