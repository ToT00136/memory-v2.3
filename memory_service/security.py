"""Opaque credentials and explicit grants. Request fields never create grants."""
import hashlib
import hmac
import json
import os


class APIError(Exception):
    def __init__(self, status, code, details=None):
        self.status, self.code, self.details = status, code, details
        super().__init__(code)


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def text(value, maximum=256):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum or any(ord(c) < 32 for c in value):
        raise APIError(400, 'invalid_request')
    return value


def content_text(value, maximum=4000):
    """Human text can contain line breaks; identifiers and headers cannot."""
    if (not isinstance(value, str) or not value.strip() or len(value) > maximum
            or any(ord(c) < 32 and c not in '\n\r\t' for c in value)):
        raise APIError(400, 'invalid_request')
    return value


def fields(value, allowed, required=()):
    if not isinstance(value, dict):
        raise APIError(400, 'invalid_request')
    if set(value) - set(allowed):
        raise APIError(400, 'unknown_field')
    if set(required) - set(value):
        raise APIError(400, 'invalid_request')


def integer(value, minimum=0, maximum=2**53-1):
    if type(value) is not int or not minimum <= value <= maximum:
        raise APIError(400, 'invalid_request')
    return value


def strings(value, minimum=1, maximum=32):
    if not isinstance(value, list) or not minimum <= len(value) <= maximum:
        raise APIError(400, 'invalid_request')
    for item in value:
        text(item)
    if len(set(value)) != len(value):
        raise APIError(400, 'invalid_request')
    return value


def scope_key(scope):
    fields(scope, ('tenantId', 'workspaceId', 'namespace'), ('tenantId', 'workspaceId', 'namespace'))
    return tuple(text(scope[k], 128) for k in ('tenantId', 'workspaceId', 'namespace'))


class Credentials:
    def __init__(self, config):
        self.config = config

    def authenticate(self, authorization):
        if not isinstance(authorization, str) or not authorization.startswith('Bearer '):
            raise APIError(401, 'unauthorized')
        supplied = hashlib.sha256(authorization[7:].encode()).digest()
        match = None
        for principal in self.config.get('credentials', []):
            # token is supported for injected test configurations; production uses tokenEnv.
            token = os.environ.get(principal.get('tokenEnv', ''), '') if 'tokenEnv' in principal else principal.get('token', '')
            if token and hmac.compare_digest(supplied, hashlib.sha256(token.encode()).digest()):
                match = principal
        if match is None:
            raise APIError(401, 'unauthorized')
        text(match.get('principalId'))
        return match

    @staticmethod
    def grant(principal, scope, capability, perspective='self'):
        key = scope_key(scope)
        perspective_denied = False
        for grant in principal.get('grants', []):
            if scope_key(grant['scope']) == key and capability in grant.get('capabilities', []):
                if perspective not in grant.get('perspectives', ['self']):
                    perspective_denied = True
                    continue
                strings(grant.get('subjectIds'), maximum=32)
                return grant
        raise APIError(403, 'perspective_denied' if perspective_denied else 'forbidden')
