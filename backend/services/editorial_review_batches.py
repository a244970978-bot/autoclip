"""One bounded extension of the same full-read shortlist. Never widen admission criteria."""


def review_batches(initial, reserve, polish):
    first = polish(initial)
    counts = first['hearing_summary']
    if counts['qualified'] or not reserve:
        return first
    following = reserve[0]()
    if not following['chapters']:
        return first
    second = polish(following)
    # No first-round edit passed hearing + context, so the second round's sealed
    # decision already covers every eligible edit. Keep both sets visible for audit.
    return dict(second, chapters=first['chapters'] + second['chapters'], review_rounds=first.get('review_rounds',1)+1,
                hearing_summary={k: counts[k] + second['hearing_summary'][k] for k in counts},
                selection=dict(second['selection'], reviewed=len(first['chapters']) + len(second['chapters'])))
