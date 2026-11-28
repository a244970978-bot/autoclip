"""No real material; identical source/preview/SRT clocks from the finished cut."""
from copy import deepcopy
import pytest
from backend.services.local_captions import caption_track

def draft():
    return dict(id='captions',title='synthetic',aspect='landscape',scenes=[
        dict(id='A',start=10.,end=12.,tempo=1.12),dict(id='B',start=1.,end=1.95)])
def test_shared_clock_and_burn_canvas():
    track=caption_track([dict(id='a',start=10.,end=11.,text='demo')],draft(),{'width':360,'height':640})
    assert (track['width'],track['height'])==(1920,1080)
    assert track['scene_offsets']==pytest.approx([0,round(2/1.12*30)/30,round(2/1.12*30)/30+round((1.95-1)*30)/30])
    assert track['output'][0]['end']==pytest.approx(1/1.12)
    d=draft(); d['aspect']='original'
    t=caption_track([],d,{'width':640,'height':360,'rotation':90})
    assert (t['width'],t['height'])==(360,640)
def test_overlapping_source_cues_do_not_race_in_burn_vs_player():
    rows=[dict(id='a',start=10.,end=11.,text='hello'),dict(id='b',start=10.6,end=11.3,text='yes')]
    t=caption_track(rows,draft(),{'width':320,'height':180})
    entries=t['source']; assert all(l['end']<=r['start'] for l,r in zip(entries, entries[1:]))
    for at,expected in [(10.3,['hello']),(10.7,['hello','yes']),(11.2,['yes'])]:
        active=[r for r in entries if r['start']<=at<r['end']]
        assert len(active)==1 and active[0]['text'].splitlines()==expected

def test_final_audio_double_read_changes_only_boundaries_no_words_and_never_other_scene():
    from backend.services.final_caption_alignment import adjustments,cut_spec
    rows=[dict(id='early',start=1,end=2,text='early kept',original_text='early original'),
          dict(id='late',start=10.1,end=11.1,text='alpha beta gamma')]
    ch={'scenes':[dict(id='a',first='late',last='late',start=10.,end=12.),
                  dict(id='b',first='early',last='early',start=1.,end=2.)]}
    spec=cut_spec(ch['scenes'])
    words=[(.22,.42,'alpha',.99),(.42,.66,'beta',.99),(.66,1.2,'gamma',.99),(2.2,2.9,'early kept',.99)]
    a,fix=adjustments({'cues':rows},ch,spec,[words,words])
    assert a==1 and fix==[[0,'late',10.22,11.2]]
    # A changed last word gives no new subtitle or end time; a unique, strong two-token prefix can correct just the start.
    diff=deepcopy(words);diff[2]=(.66,1.2,'gammX',.99)
    assert adjustments({'cues':rows},ch,spec,[diff,words])[1]==[[0,'late',10.22,11.1]]
    cross=[(1.8,2.28,'alpha beta gamma',.99)]
    assert not adjustments({'cues':rows},ch,spec,[cross,cross])[1]
    # Never accept same high-confidence verbatim phrase twice in the same plausible window.
    duplicate=[(.15,.28,'alpha beta gamma',.99),(.30,.8,'alpha beta gamma',.99)]
    assert not adjustments({'cues':rows},ch,spec,[duplicate,duplicate])[1]
