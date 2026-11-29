"""Only made-up words and times; these tests do not use an input method or user media."""
import copy

import pytest

from backend.services.caption_term_correction import suggest_fixes


def rows(text, **extra):
    return [dict(id='s1', start=0, end=3, text=text, **extra)]


def read(words, *, hinted=False, shift=0, prob=.95):
    step=2.9/len(words)
    return dict(hinted=hinted, words=[dict(text=w, start=i*step+shift, end=(i+1)*step+shift,
                                          prob=prob) for i,w in enumerate(words)])


def twice(*words):
    return [read(words),read(words, hinted=True)]


@pytest.mark.parametrize('bad', ['诶爱','A I','A.I.','ai'])
def test_ai_support_and_formatting(bad):
    src=rows('可以用'+bad+'模型，先试。')
    previous=copy.deepcopy(src)
    result=suggest_fixes(src,['AI'],twice('可以用','AI','模型','先试'))
    assert result==[dict(cue='s1',before=src[0]['text'],after='可以用AI模型，先试。',terms=['AI'])]
    assert src==previous


def test_abstain_from_unrelated_single_syllable_or_subword():
    for wrong,heard,terms in [('我爱这个模型','我AI这个模型',['AI']),
                              ('这些paid工具','这些pAId工具',['AI']),
                              ('问us这个词','问US这个词',['US']),
                              ('把A，I写下来','把AI写下来',['AI'])]:
        assert not suggest_fixes(rows(wrong),terms,twice(heard),supported_aliases={'爱':'AI'})


def test_term_correction_needs_unique_name_and_sound(monkeypatch):
    from backend.services import caption_term_correction as mod
    monkeypatch.setattr(mod,'syllable',lambda ch: 'chen' if ch in '辰晨宸' else ch)
    src=rows('联系清晨科技，下午开会。')
    rec=twice('联系','清辰科技','下午开会')
    found=suggest_fixes(src,['清辰科技'],rec)
    assert found and found[0]['after']=='联系清辰科技，下午开会。'
    assert not suggest_fixes(src,['清辰科技','清宸科技'],rec)
    assert not suggest_fixes(src,['清辰科技','清晨科技'],rec)
    assert not suggest_fixes(src,['清辰科技'],twice('联系','清晨科技','下午开会'))


def test_reject_hinted_only_wrong_time_lone_token_or_low_confidence():
    src=rows('这里用诶爱举例')
    text=['这里用','AI','举例']
    for reads in ([read(text,hinted=True),read(text,hinted=True)],
                  [read(text),read(['这里用','爱','举例'],hinted=True)],
                  [read(text),read(text,prob=.42)], [read(text),read(text,shift=.65)]):
        assert not suggest_fixes(src,['AI'],reads)
    assert not suggest_fixes(rows('诶爱'),['AI'],twice('AI'))


def test_preserve_edits_numbers_negation_and_ambiguity():
    r=twice('这里用','AI','举例')
    assert not suggest_fixes(rows('这里用诶爱举例',original_text='这里用其他举例'),['AI'],r)
    for s,canonical,wrong in [('公司不减仓','减仓','不减仓'),('支付十二万元','十一万','十二万')]:
        assert not suggest_fixes(rows(s),[canonical],twice(s.replace(wrong,canonical)),supported_aliases={wrong:canonical})
    assert not suggest_fixes(rows('今天写A I和 A I'),['AI'],twice('今天写','AI','和','AI'))


def test_never_join_evidence_from_other_cue_or_modify_neighbour():
    src=[*rows('今天讲诶爱模型'),dict(id='s2',start=3,end=6,text='今天讲AI模型')]
    words=[dict(text='今天讲',start=3,end=3.6,prob=.96),dict(text='AI',start=3.6,end=4.15,prob=.98),
           dict(text='模型',start=4.2,end=5.,prob=.95)]
    assert not suggest_fixes(src,['AI'],[words,words])


def test_short_caption_can_borrow_two_adjacent_cues_but_not_cross_scene_or_gap():
    src=[dict(id=str(i),start=i,end=i+.98,text=w) for i,w in enumerate(['接下来谈','诶爱','模型选择'])]
    r=twice('接下来谈','AI','模型选择')
    expected=[dict(cue='1',before='诶爱',after='AI',terms=['AI'])]
    assert suggest_fixes(src,['AI'],r)==expected
    assert not suggest_fixes(src[:2],['AI'],r)
    src[0]['end']-=.8
    assert not suggest_fixes(src,['AI'],r)


def test_possible_aunt_mishearing_needs_independent_technical_context_and_both_readings():
    src=rows('我们训练阿姨模型。')
    rec=twice('我们训练','AI','模型')
    found=suggest_fixes(src,['AI'],rec)
    assert found and found[0]['after']=='我们训练AI模型。'
    assert not suggest_fixes(src,['AI'],[read(['我们训练','阿姨','模型']),rec[1]])


@pytest.mark.parametrize('literal', ['我家阿姨模型做得好。','请阿姨照顾家里。','阿姨，模型跑完了。','阿姨也在研究模型。'])
def test_never_change_literal_aunt_even_if_dictionary_alias_and_decodes_say_ai(literal):
    assert not suggest_fixes(rows(literal),['AI'],twice(literal.replace('阿姨','AI')),
                             supported_aliases={'阿姨':'AI'})


def test_aunt_tech_context_across_contiguous_cues_only():
    src=[dict(id=str(i),start=i,end=i+.97,text=t) for i,t in enumerate(('我们训练','阿姨','模型上线'))]
    rec=twice('我们训练','AI','模型上线')
    assert suggest_fixes(src,['AI'],rec)==[dict(cue='1',before='阿姨',after='AI',terms=['AI'])]
    src[0]['text']='请来我家'
    assert not suggest_fixes(src,['AI'],twice('请来我家','AI','模型上线'))
