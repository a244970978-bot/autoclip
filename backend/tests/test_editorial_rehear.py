"""Retry exact failed local edits only; no real transcripts or media."""
from copy import deepcopy
import json
import pytest

from backend.tests.test_preselection_contract import scenario


def fixture(monkeypatch,tmp_path):
    from backend.tests.test_editorial_openings import TASK
    data,r,_=scenario(monkeypatch,reject_audio=('T0','T1','T2'))
    jid='b'*32;pid='a'*32; folder=tmp_path/'projects'/pid
    old=dict(id=jid,kind='analyze',one_click=True,hearing_policy='opening_claim_v1',editing_request=TASK)
    data.update(id=pid,revision=9,jobs=[dict(old,status='completed',subtitle_sha256=data['subtitle_sha256'])])
    f=folder/'metadata'/('job-'+jid);f.mkdir(parents=True)
    for name,v in [('result',{'status':'completed'}),('chapters',r),('task',dict(job=old,project=data,scope=r['scope']))]:
        (f/(name+'.json')).write_text(json.dumps(v))
    return data,folder,jid,r


def test_bound_retry_never_reuses_old_audio_winner_or_another_revision(monkeypatch,tmp_path):
    from backend.services.editorial_rehear import failed_field
    from backend.services.local_captions import CaptionError
    data,folder,jid,report=fixture(monkeypatch,tmp_path)
    base=failed_field(folder,data,jid)
    assert len(base['chapters'])==3 and not any('preselection_review' in c for c in base['chapters'])
    assert 'final_review' not in base and base['reheard_from']==jid
    for patch in ({'revision':10},{'cues':[]},{'source_sha256':'f'*64},{'subtitle_sha256':'f'*64},
                  {'jobs':data['jobs']+[dict(data['jobs'][0],id='c'*32)]}):
        with pytest.raises(CaptionError):failed_field(folder,dict(data,**patch),jid)
    for modification in ['win','reused','duplicate','source','key']:
        r=deepcopy(report)
        if modification=='win':r['hearing_summary']['qualified']=1
        elif modification=='reused':r['reading']['reused']=True
        elif modification=='duplicate':r['chapters'][1]['id']=r['chapters'][0]['id']
        elif modification=='source':r['chapters'][0]['preselection_review']['source']='f'*64
        else:r['chapters'][0]['preselection_review']['keywords']['claim']=['not grounded']
        (folder/'metadata'/('job-'+jid)/'chapters.json').write_text(json.dumps(r))
        with pytest.raises(CaptionError):failed_field(folder,data,jid)
