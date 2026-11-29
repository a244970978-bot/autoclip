"""Candidate-only, bounded local editing. These fixtures contain no user material."""
import pytest
from backend.services.local_captions import CaptionError

def fixed():
    from backend.services.studio.models import Draft
    return Draft(id='captions', title='sample', scenes=[dict(id='s1',start=4,end=14),
              dict(id='s2',start=31,end=34)],subtitles=True,local_simplified=True).model_dump()

def rows():
    return [dict(id='a',text='合成开头。',start=4.5,end=6.),dict(id='b',text='保留条件。',start=10,end=13.7),
            dict(id='c',text='合成结论。',start=31.1,end=33.6)]

def test_pauses_only_remove_measured_quiet_between_cues_keep_order_and_speaker_context():
    from backend.services.candidate_feedback import revise
    src=fixed();out,edits=revise(src,rows(),['pauses'],[(5.,8.5),(7.2,8.6),(31,32)],None)
    scenes=out['scenes']
    assert len(scenes)==3 and scenes[0]['end']>=6.1 and scenes[1]['start']<=9.9
    for c in rows():assert any(s['start']<=c['start']<c['end']<=s['end'] for s in scenes)
    assert len(src['scenes'])==2 and [s['start'] for s in scenes]==sorted(s['start'] for s in scenes)
    assert edits==['pauses']

def test_unsupported_conflicting_or_unchanged_never_produces_fake_revision():
    from backend.services.candidate_feedback import choose,revise
    for value in ({'skills':['shell']},{'skills':['shorter','slower']},{'skills':[]},{'skills':['wide','speaker']}):
        with pytest.raises(CaptionError):choose('fixture',lambda *a,**k:value)
    with pytest.raises(CaptionError,match='feedback_no_change'):revise(fixed(),rows(),['pauses'],[],None)
    with pytest.raises(CaptionError,match='feedback_no_change'):revise(fixed(),rows(),['speaker'],[],lambda _: {'check':'unavailable'})

def test_shortening_preserves_every_source_boundary_and_never_imposes_a_new_closeup():
    from backend.services.candidate_feedback import revise
    source=fixed();updated,skills=revise(source,rows(),['shorter'],[],None)
    assert skills==['shorter'] and all(1<s['tempo']<=1.10 for s in updated['scenes'])
    assert [(s['start'],s['end']) for s in updated['scenes']]==[(4,14),(31,34)]
    assert all(s['punch']==1 for s in updated['scenes'])


# Integration uses only the timing/text decoder doubles. Receipt hashing, project/job lifecycle,
# crop/tempo, subtitle mapping, real video render, SRT, and API approval gates are real.
from backend.tests.test_local_captions import fixture_media,project,workspace,v2_selection,wait_job  # noqa: F401,E402


