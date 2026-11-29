"""Synthetic: verify speech-token segmentation never changes the protected meaning."""
import pytest

from backend.services.editorial_hearing import _judge, _literals, _view


def judge(ref, tokens, key='门槛', probs=None):
    rows=[dict(start=1,end=9,text=ref)]
    words=[dict(start=1+i*.35,end=1+(i+1)*.35,text=t,prob=probs[i] if probs else .99)
           for i,t in enumerate(tokens)]
    txt,lits=_literals([key],rows,[])
    view=_view(words,rows,rows)
    return _judge(txt,lits,[view,view])


@pytest.mark.parametrize('src,tokens',[
    ('门槛是三点五元',['门槛是','三','点','五','元']),
    ('门槛是二十元',['门槛是','20','元']),
    ('门槛是负三点五元',['门槛是','-','3','.','5','元']),
    ('门槛是一百零二元',['门槛是','102元']),
    ('门槛是百分之三点五',['门槛是','3.5%']),
    ('门槛是二〇二六年',['门槛是','2026年']),
    ('一般来说先核对库存',['通常来说先核对库存']),
    ('非常重视核对库存',['很重视核对库存']),
])
def test_same_clear_number_or_harmless_word_is_not_rejected(src,tokens):
    assert judge(src,tokens,key='库存' if '库存' in src else '门槛')=='matched'


@pytest.mark.parametrize('src,heard',[
    ('门槛是负三点五元','门槛是三点五元'),('门槛是正三点五元','门槛是负三点五元'),
    ('门槛是三点五元','门槛是三十五元'),('门槛是三点五元','门槛是三点五倍'),
    ('门槛是二十三元','门槛是三十二元'),('门槛是百分之三点五','门槛是三点五'),
    ('门槛是三、五元','门槛是三十五元'),('门槛非正常','门槛正常'),('门槛非常规','门槛常规'),
    ('门槛不是三元','门槛是三元'),('门槛是二百三元','门槛是二百零三元'),
    ('门槛是三个','门槛是二个'),('只能保留门槛一','只能保留门槛二'),
    ('门槛是二十元和三十元','门槛是三十元和二十元'),('门槛是三五元','门槛是三十五元'),
    ('门槛是负二百三元','门槛是二百三元'),('门槛是三台','门槛是三家'),
    ('门槛是二十克拉','门槛是二十克'),('门槛是三十多元','门槛是三十元'),
])
def test_never_certify_a_changed_value_or_condition(src,heard):
    assert judge(src,[heard])!='matched'


def test_collapsed_number_retains_its_whole_timed_evidence_and_lowest_probability():
    rows=[dict(start=1,end=5,text='二十元')]
    words=[dict(start=1,end=2,text='二',prob=.9),dict(start=2,end=3,text='十',prob=.19),
           dict(start=3,end=4,text='元',prob=.95)]
    s,ts=_view(words,rows,rows)
    assert s=='20元' and len(s)==len(ts)
    assert ts[:2]==[(1,3,.19),(1,3,.19)] and ts[2]==(3,4,.95)
    assert judge('门槛是二十元',['门槛是','二','十','元'],probs=[.99,.99,.19,.99])!='matched'


def test_numeric_keyword_across_corrected_cue_break_preserves_its_source_span():
    rows=[dict(start=1,end=2,text='门槛是三点'),dict(start=2,end=4,text='五元')]
    txt,ls=_literals(['三点五元'],rows,[])
    assert txt=='门槛是3.5元' and ('3.5元',1,4) in ls
