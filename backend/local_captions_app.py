"""Explicit local-only caption entry, separate from cloud-capable legacy startup."""
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
import argparse
import json
import os
import re
import tempfile
import sys

from fastapi import FastAPI, File, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from backend.services.local_captions import CaptionError, CaptionWorkspace
from backend.services.editorial_request import MAX_LENGTH as MAX_BRIEF_LENGTH

ASSETS = Path(__file__).parent / 'assets/local_captions'


class Edits(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: int = Field(ge=1)
    edits: list[dict[str, str]] = Field(max_length=5000)


class Plan(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: int = Field(ge=1)
    scenes: list[dict] = Field(min_length=1, max_length=30)
    timing_review: str | None = Field(default=None, max_length=110)
    term_review: str | None = Field(default=None, max_length=110)
    local_simplified: bool = sys.platform == 'darwin'
    aspect: str = 'original'
    subtitle_style: str = 'clean'
    subtitles: bool = True


class Glossary(BaseModel):
    revision: int = Field(ge=1)
    terms: str = Field(max_length=20000)


class Approval(BaseModel):
    model_config = ConfigDict(extra='forbid')
    plan_hash: str = Field(pattern='^[a-f0-9]{64}$')
    approved: bool = False


class EditingBrief(BaseModel):
    model_config = ConfigDict(extra='forbid')
    brief: str = Field(default='', strict=True, max_length=MAX_BRIEF_LENGTH)


class TermAtCue(BaseModel):
    model_config = ConfigDict(extra='forbid')
    cue_id: str = Field(min_length=1,max_length=40)
    term: str = Field(min_length=2,max_length=32)


class TermContextRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: int = Field(ge=1,strict=True)
    items: list[TermAtCue] = Field(min_length=1,max_length=4)
    model: Literal['small','large-v3']


class EmptyProofOptions(BaseModel):
    # Versioned choice is a query enum. Never ignore a body asking for a different model.
    model_config = ConfigDict(extra='forbid')


class AcousticChoices(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: int = Field(ge=1)
    ids: list[str] = Field(min_length=1,max_length=25000)


class AnalysisScope(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    start: float | None = None
    end: float | None = None


def create_caption_app(workspace: CaptionWorkspace, port: int = 19784, *, showcase: bool = False):
    @asynccontextmanager
    async def lifespan(_app):
        if not showcase:
            board.start()
        try:
            yield
        finally:
            await run_in_threadpool(board.close)
            await run_in_threadpool(workspace.close)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    origin = f'http://127.0.0.1:{port}'

    @app.middleware('http')
    async def local_boundary(request: Request, call_next):
        if (request.headers.get('host') != f'127.0.0.1:{port}'
                or not request.client or request.client.host not in ('127.0.0.1', '::1')
                or request.headers.get('sec-fetch-site') not in (None, 'same-origin', 'none')
                or request.headers.get('origin') not in (None, origin)):
            return JSONResponse({'error': 'local_only'}, status_code=403)
        if request.method not in ('GET', 'HEAD') and (
                request.headers.get('origin') != origin or request.headers.get('x-autoclip-local') != '1'):
            return JSONResponse({'error': 'local_only'}, status_code=403)
        if showcase and request.method not in ('GET','HEAD'):
            return JSONResponse({'error':'demo_read_only'},status_code=403,headers={'Cache-Control':'no-store'})
        try:
            length = int(request.headers.get('content-length', '0') or '0')
        except ValueError:
            return JSONResponse({'error': 'invalid_request'}, status_code=400)
        if length < 0 or length > 8 * 1024**3 + 1024**2:
            return JSONResponse({'error': 'file_too_large'}, status_code=413)
        response = await call_next(request)
        response.headers.update({
            'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
            'Referrer-Policy': 'no-referrer', 'Cross-Origin-Resource-Policy': 'same-origin',
            'Content-Security-Policy': "default-src 'self'; connect-src 'self'; script-src 'self'; "
                "style-src 'self'; font-src 'self'; img-src 'self' data:; media-src 'self'; "
                "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
        })
        return response

    @app.exception_handler(CaptionError)
    async def caption_error(_request, error):
        status = 404 if error.code == 'not_found' else 409 if error.code in ('busy', 'revision_conflict', 'approval_required') else 422
        return JSONResponse({'error': error.code}, status_code=status)

    @app.exception_handler(OSError)
    async def io_error(_request, error):
        return JSONResponse({'error': 'disk_full' if error.errno == 28 else 'io_failed'}, status_code=507)

    @app.exception_handler(ValueError)
    async def validation_error(_request, _error):
        return JSONResponse({'error': 'invalid_plan'}, status_code=422)

    def shell(name):
        if not showcase:
            return FileResponse(ASSETS/name)
        # A showcase never enables private uploads, model jobs or exports.
        html=(ASSETS/name).read_text()
        html,count=re.subn(r'<body(?=[\s>])','<body data-demo="1"',html,count=1)
        if count!=1:raise CaptionError('not_found')
        if name=='index.html':
            # Keep the feedback form visible as a feature, without inviting private text.
            for field in ('feedbackWords','feedbackSend'):
                html=html.replace('id="'+field+'"','id="'+field+'" disabled data-readonly',1)
        return Response(html,media_type='text/html')

    @app.get('/')
    def index(request: Request):
        # Previously opened project/run URLs are never redirected away from live work.
        return shell('index.html' if request.query_params else 'workbench.html')

    @app.get('/workbench')
    def workbench_page():
        return shell('workbench.html')

    @app.get('/api/workbench-profile')
    def workbench_profile():
        return {'version':1,'demo':showcase,'read_only':showcase,'inference':'local_worker',
                'codex':'explicit_local_control','exports':'manual_approval'}

    @app.get('/projects/{pid}/editor')
    def editor_page(pid: str):
        workspace.path(pid)
        return shell('index.html')

    @app.get('/projects/{pid}/clips/{jid}/{cid}')
    def clip_page(pid: str, jid: str, cid: str):
        workspace.path(pid)
        if not re.fullmatch(r'[a-f0-9]{32}', jid) or not re.fullmatch(r'[TR][0-9]{2}', cid):
            raise CaptionError('not_found')
        return shell('index.html')

    @app.get('/assets/{name}')
    def asset(name: str):
        if name == 'workbench.html':
            return shell('workbench.html')
        if name == 'font.ttf':
            return FileResponse(ASSETS.parent / 'fonts/NotoSansSC-Medium.ttf')
        if name == 'workbench-brand.png':
            from backend.services.workbench_brand import verified_brand
            data=verified_brand()
            if data is None:raise CaptionError('not_found')
            return Response(data,media_type='image/png')
        if name not in ('app.js','style.css','locales.json','workbench.css','workbench.html','workbench.js',
                        'workbench-i18n.js','workbench-detail.js'):
            raise CaptionError('not_found')
        return FileResponse(ASSETS / name)

    @app.get('/api/projects')
    def projects():
        return {'projects': workspace.listing()}

    @app.post('/api/import')
    def import_video(video: UploadFile = File(...)):
        try:
            return workspace.import_stream(video.file, video.filename or '')
        finally:
            video.file.close()

    @app.get('/api/projects/{pid}')
    def project(pid: str):
        data = workspace.load(pid)
        if data['cues']:
            data['track'] = workspace.saved_track(data)
        active = next((j for j in reversed(data['jobs']) if j['status'] in ('queued','running')), None)
        if active:
            progress = workspace.path(pid) / 'metadata' / ('job-' + active['id']) / 'progress.json'
            if progress.is_file():
                active['progress'] = json.loads(progress.read_text())
        return data

    @app.post('/api/projects/{pid}/analysis')
    def analyze(pid: str, scope: AnalysisScope):
        return workspace.start_job(pid, 'analyze', scope=(scope.start, scope.end))

    @app.post('/api/projects/{pid}/second-pass')
    def second_pass(pid: str):
        return workspace.polish_latest(pid)

    @app.get('/api/projects/{pid}/analysis')
    def analysis(pid: str, job_id: str | None = None):
        return {'analysis': workspace.analysis(pid, job_id)}

    @app.post('/api/projects/{pid}/one-click')
    def one_click(pid: str, body: EditingBrief | None = None, fresh_v3: bool = False):
        brief=body.brief if body is not None else ''
        if fresh_v3:
            from backend.services.integrated_v3 import route
            return route(workspace,pid,brief)
        return {'project_id':pid,'job': workspace.one_click(pid,brief=brief)}

    @app.post('/api/projects/{pid}/term-context')
    def check_local_terms(pid: str, body: TermContextRequest):
        return {'job':workspace.term_context(pid,body.revision,[v.model_dump() for v in body.items],body.model)}

    @app.get('/api/projects/{pid}/term-context/{jid}')
    def checked_local_terms(pid: str,jid: str):
        from backend.services.term_context_task import checked
        with workspace.lock:
            return checked(workspace,workspace.load(pid),jid)

    @app.get('/api/proofread/models')
    def proof_models():
        from backend.services.local_hearing_model import large_v3_presence
        return {'models':[{'name':'small','state':'default'},{'name':'large-v3','state':large_v3_presence()}]}

    @app.post('/api/projects/{pid}/proofread')
    def start_proofread(pid: str, request: Request, model_name: str = 'small', body: EmptyProofOptions | None = None):
        if set(request.query_params)-{'model_name'} or len(request.query_params.getlist('model_name'))>1:
            raise CaptionError('model_unavailable')
        return {'job': workspace.start_job(pid,'proofread',proof_model=model_name)}

    @app.get('/api/projects/{pid}/proofread/{jid}')
    def acoustic_choices(pid: str, jid: str):
        from backend.services.caption_proof_workspace import load_result,visible
        data = workspace.load(pid)
        return visible(load_result(workspace,data,jid),data)

    @app.post('/api/projects/{pid}/proofread/{jid}/copy')
    def acoustic_copy(pid: str, jid: str, body: AcousticChoices):
        from backend.services.caption_proof_workspace import make_copy
        return make_copy(workspace,pid,jid,body.revision,body.ids)

    @app.post('/api/projects/{pid}/analysis/{jid}/rehear')
    def rehear(pid: str, jid: str, model_name: str = 'small'):
        return {'job': workspace.rehear(pid, jid, model_name=model_name)}

    @app.get('/api/projects/{pid}/analysis/{jid}/candidates/{cid}/preview')
    def candidate_preview(pid: str, jid: str, cid: str, director: bool = False, composition: bool = False, sentence: bool = False):
        from backend.services.local_board import is_removed
        with workspace.lock:
            if is_removed(workspace,pid,jid,cid):
                raise CaptionError('candidate_removed')
            return workspace.candidate_preview(pid, jid, cid, director, composition=composition, sentence=sentence)

    @app.get('/api/projects/{pid}/transcript')
    def transcript(pid: str):
        from fastapi.responses import PlainTextResponse
        from backend.services.local_captions import srt_body
        data = workspace.load(pid)
        if not data['cues']:
            raise CaptionError('not_found')
        return PlainTextResponse(srt_body(data['cues']),
                                 headers={'Content-Disposition': 'attachment; filename="transcript.srt"'})

    @app.get('/api/projects/{pid}/source')
    def source(pid: str):
        path = workspace.path(pid) / 'raw/input.mp4'
        if path.is_symlink():
            raise CaptionError('source_changed')
        return FileResponse(path, media_type='video/mp4')

    @app.post('/api/projects/{pid}/glossary')
    def glossary(pid: str, body: Glossary):
        from backend.services.caption_glossary import suggest
        from backend.services.local_captions import atomic
        with workspace.lock:
            data = workspace.load(pid)
            if data['revision'] != body.revision:
                raise CaptionError('revision_conflict')
            changes = suggest(body.terms, data['cues'])
            atomic(workspace.path(pid) / 'metadata/glossary.json', {'terms': body.terms})
        return {'changes': changes}

    @app.get('/api/projects/{pid}/term-inbox')
    def term_inbox(pid: str):
        path = workspace.path(pid) / 'metadata/ime-term-inbox.json'
        if not path.is_file() or path.is_symlink() or path.stat().st_size>65536:
            return {'terms': []}
        return {'terms': [v for v in json.loads(path.read_text()).get('terms', [])
                          if isinstance(v,str) and re.fullmatch(r'[\u4e00-\u9fff]{4,25}',v)][:300]}

    @app.get('/api/projects/{pid}/glossary')
    def load_glossary(pid: str):
        path = workspace.path(pid) / 'metadata/glossary.json'
        return json.loads(path.read_text()) if path.is_file() and not path.is_symlink() else {'terms': ''}

    @app.post('/api/projects/{pid}/captions')
    def edit_captions(pid: str, body: Edits):
        return workspace.edit_captions(pid, body.revision, body.edits)

    @app.post('/api/projects/{pid}/plan')
    def save_plan(pid: str, body: Plan):
        return workspace.plan(pid, body.revision, body.model_dump(exclude={'revision'}))

    @app.post('/api/projects/{pid}/export')
    def export(pid: str, body: Approval):
        return workspace.start_job(pid, 'render', plan_hash=body.plan_hash, approved=body.approved)

    @app.post('/api/projects/{pid}/transcribe')
    def retry_transcribe(pid: str):
        return workspace.start_job(pid, 'transcribe')

    @app.post('/api/projects/{pid}/jobs/{jid}/cancel')
    def cancel(pid: str, jid: str):
        workspace.cancel(pid, jid)
        return {'status': 'cancelling'}

    @app.get('/api/projects/{pid}/jobs/{jid}/{kind}')
    def download(pid: str, jid: str, kind: str):
        path = workspace.download(pid, jid, kind)
        media = {'video': 'video/mp4', 'subtitles': 'application/x-subrip', 'plan': 'application/json'}[kind]
        return FileResponse(path, media_type=media,
                            filename=None if kind == 'video' else ('captions.srt' if kind == 'subtitles' else 'plan.json'))

    from backend.local_board_api import install_board
    from backend.services.candidate_feedback import mount as mount_feedback
    board=install_board(app,workspace)
    mount_feedback(app,workspace)
    return app


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--data-dir', type=Path, required=True)
    parser.add_argument('--worker-profile', type=Path, required=True)
    parser.add_argument('--port', type=int, default=19784)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error('Invalid local port')
    (args.data_dir / 'tmp').mkdir(parents=True, exist_ok=True)
    tempfile.tempdir = str(args.data_dir / 'tmp')
    from backend.services.local_runner import setup_logging
    workspace = CaptionWorkspace(args.data_dir, worker_profile=args.worker_profile)
    setup_logging(False)
    # This process needs to accept local browser connections, not initiate any.
    def no_outbound(event, _args):
        if event == 'socket.connect':
            raise PermissionError('Caption workspace never initiates network connections')
    import sys
    sys.addaudithook(no_outbound)
    import uvicorn
    uvicorn.run(create_caption_app(workspace, args.port), host='127.0.0.1', port=args.port,
                access_log=False, proxy_headers=False, log_level='warning', timeout_graceful_shutdown=20)


if __name__ == '__main__':
    main()
