"""Synthetic, public invented utterances. No transcriber, user files or network."""
from copy import deepcopy
import sys
import pytest

from backend.services import contextual_terms as context

from backend.services.contextual_terms import diagnose_term, orthographic


def cue(cid,a,b,text,**kw):
    return dict(id=cid,start=a,end=b,text=text,**kw)


def token(text,a,b,p=.97):
    return dict(text=text,start=a,end=b,prob=p)


C=cue('c2',12,17,'今天试用星岚科技设备')
CTX=[cue('c1',8,11.8,'前面还有几个品牌'), C, cue('c3',17.1,20,'后面补充说明')]


def listen(words,words2=None):
    return [dict(start=5,end=24,hinted=False,words=deepcopy(words)),
            dict(start=3,end=26,hinted=False,words=deepcopy(words if words2 is None else words2))]


def call(words,words2=None,*,name='星岚科技',c=C,ctx=CTX,**kw):
    return diagnose_term(name,c,ctx,listen(words,words2),**kw)


def test_local_exact_does_not_mutate_or_approve_sentence():
    s=[token('星岚',13,13.3),token('科技',13.3,13.8)]
    r=call(s,origin='fixed',revision=9)
    assert (r['status'],r['times'],r['revision'],r['suggestion'])==('confirmed_here',[[13,13.8],[13,13.8]],9,None)
    assert r['original_range']==[12,17] and r['cue_id']=='c2'


def test_complete_word_in_different_source_sentence_is_not_confirmed_or_retimed():
    r=call([token('星岚科技',9,10)],kept_spans=[[12,17]])
    assert r['status']=='nearby_time' and r['nearby_cue_ids']==['c1'] and not r['suggestion']


def test_half_a_retained_word_or_join_across_two_edits_not_usable():
    r=call([token('星岚',13,13.5),token('科技',13.5,14)],kept_spans=[[12,13.51],[13.54,17]])
    assert r['status']=='clipped' and r['suggestion'] is None


def test_nearby_duplicate_is_not_a_time_fix():
    s=[token('星岚科技',9,9.8),token('星岚科技',18,18.8)]
    assert call(s)['status']=='ambiguous'


def test_two_windows_must_identify_same_occurrence_and_each_have_confident_read():
    assert call([token('星岚科技',13,13.5)],[token('星岚科技',14,14.5)])['status']=='unstable'
    assert call([token('星岚科技',13,13.8,.11)])['status']=='unstable'


def test_silent_gap_intervening_sound_and_punctuation_never_weld_into_word():
    for s in ([token('星岚',13,13.3),token('科技',15,15.4)],
              [token('星岚',13,13.3),token('嗯',13.3,13.4),token('科技',13.4,13.8)],
              [token('星岚。科技',13,13.8)]):
        assert call(s)['status']!='confirmed_here'


def test_acronym_fullwidth_and_dots_but_not_inside_another_word_or_code():
    assert orthographic('Ｇ.Ｐ.Ｕ.组件')==orthographic('GPU组件')==orthographic('G P U组件')
    for bad in ('G-P-U组件','G。P。U组件','G/P/U组件','G+PU组件','GPU2组件'):
        assert orthographic('GPU组件')!=orthographic(bad)
    for heard,status in [('Ｇ.Ｐ.Ｕ.组件','confirmed_here'),('XGPU组件','no_evidence'),('G。P。U组件','no_evidence')]:
        assert call([token(heard,13,13.7)],name='GPU组件')['status']==status


def test_explicit_orthographic_mismatch_in_same_cue_offers_full_revision_not_mutation():
    c=cue('c2',12,17,'今天试用星蓝科技设备');src=deepcopy(c)
    s=[token('试用',12.4,12.7),token('星岚科技',12.8,13.8),token('设备',13.9,14.2)]
    r=call(s,c=c,ctx=[CTX[0],c,CTX[2]],aliases={'星蓝科技':'星岚科技'},revision=7)
    assert r['suggestion']=={'cue_id':'c2','before':'今天试用星蓝科技设备','after':'今天试用星岚科技设备','revision':7}
    assert c==src


@pytest.mark.parametrize('extra',({'original_text':'旧草稿'}, {'manually_reviewed':True}))
def test_never_touches_user_edited_text(extra):
    c=cue('c2',12,17,'今天试用星蓝科技设备',**extra)
    s=[token('试用',12.4,12.7),token('星岚科技',12.8,13.8),token('设备',13.9,14.2)]
    assert call(s,c=c,ctx=[c],aliases={'星蓝科技':'星岚科技'})['suggestion'] is None


def test_same_sound_or_registered_alias_not_a_substitution_when_unprompted_words_disagree():
    c=cue('c2',12,17,'今天试用星蓝科技设备');s=[token('星蓝科技',13,13.8)]
    r=call(s,c=c,ctx=[c],aliases={'星蓝科技':'星岚科技'})
    assert r['status']=='phonetic_review' and r['suggestion'] is None and not r['times']


def test_no_misleading_change_when_flanking_source_does_not_match():
    c=cue('c2',12,17,'今天试用星蓝科技设备')
    s=[token('拒绝',12,12.4),token('星岚科技',13,13.8),token('配件',13.8,14.4)]
    r=call(s,c=c,ctx=[c],aliases={'星蓝科技':'星岚科技'})
    assert r['status']=='confirmed_here' and r['suggestion'] is None


def test_no_true_acoustic_target_from_duplicated_or_prompted_window():
    s=listen([token('星岚科技',13,13.8)])
    for views in ([s[0],s[0]], [s[0],dict(s[1],hinted=True)], [s[0],{k:v for k,v in s[1].items() if k!='hinted'}]):
        with pytest.raises(ValueError):diagnose_term('星岚科技',C,CTX,views)


