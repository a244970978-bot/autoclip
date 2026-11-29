"""Synthetic: an unverified moved hook never wins just because two orders were compared."""
from copy import deepcopy
from unittest.mock import patch

import pytest

from backend.services import editorial_hearing_alternate as alternate
from backend.services.editorial_openings import valid_opening
from backend.tests.test_editorial_openings import TASK, run


@pytest.fixture
def sample():
    chapter, _, _ = run(preferred='hook_first')
    opening = dict(passed=False, reads=2, reason='keyword_mismatch')
    claim = dict(passed=True, reads=2, reason='matched')
    audio = dict(passed=False, anchors=dict(opening=opening, claim=claim))
    return chapter, audio


def test_builds_only_the_exact_same_reviewed_speech_in_natural_order(sample):
    chapter, audio = sample
    chapter['preselection_review'] = {'passed': False}
    saved = deepcopy(chapter)
    with patch.object(alternate, '_bound', return_value=True) as bind:
        data = object()
        result = alternate.natural_after_missed_hook(chapter, TASK, audio, data)
        bind.assert_called_once_with(audio, chapter, data)
        assert result is not None and valid_opening(result, TASK)
        assert chapter == saved
        assert result['second_pass']['edit_hash'] == chapter['opening_review']['source_hash']
        assert result['editorial_checks']['outcome'] == 'body_accepted'
        assert result['scenes'][0]['first'] != chapter['scenes'][0]['first']
        assert not result.get('preselection_review')
        assert result['opening_review']['method'] == 'no_safe_move'
        assert result['opening_review']['recovery'] == 'moved_opening_unconfirmed'
        assert result['opening_review']['reason'] != chapter['opening_review']['reason']
        assert alternate.natural_after_missed_hook(result, TASK, audio, data) is None
    def retained(c):
        return sorted(({k:v for k,v in s.items() if k!='role'} for s in c['scenes']),key=lambda s:s['start'])
    assert retained(result) == retained(chapter)


@pytest.mark.parametrize('case', ['stale_audio', 'bad_claim', 'only_one_read', 'unavailable', 'no_keywords',
                                 'src_hash_changed', 'edit_changed', 'other_request', 'passed', 'body_not_vetted'])
def test_no_retry_without_current_stamps_and_positive_claim_evidence(sample, case):
    chapter, audio = sample
    req = TASK
    if case == 'bad_claim': audio['anchors']['claim']['passed'] = False
    elif case == 'only_one_read': audio['anchors']['opening']['reads'] = 1
    elif case == 'unavailable': audio['anchors']['opening']['reason'] = 'audio_unavailable'
    elif case == 'no_keywords': audio['anchors']['opening']['reason'] = 'invalid_keywords'
    elif case == 'src_hash_changed': chapter['opening_review']['source_hash'] = 'a' * 64
    elif case == 'edit_changed': chapter['scenes'][0]['end'] += .1
    elif case == 'other_request': req = dict(TASK, text='用另一种方式选题')
    elif case == 'passed': audio['passed'] = True
    elif case == 'body_not_vetted': chapter['second_pass']['clean_body'] = False
    with patch.object(alternate, '_bound', return_value=case != 'stale_audio'):
        assert alternate.natural_after_missed_hook(chapter, req, audio, {}) is None


def test_real_receipt_binding_rejects_reuse_on_restored_order():
    from backend.services.editorial_hearing import HearingSession, bound_hearing, valid_hearing

    chapter, _, cues = run(preferred='hook_first')
    row = cues[1]  # Different source words from the moved opening.
    chapter['selection']['evidence']['claim'] = {
        'first': row['id'], 'last': row['id'], 'start': row['start'], 'end': row['end'], 'quote': row['text']}
    data = dict(id='test', source_sha256='a'*64, subtitle_sha256='b'*64, cues=cues, info={'duration':15})
    words = [dict(start=c['start']+.1, end=c['end']-.1, text=c['text'], prob=.96) for c in cues]
    # This synthetic decoder reproduces the core, but not the chosen opening keyword.
    words[2]['text'] = '先比对成本表。'
    session = HearingSession('synthetic', data, None, decoder=lambda a,b:words, terms=[])
    audio = session.audit(chapter, {'opening':['尺码表'], 'claim':['改价格']})
    assert bound_hearing(audio, chapter, data) and not valid_hearing(audio, chapter, data)
    restored = alternate.natural_after_missed_hook(chapter, TASK, audio, data)
    assert restored is not None and not bound_hearing(audio, restored, data)
    assert alternate.natural_after_missed_hook(chapter, TASK, audio, dict(data,subtitle_sha256='f'*64)) is None
