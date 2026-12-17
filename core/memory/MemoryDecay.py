"""Time-based relevance decay shared by scoped recall."""
import math


def relevance_decay(age_days, half_life_days, stable=False):
    if stable:
        return 1.0
    return math.exp(-math.log(2) * age_days / half_life_days)
