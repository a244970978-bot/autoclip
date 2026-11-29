"""Synthetic receipt and vocabulary coverage. Do not use IME contents or user media."""
import json

import pytest

from backend.services import caption_term_review as terms


def setup_terms(tmp_path):
    folder = tmp_path/'metadata'/'job-one'; folder.mkdir(parents=True)
    (folder.parent/'ime-term-inbox.json').write_text(json.dumps({'terms':['测试科技','测试科技']}))
    (folder.parent/'glossary.json').write_text(json.dumps({'terms':'仿例公词 => 仿例公司'}))
    data = {'source_sha256':'a'*64, 'subtitle_sha256':'b'*64,
            'cues':[dict(id='s1',start=1,end=2,text='试用A I吧',original_text='试用A I吧')]}
    scenes=[dict(id='cut1',start=.9,end=3)]
    return folder,data,scenes


def test_checked_receipt_is_bound_to_audio_words_cut_and_dictionary(tmp_path):
    folder,data,scenes = setup_terms(tmp_path)
    def decode(video,draft,cues,vocab,run):
        assert vocab[0]=='AI' and '测试科技' in vocab and '仿例公司' in vocab
        return [(0,cues,[[{}],[{}]],['AI'])]
    def check(cues,scoped,readings,*,supported_aliases):
        assert readings[0]['hinted'] is False and readings[1]['hinted'] is True
        return [dict(cue='s1',before='试用A I吧',after='试用AI吧',terms=['AI'])]
    result=terms.build_review(folder,data,'d'*32,'T02',{'scenes':scenes},None,None,decoder=decode,corrector=check)
    assert result['status']=='checked' and result['corrected']==1 and result['checked']==1
    review=terms.load_review(folder,data,'d'*32,'T02',scenes)
    assert review['fixes']==[[0,'s1','试用A I吧','试用AI吧']] and review['token']
    assert terms.load_review(folder,data,'e'*32,'T02',scenes) is None
    assert terms.load_review(folder,data,'d'*32,'T02',[dict(scenes[0],end=2.1)]) is None
    data['cues'][0]['text']='人工修订'
    assert terms.load_review(folder,data,'d'*32,'T02',scenes) is None
    data['cues'][0]['text']='试用A I吧'
    (folder.parent/'glossary.json').write_text(json.dumps({'terms':'别的词'}))
    assert terms.load_review(folder,data,'d'*32,'T02',scenes) is None


def test_unavailable_is_not_confirmed_no_errors_and_clears_prior(tmp_path):
    folder,data,scenes=setup_terms(tmp_path)
    def broken(*args):raise RuntimeError('fixture')
    r=terms.build_review(folder,data,'d'*32,'T02',{'scenes':scenes},None,None,decoder=broken,corrector=None)
    assert r['status']=='unavailable' and r['corrected']==0
    saved=terms.load_review(folder,data,'d'*32,'T02',scenes)
    assert saved['status']=='unavailable' and saved['fixes']==[]


def test_neutral_only_is_not_dual_verified_or_autocorrected(tmp_path):
    folder,data,scenes=setup_terms(tmp_path)
    r=terms.build_review(folder,data,'d'*32,'T02',{'scenes':scenes},None,None,
        decoder=lambda v,d,c,t,r:[(0,c,[[{}],[]],[])],corrector=lambda *a,**kw:pytest.fail())
    assert r['checked']==0 and r['corrected']==0


def test_corrupt_inbox_does_not_read_model_or_block_preview(tmp_path):
    folder,data,scenes=setup_terms(tmp_path)
    (folder.parent/'glossary.json').write_text('{')
    counts=terms.build_review(folder,data,'d'*32,'T02',{'scenes':scenes},None,None,
                              decoder=lambda *_:pytest.fail('no audio for invalid vocabulary'))
    assert counts['status']=='unavailable'
    assert terms.load_review(folder,data,'d'*32,'T02',scenes) is None
