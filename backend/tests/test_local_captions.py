"""Self-generated media only: no real transcripts, credentials or cloud providers."""
import io
import json
from copy import deepcopy
from pathlib import Path
import subprocess
import sys
import time

import pytest
from fastapi.testclient import TestClient

from backend.services.local_captions import CaptionError, CaptionWorkspace, atomic, caption_track, digest
from backend.local_captions_app import ASSETS, create_caption_app


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv('AUTOCLIP_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('AUTOCLIP_APP_DIR', str(tmp_path))
    monkeypatch.setenv('DATABASE_URL', 'sqlite:///' + str(tmp_path / 'test.db'))
    work = CaptionWorkspace(tmp_path)
    yield work
    work.close()


@pytest.fixture(scope='module')
def fixture_media(tmp_path_factory):
    from backend.utils.ffmpeg_utils import get_ffmpeg_path
    path = tmp_path_factory.mktemp('local-caption-fixture')
    video = path / 'source.mp4'
    subprocess.run([get_ffmpeg_path(), '-v', 'error', '-f', 'lavfi', '-i',
                    'testsrc2=size=320x180:rate=17:duration=25', '-f', 'lavfi', '-i',
                    'sine=frequency=400:sample_rate=48000:duration=25', '-c:v', 'libx264',
                    '-preset', 'veryfast', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-y', str(video)],
                   check=True, capture_output=True, timeout=30)
    srt = path / 'source.srt'
    srt.write_text('1\n00:00:00,000 --> 00:00:05,000\n第一段测试\n\n2\n00:00:05,000 --> 00:00:10,000\n第二段测试\n\n3\n00:00:10,000 --> 00:00:15,000\n第三段测试\n', encoding='utf-8')
    return video, srt


@pytest.fixture
def project(workspace, fixture_media):
    video, srt = fixture_media
    with video.open('rb') as f:
        return workspace.import_stream(f, 'self-made.mp4', subtitles=srt, expected_sha=digest(video))


def plan(workspace, data, subtitles=True, aspect='original'):
    return workspace.plan(data['id'], data['revision'], {'aspect': aspect, 'subtitles': subtitles,
        'subtitle_style': 'clean', 'scenes': [{'id': 'third', 'start': 10, 'end': 12},
        {'id': 'first', 'start': 0, 'end': 2}, {'id': 'second', 'start': 5, 'end': 7}]})


def wait_job(workspace, pid, jid):
    deadline = time.monotonic() + 35
    while time.monotonic() < deadline:
        job = next(j for j in workspace.load(pid)['jobs'] if j['id'] == jid)
        if job['status'] not in ('queued', 'running'):
            return job
        time.sleep(.05)
    raise AssertionError('bounded local job did not finish')


def test_caption_preview_and_export_mapping_share_real_source_timestamps(workspace, project):
    data = plan(workspace, project)
    track = caption_track(data['cues'], data['draft'], data['info'])
    assert track['enabled'] is True
    assert [(c['start'], c['end'], c['text']) for c in track['output']] == [
        (0, 2, '第三段测试'), (2, 4, '第一段测试'), (4, 6, '第二段测试')]
    assert [c['start'] for c in track['source']] == [10, 0, 5]
    assert track['duration'] == 6


def test_corrections_preserve_original_times_and_revision_history(workspace, project):
    before = workspace.path(project['id']) / 'raw/asr-original.srt'
    original = digest(before)
    data = workspace.edit_captions(project['id'], 1, [{'id': 'c00001', 'text': '第一段已校对'}])
    cue = data['cues'][0]
    assert cue['start'] == 0 and cue['end'] == 5
    assert cue['original_text'] == '第一段测试' and cue['text'] == '第一段已校对'
    assert digest(before) == original
    for version in [1, 2]:
        assert (before.parent.parent / f'metadata/transcript-{version:06}.json').is_file()
    with pytest.raises(CaptionError, match='revision_conflict'):
        workspace.edit_captions(project['id'], 1, [])


def test_edits_invalidate_exact_approval(workspace, project):
    saved = plan(workspace, project)
    workspace.edit_captions(saved['id'], saved['revision'], [{'id': 'c00001', 'text': '修改后的字幕'}])
    with pytest.raises(CaptionError, match='approval_required'):
        workspace.start_job(saved['id'], 'render', plan_hash=saved['plan_hash'], approved=True)


@pytest.mark.parametrize('a,b', [(-1, 1), (1, 1), (2, 1), (0, 100), (float('nan'), 2), (0, float('inf'))])
def test_bad_intervals_rejected_before_render(workspace, project, a, b):
    with pytest.raises(ValueError):
        workspace.plan(project['id'], 1, {'scenes': [{'id': 's1', 'start': a, 'end': b}]})
    assert workspace.load(project['id'])['jobs'] == []


@pytest.mark.parametrize('edit', [{'id': 'missing', 'text': '错误'}, {'id': 'c00001', 'text': ''},
                                {'id': 'c00001', 'text': 'a\n\nb'}, {'text': 'missing id'}])
def test_invalid_edits_do_not_mutate_original(workspace, project, edit):
    before = workspace.load(project['id'])
    with pytest.raises(CaptionError):
        workspace.edit_captions(project['id'], 1, [edit])
    assert workspace.load(project['id']) == before


def test_render_needs_explicit_approval(workspace, project):
    data = plan(workspace, project)
    for approved, sha in [(False, data['plan_hash']), (True, 'f' * 64), (True, None)]:
        with pytest.raises(CaptionError, match='approval_required'):
            workspace.start_job(data['id'], 'render', approved=approved, plan_hash=sha)


@pytest.mark.parametrize('subtitles', [True, False])
@pytest.mark.parametrize('aspect', ['original', 'portrait'])
def test_actual_studio_render_downloads_video_srt_plan_and_preserves_source(workspace, project, subtitles, aspect):
    data = plan(workspace, project, subtitles, aspect)
    source = workspace.path(data['id']) / 'raw/input.mp4'
    before = digest(source)
    job = workspace.start_job(data['id'], 'render', plan_hash=data['plan_hash'], approved=True)
    result = wait_job(workspace, data['id'], job['id'])
    assert result['status'] == 'completed', result
    video = workspace.download(data['id'], job['id'], 'video')
    assert video.stat().st_size > 1000
    from backend.services.publish_export import _probe
    info = _probe(video)
    assert (info['width'], info['height']) == ((1080, 1920) if aspect == 'portrait' else (320, 180))
    srt = workspace.download(data['id'], job['id'], 'subtitles').read_text()
    assert '第三段测试' in srt and srt.index('第三段测试') < srt.index('第一段测试')
    report = json.loads(workspace.download(data['id'], job['id'], 'plan').read_text())
    assert report['plan_hash'] == data['plan_hash'] and report['draft']['subtitles'] == subtitles
    assert digest(source) == before


def test_changed_source_cannot_be_mislabeled_success(workspace, project):
    data = plan(workspace, project)
    source = workspace.path(data['id']) / 'raw/input.mp4'
    with source.open('ab') as f:
        f.write(b'changed')
    job = workspace.start_job(data['id'], 'render', plan_hash=data['plan_hash'], approved=True)
    assert wait_job(workspace, data['id'], job['id'])['status'] == 'failed'
    with pytest.raises(CaptionError):
        workspace.download(data['id'], job['id'], 'video')


def test_cancel_owned_worker_is_not_success_and_keeps_source(workspace, project, monkeypatch):
    data = plan(workspace, project)
    popen = subprocess.Popen
    def slow_worker(cmd, **kw):
        return popen([sys.executable, '-c', 'import time;time.sleep(60)'], **kw)
    monkeypatch.setattr('backend.services.local_captions.subprocess.Popen', slow_worker)
    job = workspace.start_job(data['id'], 'render', plan_hash=data['plan_hash'], approved=True)
    deadline = time.monotonic() + 5
    while workspace.active['process'] is None:
        assert time.monotonic() < deadline
        time.sleep(.01)
    proc = workspace.active['process']
    workspace.cancel(data['id'], job['id'])
    assert wait_job(workspace, data['id'], job['id'])['status'] == 'cancelled'
    assert proc.poll() is not None
    assert (workspace.path(data['id']) / 'raw/input.mp4').is_file()


def test_insufficient_disk_rolls_back_import(workspace, fixture_media, monkeypatch):
    monkeypatch.setattr(workspace, 'space', lambda _: (_ for _ in ()).throw(CaptionError('disk_full')))
    with pytest.raises(CaptionError, match='disk_full'), fixture_media[0].open('rb') as f:
        workspace.import_stream(f, 'input.mp4', subtitles=fixture_media[1])
    assert workspace.listing() == []


def test_invalid_media_rolls_back_import(workspace):
    with pytest.raises(Exception):
        workspace.import_stream(io.BytesIO(b'not an mp4'), 'broken.mp4')
    assert workspace.listing() == []


def test_missing_local_model_fails_without_success_or_download(workspace, fixture_media):
    # A developer may have an approved V3 in the repo's private model directory; keep this
    # missing-bundle check deterministic without touching it or adding a runtime path override.
    workspace.profile=Path('fixture-broker')
    with fixture_media[0].open('rb') as stream:
        data = workspace.import_stream(stream, 'synthetic.mp4')
    job = data['jobs'][0]
    import os
    path=workspace.path(data['id'])/'metadata'/('job-'+job['id'])/'task.json'
    run="from pathlib import Path;from backend.services import local_hearing_model as m;m.ROOT=Path('no-synthetic-models-here');from backend.local_captions_worker import main;raise SystemExit(main())"
    result=subprocess.run([sys.executable,'-B','-c',run,str(path),str(os.getpid())],timeout=20,capture_output=True)
    assert result.returncode==1
    result = wait_job(workspace, data['id'], job['id'])
    assert result['status'] == 'failed' and result['error'] == 'model_unavailable'
    assert not workspace.load(data['id'])['cues']


def test_restart_marks_unfinished_job_failed_and_retires_dispatch(workspace, project):
    data = workspace.load(project['id'])
    jid = 'a' * 32
    data['jobs'].append({'id': jid, 'status': 'running', 'kind': 'render'})
    workspace.put(data)
    marker = workspace.path(data['id']) / 'metadata' / ('job-' + jid) / 'dispatch.ready'
    marker.parent.mkdir()
    marker.touch()
    other = CaptionWorkspace(workspace.root)
    try:
        assert other.load(data['id'])['jobs'][0]['status'] == 'failed'
        assert not marker.exists() and marker.with_suffix('.interrupted').is_file()
    finally:
        other.close()


def test_enospc_on_actual_copy_cleans_partial_project(workspace, fixture_media, monkeypatch):
    original_open = Path.open
    class DiskFull:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def write(self, _block): raise OSError(28, 'injected ENOSPC')
    def open_file(path, mode='r', *args, **kwargs):
        if path.name == 'input.mp4' and mode == 'xb':
            return DiskFull()
        return original_open(path, mode, *args, **kwargs)
    monkeypatch.setattr(Path, 'open', open_file)
    before = digest(fixture_media[0])
    with fixture_media[0].open('rb') as stream, pytest.raises(OSError) as caught:
        workspace.import_stream(stream, 'source.mp4', subtitles=fixture_media[1])
    assert caught.value.errno == 28
    assert workspace.listing() == [] and digest(fixture_media[0]) == before


def test_local_http_boundary_ranges_and_assets(workspace, project):
    origin = 'http://127.0.0.1:19784'
    with TestClient(create_caption_app(workspace), base_url=origin, client=('127.0.0.1', 1234)) as client:
        page = client.get('/')
        assert page.status_code == 200 and "connect-src 'self'" in page.headers['content-security-policy']
        assert client.get('/assets/font.ttf').status_code == 200
        assert client.get('/api/projects', headers={'Host': 'evil.example'}).status_code == 403
        assert client.get('/api/projects', headers={'Sec-Fetch-Site': 'cross-site'}).status_code == 403
        assert client.post(f"/api/projects/{project['id']}/plan", json={}).status_code == 403
        assert client.post(f"/api/projects/{project['id']}/plan", json={}, headers={
            'Origin': 'https://evil.example', 'X-Autoclip-Local': '1'}).status_code == 403
        media = client.get(f"/api/projects/{project['id']}/source", headers={'Range': 'bytes=0-99'})
        assert media.status_code == 206 and len(media.content) == 100
        assert client.get('/api/projects/not-a-real-project').status_code == 404
        body = {'revision': 1, 'scenes': [{'id': 's1', 'start': 0, 'end': 2}]}
        saved = client.post(f"/api/projects/{project['id']}/plan", json=body,
                            headers={'Origin': origin, 'X-Autoclip-Local': '1'})
        assert saved.status_code == 200 and saved.json()['draft']['subtitles'] is True


def test_all_existing_locales_have_same_caption_keys_and_assets_are_local():
    locales = json.loads((ASSETS / 'locales.json').read_text())
    expected = {p.stem for p in (ASSETS.parents[2] / 'frontend/src/i18n/locales').resolve().glob('*.json')}
    assert set(locales) == expected and len(locales) == 13
    assert all(set(messages) == set(locales['zh']) and all(messages.values()) for messages in locales.values())
    for name in ['index.html', 'style.css', 'app.js']:
        source = (ASSETS / name).read_text()
        assert 'https://' not in source and 'http://' not in source
        assert 'innerHTML' not in source


def test_one_click_chains_existing_transcription_without_browser_and_never_renders(workspace, fixture_media):
    # Exercise the real scheduler and private dispatch with synthetic broker results.
    workspace.profile = Path('fixture-broker')
    origin = 'http://127.0.0.1:19784'
    headers = {'Origin': origin, 'X-AutoClip-Local': '1'}
    with TestClient(create_caption_app(workspace), base_url=origin, client=('127.0.0.1', 1234)) as client:
        with fixture_media[0].open('rb') as stream:
            data = workspace.import_stream(stream, 'synthetic.mp4')
        pid = data['id']
        transcribe, = data['jobs']
        route = f'/api/projects/{pid}/one-click'
        assert client.post(route).status_code == 403
        for _ in range(2):
            response = client.post(route, headers=headers)
            assert response.status_code == 200, response.text
            assert response.json()['job']['id'] == transcribe['id']
            assert response.json()['job']['one_click'] is True
        source = workspace.path(pid)
        (source / 'raw/input.srt').write_bytes(fixture_media[1].read_bytes())
        tp = source / 'metadata' / ('job-' + transcribe['id'])
        atomic(tp / 'result.json',dict(status='completed',seconds=1,grid_checksum='a'*64))
        # No HTTP poll, click, or request drives the transition.
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            fresh = workspace.load(pid)
            if len(fresh['jobs']) > 1:
                break
            time.sleep(.03)
        first, analysis = fresh['jobs']
        assert first['status'] == 'completed' and first['one_click_next'] == analysis['id']
        assert analysis['kind'] == 'analyze' and analysis['one_click'] is True
        ap = source / 'metadata' / ('job-' + analysis['id'])
        assert json.loads((ap / 'task.json').read_text())['scope'] == [0, fresh['info']['duration']]
        assert client.post(route, headers=headers).json()['job']['id'] == analysis['id']
        assert fresh['plan_hash'] is None and fresh['cues']
        assert digest(source / 'raw/input.mp4') == digest(fixture_media[0])
        assert not list(source.glob('output/**/*.mp4'))
        # The page can still know only the ASR ID at the instant of handoff.
        workspace.cancel(pid, transcribe['id'])
        atomic(ap / 'result.json', json.loads('{"status":"completed","seconds":1}'))
        assert wait_job(workspace, pid, analysis['id'])['status'] == 'cancelled'


@pytest.mark.parametrize('asr_state', ['failed', 'cancelled'])
def test_one_click_does_not_analyze_if_local_asr_fails_or_is_cancelled(workspace, fixture_media, asr_state):
    workspace.profile = Path('fixture-broker')
    with fixture_media[0].open('rb') as stream:
        data = workspace.import_stream(stream, 'synthetic.mp4')
    pid = data['id']
    job = workspace.one_click(pid)
    assert job['one_click'] is True
    if asr_state == 'cancelled':
        workspace.cancel(pid, job['id'])
    path = workspace.path(pid) / 'metadata' / ('job-' + job['id'])
    atomic(path / 'result.json', json.loads('{"status":"failed","error":"asr_failed"}'))
    assert wait_job(workspace, pid, job['id'])['status'] == asr_state
    first, = workspace.load(pid)['jobs']
    assert not first.get('one_click_next')
    assert not list(workspace.path(pid).glob('output/**/*.mp4'))


def _legacy_one_click_job(workspace, pid):
    # These fixtures are historical reports: preserve their real pre-brief job shape.
    with workspace.lock:
        return workspace._enqueue(workspace.load(pid), 'analyze', one_click=True)


def test_one_click_candidates_are_exact_caption_bound_and_read_only(workspace, project):
    pid = project['id']
    saved = plan(workspace, project, subtitles=False)
    workspace.profile = Path('fixture-broker')
    origin = 'http://127.0.0.1:19784'
    headers = {'Origin': origin, 'X-AutoClip-Local': '1'}
    with TestClient(create_caption_app(workspace), base_url=origin, client=('127.0.0.1', 1234)) as client:
        base = f'/api/projects/{pid}'
        job = _legacy_one_click_job(workspace, pid)
        assert job['kind'] == 'analyze' and job['one_click'] is True
        chapter = {
            'id': 'T01', 'mode': 'hook_first', 'editorial_review': 'passed',
            'editorial_checks': {'outcome': 'hook_accepted', 'checks': dict.fromkeys(
                ['flow', 'meaning', 'opening', 'ending'], True)},
            'scenes': [{'id': 's1', 'start': 5, 'end': 7, 'role': 'hook'},
                       {'id': 's2', 'start': 0, 'end': 2, 'role': 'body'},
                       {'id': 's3', 'start': 10, 'end': 12, 'role': 'close'}],
        }
        report = {'analysis_version': 'editorial_v1', 'recommended': 'T01', 'chapters': [chapter,
                  {**chapter, 'id': 'T02', 'mode': 'source_order'},
                  {**chapter, 'id': 'T03', 'editorial_review': 'failed'},
                  {**chapter, 'id': 'T04', 'editorial_checks': {'outcome': 'hook_accepted', 'checks': {'flow': True}}}]}
        path = workspace.path(pid) / 'metadata' / ('job-' + job['id'])
        (path / 'chapters.json').write_text(json.dumps(report))
        atomic(path / 'result.json', json.loads('{"status":"completed","seconds":1}'))
        assert wait_job(workspace, pid, job['id'])['status'] == 'completed'
        analysis = base + '/analysis'
        assert client.get(analysis, params={'job_id': '0'*32}).json()['analysis'] is None
        assert client.get(analysis, params={'job_id': job['id']}).json()['analysis']['previewable'] == ['T01']
        candidate = f'{analysis}/{job["id"]}/candidates/'
        for cid in ('T02', 'T03', 'T04', 'T05'):
            assert client.get(candidate + cid + '/preview').status_code >= 400
        res = client.get(candidate + 'T01/preview')
        assert res.status_code == 200, res.text
        preview = res.json()
        assert preview['draft']['subtitles'] and preview['track']['enabled']
        assert [s['start'] for s in preview['draft']['scenes']] == [5, 0, 10]
        assert [(s['start'], s['end'], s['text']) for s in preview['track']['output']] == [
            (0, 2, '第二段测试'), (2, 4, '第一段测试'), (4, 6, '第三段测试')]
        fresh = workspace.load(pid)
        assert (fresh['draft'], fresh['plan_hash'], fresh['revision']) == (
            saved['draft'], saved['plan_hash'], saved['revision'])
        assert all(j['kind'] != 'render' for j in fresh['jobs'])
        assert client.post(base + '/export', json={'plan_hash': fresh['plan_hash']}, headers=headers).status_code == 409
        workspace.edit_captions(pid, fresh['revision'], [{'id': fresh['cues'][0]['id'], 'text': '校订测试'}])
        assert client.get(candidate + 'T01/preview').status_code >= 400


@pytest.fixture
def v2_selection(workspace, project):
    """Persist a synthetic analysis-worker receipt using the normal local job lifecycle."""
    pid = project['id']
    cues = project['cues']
    first, middle, last = cues
    proof = {key: {'first': cue['id'], 'last': cue['id'], 'start': cue['start'],
                   'end': cue['end'], 'quote': cue['text']}
             for key, cue in zip(('claim', 'support', 'closing'), cues)}
    selection = {'kind': 'how_to', 'audience': '合成测试受众', 'payoff': '合成测试收获',
                 'reason': '合成测试依据', 'criteria': dict.fromkeys(
                     ('relevance', 'novelty', 'evidence', 'payoff', 'independence'), 2),
                 'evidence': proof}

    def scene(cue, role):
        return {'id': 's' + cue['id'], 'first': cue['id'], 'last': cue['id'],
                'start': cue['start'], 'end': cue['end'], 'role': role}

    def chapter(cid, moved):
        scenes = [scene(middle, 'hook'), scene(first, 'body')] if moved else [
            scene(first, 'body'), scene(middle, 'body')]
        return {'id': cid, 'title': '自制样例', 'first': first['id'], 'last': last['id'],
                'start': first['start'], 'end': last['end'], 'seconds': 15, 'appeal': 10,
                'selection': selection, 'scenes': scenes + [scene(last, 'close')],
                'mode': 'hook_first' if moved else 'source_order', 'editorial_review': 'passed',
                'editorial_checks': {'outcome': 'hook_accepted' if moved else 'body_accepted',
                                     'checks': dict.fromkeys(('flow', 'meaning', 'opening', 'ending'), True),
                                     'clean_body_confirmed': True}}

    report = {'analysis_version': 'editorial_v2', 'scope': [0, project['info']['duration']],
              'recommended': 'T02', 'window_count': 1, 'failed_windows': 0,
              'reading': {'summary': '自制材料全文摘要', 'sections': [
                  {'first': first['id'], 'last': last['id'], 'start': first['start'], 'end': last['end'],
                   'anchor': [middle['id'], middle['id']], 'summary': '自制材料阅读笔记'}],
                          'coverage': {'complete': True, 'selected_cues': 3, 'read_cues': 3,
                                       'screened_cues': 3, 'segments_total': 1, 'segments_read': 1,
                                       'segments_screened': 1}},
              'selection': {'rubric_version': 'spread_v1', 'discovered': 2, 'qualified': 2,
                            'reviewed': 2, 'eligible': 2, 'limited': False},
              'chapters': [chapter('T02', False), chapter('T01', True)]}
    workspace.profile = Path('fixture-broker')
    job = _legacy_one_click_job(workspace, pid)
    path = workspace.path(pid) / 'metadata' / ('job-' + job['id'])
    (path / 'chapters.json').write_text(json.dumps(report))
    atomic(path / 'result.json', json.loads('{"status":"completed","seconds":1}'))
    assert wait_job(workspace, pid, job['id'])['status'] == 'completed'
    return job['id'], report, path / 'chapters.json'


def test_v2_overview_clip_pages_complete_transcript_and_readonly_previews(workspace, project, v2_selection):
    jid, report, _ = v2_selection
    pid = project['id']
    base = f'/api/projects/{pid}'
    before = workspace.load(pid)
    origin = 'http://127.0.0.1:19784'
    headers = {'Origin': origin, 'X-Autoclip-Local': '1'}
    with TestClient(create_caption_app(workspace), base_url=origin, client=('127.0.0.1', 1234)) as client:
        # Deep links and reloads serve the local application shell, not a server 404.
        for path in ('/', f'/projects/{pid}/editor', f'/projects/{pid}/clips/{jid}/T01', f'/projects/{pid}/clips/{jid}/R01'):
            response = client.get(path)
            assert response.status_code == 200 and response.headers['content-type'].startswith('text/html')
            assert "connect-src 'self'" in response.headers['content-security-policy']
        assert client.get(f'/projects/{pid}/clips/bad-id/T01').status_code == 404
        assert client.get(f'/projects/{pid}/clips/{jid}/bad-id').status_code == 404
        assert client.get(f'/projects/{"0"*32}/editor').status_code == 404
        transcript = client.get(base + '/transcript')
        assert transcript.status_code == 200 and 'transcript.srt' in transcript.headers['content-disposition']
        assert transcript.text.strip().split('\n\n') == [
            '1\n00:00:00,000 --> 00:00:05,000\n第一段测试',
            '2\n00:00:05,000 --> 00:00:10,000\n第二段测试',
            '3\n00:00:10,000 --> 00:00:15,000\n第三段测试']
        assert client.get(base + '/transcript', headers={'Host': 'evil.example'}).status_code == 403
        overview = client.get(base + '/analysis', params={'job_id': jid}).json()['analysis']
        assert overview['reading'] == report['reading']
        assert overview['previewable'] == ['T02', 'T01']
        for cid, expected in [('T02', [0, 5, 10]), ('T01', [5, 0, 10])]:
            response = client.get(f'{base}/analysis/{jid}/candidates/{cid}/preview')
            assert response.status_code == 200, response.text
            preview = response.json()
            assert preview['chapter_id'] == cid and preview['job_id'] == jid and preview['revision'] == before['revision']
            assert preview['draft']['subtitles'] and preview['track']['enabled']
            assert [item['start'] for item in preview['draft']['scenes']] == expected
            assert [cue['start'] for cue in preview['track']['source']] == expected
            assert [cue['start'] for cue in preview['track']['output']] == [0, 5, 10]
        assert client.post(base + '/export', headers=headers, json={'approved': True, 'plan_hash': '0'*64}).status_code == 409
        assert workspace.load(pid) == before  # Navigating, switching or reading the transcript did not save/render.
        assert not list(workspace.path(pid).glob('output/**/*.mp4'))
        updated = workspace.edit_captions(pid, before['revision'], [{'id': 'c00001', 'text': '新版第一段'}])
        assert updated['subtitle_sha256'] != before['subtitle_sha256']
        assert '新版第一段' in client.get(base + '/transcript').text
        assert client.get(base + '/analysis', params={'job_id': jid}).json()['analysis'] is None
        assert client.get(f'{base}/analysis/{jid}/candidates/T02/preview').status_code == 404


@pytest.mark.parametrize('damage', [
    'incomplete', 'missing_screen_cue', 'understated_total', 'missing_body_review',
    'duplicate_refs', 'early_closing', 'wrong_quote', 'invented_time', 'omitted_support',
])
def test_v2_preview_rejects_partial_coverage_unconfirmed_body_or_invalid_source_proof(
        workspace, project, v2_selection, damage):
    jid, original, file = v2_selection
    report = deepcopy(original)
    chapter = report['chapters'][0]
    report['chapters'] = [chapter]
    coverage = report['reading']['coverage']
    evidence = chapter['selection']['evidence']
    if damage == 'incomplete':
        coverage['complete'] = False
    elif damage == 'missing_screen_cue':
        coverage['screened_cues'] -= 1
    elif damage == 'understated_total':
        coverage.update(selected_cues=1, read_cues=1, screened_cues=1)
    elif damage == 'missing_body_review':
        chapter['editorial_checks'].pop('clean_body_confirmed')
    elif damage == 'duplicate_refs':
        evidence['support'] = evidence['claim']
    elif damage == 'early_closing':
        evidence['closing'], evidence['claim'] = evidence['claim'], evidence['closing']
    elif damage == 'wrong_quote':
        evidence['claim']['quote'] = '并非素材原话'
    elif damage == 'invented_time':
        evidence['support']['start'] += .25
    elif damage == 'omitted_support':
        chapter['scenes'].pop(1)
    file.write_text(json.dumps(report))
    pid = project['id']
    base = f'/api/projects/{pid}/analysis'
    saved = workspace.load(pid)
    origin = 'http://127.0.0.1:19784'
    with TestClient(create_caption_app(workspace), base_url=origin, client=('127.0.0.1', 1234)) as client:
        assert client.get(base, params={'job_id': jid}).json()['analysis']['previewable'] == []
        assert client.get(f'{base}/{jid}/candidates/T02/preview').status_code == 404
    assert workspace.load(pid) == saved


def test_approved_zoom_is_in_real_picture_not_just_plan(workspace, project):
    from backend.utils.ffmpeg_utils import get_ffmpeg_path
    data=workspace.plan(project['id'],project['revision'],{'subtitles':False,'scenes':[
        {'id':'wide','start':1,'end':2}, {'id':'close','start':1,'end':2,'punch':1.4,'focus_x':.2}]})
    job=workspace.start_job(data['id'],'render',plan_hash=data['plan_hash'],approved=True)
    assert wait_job(workspace,data['id'],job['id'])['status']=='completed'
    video=workspace.download(data['id'],job['id'],'video')
    def pixels(t):
        return subprocess.check_output([get_ffmpeg_path(),'-v','error','-ss',str(t),'-i',str(video),
            '-frames:v','1','-vf','scale=80:48,format=gray','-f','rawvideo','-'])
    wide,close=pixels(.25),pixels(1.25)
    assert len(wide)==len(close)==3840
    assert sum(abs(a-b) for a,b in zip(wide,close))/3840 > 7


def test_glossary_inbox_is_opt_in_and_does_not_edit_subtitles(workspace,project):
    base='http://127.0.0.1:19784'
    with TestClient(create_caption_app(workspace),base_url=base,client=('127.0.0.1',4040)) as cli:
        url='/api/projects/'+project['id']
        headers={'Origin':base,'X-Autoclip-Local':'1'}
        assert cli.get(url+'/term-inbox').json()=={'terms':[]}
        res=cli.post(url+'/glossary',json={'revision':1,'terms':'第一段 => 一段测试'},headers=headers)
        assert res.status_code==200 and len(res.json()['changes'])==1
        assert cli.get(url+'/glossary').json()['terms']=='第一段 => 一段测试'
        assert workspace.load(project['id'])['subtitle_sha256']==project['subtitle_sha256']


@pytest.mark.skipif(sys.platform != 'darwin', reason='verified local character converter is macOS only')
def test_animated_claim_and_simplified_captions_use_approved_plan(workspace, project):
    from backend.utils.ffmpeg_utils import get_ffmpeg_path
    from backend.services.local_emphasis import simplified
    revised = workspace.edit_captions(project['id'], project['revision'],
                                      [{'id':'c00001','text':'團隊發現這個問題'}])
    original = revised['cues'][0]['text']
    d = workspace.plan(project['id'],revised['revision'],{'subtitles':True,'local_simplified':True,'scenes':[
        {'id':'wide','start':0,'end':4},
        {'id':'focus','start':0,'end':4,'emphasis':[1,2.6],'punch':1.48,'focus_x':.8}]})
    t = caption_track(d['cues'],d['draft'],d['info'])
    assert all(v['text']==simplified(original)=='团队发现这个问题' for v in t['output'])
    job=workspace.start_job(d['id'],'render',plan_hash=d['plan_hash'],approved=True)
    assert wait_job(workspace,d['id'],job['id'])['status']=='completed'
    v=workspace.download(d['id'],job['id'],'video')
    def diff(t):
        def pixels(at):
            return subprocess.check_output([get_ffmpeg_path(),'-v','error','-ss',str(at),'-i',str(v),
                '-frames:v','1','-vf','crop=iw:ih/2:0:0,scale=80:40,format=gray','-f','rawvideo','-'])
        a,b=pixels(t),pixels(t+4)
        assert len(a)==len(b)==3200
        return sum(abs(x-y) for x,y in zip(a,b))/len(a)
    assert diff(1.75)>max(diff(.25),diff(3.5))+6
    assert '团队发现这个问题' in workspace.download(d['id'],job['id'],'subtitles').read_text()
    assert workspace.load(d['id'])['cues'][0]['text']==original


def test_fixed_speaker_cut_and_pace_use_shared_media_and_caption_clocks(workspace,project):
    from backend.utils.ffmpeg_utils import get_ffmpeg_path
    import numpy as np
    d=workspace.plan(project['id'],project['revision'],{'subtitles':True,'scenes':[
        dict(id='wide',start=0,end=4),dict(id='near',start=0,end=4,punch=2.6,focus_x=.8,portrait_hold=1.8),
        dict(id='quick',start=5,end=9,tempo=1.12),dict(id='slow',start=10,end=14,tempo=.96)]})
    t=caption_track(d['cues'],d['draft'],d['info'])
    assert t['duration']==pytest.approx(8+round(4/1.12*30)/30+round(4/.96*30)/30)
    assert next(r for r in t['source'] if r['scene']==2)['start']==5
    assert next(r for r in t['output'] if r['scene']==2)['start']==8
    job=workspace.start_job(d['id'],'render',plan_hash=d['plan_hash'],approved=True)
    assert wait_job(workspace,d['id'],job['id'])['status']=='completed'
    v=workspace.download(d['id'],job['id'],'video')
    def pixels(at):
        return np.frombuffer(subprocess.check_output([get_ffmpeg_path(),'-v','error','-ss',str(at),'-i',str(v),
            '-frames:v','1','-vf','crop=iw:ih/2:0:0,scale=80:40,format=gray','-f','rawvideo','-']),np.uint8).astype(float)
    assert np.mean(abs(pixels(.2)-pixels(4.2)))>np.mean(abs(pixels(3)-pixels(7)))+6
    for at in [8.6,12.4]:
        wav=np.frombuffer(subprocess.check_output([get_ffmpeg_path(),'-v','error','-ss',str(at),'-i',str(v),
            '-t','0.5','-ac','1','-ar','16000','-f','f32le','-']),'<f4')
        assert abs(np.argmax(abs(np.fft.rfft(wav)))*16000/len(wav)-400)<7


def test_primary_pick_requires_final_review_moved_hook_and_full_file(workspace, project, v2_selection):
    from backend.services.editorial_polish import reviewed_order_hash
    jid, original, path = v2_selection
    pid = project['id']
    report = deepcopy(original)
    assert workspace.analysis(pid, jid).get('primary_pick') is None  # never upgrade legacy reviews
    report['polish_version'] = 'polish_2'
    for c in report['chapters']:
        c['second_pass'] = dict(version='polish_2', passed=True, clean_body=True,
                                edit_hash=reviewed_order_hash(c['scenes']))
    path.write_text(json.dumps(report))
    data = workspace.analysis(pid, jid)
    assert data['primary_pick'] == dict(chapter_id='T01', basis='whole_transcript_hook_v1',
                                        compared=2, eligible_hooks=1, camera='source_frame', final_comparison='only_eligible')
    assert data['recommended'] == data['previewable'][0] == 'T01'
    # A persisted heuristic framing or an old sidecar is not speaking-person evidence.
    c = report['chapters'][1]
    c['scenes'][0].update(punch=2.2, focus_x=.8, focus_y=.5)
    path.write_text(json.dumps(report))
    assert all(s['punch']==1 for s in workspace.candidate_preview(pid,jid,'T01')['draft']['scenes'])
    c['second_pass']['edit_hash'] = '0'*64
    path.write_text(json.dumps(report))
    assert workspace.analysis(pid,jid)['primary_pick'] is None
    assert workspace.analysis(pid,jid)['recommended'] is None
    assert workspace.analysis(pid,jid)['previewable']==['T02']
    c['second_pass']['edit_hash'] = reviewed_order_hash(c['scenes'])
    report['scope'][1] -= .01
    path.write_text(json.dumps(report))
    assert workspace.analysis(pid,jid)['primary_pick'] is None


def test_approved_retimed_preview_srt_and_burn_share_same_final_pages(workspace, project, v2_selection):
    import numpy as np
    import pysrt
    from backend.services.editorial_polish import reviewed_order_hash
    from backend.services.final_caption_alignment import build_review
    from backend.utils.ffmpeg_utils import get_ffmpeg_path
    jid,report,path=v2_selection
    report['polish_version']='polish_2'
    for ch in report['chapters']:
        ch['second_pass']=dict(version='polish_2',passed=True,clean_body=True,edit_hash=reviewed_order_hash(ch['scenes']))
    path.write_text(json.dumps(report))
    data=workspace.load(project['id']);pid=data['id'];ch=report['chapters'][1]
    mid=data['cues'][1]
    w=[(.37,4.74,mid['text'],.99)]
    audit=build_review(path.parent,data,jid,ch,None,None,decoder=lambda *a:[w,w])
    assert audit['complete'] and audit['aligned']==1
    preview=workspace.candidate_preview(pid,jid,ch['id'])
    assert preview['timing_audit']==audit and preview['timing_review']
    assert preview['track']['output'][0]['start']==pytest.approx(.37)
    save={k:preview['draft'][k] for k in ('aspect','scenes','subtitles','subtitle_style','local_simplified')}
    save['timing_review']=preview['timing_review']
    tampered=deepcopy(save);tampered['scenes'][0]['tempo']=.99
    with pytest.raises(CaptionError,match='revision_conflict'):workspace.plan(pid,data['revision'],tampered)
    saved=workspace.plan(pid,data['revision'],save)
    assert saved['caption_timing']['token']==preview['timing_review']
    (path.parent/f"final-caption-clock-{ch['id']}.json").unlink()  # the approved clock is a frozen snapshot
    workspace.profile=None
    def render(d):
        j=workspace.start_job(pid,'render',plan_hash=d['plan_hash'],approved=True)
        assert wait_job(workspace,pid,j['id'])['status']=='completed'
        return j['id'],workspace.download(pid,j['id'],'video')
    j,v=render(saved)
    srt=pysrt.open(str(workspace.download(pid,j,'subtitles')))
    assert (srt[0].start.ordinal,srt[0].end.ordinal,srt[0].text)==(370,4740,mid['text'])
    base=workspace.plan(pid,saved['revision'],dict(save,subtitles=False,timing_review=None))
    _,plain=render(base)
    def frame(file,t):
        raw=subprocess.check_output([get_ffmpeg_path(),'-v','error','-ss',str(t),'-i',str(file),'-frames:v','1',
                '-vf','crop=iw:ih/2:0:ih/2,format=gray','-f','rawvideo','-'])
        return np.frombuffer(raw,np.uint8).astype(float)
    def changed(t):return np.sum(np.abs(frame(v,t)-frame(plain,t))>50)
    assert changed(.8)>changed(.15)+20  # accepted onset, not original time 0


def test_preparing_same_job_alternative_keeps_primary_and_approval_separate(workspace,project,v2_selection,monkeypatch):
    from backend.services.editorial_polish import reviewed_order_hash
    from backend.services import postcut_framing as cam, primary_relisten as notes, final_caption_alignment as clock
    jid,report,path=v2_selection
    original=report['chapters'][1]
    alternate=deepcopy(original)
    alternate['id']='T03'
    # Distinct approved edit (different order signature/clock) within the same source.
    for scene in alternate['scenes']:
        scene['id']='other'+scene['id']
    report.update(chapters=[original,alternate],polish_version='polish_2')
    for c in report['chapters']:
        c['second_pass']=dict(passed=True,version='polish_2',clean_body=True,edit_hash=reviewed_order_hash(c['scenes']))
    path.write_text(json.dumps(report))
    data=workspace.load(project['id']);pid=data['id'];jobdir=path.parent
    def prepare(ch,z):
        def cfg(_,s,*args):
            return dict(id=s['id'],start=s['start'],end=s['end'],punch=z,focus_x=.5,focus_y=.5,framing_windows=[])
        monkeypatch.setattr(cam,'analyze_shot',cfg)
        cam.write_framing(jobdir,data,jid,ch,None,None)
        mid=data['cues'][1]
        ws=[(.37,4.74,mid['text'],.99)]
        clock.build_review(jobdir,data,jid,ch,None,None,decoder=lambda *args:[ws,ws])
        notes.write_notes(jobdir,data,jid,ch,None,None,decode=lambda *args:[
            dict(cue=mid['id'],start=mid['start'],end=mid['end'],before=mid['text'],after='',basis='listen')])
    prepare(original,1.12)
    for kind in ('postcut-framing','final-caption-clock','primary-relisten'):
        (jobdir/f"{kind}-{original['id']}.json").rename(jobdir/f'{kind}.json')
    primary=workspace.candidate_preview(pid,jid,original['id'])
    assert not workspace.candidate_preview(pid,jid,alternate['id'])['camera_review']
    prepare(alternate,1.31)
    assert workspace.candidate_preview(pid,jid,original['id'])==primary
    other=workspace.candidate_preview(pid,jid,alternate['id'])
    assert other['camera_review'] and primary['camera_review']
    assert other['draft']['scenes'][0]['punch']==1.31 and primary['draft']['scenes'][0]['punch']==1.12
    assert len(other['relisten'])==1 and other['timing_audit']['aligned']==1
    assert other['track']['output'][0]['start']==pytest.approx(.37)
    save={k:other['draft'][k] for k in ('aspect','scenes','subtitles','subtitle_style','local_simplified')}
    with pytest.raises(CaptionError,match='revision_conflict'):
        workspace.plan(pid,data['revision'],dict(save,timing_review=primary['timing_review']))
    assert workspace.load(pid)['plan_hash']==data.get('plan_hash')
    saved=workspace.plan(pid,data['revision'],dict(save,timing_review=other['timing_review']))
    assert saved['caption_timing']['token']==other['timing_review']
    assert not any(j['kind']=='render' for j in saved['jobs'])


def test_composition_is_an_explicit_get_only_variant_not_part_of_the_approvable_draft(workspace, project, v2_selection, monkeypatch):
    from backend.services import composition_proof, postcut_framing
    from backend.services.editorial_polish import reviewed_order_hash
    jid, report, path = v2_selection
    ch = report['chapters'][1]
    ch['second_pass'] = dict(passed=True, version='polish_2', clean_body=True, edit_hash=reviewed_order_hash(ch['scenes']))
    report.update(chapters=[ch], polish_version='polish_2')
    path.write_text(json.dumps(report))
    # This boundary test stubs only the numerical proof; the real proof's tamper,
    # speaker match and alignment conditions have their own measurement tests.
    monkeypatch.setattr(postcut_framing, 'apply_framing', lambda folder, data, job, chapter, draft:dict(draft))
    src = project['id']
    origin='http://127.0.0.1:19784'
    with TestClient(create_caption_app(workspace),base_url=origin,client=('127.0.0.1',1234)) as client:
        url = f'/api/projects/{src}/analysis/{jid}/candidates/{ch["id"]}/preview'
        plain = client.get(url)
        assert plain.status_code == 200 and 'composition' not in plain.json()
        assert client.get(url+'?composition=true').status_code == 404
        proof = dict(scene_id=ch['scenes'][0]['id'],start=0.,end=1.,punch=3.,focus_x=.2,focus_y=.4,
                     crop_width=320,crop_height=180,body_share=.29)
        monkeypatch.setattr(composition_proof, 'load_proof', lambda *args:proof)
        comp = client.get(url+'?composition=true')
        assert comp.status_code == 200 and comp.json()['composition'] == proof
        assert comp.json()['draft'] == plain.json()['draft'] and comp.json()['track'] == plain.json()['track']
        assert 'composition' not in client.get(url).json()
        assert client.post(url+'?composition=true',headers={'origin':origin,'x-autoclip-local':'1'}).status_code == 405
        assert not any(j['kind']=='render' for j in workspace.load(src)['jobs'])


def test_whole_sentence_requires_its_own_evidence_and_never_falls_back_to_one_second(workspace, project, v2_selection, monkeypatch):
    from backend.services import composition_proof, sentence_composition, final_caption_alignment
    from backend.services.editorial_polish import reviewed_order_hash
    jid, report, path = v2_selection
    ch=report['chapters'][1]
    ch['second_pass']=dict(passed=True,version='polish_2',clean_body=True,edit_hash=reviewed_order_hash(ch['scenes']))
    report.update(chapters=[ch],polish_version='polish_2')
    path.write_text(json.dumps(report))
    monkeypatch.setattr(final_caption_alignment,'load_review', lambda *args:dict(checked=1,fixes=[],token='synthetic-token'))
    p=dict(scene_id=ch['scenes'][0]['id'],start=1.,end=2.,punch=2.2,focus_x=.5,focus_y=.5,
           crop_width=320,crop_height=180,body_share=.31)
    monkeypatch.setattr(composition_proof,'load_proof',lambda *args:p)
    src=project['id'];origin='http://127.0.0.1:19784'
    with TestClient(create_caption_app(workspace),base_url=origin,client=('127.0.0.1',1234)) as client:
        u=f'/api/projects/{src}/analysis/{jid}/candidates/{ch["id"]}/preview'
        base=client.get(u).json()
        assert client.get(u+'?sentence=true').status_code==404
        monkeypatch.setattr(sentence_composition,'load_sentence_proof',lambda *args:p)
        assert client.get(u+'?sentence=true').status_code==404
        result=dict(p,end=5.,whole_sentence=True,foreground_share=.30)
        monkeypatch.setattr(sentence_composition,'load_sentence_proof',lambda *args:result)
        edited=client.get(u+'?sentence=true')
        assert edited.status_code==200 and edited.json()==dict(base,composition=result)
        assert client.get(u+'?sentence=true&composition=true').status_code==404
        assert client.get(u+'?sentence=true&director=true').status_code==404
        assert 'composition' not in client.get(u).json()
        assert not any(z['kind']=='render' for z in workspace.load(src)['jobs'])
