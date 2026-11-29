"""Integrated editing must not quietly switch decoders for the final cut."""
from types import SimpleNamespace
import json
import pytest

def test_all_three_real_postcut_decoders_share_only_verified_v3(monkeypatch):
    import numpy as np
    from backend.services import local_caption_relisten as notes,final_caption_alignment as clock,caption_term_audio as terms
    from backend.services import local_hearing_model as large,postcut_model as registry
    calls=[]
    class ASR:
        def transcribe(self,*a,**kw):calls.append('listen');return [],None
    def load():calls.append('v3');return ASR()
    def wrong():pytest.fail('unexpected small decode')
    monkeypatch.setattr(large,'load_large_v3',load)
    monkeypatch.setattr(terms,'_load_model',wrong)
    def ff(args,**kw):
        d=float(args[args.index('-t')+1])
        return SimpleNamespace(stdout=np.zeros(round(d*16000),dtype='<f4').tobytes())
    monkeypatch.setattr('backend.utils.ffmpeg_utils.get_ffmpeg_path',lambda:'synthetic-ffmpeg')
    cue={'start':0.,'end':1.,'id':'c','text':'XR','original_text':'XR'}
    draft={'scenes':[dict(id='s',start=0.,end=1.,tempo=1.)]}
    with registry.shared_model():
        notes.relisten(None,[cue],ff,model_name='large-v3')
        assert clock.decode(None,clock.cut_spec(draft['scenes']),ff,model_name='large-v3')==[[],[]]
        terms.decode_term_readings(None,draft,[cue],['XR'],ff,model_name='large-v3')
    assert calls.count('v3')==1 and calls.count('listen')>=5
    with registry.shared_model():
        registry.load('large-v3')
    assert calls.count('v3')==2

def test_v3_missing_or_wrong_model_has_no_fallback(monkeypatch):
    from backend.services import postcut_model as m,local_hearing_model,caption_term_audio
    from backend.services.local_captions import CaptionError
    calls=[]
    def fail():calls.append(1);raise CaptionError('model_changed')
    monkeypatch.setattr(local_hearing_model,'load_large_v3',fail)
    monkeypatch.setattr(caption_term_audio,'_load_model',lambda:pytest.fail('no fallback'))
    with m.shared_model():
        with pytest.raises(CaptionError):m.load('remote')
        with pytest.raises(CaptionError):m.load('large-v3')
    assert calls==[1]

def test_new_job_rejects_model_less_or_mixed_sidecars_but_legacy_result_stays_readable(tmp_path):
    from backend.services import final_caption_alignment as clock,primary_relisten as notes,caption_term_review as terms
    from backend.services.final_caption_alignment import signature
    data=dict(source_sha256='src',subtitle_sha256='sub',jobs=[dict(id='j',pipeline='integrated_v3_1',hearing_model='large-v3')],
              cues=[dict(id='a',start=0.,end=2.,text='sample',original_text='sample')])
    chapter=dict(id='T01',first='a',last='a',scenes=[dict(id='s',start=0,end=2,first='a',last='a')]);scenes=chapter['scenes']
    note=dict(cue='a',before='sample',after='',basis='listen',start=0.,end=2.)
    notes.write_notes(tmp_path,data,'j',chapter,None,None,decode=lambda *_:[note],model_name='large-v3')
    clock.build_review(tmp_path,data,'j',chapter,None,None,decoder=lambda *_:[[(0.,1.,'sample',.99)]]*2,model_name='large-v3')
    terms.build_review(tmp_path,data,'j','T01',{'scenes':scenes},None,None,decoder=lambda *_:[],model_name='large-v3')
    def safe(d):
        return [bool(notes.safe_notes(tmp_path,d,'j','T01',chapter=chapter)),bool(clock.load_review(tmp_path,d,'j','T01',scenes)),bool(terms.load_review(tmp_path,d,'j','T01',scenes))]
    assert safe(data)==[True]*3
    paths=list(tmp_path.glob('*.json'));assert len(paths)==3
    for p in paths:
        obj=json.loads(p.read_text());assert obj.pop('postcut_asr')['name']=='large-v3'
        if 'checksum' in obj:
            obj.pop('checksum');obj['checksum']=signature(obj)
        p.write_text(json.dumps(obj))
    assert safe(data)==[False]*3
    assert safe(dict(data,jobs=[]))==[True]*3
