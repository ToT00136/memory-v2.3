"""Reciprocal-rank fusion for lexical and vector candidate orders."""


def reciprocal_rank_fusion(orders, offset=60):
    scores = {}
    for order in orders:
        for rank, item in enumerate(order, 1):
            scores[item["id"]] = scores.get(item["id"], 0.0) + 1 / (offset + rank)
    return scores
