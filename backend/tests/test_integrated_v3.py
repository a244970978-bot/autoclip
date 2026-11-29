"""Synthetic audio clocks only. A single workflow uses only the requested, pinned V3."""
import json
import pytest
from backend.services.local_captions import CaptionError,atomic,digest,srt_body
from backend.services.caption_acoustic_revision import windows,build_revision,MODEL_REVISIONS
from backend.tests.test_local_captions import workspace,fixture_media,project,wait_job  # noqa: F401


def test_new_job_never_uses_a_legacy_active_request(workspace, project):
    workspace.profile='synthetic-broker'
    p=workspace.path(project['id'])
    job=workspace.one_click(project['id'])
    try:
        assert job['pipeline']=='integrated_v3_1' and job['hearing_model']=='large-v3'
        assert workspace.one_click(project['id'])['id']==job['id']
        with workspace.lock:
            d=workspace.load(project['id']);d['jobs'][-1].pop('pipeline');workspace.put(d)
        with pytest.raises(CaptionError, match='busy'):workspace.one_click(project['id'])
    finally:
        atomic(p/'metadata'/('job-'+job['id'])/'result.json',dict(status='failed',error='cancelled',seconds=0))


def test_initial_transcript_then_proof_decodes_each_required_window_only_once(project,workspace):
    from backend.services.integrated_v3 import first_transcript,reusable_grid
    from backend.services.one_click_source_proof import prepare_source_proof
    from backend.services.editorial_hearing import HearingSession
    from unittest.mock import patch
    p=workspace.path(project['id']);video=p/'raw/input.mp4';subtitle=p/'raw/input.srt'
    data=dict(project,cues=[],status='imported',jobs=[])
    j={'id':'a'*32,'kind':'transcribe','pipeline':'integrated_v3_1','hearing_model':'large-v3'};f=p/'metadata'/('job-'+j['id']);f.mkdir()
    uses=[];outside=[]
    def neutral(a,b):
        uses.append((a,b))
        return [dict(start=k+.1,end=k+.8,prob=.96,text='合成句。') for k in range(1,25,2) if a<=k+.1 and k+.8<=b]
    grid=first_transcript(video,subtitle,data,j,f,None,lambda *x:None,decoder=neutral)
    assert uses==windows(data['info']['duration'])[0]
    workspace.finish_transcript(data,subtitle)
    data['jobs']=[dict(j,status='completed',grid_checksum=grid,subtitle_sha256=data['subtitle_sha256'])]
    assert reusable_grid(p,data)
    j2={'id':'b'*32,'kind':'analyze','one_click':True,'hearing_policy':'opening_claim_v1','pipeline':j['pipeline'],'hearing_model':'large-v3'}
    f2=p/'metadata'/('job-'+j2['id']);f2.mkdir()
    def check(self,a,b):
        assert self.model_name=='large-v3';outside.append((a,b));return neutral(a,b)
    with patch.object(HearingSession,'_read',check):
        proof,summary=prepare_source_proof(p,data,j2,{},None,lambda *x:None)
    assert summary['model']==proof['model']=='whisper_large_v3_local_two_contexts'
    assert set(uses)==set(sum(windows(data['info']['duration']),[])) and len(set(uses))==len(uses)
    assert set(outside).isdisjoint(windows(data['info']['duration'])[0])
    assert not reusable_grid(p,dict(data,subtitle_sha256='1'*64))
    data['jobs']+= [dict(j2,status='completed',source_proof_checksum=proof['checksum'],subtitle_sha256=data['subtitle_sha256'])]
    j3=dict(j2,id='c'*32);(p/'metadata'/('job-'+j3['id'])).mkdir()
    def never(*a,**k):raise AssertionError('unneeded whole-source decode')
    again,desc=prepare_source_proof(p,data,j3,{},None,lambda *x:None,builder=never)
    assert desc['mode']=='reused' and desc['proof_job']==j2['id'] and again==proof


