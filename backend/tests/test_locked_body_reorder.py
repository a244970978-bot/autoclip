"""A hook may move vetted media, never silently remove uncaptioned sound at new boundaries."""
import pytest

from backend.services.editorial_recut import CHECK_KEYS, _refine
from backend.services.local_reassembly import build_candidate


def union(spans):
    result = []
    for a,b in sorted(spans):
        if result and a == result[-1][1]:
            result[-1] = (result[-1][0],b)
        else:
            result.append((a,b))
    return result


@pytest.mark.parametrize('quiet', [[], [(6.65,7.75), (14.65,15.75)]])
def test_hook_tiles_the_locked_audio_exactly_including_retained_gaps(quiet):
    texts = ['先看这家店的售后记录。','小组按商品分了类。','有人以为要改价格。',
             '关键是先核对尺码表。','团队找来实物比对。','两份记录指向同一栏。',
             '随后他们修订了标注。','这就是本次排查的结果。']
    cues = [dict(id=f'c{i}', text=t, original_text=t, start=4*i, end=4*i+2.5) for i,t in enumerate(texts)]
    duration = 32
    ids = {c['id']:i for i,c in enumerate(cues)}
    continuous = build_candidate({'topic':['c0','c7'],'title':'合成案例'}, cues, [], duration)
    evidence = {key: {'first': f'c{n}','last':f'c{n}'} for key,n in [('claim',3),('support',5),('closing',7)]}
    item = {'plan':continuous,'appeal':9,'selection':{'evidence':evidence}}
    audited = {}
    def judge(stage, _, payload, schema, max_tokens):
        if stage == 'body':
            return {'drop': []}
        if stage == 'hook':
            return {'hook': ['c3','c3']}
        audited[stage] = payload
        return dict.fromkeys(CHECK_KEYS, True)
    chapter = _refine(item, cues, ids, (0,duration), duration, quiet, judge, verify_body=True, preserve_locked_media=True)
    assert chapter['mode'] == 'hook_first'
    body = audited['body_review']['scene_times']
    retained = [(x[2],x[3]) for x in body]
    moved = [(s['start'],s['end']) for s in chapter['scenes']]
    assert union(moved) == union(retained)
    assert sum(b-a for a,b in moved) == pytest.approx(sum(b-a for a,b in retained))
    assert chapter['removed_silence'] == audited['body_review']['measured_silence_removed']
    assert bool(chapter['removed_silence']) == bool(quiet)
    assert [s['first'] for s in chapter['scenes'] if s['role']=='hook'] == ['c3']

    # Through the second pass too: compare the actual orders and select the natural arm.
    from backend.services.editorial_polish import polish_report
    from backend.services.editorial_openings import valid_opening
    seen = []
    def final_judge(prompt, payload, **kwargs):
        seen.append(payload['stage'])
        if payload['stage'] == 'opening_compare':
            natural = next(k for k,v in payload['versions'].items() if v[0][0]=='c0')
            return {'winner':natural, 'reason':'保留原提问更易理解。'}
        assert payload['stage'] == 'review'
        return dict.fromkeys(CHECK_KEYS, True)
    request = {'version':1, 'text':'合成任务'}
    report = {'editing_request':request, 'chapters':[dict(chapter,id='T01')],'selection':{}}
    final = polish_report(report,cues,lambda _:quiet,final_judge,None,lambda *_:None)['chapters'][0]
    assert seen == ['review','review','opening_compare']
    assert final['mode'] == 'source_order' and valid_opening(final,request)
    assert union([(s['start'],s['end']) for s in final['scenes']]) == union(retained)
