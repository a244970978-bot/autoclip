"""Use synthetic spoken words exclusively; a blocked field never becomes an auto-preview."""
import pytest
from backend.services import frozen_term_field as f


def fixture():
    cues=[{'id':f'q{i}','start':float(i),'end':float(i+1),'text':w}
          for i,w in enumerate(['开场','使用','ＧＰＵ','加速','收束'],8)]
    keycue=cues[1:4]
    def win(a,b):
        return {'start':a,'end':b,'hinted':False,'words':[
                {'text':c['text'],'start':c['start']+.1,'end':c['end']-.1,'prob':.96} for c in cues]}
    windows=[win(6.,15.),win(4.,17.)]
    return cues,keycue,[{'start':9.,'end':12.}],windows


def test_local_read_and_original_keyword_gate_still_independent():
    cues,rows,cuts,ws=fixture()
    w=f.inspect_anchor(['ＧＰＵ'],rows,cues,cuts,ws,['ＧＰＵ'])
    assert w['eligible'] and w['stable_script'] and w['reason']=='matched' and w['fixed_terms']==1
    assert w['term_states']['confirmed_here']>=1


def test_nearby_confident_does_not_overrule_wrong_source_or_cut():
    cues,rows,cuts,ws=fixture()
    for a in ws:
        a['words'][2]['text']='图形';a['words'][4]['text']='ＧＰＵ'
    out=f.inspect_anchor(['ＧＰＵ'],rows,cues,cuts,ws,['ＧＰＵ'])
    assert not out['eligible'] and out['term_states'].get('confirmed_here',0)==0
    assert out['stable_script']  # Stability of a different word is not a free pass.


def test_fixed_keyword_absence_is_not_filled_even_if_reads_agree():
    cues,rows,cuts,ws=fixture();out=f.inspect_anchor(None,rows,cues,cuts,ws,[])
    assert out['reason']=='no_fixed_words' and not out['eligible']


@pytest.mark.parametrize('change',['prompt','same_window','outside','negative_duration','unsorted','nan'])
def test_invalid_or_hinted_cached_words_refused(change):
    cues,rows,cuts,ws=fixture()
    if change=='prompt':ws[1]['hinted']=True
    if change=='same_window':ws[1]=ws[0]
    if change=='outside':ws[0]['words'][0]['start']=1
    if change=='negative_duration':ws[0]['words'][2]['end']=8
    if change=='unsorted':ws[0]['words'].reverse()
    if change=='nan':ws[0]['words'][0]['prob']=float('nan')
    with pytest.raises(ValueError):f.inspect_anchor(['ＧＰＵ'],rows,cues,cuts,ws,[])


def test_numbers_and_qualifiers_stay_protected():
    cues,rows,cuts,ws=fixture(); rows[2]['text']='不要加速'
    out=f.inspect_anchor(['ＧＰＵ'],rows,cues,cuts,ws,[])
    assert not out['eligible'] and out['reason']!='matched'


def playable_setup():
    from backend.tests.test_editorial_openings import run,TASK
    from backend.services import editorial_hearing as h
    c,_,rows=run()
    data={'info':{'duration':15},'draft':{'aspect':'original','subtitle_style':'clean'},'cues':rows,
          'source_sha256':'a'*64,'subtitle_sha256':'b'*64}
    report=dict(analysis_version='editorial_v2',polish_version='polish_2',scope=[0,15],selection={},
                editing_request=TASK,chapters=[c],reading={'reused':False,'coverage':dict(complete=True,
                    selected_cues=5,read_cues=5,screened_cues=5,segments_total=1,segments_read=1,segments_screened=1)})
    words={'opening':['退货'],'claim':['尺码表']}
    def read(a,b):
        return [dict(start=q['start']+.1,end=q['end']-.1,text=q['text'],prob=.99) for q in rows
                if a<=q['start']+.1 and q['end']-.1<=b]
    ev={}
    for k,v in h.anchor_rows(c,data).items():
        a,b=v[0]['start'],v[-1]['end']
        wins=[dict(start=x,end=y,hinted=False,words=read(x,y)) for x,y in (
              (max(0,a-2.8),min(15,b+2.3)),(max(0,a-6.1),min(15,b+5.6)))]
        ev[k]=f.inspect_anchor(words[k],v,rows,h._anchor_cuts(c,k,v,data),wins,[])
    r=f.as_hearing(c,data,words,'large-v3',ev)
    assert r['passed']
    return c,data,report,words,r


@pytest.mark.parametrize('semantic_good',[True,False])
def test_fixed_field_can_open_only_after_independent_context(semantic_good):
    from backend.services.editorial_preselection import CONTEXT_KEYS
    from backend.services.local_captions import CaptionWorkspace
    c,d,r,w,a=playable_setup(); stages=[]
    def review(s,p,**kw):
        stages.append(p['stage']);assert p['stage']=='heard_context' and p['keywords']==w
        v=dict.fromkeys(CONTEXT_KEYS,True);v['payoff_supported']=semantic_good
        return dict(v,reason='这些条件需要完整保留。')
    final=f.finish_frozen(r,d,{c['id']:(w,a)},review)
    assert final['chapters'][0]['scenes']==c['scenes'] and stages==['heard_context']
    assert bool(CaptionWorkspace.primary_pick(d,final)) is semantic_good


