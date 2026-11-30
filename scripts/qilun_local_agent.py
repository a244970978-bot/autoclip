"""Optional typed controls for the project's Codex skill. No provider, session or credentials."""
import argparse
import http.client
import json
import re
import sys
from pathlib import Path

HEX=re.compile(r'[a-f0-9]{32}\Z')
CLIP=re.compile(r'[TR][0-9]{2}\Z')
STATES={'queued','running','completed','waiting','transcribing','analyzing','working','ready','empty','idle','failed','cancelled'}
INTENTS={'pauses':'只剪本条可确认的多余气口，不删实词。',
         'shorter':'本条稍短一些，保留原意和条件。',
         'slower':'本条稍放慢，让句子容易听懂。',
         'wide':'本条保留同框，不要推近。',
         'speaker':'本条只在能确定讲话人且能稳住整句话时使用近景。'}


def target():
    try: from scripts import local_captions_control as ctl
    except ModuleNotFoundError: import local_captions_control as ctl
    folder,port=ctl.workspace_target(ctl.ROOT,None,None)
    statefile=folder/'runtime/server.json'
    if statefile.is_symlink() or statefile.stat().st_size>8192:raise ValueError
    s=json.loads(statefile.read_bytes())
    if not ctl.owned(s['pid'],folder) or ctl.running_url(s,port)!='http://127.0.0.1:'+str(port):raise ValueError
    return port


def local_call(path,body=None):
    # No proxy, redirects, configurable host, login or cloud. Verify the selected local listener on every call.
    port=target();c=http.client.HTTPConnection('127.0.0.1',port,timeout=20)
    h={'Origin':f'http://127.0.0.1:{port}','X-Autoclip-Local':'1','Content-Type':'application/json'}
    try:
        c.request('GET' if body is None else 'POST',path,headers=h,body=None if body is None else json.dumps(body).encode())
        r=c.getresponse()
        if r.status!=200:raise ValueError('local request not accepted (HTTP %d)'%r.status)
        raw=r.read(1024*1024+1)
        if len(raw)>1024*1024:raise ValueError('response too large')
        return json.loads(raw)
    finally:c.close()


def status_rows(result):
    out=[]
    for v in result['projects']:
        if not isinstance(v,dict) or not HEX.fullmatch(str(v.get('id'))) or v.get('state') not in STATES:continue
        row=dict(project=v['id'],job=v.get('job_id') if HEX.fullmatch(str(v.get('job_id'))) else None,state=v['state'])
        a,b=v.get('done'),v.get('total')
        if type(a)==type(b)==int and 0<=a<=b and 0<b<10**8:row.update(done=a,total=b)
        out.append(row)
    return out


def adjust(call,project,job,clip,revision,skill):
    if not (HEX.fullmatch(project) and HEX.fullmatch(job) and CLIP.fullmatch(clip) and type(revision)==int
            and 0<revision<10**8 and skill in INTENTS):raise ValueError('invalid scoped operation')
    r=call('/api/projects/%s/analysis/%s/candidates/%s/feedback'%(project,job,clip),
           {'revision':revision,'instruction':INTENTS[skill]})['job']
    if not HEX.fullmatch(str(r.get('id'))) or r.get('status') not in STATES:raise ValueError('invalid job receipt')
    return {'job':r['id'],'state':r['status']}


def main():
    p=argparse.ArgumentParser(description=__doc__);cmd=p.add_subparsers(dest='action',required=True)
    cmd.add_parser('status');a=cmd.add_parser('adjust')
    a.add_argument('project');a.add_argument('analysis');a.add_argument('clip');a.add_argument('revision',type=int)
    a.add_argument('skill',choices=sorted(INTENTS))
    x=p.parse_args()
    try:
        result=status_rows(local_call('/api/board/projects')) if x.action=='status' else adjust(local_call,x.project,x.analysis,x.clip,x.revision,x.skill)
    except (OSError,ValueError,RuntimeError,KeyError,TypeError,http.client.HTTPException):
        print('Local workbench unavailable, busy, outdated, or revision refused; no fallback or resubmission.',file=sys.stderr);return 1
    print(json.dumps(result,ensure_ascii=False));return 0


if __name__=='__main__':
    raise SystemExit(main())
