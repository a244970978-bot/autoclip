"""Address post-edit evidence by candidate within its already validated local job folder."""
import re


def receipt_file(jobdir, cid, name, *, read=False):
    if (not isinstance(cid, str) or not re.fullmatch(r'[TR][0-9]{2}', cid)
            or name not in ('postcut-framing', 'final-caption-clock', 'primary-relisten', 'caption-terms')):
        raise ValueError('invalid candidate receipt')
    if jobdir.is_symlink() or (jobdir.parent.name == 'metadata' and
            (jobdir.parent.is_symlink() or jobdir.parent.parent.is_symlink())):
        raise ValueError('invalid job folder')
    path = jobdir / f'{name}-{cid}.json'
    # Existing single-candidate receipts are read-only. The reader still verifies
    # the source, subtitle, job, clip and its kind-specific evidence. A corrupt
    # candidate receipt (including a dangling symlink) must not revive older data.
    if read and not path.exists() and not path.is_symlink():
        return jobdir / f'{name}.json'
    return path
