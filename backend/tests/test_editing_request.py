"""Only synthetic transcripts/requests and isolated local job directories."""
import json
import time

from fastapi.testclient import TestClient

from backend.local_captions_app import create_caption_app
from backend.services.editorial_selection import select_edits
from backend.services.editorial_units import grounded_calls
from backend.services.local_captions import atomic
from backend.tests.test_editorial_selection import FixtureModel, candidate, cue_id, source
from backend.tests.test_local_captions import fixture_media, project, workspace  # noqa: F401


def test_one_click_carries_normalized_request_across_pending_asr(workspace, fixture_media):
    workspace.profile = 'synthetic-broker'
    origin = 'http://127.0.0.1:19784'
    headers = {'Origin': origin, 'X-Autoclip-Local': '1'}
    with TestClient(create_caption_app(workspace), base_url=origin, client=('127.0.0.1', 19)) as client:
        with fixture_media[0].open('rb') as f:
            pid = workspace.import_stream(f, 'fixture.mp4')['id']
        path = workspace.path(pid)
        url = f'/api/projects/{pid}/one-click'
        assert client.post(url, json={'brief': 'x'*241}, headers=headers).status_code == 422
        for body in ({'brief': None}, {'brief': 9}, {'brief': '测试\x00'}, {'command': 'render'}):
            assert client.post(url, json=body, headers=headers).status_code == 422
        text = '给初学者一个可操作的建议。'
        req = {'version': 1, 'text': text}
        def post(brief):
            return client.post(url, json={'brief': brief}, headers=headers)
        first = post('  '+text+'  ').json()['job']
        assert first['editing_request'] == req
        assert post(text).json()['job']['id'] == first['id']
        assert post('换一个受众').status_code == 409
        (path / 'raw/input.srt').write_bytes(fixture_media[1].read_bytes())
        atomic(path / 'metadata' / ('job-'+first['id']) / 'result.json', {'status': 'completed', 'seconds': 1,'grid_checksum':'a'*64})
        for _ in range(100):
            jobs = workspace.load(pid)['jobs']
            if len(jobs) == 2:
                break
            time.sleep(.04)
        transcribed, analyze = jobs
        assert transcribed['one_click_next'] == analyze['id']
        task = json.loads((path / 'metadata' / ('job-'+analyze['id']) / 'task.json').read_text())
        assert task['job']['editing_request'] == analyze['editing_request'] == req
        assert task['scope'] == [0, task['project']['info']['duration']]
        assert post('另一个任务').status_code == 409
        assert workspace.load(pid)['plan_hash'] is None
        workspace.cancel(pid, analyze['id'])
        atomic(path / 'metadata' / ('job-'+analyze['id']) / 'result.json', {'status': 'failed'})


def test_new_brief_reuses_only_neutral_reading_but_rescreens_all_and_changes_priority():
    cues = source(2)
    duration = cues[-1]['end'] + 1
    before = None
    for choice in (0, 1):
        req = {'version': 1, 'text': '给甲组' if choice == 0 else '给乙组'}
        def rank(payload):
            assert payload['editing_request'] == req
            by_audience = {item[1]: item[0] for item in payload['items']}
            handles = [by_audience['甲组'], by_audience['乙组']]
            return {'order': handles if payload['editing_request']['text'] == '给甲组' else handles[::-1]}
        fixture = FixtureModel(lambda n: [{**candidate(n), 'audience': ('甲组','乙组')[n]}], compare=rank)
        report = select_edits(cues, (0, duration), duration, fixture, fixture.measure,
                              editing_request=req, prior_reading=before)
        assert report['editing_request'] == req
        assert report['reading']['reused'] == bool(choice)
        assert all('editing_request' not in p for stage in ('read','synthesis') for p in fixture.for_stage(stage))
        assert all(p['editing_request'] == req for p in fixture.for_stage('screen'))
        assert len(fixture.for_stage('screen')) == 2
        assert report['chapters'][0]['first'] == cue_id(choice, 0)
        before = report['reading']


def test_grounded_screen_and_recovery_keep_request_after_unit_encoding():
    cues = source(1)
    req = {'version': 1, 'text': '给首次听课的人'}
    phases = []
    def model(system, payload, **kw):
        assert payload.get('editing_request') == req
        assert 'editing_request' in system
        phases.append(payload['stage'])
        return {'chapters': [{}]} if payload['stage'] == 'screen' else {'chapters': []}
    _ = grounded_calls(model, cues)('原提示', {'editing_request': req, 'stage': 'screen', 'whole_summary': '合成',
               'nearby_notes': [], 'core_first': cues[0]['id'], 'core_last': cues[-1]['id'],
               'rows': [[c['id'], c['text']] for c in cues]}, schema={}, max_tokens=900)
    assert phases == ['screen', 'screen_recover']


def test_old_or_different_report_cannot_answer_current_request(workspace, project):
    from backend.tests.test_local_captions import wait_job
    workspace.profile = 'synthetic-broker'
    pid = project['id']
    job = workspace.one_click(pid, brief='给合成的测试观众。')
    folder = workspace.path(pid) / 'metadata' / ('job-'+job['id'])
    report = {'analysis_version': 'editorial_v2', 'chapters': []}
    atomic(folder / 'chapters.json', report)
    atomic(folder / 'result.json', {'status': 'completed', 'seconds': 1})
    assert wait_job(workspace, pid, job['id'])['status'] == 'completed'
    assert workspace.analysis(pid, job['id']) is None
    report['editing_request'] = {'version': 1, 'text': '相同的字幕，不同的选题要求。'}
    atomic(folder / 'chapters.json', report)
    assert workspace.analysis(pid, job['id']) is None
    atomic(folder / 'chapters.json', dict(report, editing_request=job['editing_request']))
    assert workspace.analysis(pid, job['id']) is None  # Old text-only job must not impersonate the newer policy.
    atomic(folder / 'chapters.json', dict(report, editing_request=job['editing_request'],hearing_policy=job['hearing_policy']))
    assert workspace.analysis(pid, job['id']) is None  # No integrated model attribution.
    atomic(folder/'chapters.json',dict(report,editing_request=job['editing_request'],hearing_policy=job['hearing_policy'],
                                       hearing_model=job['hearing_model'],pipeline=job['pipeline']))
    assert workspace.analysis(pid, job['id'])['editing_request'] == job['editing_request']
