"""Prepare local post-cut timing evidence for a validated local edit. Never render or export."""
import argparse, json, os, sys
from pathlib import Path
import subprocess

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--project-dir',required=True,type=Path)
    parser.add_argument('--job',required=True)
    parser.add_argument('--candidate', help='A separately reviewed hook-first cut in the same whole-transcript analysis (e.g. T02)')
    args=parser.parse_args()
    import re
    if args.candidate is not None and not re.fullmatch(r'T[0-9]{2}',args.candidate): raise SystemExit('invalid candidate')
    if not re.fullmatch('[a-f0-9]{32}',args.job): raise SystemExit('invalid job')
    sys.addaudithook(lambda e,a: (_ for _ in ()).throw(PermissionError('offline')) if e=='socket.connect' else None)
    os.environ.update(HF_HUB_OFFLINE='1',HF_HUB_DISABLE_TELEMETRY='1',ORT_DISABLE_TELEMETRY='1')
    from backend.services.final_caption_alignment import build_review
    from backend.services.local_captions import CaptionWorkspace,digest
    p=args.project_dir;j=p/'metadata'/('job-'+args.job)
    data=json.loads((p/'caption-project.json').read_text())
    if digest(p/'raw/input.mp4')!=data['source_sha256'] or digest(p/'raw/input.srt')!=data['subtitle_sha256']:
        raise SystemExit('source or captions changed')
    if not any(h['id']==args.job and h['status']=='completed' and h.get('subtitle_sha256')==data['subtitle_sha256'] for h in data['jobs']):
        raise SystemExit('job does not match this revision')
    r=json.loads((j/'chapters.json').read_text());pick=CaptionWorkspace.primary_pick(data,r)
    if not pick:raise SystemExit('no verified primary')
    cid=args.candidate or pick['chapter_id']
    c=next((c for c in r['chapters'] if c.get('id')==cid),None)
    if (not c or c.get('mode')!='hook_first' or CaptionWorkspace._preview_draft(data,r,c) is None):
        raise SystemExit('candidate did not pass final hook review')
    print(json.dumps(build_review(j,data,args.job,c,p/'raw/input.mp4',subprocess.run)),flush=True)

if __name__=='__main__':main()
