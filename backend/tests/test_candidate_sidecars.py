"""One reviewed cut must never inherit or replace another cut's post-processing."""
import pytest


def example():
    cue=dict(id='c1',text='synthetic',original_text='synthetic',start=0.,end=2.)
    scene=dict(id='s',first='c1',last='c1',start=0.,end=2.)
    base=dict(first='c1',last='c1',scenes=[scene],second_pass=dict(passed=True,edit_hash='hash'))
    data=dict(source_sha256='source',subtitle_sha256='subs',cues=[cue],info=dict(width=640,height=360))
    return data,dict(base,id='T01'),dict(base,id='T02')


def test_candidate_receipts_coexist_and_missing_may_read_only_a_bound_legacy_file(tmp_path,monkeypatch):
    from backend.services import postcut_framing as frame, final_caption_alignment as clock, primary_relisten as notes
    from backend.services.candidate_receipts import receipt_file
    data,a,b=example(); draft=dict(scenes=[dict(id='s',start=0.,end=2.,punch=1.)])
    def cfg(video,s,run,size):
        return dict(id='s',start=0.,end=2.,punch=1.32,focus_x=.5,focus_y=.5,framing_windows=[])
    monkeypatch.setattr(frame,'analyze_shot',cfg)
    for ch in [a,b]:
        frame.write_framing(tmp_path,data,'j',ch,None,None)
        clock.build_review(tmp_path,data,'j',ch,None,None,decoder=lambda *args:[[ (.2,1.95,'synthetic',.99) ]]*2)
        notes.write_notes(tmp_path,data,'j',ch,None,None,decode=lambda *_:[
            dict(cue='c1',start=0.,end=2.,before='synthetic',after='',basis='listen')])
        if ch is a:
            # Simulate the exact files written by a release that prepared only its primary.
            for name in ('postcut-framing','final-caption-clock','primary-relisten'):
                receipt_file(tmp_path,'T01',name).rename(tmp_path/(name+'.json'))
            legacy={p:p.read_bytes() for p in tmp_path.glob('*.json')}
    assert all(p.read_bytes()==original for p,original in legacy.items())
    for ch in (a,b):
        assert frame.apply_framing(tmp_path,data,'j',ch,draft)['scenes'][0]['punch']==1.32
        assert clock.load_review(tmp_path,data,'j',ch['id'],draft['scenes'])['clip']==ch['id']
        assert len(notes.safe_notes(tmp_path,data,'j',ch['id']))==1
    stale=dict(b,scenes=[dict(b['scenes'][0],tempo=1.05)])
    assert notes.safe_notes(tmp_path,data,'j','T02',chapter=stale)==[]
    for name in ('postcut-framing','final-caption-clock','primary-relisten'):
        receipt_file(tmp_path,'T01',name).write_text('{}')
    assert frame.apply_framing(tmp_path,data,'j',a,draft)==draft
    assert clock.load_review(tmp_path,data,'j','T01',draft['scenes']) is None
    assert notes.safe_notes(tmp_path,data,'j','T01')==[]


def test_invalid_ids_and_broken_links_do_not_fall_back(tmp_path):
    from backend.services.candidate_receipts import receipt_file
    with pytest.raises(ValueError):
        receipt_file(tmp_path,'../../T01','postcut-framing')
    with pytest.raises(ValueError):
        receipt_file(tmp_path,'T01','../secret')
    p=receipt_file(tmp_path,'T01','postcut-framing')
    p.symlink_to(tmp_path/'missing')
    assert receipt_file(tmp_path,'T01','postcut-framing',read=True)==p


def test_symlink_job_folder_cannot_receive_alternate_receipts(tmp_path):
    from backend.services.candidate_receipts import receipt_file
    real = tmp_path/'other-job'
    real.mkdir()
    link = tmp_path/'linked-job'
    link.symlink_to(real,target_is_directory=True)
    with pytest.raises(ValueError):receipt_file(link,'T01','final-caption-clock')
    assert not list(real.iterdir())