def test_missing_locked_keys_do_not_generate_new_words_or_cuts():
    c,d,r,w,a=playable_setup()
    def no_generation(*args,**kw):pytest.fail('must not ask a model for new words, edit or winner')
    out=f.finish_frozen(r,d,{c['id']:(None,None)},no_generation)
    assert out['hearing_summary']==dict(attempted=1,qualified=0,audio_passed=0)
    assert out['chapters'][0]['scenes']==c['scenes']


def test_wrong_field_or_model_or_old_receipt_fails_closed():
    from copy import deepcopy
    c,d,r,w,a=playable_setup()
    for wrong in ({}, {'X':(w,a)}, {c['id']:({'opening':['开头'],'claim':['尺码表']},a)},
                  {c['id']:(None,a)},{c['id']:(w,dict(a,model='small'))}):
        with pytest.raises(ValueError):f.finish_frozen(deepcopy(r),d,wrong,lambda *a,**k:None)


def test_wide_pair_chosen_by_geometry_not_words_or_order():
    cues,rows,cuts,ws=fixture()
    gs=[dict(grid=g,interval=[a,b],hinted=False,words=[]) for g,a,b in (
        ('grid1',5,17),('grid2',7,17),('grid1',8,15),('grid2',12,13))]
    gs[2]['words']=[dict(text='目标',start=9,end=10,prob=1)]
    for items in (gs,list(reversed(gs))):
        pair=f.covering_pair(rows,items,20)
        assert [z['start'] for z in pair]==[5,7] and all(not z['words'] for z in pair)
    assert f.covering_pair(rows,gs[:1],20) is None
    assert f.covering_pair(rows,[gs[0],dict(gs[0],grid='grid2')],20) is None


def test_live_hearing_reports_project_name_without_extra_decode_or_remote_call():
    from backend.tests.test_editorial_hearing import fixture
    from backend.services import editorial_hearing as h
    d,c,words,kw=fixture();calls=[]
    def decode(a,b):
        calls.append((a,b))
        return [q for q in words if a<=q['start'] and q['end']<=b]
    r=h.HearingSession('synthetic',d,None,decoder=decode,terms=['库存']).audit(c,kw)
    assert len(calls)==4 and r['passed'] and h.valid_hearing(r,c,d,kw)
    out=r['anchors']['opening']['named_context'];assert out['status']=='checked' and out['gate_ok']
    assert [v['status'] for v in out['items']]==['confirmed_here']
    assert r['anchors']['claim']['named_context']['status']=='no_targets'


def test_live_alias_requires_explicit_correction_even_if_background_words_match():
    from backend.tests.test_editorial_hearing import fixture
    from backend.services import editorial_hearing as h
    d,c,words,kw=fixture()
    d['cues'][0]['text']='先核对蓝果库存。';words[0]['text']='先核对蓝果库存。';kw['opening']=['库存','销量']
    r=h.HearingSession('synthetic',d,None,decoder=lambda a,b:[v for v in words if a<=v['start'] and v['end']<=b],
                       terms=['兰果'],aliases={'蓝果':'兰果'}).audit(c,kw)
    assert not r['passed'] and not r['anchors']['opening']['named_context']['gate_ok']
    assert d['cues'][0]['text']=='先核对蓝果库存。'


def test_previous_receipt_does_not_imply_automatic_context_review():
    from backend.tests.test_editorial_hearing import fixture,audition
    from backend.services import editorial_hearing as h
    from backend.services.final_caption_alignment import signature
    d,c,w,k=fixture();r=audition(d,c,k,[w,w,w,w])
    for a in r['anchors'].values():a.pop('named_context',None)
    r['checksum']=signature({k:v for k,v in r.items() if k!='checksum'})
    assert h.valid_hearing(r,c,d,k) and all('named_context' not in v for v in r['anchors'].values())


def test_resealed_malformed_new_report_cannot_approve_names():
    from backend.tests.test_editorial_hearing import fixture,audition
    from backend.services import editorial_hearing as h
    from backend.services.final_caption_alignment import signature
    d,c,w,k=fixture();r=audition(d,c,k,[w,w,w,w])
    r['anchors']['opening']['named_context'].update(status='unavailable',total=1,gate_ok=False)
    r['checksum']=signature({k:v for k,v in r.items() if k!='checksum'})
    assert not h.valid_hearing(r,c,d,k)


def test_cross_cue_technical_name_keeps_interval_without_colliding_with_cue_id():
    a=[dict(id='c1',start=6.,end=7.,text='选择蓝'),dict(id='c2',start=7.,end=8.,text='岩超导材料')]
    gs=[dict(start=lo,end=hi,hinted=False,words=[dict(start=6.8,end=7.2,text='蓝岩',prob=.99),
                                                  dict(start=7.21,end=7.6,text='超导',prob=.99)])
         for lo,hi in ((4,10),(3,12))]
    q,_=f.registered_context(a,a,[{'start':6.,'end':8.}],gs,['蓝岩超导'])
    assert q['gate_ok'] and q['items'][0]['source']==[6,8] and q['items'][0]['cue_id']=='c1'


def test_repeated_names_over_display_cap_do_not_become_recommendations():
    rows=[dict(id=str(i),text='名词'+str(i),start=i,end=i+1) for i in range(15)]
    gs=[dict(start=a,end=b,hinted=False,words=[]) for a,b in ((0,16),(0,19))]
    q,_=f.registered_context(rows,rows,[{'start':0,'end':15}],gs,[r['text'] for r in rows])
    assert q['status']=='truncated' and not q['gate_ok'] and len(q['items'])==12 and f.valid_named_context(q)
