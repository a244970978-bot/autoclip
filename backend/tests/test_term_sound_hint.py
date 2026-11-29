"""Synthetic, invented names; do not mistake a pronunciation match for word confirmation."""
from copy import deepcopy
import sys
import pytest

from backend.services import term_sound_hint as mod

PH = {'星':'xīng','澜':'lán','岚':'lán','蓝':'lán','设':'shè','备':'bèi','览':'lǎn','新':'xīn'}
K='星澜设备'
C={'id':'c','start':8.5,'end':11.0,'text':K}
def word(text,start,end,p=.84):
    return dict(text=text,start=start,end=end,prob=p)
def words(alt=True):return [word('星岚' if alt else '星澜',8.27,8.70),word('设备',8.82,9.43)]
def read(ws,offset=0):return dict(start=2.0+offset,end=15.0+offset,hinted=False,words=deepcopy(ws))
def call(x=None,y=None,term=K,**kw):
    return mod.sound_location_hint(term,C,[read(words() if x is None else x),read(words(False) if y is None else y,1)],**kw)
@pytest.fixture(autouse=True)
def sounds(monkeypatch):monkeypatch.setattr(mod,'_tones',lambda s: tuple(PH.get(ch,ch) for ch in s))
def test_only_a_source_clock_hint_never_a_replacement():
    v=call()
    assert v=={'kind':'same_sound_near_cue','review_only':True,'spelling_confirmed':False,'times':[[8.27,9.43],[8.27,9.43]]}
    assert set(v).isdisjoint(('suggestion','replacement','passed','confirmed'))
    assert call(words(),words())==v
@pytest.mark.parametrize('v', ['XR仪表','星岚','星123','一澜设备','星览设备'])
def test_no_acronym_partial_number_or_different_tone(v):
    assert call(term=v) is None
def test_no_token_slicing_and_no_pause_splicing():
    assert call(x=[word('说星岚',8.1,8.7),word('设备',8.82,9.43)]) is None
    assert call(x=[word('星岚',8.1,8.7),word('设备呀',8.82,9.49)]) is None
    assert call(x=[word('星岚',8.1,8.7),word('设备',9.35,9.7)]) is None
    assert call(x=[word('星岚',8.1,8.7),word('的设备',8.82,9.49)]) is None
def test_duplicate_or_competing_spellings_are_not_seek_evidence():
    assert call(x=words()+[word('星岚设备',12,13)]) is None
    assert call(registered_terms=[K,'星蓝设备']) is None
    assert call(x=words(),y=[word('星蓝设备',8.31,9.43)]) is None
def test_only_the_same_occurrence_fully_retained_at_real_token_edges():
    assert call(y=[word(K,10.01,10.91)]) is None
    assert call(kept_spans=[(8.4,14)]) is None
    assert call(kept_spans=[(8,8.76),(8.77,14)]) is None
    assert call(kept_spans=[(8,14)])['review_only']
    assert call(x=[word('星岚设备',3.1,4.0)],y=[word(K,3.1,4.0)]) is None
def test_low_probability_or_one_common_syllable_is_not_evidence():
    assert call(x=[word('星岚',8.27,8.7,.02),word('设备',8.82,9.43)]) is None
    assert call(x=[word('蓝设备',8.1,9.43)]) is None
    assert call(x=[word('新岚设备',8.1,9.43)]) is None
def test_input_provenance_and_purity():
    w=words();readings=[read(w),read(w,1)];prior=deepcopy(readings)
    assert mod.sound_location_hint(K,C,readings)['review_only'];assert readings==prior
    with pytest.raises(ValueError):mod.sound_location_hint(K,C,[read(w),read(w)])
    readings[1]['hinted']=True
    with pytest.raises(ValueError):mod.sound_location_hint(K,C,readings)
def test_unavailable_pronunciation_is_not_evidence(monkeypatch):
    monkeypatch.setattr(mod,'_tones',lambda s: None);assert call() is None
def test_same_initials_as_an_abbreviation_are_not_spelled_letter_evidence():
    assert call(x=[word('艾克仪表',8.23,9.13)],term='XR仪表') is None

def test_native_mandarin_tones_are_not_stripped(monkeypatch):
    monkeypatch.undo()
    if sys.platform == 'darwin':
        assert mod._tones('桥澜表盘') == mod._tones('桥岚表盘')
        assert mod._tones('桥览表盘') != mod._tones('桥岚表盘')
        assert call()['review_only']
    else:
        assert call() is None

def test_two_exact_readings_cannot_reenter_via_sound_only():
    assert call(words(False),words(False)) is None
