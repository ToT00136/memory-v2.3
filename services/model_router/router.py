"""Optional project-local router; independent of MemoryStore and host state."""
import copy
import hmac
import hashlib
import json
import os
import random
import threading
import time
import uuid
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from .budget import BudgetLedger
from .errors import RouterError
from .protocol import (OPENAI, ANTHROPIC, PROTOCOLS, decode_request, encode_request,
                       decode_response, encode_response)
from .streaming import StreamDecoder, encode_stream, sse
from .transport import Cancellation, HttpTransport, endpoint


SCOPE_KEYS = ('tenantId', 'workspaceId', 'namespace')


def scope_key(scope):
    if not isinstance(scope, dict) or set(scope) != set(SCOPE_KEYS) or not all(isinstance(scope[k], str) and scope[k] for k in SCOPE_KEYS):
        raise RouterError('invalid_scope')
    return tuple(scope[k] for k in SCOPE_KEYS)


class EnvironmentSecrets:
    """No host login/config discovery; only explicitly registered env references."""
    def resolve(self, reference):
        if not isinstance(reference, str) or not reference.startswith('env://'):
            raise RouterError('secret_unavailable', 503)
        value = os.environ.get(reference[6:])
        if not value or '\n' in value or '\r' in value:
            raise RouterError('secret_unavailable', 503)
        return value


@dataclass
class RouterResult:
    status: int
    body: object = None
    stream: object = None
    cancellation: object = None


def configured_disclosure(principal, scope, profile, context):
    """Default trust boundary is administrator configuration, never model JSON.

    Source-bearing requests require an injected online release authority. Static
    grants deliberately do not authorize reuse of Core evidence.
    """
    if context.get('sourceRefs'):
        raise RouterError('disclosure_denied', 403)
    purpose = context.get('purpose', 'host_generation')
    for grant in principal.get('disclosureGrants', []):
        if (grant.get('purpose') == purpose and profile['disclosureDomain'] in grant.get('domains', [])
                and scope_key(scope) in [scope_key(s) for s in grant.get('scopes', [])]
                and type(grant.get('expiresAt')) in (int, float) and grant['expiresAt'] > time.time()
                and isinstance(grant.get('id'), str) and type(grant.get('tokenBudget')) is int):
            return copy.deepcopy(grant)
    raise RouterError('disclosure_denied', 403)


def usage_tokens(usage, protocol):
    if not isinstance(usage, dict):
        return None
    if protocol == OPENAI:
        keys = ('prompt_tokens', 'completion_tokens')
    else:
        # These are separate token dimensions, preserved in raw audit meter.
        keys = ('input_tokens', 'output_tokens')
    if not all(type(usage.get(k)) is int and usage[k] >= 0 for k in keys):
        return None
    total = sum(usage[k] for k in keys)
    if protocol == ANTHROPIC:
        for key in ('cache_creation_input_tokens', 'cache_read_input_tokens'):
            value = usage.get(key, 0)
            if type(value) is not int or value < 0:
                return None
            total += value
    return total


