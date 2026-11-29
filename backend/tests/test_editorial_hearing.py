"""Synthetic source-order dates and quotes; no user media or cloud calls."""
import copy

import pytest

from backend.services import editorial_hearing as h


def fixture():
    rows=[dict(id='c1',start=2,end=4,text='先核对库存。'),dict(id='c2',start=4,end=6,text='不能只看销量。'),
          dict(id='c3',start=8,end=10,text='要检查退款记录。'),dict(id='c4',start=10,end=12,text='保留两份证据。')]
    data=dict(id='proj',source_sha256='a'*64,subtitle_sha256='b'*64,cues=rows,info={'duration':20})
    cuts=[dict(id='a',start=1.9,end=6.1,first='c1',last='c2',role='hook'),
          dict(id='b',start=7.9,end=12.1,first='c3',last='c4',role='close')]
    candidate=dict(id='T01',mode='hook_first',scenes=cuts,selection={'evidence':{
        'claim':dict(first='c3',last='c4',quote='要检查退款记录。 保留两份证据。',start=8,end=12)}})
    words=[dict(start=q['start']+.1,end=q['end']-.1,text=q['text'],prob=.96) for q in rows]
    return data,candidate,words,{'opening':['核对库存','销量'],'claim':['退款记录','保留两份证据']}


def audition(data,c,kw,reads):
    return h.HearingSession('synthetic',data,None,decoder=lambda a,b:reads.pop(0),terms=[]).audit(c,kw)


def test_pass_binds_full_hook_key_words_core_source_and_cuts():
    d,c,w,k=fixture();r=audition(d,c,k,[w,w,w,w])
    assert r['passed'] and all(x['reads']==2 and x['passed'] for x in r['anchors'].values())
    assert h.valid_hearing(r,c,d,k)
    assert not h.valid_hearing(r,c,dict(d,subtitle_sha256='c'*64),k)
    assert not h.valid_hearing(r,c,d,dict(k,opening=['销量']))
    a=copy.deepcopy(c);a['scenes'][0]['end']+=.04
    assert not h.valid_hearing(r,a,d,k)
    a=copy.deepcopy(d);a['cues'][0]['text']='先核对出库。'
    assert not h.valid_hearing(r,c,a,k)


@pytest.mark.parametrize('changed,second', [('先核对存款。',False),('先核对存款。',True),('先不核对库存。',False)])
def test_two_neutral_reads_must_support_keywords_and_no_added_negation(changed,second):
    d,c,w,k=fixture();bad=copy.deepcopy(w);bad[0]['text']=changed
    r=audition(d,c,k,[w if second else bad,bad,w,w])
    assert not r['passed'] and not h.valid_hearing(r,c,d)
    assert not r['anchors']['opening']['passed'] and r['anchors']['claim']['passed']
    assert h.bound_hearing(r,c,d,k)


def test_manual_edit_cannot_certify_original_audio_by_itself():
    d,c,w,k=fixture();d['cues'][0]['original_text']='先核对存款。';w[0]['text']='先核对存款。'
    r=audition(d,c,k,[w,w,w,w])
    assert not r['passed'] and r['anchors']['opening']['manual_cues']==1


def test_timed_neighbour_cannot_substitute_requested_keywords_and_failure_is_closed():
    d,c,w,k=fixture();w[0]['start']=.4;w[0]['end']=1.1
    assert not audition(d,c,k,[w,w,w,w])['passed']
    d,c,w,k=fixture();k['claim']=['不存在的词']
    assert not audition(d,c,k,[w,w,w,w])['passed']


@pytest.mark.parametrize('spoken', ['门槛是35元。','门槛是负3.5元。','门槛是3.5倍。'])
def test_number_decimal_sign_and_unit_not_immaterial(spoken):
    d,c,w,k=fixture(); d['cues'][0]['text']='门槛是3.5元。';k['opening']=['门槛','销量']
    w[0]['text']=spoken
    assert not audition(d,c,k,[w,w,w,w])['passed']


def test_refuse_exchanging_quantities_within_one_cue():
    d,c,w,k=fixture();d['cues'][0]['text']='进价是3元，卖价是5元。';k['opening']=['进价','卖价']
    w[0]['text']='进价是5元，卖价是3元。'
    assert not audition(d,c,k,[w,w,w,w])['passed']


def test_natural_first_clause_is_a_real_prefix_not_easy_later_fragment():
    d,c,_,_=fixture();c['mode']='source_order';c['scenes'][0]['role']='body'
    rows=h.anchor_rows(c,d)
    assert [x['id'] for x in rows['opening']]==['c1','c2']
    c['scenes'][1]['last']='c3'
    with pytest.raises(ValueError,match='claim not retained'):h.anchor_rows(c,d)


def test_repeated_poorly_localized_reads_or_absent_audio_never_pass():
    d,c,w,k=fixture()
    for word in w:word['prob']=.16
    r=audition(d,c,k,[w,w,w,w]);assert not r['passed']
    r=audition(d,c,k,[[],[],[],[]]);assert not r['passed'] and r['anchors']['opening']['reads']==0
    assert not h.valid_hearing(dict(r,passed=True),c,d,k)
