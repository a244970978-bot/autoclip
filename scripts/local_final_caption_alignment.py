"""Prepare local post-cut timing evidence for the validated primary edit. Never render or export."""
import argparse, json, os, sys
from pathlib import Path
import subprocess

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--project-dir',required=True,type=Path)
    parser.add_argument('--job',required=True)
    args=parser.parse_args()
    import re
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
    c=next(c for c in r['chapters'] if c['id']==pick['chapter_id'])
    print(json.dumps(build_review(j,data,args.job,c,p/'raw/input.mp4',subprocess.run)),flush=True)

if __name__=='__main__':main()
