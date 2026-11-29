"""Offer a previously reviewed natural order for *new* checks, never for direct recommendation."""

from backend.services.editorial_openings import natural, valid_opening
from backend.services.editorial_polish import reviewed_order_hash
from backend.services.editorial_recut import CHECK_KEYS


def _bound(receipt, chapter, data):
    from backend.services.editorial_hearing import bound_hearing
    return bound_hearing(receipt, chapter, data)


def natural_after_missed_hook(chapter, request, rejected_audio, data):
    """Try once only for an audible but unconfirmed moved opening and a matched claim.

    No generation, trimming or inferred correction here. The caller must audit both anchors
    and context afresh on the returned edit; a failed alternate cannot be promoted.
    """
    if (not isinstance(chapter, dict) or chapter.get('mode') != 'hook_first'
            or not valid_opening(chapter, request) or chapter['opening_review']['method'] != 'compared'
            or chapter.get('editorial_review') != 'passed' or not isinstance(rejected_audio, dict)
            or rejected_audio.get('passed') is not False):
        return None
    checks = chapter.get('editorial_checks', {})
    if (not isinstance(checks, dict) or checks.get('outcome') != 'hook_accepted'
            or not isinstance(checks.get('checks'), dict)
            or any(checks['checks'].get(k) is not True for k in CHECK_KEYS)):
        return None
    anchors = rejected_audio.get('anchors')
    if not isinstance(anchors, dict):
        return None
    opening, claim = anchors.get('opening'), anchors.get('claim')
    if (not isinstance(opening, dict) or not isinstance(claim, dict)
            or opening.get('passed') is not False or claim.get('passed') is not True
            or opening.get('reads') != 2 or claim.get('reads') != 2
            or opening.get('reason') not in ('keyword_mismatch', 'context_mismatch', 'keyword_uncertain')
            or claim.get('reason') != 'matched' or not _bound(rejected_audio, chapter, data)):
        return None

    candidate = natural(chapter)
    digest = reviewed_order_hash(candidate['scenes'])
    prior = chapter['opening_review']
    if digest != prior['source_hash'] or candidate['scenes'][0]['first'] == chapter['scenes'][0]['first']:
        return None
    candidate.pop('preselection_review', None)
    candidate.update(
        second_pass=dict(chapter['second_pass'], edit_hash=digest),
        editorial_checks=dict(checks, outcome='body_accepted'),
        opening_review=dict(version=1, selected='source_order', method='no_safe_move',
                            reason='前置句的关键词未通过原声核对；保留同一篇已剪顺的正文，改用原开头重新复核。',
                            recovery='moved_opening_unconfirmed', rejected_moved_hash=prior['moved_hash'],
                            request_hash=prior['request_hash'], source_hash=digest, moved_hash=None, moved_indices=[]))
    return candidate if valid_opening(candidate, request) else None
