"""Synthetic source, word evidence and optional local bundle only; no network or real weights."""
import json
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient
from backend.local_captions_app import create_caption_app
from backend.services import caption_acoustic_revision as ac, local_hearing_model as m
from backend.services.caption_proof_workspace import read_proof,visible
from backend.services.local_captions import CaptionError,atomic
from backend.tests.test_caption_acoustic_revision import fixture as source
from backend.tests.test_optional_hearing_model import fixture as bundle
from backend.tests.test_local_captions import workspace,fixture_media,project,wait_job  # noqa: F401

LARGE='edaa852ec7e145841d8ffdb056a99866b5f0a478'
SMALL='536b0662742c02347bc0e980a01041f333bce120'


def test_new_large_proof_and_legacy_small_have_distinct_model_evidence(tmp_path,monkeypatch):
    p,d,ws=source(tmp_path);calls=[]
    def decode(a,b):return [dict(w) for w in ws if a<=w['start'] and w['end']<=b]
    real=ac.HearingSession
    def observed(*args,**kw):
        calls.append(kw.get('model_name','small'))
        return real(*args,**kw)
    monkeypatch.setattr(ac,'HearingSession',observed)
    small=ac.build_revision(p,d,None,terms=[],decoder=decode)
    large=ac.build_revision(p,d,None,model_name='large-v3',terms=[],decoder=decode)
    assert calls==['small','large-v3']
    assert small['version']=='source_acoustic_revision_1' and ac.valid_revision(small,d)
    assert ac.valid_revision(large,d,expected_model='large-v3') and not ac.valid_revision(large,d)
    assert not ac.valid_revision(small,d,expected_model='large-v3') and large['checksum']!=small['checksum']
    for r,name,rev in ((small,'small',SMALL),(large,'large-v3',LARGE)):
        ui=visible(r,dict(d,revision=1))
        assert (ui['model_name'],ui['model_revision'])==(name,rev)
        assert r['rows'][1]['reason']=='lexical_change_needs_listener' and ui['rows'][1]['kind']=='review'
    for k,value in [('model_revision',SMALL),('model_name','small'),('version',small['version'])]:
        tamper=dict(large,**{k:value});tamper['checksum']=ac.signature({k:v for k,v in tamper.items() if k!='checksum'})
        assert not ac.valid_revision(tamper,d,expected_model='large-v3')
    # Even if someone re-seals extra comparison-model metadata, legacy small cannot impersonate it.
    fake=dict(small,model_name='large-v3',model_revision=LARGE)
    fake['checksum']=ac.signature({k:v for k,v in fake.items() if k!='checksum'})
    assert not ac.valid_revision(fake,d)
    with pytest.raises(CaptionError,match='model_unavailable'):ac.build_revision(p,d,None,model_name='auto',terms=[],decoder=decode)


def test_presence_and_api_optin_without_default_scans_or_silent_fallback(workspace,project,tmp_path,monkeypatch):
    folder,files=bundle(tmp_path);monkeypatch.setattr(m,'ROOT',tmp_path)
    monkeypatch.setattr(m,'proposal',lambda:dict(files=files))
    actual=m.verify_large_v3;checks=[]
    def check():
        checks.append(1);return actual()
    monkeypatch.setattr(m,'verify_large_v3',check)
    workspace.profile='test-broker'
    base='http://127.0.0.1:19784';url='/api/projects/'+project['id']+'/proofread'
    headers={'origin':base,'x-autoclip-local':'1'}
    with TestClient(create_caption_app(workspace),base_url=base,client=('127.0.0.1',1234)) as cli:
        def get_state():
            return {x['name']:x['state'] for x in cli.get('/api/proofread/models').json()['models']}
        assert get_state()=={'small':'default','large-v3':'present_unverified'} and not checks
        bad=cli.post(url+'?model_name=other',json={},headers=headers)
        assert bad.status_code==422 and not workspace.load(project['id'])['jobs']
        assert cli.post(url,json={'model_name':'large-v3'},headers=headers).status_code==422
        # Correct size but wrong digest is not called "verified" at discovery and cannot start a job.
        weights=folder/'model.bin';orig=weights.read_bytes();weights.write_bytes(b'x'*len(orig))
        fail=cli.post(url+'?model_name=large-v3',json={},headers=headers)
        assert fail.json()=={'error':'model_changed'} and not workspace.load(project['id'])['jobs']
        weights.unlink()
        assert get_state()['large-v3']=='not_prepared' and len(checks)==1
        assert cli.post(url+'?model_name=large-v3',headers=headers).json()=={'error':'model_unavailable'}
        weights.write_bytes(orig)
        out=cli.post(url+'?model_name=large-v3',json={},headers=headers)
        assert out.status_code==200 and len(checks)==3
        jid=out.json()['job']['id'];f=workspace.path(project['id'])/'metadata'/('job-'+jid)
        assert json.loads((f/'task.json').read_text())['job']['proof_model']=='large-v3'
        atomic(f/'result.json',dict(status='failed',error='cancelled',seconds=0))
        assert wait_job(workspace,project['id'],jid)['status']=='failed'
        for j in workspace.load(project['id'])['jobs']:assert j.get('kind')=='proofread'
        old=cli.post(url,json={},headers=headers)
        assert old.status_code==200 and len(checks)==3
        j=old.json()['job'];assert j.get('proof_model','small')=='small'
        f=workspace.path(project['id'])/'metadata'/('job-'+j['id'])
        atomic(f/'result.json',dict(status='failed',error='cancelled',seconds=0))
        wait_job(workspace,project['id'],j['id'])


