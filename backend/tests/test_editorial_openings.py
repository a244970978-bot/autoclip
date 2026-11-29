"""New-policy synthetic regression: a moved opener is a choice, not a ticket to recommendation."""
from copy import deepcopy

import pytest

from backend.services.editorial_finalists import live_order, rank_finalists
from backend.services.editorial_polish import polish_report

TASK = {'version': 1, 'text': '给初次开店的人，剪一个不用看原片也能听懂、听完能学会方法的观点。'}
CHECKS = ('flow', 'meaning', 'opening', 'ending')


def clip(first='a', moved=True):
    texts = ['退货多时先看哪里？', '有人先去改价格。', '先比对尺码表。', '我们核对了退款记录。', '这家店的尺码标错了。']
    cues = [dict(id=f'{first}{i}', text=t, start=3*i, end=3*i+2) for i,t in enumerate(texts)]
    def cut(i,j,role):
        return dict(id=f's{i}', first=cues[i]['id'], last=cues[j]['id'], start=cues[i]['start'], end=cues[j]['end'], role=role)
    evidence = {k: dict(first=cues[i]['id'], last=cues[i]['id'], quote=cues[i]['text'],
                        start=cues[i]['start'], end=cues[i]['end'])
                for k,i in [('claim',2),('support',3),('closing',4)]}
    scenes = [cut(2,2,'hook'),cut(0,1,'body'),cut(3,4,'close')] if moved else [cut(0,4,'close')]
    item=dict(id=first, first=cues[0]['id'], last=cues[-1]['id'], start=0,end=14, scenes=scenes,
              mode='hook_first' if moved else 'source_order', warnings=[], dropped=[],removed_silence=[],
              editorial_review='passed', editorial_checks={'outcome':'hook_accepted' if moved else 'body_accepted',
              'checks':dict.fromkeys(CHECKS,True), 'clean_body_confirmed':True}, selection={'evidence':evidence,
              'audience':'新店','payoff':'先核对退款记录'})
    return cues,item


def run(moved=True, preferred='source_order', reject_hook=False, invalid=False):
    cues,c=clip(moved=moved)
    stages=[]
    def editor(_,p,**kw):
        if p.get('stage')=='opening_compare':
            stages.append('compare')
            assert p['editing_request']==TASK['text']
            cards=p['versions']
            assert len(cards)==2
            assert len({tuple(x for row in version for x in row) for version in cards.values()})==2
            assert all(sorted(x for row in version for x in row)==sorted(p['captions']) for version in cards.values())
            assert set(p['captions'].values())=={v['text'] for v in cues}
            winner=next(k for k,v in cards.items() if v[0][0]==('a0' if preferred=='source_order' else 'a2'))
            return {} if invalid else dict(winner=winner, reason='先点出具体问题，下一句才接得住。')
        assert p['stage']=='review'
        hook=p['edit'][0][0]=='hook'
        stages.append('moved' if hook else 'body')
        return dict.fromkeys(CHECKS,not (reject_hook and hook))
    report={'editing_request':TASK, 'chapters':[c], 'selection':{}}
    return polish_report(report,cues,lambda _:[],editor,None,lambda *_:None)['chapters'][0],stages,cues


@pytest.mark.parametrize('mode',['source_order','hook_first'])
def test_compare_exact_same_reviewed_body_and_accept_either_winner(mode):
    c,stages,_=run(preferred=mode)
    assert stages==['body','moved','compare']
    from backend.services.editorial_openings import valid_opening
    assert c['mode']==mode and c['opening_review']['selected']==mode
    assert c['opening_review']['method']=='compared' and valid_opening(c,TASK)
    assert not valid_opening(c,dict(TASK,text='另一句要求'))
    changed=deepcopy(c);changed['scenes'][0]['end']+=.1
    assert not valid_opening(changed,TASK)
    changed=deepcopy(c);changed['opening_review']['source_hash']='x'
    assert not valid_opening(changed,TASK)
    assert c['editorial_checks']['outcome']==('hook_accepted' if mode=='hook_first' else 'body_accepted')


