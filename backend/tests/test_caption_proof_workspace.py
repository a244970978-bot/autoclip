import json
from copy import deepcopy

import pytest

from backend.services.caption_acoustic_revision import build_revision
from backend.services.caption_proof_workspace import visible,load_result,make_copy
from backend.services.local_captions import atomic,CaptionError,digest
from backend.tests.test_local_captions import workspace,fixture_media,project  # noqa: F401


def test_copy_accepts_only_bound_choices_and_preserves_manual_history(workspace,project):
    p=workspace.path(project['id']); v=p/'raw/input.mp4'; c=project['cues']
    c[0]['text']=c[0]['original_text']='核对帐户'
    c[1]['text']=c[1]['original_text']='看毛利'
    c[2]['text']='人工核对的名字'
    workspace.save_captions(project);workspace.put(project)
    words=['核对账户','看净利','其他名字']
    def decoder(a,b):
        return [dict(start=r['start']+.1,end=r['end']-.1,text=t,prob=.99)
                for r,t in zip(c,words) if a<=r['start'] and r['end']<=b]
    report=build_revision(v,project,None,decoder=decoder,terms=[])
    jid='c'*32
    project['jobs']=[dict(kind='proofread',id=jid,status='completed',subtitle_sha256=project['subtitle_sha256'])]
    workspace.put(project); folder=p/'metadata'/('job-'+jid);folder.mkdir()
    atomic(folder/'acoustic-revision.json',report);base=digest(p/'caption-project.json')
    opts=visible(load_result(workspace,project,jid),project)
    assert [(r['id'],r['kind']) for r in opts['rows']]==[(c[0]['id'],'safe'),(c[1]['id'],'review')]
    with pytest.raises(CaptionError):make_copy(workspace,project['id'],jid,project['revision'],[c[2]['id']])
    with pytest.raises(CaptionError):make_copy(workspace,project['id'],jid,project['revision']+1,[c[1]['id']])
    copy_id=make_copy(workspace,project['id'],jid,project['revision'],[c[1]['id']])['id']
    copy=workspace.load(copy_id); other=workspace.path(copy_id)
    assert copy['cues'][0]==c[0] and copy['cues'][1]['text']=='看净利' and copy['cues'][1]['original_text']=='看毛利'
    assert copy['cues'][2]==c[2] and copy['jobs']==[] and copy['plan_hash'] is None
    assert digest(p/'caption-project.json')==base and digest(other/'raw/input.mp4')==digest(v)
    assert (other/'metadata/acoustic-origin.json').is_file()
    report['rows'][1]['before']='换了原句';atomic(folder/'acoustic-revision.json',report)
    with pytest.raises(CaptionError):load_result(workspace,project,jid)
