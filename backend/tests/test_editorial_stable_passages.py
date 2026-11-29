"""Entirely self-made timecodes/content. Stable passages are new proposals, not softer hearing."""
from copy import deepcopy

import pytest

from backend.services import caption_acoustic_revision as ac
from backend.services.editorial_openings import valid_opening
from backend.services.editorial_polish import polish_report
from backend.services.editorial_preselection import finish_preselection
from backend.services.editorial_selection import select_edits
from backend.services.local_captions import CaptionError,CaptionWorkspace,digest
from backend.tests.test_editorial_openings import TASK
from backend.tests.test_editorial_selection import FixtureModel,source,candidate


def setup(tmp_path,*,count=2,mixed=False):
    media=tmp_path/'fake';media.write_bytes(b'No actual audio; synthetic decoder fixture')
    rows=source(count)
    if mixed:
        for i,c in enumerate(rows):
            if i%4!=0:c['original_text']='合成初稿；人工已改正。'
    d=dict(info={'duration':rows[-1]['end']+2},cues=rows,draft={'aspect':'original','subtitle_style':'clean'},
           source_sha256=digest(media),subtitle_sha256='c'*64)
    def words(a,b):
        return [dict(start=c['start']+.03,end=c['end']-.03,prob=.97,text=c['text']) for c in rows
                if a<=c['start'] and c['end']<=b]
    proof=ac.build_revision(media,d,None,decoder=words,terms=[])
    fixture=FixtureModel(hook=False)
    def editor(sys,p,**kwargs):
        if p['stage']=='body':return {'drop':[]}
        if p['stage']=='preselection_keywords':return {} # authentic failed preselection receipt, no incumbent
        return fixture(sys,p,**kwargs)
    scope=[0,d['info']['duration']]
    report=select_edits(rows,scope,scope[-1],editor,lambda _:[],editing_request=TASK)
    report=polish_report(report,rows,lambda _:[],editor,None,lambda *_:None,hearing_data=d,auditor=lambda *_:None)
    assert report['hearing_summary']['qualified']==0
    return d,report,proof


def run(r,d,p,*,opening=2,ending=10,reject=None):
    from backend.services.editorial_stable_passages import propose_stable_passages
    calls=[]
    def call(_,payload,**kw):
        s=payload['stage'];calls.append((s,payload))
        if s=='stable_screen':
            t=candidate(0);t.pop('evidence');t.pop('topic');t.update(opening=opening,claim=5,support=4,closing=ending)
            return {'chapters':[t]}
        assert s in ('stable_body','stable_final')
        assert payload['source_context'] and payload['original'] and payload['editing_request']==TASK['text']
        return {k:s!=reject for k in kw['schema']['properties']}
    result=propose_stable_passages(r,d,p,call,lambda _:pytest.fail('continuous audio must not be trimmed'),lambda *_:None)
    return result,calls


def test_contiguous_new_range_real_two_reviews_never_auto_nominates(tmp_path):
    d,r,p=setup(tmp_path);before=deepcopy(r)
    out,calls=run(r,d,p)
    assert r==before
    assert [c['id'] for c in out['chapters']]==['R01','R02']
    assert 'final_review' not in out and not out.get('primary_pick') and not out.get('recommended')
    assert [s for s,_ in calls]==['stable_screen','stable_body','stable_final']*2
    for c in out['chapters']:
        assert c['mode']=='source_order' and not c['dropped'] and not c['removed_silence'] and len(c['scenes'])==1
        assert valid_opening(c,TASK) and CaptionWorkspace._preview_draft(d,out,c)
        assert 'preselection_review' not in c and not CaptionWorkspace.primary_pick(d,out)
        assert c['stable_passage']['parent_id'] in ('T01','T02')
        assert c['stable_passage']['proof_checksum']==p['checksum']
    # A new independent short-window hearing remains required.
    failed=finish_preselection(out,d,lambda *_:None,lambda *_a,**_k:{},lambda *_:None)
    assert failed['hearing_summary']['qualified']==0 and not CaptionWorkspace.primary_pick(d,failed)


def test_identical_or_too_short_ranges_cannot_be_relabelled(tmp_path):
    d,r,p=setup(tmp_path)
    for kw in (dict(opening=1,ending=10),dict(opening=4,ending=6)):
        out,calls=run(r,d,p,**kw)
        assert not out['chapters'] and not any(s in ('stable_body','stable_final') for s,_ in calls)


@pytest.mark.parametrize('rejected',['stable_body','stable_final'])
def test_semantic_rejection_even_for_fully_clean_long_windows(tmp_path,rejected):
    d,r,p=setup(tmp_path);out,_=run(r,d,p,reject=rejected)
    assert not out['chapters']


def test_refuse_existing_winner_or_stale_transcript_proof_or_incomplete_full_read(tmp_path):
    d,r,p=setup(tmp_path)
    for change in ('existing','revision','reading','source'):
        rr,dd=deepcopy(r),deepcopy(d)
        if change=='existing':rr['hearing_summary']['qualified']=1
        elif change=='revision':dd['subtitle_sha256']='d'*64
        elif change=='source':rr['chapters'][0]['preselection_review']['source']='e'*64
        else:rr['reading']['coverage']['screened_cues']-=1
        with pytest.raises(CaptionError,match='revision_conflict'):run(rr,dd,p)


def test_top_six_distinct_origins_bounded_and_mixed_proof_not_an_audio_pass(tmp_path):
    d,r,p=setup(tmp_path,count=8,mixed=True)
    assert p['counts']['protected_manual']>p['counts']['unchanged']
    out,calls=run(r,d,p)
    assert len([s for s,_ in calls if s=='stable_screen'])==6
    assert len(out['chapters'])==6 and all('preselection_review' not in c for c in out['chapters'])
    assert [c['stable_passage']['parent_id'] for c in out['chapters']]==[o['id'] for o in r['chapters'][:6]]
    assert all(v['source_topic']['full_parent_already_continuous'] for s,v in calls if s=='stable_screen')