def test_feedback_version_api_to_approved_video_and_exact_subtitles(workspace,project,v2_selection,monkeypatch):
    from contextlib import contextmanager
    import json
    import subprocess
    import pysrt
    from fastapi.testclient import TestClient
    from backend.local_captions_app import create_caption_app
    from backend.services import candidate_feedback as agent, editorial_preselection as select, reassembly_runtime as runtime
    from backend.services import caption_term_review as words, final_caption_alignment as alignment
    from backend.services.local_captions import atomic,digest
    ws=workspace;pid=project['id'];jid,report,path=v2_selection;cid='T02'
    origin='http://127.0.0.1:19784';headers={'Origin':origin,'X-Autoclip-Local':'1'}
    base=f'/api/projects/{pid}/analysis/{jid}/candidates/{cid}/feedback'
    before=ws.candidate_preview(pid,jid,cid);req=dict(revision=before['revision'],instruction='太赶了，稍微慢一点')
    marks=[]
    @contextmanager
    def model(path):
        def call(s,input,**kwargs):
            assert input==dict(stage='single_candidate_feedback',instruction=req['instruction'])
            return dict(skills=['slower'])
        yield call
    monkeypatch.setattr(runtime,'local_model',model)
    def decoder(video,spec,run,model_name):
        assert model_name=='large-v3'
        w=[(.30,4.95,project['cues'][0]['text'],.99)]
        return [w,w]
    monkeypatch.setattr(alignment,'decode',decoder)
    real=words.build_review
    def term_fixture(folder,data,fid,clip,draft,video,run,*,model_name):
        assert model_name=='large-v3'
        c=data['cues'][0]
        return real(folder,data,fid,clip,draft,video,run,model_name=model_name,
            decoder=lambda *a:[(0,[c],[[1],[1]],['AI'])],
            corrector=lambda *a,**kw:[dict(cue=c['id'],before=c['text'],after='AI合成测试',terms=['AI'])])
    monkeypatch.setattr(words,'build_review',term_fixture)
    with TestClient(create_caption_app(ws),base_url=origin,client=('127.0.0.1',1111)) as client:
        # A candidate without the two-anchor hearing review cannot enter a feedback job.
        deny=client.post(base,json=req,headers=headers)
        assert deny.status_code!=200 and 'feedback_not_qualified' in deny.text
        # This parent is synthetic; qualification semantics have separate source-grounding tests.
        data=ws.load(pid);data['jobs'][-1]['hearing_policy']=report['hearing_policy']=select.POLICY
        ws.put(data);atomic(path,report)
        monkeypatch.setattr(select,'verified',lambda c,d,q:c['id']==cid)
        posted=client.post(base,json=req,headers=headers);assert posted.status_code==200,posted.text
        fid=posted.json()['job']['id']
        assert client.post(base,json=req,headers=headers).json()['job']['id']==fid
        folder=path.parent.parent/('job-'+fid);task=json.loads((folder/'task.json').read_text())
        if not (folder/'dispatch.ai-ready').exists():
            import time
            for _ in range(50):
                if (folder/'dispatch.ai-ready').exists():break
                time.sleep(.01)
        assert (folder/'dispatch.ai-ready').is_file() and not (folder/'dispatch.ready').exists()
        digest_edited=agent.perform(ws.path(pid),task['project'],task['job'],folder,task['feedback_seed'],
                                    subprocess.run,lambda *s:marks.append(s))
        assert marks[-1]==(3,3)
        atomic(folder/'result.json',dict(status='completed',seconds=1,feedback_checksum=digest_edited))
        assert wait_job(ws,pid,fid)['status']=='completed'
        entry=client.get(base).json()['versions'][0];assert entry['id']==fid and entry['seconds_after']>entry['seconds_before']
        preview=client.get(base+'/'+fid+'/preview').json()
        assert preview['feedback']['id']==fid and preview['timing_review'].startswith(fid+':') and preview['term_review'].startswith(fid+':')
        assert preview['track']['output'][0]['text']=='AI合成测试' and preview['draft']['scenes'][0]['tempo']==.95
        assert ws.candidate_preview(pid,jid,cid)['track']==before['track']
        assert client.get(base.replace('T02','T01')+'/'+fid+'/preview').status_code!=200
        assert ws.load(pid)['revision']==req['revision'] and not any(j['kind']=='render' for j in ws.load(pid)['jobs'])
        draft={k:preview['draft'][k] for k in ('scenes','aspect','subtitles','subtitle_style','local_simplified')}
        saved=ws.plan(pid,req['revision'],dict(draft,timing_review=preview['timing_review'],term_review=preview['term_review']))
        assert ws.saved_track(saved)==preview['track'] and saved['draft']['scenes']==preview['draft']['scenes']
        with pytest.raises(CaptionError,match='approval_required'):ws.start_job(pid,'render',approved=False,plan_hash=saved['plan_hash'])
        assert not any(j['kind']=='render' for j in ws.load(pid)['jobs'])
        # Saving/exporting does not change the underlying media or make the version disappear.
        assert client.get(base+'/'+fid+'/preview').json()['track']==preview['track']
        ws.profile=None # real, isolated, no-network synthetic renderer
        j=ws.start_job(pid,'render',approved=True,plan_hash=saved['plan_hash'])
        assert wait_job(ws,pid,j['id'])['status']=='completed'
        s=pysrt.open(str(ws.download(pid,j['id'],'subtitles')))
        assert [(x.start.ordinal,x.end.ordinal,x.text) for x in s]==[
            (round(x['start']*1000),round(x['end']*1000),x['text']) for x in preview['track']['output']]
        assert ws.download(pid,j['id'],'video').stat().st_size>1000 and digest(ws.path(pid)/'raw/input.mp4')==project['source_sha256']