def test_main_route_derives_one_real_project_and_keeps_the_old_one_unchanged(workspace,project):
    from fastapi.testclient import TestClient
    from backend.local_captions_app import create_caption_app
    import os
    pid=project['id'];src=workspace.path(pid);workspace.profile='synthetic-broker'
    orig=src/'raw/input.mp4';before=(orig.stat().st_ctime_ns,digest(orig))
    p=workspace.edit_captions(pid,1,[{'id':project['cues'][0]['id'],'text':'人工校过的合成词'}])
    states=(src/'caption-project.json').read_bytes()
    atomic(src/'metadata/glossary.json',dict(terms='山谷样品'))
    base='http://127.0.0.1:19784';h={'origin':base,'x-autoclip-local':'1'}
    with TestClient(create_caption_app(workspace),base_url=base,client=('127.0.0.1',9876)) as c:
        url=f'/api/projects/{pid}/one-click?fresh_v3=true'
        assert c.post(url,json={'brief':'新的样品要求'}).status_code==403
        def go(u):return c.post(u,json={'brief':'新的样品要求'},headers=h)
        ans=go(url);assert ans.status_code==200;d=ans.json()
        target=workspace.path(d['project_id']);j=d['job'];folder=target/'metadata'/('job-'+j['id'])
        try:
            assert d['project_id']!=pid and j['kind']=='transcribe' and j['pipeline']=='integrated_v3_1'
            assert j['hearing_model']=='large-v3' and j['one_click'] and j['editing_request']['text']=='新的样品要求'
            assert go(url).json()['job']['id']==j['id']
            assert go('/api/projects/'+d['project_id']+'/one-click?fresh_v3=true').json()['job']['id']==j['id']
            assert digest(target/'raw/input.mp4')==before[1] and not os.path.samefile(target/'raw/input.mp4',orig)
            assert before==(orig.stat().st_ctime_ns,digest(orig))
            assert states==(src/'caption-project.json').read_bytes()
            assert not (target/'raw/input.srt').exists() and not workspace.load(d['project_id'])['cues']
            assert (target/'metadata/glossary.json').read_bytes()==(src/'metadata/glossary.json').read_bytes()
            assert workspace.load(pid)['revision']==p['revision'] and len(workspace.listing())==2
        finally:atomic(folder/'result.json',dict(status='failed',error='cancelled',seconds=0))
        assert wait_job(workspace,d['project_id'],j['id'])['status']=='failed'


def test_overlap_does_not_repeat_or_drop_the_first_or_last_word_of_a_sentence():
    from backend.services.integrated_v3 import _cues
    def w(text,a,b):return dict(text=text,start=a,end=b,prob=.96)
    rows=[(0.,25.,[w('看见',19,19.6),w('桥。',19.8,20.1)]),
          (15.,35.,[w('桥。',19.90,20.25),w('随后',20.05,20.45),w('离开。',20.5,21.)])]
    seams=[];c=_cues(rows,35,seams=seams)
    assert ''.join(r['text'] for r in c)=='看见桥。随后离开。'
    assert c[0]['start']==19 and c[-1]['end']==21.
    assert all(r['end']<=s['start'] for r,s in zip(c,c[1:]))
    assert seams==[{'at':20,'basis':'shared_word'}]


