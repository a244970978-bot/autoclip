"""Read-only identity fence for bounded term review. Hashes still verify bytes in the worker.

Legacy term receipts without this seal must be rechecked in a short window.
Other receipt formats, source files and subtitle revisions are not modified.
"""
import os
import re
import stat

from backend.services.editorial_read_cache import _dir
from backend.services.final_caption_alignment import signature
from backend.services.local_captions import CaptionError


def capture(project):
    """Fingerprint the two regular files relative to the project's actual raw directory."""
    if project.parent.name != 'projects' or not re.fullmatch('[a-f0-9]{32}', project.name):
        raise CaptionError('source_changed')
    stamp = {'version': 1}
    error = 'source_changed'
    try:
        with (_dir(project.parent.parent) as base, _dir('projects', base) as projects,
              _dir(project.name, projects) as folder, _dir('raw', folder) as raw):
            for key, name, error in [('video', 'input.mp4', 'source_changed'), ('subtitle', 'input.srt', 'subtitles_changed')]:
                s = os.stat(name, dir_fd=raw, follow_symlinks=False)
                if not stat.S_ISREG(s.st_mode) or s.st_size <= 0:
                    raise CaptionError(error)
                stamp[key] = signature([s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns])
    except OSError as ex:
        raise CaptionError(error) from ex
    return stamp


def _valid(stamp):
    return (isinstance(stamp, dict) and set(stamp) == {'version', 'video', 'subtitle'}
            and type(stamp['version']) is int and stamp['version'] == 1
            and all(isinstance(stamp[k], str) and re.fullmatch('[0-9a-f]{64}', stamp[k]) for k in ('video', 'subtitle')))


def seal(report, before, after):
    if not _valid(before) or not _valid(after) or before['video'] != after['video']:
        raise CaptionError('source_changed')
    if before['subtitle'] != after['subtitle']:
        raise CaptionError('subtitles_changed')
    result = {k: v for k, v in report.items() if k != 'checksum'}
    result['source_stamp'] = dict(before)
    result['checksum'] = signature(result)
    return result
