"""Offline, local term investigations do not resubmit a whole film or modify its captions."""
from pathlib import Path
import json
import pytest
from fastapi.testclient import TestClient
from backend.local_captions_app import create_caption_app
from backend.services.local_captions import CaptionError,atomic
from backend.tests.test_local_captions import workspace,fixture_media,project,wait_job  # noqa: F401


def test_start_local_term_job_ignores_no_fields_and_never_queues_whole_analysis(workspace,project):
    workspace.profile='fixture-broker'
    u='http://127.0.0.1:19784';hdr={'origin':u,'x-autoclip-local':'1'}
    with TestClient(create_caption_app(workspace),base_url=u,client=('127.0.0.1',7654)) as client:
        path='/api/projects/'+project['id']+'/term-context'
        body={'revision':1,'items':[{'cue_id':project['cues'][0]['id'],'term':'星图仪'}],'model':'small'}
        assert client.post(path,json=body,headers=hdr).status_code==200
        data=workspace.load(project['id']);job=data['jobs'][-1]; assert job['kind']=='term_context' and not job.get('one_click')
        assert data['cues']==project['cues'] and data['revision']==1 and not data.get('plan_hash')
        folder=workspace.path(data['id'])/'metadata'/('job-'+job['id'])
        atomic(folder/'result.json',dict(status='failed',error='cancelled',seconds=0))
        assert wait_job(workspace,data['id'],job['id'])['status']=='failed'
        assert client.get(path+'/'+job['id']).status_code!=200
        assert client.post(path,json=dict(body,revision=2),headers=hdr).status_code!=200
        assert client.post(path,json=dict(body,model='remote'),headers=hdr).status_code==422
        assert client.post(path,json=dict(body,src='https://invalid'),headers=hdr).status_code==422
        assert client.post(path,json=body).status_code==403
        assert len(workspace.load(data['id'])['jobs'])==1


def test_result_bound_to_audio_edits_lexicon_and_context_not_neighbors(workspace, project):
    from backend.services import term_context_task as task
    pid=project['id']; pp=workspace.path(pid)
    atomic(pp/'metadata/glossary.json',{'terms':'星图仪'})
    jid='a'*32
    req={'revision':1,'items':[{'cue_id':project['cues'][1]['id'],'term':'星图仪'}],'model':'small'}
    job={'id':jid,'kind':'term_context','term_request':req}
    w=dict(text='星图仪',start=3.3,end=3.9,prob=.99)
    progress=[];seen=[]
    def dec(a,b):
        seen.append((a,b));return [dict(w)] if a<=w['start'] and w['end']<=b else []
    r=task.build(pp,project,job,None,decoder=dec,progress=lambda *n:progress.append(n))
    assert len(seen)==len(set(seen))==2 and max(b-a for a,b in seen)<=72
    v=r['items'][0]['verdict'];assert v['status']=='nearby_time' and v['suggestion'] is None
    assert v['nearby_cue_ids']==[project['cues'][0]['id']] and progress==[(0,2),(1,2),(2,2)]
    from backend.services.term_source_stamp import capture,seal
    r=seal(r,capture(pp),capture(pp))
    out=pp/'metadata'/('job-'+jid);out.mkdir();atomic(out/'term-context.json',r)
    data=dict(project,jobs=[dict(job,status='completed',subtitle_sha256=project['subtitle_sha256'],term_checksum=r['checksum'])])
    assert task.checked(workspace,data,jid)['model']=='small'
    for newer in (dict(data,revision=2),dict(data,source_sha256='0'*64)):
        with pytest.raises(CaptionError):task.checked(workspace,newer,jid)
    atomic(pp/'metadata/glossary.json',{'terms':'另一机构'})
    with pytest.raises(CaptionError):task.checked(workspace,data,jid)
    assert workspace.load(pid)['revision']==1 and not workspace.load(pid)['jobs']


def test_work_has_a_hard_bound_even_on_long_caption_or_a_sparse_film():
    from backend.services import term_context_task as task
    st={'status':'ready','revision':1,'info':{'duration':3600},'cues':[{'id':'c1','start':10.,'end':11.},{'id':'c2','start':3500.,'end':3501.}]}
    with pytest.raises(CaptionError):
        task.validate(st,1,[{'cue_id':cid,'term':'星图仪'} for cid in ['c1','c2']],'large-v3')
    for bad in ('x','../x','a\nb',' 12',''):
        with pytest.raises(CaptionError):task.validate(st,1,[{'cue_id':'c1','term':bad}],'small')
    _,a,b=task.validate(st,1,[{'cue_id':'c1','term':'ＡＢ研究院'}],'small')
    assert all(0<=x<y<=3600 and y-x<75 for x,y in task.bounds(a,b,3600))