def test_worker_actual_entry_keeps_grid_and_handoff_bound_without_a_second_full_transcription(workspace,fixture_media,monkeypatch):
    """Real dispatch, worker entry and persisted handoff. Replace only the sound reads with timed synthetic words."""
    import os,sys
    from types import SimpleNamespace
    from backend import local_captions_worker as worker
    from backend.services.editorial_hearing import HearingSession
    from backend.services.integrated_v3 import route,reusable_grid
    workspace.profile='synthetic-broker'
    with fixture_media[0].open('rb') as f: data=workspace.import_stream(f,'first.mp4')
    p=workspace.path(data['id']); job=route(workspace,data['id'],'一个观点')['job']
    folder=p/'metadata'/('job-'+job['id']); seen=[]
    def read(model,a,b):
        seen.append((model.model_name,a,b))
        return [dict(text='合成语音。',start=k+.10,end=k+.85,prob=.97) for k in (2,5,8,19,22) if a<=k and k+1<=b]
    with monkeypatch.context() as c:
        c.setattr(sys,'argv',['unit',str(folder/'task.json'),str(os.getppid())]);c.setattr(sys,'addaudithook',lambda *_:None)
        c.setattr(worker.signal,'signal',lambda *_:None);c.setattr(worker.threading,'Thread',lambda *args,**kw:SimpleNamespace(start=lambda:None))
        c.setattr(HearingSession,'_read',read)
        assert worker.main()==0
    done=wait_job(workspace,data['id'],job['id']); d=workspace.load(data['id']);following=d['jobs'][-1]
    nextdir=p/'metadata'/('job-'+following['id'])
    try:
        assert done['status']=='completed' and done['one_click_next']==following['id'] and following['kind']=='analyze'
        assert following['hearing_model']=='large-v3' and following['pipeline']==job['pipeline']
        assert d['transcript_model']['name']=='large-v3' and reusable_grid(p,d)
        assert seen==[('large-v3',a,b) for a,b in windows(d['info']['duration'])[0]]
        assert (p/'raw/asr-original.srt').read_bytes()==(p/'raw/input.srt').read_bytes()
        assert route(workspace,data['id'],'一个观点')['project_id']==data['id'] and len(workspace.listing())==1
        assert json.loads((nextdir/'task.json').read_text())['job']['pipeline']==job['pipeline']
    finally:atomic(nextdir/'result.json',dict(status='failed',error='cancelled',seconds=0))


def test_latest_intent_only_a_b_a_reuses_v3_transcript_but_never_returns_stale_a(workspace,project):
    """The main page displays the latest one-click; an older A cannot stand in for a new A after B."""
    from backend.services.integrated_v3 import route,vocabulary_key,PIPELINE,MODEL
    from backend.services.editorial_request import make_request
    from copy import deepcopy
    workspace.profile='synthetic-broker';pid=project['id'];p=workspace.path(pid)
    sub=project['subtitle_sha256'];words=deepcopy(project['cues'])
    proof=dict(kind='transcribe',id='a'*32,status='completed',pipeline=PIPELINE,hearing_model=MODEL,grid_checksum='4'*64,
               one_click=True,one_click_next='b'*32,subtitle_sha256=sub)
    def analyzed(jid,brief):
        job=dict(kind='analyze',id=jid,status='completed',one_click=True,pipeline=PIPELINE,hearing_model=MODEL,
                 workflow_lexicon=vocabulary_key(p),hearing_policy='opening_claim_v1',subtitle_sha256=sub,editing_request=make_request(brief))
        folder=p/'metadata'/('job-'+jid);folder.mkdir()
        atomic(folder/'chapters.json',dict(pipeline=PIPELINE,hearing_model=MODEL,hearing_policy=job['hearing_policy'],
               editing_request=job['editing_request'],chapters=[],reading={'coverage':{'complete':True}}))
        return job
    a=analyzed('b'*32,'受众甲');b=analyzed('c'*32,'受众乙')
    project.update(transcript_model={'name':MODEL,'source_job':proof['id'],'original_subtitle':sub},jobs=[proof,a]);workspace.put(project)
    assert route(workspace,pid,'受众甲')['job']['id']==a['id'] # An exact latest request needs no worker.
    project['jobs'].append(b);workspace.put(project)
    assert route(workspace,pid,'受众乙')['job']['id']==b['id']
    latest=route(workspace,pid,'受众甲')['job']
    try:
        assert latest['id'] not in (a['id'],b['id']) and latest['kind']=='analyze' and latest['status'] in ('queued','running')
        assert latest['pipeline']==PIPELINE and latest['hearing_model']==MODEL and latest['editing_request']==a['editing_request']
        assert route(workspace,pid,'受众甲')['job']['id']==latest['id']
        d=workspace.load(pid);assert d['cues']==words and d['revision']==project['revision']
        assert [j['id'] for j in d['jobs'] if j['kind']=='transcribe']==[proof['id']]
        assert len(workspace.listing())==1 and len(d['jobs'])==4
    finally:
        if latest['id'] not in (a['id'],b['id']):
            atomic(p/'metadata'/('job-'+latest['id'])/'result.json',dict(status='failed',error='cancelled',seconds=0))
