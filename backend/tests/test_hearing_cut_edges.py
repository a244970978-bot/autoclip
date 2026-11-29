"""Synthetic original-time words; no private recordings or model calls."""
import pytest

from backend.services import editorial_hearing as h


def sample(x,y,cut=(10.,12.),*,other=None,second=None,neighbour=False,repeated_opening=False):
    a={'id':'c1','start':10.,'end':12.,'text':'需求核对。'}
    b={'id':'c2','start':18.,'end':20.,'text':'库存够用。'}
    pre=[{'id':'before','start':8.8,'end':10.,'text':'需求。'}] if neighbour else []
    data=dict(id='madeup',source_sha256='a'*64,subtitle_sha256='b'*64,info={'duration':30.},cues=pre+[a,b])
    cuts=[dict(id='a',first='c1',last='c1',start=cut[0],end=cut[1],role='hook'),
          dict(id='b',first='c2',last='c2',start=18.,end=20.,role='close')]
    if repeated_opening:cuts.append(dict(cuts[0],id='repeated',role='body',start=9.5))
    ch=dict(id='T0',mode='hook_first',scenes=cuts,selection={'evidence':{'claim':
            dict(first='c2',last='c2',start=18.,end=20.,quote='库存够用。')}})
    def words(span):
        terms=[('需求',*span),('核对',11.5,11.95),('库存',18.,18.67),('够用',18.8,19.99)]
        if other:terms.append(('需求',*other))
        return [dict(text=k,start=l,end=r,prob=.98) for k,l,r in sorted(terms,key=lambda z:z[1])]
    stream=iter([words((x,y)),words(second or (x,y)),words((x,y)),words((x,y))])
    receipt=h.HearingSession('synthetic',data,None,decoder=lambda a,b:next(stream),terms=[]).audit(
        ch,{'opening':['需求'],'claim':['库存']})
    assert receipt['anchors']['claim']['passed']
    return receipt['anchors']['opening'],receipt,ch,data


@pytest.mark.parametrize('span', [(10.,10.36),(9.9999999,10.36)])
def test_edge_is_inclusive_with_only_clock_roundoff(span):
    opening,_,_,_=sample(*span)
    assert opening['passed']


@pytest.mark.parametrize('span', [(9.65,10.35),(9.96,10.5),(11.63,12.32)])
def test_a_midpoint_cannot_authorize_a_partly_cut_keyword(span):
    opening,_,_,_=sample(*span)
    assert not opening['passed'] and opening['reason']=='keyword_outside_cut'


@pytest.mark.parametrize('span', [(9.40,10.10),(9.83,9.99)])
def test_retained_neighbour_or_shifted_caption_is_not_outside_the_cut_or_proof(span):
    opening,_,_,_=sample(*span,cut=(9.,12.),neighbour=True)
    assert not opening['passed'] and opening['reason']=='keyword_cue_timing'


def test_earlier_utterance_entirely_outside_the_cut_is_not_a_caption_offset():
    opening,_,_,_=sample(9.05,9.4,neighbour=True)
    assert not opening['passed'] and opening['reason']=='keyword_outside_cut'


def test_conflicting_locations_or_passes_cannot_establish_a_definite_edge_reason():
    opening,_,_,_=sample(9.0,9.25,cut=(9.3,12.),second=(9.42,9.78),neighbour=True)
    assert not opening['passed'] and opening['reason'] not in ('keyword_outside_cut','keyword_cue_timing')
    opening,_,_,_=sample(9.0,9.25,cut=(9.3,12.),other=(9.34,9.65),neighbour=True)
    assert not opening['passed'] and opening['reason'] not in ('keyword_outside_cut','keyword_cue_timing')


def test_old_midpoint_receipt_cannot_be_reused_as_new_boundary_evidence():
    _,r,c,d=sample(10.,10.36)
    assert h.valid_hearing(r,c,d)
    r['matcher_revision']=2
    r['checksum']=h.signature({k:v for k,v in r.items() if k!='checksum'})
    assert not h.valid_hearing(r,c,d)

def test_repeated_body_cannot_supply_the_missing_half_of_the_actual_opening():
    opening,_,_,_=sample(9.65,10.35,repeated_opening=True)
    assert not opening['passed'] and opening['reason']=='keyword_outside_cut'


def test_full_keyword_is_not_constructed_by_joining_disjoint_kept_fragments():
    views=[('需求',[(10.22,10.54,.96),(10.83,11.1,.97)])]*2
    assert h._judge('需求',[('需求',10,12)],views,[(10,10.58),(10.81,12)])!='matched'


def test_skipping_an_intervening_spoken_word_must_not_invent_a_keyword():
    rows=[dict(id='c1',start=10.,end=10.5,text='需'),dict(id='c2',start=11.,end=11.45,text='求'),
          dict(id='c3',start=19.,end=20.5,text='核对库存。')]
    data=dict(id='fixture',info={'duration':30.},cues=rows,source_sha256='a'*64,subtitle_sha256='b'*64)
    ch=dict(id='T0',mode='hook_first',scenes=[
        dict(id='a',first='c1',last='c2',start=9.95,end=11.5,role='hook'),
        dict(id='b',first='c3',last='c3',start=19.,end=20.5,role='close')],
        selection={'evidence':{'claim':dict(first='c3',last='c3',start=19.,end=20.5,quote='核对库存。')}})
    ws=[dict(text=t,start=x,end=y,prob=.95) for t,x,y in
        [('需',10.02,10.42),('别',10.58,10.81),('求',11.04,11.38),('核对库存。',19.03,20.4)]]
    r=h.HearingSession('fixture',data,None,decoder=lambda x,y:ws,terms=[]).audit(ch,{'opening':['需求'],'claim':['库存']})
    assert not r['anchors']['opening']['passed']
