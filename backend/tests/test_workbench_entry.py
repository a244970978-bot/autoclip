"""New home, immutable old deep links and strictly local, non-executable branding."""
import pytest
from fastapi.testclient import TestClient
from backend.local_captions_app import create_caption_app
from backend.tests.test_local_captions import workspace  # noqa: F401

def test_new_home_keeps_historical_run_links_and_assets_scoped(workspace):
    with TestClient(create_caption_app(workspace),base_url='http://127.0.0.1:19784',client=('127.0.0.1',4511)) as c:
        for path in ('/','/workbench'):
            r=c.get(path)
            assert r.status_code==200 and '/assets/workbench.js' in r.text and 'frame-ancestors' in r.headers['Content-Security-Policy']
        assert '/assets/app.js' in c.get('/?project='+'a'*32+'&run='+'b'*32).text
        assert c.get('/assets/not-an-approved-file.js').status_code==404
        assert c.get('/workbench',headers={'Origin':'https://untrusted.invalid'}).status_code==403

def test_brand_is_a_pinned_optional_data_asset(tmp_path):
    from backend.services.workbench_brand import verified_brand
    assert verified_brand(tmp_path/'missing') is None
    x=tmp_path/'not.png';x.write_bytes(b'<html>');assert verified_brand(x) is None
    (tmp_path/'link.png').symlink_to(x);assert verified_brand(tmp_path/'link.png') is None

def test_showcase_is_read_only_even_for_valid_same_origin_writes(workspace):
    with TestClient(create_caption_app(workspace,showcase=True),base_url='http://127.0.0.1:19784',client=('127.0.0.1',4511)) as c:
        for path in ('/','/workbench','/?project='+'a'*32,'/assets/workbench.html'):
            assert 'data-demo="1"' in c.get(path).text
        assert c.get('/api/workbench-profile').json()['read_only'] is True
        assert c.get('/api/board/projects').json()['projects']==[]
        for path in ('/api/import','/api/board/import','/api/projects/'+'a'*32+'/one-click',
                     '/api/projects/'+'a'*32+'/export'):
            resp=c.post(path,headers={'Origin':'http://127.0.0.1:19784','X-Autoclip-Local':'1'})
            assert resp.status_code==403 and resp.json()['error']=='demo_read_only'

def test_removed_candidate_deep_link_does_not_serve_preview(workspace,monkeypatch):
    from backend.services import local_board
    monkeypatch.setattr(local_board,'is_removed',lambda ws,pid,jid,cid:True)
    def nope(*a,**kw):raise AssertionError('hidden cut requested')
    monkeypatch.setattr(workspace,'candidate_preview',nope)
    with TestClient(create_caption_app(workspace),base_url='http://127.0.0.1:19784',client=('127.0.0.1',4511)) as c:
        r=c.get('/api/projects/'+'a'*32+'/analysis/'+'b'*32+'/candidates/T01/preview')
        assert r.status_code==422 and r.json()['error']=='candidate_removed'

def test_read_only_player_does_not_invite_a_private_feedback_message(workspace):
    from html.parser import HTMLParser
    class Fields(HTMLParser):
        def __init__(self):super().__init__();self.items={}
        def handle_starttag(self,tag,attrs):
            a=dict(attrs)
            if a.get('id') in ('feedbackWords','feedbackSend'):self.items[a['id']]=a
    with TestClient(create_caption_app(workspace,showcase=True),base_url='http://127.0.0.1:19784',client=('127.0.0.1',4511)) as c:
        parser=Fields();parser.feed(c.get('/?project='+'f'*32).text)
        assert all('disabled' in parser.items[k] for k in ('feedbackWords','feedbackSend'))
