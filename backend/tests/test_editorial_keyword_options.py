from backend.services.editorial_keyword_options import choose,menus
from backend.services.editorial_preselection import _words


def test_offer_source_ids_not_a_model_rewrite_and_never_chop_a_rejected_phrase():
    lines={'opening':[{'text':'先核对库存记录。'}],'claim':[{'text':'库存数量不等于销量。'}]}
    choices=menus(lines)
    assert all(len(s)>=1 for s in choices.values())
    def select(menu,schema):
        assert schema['properties']['claim']['items']['enum']==list(menu['claim'])
        return {k:[next(iter(v))] for k,v in menu.items()}
    r=choose(lines,select)
    assert _words(r,lines)==r and all(r[k][0] in lines[k][0]['text'] for k in r)
    assert choose(lines,lambda *_:{'opening':['凭感觉选'],'claim':['不存在']}) is None
    long='今天这个事情其实有很多地方需要解决'
    assert _words({'opening':[long],'claim':['库存']},{'opening':[{'text':long}],'claim':lines['claim']}) is None


def test_relisten_evidence_outside_crop_is_not_permission():
    from backend.tests.test_editorial_hearing import fixture,audition
    d,c,w,k=fixture()
    # Both wide windows carry the expected phrase before the real cut.
    w[0].update(start=.2,end=.65)
    r=audition(d,c,k,[w,w,w,w])
    assert not r['passed'] and r['anchors']['opening']['reason']=='keyword_outside_cut'
