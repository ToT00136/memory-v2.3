"""View-fair selection using local ranks, never uncalibrated cross-view scores."""


def stratified_merge(groups, limit):
    """Round-robin ranked lists, reclaiming shares from exhausted/empty views.

    If all nonempty views have enough rows, counts differ by at most one. When
    limit < nonempty views, representation of all views is impossible; request
    order is the explicit tie-breaker and unrepresented views are reported.
    """
    positions = {view: 0 for view, _ in groups}
    selected = []
    while len(selected) < limit:
        progress = False
        for view, rows in groups:
            index = positions[view]
            if index < len(rows) and len(selected) < limit:
                selected.append({**rows[index], 'viewRank': index + 1, 'mergePosition': len(selected) + 1})
                positions[view] += 1
                progress = True
        if not progress:
            break
    nonempty = [view for view, rows in groups if rows]
    return selected, {
        'policy': 'stratified-round-robin-v1',
        'scoreComparisonAcrossViews': False,
        'availableByView': {view: len(rows) for view, rows in groups},
        'allocatedByView': positions,
        'unrepresentedNonemptyViews': [view for view in nonempty if not positions[view]],
        'limitBelowNonemptyViewCount': limit < len(nonempty),
        'tieBreaker': 'requested perspective order',
    }
