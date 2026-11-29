"""No external URLs, model or user data. Verify loader refuses unpinned or missing local files."""
import hashlib
import io

import pytest

from backend.services.local_captions import CaptionError


def fixture(tmp_path):
    folder=tmp_path/'.local/downloads/whisper-large-v3-ct2'
    folder.mkdir(parents=True)
    files=[]
    for n in ('config.json','preprocessor_config.json','tokenizer.json','model.bin','vocabulary.json'):
        body=b'synthetic:'+n.encode()
        f=dict(name=n, bytes=len(body),git_blob_sha1=hashlib.sha1(b'blob '+str(len(body)).encode()+b'\0'+body).hexdigest())
        if n=='model.bin': f['lfs_sha256']=hashlib.sha256(body).hexdigest()
        (folder/n).write_bytes(body);files.append(f)
    return folder,files


def test_missing_or_incomplete_does_not_invoke_constructor(tmp_path,monkeypatch):
    from backend.services import local_hearing_model as m
    folder,files=fixture(tmp_path)
    monkeypatch.setattr(m,'ROOT',tmp_path);monkeypatch.setattr(m,'proposal',lambda:dict(files=files))
    (folder/'tokenizer.json').unlink()
    with pytest.raises(CaptionError,match='model_unavailable'):m.load_large_v3(lambda *a,**k:pytest.fail('remote fallback'))
    (folder/'tokenizer.json').write_bytes(b'x'*files[2]['bytes'])
    with pytest.raises(CaptionError,match='model_changed'):m.verify_large_v3()


def test_secure_local_files_objects_and_no_remote_arg(tmp_path,monkeypatch):
    from backend.services import local_hearing_model as m
    folder,files=fixture(tmp_path)
    monkeypatch.setattr(m,'ROOT',tmp_path);monkeypatch.setattr(m,'proposal',lambda:dict(files=files))
    assert m.verify_large_v3()==folder
    def constructor(path,**kw):
        assert path==str(folder) and kw['local_files_only'] is True and kw['compute_type']=='int8' and kw['device']=='cpu'
        assert kw['files']['tokenizer.json']==b'synthetic:tokenizer.json'
        assert kw['files']['preprocessor_config.json']==b'synthetic:preprocessor_config.json'
        assert kw['files']['model.bin'].read()==b'synthetic:model.bin'
        return 'loaded'
    assert m.load_large_v3(constructor)=='loaded'
    (folder/'extra.json').write_bytes(b'{}')
    with pytest.raises(CaptionError,match='model_changed'):m.verify_large_v3()
    (folder/'extra.json').unlink();target=folder.parent/'external'
    (folder/'model.bin').rename(target);(folder/'model.bin').symlink_to(target)
    with pytest.raises(CaptionError,match='model_changed'):m.verify_large_v3()
    (folder/'model.bin').unlink();target.rename(folder/'model.bin')
    new=folder.parent/'other';folder.rename(new);folder.symlink_to(new,target_is_directory=True)
    with pytest.raises(CaptionError,match='model_changed'):m.verify_large_v3()


def test_versioned_distribution_metadata_and_hearing_optin_only(monkeypatch):
    from backend.services import local_hearing_model as m
    from backend.services.editorial_hearing import HearingSession
    p=m.proposal()
    assert p['total_bytes']==3090835702==sum(f['bytes'] for f in p['files']) and len(p['files'])==5
    assert p['revision']=='edaa852ec7e145841d8ffdb056a99866b5f0a478'
    assert HearingSession('synthetic',{},None,terms=[]).model_name=='small'
    assert HearingSession('synthetic',{},None,terms=[],model_name='large-v3').model_name=='large-v3'
    with pytest.raises(CaptionError,match='model_unavailable'):
        HearingSession('synthetic',{},None,terms=[],model_name='https://provider.invalid')


def test_downloader_route_and_atomic_no_replace_with_synthetic_files(tmp_path):
    from scripts.prepare_hearing_large_v3 import check_url,install_new
    for url in ('http://huggingface.co/a','https://other.invalid/a','https://evil@huggingface.co/a',
                'https://hub.huggingface.co.evil.invalid/a','https://huggingface.co:444/a'):
        with pytest.raises(ValueError):check_url(url)
    assert check_url('https://cas-bridge.xethub.hf.co/a')=='https://cas-bridge.xethub.hf.co/a'
    import sys
    if sys.platform=='darwin':
        source,target=tmp_path/'src',tmp_path/'dest'
        source.mkdir();target.mkdir()
        with pytest.raises(OSError):install_new(source,target)
        target.rmdir();install_new(source,target)
        assert target.is_dir() and not source.exists()


def test_downloader_does_not_open_connection_without_explicit_approval(monkeypatch):
    from scripts import prepare_hearing_large_v3 as script
    monkeypatch.setattr(script,'build_opener',lambda *args:pytest.fail('must not connect'))
    with pytest.raises(ValueError):script.prepare('not-this-revision')


def test_download_size_guard_only_with_synthetic_buffer(tmp_path):
    from scripts.prepare_hearing_large_v3 import fetch_file
    from types import SimpleNamespace
    for index,(body,n,ok) in enumerate([(b'123',3,True),(b'123',2,False),(b'1',3,False)]):
        f=io.BytesIO(body);f.status=200;f.headers={};f.geturl=lambda:'https://huggingface.co/test'
        op=SimpleNamespace(open=lambda *a,**k:f);dest=tmp_path/f'item{index}'
        if ok:
            fetch_file(op,f.geturl(),dest,n);assert dest.read_bytes()==body
        else:
            with pytest.raises(ValueError):fetch_file(op,f.geturl(),dest,n)
