"""Scope-authorized profile CRUD; revisions are compared under the router lock."""
import copy
import re

from .errors import RouterError
from .pricing import validate_price

PROFILE_FIELDS = {'id', 'revision', 'enabled', 'protocol', 'baseUrl', 'allowedHosts', 'secretRef', 'disclosureDomain',
    'apiVersion', 'allowedScopes', 'capabilityRevision', 'modelMap', 'authScheme', 'requestSizeLimit', 'timeoutMs',
    'displayName', 'notes', 'circuitFailureThreshold', 'circuitCooldownMs', 'allowPrivateNetworks', 'allowInsecureHttp', 'allowedPorts', 'endpointPaths'}


def _manage_locked(router, method, path, headers, body, principal, scope):
    from .router import RouterResult, scope_key
    if path == '/router/v1/usage' and method == 'GET':
        return RouterResult(200, router.ledger.statistics(scope,
            principal=None if 'admin' in principal.get('roles', []) else principal['id']))
    if 'admin' not in principal.get('roles', []):
        raise RouterError('forbidden', 403)
    if path.startswith('/router/v1/routes'):
        return manage_routes(router, method, path, headers, body, principal, scope)
    if path == '/router/v1/validate-profile' and method == 'POST':
        return validate_profile(router, body, principal, scope)
    prefix = '/router/v1/profiles'
    if path != prefix and not path.startswith(prefix + '/'):
        raise RouterError('resource_unavailable', 404)
    identifier = path[len(prefix) + 1:] if path != prefix else None
    if identifier is not None and not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', identifier):
        raise RouterError('invalid_profile_id')
    authorized = {scope_key(s) for s in principal['scopes']}
    def visible(profile):
        return scope_key(scope) in {scope_key(s) for s in profile['allowedScopes']} and all(
            scope_key(s) in authorized for s in profile['allowedScopes'])
    with router._lock:
        previous = router._profiles.get(identifier) if identifier else None
        if identifier and (previous is None or not visible(previous)):
            raise RouterError('resource_unavailable', 404)
        if method == 'GET':
            return RouterResult(200, copy.deepcopy(previous) if identifier else
                {'data': [copy.deepcopy(p) for p in router._profiles.values() if visible(p)]})
        candidate = copy.deepcopy(router._config)
        if method == 'POST' and identifier is None:
            if not isinstance(body, dict) or body.get('revision') != 1:
                raise RouterError('invalid_profile_revision')
            if body.get('id') in router._profiles:
                raise RouterError('profile_exists', 409)
        elif method in ('PUT', 'DELETE') and identifier:
            expected = headers.get('if-match', '').strip('"')
            if expected != str(previous['revision']):
                raise RouterError('profile_revision_conflict', 409)
            if method == 'PUT' and (not isinstance(body, dict) or body.get('id') != identifier or
                                    body.get('revision') != previous['revision'] + 1):
                raise RouterError('invalid_profile_revision')
        else:
            raise RouterError('resource_unavailable', 404)
        if method == 'DELETE':
            if any(identifier in route['candidates'] for route in candidate['routes']):
                raise RouterError('profile_in_use', 409)
            candidate['profiles'] = [p for p in candidate['profiles'] if p['id'] != identifier]
        else:
            if set(body) - PROFILE_FIELDS or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', str(body.get('id', ''))):
                raise RouterError('invalid_profile')
            if not visible(body):
                raise RouterError('forbidden', 403)
            for model in body.get('modelMap', {}).values():
                validate_price(model.get('pricing'))
            protect_routed_aliases(router, body)
            if method == 'POST':
                candidate['profiles'].append(copy.deepcopy(body))
            else:
                candidate['profiles'] = [copy.deepcopy(body) if p['id'] == identifier else p for p in candidate['profiles']]
        try:
            router.configure(candidate, persist=True)
        except RouterError as exc:
            if exc.code == 'invalid_router_configuration':
                raise RouterError('invalid_profile', 400) from None
            raise
        return RouterResult(200 if method != 'POST' else 201,
            {'deleted': identifier} if method == 'DELETE' else copy.deepcopy(body))


def manage(router, method, path, headers, body, principal, scope):
    with router._lock:
        # A management request may have waited behind a credential rotation.
        principal = router._authenticate(headers.get('authorization'))
        router._authorize(principal, scope)
        return _manage_locked(router, method, path, headers, body, principal, scope)


