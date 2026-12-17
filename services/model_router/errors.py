"""Stable, deliberately content-free router errors."""


class RouterError(Exception):
    def __init__(self, code, status=400, *, retryable=False, outcome_unknown=False, retry_after=0):
        super().__init__(code)
        self.code, self.status = code, status
        self.retryable, self.outcome_unknown = retryable, outcome_unknown
        self.retry_after = retry_after

    def envelope(self, protocol='openai_chat'):
        error = {'type': self.code, 'message': self.code}
        if protocol == 'anthropic_messages':
            return {'type': 'error', 'error': error}
        return {'error': {**error, 'code': self.code}}
