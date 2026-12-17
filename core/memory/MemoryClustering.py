"""Connected-component clustering for thresholded similarity edges."""


def threshold_components(items, similarity, threshold, interrupted=None):
    parent = list(range(len(items)))
    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for i in range(len(items)):
        if interrupted and interrupted(): return None
        for j in range(i + 1, len(items)):
            if interrupted and interrupted(): return None
            score = similarity(i, j)
            if score is not None and score >= threshold:
                a, b = find(i), find(j)
                if a != b: parent[b] = a
    components = {}
    for i, item in enumerate(items): components.setdefault(find(i), []).append(item)
    return list(components.values())
