"""Killable, offline-only worker. Raw output never leaves the local job folder."""
from pathlib import Path
import json
import os
import signal
import sys
import threading
import time

from backend.services.local_captions import CaptionError, atomic, digest, srt_body


def main():
    # Whisper's bundled VAD and the pause detector both use local ONNX Runtime.
    os.environ['ORT_DISABLE_TELEMETRY'] = '1'
    task_path = Path(sys.argv[1]).resolve()
    parent = int(sys.argv[2])
    started = time.monotonic()
    task = json.loads(task_path.read_text())
    data, job = task['project'], task['job']
    result = {'status': 'failed', 'error': 'worker_failed'}
    source_proof_summary = None
    proof_checksum = None
    term_checksum = None
    grid_checksum = None
    feedback_checksum = None

    def no_connections(event, args):
        if event == 'socket.connect' and not (job['kind'] in ('analyze','feedback') and
                isinstance(args[1], str) and args[1] == os.environ.get('AUTOCLIP_MODEL_SOCKET')):
            raise PermissionError('This worker is offline; no cloud fallback or downloads')
    sys.addaudithook(no_connections)

    def stopped(*_):
        raise CaptionError('cancelled')
    signal.signal(signal.SIGTERM, stopped)

    def parent_watch():
        while True:
            if os.getppid() != parent:
                from backend.core import project_cancellation
                project_cancellation.stop(data['id'])
                os._exit(2)
            time.sleep(.5)
    threading.Thread(target=parent_watch, daemon=True).start()
    root = Path(os.environ['AUTOCLIP_DATA_DIR']).resolve()
    project = root / 'projects' / data['id']
    video, subtitle = project / 'raw/input.mp4', project / 'raw/input.srt'
    try:
        if job['kind'] == 'term_context':
            from backend.services.term_source_stamp import capture, seal
            term_stamp = capture(project)
        if digest(video) != data['source_sha256']:
            raise CaptionError('source_changed')
        if job.get('pipeline'):
            from backend.services.integrated_v3 import source_model
            source_model(job)  # validate the immutable dispatch, never guess a runtime from its name
        if job['kind']=='transcribe' and job.get('pipeline'):
            from backend.core import project_cancellation
            from backend.services.integrated_v3 import first_transcript
            with project_cancellation.bind(data['id']):
                grid_checksum=first_transcript(video,subtitle,data,job,task_path.parent,project_cancellation.run,
                    lambda d,t:atomic(task_path.parent/'progress.json',{'fraction':d/t,'done':d,'total':t,'phase':'transcribe'}))
        elif job['kind'] == 'transcribe':
            from backend.services.whisper_model_manager import get_model_manager
            model_path = get_model_manager().get_local_model_path('small')
            if model_path is None:
                raise CaptionError('model_unavailable')
            pins = json.loads((Path(__file__).parent / 'assets/local_captions/runtime-pins.json').read_text())
            if not all((model_path / name).is_file() and digest(model_path / name) == expected
                       for name, expected in pins['whisper_files'].items()):
                raise CaptionError('model_changed')
            from backend.utils.speech_recognizer import generate_subtitle_for_video
            from backend.utils.transcription_progress import reporting
            with reporting(lambda value: atomic(task_path.parent / 'progress.json', {'fraction': value})):
                generate_subtitle_for_video(video, output_path=subtitle, method='whisper_local', model='small',
                                           language='zh', enable_fallback=False, enable_speaker_diarization=False)
        elif job['kind']=='feedback':
            from backend.core import project_cancellation
            from backend.services.candidate_feedback import perform
            if digest(subtitle)!=data['subtitle_sha256']:raise CaptionError('subtitles_changed')
            with project_cancellation.bind(data['id']):
                feedback_checksum=perform(project,data,job,task_path.parent,task['feedback_seed'],project_cancellation.run,
                    lambda d,t:atomic(task_path.parent/'progress.json',dict(done=d,total=t,phase='feedback')))
            if digest(subtitle)!=data['subtitle_sha256']:raise CaptionError('subtitles_changed')
        elif job['kind']=='term_context':
            from backend.core import project_cancellation
            from backend.services.term_context_task import build
            if digest(subtitle)!=data['subtitle_sha256']:raise CaptionError('subtitles_changed')
            with project_cancellation.bind(data['id']):
                report=build(project,data,job,project_cancellation.run,progress=lambda done,total:
                             atomic(task_path.parent/'progress.json',dict(phase='term_context',done=done,total=total)))
            if digest(subtitle)!=data['subtitle_sha256']:raise CaptionError('subtitles_changed')
        elif job['kind'] == 'proofread':
            from backend.core import project_cancellation
            from backend.services.caption_acoustic_revision import build_revision,valid_revision
            from backend.services.caption_term_review import vocabulary
            if digest(subtitle)!=data['subtitle_sha256']:raise CaptionError('subtitles_changed')
            terms,_=vocabulary(project/'metadata')
            model=job.get('proof_model','small')
            with project_cancellation.bind(data['id']):
                result=build_revision(video,data,project_cancellation.run,terms=terms,model_name=model,
                    progress=lambda done,total:atomic(task_path.parent/'progress.json',
                        {'phase':'proofread','done':done,'total':total}))
            if not valid_revision(result,data,expected_model=model) or digest(subtitle)!=data['subtitle_sha256']:
                raise CaptionError('subtitles_changed')
            atomic(task_path.parent/'acoustic-revision.json',result)
            if model=='large-v3':proof_checksum=result['checksum']
        elif job['kind'] == 'analyze':
            if digest(subtitle) != data['subtitle_sha256']:
                raise CaptionError('subtitles_changed')
            from backend.core import project_cancellation
            from backend.services.editorial_audio import measure_candidate_pauses
            from backend.services.editorial_read_cache import find_prior_reading
            from backend.services.editorial_selection import select_edits
            from backend.services.editorial_units import grounded_calls
            from backend.services.reassembly_runtime import local_model
            def progress(done, total, phase):
                atomic(task_path.parent / 'progress.json', {'done': done, 'total': total, 'phase': phase})
            def measure(ranges):
                with project_cancellation.bind(data['id']):
                    return measure_candidate_pauses(video, ranges, project_cancellation.run)
            require_hearing = job.get('hearing_policy') == 'opening_claim_v1'
            if 'hearing_policy' in job and not require_hearing:
                raise CaptionError('revision_conflict')
            # Only reuse neutral, source-bound notes after an incomplete integrated reading.
            # Never inherit screening, rank, or a hearing verdict.
            if require_hearing:
                prior_reading = find_prior_reading(project,data,job['id'],task['scope'],allow_partial=True) if (
                    job.get('pipeline')=='integrated_v3_1' and not job.get('rehear_from')) else None
                if prior_reading and prior_reading['summary'] is not None:
                    prior_reading=None
            else:
                prior_reading=find_prior_reading(project,data,job['id'],task['scope'])
            from backend.services.one_click_source_proof import prepare_source_proof,annotate_source_reading,find_source_proof
            # Finish the full audio pass before even starting the text model, not after final ranking.
            with project_cancellation.bind(data['id']):
                source_proof,source_proof_summary=prepare_source_proof(project,data,job,task,project_cancellation.run,progress)
            with local_model(task_path.parent / 'model-runtime.log') as call:
                reserve = []
                retry = job.get('rehear_from')
                locked = None
                if retry:
                    if not require_hearing: raise CaptionError('revision_conflict')
                    from backend.services.editorial_rehear import failed_field
                    locked = failed_field(project, data, retry)
                chapters = locked or task.get('polish_input') or select_edits(data['cues'], task['scope'], data['info']['duration'],
                                        grounded_calls(annotate_source_reading(call,source_proof), data['cues']), measure, progress, prior_reading=prior_reading,
                                        editing_request=job.get('editing_request'),
                                        reserve_callback=reserve.append if require_hearing else None)
                from backend.services.editorial_polish import polish_report
                from backend.services.local_captions import CaptionWorkspace
                from backend.services.primary_relisten import write_notes
                with project_cancellation.bind(data['id']):
                    # A visible face is not evidence of a speaker. The ordinary
                    # one-click path has no portrait or director-variant side effects.
                    options = {}
                    if require_hearing:
                        from backend.services.editorial_hearing import make_auditor
                        # A private checkpoint is bound to this job, source, subtitle and brief.
                        # This is not a final report; no completed pick is visible until all checks finish.
                        atomic(task_path.parent/'preselection-input.json', {'version':1, 'job':job['id'],
                               'source':data['source_sha256'], 'subtitle':data['subtitle_sha256'],
                               'request':job['editing_request'], 'report':chapters})
                        options = {'hearing_data':data, 'auditor':make_auditor(video,data,project_cancellation.run,model_name=job.get('hearing_model','small'))}
                    def polish(batch):
                        return polish_report(batch, data['cues'], measure, call, lambda _span: {}, progress, **options)
                    if locked:
                        # No repeated full-file generation and no reuse of a former audio or rank verdict.
                        from backend.services.editorial_preselection import finish_preselection
                        chapters = finish_preselection(chapters,data,options['auditor'],call,progress)
                    elif require_hearing:
                        from backend.services.editorial_review_batches import review_batches
                        chapters = review_batches(chapters, reserve, polish)
                    else:
                        chapters = polish(chapters)
                    if require_hearing:chapters['hearing_model']=job.get('hearing_model','small')
                    if (require_hearing and not chapters['hearing_summary']['qualified']
                            and chapters['hearing_summary']['attempted'] and chapters['chapters']
                            and not chapters.get('acoustic_passage_review')):
                        # Locked retries may reuse a completed proof, but never generate a full proof here.
                        if source_proof_summary:
                            proof,proof_jid=source_proof,source_proof_summary['proof_job']
                        else:
                            proof,proof_jid=find_source_proof(project,data,model_name=job.get('hearing_model','small'))
                        if proof is not None:
                            from backend.services.editorial_stable_passages import propose_stable_passages
                            from backend.services.editorial_preselection import finish_preselection
                            from backend.services.editorial_review_batches import review_batches
                            fresh=propose_stable_passages(chapters,data,proof,call,measure,progress)
                            if fresh['chapters']:
                                prior=chapters
                                audited=finish_preselection(fresh,data,options['auditor'],call,progress)
                                # Every inherited cut failed. The sealed comparison covers exactly the
                                # qualified fresh field; retain all previous failures for inspection.
                                chapters=review_batches(prior,[lambda:audited],lambda batch:batch)
                            chapters['acoustic_passage_review']={'proof_job':proof_jid,
                                'new_candidates':len(fresh['chapters'])}
                    if require_hearing:
                        chapters['hearing_model']=job.get('hearing_model','small')
                    if job.get('pipeline'):chapters['pipeline']=job['pipeline']
                    pick = CaptionWorkspace.primary_pick(data, chapters)
                    if pick:
                        winner = next(c for c in chapters['chapters'] if c['id'] == pick['chapter_id'])
                        progress(0, 1, 'polish')
                        from backend.services.postcut_framing import write_framing
                        write_framing(task_path.parent, data, job['id'], winner, video, project_cancellation.run,
                                      **({'steady_sentence':True} if job.get('pipeline')=='integrated_v3_1' else {}))
                        from contextlib import nullcontext
                        postop=job.get('hearing_model','small')
                        postopts={'model_name':postop} if postop!='small' else {}
                        if postopts:
                            from backend.services.postcut_model import shared_model
                            post_scope=shared_model()
                        else:post_scope=nullcontext()
                        # The selecting auditor holds a model; release it before post-cut checks.
                        options.pop('auditor',None)
                        with post_scope:
                            write_notes(task_path.parent, data, job['id'], winner, video, project_cancellation.run,**postopts)
                            from backend.services.final_caption_alignment import build_review
                            build_review(task_path.parent,data,job['id'],winner,video,project_cancellation.run,**postopts)
                            if job.get('one_click'):
                                from backend.services.caption_term_review import build_review as term_review
                                from backend.services.postcut_framing import apply_framing
                                base = CaptionWorkspace._preview_draft(data, chapters, winner)
                                if base:
                                    final = apply_framing(task_path.parent,data,job['id'],winner,base)
                                    term_review(task_path.parent,data,job['id'],winner['id'],final,video,project_cancellation.run,**postopts)
                            # Same lazy on-device V3 instance for the winner and every eligible alternative.
                            from backend.services.postcut_framing import frame_board_alternatives
                            frame_board_alternatives(task_path.parent,data,job,chapters,pick,video,
                                                     project_cancellation.run,progress)
            if digest(subtitle) != data['subtitle_sha256']:
                raise CaptionError('subtitles_changed')
            if source_proof_summary:
                chapters['source_acoustic_review']=source_proof_summary
            atomic(task_path.parent / 'chapters.json', chapters)
        else:
            if digest(subtitle) != data['subtitle_sha256']:
                raise CaptionError('subtitles_changed')
            from backend.services.studio.models import Draft
            from backend.services.studio.render import render_draft
            from backend.core import project_cancellation
            with project_cancellation.bind(data['id']):
                render_draft(data['id'], video, Draft.model_validate(data['draft']), job['id'],
                             lambda value: atomic(task_path.parent / 'progress.json', {'fraction': value / 100}),
                             brand_outro=False, local_caption_track=task['track'])
            if digest(subtitle) != data['subtitle_sha256']:
                raise CaptionError('subtitles_changed')
            # Turning off burned captions does not discard the independently exportable SRT.
            (task_path.parent / 'captions.srt').write_text(srt_body(task['track']['output']), encoding='utf-8')
            atomic(task_path.parent / 'plan.json', {'plan_hash': data['plan_hash'], 'revision': data['revision'],
                   'source_sha256': data['source_sha256'], 'subtitle_sha256': data['subtitle_sha256'],
                   'draft': data['draft'], 'timeline': task['track'], 'approval': 'explicit_local_export_request'})
        if digest(video) != data['source_sha256']:
            raise CaptionError('source_changed')
        if job['kind'] == 'term_context':
            report = seal(report, term_stamp, capture(project))
            atomic(task_path.parent / 'term-context.json', report)
            term_checksum = report['checksum']
        result = {'status': 'completed', 'seconds': round(time.monotonic() - started, 3)}
        if feedback_checksum is not None:result['feedback_checksum']=feedback_checksum
        if grid_checksum is not None:result['grid_checksum']=grid_checksum
        if term_checksum is not None:result['term_checksum']=term_checksum
        if proof_checksum is not None:result['proof_checksum']=proof_checksum
        if source_proof_summary and source_proof_summary['mode']=='generated':
            result['source_proof_checksum']=source_proof_summary['checksum']
    except BaseException as error:
        result = {'status': 'failed', 'error': error.code if isinstance(error, CaptionError) else 'worker_failed',
                  'error_type': type(error).__name__, 'seconds': round(time.monotonic() - started, 3)}
    finally:
        atomic(task_path.parent / 'result.json', result)
    return 0 if result['status'] == 'completed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
