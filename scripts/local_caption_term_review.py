"""Re-listen to an existing validated local candidate without selecting a new cut or exporting media.

Run via the installed offline workspace's worker.sb and prepared local environment. Prints counts only.
"""
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--project-dir',required=True,type=Path)
    ap.add_argument('--job',required=True);ap.add_argument('--candidate',required=True)
    args=ap.parse_args(); root=Path(__file__).resolve().parents[1]; p=args.project_dir.resolve()
    if (not p.is_relative_to(root/'.local') or not re.fullmatch('[a-f0-9]{32}',p.name) or p.parent.name!='projects'
            or not re.fullmatch('[a-f0-9]{32}',args.job) or not re.fullmatch('T[0-9]{2}',args.candidate)):
        ap.error('invalid local candidate')
    sys.addaudithook(lambda e,a: (_ for _ in ()).throw(PermissionError('offline')) if e=='socket.connect' else None)
    os.environ.update(HF_HUB_OFFLINE='1',HF_HUB_DISABLE_TELEMETRY='1',ORT_DISABLE_TELEMETRY='1')
    from backend.services.local_captions import CaptionWorkspace, digest
    from backend.services.caption_term_review import build_review
    from backend.services.postcut_framing import apply_framing
    j=p/'metadata'/('job-'+args.job); data=json.loads((p/'caption-project.json').read_bytes())
    if not(data['id']==p.name and digest(p/'raw/input.mp4')==data['source_sha256']
            and digest(p/'raw/input.srt')==data['subtitle_sha256'] and any(h['id']==args.job
            and h['kind']=='analyze' and h['status']=='completed' and h.get('subtitle_sha256')==data['subtitle_sha256']
            for h in data['jobs'])):raise SystemExit('source or cut revision mismatch')
    if j.is_symlink() or j.parent.is_symlink() or (j/'chapters.json').is_symlink():raise SystemExit('unsafe job folder')
    report=json.loads((j/'chapters.json').read_bytes())
    c=next((c for c in report['chapters'] if c['id']==args.candidate),None)
    base=CaptionWorkspace._preview_draft(data,report,c)
    if not base or report.get('polish_version')!='polish_2':raise SystemExit('unverified cut')
    draft=apply_framing(j,data,args.job,c,base)
    print(json.dumps(build_review(j,data,args.job,args.candidate,draft,p/'raw/input.mp4',subprocess.run)))


if __name__=='__main__':main()
