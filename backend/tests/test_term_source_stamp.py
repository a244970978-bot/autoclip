"""Local review evidence is invalidated when either on-disk asset changes, even without a UI revision."""
import json
import os
from types import SimpleNamespace

import pytest
from backend.services.local_captions import CaptionError, atomic, digest
from backend.services.final_caption_alignment import signature
from backend.services.term_context_task import checked


@pytest.fixture
def store(tmp_path):
    pid='a'*32; jid='b'*32
    project=tmp_path/'projects'/pid;raw=project/'raw';raw.mkdir(parents=True)
    for name in ('input.mp4','input.srt'):(raw/name).write_bytes(b'fixture bytes')
    folder=project/'metadata'/('job-'+jid);folder.mkdir(parents=True)
    src,sub=(digest(raw/f) for f in ('input.mp4','input.srt'))
    req={'model':'small','revision':1,'items':[{'cue_id':'s1','term':'松林科技'}]}
    job={'id':jid,'kind':'term_context','status':'completed','subtitle_sha256':sub,'term_request':req}
    data={'id':pid,'revision':1,'source_sha256':src,'subtitle_sha256':sub,'jobs':[job]}
    from backend.services.caption_acoustic_revision import MODEL_REVISIONS
    r={'project':pid,'revision':1,'job':jid,'version':2,'model':'small','model_revision':MODEL_REVISIONS['small'],
       'lexicon':signature([['AI'],{}]),'source':src,'sub':sub,'windows':[[0.,10.],[0.,18.]],
       'items':[dict(req['items'][0], sound_hint=None)]}
    def write(value):
        v=dict(value);v['checksum']=signature({k:x for k,x in v.items() if k!='checksum'})
        atomic(folder/'term-context.json',v);job['term_checksum']=v['checksum']
    return project,r,write,lambda:checked(SimpleNamespace(path=lambda _:project),data,jid)


def test_legacy_without_source_identity_cannot_establish_current_files(store):
    _,r,write,read=store;write(r)
    with pytest.raises(CaptionError):read()


@pytest.mark.parametrize('name',['input.mp4','input.srt'])
def test_out_of_band_equal_size_and_mtime_replacement_invalidates_only_review(store,name):
    from backend.services.term_source_stamp import capture,seal
    p,r,write,read=store;before=capture(p);write(seal(r,before,capture(p)))
    assert read()['source_stamp']==before
    original=p/'raw'/name;st=original.stat();other=original.with_suffix('.replacement')
    other.write_bytes(b'fixture CHANG');os.utime(other,ns=(st.st_atime_ns,st.st_mtime_ns));other.replace(original)
    assert st.st_size==original.stat().st_size and st.st_mtime_ns==original.stat().st_mtime_ns
    with pytest.raises(CaptionError):read()
    assert original.read_bytes()==b'fixture CHANG'


def test_stamp_change_during_hearing_cannot_seal_evidence(store):
    from backend.services.term_source_stamp import capture,seal
    p,r,_,_=store;before=capture(p);(p/'raw/input.srt').write_bytes(b'updated subtitles')
    with pytest.raises(CaptionError):seal(r,before,capture(p))
    assert 'source_stamp' not in r


def test_stamp_never_follows_substituted_symlink_or_unexpected_file_type(store):
    from backend.services.term_source_stamp import capture
    p,_,_,_=store;file=p/'raw/input.mp4';file.unlink();file.symlink_to(p/'raw/input.srt')
    with pytest.raises(CaptionError):capture(p)
    file.unlink();file.mkdir()
    with pytest.raises(CaptionError):capture(p)


@pytest.mark.parametrize('replace_during_read', [False, True])
def test_worker_only_publishes_when_both_ends_belong_to_the_same_files(store, replace_during_read):
    """Run the actual worker entry, stubbing just its local model with a synthetic read."""
    import subprocess
    import sys
    from backend.services.term_source_stamp import capture
    p,r,_,_=store
    job={'id':r['job'],'kind':'term_context'}
    data={'id':r['project'],'source_sha256':r['source'],'subtitle_sha256':r['sub']}
    folder=p/'metadata'/('job-'+r['job']); request=folder/'task.json'
    atomic(request,dict(project=data,job=job))
    runner="""
import os
from backend.services import term_context_task
from backend.local_captions_worker import main
def fixture_read(p, data, job, run, **kwargs):
    if os.environ['STAMP_TEST_SWAP']=='yes':
        src=p/'raw/input.mp4'
        same=src.with_name('byte-identical.mp4')
        same.write_bytes(src.read_bytes())
        same.replace(src)
    return {'fixture':True,'checksum':'not-the-final-receipt'}
term_context_task.build=fixture_read
raise SystemExit(main())
"""
    process=subprocess.run([sys.executable,'-B','-c',runner,str(request),str(os.getpid())],
                           env={**os.environ,'AUTOCLIP_DATA_DIR':str(p.parent.parent),
                                'STAMP_TEST_SWAP':'yes' if replace_during_read else 'no'},
                           capture_output=True,timeout=20)
    result=json.loads((folder/'result.json').read_text()); receipt=folder/'term-context.json'
    if replace_during_read:
        assert process.returncode==1 and result['error']=='source_changed' and not receipt.exists()
    else:
        assert process.returncode==0 and result['status']=='completed'
        sealed=json.loads(receipt.read_text())
        assert sealed['source_stamp']==capture(p)
        assert result['term_checksum']==sealed.pop('checksum')==signature(sealed)
