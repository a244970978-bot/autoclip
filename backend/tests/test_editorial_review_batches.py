from backend.services.editorial_review_batches import review_batches


def report(key, heard, qualified):
    return dict(chapters=[key], hearing_summary=dict(attempted=1, audio_passed=heard, qualified=qualified),
                selection=dict(qualified=18, reviewed=1, eligible=qualified), final_review=dict(order=[key] if qualified else []))


def test_second_round_only_if_all_initial_edits_fail_and_reserve_exists():
    passed = report('T01', 1, 1)
    assert review_batches(passed, [lambda: 1 / 0], lambda r: r) is passed
    failed = report('T01', 0, 0)
    assert review_batches(failed, [], lambda r: r) is failed


def test_same_admission_for_reserve_and_keep_first_failures_not_first_picks():
    failed = report('T01', 1, 0)
    second = report('T13', 1, 1)
    seen = []
    def polish(r):
        seen.append(r)
        return r
    result = review_batches(failed, [lambda: second], polish)
    assert seen == [failed, second] and result['final_review'] == second['final_review']
    assert result['chapters'] == ['T01', 'T13'] and result['selection'] == dict(qualified=18, reviewed=2, eligible=1)
    assert result['hearing_summary'] == dict(attempted=2, audio_passed=2, qualified=1)
    assert not review_batches(failed, [lambda: failed], polish)['final_review']['order']
