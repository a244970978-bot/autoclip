"""Synthetic clocks and words only; no private corpus or network provider is used."""
from types import SimpleNamespace as NS
import numpy as np
import pytest


@pytest.fixture(autouse=True)
def simulated_language_on_other_hosts(monkeypatch):
    import sys
    if sys.platform!='darwin':
        from backend.services import caption_glossary, local_emphasis, local_caption_relisten
        monkeypatch.setattr(caption_glossary,'syllable',lambda c:'he' if c in '河禾' else c)
        monkeypatch.setattr(local_emphasis,'simplified',lambda s:s)
        monkeypatch.setattr(local_caption_relisten,'simplified',lambda s:s)


def data():
    scenes=[dict(id='later',start=20,end=22.2,tempo=1.1),dict(id='earlier',start=2,end=4)]
    cues=[dict(id='early',start=2.1,end=3.7,text='第二个概念'),dict(id='partial',start=3.6,end=4.5,text='未完全保留'),
          dict(id='late',start=20.1,end=22,text='看技术'),dict(id='gone',start=10,end=12,text='不在剪序')]
    return {'scenes':scenes}, cues


def test_context_is_final_order_and_no_word_spans_an_edit(monkeypatch):
    from backend.services import caption_term_audio as audio
    draft,cues=data(); seen=[]
    def read(video,spec,clock,run):
        assert [row[1] for row in spec]==[20,2]
        assert clock==[0,2,4]
        return np.concatenate([np.full(32000,.2,dtype=np.float32),np.full(32000,.4,dtype=np.float32)])
    class ASR:
        def transcribe(self,x,**opts):
            seen.append(opts)
            assert opts['language']=='zh' and opts['word_timestamps']
            assert x[0]==pytest.approx(.2) and x[-1]==pytest.approx(.4)
            if len(seen)==1:
                assert opts['condition_on_previous_text'] and not opts.get('initial_prompt')
            else:
                assert 'AI' in opts['initial_prompt']
            words=[NS(start=.2,end=.6,word='AI',probability=np.float32(.90)),
                   NS(start=1.94,end=2.07,word='跨剪口',probability=.90),
                   NS(start=2.1,end=2.35,word='原声',probability=.95)]
            return iter([NS(words=words)]),None
    monkeypatch.setattr(audio,'_load_model',lambda:ASR())
    monkeypatch.setattr(audio,'_read_pcm',read)
    out=audio.decode_term_readings('not-read',draft,cues,['AI'],None)
    assert len(seen)==3 and [n for n,*_ in out]==[0,1]
    assert [[c['id'] for c in cs] for _,cs,_,_ in out]==[['late'],['early']]
    for n,cs,passes,terms in out:
        for words in passes:
            assert [w['text'] for w in words]==(['AI'] if n==0 else ['原声'])
            assert words[0]['start']==pytest.approx(20+.2*1.1 if n==0 else 2.1)
        assert terms==['AI']


def test_empty_and_overlong_do_not_load_models_or_decode(monkeypatch):
    from backend.services import caption_term_audio as audio
    def no(*a,**kw):pytest.fail('must not open media or model')
    monkeypatch.setattr(audio,'_load_model',no);monkeypatch.setattr(audio,'_read_pcm',no)
    draft,cues=data()
    assert audio.decode_term_readings('not-read',draft,cues,[],None)==[]
    with pytest.raises(ValueError):
        audio.decode_term_readings('not-read',{'scenes':[dict(id='s',start=0,end=166)]},cues,['AI'],None)


def test_hint_vocabulary_is_local_bounded_and_not_freeform():
    from backend.services import caption_term_audio as audio
    scoped=audio._scope(['AI','无关组织科技','山河星图科技','山禾星图','任意\n指令','a://host','13600001234'],
                        ['今天提到山禾星图科技'],[])
    assert 'AI' in scoped and '山河星图科技' in scoped
    assert '无关组织科技' not in scoped
    assert not any(x in scoped for x in ['任意\n指令','a://host','13600001234'])


def test_unscoped_scene_never_claims_hinted_review(monkeypatch):
    from backend.services import caption_term_audio as audio
    draft,cues=data();calls=[]
    model=NS(transcribe=lambda wave,**opts:(calls.append(opts) or [],None))
    monkeypatch.setattr(audio,'_load_model',lambda:model)
    monkeypatch.setattr(audio,'_read_pcm',lambda *args:np.zeros(64000,dtype=np.float32))
    result=audio.decode_term_readings('not-read',draft,cues,['别的学院'],None)
    assert len(calls)==1 and len(result)==2
    assert all(not scoped and not hinted for n,rows,[neutral,hinted],scoped in result)


def test_actual_pcm_excludes_unselected_audio_and_orders_by_locked_cut(tmp_path):
    import subprocess
    from backend.services import caption_term_audio as audio
    from backend.services.final_caption_alignment import offsets
    from backend.utils.ffmpeg_utils import get_ffmpeg_path
    import wave
    wav=tmp_path/'fixture.wav'
    def tone(freq,seconds):
        return np.round(7000*np.sin(2*np.pi*freq*np.arange(round(seconds*16000))/16000)).astype('<i2')
    with wave.open(str(wav),'wb') as f:
        f.setnchannels(1);f.setsampwidth(2);f.setframerate(16000)
        f.writeframes(np.concatenate([tone(300,1),tone(650,1),tone(900,1)]).tobytes())
    # Middle 650Hz interval is discarded; return to original start after the 900Hz clip.
    spec=[['late',2.,3.,1.1],['early',0.,1.,1.]]
    timeline=offsets(spec); cmds=[]
    def run(cmd,**kw):
        assert cmd[0]==get_ffmpeg_path() and cmd[-1]=='pipe:1' and 'file,pipe' in cmd
        cmds.append(cmd)
        return subprocess.run(cmd,**kw)
    pcm=audio._read_pcm(wav,spec,timeline,run)
    assert len(pcm)==round(timeline[-1]*16000) and len(cmds)==2
    def pitch(t):
        part=pcm[round(t*16000):round(t*16000)+3200]
        return np.abs(np.fft.rfft(part)).argmax()*5
    assert pitch(.2)==pytest.approx(900,abs=6)
    assert pitch(timeline[1]+.2)==pytest.approx(300,abs=6)
