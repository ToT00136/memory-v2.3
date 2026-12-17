"""Versioned local feature policy. Remote disclosure is deliberately separate."""
from copy import deepcopy

FEATURES = ('gestalt', 'inertia', 'reflection')


def effective_enabled(policy, feature):
    """The outer switch always wins, including for direct local backend callers."""
    if feature not in FEATURES:
        raise ValueError('unknown feature')
    return policy.get('enabled') is True and policy.get(feature, {}).get('enabled') is True


def normalize_policy(memory):
    if not isinstance(memory, dict):
        raise ValueError('invalid memory policy')
    result = deepcopy(memory)
    if type(result.get('enabled', True)) is not bool:
        raise ValueError('invalid memory enabled')
    result.setdefault('enabled', True)
    for name in FEATURES:
        value = result.get(name, {})
        if not isinstance(value, dict) or type(value.get('enabled', True)) is not bool:
            raise ValueError('invalid feature policy')
        result[name] = {**value, 'enabled': value.get('enabled', True)}
        for key, maximum in (('maxCandidates', 96), ('maxInputs', 96)):
            if key in value and (type(value[key]) is not int or not 1 <= value[key] <= maximum):
                raise ValueError('invalid feature limit')
        if 'maxAgeDays' in value and (type(value['maxAgeDays']) is not int or not 1 <= value['maxAgeDays'] <= 36500):
            raise ValueError('invalid feature lifetime')
    # Local is always available; a remote configuration cannot silently replace it.
    if result['reflection'].get('backend', 'rules') != 'rules':
        raise ValueError('remote reflection requires a separately installed disclosure adapter')
    return result