def test_default_one_click_never_reads_or_relabels_an_explicit_large_comparison(workspace,project):
    from backend.services.one_click_source_proof import find_source_proof
    from backend.services.caption_proof_workspace import make_copy
    pid=project['id'];p=workspace.path(pid);base=deepcopy(project['cues'])
    def decode(a,b):
        return [dict(start=c['start']+.05,end=c['end']-.05,prob=.96,text='高科制造' if i==1 else c['text'])
                for i,c in enumerate(base) if a<=c['start'] and c['end']<=b]
    big=ac.build_revision(p/'raw/input.mp4',project,None,terms=[],model_name='large-v3',decoder=decode)
    jid='c'*32;f=p/'metadata'/('job-'+jid);f.mkdir();atomic(f/'acoustic-revision.json',big)
    owner=dict(kind='proofread',id=jid,status='completed',proof_model='large-v3',proof_checksum=big['checksum'],subtitle_sha256=project['subtitle_sha256'])
    project['jobs']=[owner];workspace.put(project)
    assert read_proof(p,project,jid)==big and find_source_proof(p,project)==(None,None)
    fields=visible(big,project)
    assert fields['review_count']==1 and fields['rows'][0]['kind']=='review'
    new=make_copy(workspace,pid,jid,project['revision'],[base[1]['id']]);copy=workspace.load(new['id'])
    assert workspace.load(pid)['cues']==base and copy['cues'][1]['text']=='高科制造'
    assert copy['acoustic_origin']['model_name']=='large-v3' and copy['acoustic_origin']['model_revision']==LARGE
    owner['proof_model']='small'
    with pytest.raises(CaptionError):read_proof(p,project,jid)
    owner['proof_model']='large-v3';owner['proof_checksum']='0'*64
    with pytest.raises(CaptionError):read_proof(p,project,jid)


def test_scoped_worker_to_persisted_report_to_editor_with_one_model_only(workspace,project,tmp_path,monkeypatch):
    """Real queue, worker entry, both grids and receipt validation; only the acoustic decoder is synthetic."""
    import os,sys
    from types import SimpleNamespace
    from backend import local_captions_worker as worker
    folder,files=bundle(tmp_path);monkeypatch.setattr(m,'ROOT',tmp_path)
    monkeypatch.setattr(m,'proposal',lambda:dict(files=files))
    workspace.profile='synthetic-broker';pid=project['id']
    j=workspace.start_job(pid,'proofread',proof_model='large-v3')
    jobdir=workspace.path(pid)/'metadata'/('job-'+j['id']);uses=[]
    def read(session,a,b):
        uses.append((session.model_name,a,b))
        return [dict(text=c['text'],start=c['start']+.01,end=c['end']-.01,prob=.96)
                for c in project['cues'] if a<=c['start']<c['end']<=b]
    with monkeypatch.context() as ctx:
        ctx.setattr(sys,'argv',['fixture',str(jobdir/'task.json'),str(os.getppid())])
        ctx.setattr(sys,'addaudithook',lambda *_:None)
        ctx.setattr(worker.signal,'signal',lambda *_:None)
        ctx.setattr(worker.threading,'Thread',lambda *a,**kw:SimpleNamespace(start=lambda:None))
        ctx.setattr(ac.HearingSession,'_read',read)
        assert worker.main()==0
    assert uses and all(n=='large-v3' for n,_,_ in uses)
    assert set((a,b) for _,a,b in uses)==set(sum(ac.windows(project['info']['duration']),[]))
    done=wait_job(workspace,pid,j['id'])
    assert done['status']=='completed' and done['proof_checksum']==json.loads((jobdir/'acoustic-revision.json').read_text())['checksum']
    with TestClient(create_caption_app(workspace),base_url='http://127.0.0.1:19784',client=('127.0.0.1',1234)) as cli:
        response=cli.get(f"/api/projects/{pid}/proofread/{j['id']}")
        assert response.status_code==200 and response.json()['model_revision']==LARGE
    assert workspace.load(pid)['cues']==project['cues'] and len(workspace.load(pid)['jobs'])==1


def test_proof_identity_matches_fixed_package_pins_not_a_remote_name():
    from pathlib import Path
    pins=json.loads((Path(ac.__file__).resolve().parents[1]/'assets/local_captions/runtime-pins.json').read_text())
    assert ac.MODEL_REVISIONS['small']==pins['whisper_small_revision']
    manifest=m.proposal()
    assert ac.MODEL_REVISIONS['large-v3']==manifest['revision']
    assert manifest['requires_explicit_download_approval'] is True
