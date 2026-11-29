"""Synthetic only. A recommendation cannot fall back to an unverified transcript winner."""
from copy import deepcopy
import sys
from types import SimpleNamespace

import pytest

from backend.tests.test_editing_request import workspace, project, fixture_media  # noqa: F401
from backend.services.local_captions import CaptionWorkspace


def test_new_click_persists_required_policy(workspace, project, monkeypatch):
    monkeypatch.setattr(workspace.pool,'submit',lambda *args: None)
    workspace.profile='test-broker'
    job=workspace.one_click(project['id'],brief='选一个独立观点')
    try:
        assert job.get('hearing_policy')=='opening_claim_v1'
        data=workspace.load(project['id']);del data['jobs'][-1]['hearing_policy'];workspace.put(data)
        from backend.services.local_captions import CaptionError
        with pytest.raises(CaptionError,match='busy'):
            workspace.one_click(project['id'],brief='选一个独立观点')
    finally:
        workspace.cancel(project['id'],job['id'])


def test_required_policy_never_falls_back_to_text_only():
    from backend.tests.test_editorial_openings import run, TASK
    chapter,_,rows=run()
    data={'info':{'duration':15},'draft':{'aspect':'original','subtitle_style':'clean'},'cues':rows,
          'source_sha256':'a'*64,'subtitle_sha256':'b'*64}
    report={'analysis_version':'editorial_v2','polish_version':'polish_2','scope':[0,15],
            'chapters':[chapter],'editing_request':TASK,'reading':{'coverage':{'complete':True}},
            'hearing_policy':'opening_claim_v1'}
    assert CaptionWorkspace.primary_pick(data,report,[chapter]) is None


def scenario(monkeypatch, *, reject_audio=(), reject_context=(), bad_words=(), bad_compare=False,
             modes=('source_order','hook_first','source_order'), retry=False, retry_pass=True, repair=False):
    """Exercise real opening, player, decision, selector; only offline inference uses scripted doubles."""
    from backend.services.editorial_preselection import CONTEXT_KEYS, finish_preselection
    from backend.tests.test_editorial_openings import run, TASK
    chapters=[]
    for n,mode in enumerate(modes):
        c,_,rows=run(preferred=mode)
        chapters.append(dict(c,id=f'T{n}'))
    data={'info':{'duration':15},'draft':{'aspect':'original','subtitle_style':'clean'},'cues':rows,
          'source_sha256':'a'*64,'subtitle_sha256':'b'*64}
    report=dict(analysis_version='editorial_v2',polish_version='polish_2',scope=[0,15],selection={},
                editing_request=TASK,chapters=chapters,reading={'reused':False,'coverage':dict(complete=True,
                    selected_cues=5,read_cues=5,screened_cues=5,segments_total=1,segments_read=1,segments_screened=1)})
    current=[]
    events=[]
    def anchors(c,d):
        current[:]=[c['id'],c['mode']]
        first=c['scenes'][0]['first']
        return {'opening':[r for r in d['cues'] if r['id']==first], 'claim':[d['cues'][2]]}
    def hear(c,words):
        cid,mode=current; events.append(('sound',cid,mode))
        passed=cid not in reject_audio or (retry and mode=='source_order' and retry_pass)
        return dict(passed=passed,words=words,edit=c['second_pass']['edit_hash'],source=data['source_sha256'])
    def valid(r,c,d,keywords):
        return (isinstance(r,dict) and r.get('passed') is True and r.get('words')==keywords
                and r.get('source')==d['source_sha256'] and r.get('edit')==c['second_pass']['edit_hash'])
    from backend.services.editorial_hearing import normalize, VAGUE
    monkeypatch.setitem(sys.modules,'backend.services.editorial_hearing',
                        SimpleNamespace(anchor_rows=anchors,valid_hearing=valid,normalize=normalize,VAGUE=VAGUE))
    def alternate(c,req,r,d):
        events.append(('retry',c['id'],c['mode']))
        if not retry:return None
        result,_,_=run(preferred='source_order')
        return dict(result,id=c['id'])
    monkeypatch.setitem(sys.modules,'backend.services.editorial_hearing_alternate',SimpleNamespace(natural_after_missed_hook=alternate))
    def call(_,p,**kw):
        stage=p['stage']
        if stage=='final_compare':
            events.append((stage,len(p['cards'])))
            return {} if bad_compare else dict(winner=next(iter(p['cards'])),reason='从具体问题讲到核对退款记录的办法。')
        cid,mode=current
        events.append((stage,cid,mode))
        if stage=='preselection_keywords':
            return {'opening':['退' if cid in bad_words and not (repair and p.get('retry')) else ('退货' if '退货' in p['opening'] else '尺码表')],
                    'claim':['尺码表']}
        assert stage=='heard_context'
        assert p['editing_request']==TASK['text'] and p['keywords']['claim']==['尺码表']
        assert p['retained'][0][0]==p['anchors']['opening'][0] and p['source_with_context'][0]==[rows[0]['id'],rows[0]['text']]
        return dict(**{k:k!='qualifiers_kept' or cid not in reject_context for k in CONTEXT_KEYS},
                    reason='先问退货原因，再用原始记录核对尺码。')
    return data,finish_preselection(report,data,hear,call,lambda *_:None),events


