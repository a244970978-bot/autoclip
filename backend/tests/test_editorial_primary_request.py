"""The one-click picker can recommend either opening, but only under its actual review."""
import sys
from types import SimpleNamespace
from unittest.mock import patch

from backend.services.local_captions import CaptionWorkspace


def test_new_request_primary_can_select_a_natural_opening_without_mislabeling_legacy():
    request = {'version': 1, 'text': 'Give a newcomer a complete, useful explanation.'}
    chapter = {'id': 'T03', 'mode': 'source_order', 'second_pass': {'edit_hash': 'aa' * 32}}
    report = {'analysis_version': 'editorial_v2', 'polish_version': 'polish_2',
              'scope': [0, 60], 'chapters': [chapter]}
    project = {'info': {'duration': 60}}
    # These are specifically picker contract tests: approval and ordering are separate services.
    assert CaptionWorkspace.primary_pick(project, report, [chapter]) is None
    fake = SimpleNamespace(valid_opening=lambda candidate, task: candidate is chapter and task == request)
    with patch.dict(sys.modules, {'backend.services.editorial_openings': fake}), patch(
            'backend.services.editorial_finalists.live_order', return_value=([chapter], 'only_eligible')):
        pick = CaptionWorkspace.primary_pick(project, dict(report, editing_request=request), [chapter])
        assert pick and pick['chapter_id'] == 'T03' and pick['basis'] == 'whole_transcript_editor_v2'
        assert pick['eligible_edits'] == 1 and pick['eligible_hooks'] == 0
        fake.valid_opening = lambda *args: False
        assert CaptionWorkspace.primary_pick(project, dict(report, editing_request=request), [chapter]) is None


def test_invalid_or_unknown_request_version_does_not_downgrade_to_old_hook_picker():
    chapter = {'id': 'T01', 'mode': 'hook_first'}
    report = {'analysis_version': 'editorial_v2', 'polish_version': 'polish_2',
              'scope': [0, 60], 'chapters': [chapter]}
    for invalid in (None, {}, {'version': True, 'text': 'test'}, {'version': 2, 'text': 'test'}):
        assert CaptionWorkspace.primary_pick({'info': {'duration': 60}}, dict(report, editing_request=invalid), [chapter]) is None
