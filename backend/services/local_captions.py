"""Small local caption workspace; reuses AutoClip's ASR, timeline and Studio renderer.

No cloud providers, downloads, diagnostics queue or legacy web application are started here.
Persistent media and transcripts belong in an ignored, isolated data directory.
"""
from __future__ import annotations

import errno
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pysrt


class CaptionError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def atomic(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def srt_body(cues: list[dict]) -> str:
    def clock(t):
        return str(pysrt.SubRipTime(milliseconds=round(t * 1000)))
    return '\n'.join(f"{i}\n{clock(c['start'])} --> {clock(c['end'])}\n{c['text']}\n"
                     for i, c in enumerate(cues, 1))


def parse_cues(path: Path, duration: float) -> list[dict]:
    cues = pysrt.open(str(path), encoding='utf-8')
    result, last = [], 0.0
    for n, cue in enumerate(cues):
        a, b = cue.start.ordinal / 1000, cue.end.ordinal / 1000
        if not (0 <= a < b <= duration and a >= last and cue.text.strip()):
            raise CaptionError('invalid_subtitles')
        result.append({'id': f'c{n + 1:05}', 'start': a, 'end': b,
                       'text': cue.text, 'original_text': cue.text})
        last = a
    if not result:
        raise CaptionError('empty_subtitles')
    return result


def caption_track(cues, draft: dict, source_info: dict, fixes=(), *, term_fixes=()) -> dict:
    """One final cut clock; apply accepted spellings to this scene only, never to the source."""
    from backend.services.publish_export import slice_srt, SUBTITLE_STYLES, portrait_subtitle_style
    from backend.services.studio.models import Draft
    from backend.services.final_caption_alignment import cut_spec, offsets
    d = Draft.model_validate(draft)
    wh = source_info['width'], source_info['height']
    if source_info.get('rotation',0) % 180 == 90:
        wh = wh[::-1]
    width, height = (int(x)//2*2 for x in {'portrait': (1080,1920), 'landscape': (1920,1080)}.get(d.aspect, wh))
    # Explicit local-only type profile. Browser, burned subtitles and SRT share
    # the same shorter two-line pages; legacy upstream export styles stay intact.
    ass_style=SUBTITLE_STYLES.get(d.subtitle_style,SUBTITLE_STYLES['clean'])
    ass_style=re.sub(r'Fontsize=([0-9.]+)',lambda m:'Fontsize='+str(round(float(m[1])*.65,2)),ass_style)
    ass_style=re.sub(r'Outline=([0-9.]+)',lambda m:'Outline='+str(round(float(m[1])*.65,2)),ass_style)
    ass_style=re.sub(r'MarginV=[0-9.]+','MarginV=28.8',ass_style)
    if height>width:
        ass_style=portrait_subtitle_style(ass_style)
    line_limit=14 if height>=width else 18
    typography=dict(version=1,line_limit=line_limit,
                    font_fraction=float(re.search(r'Fontsize=([0-9.]+)',ass_style)[1])/288,
                    bottom_fraction=float(re.search(r'MarginV=([0-9.]+)',ass_style)[1])/288,
                    ass_style=ass_style)
    clock = offsets(cut_spec(draft['scenes']))
    corrections = {(n,k):(a,b) for n,k,a,b in fixes}
    overlays = {(n,k):(before,after) for n,k,before,after in term_fixes}
    output, source = [], []
    for i,scene in enumerate(d.scenes):
        start,end = scene.start,scene.end
        entries=[]
        for c in cues:
            if c['end']<=start or c['start']>=end:continue
            a,b = corrections.get((i,c['id']), (c['start'],c['end']))
            text = c['text']
            if (i,c['id']) in overlays:
                before,after = overlays.pop((i,c['id']))
                if text != before:
                    raise CaptionError('revision_conflict')
                text = after
            if d.local_simplified:
                from backend.services.local_emphasis import simplified
                text = simplified(text)
            entries.append({'start_time': str(pysrt.SubRipTime(milliseconds=round(a*1000))),
                            'end_time': str(pysrt.SubRipTime(milliseconds=round(b*1000))), 'text':text})
        pages = pysrt.from_string(slice_srt(entries,start,end,line_limit))
        # Onsets and offsets can overlap in ASR. One explicit block lists both utterances,
        # rather than browser showing the first while libass independently draws both.
        events={}
        cap=min(end-start,(clock[i+1]-clock[i])*scene.tempo)
        for k,cue in enumerate(pages):
            a,b=cue.start.ordinal/1000, min(cue.end.ordinal/1000,cap)
            if a>=b:continue
            events.setdefault(a,[]).append((k,cue.text));events.setdefault(b,[]).append((k,None))
        active={}; last=0.
        for time,changes in sorted(events.items()):
            if active and time>last:
                text='\n'.join(active[k] for k in sorted(active))
                source.append({'scene':i,'start':start+last,'end':start+time,'text':text})
                output.append({'scene':i,'start':clock[i]+last/scene.tempo,
                               'end':min(clock[i+1],clock[i]+time/scene.tempo),'text':text})
            for k,v in changes:
                if v is None: active.pop(k,None)
                else: active[k]=v
            last=time
    if overlays:
        raise CaptionError('revision_conflict')
    return {'source':source,'output':output,'duration':clock[-1],'scene_offsets':clock,
            'enabled':d.subtitles,'width':width,'height':height,'typography':typography}


class CaptionWorkspace:
    def __init__(self, root: Path, *, worker_profile: Path | None = None):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        from backend.services.local_runner import configure_environment
        configure_environment(self.root)
        atomic(self.root / 'privacy.json', {'analytics': False, 'crash_reports': False})
        atomic(self.root / 'diagnostics/consent.json', {'diagnostics': False, 'media': False,
               'full_original': False, 'epoch': 1, 'notice_seen': True})
        self.projects = self.root / 'projects'
        self.projects.mkdir(exist_ok=True)
        self.profile = worker_profile
        self.lock = threading.RLock()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='local-captions')
        self.active = None
        self.closing = False
        for path in self.projects.glob('*/caption-project.json'):
            if path.parent.is_symlink():
                continue
            data = json.loads(path.read_text())
            for job in data.get('jobs', []):
                if job['status'] in ('queued', 'running'):
                    job.update(status='failed', error='interrupted')
                    suffix = 'ai-ready' if job['kind'] in ('analyze','feedback') else 'ready'
                    ready = path.parent / 'metadata' / ('job-' + job['id']) / ('dispatch.' + suffix)
                    if ready.exists():
                        ready.rename(ready.with_suffix('.interrupted'))
            atomic(path, data)

    def path(self, pid: str) -> Path:
        if not re.fullmatch(r'[a-f0-9]{32}', pid):
            raise CaptionError('not_found')
        path = self.projects / pid
        if not path.is_dir() or path.is_symlink():
            raise CaptionError('not_found')
        return path

    def load(self, pid):
        return json.loads((self.path(pid) / 'caption-project.json').read_text())

    def put(self, data):
        atomic(self.path(data['id']) / 'caption-project.json', data)

    def listing(self):
        return [{'id': p.parent.name, 'name': d['name'], 'status': d['status']}
                for p in sorted(self.projects.glob('*/caption-project.json')) if not p.parent.is_symlink()
                for d in [json.loads(p.read_text())]]

    def idle(self):
        if self.closing or self.active is not None:
            raise CaptionError('busy')

    def space(self, needed):
        if shutil.disk_usage(self.root).free < needed + 256 * 1024 * 1024:
            raise CaptionError('disk_full')

    def import_stream(self, stream, name: str, *, subtitles: Path | None = None,
                      expected_sha: str | None = None, pending=None):
        # Only Board.ingest supplies this private envelope. Validate and copy away
        # from the live project directory; already-running analysis is not blocked.
        from contextlib import nullcontext
        from backend.services.publish_export import _probe
        from backend.services.studio.audio import has_audio
        from backend.utils.ffmpeg_utils import get_ffprobe_path
        if pending is not None:
            if (subtitles is not None or expected_sha is not None or not isinstance(pending,dict)
                    or not re.fullmatch(r'[0-9a-f]{32}',str(pending.get('pid','')))):
                raise CaptionError('invalid_request')
        with self.lock if pending is None else nullcontext():
            if pending is None:self.idle()
            if Path(name).suffix.lower() != '.mp4':
                raise CaptionError('unsupported_format')
            pid = uuid.uuid4().hex if pending is None else pending['pid']
            path = self.projects / pid if pending is None else self.root / ('.board-upload-'+uuid.uuid4().hex)
            (path / 'raw').mkdir(parents=True)
            video = path / 'raw/input.mp4'
            try:
                size = 0
                with video.open('xb') as output:
                    while block := stream.read(2 * 1024 * 1024):
                        size += len(block)
                        if size > 8 * 1024**3:
                            raise CaptionError('file_too_large')
                        self.space(len(block))
                        output.write(block)
                sha = digest(video)
                if expected_sha and sha != expected_sha:
                    raise CaptionError('source_changed')
                info = _probe(video)
                if not (isinstance(info.get('duration'),(int,float)) and math.isfinite(info['duration']) and info['duration'] > 0
                        and info.get('width', 0) > 0 and info.get('height', 0) > 0):
                    raise CaptionError('invalid_media')
                if not has_audio(video):
                    raise CaptionError('no_audio')
                result = subprocess.run([get_ffprobe_path(), '-v', 'error', '-show_entries',
                                         'stream=codec_type,codec_name', '-of', 'json', str(video)],
                                        capture_output=True, check=True, timeout=30)
                codecs = json.loads(result.stdout)['streams']
                if any(s['codec_name'] != ('h264' if s['codec_type'] == 'video' else 'aac')
                       for s in codecs if s['codec_type'] in ('audio', 'video')):
                    raise CaptionError('unsupported_format')
                from backend.services.studio.models import Draft, Scene
                draft = Draft(id='captions', title='AutoClip', subtitles=True, original_audio=True,
                              language='source', aspect='original', layout='fit',
                              scenes=[Scene(id='s1', start=0, end=min(info['duration'], 30))]).model_dump()
                data = {'id': pid, 'name': Path(name).name[:160], 'status': 'imported', 'info': info,
                        'source_sha256': sha, 'revision': 1, 'cues': [], 'draft': draft,
                        'plan_hash': None, 'jobs': []}
                if pending is not None:
                    if not 18<=info['duration']<=3*3600:raise CaptionError('analysis_range')
                    data['board']={k:v for k,v in pending.items() if k!='pid'}
                    atomic(path/'caption-project.json',data)
                    with self.lock:
                        if self.closing:raise CaptionError('busy')
                        if (self.projects/pid).exists():raise CaptionError('revision_conflict')
                        path.rename(self.projects/pid)
                    return data
                self.put(data)
                if subtitles is not None:
                    self.finish_transcript(data, subtitles)
                else:
                    self.start_job(pid, 'transcribe')
                return self.load(pid)
            except subprocess.SubprocessError:
                shutil.rmtree(path, ignore_errors=True)
                raise CaptionError('invalid_media') from None
            except BaseException:
                shutil.rmtree(path, ignore_errors=True)
                raise

    def finish_transcript(self, data, source):
        cues = parse_cues(source, data['info']['duration'])
        path = self.path(data['id'])
        original = path / 'raw/asr-original.srt'
        if not original.exists():
            shutil.copyfile(source, original)
        data.update(cues=cues, status='ready', word_timing='not_claimed', original_srt_sha256=digest(original))
        # The initial suggestion must not mechanically end halfway through a sentence.
        complete = [c['end'] for c in cues if c['end'] <= 30]
        data['draft']['scenes'] = [{'id': 's1', 'label': 'AutoClip', 'start': 0,
                                    'end': max(complete) if complete else cues[0]['end']}]
        self.save_captions(data)
        self.put(data)

    def save_captions(self, data):
        path = self.path(data['id'])
        atomic(path / f"metadata/transcript-{data['revision']:06}.json", {
            'revision': data['revision'], 'cues': data['cues'], 'time_basis': 'original_sentence_timestamps'})
        target = path / 'raw/input.srt'
        tmp = target.with_suffix('.srt.tmp')
        tmp.write_text(srt_body(data['cues']), encoding='utf-8')
        os.replace(tmp, target)
        data['subtitle_sha256'] = digest(target)
        data.pop('caption_timing',None)
        data.pop('caption_terms',None)
        data['plan_hash'] = None

    def edit_captions(self, pid, revision, edits):
        with self.lock:
            self.idle()
            data = self.load(pid)
            if data['revision'] != revision or data['status'] != 'ready':
                raise CaptionError('revision_conflict')
            found = {c['id']: c for c in data['cues']}
            for edit in edits:
                if set(edit) != {'id', 'text'}:
                    raise CaptionError('invalid_subtitles')
                text = edit['text'].strip()
                if edit['id'] not in found or not text or len(text) > 2000 or '\x00' in text or '\n\n' in text or '\r' in text:
                    raise CaptionError('invalid_subtitles')
                found[edit['id']]['text'] = text
            data['revision'] += 1
            self.save_captions(data)
            self.put(data)
            return data

    def plan(self, pid, revision, draft):
        from backend.services.studio.models import Draft
        from backend.services.studio.intelligence import validate_scenes
        with self.lock:
            self.idle()
            data = self.load(pid)
            if data['revision'] != revision or data['status'] != 'ready':
                raise CaptionError('revision_conflict')
            # This entry never translates, generates narration/frames, or activates templates.
            draft = dict(draft)
            timing_token = draft.pop('timing_review',None)
            term_token = draft.pop('term_review',None)
            d = Draft(id='captions', title='AutoClip', hook='', language='source', layout='fit',
                      original_audio=True, **draft)
            validate_scenes(d.scenes, data['info']['duration'])
            saved_timing = {}
            if timing_token is not None:
                from backend.services.final_caption_alignment import TOKEN,load_review
                token = TOKEN.fullmatch(timing_token) if isinstance(timing_token,str) else None
                if not token:
                    raise CaptionError('revision_conflict')
                jid,cid = token.groups()
                matched,_ = self._analysis_result(data,jid)
                if not matched:
                    from backend.services.candidate_feedback import token_owner
                    matched=token_owner(self,data,jid,cid,d.model_dump()['scenes'],timing_token,'clock')
                review = load_review(self.path(pid)/'metadata'/('job-'+jid),data,jid,cid,d.model_dump()['scenes']) if matched else None
                if not review or review['token']!=timing_token:
                    raise CaptionError('revision_conflict')
                saved_timing = {'token':timing_token,'fixes':review['fixes']}
            data['caption_timing'] = saved_timing
            data['draft'] = d.model_dump()
            if term_token is None:
                data.pop('caption_terms',None)
            else:
                data['caption_terms'] = self._term_snapshot(data, term_token)
            data['revision'] += 1
            data['plan_hash'] = self._plan_digest(data)
            self.put(data)
            return data

    @staticmethod
    def _plan_digest(data):
        payload = {k:data[k] for k in ('source_sha256','subtitle_sha256','revision','draft','caption_timing')}
        if 'caption_terms' in data:
            payload['caption_terms'] = data['caption_terms']
        return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False,
                                         separators=(',', ':')).encode()).hexdigest()

    def _term_snapshot(self, data, value):
        from backend.services.final_caption_alignment import TOKEN
        from backend.services.caption_term_review import load_review
        token = TOKEN.fullmatch(value) if isinstance(value,str) else None
        if token:
            jid,cid = token.groups()
            matched,_ = self._analysis_result(data,jid)
            if not matched:
                from backend.services.candidate_feedback import token_owner
                matched=token_owner(self,data,jid,cid,data['draft']['scenes'],value,'words')
            if matched:
                folder = self.path(data['id'])/'metadata'/('job-'+jid)
                review = load_review(folder,data,jid,cid,data['draft']['scenes'])
                if review and review['status']=='checked' and review['fixes'] and review['token']==value:
                    return {'token':value,'fixes':review['fixes']}
        raise CaptionError('revision_conflict')

    @staticmethod
    def saved_track(data):
        return caption_track(data['cues'],data['draft'],data['info'],data.get('caption_timing',{}).get('fixes',[]),
                             term_fixes=data.get('caption_terms',{}).get('fixes',[]))

    def start_job(self, pid, kind, *, plan_hash=None, approved=False, scope=None, proof_model='small'):
        with self.lock:
            self.idle()
            return self._enqueue(self.load(pid), kind, integrated=kind=='transcribe', plan_hash=plan_hash, approved=approved, scope=scope,proof_model=proof_model)

    def term_context(self,pid,revision,items,model):
        from backend.services.term_context_task import validate
        with self.lock:
            self.idle();data=self.load(pid)
            clean,_,_=validate(data,revision,items,model)
            if model=='large-v3':
                from backend.services.local_hearing_model import verify_large_v3
                verify_large_v3()
            return self._enqueue(data,'term_context',term_request={'revision':revision,'items':clean,'model':model})

    def one_click(self, pid, *, brief=''):
        """Prepare selectable previews, never a saved draft, approval or render."""
        from backend.services.editorial_request import make_request
        request = make_request(brief)
        with self.lock:
            if self.closing:
                raise CaptionError('busy')
            data = self.load(pid)
            if self.active is not None and self.active['pid'] == pid:
                job = next(j for j in data['jobs'] if j['id'] == self.active['job'])
                if job['status'] in ('queued', 'running') and not self.active['cancel'].is_set():
                    if job.get('one_click') is True:
                        if job.get('pipeline')!='integrated_v3_1' or job.get('hearing_model')!='large-v3' or job.get('editing_request') != request or job.get('hearing_policy') != 'opening_claim_v1':
                            # In-flight work is immutable. Never acknowledge an old brief as this one.
                            raise CaptionError('busy')
                        return job
                    if job['kind'] == 'transcribe' and not data['cues'] and job.get('pipeline')=='integrated_v3_1' and job.get('hearing_model')=='large-v3':
                        # The worker needs no new inputs. _run reloads this unconditional
                        # follow-on intent when it accepts the completed transcription.
                        job.update(one_click=True, editing_request=request, hearing_policy='opening_claim_v1')
                        self.put(data)
                        return job
            self.idle()
            return self._enqueue(data, 'analyze' if data['cues'] else 'transcribe', one_click=True, integrated=True,
                                 editing_request=request)

    def rehear(self, pid, jid, *, model_name='small'):
        from backend.services.editorial_rehear import failed_field
        with self.lock:
            self.idle()
            data = self.load(pid)
            if model_name not in ('small','large-v3'):raise CaptionError('model_unavailable')
            if model_name=='large-v3':
                from backend.services.local_hearing_model import verify_large_v3
                verify_large_v3()
            field = failed_field(self.path(pid), data, jid)
            return self._enqueue(data, 'analyze', one_click=True, scope=field['scope'],
                                 editing_request=field['editing_request'], rehear_from=jid, hearing_model=model_name)

    def polish_latest(self, pid):
        with self.lock:
            self.idle()
            data = self.load(pid)
            job, report = self._analysis_result(data, None)
            if not job or report.get('analysis_version') != 'editorial_v2' or not report.get('reading', {}).get('coverage', {}).get('complete'):
                raise CaptionError('revision_conflict')
            initial = [c for c in report['chapters'] if self._preview_draft(data, report, c) is not None]
            if not initial or report.get('polish_version') not in (None, 'polish_1'):
                raise CaptionError('revision_conflict')
            return self._enqueue(data, 'analyze', one_click=True, scope=report['scope'],
                                 polish_input=dict(report, chapters=initial), editing_request=report.get('editing_request'))

    def _enqueue(self, data, kind, *, plan_hash=None, approved=False, scope=None,
                 one_click=False, previous=None, polish_input=None, editing_request=None, rehear_from=None, hearing_model='small', proof_model='small', term_request=None,integrated=False,feedback_request=None,feedback_seed=None):
        """Queue with self.lock held. A continuation and its link are persisted together."""
        self.idle()
        pid = data['id']
        if kind == 'render' and (not approved or not plan_hash or plan_hash != data.get('plan_hash')):
            raise CaptionError('approval_required')
        if kind == 'render' and data['status'] != 'ready':
            raise CaptionError('invalid_subtitles')
        if kind == 'transcribe' and data['cues']:
            raise CaptionError('revision_conflict')
        if kind == 'analyze':
            if data['status'] != 'ready' or not data['cues']:
                raise CaptionError('analysis_no_cues')
            duration = data['info']['duration']
            start, end = scope if scope is not None else (None, None)
            a, b = 0 if start is None else start, duration if end is None else end
            if not 0 <= a < b <= duration or not 18 <= b-a <= 3*3600:
                raise CaptionError('analysis_range')
            scope = (a, b)
        if kind == 'proofread' and (not data['cues'] or data['status'] != 'ready'):
            raise CaptionError('analysis_no_cues')
        if proof_model!='small':
            if kind!='proofread' or proof_model!='large-v3':raise CaptionError('model_unavailable')
            from backend.services.local_hearing_model import verify_large_v3
            # Explicit action only. Missing or wrong bundle stops before a job can enter the queue.
            verify_large_v3()
        if kind=='feedback' and not (feedback_seed and feedback_request):raise CaptionError('invalid_job')
        if kind=='term_context' and not term_request:raise CaptionError('invalid_job')
        if kind not in ('render', 'transcribe', 'analyze','proofread','term_context','feedback'):
            raise CaptionError('invalid_job')
        if kind=='render' and 'caption_terms' in data:
            snapshot = data['caption_terms']
            if (self._plan_digest(data)!=plan_hash or
                    self._term_snapshot(data,snapshot.get('token'))!=snapshot):
                raise CaptionError('revision_conflict')
        track = self.saved_track(data) if kind=='render' else None
        self.space(max(256 * 1024**2, int(track['duration'] * 8 * 1024**2)) if track else 512 * 1024**2)
        job = {'id': uuid.uuid4().hex, 'kind': kind, 'status': 'queued', 'created': time.time()}
        if kind=='feedback':job['feedback']=feedback_request
        if integrated:
            from backend.services.integrated_v3 import PIPELINE,MODEL,vocabulary_key
            if kind not in ('transcribe','analyze') or rehear_from or polish_input:raise CaptionError('invalid_job')
            job.update(pipeline=PIPELINE,hearing_model=MODEL,workflow_lexicon=vocabulary_key(self.path(pid)))
        if term_request is not None:job['term_request']=term_request
        if kind=='proofread' and proof_model!='small':job['proof_model']=proof_model
        if one_click:
            job['one_click'] = True
            if rehear_from is not None:
                job['rehear_from'] = rehear_from
                job['hearing_model'] = hearing_model
            if editing_request is not None and polish_input is None:
                job['hearing_policy'] = 'opening_claim_v1'
            if editing_request is not None:
                from backend.services.editorial_request import checked_request
                job['editing_request'] = checked_request(editing_request)
        path = self.path(pid) / 'metadata' / ('job-' + job['id'])
        path.mkdir(parents=True)
        try:
            atomic(path / 'task.json', {'project': data, 'job': job, 'track': track, 'scope': scope, 'polish_input': polish_input, **({'feedback_seed':feedback_seed} if kind=='feedback' else {})})
            data['jobs'].append(job)
            # The first one-click and its durable queue claim share the same atomic write.
            if integrated and one_click and data.get('board',{}).get('state')=='waiting':
                data['board'].update(state='dispatched',job_id=job['id'])
            if previous is not None:
                previous['one_click_next'] = job['id']
            self.put(data)
        except Exception:
            if data['jobs'] and data['jobs'][-1] is job:
                data['jobs'].pop()
            if previous is not None:
                previous.pop('one_click_next', None)
            shutil.rmtree(path, ignore_errors=True)
            raise
        active = {'pid': pid, 'job': job['id'], 'process': None, 'cancel': threading.Event()}
        self.active = active
        try:
            self.pool.submit(self._run, active, path)
        except BaseException:
            self.active = None
            job.update(status='failed', error='interrupted')
            self.put(data)
            raise
        return job

    def _continue_one_click(self, data, job):
        # _run still holds self.lock; nothing can insert other work or edit this
        # project's just-transcribed cues between transcription and analysis.
        self.active = None
        try:
            self._enqueue(data, 'analyze', one_click=True, previous=job, integrated=job.get('pipeline')=='integrated_v3_1',
                          editing_request=job.get('editing_request'))
        except (CaptionError, OSError, RuntimeError) as error:
            if isinstance(error, CaptionError):
                code = error.code
            elif isinstance(error, OSError):
                code = 'disk_full' if error.errno == errno.ENOSPC else 'io_failed'
            else:
                code = 'interrupted'
            # A scheduling failure is not a transcription failure. Keep the cues.
            job['one_click_error'] = code
            self.put(data)

    def _run(self, active, path):
        pid, jid, proc = active['pid'], active['job'], None
        try:
            with self.lock:
                data = self.load(pid)
                job = next(j for j in data['jobs'] if j['id'] == jid)
                job['status'] = 'running'
                self.put(data)
                if active['cancel'].is_set():
                    raise CaptionError('cancelled')
                cmd = [sys.executable, '-B', '-m', 'backend.local_captions_worker', str(path / 'task.json'), str(os.getpid())]
                if self.profile:
                    # macOS refuses sandbox_apply from an already sandboxed parent.
                    # A separately launched deny-network broker consumes this local file queue.
                    (path / ('dispatch.ai-ready' if job['kind'] in ('analyze','feedback') else 'dispatch.ready')).touch(exist_ok=False)
                else:
                    with (path / 'worker.stdout').open('wb') as out, (path / 'worker.stderr').open('wb') as err:
                        proc = subprocess.Popen(cmd, stdout=out, stderr=err, start_new_session=True)
                        active['process'] = proc
            if self.profile:
                deadline = time.monotonic() + 4 * 3600
                claim_deadline = time.monotonic() + 25
                while not (path / 'result.json').exists():
                    if active['cancel'].is_set():
                        (path / 'cancel').touch()
                    if (time.monotonic() > claim_deadline and not (path / 'dispatch.claimed').exists()) or time.monotonic() > deadline:
                        (path / 'cancel').touch()
                        raise CaptionError('worker_unavailable')
                    time.sleep(.1)
                code = 0
            else:
                code = proc.wait(timeout=4 * 3600)
            with self.lock:
                data = self.load(pid)
                job = next(j for j in data['jobs'] if j['id'] == jid)
                result = json.loads((path / 'result.json').read_text()) if (path / 'result.json').exists() else {}
                if active['cancel'].is_set():
                    raise CaptionError('cancelled')
                if code or result.get('status') != 'completed':
                    raise CaptionError(result.get('error', 'worker_failed'))
                if job['kind'] == 'transcribe':
                    if job.get('pipeline')=='integrated_v3_1':
                        grid=result.get('grid_checksum')
                        if not isinstance(grid,str) or not re.fullmatch(r'[a-f0-9]{64}',grid):raise CaptionError('revision_conflict')
                        job['grid_checksum']=grid
                    self.finish_transcript(data, self.path(pid) / 'raw/input.srt')
                    if job.get('pipeline')=='integrated_v3_1':
                        job['subtitle_sha256']=data['subtitle_sha256']
                        data['transcript_model']={'name':'large-v3','source_job':jid,'original_subtitle':data['original_srt_sha256']}
                if job['kind']=='feedback':
                    seal=result.get('feedback_checksum')
                    if not isinstance(seal,str) or not re.fullmatch('[0-9a-f]{64}',seal):raise CaptionError('revision_conflict')
                    job['feedback_checksum']=seal
                if job['kind']=='term_context':
                    chk=result.get('term_checksum')
                    if not isinstance(chk,str) or not re.fullmatch('[a-f0-9]{64}',chk):raise CaptionError('revision_conflict')
                    job['term_checksum']=chk
                if job['kind'] in ('analyze','proofread','term_context'):
                    job['subtitle_sha256'] = data['subtitle_sha256']
                if job['kind']=='proofread' and job.get('proof_model','small')=='large-v3':
                    checksum=result.get('proof_checksum')
                    if not isinstance(checksum,str) or not re.fullmatch(r'[a-f0-9]{64}',checksum):
                        raise CaptionError('revision_conflict')
                    job['proof_checksum']=checksum
                if 'source_proof_checksum' in result:
                    checksum=result['source_proof_checksum']
                    if (job['kind']!='analyze' or job.get('one_click') is not True or job.get('rehear_from')
                        or job.get('hearing_policy')!='opening_claim_v1' or not isinstance(checksum,str) or not re.fullmatch(r'[a-f0-9]{64}',checksum)):
                        raise CaptionError('revision_conflict')
                    job['source_proof_checksum']=checksum
                job.update(status='completed', seconds=result['seconds'])
                if job['kind'] == 'transcribe' and job.get('one_click'):
                    self._continue_one_click(data, job)
                else:
                    self.put(data)
        except BaseException as error:
            if proc is not None and proc.poll() is None:
                self._kill(proc)
            with self.lock:
                data = self.load(pid)
                job = next(j for j in data['jobs'] if j['id'] == jid)
                job.update(status='cancelled' if active['cancel'].is_set() else 'failed',
                           error=error.code if isinstance(error, CaptionError) else 'worker_failed')
                (self.path(pid) / 'output/studio' / (jid + '.mp4')).unlink(missing_ok=True)
                self.put(data)
        finally:
            with self.lock:
                if self.active is active:
                    self.active = None

    @staticmethod
    def _kill(proc):
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=5)
            except ProcessLookupError:
                pass

    def cancel(self, pid, jid):
        with self.lock:
            a = self.active
            if not a or a['pid'] != pid:
                raise CaptionError('not_running')
            if a['job'] != jid:
                # A click made just before the ASR → analysis handoff applies
                # only to the exact continuation, never to another attempt.
                jobs = self.load(pid)['jobs']
                if not any(j['id'] == jid and j.get('one_click_next') == a['job'] for j in jobs):
                    raise CaptionError('not_running')
            a['cancel'].set()
            (self.path(pid) / 'metadata' / ('job-' + a['job']) / 'cancel').touch()
            proc = a['process']
        if proc:
            self._kill(proc)

    def close(self):
        with self.lock:
            self.closing = True
            a = self.active
            if a:
                self.cancel(a['pid'], a['job'])
        self.pool.shutdown(wait=True, cancel_futures=False)

    def analysis(self, pid, jid=None):
        with self.lock:
            data = self.load(pid)
            match, report = self._analysis_result(data, jid)
            if match and (match.get('one_click') or report.get('analysis_version') == 'editorial_v2'):
                choices = [c for c in report.get('chapters', []) if self._preview_draft(data, report, c) is not None]
                if report.get('analysis_version') == 'editorial_v1':
                    choices.sort(key=lambda c: (c['id'] == report.get('recommended'),
                                                c.get('appeal') if type(c.get('appeal')) is int else 0), reverse=True)
                pick = self.primary_pick(data, report, choices)
                report['primary_pick'] = pick
                if not pick and report.get('hearing_summary',{}).get('qualified') == 0 and report.get('hearing_policy'):
                    from backend.services.editorial_rehear import failed_field
                    try:
                        failed_field(self.path(pid),data,match['id'])
                        report['can_rehear'] = True
                    except CaptionError:
                        report['can_rehear'] = False
                if report.get('polish_version') == 'polish_2':
                    report['recommended'] = pick['chapter_id'] if pick else None
                    if pick:
                        choices.sort(key=lambda c: c['id'] != pick['chapter_id'])
                report['previewable'] = [c['id'] for c in choices]
                folder=self.path(pid)/'metadata'/('job-'+match['id'])
                if pick and choices:
                    from backend.services.postcut_framing import apply_framing
                    chapter = choices[0]
                    base = self._preview_draft(data, report, chapter)
                    configured = apply_framing(folder, data, match['id'], chapter, base)
                    if any(s.get('punch', 1) > 1 or s.get('framing_windows') for s in configured['scenes']):
                        pick['camera'] = 'postcut_context'
                report['director_ready']=[] if report.get('polish_version') == 'polish_2' else [c['id'] for c in choices if
                                          (folder/('director-'+c['id']+'.json')).is_file()]
            return report

    @classmethod
    def primary_pick(cls, data, report, choices=None):
        """Select a validated final edit; fall back to the full-transcript ranking, not face visibility."""
        if (report.get('analysis_version') != 'editorial_v2' or report.get('polish_version') != 'polish_2'
                or not isinstance(report.get('scope'), (tuple,list))
                or list(report['scope']) != [0, data['info']['duration']]):
            return None
        if choices is None:
            choices = [c for c in report['chapters'] if cls._preview_draft(data, report, c) is not None]
        from backend.services.editorial_finalists import live_order
        if 'hearing_policy' in report:
            from backend.services.editorial_preselection import verified_pick
            return verified_pick(data, report, choices)
        if 'editing_request' in report:
            request = report['editing_request']
            if (not isinstance(request, dict) or type(request.get('version')) is not int
                    or request['version'] != 1 or not isinstance(request.get('text'), str)):
                return None
            from backend.services.editorial_openings import valid_opening
            eligible = [c for c in choices if valid_opening(c, request)]
            if not eligible:
                return None
            ordered, comparison = live_order(report.get('final_review'), eligible, editing_request=request)
            return {'final_comparison': comparison, 'chapter_id': ordered[0]['id'],
                    'basis': 'whole_transcript_editor_v2', 'camera': 'source_frame',
                    'eligible_edits': len(eligible), 'eligible_hooks': sum(c['mode'] == 'hook_first' for c in eligible),
                    'compared': len(report['chapters'])}
        moved = [c for c in choices if c['mode'] == 'hook_first']
        if not moved:
            return None
        moved, final_comparison = live_order(report.get('final_review'), moved)
        return {'final_comparison': final_comparison, 'chapter_id': moved[0]['id'],
                'basis': 'whole_transcript_hook_v1', 'camera': 'source_frame',
                'eligible_hooks': len(moved), 'compared': len(report['chapters'])}

    def _analysis_result(self, data, jid):
        match = next((j for j in reversed(data['jobs']) if j['kind'] == 'analyze'
                      and j['status'] == 'completed' and (jid is None or j['id'] == jid)
                      and j.get('subtitle_sha256') and j['subtitle_sha256'] == data.get('subtitle_sha256')), None)
        if not match:
            return None, None
        path = self.path(data['id']) / 'metadata' / ('job-' + match['id']) / 'chapters.json'
        if path.is_symlink() or path.parent.is_symlink() or path.parent.parent.is_symlink():
            return None, None
        try:
            report = json.loads(path.read_text())
        except (FileNotFoundError, ValueError):
            return None, None
        if (not isinstance(report, dict) or not isinstance(report.get('chapters'), list)
                or report.get('editing_request') != match.get('editing_request')
                or report.get('hearing_policy') != match.get('hearing_policy')
                or report.get('pipeline')!=match.get('pipeline')
                or report.get('hearing_model','small') != match.get('hearing_model','small')):
            # Never serve an older or different brief's report as this job's recommendation.
            # Historical jobs without the field still read their original reports.
            return None, None
        return match, {**report, 'job_id': match['id']}

    @staticmethod
    def _preview_draft(data, report, chapter):
        from backend.services.editorial_recut import CHECK_KEYS
        from backend.services.editorial_selection import EVIDENCE
        from backend.services.local_reassembly import _span
        from backend.services.studio.models import Draft
        from backend.services.studio.intelligence import validate_scenes

        version = report.get('analysis_version')
        if (version not in ('editorial_v1', 'editorial_v2') or not isinstance(chapter, dict)
                or not isinstance(chapter.get('id'), str)
                or chapter.get('editorial_review') != 'passed'):
            return None
        if report.get('polish_version') and chapter.get('second_pass', {}).get('passed') is not True:
            return None
        moved = chapter.get('mode') == 'hook_first'
        if not moved and (version != 'editorial_v2' or chapter.get('mode') != 'source_order'):
            return None
        editorial = chapter.get('editorial_checks')
        checks = editorial.get('checks') if isinstance(editorial, dict) else None
        if (not isinstance(checks, dict)
                or editorial.get('outcome') != ('hook_accepted' if moved else 'body_accepted')
                or set(checks) != set(CHECK_KEYS) or not all(value is True for value in checks.values())):
            return None
        try:
            if version == 'editorial_v2':
                coverage = report['reading']['coverage']
                lo, hi = report['scope']
                actual_count = sum(lo <= cue['start'] and cue['end'] <= hi for cue in data['cues'])
                if (coverage['complete'] is not True or editorial.get('clean_body_confirmed') is not True
                        or not 0 <= lo < hi <= data['info']['duration']
                        or not 0 < actual_count == coverage['selected_cues'] == coverage['read_cues'] == coverage['screened_cues']
                        or not 0 < coverage['segments_total'] == coverage['segments_read'] == coverage['segments_screened']):
                    return None
            pieces = chapter['scenes']
            strict = report.get('polish_version') == 'polish_2'
            if strict:
                from backend.services.editorial_polish import VERSION, reviewed_order_hash
                second = chapter['second_pass']
                if (second.get('version') != VERSION or second.get('clean_body') is not True
                        or second.get('edit_hash') != reviewed_order_hash(pieces)):
                    return None
            roles = [s['role'] for s in pieces]
            first_body = next((i for i, role in enumerate(roles) if role != 'hook'), 0)
            if (bool(first_body) != moved or roles[-1] != 'close'
                    or any(role not in ('body', 'close') for role in roles[first_body:])):
                return None
            scenes = [{'id': s['id'], 'start': s['start'], 'end': s['end'],
                       **{k:s[k] for k in ('punch','focus_x','focus_y','emphasis') if not strict and k in s},
                       'label': 'smart-' + ('body' if s['role'] == 'close' and i < len(pieces) - 1 else s['role'])}
                      for i, s in enumerate(pieces)]
            d = Draft(id='captions', title='AutoClip', scenes=scenes, subtitles=True,
                      local_simplified=sys.platform == 'darwin', aspect=data['draft']['aspect'], subtitle_style=data['draft']['subtitle_style'])
            duration = data['info']['duration']
            validate_scenes(d.scenes, duration)
            timeline = sorted(d.scenes, key=lambda s: s.start)
            if ((moved and (d.scenes[0].start <= d.scenes[first_body].start
                            or d.scenes[first_body - 1].start >= d.scenes[-1].start))
                    or any(a.start >= b.start for i, (a, b) in enumerate(zip(d.scenes, d.scenes[1:]), 1)
                           if i != first_body)
                    or any(s.end > duration for s in timeline)
                    or len({s.id for s in timeline}) != len(timeline)):
                return None
            for a, b in zip(timeline, timeline[1:]):
                # Workers preserve up to 80/100 ms of padding on either side.
                # That padding may meet in a short source-cue gap, not in speech.
                if a.end > b.start and (a.end - b.start > .180001 or any(
                        c['start'] < a.end and c['end'] > b.start for c in data['cues'])):
                    return None
            if version == 'editorial_v2':
                evidence = chapter['selection']['evidence']
                if set(evidence) != set(EVIDENCE):
                    return None
                subtitle = data['cues']
                ids = {c['id']: i for i, c in enumerate(subtitle)}
                spans = {key: _span([v['first'], v['last']], ids) for key, v in evidence.items()}
                claim, support, closing = (spans[k] for k in EVIDENCE)
                if (not (claim[1] < support[0] or support[1] < claim[0])
                        or closing[0] <= max(claim[1], support[1])):
                    return None
                for key, item in evidence.items():
                    start, end = spans[key]
                    cited = subtitle[start:end+1]
                    if (item['start'] != cited[0]['start'] or item['end'] != cited[-1]['end']
                            or item['quote'] != ' '.join(c['text'] for c in cited)
                            or any(not any(s.start <= c['start'] + .000001 and s.end >= c['end'] - .000001
                                           for s in timeline) for c in cited)):
                        return None
        except (IndexError, KeyError, TypeError, ValueError):
            return None
        return d.model_dump()

    def candidate_preview(self, pid, jid, cid, director=False, *, composition=False, sentence=False):
        with self.lock:
            data = self.load(pid)
            _, report = self._analysis_result(data, jid)
            if report is not None:
                chapter = next((c for c in report['chapters'] if isinstance(c, dict) and c.get('id') == cid), None)
                draft = self._preview_draft(data, report, chapter)
                if draft is not None:
                    from backend.services.local_emphasis import apply_emphasis
                    sidecar = self.path(pid) / 'metadata' / ('job-'+jid) / ('emphasis-'+chapter['id']+'.json')
                    strict = report.get('polish_version') == 'polish_2'
                    camera_review = False
                    if strict:
                        if director:
                            raise CaptionError('not_found')
                        from backend.services.primary_relisten import safe_notes
                        notes = safe_notes(sidecar.parent, data, jid, cid, chapter=chapter)
                        from backend.services.postcut_framing import apply_framing
                        configured = apply_framing(sidecar.parent, data, jid, chapter, draft)
                        camera_review = configured is not draft  # Only an exact, validated receipt yields a new draft.
                        draft = configured
                    else:
                        draft = apply_emphasis(sidecar, data, jid, chapter, draft)
                        notes = []
                    if director:
                        from backend.services.local_director import read_variant
                        try:
                            draft,notes=read_variant(sidecar.with_name('director-'+chapter['id']+'.json'),data,jid,chapter,draft)
                        except (KeyError, ValueError, TypeError, OSError):
                            raise CaptionError('not_found') from None
                    from backend.services.final_caption_alignment import load_review
                    aligned = load_review(sidecar.parent,data,jid,cid,draft['scenes']) if strict else None
                    audit = {'complete': bool(aligned), 'checked': aligned['checked'] if aligned else 0,
                             'aligned': len(aligned['fixes']) if aligned else 0}
                    terms, term_fixes, term_audit = None, [], None
                    if strict:
                        from backend.services.caption_term_review import load_review as load_terms
                        terms = load_terms(sidecar.parent,data,jid,cid,draft['scenes'])
                        if terms and terms['status']=='checked':
                            term_fixes = terms['fixes']
                        rows = {v['id']:v for v in data['cues']}
                        term_audit = {'status':terms['status'] if terms else 'not_checked',
                                      'checked':terms['checked'] if terms else 0,'changed':len(term_fixes),
                                      'sample':[{'start':rows[k]['start'],'end':rows[k]['end'],
                                                 'before':before,'after':after} for _,k,before,after in term_fixes[:8]]}
                    comparison = {}
                    if sentence:
                        if director or composition or not strict or not aligned:
                            raise CaptionError('not_found')
                        from backend.services.sentence_composition import load_sentence_proof
                        proof = load_sentence_proof(sidecar.parent, data, jid, chapter, draft)
                        if not proof or proof.get('whole_sentence') is not True:
                            raise CaptionError('not_found')
                        comparison = {'composition': proof}
                    elif composition:
                        from backend.services.composition_proof import load_proof
                        proof = load_proof(sidecar.parent, data, jid, chapter, draft) if strict and camera_review and not director else None
                        if not proof:
                            raise CaptionError('not_found')
                        comparison = {'composition': proof}
                    from backend.services.editorial_preselection import verified as selection_verified
                    status = ('unverified' if report.get('hearing_policy') and
                              not selection_verified(chapter,data,report.get('editing_request')) else 'verified')
                    return {**comparison, 'preview_status':status, 'draft': draft, 'director':bool(director),'relisten':notes,'camera_review':camera_review,
                            'timing_review':aligned['token'] if aligned else None, 'timing_audit':audit,
                            'term_review':terms['token'] if term_fixes else None, 'term_audit':term_audit,
                            'track':caption_track(data['cues'], draft, data['info'], aligned['fixes'] if aligned else [],
                                                  term_fixes=term_fixes),
                            'revision': data['revision'], 'job_id': jid, 'chapter_id': cid}
            raise CaptionError('not_found')

    def download(self, pid, jid, kind):
        data = self.load(pid)
        job = next((j for j in data['jobs'] if j['id'] == jid), None)
        if not job or job['status'] != 'completed' or job['kind'] != 'render':
            raise CaptionError('not_found')
        base = self.path(pid)
        files = {'video': base / 'output/studio' / (jid + '.mp4'),
                 'subtitles': base / 'metadata' / ('job-' + jid) / 'captions.srt',
                 'plan': base / 'metadata' / ('job-' + jid) / 'plan.json'}
        path = files.get(kind)
        if not path or not path.is_file() or path.is_symlink():
            raise CaptionError('not_found')
        return path
