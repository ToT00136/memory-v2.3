"""Durable token reservations; uncertain attempts retain their reservation."""
import json
from decimal import Decimal
import sqlite3
import threading
import time
import uuid
from .errors import RouterError


class BudgetLedger:
    def __init__(self, path=':memory:'):
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.RLock()
        self._db.execute('''CREATE TABLE IF NOT EXISTS router_budget(
          id TEXT PRIMARY KEY, principal TEXT NOT NULL, grant_id TEXT NOT NULL,
          reserved INTEGER NOT NULL, consumed INTEGER, state TEXT NOT NULL, created REAL NOT NULL)''')
        self._db.execute('CREATE TABLE IF NOT EXISTS router_usage(id TEXT PRIMARY KEY, context TEXT NOT NULL, usage TEXT, meter TEXT, money TEXT)')
        self._db.commit()

    def reserve(self, principal, grant_id, amount, limit):
        if type(limit) is not int or limit < amount:
            raise RouterError('budget_exhausted', 429)
        with self._lock, self._db:
            self._db.execute('BEGIN IMMEDIATE')
            total = self._db.execute('SELECT COALESCE(SUM(COALESCE(consumed,reserved)),0) FROM router_budget WHERE principal=? AND grant_id=?',
                                     (principal, grant_id)).fetchone()[0]
            if total + amount > limit:
                raise RouterError('budget_exhausted', 429)
            reservation = uuid.uuid4().hex
            self._db.execute('INSERT INTO router_budget VALUES(?,?,?,?,?,?,?)',
                             (reservation, principal, grant_id, amount, None, 'reserved', time.time()))
        return reservation

    def settle(self, reservation, *, consumed=None, unknown=False):
        with self._lock, self._db:
            if consumed is not None:
                if type(consumed) is not int or consumed < 0:
                    consumed = None
            self._db.execute('UPDATE router_budget SET consumed=?,state=? WHERE id=?',
                             (None if unknown else consumed, 'outcome_unknown' if unknown or consumed is None else 'settled', reservation))

    def rows(self):
        with self._lock:
            return [dict(zip(('id','principal','grantId','reserved','consumed','state'), row)) for row in self._db.execute(
                'SELECT id,principal,grant_id,reserved,consumed,state FROM router_budget')]

    def close(self):
        self._db.close()

    def tag(self, reservation, context):
        with self._lock, self._db:
            self._db.execute('INSERT INTO router_usage(id,context) VALUES(?,?)',
                (reservation, json.dumps(context, sort_keys=True)))

    def record_usage(self, reservation, usage):
        from .pricing import dimensions, estimate
        with self._lock, self._db:
            row = self._db.execute('SELECT context FROM router_usage WHERE id=?', (reservation,)).fetchone()
            if row is None:
                return
            context = json.loads(row[0])
            meter = dimensions(usage, context['protocol'])
            money = estimate(meter, context.get('pricing'))
            self._db.execute('UPDATE router_usage SET usage=?,meter=?,money=? WHERE id=?',
                (json.dumps(usage), json.dumps(meter), json.dumps(money), reservation))

    def statistics(self, scope, *, principal=None):
        result = {'scope': scope, 'attempts': 0, 'knownTokens': 0, 'reservedUnknownTokens': 0,
                  'unknownAttempts': 0, 'unpricedAttempts': 0, 'dimensions': {}, 'estimatedCost': [], 'items': []}
        amounts = {}
        with self._lock:
            rows = self._db.execute('SELECT b.principal,b.reserved,b.consumed,b.state,u.context,u.meter,u.money '
                'FROM router_budget b JOIN router_usage u ON u.id=b.id').fetchall()
        for actor, reserved, consumed, state, raw, raw_meter, raw_money in rows:
            context = json.loads(raw)
            if context['scope'] != scope or principal is not None and actor != principal:
                continue
            meter = json.loads(raw_meter) if raw_meter else None
            money = json.loads(raw_money) if raw_money else None
            result['attempts'] += 1
            result['knownTokens'] += consumed or 0
            if consumed is None:
                result['reservedUnknownTokens'] += reserved
                result['unknownAttempts'] += 1
            for name, value in (meter or {}).items():
                result['dimensions'][name] = result['dimensions'].get(name, 0) + value
            if money is not None:
                currency = money['currency']
                amounts[currency] = amounts.get(currency, Decimal(0)) + Decimal(money['amount'])
            elif consumed != 0:
                result['unpricedAttempts'] += 1
            result['items'].append({'principal': actor, 'profile': context['profile'], 'model': context['model'],
                'profileRevision': context['profileRevision'], 'state': state, 'tokens': consumed,
                'reserved': reserved, 'dimensions': meter, 'estimatedCost': money})
        result['estimatedCost'] = [{'currency': c, 'amount': str(a), 'estimated': True} for c, a in sorted(amounts.items())]
        # Totals cover all matching attempts; response detail is bounded.
        result['truncated'] = len(result['items']) > 1000
        result['items'] = result['items'][-1000:]
        return result