def test_only_matching_speech_and_grounded_context_enter_final_comparison(monkeypatch):
    data,report,seen=scenario(monkeypatch,reject_context=('T0',),modes=('source_order','hook_first','source_order'))
    assert [s[0] for s in seen]==['preselection_keywords','sound','heard_context']*3+['final_compare']
    assert seen[-1]==('final_compare',2)
    assert report['chapters'][0]['preselection_review']['status']=='context_rejected'
    pick=CaptionWorkspace.primary_pick(data,report)
    assert pick and pick['chapter_id'] in ('T1','T2') and pick['eligible_edits']==2 and pick['final_comparison']=='model'
    assert report['hearing_summary']==dict(attempted=3,audio_passed=3,qualified=2)
    for mutate in (lambda d,r:r['final_review']['order'].reverse(),lambda d,r:r['reading'].update(reused=True),
                   lambda d,r:r['editing_request'].update(text='别的要求'),lambda d,r:d.update(subtitle_sha256='d'*64),
                   lambda d,r:r['chapters'][1]['preselection_review']['checks'].update(topic_clear=False),
                   lambda d,r:r['chapters'][1]['scenes'][0].update(end=.1)):
        d,r=deepcopy(data),deepcopy(report)
        mutate(d,r)
        assert CaptionWorkspace.primary_pick(d,r) is None


def test_missing_or_mismatched_words_never_reach_context_or_rank(monkeypatch):
    data,report,seen=scenario(monkeypatch,bad_words=('T0',),reject_audio=('T1',))
    pick=CaptionWorkspace.primary_pick(data,report)
    assert pick and pick['chapter_id']=='T2' and pick['eligible_edits']==1 and pick['final_comparison']=='only_eligible'
    assert report['hearing_summary']==dict(attempted=3,audio_passed=1,qualified=1)
    assert not any(s[0]=='final_compare' or s[:2] in [('sound','T0'),('heard_context','T1')] for s in seen)
    assert [c['preselection_review']['status'] for c in report['chapters']]==['keywords_unconfirmed','speech_unconfirmed','passed']


@pytest.mark.parametrize('all_rejected',[False,True])
def test_no_text_rank_fallback_on_failed_compare_or_no_evidence(monkeypatch,all_rejected):
    data,report,seen=scenario(monkeypatch,reject_context=('T0','T1','T2') if all_rejected else (),bad_compare=True)
    assert CaptionWorkspace.primary_pick(data,report) is None


