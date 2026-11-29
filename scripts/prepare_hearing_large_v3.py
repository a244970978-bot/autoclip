"""Manual standalone proposal downloader. Never invoked by the editing application."""
import argparse
from contextlib import ExitStack
import ctypes
import os
from pathlib import Path
import shutil
import sys
import tempfile
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))
from backend.services import local_hearing_model as registry  # noqa: E402

HOSTS={'huggingface.co','cas-bridge.xethub.hf.co','us.aws.cdn.hf.co','cdn-lfs.huggingface.co',
       'cdn-lfs.hf.co','cdn-lfs-us-1.hf.co','cdn-lfs-eu-1.hf.co'}


def check_url(url):
    u=urlsplit(url)
    if (u.scheme!='https' or u.hostname not in HOSTS or u.port not in (None,443)
            or u.username is not None or u.password is not None or u.fragment):
        raise ValueError('unapproved download route')
    return url


class OnlyHub(HTTPRedirectHandler):
    max_redirections=5
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        return super().redirect_request(req,fp,code,msg,headers,check_url(newurl))


def fetch_file(opener,url,path,n):
    request=Request(check_url(url),headers={'Accept-Encoding':'identity','User-Agent':'AutoClip-Local-Model-Preparation/1'})
    with opener.open(request,timeout=75) as response:
        check_url(response.geturl())
        length=response.headers.get('Content-Length')
        if response.status!=200 or (length is not None and int(length)!=n):
            raise ValueError('unexpected length')
        written=0
        with path.open('xb') as out:
            while True:
                chunk=response.read(min(1024*1024,n-written+1))
                if not chunk:break
                written+=len(chunk)
                if written>n:raise ValueError('oversized response')
                out.write(chunk)
            if written!=n:raise ValueError('incomplete response')
            out.flush();os.fsync(out.fileno())


def install_new(src,dest):
    # This proposal targets macOS. Do not silently replace even an empty existing folder.
    if sys.platform!='darwin':raise RuntimeError('unsupported no-replace rename')
    lib=ctypes.CDLL(None,use_errno=True)
    rename=lib.renamex_np
    rename.argtypes=[ctypes.c_char_p,ctypes.c_char_p,ctypes.c_uint32];rename.restype=ctypes.c_int
    if rename(os.fsencode(src),os.fsencode(dest),0x00000004)!=0:
        raise OSError(ctypes.get_errno(),'model directory was not installed')


def prepare(allow):
    manifest=registry.proposal()
    if allow!=manifest['revision']:raise ValueError('explicit approval for this exact revision is required')
    if sys.platform!='darwin':raise RuntimeError('only macOS supported')
    dest=registry._folder()
    if dest.exists() or dest.is_symlink():raise FileExistsError('destination already exists; nothing overwritten')
    dest.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    if shutil.disk_usage(dest.parent).free < manifest['total_bytes']+1024**3:raise OSError('not enough space')
    # No proxies, Hub SDK, netrc, browser storage, cookies, API tokens, or ambient login.
    # Only the fixed files are requested. A new provider/CDN must be reviewed before use.
    opener=build_opener(ProxyHandler({}),OnlyHub())
    src=Path(tempfile.mkdtemp(prefix='.hearing-staging-',dir=dest.parent))
    try:
        base=f"https://huggingface.co/{manifest['repository']}/resolve/{manifest['revision']}"
        for f in manifest['files']:
            fetch_file(opener,f"{base}/{f['name']}",src/f['name'],f['bytes'])
        with ExitStack() as stack:registry._verified(stack,src,manifest['files'])
        install_new(src,dest)
    finally:
        if src.exists():shutil.rmtree(src)
    return manifest['total_bytes']


if __name__=='__main__':
    parser=argparse.ArgumentParser(description='Only run after explicit approval for the five pinned files.')
    parser.add_argument('--approve-revision',required=True)
    args=parser.parse_args()
    try:print(f"Prepared and verified {prepare(args.approve_revision)} bytes for explicit local re-listening.")
    except (ValueError,OSError,RuntimeError) as exc:
        # A redirect can contain a signed public CDN URL; never print it or any response body.
        print(f'Preparation refused or failed ({type(exc).__name__}); no new model activated.',file=sys.stderr)
        sys.exit(1)
