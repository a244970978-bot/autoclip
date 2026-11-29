"""Synthetic term overlay: what was heard, previewed, approved and rendered must match."""
from copy import deepcopy
import json

import pytest
from fastapi.testclient import TestClient

from backend.local_captions_app import create_caption_app
from backend.services.local_captions import CaptionError
from backend.services.editorial_polish import reviewed_order_hash
from backend.services.caption_term_review import build_review
from backend.tests.test_local_captions import workspace, fixture_media, project, v2_selection, wait_job  # noqa: F401


def test_overlay_survives_preview_approval_and_render_but_not_stale_receipt(workspace, project, v2_selection):
    pid=project['id']; jid,report,path=v2_selection; report['polish_version']='polish_2'
    for c in report['chapters']:
        c['second_pass']=dict(version='polish_2',passed=True,clean_body=True,edit_hash=reviewed_order_hash(c['scenes']))
    path.write_text(json.dumps(report))
    chapter=report['chapters'][1]; cid=chapter['id']
    data=workspace.load(pid); row=data['cues'][1]
    build_review(path.parent,data,jid,cid,chapter,None,None,
                 decoder=lambda *a:[(0,[row],[[{}],[{}]],['AI'])],
                 corrector=lambda *a,**kw:[dict(cue=row['id'],before=row['text'],after='AI 合成词',terms=['AI'])])
    api='/api/projects/'+pid; origin='http://127.0.0.1:19784'
    headers={'Origin':origin, 'X-Autoclip-Local':'1'}
    with TestClient(create_caption_app(workspace),base_url=origin,client=('127.0.0.1',3211)) as client:
        preview=client.get(f'{api}/analysis/{jid}/candidates/{cid}/preview').json()
        assert preview['track']['output'][0]['text']=='AI 合成词'
        token=preview['term_review']
        assert preview['term_audit']['changed']==1 and token.startswith(f'{jid}:{cid}:')
        assert client.get(api).json()['cues'][1]['text']==row['text']
        save={k:preview['draft'][k] for k in ('aspect','scenes','subtitles','subtitle_style','local_simplified')}
        save.update(revision=data['revision'],term_review=token)
        altered=deepcopy(save);altered['scenes'][0]['tempo']=.99
        assert client.post(api+'/plan',json=altered,headers=headers).status_code==409
        save['scenes'][0]['focus_x']=.55  # Crop changes neither the audio clock nor corrected words.
        r=client.post(api+'/plan',json=save,headers=headers)
        assert r.status_code==200
        saved=r.json(); assert client.get(api).json()['track']==preview['track']
        glossary=path.parent.parent/'glossary.json'
        glossary.write_text(json.dumps({'terms':'新测试词'}))
        assert client.post(api+'/export',json={'approved':True,'plan_hash':saved['plan_hash']},headers=headers).status_code==409
        assert not any(j['kind']=='render' for j in workspace.load(pid)['jobs'])
        glossary.unlink(); workspace.profile=None
        job=workspace.start_job(pid,'render',plan_hash=saved['plan_hash'],approved=True)
        assert wait_job(workspace,pid,job['id'])['status']=='completed'
        assert 'AI 合成词' in workspace.download(pid,job['id'],'subtitles').read_text()
        assert json.loads(workspace.download(pid,job['id'],'plan').read_text())['timeline']==preview['track']
        updated=workspace.edit_captions(pid,saved['revision'],[{'id':row['id'],'text':'人工确认的合成句。'}])
        assert not updated.get('caption_terms') and updated['plan_hash'] is None


def test_term_overrides_are_scoped_to_scene_and_match_original_before():
    from backend.services.local_captions import caption_track
    c=[dict(id='one',start=0,end=2,text='同一词')]
    draft={'id':'captions','title':'Synthetic','scenes':[{'id':str(n),'start':0,'end':2} for n in range(2)]}
    track=caption_track(c,draft,dict(width=640,height=480),term_fixes=[[1,'one','同一词','新词']])
    assert [row['text'] for row in track['output']]==['同一词','新词']
    assert c[0]['text']=='同一词'
    with pytest.raises(CaptionError,match='revision_conflict'):
        caption_track(c,draft,dict(width=640,height=480),term_fixes=[[1,'one','已变','新词']])
