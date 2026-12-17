"""Optional injected reflection adapters, explicit disclosure and durable budgets.

No vendor adapters, SDK imports or discovery are provided here. An injected
adapter implements ``generate(request)`` and must honor all request limits at
its provider boundary. Local admission independently validates its response.
"""
from __future__ import annotations

from contextlib import nullcontext
from copy import deepcopy
from decimal import Decimal, InvalidOperation, localcontext
import re
import uuid

from core.memory.CognitiveSupport import canonical, digest

UNCERTAINTY = 'model_inference_unverified'
_FIELDS = {'memoryId', 'content', 'sourceIds', 'sourceReferences', 'basis'}
_SCOPE = {'accountScope', 'chatKey', 'subjectId', 'perspective'}
_BUDGET = {'maxCalls', 'maxChars', 'maxTokens', 'maxCost', 'maxInputChars',
           'maxOutputChars', 'maxOutputTokens', 'maxCallCost', 'currency'}
_MAX_INT = 2 ** 63 - 1


class ReflectionBackendError(ValueError):
    """A safe, fail-closed error without provider exceptions or source text."""


def initialize_schema(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS reflection_backend_usage(
      id TEXT PRIMARY KEY, calls INTEGER NOT NULL, chars INTEGER NOT NULL,
      tokens INTEGER NOT NULL, cost TEXT NOT NULL, stopped INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS reflection_backend_reservations(
      id TEXT PRIMARY KEY, usage_id TEXT NOT NULL,
      request_digest TEXT NOT NULL);
    """)


def _text(value, name, maximum=800):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ReflectionBackendError('reflection model requires ' + name)
    return value.strip()


def _integer(value, name, *, minimum=0, maximum=_MAX_INT):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ReflectionBackendError('invalid reflection model ' + name)
    return value


def _money(value, name):
    if type(value) not in (int, float, str, Decimal):
        raise ReflectionBackendError('invalid reflection model ' + name)
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ReflectionBackendError('invalid reflection model ' + name) from None
    if not result.is_finite() or result < 0:
        raise ReflectionBackendError('invalid reflection model ' + name)
    return result


def _add_money(left, right):
    # Decimal's process-wide default precision must never round a reservation
    # down and thereby admit a call beyond the configured cost cap.
    exponent = min(left.as_tuple().exponent, right.as_tuple().exponent)
    adjusted = max(left.adjusted(), right.adjusted())
    with localcontext() as context:
        context.prec = max(1, adjusted - exponent + 2)
        context.Emax = max(context.Emax, adjusted + 2)
        context.Emin = min(context.Emin, exponent - 2)
        return left + right


class ReflectionBackendRunner:
    def __init__(self, config=None, backend=None):
        if config is None:
            config = {}
        if not isinstance(config, dict):
            raise ReflectionBackendError('invalid reflection backend config')
        self.config = deepcopy(config)
        self.mode = self.config.get('backend', 'rules')
        if self.mode not in ('rules', 'model'):
            raise ReflectionBackendError('unsupported reflection backend')
        self.backend = backend
        self.config_digest = None
        self._reservation = None
        if self.mode == 'rules':
            return
        self.vendor = _text(self.config.get('vendor'), 'vendor', 128)
        self.purpose = _text(self.config.get('purpose'), 'purpose')
        sent = self.config.get('dataSent')
        if (not isinstance(sent, dict) or set(sent) != {'scope', 'fields'} or
                not isinstance(sent.get('scope'), dict) or set(sent['scope']) != _SCOPE):
            raise ReflectionBackendError('reflection model requires dataSent fields/scope')
        self.scope = deepcopy(sent['scope'])
        for key in ('accountScope', 'subjectId'):
            if not isinstance(self.scope[key], str) or not re.fullmatch(r'[0-9a-f]{64}', self.scope[key]):
                raise ReflectionBackendError('invalid reflection model dataSent scope')
        if (not isinstance(self.scope['chatKey'], str) or
                not re.fullmatch(r'wechat:(?:private|group):[0-9]+', self.scope['chatKey']) or
                self.scope['perspective'] not in ('self', 'user', 'third-person', 'hypothetical')):
            raise ReflectionBackendError('invalid reflection model dataSent scope')
        fields = sent['fields']
        if (not isinstance(fields, list) or not fields or
                any(not isinstance(v, str) or v not in _FIELDS for v in fields) or
                len(fields) != len(set(fields)) or not {'memoryId', 'sourceIds'} <= set(fields)):
            raise ReflectionBackendError('invalid reflection model dataSent fields')
        self.fields = sorted(fields)
        budget = self.config.get('budget')
        if not isinstance(budget, dict) or set(budget) != _BUDGET:
            raise ReflectionBackendError('reflection model requires complete budget')
        self.budget = deepcopy(budget)
        for key in ('maxCalls', 'maxChars', 'maxTokens'):
            self.budget[key] = _integer(budget[key], 'budget.' + key)
        for key in ('maxInputChars', 'maxOutputChars', 'maxOutputTokens'):
            self.budget[key] = _integer(budget[key], 'budget.' + key, minimum=1,
                                        maximum=800 if key == 'maxOutputChars' else _MAX_INT)
        self.budget['maxCost'] = _money(budget['maxCost'], 'budget.maxCost')
        self.budget['maxCallCost'] = _money(budget['maxCallCost'], 'budget.maxCallCost')
        if self.budget['maxCallCost'] > self.budget['maxCost']:
            raise ReflectionBackendError('reflection model maxCallCost exceeds maxCost')
        if not isinstance(budget['currency'], str) or not re.fullmatch(r'[A-Z]{3,12}', budget['currency']):
            raise ReflectionBackendError('reflection model requires budget.currency')
        self.config_digest = digest({'vendor': self.vendor, 'purpose': self.purpose,
                                     'dataSent': {'scope': self.scope, 'fields': self.fields},
                                     'currency': budget['currency']})
        if backend is None or not callable(getattr(backend, 'generate', None)):
            raise ReflectionBackendError('reflection model backend is not installed; inject a generate adapter')

    def prepare(self, scope, memories):
        if self.mode != 'model':
            raise ReflectionBackendError('reflection model backend is disabled')
        if scope != self.scope:
            raise ReflectionBackendError('reflection model dataSent scope mismatch')
        if not isinstance(memories, list) or not 1 <= len(memories) <= 8:
            raise ReflectionBackendError('reflection model needs bounded source-backed memories')
        selected = []
        for memory in memories:
            if not isinstance(memory, dict) or any(key not in memory for key in self.fields):
                raise ReflectionBackendError('reflection model declared data field unavailable')
            mid, sources = memory.get('memoryId'), memory.get('sourceIds')
            if (not isinstance(mid, str) or not 1 <= len(mid) <= 128 or
                    not isinstance(sources, list) or not sources or
                    any(not isinstance(s, str) or not 1 <= len(s) <= 128 for s in sources)):
                raise ReflectionBackendError('reflection model needs source-backed memories')
            selected.append({key: deepcopy(memory[key]) for key in self.fields})
        if len({m['memoryId'] for m in selected}) != len(selected):
            raise ReflectionBackendError('duplicate reflection model memory IDs')
        request = {'vendor': self.vendor, 'purpose': self.purpose,
                   'scope': deepcopy(self.scope), 'memories': selected,
                   'limits': {'maxInputChars': self.budget['maxInputChars'], 'maxInputTokens': 0,
                              'maxOutputChars': self.budget['maxOutputChars'],
                              'maxOutputTokens': self.budget['maxOutputTokens'],
                              'maxCost': str(self.budget['maxCallCost']),
                              'currency': self.budget['currency']}}
        try:
            # One UTF-8 byte per token is deliberately conservative and requires
            # no vendor tokenizer. Include all metadata in the input envelope.
            while True:
                serialized = canonical(request)
                bound = len(serialized.encode('utf-8'))
                if request['limits']['maxInputTokens'] == bound:
                    break
                request['limits']['maxInputTokens'] = bound
        except (TypeError, ValueError, UnicodeError):
            raise ReflectionBackendError('invalid reflection model declared data') from None
        if len(serialized) > self.budget['maxInputChars']:
            raise ReflectionBackendError('reflection model input character limit exceeded')
        return request

    def _check_request(self, request):
        try:
            if request != self.prepare(request['scope'], request['memories']):
                raise ReflectionBackendError('reflection model request changed')
        except (KeyError, TypeError, AttributeError):
            raise ReflectionBackendError('invalid reflection model request') from None

    def reserve(self, db, request):
        """Caller commits this nonrefundable reservation before invoke()."""
        self._check_request(request)
        row = db.execute('SELECT calls,chars,tokens,cost,stopped FROM reflection_backend_usage WHERE id=?',
                         (self.config_digest,)).fetchone()
        calls, chars, tokens, cost, stopped = tuple(row) if row is not None else (0, 0, 0, '0', 0)
        if stopped:
            raise ReflectionBackendError('reflection model backend stopped after invalid response')
        values = (calls + 1, chars + len(canonical(request)) + self.budget['maxOutputChars'],
                  tokens + request['limits']['maxInputTokens'] + self.budget['maxOutputTokens'],
                  _add_money(Decimal(cost), self.budget['maxCallCost']))
        for amount, key in zip(values, ('maxCalls', 'maxChars', 'maxTokens', 'maxCost')):
            if amount > self.budget[key]:
                raise ReflectionBackendError('reflection model budget exceeded: ' + key)
        db.execute('INSERT INTO reflection_backend_usage VALUES(?,?,?,?,?,0) '
                   'ON CONFLICT(id) DO UPDATE SET calls=excluded.calls,chars=excluded.chars,'
                   'tokens=excluded.tokens,cost=excluded.cost',
                   (self.config_digest, values[0], values[1], values[2], str(values[3])))
        receipt = uuid.uuid4().hex
        request_digest = digest(request)
        db.execute('INSERT INTO reflection_backend_reservations VALUES(?,?,?)',
                   (receipt, self.config_digest, request_digest))
        self._reservation = (db, receipt, request_digest)
        return receipt

    def stop(self, db):
        db.execute('UPDATE reflection_backend_usage SET stopped=1 WHERE id=?', (self.config_digest,))

    def invoke(self, request, *, lock=None):
        with lock if lock is not None else nullcontext():
            self._check_request(request)
            handle, self._reservation = self._reservation, None
            if handle is None:
                raise ReflectionBackendError('reflection model requires an unused committed budget reservation')
            db, reservation, expected_digest = handle
            if db.in_transaction:
                raise ReflectionBackendError('reflection model requires a committed budget reservation')
            row = db.execute('SELECT r.request_digest,u.stopped FROM reflection_backend_reservations r '
                             'JOIN reflection_backend_usage u ON u.id=r.usage_id WHERE r.id=? AND r.usage_id=?',
                             (reservation, self.config_digest)).fetchone()
            if row is None or row[1] or row[0] != expected_digest or digest(request) != expected_digest:
                raise ReflectionBackendError('reflection model budget reservation unavailable')
        try:
            response = self.backend.generate(deepcopy(request))
        except Exception:
            raise ReflectionBackendError('reflection model backend failed; response rejected') from None
        return self._validate(response, request)

    def _validate(self, response, request):
        if not isinstance(response, dict) or set(response) != {'content', 'memoryIds', 'sourceIds', 'uncertainty', 'usage'}:
            raise ReflectionBackendError('invalid reflection model response fields')
        content = response['content']
        if (not isinstance(content, str) or not content.strip() or
                len(content) > request['limits']['maxOutputChars'] or
                response['uncertainty'] != UNCERTAINTY):
            raise ReflectionBackendError('invalid reflection model content or uncertainty label')
        for key, expected in (('memoryIds', {m['memoryId'] for m in request['memories']}),
                              ('sourceIds', {s for m in request['memories'] for s in m['sourceIds']})):
            value = response[key]
            if (not isinstance(value, list) or any(not isinstance(x, str) for x in value) or
                    len(value) != len(set(value)) or set(value) != expected):
                raise ReflectionBackendError('reflection model response has unsourced citations')
        usage = response['usage']
        if not isinstance(usage, dict) or set(usage) != {'inputTokens', 'outputTokens', 'cost'}:
            raise ReflectionBackendError('reflection model response requires usage')
        input_tokens = _integer(usage['inputTokens'], 'usage.inputTokens')
        output_tokens = _integer(usage['outputTokens'], 'usage.outputTokens', minimum=1)
        cost = _money(usage['cost'], 'usage.cost')
        if (input_tokens > request['limits']['maxInputTokens'] or
                output_tokens > request['limits']['maxOutputTokens'] or
                cost > self.budget['maxCallCost']):
            raise ReflectionBackendError('reflection model response exceeded reserved limits')
        return {'content': content.strip(), 'memoryIds': sorted(response['memoryIds']),
                'sourceIds': sorted(response['sourceIds']), 'uncertainty': UNCERTAINTY,
                'usage': {'inputTokens': input_tokens, 'outputTokens': output_tokens, 'cost': str(cost)}}