def session_info(router, headers):
    from .router import RouterResult
    with router._lock:
        principal = router._authenticate(headers.get('authorization'))
        if 'admin' not in principal.get('roles', []):
            raise RouterError('forbidden', 403)
        return RouterResult(200, {'principalId': principal['id'], 'scopes': copy.deepcopy(principal['scopes']),
            'aliases': list(principal.get('aliases', [])), 'demo': getattr(router, 'demo', False),
            'persistence': 'file' if router.config_sink else 'memory',
            'protocols': ['openai_chat', 'anthropic_messages'], 'generationCheck': 'not_performed'})


def affected_scopes(router, route):
    from .router import scope_key
    return ({scope_key(s) for p in route['candidates'] for s in router._profiles[p]['allowedScopes']} |
            {scope_key(s) for c in router._config['credentials'] if route['alias'] in c.get('aliases', []) for s in c['scopes']})


def manage_routes(router, method, path, headers, body, principal, scope):
    from urllib.parse import unquote
    from .router import RouterResult, scope_key
    allowed = {scope_key(s) for s in principal['scopes']}
    routes = [route for route in router._routes.values() if route['alias'] in principal.get('aliases', [])
              and scope_key(scope) in affected_scopes(router, route) and affected_scopes(router, route) <= allowed]
    if method == 'GET' and path == '/router/v1/routes':
        return RouterResult(200, {'data': [{**copy.deepcopy(r), 'affectedScopeCount': len(affected_scopes(router, r))} for r in routes]})
    prefix, suffix = '/router/v1/routes/', '/activate'
    if method != 'POST' or not path.startswith(prefix) or not path.endswith(suffix):
        raise RouterError('resource_unavailable', 404)
    alias = unquote(path[len(prefix):-len(suffix)])
    route = next((r for r in routes if r['alias'] == alias), None)
    if route is None:
        raise RouterError('resource_unavailable', 404)
    if not isinstance(body, dict) or set(body) - {'profileId', 'keepFallbacks'}:
        raise RouterError('invalid_request')
    if headers.get('if-match', '').strip('"') != str(route['revision']):
        raise RouterError('route_revision_conflict', 409)
    target = router._profiles.get(body.get('profileId'))
    if target is None or not target.get('enabled', True) or alias not in target['modelMap']:
        raise RouterError('profile_not_eligible', 409)
    impacted = affected_scopes(router, route)
    target_scopes = {scope_key(s) for s in target['allowedScopes']}
    if not impacted <= target_scopes or not target_scopes <= allowed:
        raise RouterError('route_scope_conflict', 403)
    keep = body.get('keepFallbacks', False)
    if type(keep) is not bool:
        raise RouterError('invalid_request')
    ordered = [target['id']] + ([p for p in route['candidates'] if p != target['id']] if keep else [])
    updated = {**route, 'revision': route['revision'] + 1, 'candidates': ordered,
               'maxAttempts': min(len(ordered), 8) if keep else 1}
    candidate = copy.deepcopy(router._config)
    candidate['routes'] = [updated if r['alias'] == alias else r for r in candidate['routes']]
    router.configure(candidate, persist=True)
    return RouterResult(200, {**copy.deepcopy(updated), 'generationCheck': 'not_performed',
        'affects': 'subsequent_requests', 'affectedScopeCount': len(impacted)})


def validate_profile(router, body, principal, scope):
    from .router import RouterResult, scope_key
    if not isinstance(body, dict) or set(body) - PROFILE_FIELDS:
        raise RouterError('invalid_profile')
    allowed = {scope_key(s) for s in principal['scopes']}
    profile_scopes = {scope_key(s) for s in body.get('allowedScopes', [])}
    previous = router._profiles.get(body.get('id'))
    if (scope_key(scope) not in profile_scopes or not profile_scopes <= allowed or
        previous and not {scope_key(s) for s in previous['allowedScopes']} <= allowed):
        raise RouterError('forbidden', 403)
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', str(body.get('id', ''))):
        raise RouterError('invalid_profile')
    protect_routed_aliases(router, body)
    candidate = copy.deepcopy(router._config)
    candidate['profiles'] = [p for p in candidate['profiles'] if p['id'] != body['id']] + [copy.deepcopy(body)]
    try:
        router.configure(candidate, validate_only=True)
    except RouterError:
        raise RouterError('invalid_profile', 400) from None
    return RouterResult(200, {'valid': True, 'networkUsed': False, 'generationCheck': 'not_performed', 'persisted': False})


def protect_routed_aliases(router, profile):
    if any(profile.get('id') in route['candidates'] and route['alias'] not in profile.get('modelMap', {})
           for route in router._routes.values()):
        raise RouterError('model_alias_in_use', 409)
