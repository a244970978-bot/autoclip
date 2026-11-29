"""A momentary detection may not create a one-second close-up in the everyday edit."""
from backend.services import postcut_framing as f

def test_rejects_a_flash_and_holds_a_full_captioned_sentence_without_extending_detection():
    rows=[dict(id='a',start=1.,end=2.4,text='先选一个例子，'),dict(id='b',start=2.45,end=4.3,text='再看它怎么变化。'),
          dict(id='c',start=4.55,end=5.5,text='结束。')]
    scene=dict(start=0.,end=6.,tempo=1.)
    def win(a,b,kind='speaker'):return dict(kind=kind,start=a,end=b,punch=2.,focus_x=.6,focus_y=.4)
    # Neither an isolated early/late look nor two separate hits surrounding a gap certify a close-up.
    assert not f.steady_speaker_windows([win(1,2.2),win(2.35,4.3)],rows,scene)
    assert not f.steady_speaker_windows([win(0,1),win(4.4,5.7)],rows,scene)
    assert f.steady_speaker_windows([win(.8,4.5)],rows,scene)==[win(1,4.3)]
    # The already accepted edit speed sets actual screen time.
    assert not f.steady_speaker_windows([win(1,4.4)],rows,dict(scene,start=1.8))
    # No sentence end, do not invent one; object of a longer utterance is not a new opening.
    assert not f.steady_speaker_windows([win(0.,4.3)], [dict(rows[0],text='第一部分'),dict(rows[1],text='第二部分，')],scene)

def test_clip_start_inside_an_utterance_does_not_relabel_its_tail_as_a_sentence():
    rows=[dict(id='a',start=0.,end=1.,text='这个方法，'),dict(id='b',start=1.1,end=4.,text='有前提条件。')]
    s=dict(start=1.05,end=5.,tempo=1.)
    assert not f.steady_speaker_windows([dict(kind='speaker',start=0.,end=3.2,punch=2.,focus_x=.5,focus_y=.5)],rows,s)

def test_worker_uses_explicit_sentence_hold_even_if_job_snapshot_excludes_it(tmp_path,monkeypatch):
    data={'source_sha256':'s','subtitle_sha256':'t','jobs':[],'cues':[dict(id='a',start=0.,end=4.,text='足够长的完整例句。')]}
    scene=dict(id='s',first='a',last='a',start=0,end=4)
    seen=[]
    def shot(video,sc,run,size,**kw):
        seen.append(kw)
        return dict(id='s',start=0.,end=4.,framing_windows=[],**f.WIDE)
    monkeypatch.setattr(f,'analyze_shot',shot)
    chapter=dict(id='T01',scenes=[scene],second_pass={'passed':True,'edit_hash':'fixture'})
    f.write_framing(tmp_path,data,'j',chapter,None,None,steady_sentence=True)
    f.write_framing(tmp_path,data,'j',chapter,None,None)
    assert seen==[{'sentence_rows':data['cues']},{}]