@pytest.mark.parametrize('passed',[True,False])
def test_changed_opening_has_exactly_one_fresh_review(monkeypatch,passed):
    data,r,seen=scenario(monkeypatch,reject_audio=('T0',),modes=('hook_first',),retry=True,retry_pass=passed)
    assert [e for e in seen if e[0]=='sound']==[('sound','T0','hook_first'),('sound','T0','source_order')]
    assert sum(e[0]=='retry' for e in seen)==1
    if passed:
        assert seen[-1]==('heard_context','T0','source_order')
        assert r['chapters'][0]['mode']=='source_order' and CaptionWorkspace.primary_pick(data,r)
    else:
        assert r['chapters'][0]['mode']=='hook_first' and CaptionWorkspace.primary_pick(data,r) is None


def test_literal_keywords_may_span_adjacent_cues_without_inventing_entities():
    from backend.services.editorial_preselection import _words
    anchors={'opening':[{'text':'采用 UV'},{'text':'滤镜。'}],'claim':[{'text':'不是变焦'}]}
    assert _words({'opening':['UV滤镜'],'claim':['不是变焦']},anchors)=={'opening':['UV滤镜'],'claim':['不是变焦']}
    assert _words({'opening':['偏光片'],'claim':['变焦']},anchors) is None


def test_real_receipt_and_player_bound_to_current_corrected_words():
    from backend.services.editorial_hearing import HearingSession
    from backend.services.editorial_preselection import CONTEXT_KEYS, finish_preselection
    from backend.tests.test_editorial_openings import run, TASK
    c,_,rows=run()
    rows[2]['original_text']='先比对尺码标。'
    data={'info':{'duration':15},'draft':{'aspect':'original','subtitle_style':'clean'},'cues':rows,
          'source_sha256':'a'*64,'subtitle_sha256':'b'*64}
    report=dict(analysis_version='editorial_v2',polish_version='polish_2',scope=[0,15],selection={},
                editing_request=TASK,chapters=[c],reading={'reused':False,'coverage':dict(complete=True,
                    selected_cues=5,read_cues=5,screened_cues=5,segments_total=1,segments_read=1,segments_screened=1)})
    traces=[]
    def decode(a,b):
        traces.append('decode')
        return [dict(start=q['start']+.1,end=q['end']-.1,text=q['text'],prob=.99) for q in rows
                if a<q['end'] and q['start']<b]
    def inspect(_,p,**kw):
        traces.append(p['stage'])
        if p['stage']=='preselection_keywords':
            assert '标' not in p['claim']
            return dict(opening=['退货'],claim=['尺码表'])
        assert p['stage']=='heard_context' and p['source_with_context'][2][1]=='先比对尺码表。'
        return dict(**dict.fromkeys(CONTEXT_KEYS,True),reason='先看问题，再用退款记录支持尺码判断。')
    session=HearingSession('synthetic',data,None,decoder=decode,terms=[])
    r=finish_preselection(report,data,session.audit,inspect,lambda *_:None)
    assert traces==['preselection_keywords','decode','decode','decode','decode','heard_context']
    assert CaptionWorkspace.primary_pick(data,r)['chapter_id']==c['id']
    checked=r['chapters'][0]['preselection_review']
    assert checked['audio']['anchors']['claim']['manual_cues']==1
    assert set(checked['audio']['anchors'])=={'opening','claim'}
    # Even with the same supplied digests, changed anchor text cannot impersonate a validated sound.
    rows[2]['text']=rows[2]['original_text']
    assert CaptionWorkspace.primary_pick(data,r) is None

@pytest.mark.parametrize('repair',[False,True])
def test_one_structural_repair_before_any_listening(monkeypatch,repair):
    d,r,seen=scenario(monkeypatch,bad_words=('T0',),modes=('source_order',),repair=repair)
    stages=[e[0] for e in seen]
    assert stages==['preselection_keywords','preselection_keywords']+(['sound','heard_context'] if repair else [])
    assert bool(CaptionWorkspace.primary_pick(d,r)) is repair


def test_prelisten_refuses_normalized_fillers_or_one_character_with_punctuation():
    from backend.services.editorial_preselection import _words
    a={'opening':[{'text':'然后，先核对库存。'}], 'claim':[{'text':'之后再看销量。'}]}
    for word in ('然后','然 后','先','存。','。'):
        assert _words({'opening':[word],'claim':['销量']},a) is None
