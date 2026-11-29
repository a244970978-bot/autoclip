"""Local operator-provided official visual. Neither fetch nor publish the brand package."""
from hashlib import sha256
import os
from pathlib import Path
import stat

ROOT = Path(__file__).resolve().parents[2]
ASSET = ROOT / '.local/branding/workbench-brand.png'
OFFICIAL = 'bb6e2004d585690b36c3a6a72c0b0ebf68ed054532fcdf712df33f6506262eb2'

def verified_brand(path=ASSET):
    # Return the verified bytes, not a pathname that may be replaced before FileResponse opens it.
    try:
        if path.parent.is_symlink() or path.parent.parent.is_symlink():
            return None
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,'rb') as f:
            s=os.fstat(f.fileno())
            if not stat.S_ISREG(s.st_mode) or not 0<s.st_size<1024*1024:
                return None
            data=f.read(1024*1024)
        return data if sha256(data).hexdigest()==OFFICIAL else None
    except OSError:
        return None