@pytest.mark.parametrize('kw,method,stages', [
    ({'invalid':True},'comparison_unavailable',['body','moved','compare']),
    ({'reject_hook':True},'no_safe_move',['body','moved']),
    ({'moved':False},'no_safe_move',['body']),
])
def test_do_not_force_unsupported_move_or_invent_comparison(kw,method,stages):
    c,observed,_=run(**kw)
    assert observed==stages
    assert c['mode']=='source_order' and c['opening_review']['method']==method
    assert c['second_pass']['passed'] and c['opening_review']['reason']
    from backend.services.editorial_openings import valid_opening
    assert valid_opening(c,TASK)


def test_finalists_can_prefer_natural_order_requires_all_quotes_and_matching_task():
    a,_,cues=run(preferred='source_order')
    b,_,_=run(preferred='hook_first'); b['id']='other'
    def judge(_,p,**kw):
        assert p['editing_request']==TASK['text'] and p['stage']=='final_compare'
        handles=list(p['cards']); assert len(handles)==2
        for card in p['cards'].values():
            assert set(c['text'] for c in cues).issubset(set(s for part in card['retained'] for s in part))
        key=next(h for h in handles if p['cards'][h]['retained'][0][0]==cues[0]['text'])
        return {'winner':key,'reason':'先给一个能独立理解的问题，结尾用记录回答。'}
    receipt=rank_finalists([b,a],cues,judge,editing_request=TASK)
    assert live_order(receipt,[b,a],editing_request=TASK)==([a,b],'model')
    assert live_order(receipt,[b,a],editing_request=dict(TASK,text='different'))==([b,a],'source_rank')
    assert receipt['reason']



@pytest.mark.parametrize('mode',['source_order','hook_first'])
def test_verified_timeline_reaches_real_player_draft_and_primary_selector(mode):
    from backend.services.local_captions import CaptionWorkspace
    c,_,rows=run(preferred=mode)
    data={'info':{'duration':15}, 'draft':{'aspect':'original','subtitle_style':'clean'},'cues':rows}
    report={'analysis_version':'editorial_v2', 'polish_version':'polish_2','scope':[0,15],
            'chapters':[c],'editing_request':TASK,
            'reading':{'coverage':dict(complete=True, selected_cues=5,read_cues=5,screened_cues=5,
                                       segments_total=1,segments_read=1,segments_screened=1)}}
    draft=CaptionWorkspace._preview_draft(data,report,c)
    assert draft and draft['subtitles'] and len(draft['scenes'])==3
    pick=CaptionWorkspace.primary_pick(data,report)
    assert pick and pick['chapter_id']==c['id'] and pick['eligible_hooks']==(mode=='hook_first')
    report['editing_request']={**TASK,'text':'另一个观众'}
    assert CaptionWorkspace.primary_pick(data,report) is None


def test_unrepresentable_hook_keeps_verified_natural_edit_without_aborting_job():
    c,stages,rows=run(preferred='hook_first')
    c['scenes'][-1]['role']='hook'  # Disconnected / terminal marked fragment is not one movable internal quote.
    seen=[]
    def review(system,p,**opts):
        assert p['stage']=='review';seen.append(p['edit'])
        return dict.fromkeys(CHECKS,True)
    report=dict(editing_request=TASK,chapters=[c],selection={})
    result=polish_report(report,rows,lambda _:[],review,None,lambda *_:None)['chapters'][0]
    assert len(seen)==1 and result['mode']=='source_order'
    assert result['opening_review']['method']=='no_safe_move'


def test_finalist_tie_does_not_invent_an_outright_winner():
    a,_,cues=run()
    b=deepcopy(a);b['id']='other'
    receipt=rank_finalists([a,b],cues,lambda *args,**kw: {'winner':'tie','reason':'不分上下。'},editing_request=TASK)
    assert live_order(receipt,[a,b],editing_request=TASK)==([a,b],'model')
    assert '没有分出高下' in receipt['reason'] and '保留全篇选题顺序' in receipt['reason']