@pytest.mark.parametrize('model',['small','large-v3'])
def test_term_report_keeps_review_only_times_separate_from_the_verdict(tmp_path,monkeypatch,model,fixture_media):
    from backend.services import term_context_task as task,term_sound_hint as hint
    from backend.services.caption_acoustic_revision import MODEL_REVISIONS
    from backend.services.final_caption_alignment import signature
    from backend.services.local_captions import digest
    from shutil import copyfile
    # Fixed synthetic readings; neither speech decoder nor model files are needed.
    phones=dict(zip('星澜岚设备',('xīng','lán','lán','shè','bèi')))
    monkeypatch.setattr(hint,'_tones',lambda text:tuple(phones.get(i,i) for i in text))
    p=tmp_path/'projects'/('c'*32);(p/'metadata').mkdir(parents=True)
    raw=p/'raw';raw.mkdir()
    copyfile(fixture_media[0],raw/'input.mp4')
    (raw/'input.srt').write_text('1\n00:00:12,000 --> 00:00:13,400\n星澜设备\n')
    source={'id':p.name,'status':'ready','revision':3,'info':{'duration':25.},
            'source_sha256':digest(raw/'input.mp4'),'subtitle_sha256':digest(raw/'input.srt'),
            'cues':[dict(id='s1',text='星澜设备',start=12.,end=13.4)]}
    jid='d'*32; job={'id':jid,'kind':'term_context','term_request':{
        'revision':3,'items':[dict(cue_id='s1',term='星澜设备')],'model':model}}
    def heard(alt):return [dict(text='星岚' if alt else '星澜',start=12.1,end=12.6,prob=.92),
                            dict(text='设备',start=12.65,end=13.16,prob=.96)]
    answers=iter([heard(True),heard(False)])
    r=task.build(p,source,job,None,decoder=lambda *_:next(answers))
    assert (r['version'],r['model'],r['model_revision'])==(2,model,MODEL_REVISIONS[model])
    ent=r['items'][0];v=ent['verdict']
    assert v['status']!='confirmed_here' and v['suggestion'] is None and v['times']==[]
    assert ent['sound_hint']=={'kind':'same_sound_near_cue','review_only':True,
        'spelling_confirmed':False,'times':[[12.1,13.16],[12.1,13.16]]}
    # As in the GUI: producing a seek marker does not alter the saved source cue.
    assert source['cues'][0]==dict(id='s1',text='星澜设备',start=12.,end=13.4)
    confirmed=task.build(p,source,job,None,decoder=lambda *_:heard(False))
    assert confirmed['items'][0]['verdict']['status']=='confirmed_here'
    assert confirmed['items'][0]['sound_hint'] is None
    # The stored model revision must match the actual pinned selection even if
    # a caller has assembled a self-consistent checksum for another revision.
    out=p/'metadata'/('job-'+jid);out.mkdir()
    class Workspace:
        def path(self,pid):assert pid==p.name;return p
    def reload(value):
        value['checksum']=signature({k:v for k,v in value.items() if k!='checksum'})
        atomic(out/'term-context.json',value)
        complete=dict(job,status='completed',subtitle_sha256=source['subtitle_sha256'],
                      term_checksum=value['checksum'])
        return task.checked(Workspace(),dict(source,jobs=[complete]),jid)
    from backend.services.term_source_stamp import capture,seal
    r=seal(r,capture(p),capture(p))
    assert reload(r)['model_revision']==MODEL_REVISIONS[model]
    with pytest.raises(CaptionError):reload(dict(r,model_revision='0'*40))
    forged=dict(ent,sound_hint=dict(ent['sound_hint'],times=[[0.,.2],[0.,.2]]))
    with pytest.raises(CaptionError):reload(dict(r,items=[forged]))
    promoted=dict(ent,verdict=dict(ent['verdict'],status='confirmed_here'))
    with pytest.raises(CaptionError):reload(dict(r,items=[promoted]))
    legacy=dict(r,version=1,items=[{k:v for k,v in ent.items() if k!='sound_hint'}])
    del legacy['model_revision']
    legacy.pop('source_stamp',None)
    with pytest.raises(CaptionError):reload(legacy)
    legacy=seal(legacy,capture(p),capture(p))
    assert reload(legacy)['version']==1 and 'model_revision' not in legacy
    with pytest.raises(CaptionError):reload(dict(r,version=1))