def test_quiet_or_truncated_word_before_a_cue_boundary_is_not_proof_of_a_neighbor():
    assert call([])['status']=='no_evidence'
    assert call([token('星岚科技',11.4,12.2)])['status']=='ambiguous'


def test_script_and_phonetic_are_two_separate_categories(monkeypatch):
    if sys.platform=='darwin':
        assert call([token('星嵐科技',13,13.6)])['status']=='confirmed_here'
    else:
        # The optional native script converter is not available. Never manufacture a match.
        assert orthographic('嵐')=='嵐'
        monkeypatch.setattr(context,'syllable',lambda c:'lan' if c in '蓝岚兰' else c)
    assert call([token('星蓝科技',13,13.6)])['status']=='phonetic_review'


def test_no_alias_needs_hardcoded_words_when_unique_registered_name_has_direct_evidence(monkeypatch):
    if sys.platform!='darwin':monkeypatch.setattr(context,'syllable',lambda c:'lan' if c in '蓝岚兰' else c)
    c=cue('c2',12,17,'今天试用星蓝科技设备'); s=[token('试用',12,12.5),token('星岚科技',13,13.8),token('设备',13.8,14)]
    r=call(s,c=c,ctx=[c],registered_terms=['星岚科技','石塘农场'],revision=7)
    assert r['suggestion']=={'cue_id':'c2','before':c['text'],'after':'今天试用星岚科技设备','revision':7}
    # Two sanctioned names with the same sound -> no silent preference or qualified identity.
    assert call(s,c=c,ctx=[c],registered_terms=['星岚科技','星兰科技'])['status']=='ambiguous'
    # If the existing form itself is known, do not erase it.
    assert not call(s,c=c,ctx=[c],registered_terms=['星岚科技','星蓝科技'])['suggestion']


def test_alias_cannot_change_a_unit_or_a_protected_name_code():
    c=cue('c2',12,17,'此处使用八码色带装配')
    s=[token('使用',12,12.5),token('八米色带',13,13.8),token('装配',13.8,14)]
    r=call(s,c=c,ctx=[c],name='八米色带',aliases={'八码色带':'八米色带'})
    assert r['suggestion'] is None


def test_source_context_cannot_be_mismatched_with_same_id_or_same_times():
    c=dict(C,text='另一个版本')
    with pytest.raises(ValueError):call([],ctx=[c])


def clock_fixture(delta=0., extra=None, p=.99):
    t=cue('t',14,15,'探讨星岚科技')
    cs=[cue('b1',8,9,'水壶需要保温'),cue('b2',11,12,'绳索按卷购买'),
        t,cue('a1',17,18,'窗帘选用浅灰'),cue('a2',20,21,'桌面摆上花盆')]
    ws=[token(c['text'],c['start']+delta,c['end']+delta,p) for c in cs if c is not t]
    if extra:ws.extend(extra);ws.sort(key=lambda w:w['start'])
    return t,cs,ws


def test_neighbor_clock_both_sides_must_be_observed_without_the_frozen_target():
    from backend.services.contextual_terms import neighbor_clock
    t,cs,ws=clock_fixture(.1)
    r=neighbor_clock(cs,t,listen(ws),exclude_term='星岚科技')
    assert r['kind']=='aligned_flanks' and r['before']==r['after']==2 and abs(r['median_offset']-.1)<1e-5
    # Even perfect timing evidence on neighboring clauses cannot qualify a missing word.
    v=diagnose_term('星岚科技',t,cs,listen(ws))
    assert v['context_clock']==r and v['status']=='no_evidence' and not v['times']


def test_neighbor_clock_consistent_offset_is_a_local_clue_and_never_moves_times():
    from backend.services.contextual_terms import neighbor_clock
    t,cs,ws=clock_fixture(1.6)
    r=neighbor_clock(cs,t,listen(ws))
    assert r['kind']=='coherent_offset' and abs(r['median_offset']-1.6)<1e-6 and r['spread']==0
    assert [c['start'] for c in cs]==[8,11,14,17,20]
    ws[-1]['start']+=1;ws[-1]['end']+=1
    assert neighbor_clock(cs,t,listen(ws))['kind']=='mixed'


def test_neighbor_clock_missing_side_or_only_weak_evidence_is_not_an_offset():
    from backend.services.contextual_terms import neighbor_clock
    t,cs,ws=clock_fixture(.3)
    assert neighbor_clock(cs,t,listen(ws[:2]))['kind']=='insufficient'
    assert neighbor_clock(cs,t,listen(ws[1:3]))['kind']=='insufficient'
    for w in ws:w['prob']=.74
    r=neighbor_clock(cs,t,listen(ws))
    assert r['kind']=='insufficient' and r['before']==0 and r['after']==0


def test_neighbor_clock_excludes_same_term_overlapping_and_repeated_source_rows_and_repeated_reads():
    from backend.services.contextual_terms import neighbor_clock
    t,cs,ws=clock_fixture(extra=[token('水壶需要保温',19,19.6)])
    cs[1]['text']='另一处星岚科技';cs.append(cue('dup',21.2,22,'窗帘选用浅灰'))
    cs.append(cue('overlaps',20.3,20.7,'同一时间说话'))
    r=neighbor_clock(cs,t,listen(ws),exclude_term='星岚科技')
    assert r['kind']=='insufficient' and r['before']==r['after']==0
    assert r['coverage']=={'before':1,'after':0}
