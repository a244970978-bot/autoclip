"""Only generated non-media bytes and synthetic, timestamped local-decoder responses."""
import copy

import pytest
from backend.services import caption_acoustic_revision as ac
from backend.services.local_captions import CaptionError, digest


def fixture(tmp_path):
    source=tmp_path/'clip';source.write_bytes(b'synthetic unmodified media bytes')
    texts=('其它准备。','今日毛利。','明天出发。','面积是十米。','确认完毕。','锁定帐单。','容易混淆。')
    decoded=('其他准备。','今日净利。','明天出发。','面积是百米。','不要改动。','锁定账单。','容易混淆。')
    rows=[]; words=[]
    for i,(old,new) in enumerate(zip(texts,decoded)):
        a=8.+i*7; b=a+2.; rows.append({'id':f'c{i}','text':old,'original_text':old,'start':a,'end':b})
        words.append({'text':new,'start':a+.02,'end':b-.03,'prob':.91})
    rows[4]['original_text']='确认了吗。'
    data=dict(id='fixture',info={'duration':66.},cues=rows,source_sha256=digest(source),subtitle_sha256='b'*64)
    return source,data,words


def run(tmp_path):
    p,d,ws=fixture(tmp_path);calls=[];events=[]
    def neutral(a,b):
        calls.append((a,b))
        out=[copy.deepcopy(w) for w in ws if a<=w['start']<w['end']<=b]
        if a==35.:
            for w in out:
                if w['text']=='容易混淆。':w['prob']=.25
        return out
    rep=ac.build_revision(p,d,None,progress=lambda *arg:events.append(arg),decoder=neutral,terms=['锁定'])
    return p,d,rep,calls,events


def test_two_grids_original_timing_private_evidence_and_no_silent_changes(tmp_path):
    p,d,r,calls,events=run(tmp_path)
    assert set(calls)==set(sum(ac.windows(66.),[])) and len(calls)==len(set(calls))
    assert events[0]==(0,len(calls)) and events[-1]==(len(calls),len(calls))
    assert ac.valid_revision(r,d)
    assert [i['status'] for i in r['rows'][:6]]==['proposed','review','unchanged','review','protected_manual','review']
    assert r['rows'][0]['after']=='其他准备。' and 'after' not in r['rows'][1]
    assert r['rows'][1]['reason']=='lexical_change_needs_listener'
    assert r['rows'][3]['reason']==r['rows'][5]['reason']=='protected_content'
    assert r['rows'][6]['reason']=='low_confidence'
    for x,old in zip(r['rows'],d['cues']):
        assert (x['start'],x['end'],x['before'])==(old['start'],old['end'],old['text'])
        if x['status'] in ('proposed','unchanged'):
            a,b=x['evidence']['windows']
            assert (a['start'],a['end'])!=(b['start'],b['end'])
            assert a['words'][0]['prob']==.91
    assert digest(p)==d['source_sha256'] and d['cues'][0]['text']=='其它准备。'


def test_wrong_source_empty_decode_abrupt_failure_are_not_completed_jobs(tmp_path):
    p,d,w=fixture(tmp_path)
    with pytest.raises(CaptionError):ac.build_revision(p,dict(d,source_sha256='a'*64),None,decoder=lambda a,b:[],terms=[])
    with pytest.raises(CaptionError):ac.build_revision(p,d,None,decoder=lambda a,b:[],terms=[])
    def cancelled(a,b):raise CaptionError('cancelled')
    with pytest.raises(CaptionError):ac.build_revision(p,d,None,decoder=cancelled,terms=[])


def test_cannot_self_certify_manually_revised_semantic_or_unheard_text(tmp_path):
    _,d,r,_,_=run(tmp_path)
    assert not ac.valid_revision(r,dict(d,subtitle_sha256='f'*64))
    for i in (1,4,6):
        forged=copy.deepcopy(r)
        forged['rows'][i].update(status='proposed',reason='equivalent_written_form',after='自行改写')
        forged['checksum']=ac.signature({k:v for k,v in forged.items() if k!='checksum'})
        assert not ac.valid_revision(forged,d)
    forged=copy.deepcopy(r);bad=forged['rows'][0]['evidence']['windows'][1];bad.update(forged['rows'][0]['evidence']['windows'][0])
    forged['checksum']=ac.signature({k:v for k,v in forged.items() if k!='checksum'})
    assert not ac.valid_revision(forged,d)


def test_overlap_stale_boundaries_and_disagreeing_windows_abstain(tmp_path):
    p,d,ws=fixture(tmp_path);d['cues'][1]['start']=9.
    def neutral(a,b):
        out=[dict(w) for w in ws if a<=w['start']<w['end']<=b]
        if a==15.:
            for w in out:
                if w['text']=='明天出发。':w['text']='明天出差。'
        return out
    r=ac.build_revision(p,d,None,decoder=neutral,terms=[])
    assert all(x['reason']=='overlapping_source_cues' for x in r['rows'][:2])
    assert r['rows'][2]['reason']=='different_readings'
    assert ac.valid_revision(r,d)
    d['cues'][0]['end']+=.01
    assert not ac.valid_revision(r,d)


def test_one_identical_short_window_is_not_two_reads(tmp_path):
    p,d,ws=fixture(tmp_path);d['info']['duration']=10.
    d['cues']=d['cues'][:1]
    def neutral(a,b):return [ws[0]]
    r=ac.build_revision(p,d,None,decoder=neutral,terms=[])
    assert r['coverage']['windows_decoded']==1
    assert r['rows'][0]['reason']=='no_distinct_cover'
