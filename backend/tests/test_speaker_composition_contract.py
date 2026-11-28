"""The same bounded speaker window is accepted by the preview draft and local encoder."""
import shutil
import subprocess

import pytest
from pydantic import ValidationError

from backend.services.studio.models import FramingWindow, Scene
from backend.services.local_emphasis import animated_filter


def window(kind, factor):
    return dict(kind=kind, start=.5, end=1.5, punch=factor, focus_x=.5, focus_y=.5)


def test_only_speaker_windows_may_use_the_extra_crop():
    for kind, factor in [('speaker',2.4),('group',1.65)]:
        assert FramingWindow.model_validate(window(kind,factor)).punch==factor
    for kind, factor in [('group',1.66),('speaker',2.41)]:
        with pytest.raises(ValidationError):
            FramingWindow.model_validate(window(kind,factor))


def test_wider_speaker_range_survives_draft_roundtrip_and_has_expected_subject_area():
    ff = shutil.which('ffmpeg')
    if not ff:
        pytest.skip('ffmpeg unavailable')
    import numpy as np
    # Synthetic upper-body bounding box takes 1/12 of the original frame.
    # Doubling linear zoom makes its bounding rectangle occupy a third of the destination.
    shot = Scene(id='s',start=27,end=29,framing_windows=[window('speaker',2.)])
    restored = Scene.model_validate(shot.model_dump())
    video='color=black:s=240x120:r=30,drawbox=x=90:y=40:w=60:h=40:c=white:t=fill'
    output=subprocess.check_output([ff,'-v','error','-f','lavfi','-i',video,'-filter_complex',
        animated_filter(restored,240,120)+'[v]','-map','[v]','-frames:v','60','-pix_fmt','gray','-f','rawvideo','pipe:1'])
    pixels=np.frombuffer(output,np.uint8).reshape(60,120,240)
    for frame, target in [(0,1/12),(26,1/3),(59,1/12)]:
        assert (pixels[frame]>128).mean()==pytest.approx(target,abs=.012)
