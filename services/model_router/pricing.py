"""Optional administrator price tables. Estimates are not provider invoices."""
from decimal import Decimal, InvalidOperation
import re

from .errors import RouterError

RATES = ('inputPerMillion', 'outputPerMillion', 'cachedInputPerMillion', 'cacheWritePerMillion')


def validate_price(price):
    if price is None:
        return
    try:
        if (not isinstance(price, dict) or set(price) - {'currency', 'revision', *RATES}
                or not re.fullmatch(r'[A-Z]{3}', price['currency'])
                or type(price['revision']) is not int or price['revision'] < 1):
            raise ValueError()
        for key in RATES:
            if key not in price:
                if key in RATES[:2]:
                    raise ValueError()
                continue
            if isinstance(price[key], bool):
                raise ValueError()
            value = Decimal(str(price[key]))
            if not value.is_finite() or value < 0:
                raise ValueError()
    except (ValueError, TypeError, KeyError, InvalidOperation):
        raise RouterError('invalid_price_table', 400) from None


def dimensions(usage, protocol):
    if not isinstance(usage, dict):
        return None
    if protocol == 'openai_chat':
        details = usage.get('prompt_tokens_details') or {}
        if not isinstance(details, dict):
            return None
        cached = details.get('cached_tokens', 0)
        values = [usage.get('prompt_tokens'), usage.get('completion_tokens'), cached, 0]
        if not all(type(v) is int and v >= 0 for v in values) or cached > values[0]:
            return None
        values[0] -= cached
    else:
        values = [usage.get('input_tokens'), usage.get('output_tokens'),
                  usage.get('cache_read_input_tokens', 0), usage.get('cache_creation_input_tokens', 0)]
        if not all(type(v) is int and v >= 0 for v in values):
            return None
    return dict(zip(('input', 'output', 'cachedInput', 'cacheWrite'), values))


def estimate(meter, price):
    if meter is None or price is None:
        return None
    validate_price(price)
    amount = Decimal(0)
    for dimension, rate in zip(('input', 'output', 'cachedInput', 'cacheWrite'), RATES):
        if meter[dimension] and rate not in price:
            return None  # Missing cache price is not silently billed as zero.
        amount += Decimal(meter[dimension]) * Decimal(str(price.get(rate, 0))) / Decimal(1000000)
    return {'currency': price['currency'], 'amount': str(amount), 'priceRevision': price['revision'], 'estimated': True}