class ModelRouter:
    def __init__(self, config, *, transport=None, secret_provider=None, disclosure_check=None,
                 ledger=None, clock=time.monotonic, sleeper=time.sleep, config_sink=None):
        self.config_sink = config_sink
        self.transport = transport or HttpTransport()
        self.secrets = secret_provider or EnvironmentSecrets()
        self.disclosure_check = disclosure_check or configured_disclosure
        self.ledger = ledger or BudgetLedger()
        self.clock, self.sleeper = clock, sleeper
        self._lock, self._circuits, self.audit = threading.RLock(), {}, []
        self.configure(config)

    def configure(self, config, *, persist=False, validate_only=False):
        candidate = copy.deepcopy(config)
        try:
            if candidate.get('schemaVersion') != 1:
                raise ValueError()
            profiles = {}
            for profile in candidate['profiles']:
                identifier = profile['id']
                for field, maximum in (('displayName', 80), ('notes', 500)):
                    if field in profile and (not isinstance(profile[field], str) or len(profile[field]) > maximum):
                        raise ValueError()
                if identifier in profiles or not isinstance(identifier, str):
                    raise ValueError()
                if profile['protocol'] not in PROTOCOLS or type(profile['revision']) is not int or profile['revision'] < 1:
                    raise ValueError()
                if type(profile.get('enabled', True)) is not bool:
                    raise ValueError()
                if type(profile.get('capabilityRevision')) is not int or profile['capabilityRevision'] < 1:
                    raise ValueError()
                endpoint(profile)
                if not isinstance(profile.get('secretRef'), str) or not profile.get('disclosureDomain'):
                    raise ValueError()
                if profile['protocol'] == ANTHROPIC and not isinstance(profile.get('apiVersion'), str):
                    raise ValueError()
                expected_auth = 'x_api_key' if profile['protocol'] == ANTHROPIC else 'bearer'
                if profile.get('authScheme', expected_auth) != expected_auth:
                    raise ValueError()
                for scope in profile['allowedScopes']:
                    scope_key(scope)
                if not profile['modelMap']:
                    raise ValueError()
                for alias, model in profile['modelMap'].items():
                    from .pricing import validate_price
                    validate_price(model.get('pricing'))
                    if not isinstance(alias, str) or not isinstance(model['upstreamModel'], str):
                        raise ValueError()
                    if not set(model['capabilities']) <= {'text', 'tools', 'stream', 'developer'}:
                        raise ValueError()
                    if any(type(model[k]) is not int or model[k] < 1 for k in ('contextLimit', 'outputLimit')):
                        raise ValueError()
                profiles[identifier] = profile
            routes = {}
            for route in candidate['routes']:
                if route['alias'] in routes or type(route['revision']) is not int or route['revision'] < 1:
                    raise ValueError()
                if not route['candidates'] or any(p not in profiles for p in route['candidates']):
                    raise ValueError()
                if type(route.get('maxAttempts', 1)) is not int or type(route.get('totalDeadlineMs', 60000)) is not int:
                    raise ValueError()
                if route.get('crossProtocol', 'supported_subset_only') != 'supported_subset_only' or route.get('streamingFailover', 'before_first_event_only') != 'before_first_event_only' or route.get('requireDisclosureGrantForEveryCandidate', True) is not True:
                    raise ValueError()
                if not 1 <= route.get('maxAttempts', 1) <= 8 or not 1 <= route.get('totalDeadlineMs', 60000) <= 300000:
                    raise ValueError()
                if set(route.get('retryableStatus', [429, 502, 503, 504])) - {429, 502, 503, 504}:
                    raise ValueError()
                routes[route['alias']] = route
            credential_ids = set()
            for credential in candidate['credentials']:
                if credential.get('id') in credential_ids:
                    raise ValueError()
                credential_ids.add(credential.get('id'))
                if not credential.get('id') or not (credential.get('token') or credential.get('tokenEnv')):
                    raise ValueError()
                for scope in credential['scopes']:
                    scope_key(scope)
                if any(alias not in routes for alias in credential.get('aliases', [])):
                    raise ValueError()
        except (ValueError, KeyError, TypeError, RouterError):
            raise RouterError('invalid_router_configuration', 503) from None
        if validate_only:
            return candidate
        with self._lock:
            if persist and self.config_sink is not None:
                try:
                    self.config_sink(copy.deepcopy(candidate))
                except Exception:
                    raise RouterError('configuration_persistence_failed', 503) from None
            self._config, self._profiles, self._routes = candidate, profiles, routes

    def _authenticate(self, authorization):
        if not isinstance(authorization, str) or not authorization.startswith('Bearer '):
            raise RouterError('unauthorized', 401)
        token, result = authorization[7:], None
        with self._lock:
            credentials = copy.deepcopy(self._config['credentials'])
        for credential in credentials:
            expected = credential.get('token') or os.environ.get(credential.get('tokenEnv', ''))
            if expected and hmac.compare_digest(token.encode(), expected.encode()):
                result = credential
        if result is None or result.get('enabled', True) is not True:
            raise RouterError('unauthorized', 401)
        if result.get('expiresAt', float('inf')) <= time.time():
            raise RouterError('token_expired', 401)
        result['_credential_digest'] = hashlib.sha256(token.encode()).hexdigest()
        return result

    def _current_principal(self, principal, scope, alias):
        # Profile revisions are frozen, but authority is live. A policy reload,
        # token rotation, scope removal or grant revocation cancels new releases.
        with self._lock:
            current = next((copy.deepcopy(c) for c in self._config['credentials'] if c['id'] == principal['id']), None)
        if current is None or current.get('enabled', True) is not True:
            raise RouterError('unauthorized', 401)
        token = current.get('token') or os.environ.get(current.get('tokenEnv', ''))
        if not token or not hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), principal['_credential_digest']):
            raise RouterError('unauthorized', 401)
        if current.get('expiresAt', float('inf')) <= time.time():
            raise RouterError('token_expired', 401)
        self._authorize(current, scope, alias)
        return current

    def _authorize(self, principal, scope, alias=None):
        if scope_key(scope) not in [scope_key(s) for s in principal['scopes']]:
            raise RouterError('forbidden', 403)
        if alias is not None and alias not in principal.get('aliases', []):
            raise RouterError('forbidden', 403)

    def dispatch(self, method, path, headers, body=None, *, context=None, cancellation=None):
        protocol = ANTHROPIC if path == '/v1/messages' else OPENAI
        try:
            normalized = {k.lower(): v for k, v in headers.items()}
            principal = self._authenticate(normalized.get('authorization'))
            if method == 'GET' and path == '/router/v1/session':
                from .management import session_info
                return session_info(self, normalized)
            if 'x-router-scope' in normalized:
                try:
                    scope = json.loads(normalized['x-router-scope'])
                except (ValueError, TypeError):
                    raise RouterError('invalid_scope') from None
            elif len(principal['scopes']) == 1:
                scope = principal['scopes'][0]
            else:
                raise RouterError('invalid_scope')
            self._authorize(principal, scope)
            if path.startswith(('/router/v1/profiles', '/router/v1/routes')) or path in ('/router/v1/usage', '/router/v1/validate-profile'):
                from .management import manage
                return manage(self, method, path, normalized, body, principal, scope)
            if method == 'GET' and path == '/v1/models':
                with self._lock:
                    aliases = [alias for alias in principal.get('aliases', []) if alias in self._routes and any(
                        self._profiles[p].get('enabled', True) and alias in self._profiles[p]['modelMap']
                        and scope_key(scope) in [scope_key(s) for s in self._profiles[p]['allowedScopes']]
                        for p in self._routes[alias]['candidates'])]
                return RouterResult(200, {'object': 'list', 'data': [{'id': a, 'object': 'model', 'owned_by': 'router'} for a in aliases]})
            if method == 'GET' and path == '/router/v1/capabilities':
                if 'admin' not in principal.get('roles', []):
                    raise RouterError('forbidden', 403)
                return RouterResult(200, {'protocolVersion': '1', 'protocols': sorted(PROTOCOLS),
                    'crossProtocol': ['text', 'tools', 'stream'], 'unsupported': ['multimodal', 'thinking', 'server_tools', 'strict_schema', 'multiple_choices'],
                    'sourceDisclosure': 'injected_online_release_authority_required', 'management': 'http_profile_crud_and_configuration_reload',
                    'managementPersistence': 'config_sink' if self.config_sink else 'process_memory', 'billing': 'tokens_and_optional_estimated_currency'})
            if method != 'POST' or path not in ('/v1/chat/completions', '/v1/messages'):
                raise RouterError('resource_unavailable', 404)
            try:
                encoded_size = len(json.dumps(body, allow_nan=False).encode())
            except (ValueError, TypeError):
                raise RouterError('invalid_request') from None
            if encoded_size > 1048576:
                raise RouterError('request_too_large', 413)
            ir = decode_request(body, protocol)
            with self._lock:
                if ir['model'] not in self._routes:
                    raise RouterError('unknown_model_alias', 400)
                route = copy.deepcopy(self._routes[ir['model']])
                profiles = copy.deepcopy(self._profiles)
            self._authorize(principal, scope, ir['model'])
            cancellation = cancellation or Cancellation()
            context = copy.deepcopy(context or {'purpose': 'host_generation'})
            attempts = self._attempts(principal, scope, route, profiles, ir, protocol, context, cancellation)
            if ir['stream']:
                # Prime to propagate errors before committing HTTP headers.
                iterator = self._stream(attempts, ir, protocol, cancellation)
                try:
                    first = next(iterator)
                except StopIteration:
                    raise RouterError('upstream_protocol_error', 502) from None
                def stream():
                    try:
                        yield first
                        yield from iterator
                    finally:
                        iterator.close()
                return RouterResult(200, stream=stream(), cancellation=cancellation)
            return RouterResult(200, self._nonstream(attempts, ir, protocol, cancellation), cancellation=cancellation)
        except RouterError as exc:
            return RouterResult(exc.status, exc.envelope(protocol))
        except (ValueError, TypeError, KeyError, AttributeError):
            return RouterResult(400, RouterError('invalid_request').envelope(protocol))
        except Exception:
            return RouterResult(503, RouterError('router_unavailable', 503).envelope(protocol))

    def _circuit_enter(self, profile, model):
        key = (profile['id'], model)
        with self._lock:
            state = self._circuits.get(key, {'failures': 0, 'until': 0, 'probing': False})
            if state['until'] > self.clock() or state['probing']:
                return False
            if state['failures'] >= profile.get('circuitFailureThreshold', 3):
                state['probing'] = True
            self._circuits[key] = state
        return True

    def _circuit_finish(self, profile, model, failed):
        key = (profile['id'], model)
        with self._lock:
            state = self._circuits.get(key, {'failures': 0, 'until': 0, 'probing': False})
            state['probing'] = False
            state['failures'] = state['failures'] + 1 if failed else 0
            state['until'] = self.clock() + profile.get('circuitCooldownMs', 10000) / 1000 if state['failures'] >= profile.get('circuitFailureThreshold', 3) else 0
            self._circuits[key] = state

    def _attempts(self, principal, scope, route, profiles, ir, protocol, context, cancellation):
        deadline = self.clock() + route.get('totalDeadlineMs', 60000) / 1000
        request_id, attempt_count = uuid.uuid4().hex, 0
        for profile_id in route['candidates']:
            cancellation.check()
            if attempt_count >= route.get('maxAttempts', 1):
                break
            if self.clock() >= deadline:
                raise RouterError('deadline_exceeded', 504)
            profile = profiles[profile_id]
            if not profile.get('enabled', True):
                continue
            if scope_key(scope) not in [scope_key(s) for s in profile['allowedScopes']]:
                raise RouterError('forbidden', 403)
            model = profile['modelMap'].get(ir['model'])
            if model is None:
                raise RouterError('unknown_model_alias')
            required = {'text'} | ({'tools'} if ir['tools'] or any(b['type'] != 'text' for m in ir['messages'] for b in m['content']) else set()) | ({'stream'} if ir['stream'] else set())
            if any(m['role'] == 'developer' for m in ir['messages']):
                if profile['protocol'] != OPENAI:
                    raise RouterError('unsupported_role_semantics')
                required.add('developer')
            if not required <= set(model['capabilities']):
                raise RouterError('unsupported_capability')
            if ir['max_tokens'] > model['outputLimit']:
                raise RouterError('output_limit_exceeded')
            payload = encode_request(ir, profile['protocol'], model['upstreamModel'])
            # A conservative byte reservation is used without a provider tokenizer.
            input_bound = len(json.dumps(payload, ensure_ascii=False).encode('utf-8'))
            reservation_amount = input_bound + ir['max_tokens']
            if reservation_amount > model['contextLimit']:
                raise RouterError('context_limit_exceeded')
            if len(json.dumps(payload).encode()) > profile.get('requestSizeLimit', 1048576):
                raise RouterError('request_too_large', 413)
            if not self._circuit_enter(profile, model['upstreamModel']):
                continue
            attempt_count += 1
            entry = {'requestId': request_id, 'attemptId': uuid.uuid4().hex, 'alias': ir['model'], 'routeRevision': route['revision'],
                     'profile': profile_id, 'profileRevision': profile['revision'], 'upstreamModel': model['upstreamModel'], 'status': 'preparing'}
            with self._lock:
                self.audit.append(entry)
                if len(self.audit) > 1000:
                    del self.audit[:-1000]
            response, reservation = None, None
            try:
                current_principal = self._current_principal(principal, scope, ir['model'])
                grant = self.disclosure_check(current_principal, scope, profile, context)
                reservation = self.ledger.reserve(principal['id'], grant['id'], reservation_amount, grant['tokenBudget'])
                self.ledger.tag(reservation, {'scope': scope, 'profile': profile_id, 'profileRevision': profile['revision'],
                    'model': model['upstreamModel'], 'protocol': profile['protocol'], 'pricing': model.get('pricing')})
                prepared = self.transport.prepare(profile)
                secret = self.secrets.resolve(profile['secretRef'])
                if not isinstance(secret, str) or not secret or '\r' in secret or '\n' in secret:
                    raise RouterError('secret_unavailable', 503)
                # Release is checked again immediately before forwarding, after DNS,
                # secret lookup and budget reservation which may take arbitrarily long.
                current_principal = self._current_principal(principal, scope, ir['model'])
                current = self.disclosure_check(current_principal, scope, profile, context)
                if current['id'] != grant['id'] or current['tokenBudget'] < grant['tokenBudget']:
                    raise RouterError('disclosure_denied', 403)
                cancellation.check()
                headers = {'Content-Type': 'application/json', 'Accept': 'text/event-stream' if ir['stream'] else 'application/json'}
                if profile['protocol'] == ANTHROPIC:
                    headers.update({'x-api-key': secret, 'anthropic-version': profile['apiVersion']})
                else:
                    headers['Authorization'] = 'Bearer ' + secret
                response = self.transport.send(prepared, profile, headers, payload, deadline=min(deadline, self.clock() + profile.get('timeoutMs', {}).get('total', 60000) / 1000), cancellation=cancellation)
                secret, headers = None, None
                if response.status != 200:
                    status = response.status
                    retry = status in route.get('retryableStatus', [429, 502, 503, 504])
                    try:
                        delay = max(0, min(60, float(response.headers.get('retry-after', 0))))
                    except (ValueError, TypeError):
                        try:
                            delay = max(0, min(60, parsedate_to_datetime(response.headers.get('retry-after', '')).timestamp() - time.time()))
                        except (ValueError, TypeError, AttributeError, OverflowError):
                            delay = 0
                    raise RouterError('upstream_authentication_failed' if status in (401, 403) else 'upstream_unavailable',
                                      502 if status not in (429, 503) else status, retryable=retry,
                                      outcome_unknown=False, retry_after=delay)
                entry['status'] = 'running'
                # Caller sends either success (usage) or an error into this generator.
                verdict = yield response, profile, entry
                if isinstance(verdict, RouterError):
                    raise verdict
                self.ledger.record_usage(reservation, verdict)
                self.ledger.settle(reservation, consumed=usage_tokens(verdict, profile['protocol']))
                entry['status'], entry['usage'] = 'succeeded', copy.deepcopy(verdict)
                self._circuit_finish(profile, model['upstreamModel'], False)
                return
            except GeneratorExit:
                if reservation is not None:
                    self.ledger.settle(reservation, unknown=True)
                entry['status'] = 'outcome_unknown'
                self._circuit_finish(profile, model['upstreamModel'], False)
                raise
            except RouterError as exc:
                if reservation is not None:
                    self.ledger.settle(reservation, consumed=0 if not exc.outcome_unknown else None, unknown=exc.outcome_unknown)
                entry['status'] = 'outcome_unknown' if exc.outcome_unknown else exc.code
                self._circuit_finish(profile, model['upstreamModel'], exc.retryable)
                if not exc.retryable or exc.outcome_unknown and not route.get('retryUnknownOutcome', False):
                    raise
                delay = max(exc.retry_after, route.get('backoffMs', 100) / 1000 * (2 ** (attempt_count - 1)) * (0.8 + random.random() * 0.4))
                if self.clock() + delay >= deadline:
                    raise RouterError('deadline_exceeded', 504, outcome_unknown=exc.outcome_unknown)
                self.sleeper(delay)
            except Exception:
                if reservation is not None:
                    self.ledger.settle(reservation, unknown=True)
                entry['status'] = 'outcome_unknown'
                self._circuit_finish(profile, model['upstreamModel'], False)
                raise RouterError('upstream_unavailable', 502, outcome_unknown=True) from None
            finally:
                if response is not None:
                    response.close()
        raise RouterError('upstream_unavailable', 503)

    @staticmethod
    def _settle(attempts, verdict):
        try:
            return attempts.send(verdict)
        except StopIteration:
            return None

    def _nonstream(self, attempts, ir, protocol, cancellation):
        try:
            response, profile, _ = next(attempts)
            cancellation.check()
            decoded = decode_response(response.body, profile['protocol'])
            result = encode_response(decoded, protocol, ir['model'])
            self._settle(attempts, decoded['usage'])
            return result
        finally:
            attempts.close()

    def _stream(self, attempts, ir, protocol, cancellation):
        committed = False
        try:
            attempt = next(attempts)
            while attempt is not None:
                response, profile, _ = attempt
                decoder = StreamDecoder(profile['protocol'])
                try:
                    for chunk in encode_stream(decoder.decode(response.chunks), protocol, profile['protocol'], ir['model'], include_usage=ir['include_usage']):
                        cancellation.check()
                        committed = True
                        yield chunk
                    self._settle(attempts, decoder.usage or None)
                    return
                except RouterError as exc:
                    # An accepted generation can be billed even if its stream
                    # violates the protocol. Parser errors are not proof of
                    # zero usage, including errors before the first event.
                    exc.outcome_unknown = True
                    if committed:
                        exc.retryable = False
                        try:
                            self._settle(attempts, exc)
                        except RouterError:
                            pass
                        yield sse(exc.envelope(protocol), 'error' if protocol == ANTHROPIC else None)
                        return
                    attempt = self._settle(attempts, exc)
        except GeneratorExit:
            cancellation.cancel()
            raise
        finally:
            attempts.close()

    def close(self):
        self.ledger.close()
