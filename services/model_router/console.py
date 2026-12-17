"""Local model-manager assets and an entirely synthetic, in-memory demo router."""
from importlib.resources import files
import secrets
from urllib.parse import urlsplit

from .errors import RouterError

ASSETS = {'/manage': ('index.html', 'text/html; charset=utf-8'),
          '/manage/': ('index.html', 'text/html; charset=utf-8'),
          '/manage/app.mjs': ('app.mjs', 'text/javascript; charset=utf-8'),
          '/manage/model.mjs': ('model.mjs', 'text/javascript; charset=utf-8'),
          '/manage/icon.svg': ('icon.svg', 'image/svg+xml'),
          '/manage/style.css': ('style.css', 'text/css; charset=utf-8')}
CSP = "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; font-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'; object-src 'none'"


def same_origin(handler):
    port = handler.server.server_address[1]
    hosts = {f'127.0.0.1:{port}', f'localhost:{port}', f'[::1]:{port}'}
    if port == 80:
        hosts |= {'127.0.0.1', 'localhost', '[::1]'}
    host = handler.headers.get('Host', '')
    origin = handler.headers.get('Origin')
    return host in hosts and (origin is None or origin == 'http://' + host) and handler.headers.get('Sec-Fetch-Site') != 'cross-site'


def serve_asset(handler):
    path = urlsplit(handler.path).path
    if not (path.startswith('/manage') or path == '/router/v1/ui-bootstrap'):
        return False
    if handler.command != 'GET' or not same_origin(handler):
        handler._json(403, {'error': {'code': 'local_origin_required'}})
        return True
    if path == '/router/v1/ui-bootstrap':
        router = handler.server.router
        demo = getattr(router, 'demo', False)
        handler._json(200, {'demo': demo, **({'token': router.demo_token} if demo else {})})
        return True
    if path not in ASSETS or urlsplit(handler.path).query:
        handler._json(404, {'error': {'code': 'resource_unavailable'}})
        return True
    name, content_type = ASSETS[path]
    raw = files('services.model_router').joinpath('ui', name).read_bytes()
    handler.send_response(200)
    for key, value in {'Content-Type': content_type, 'Content-Length': str(len(raw)),
        'Cache-Control': 'no-store', 'Content-Security-Policy': CSP,
        'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer', 'X-Frame-Options': 'DENY'}.items():
        handler.send_header(key, value)
    handler.end_headers()
    handler.wfile.write(raw)
    return True


class DemoTransport:
    """No DNS, sockets, SDKs or real provider fallback, including after edits."""
    def prepare(self, profile):
        from .transport import endpoint
        return endpoint(profile)

    def send(self, *args, **kwargs):
        raise RouterError('demo_generation_disabled', 403)


class DemoSecrets:
    def resolve(self, reference):
        return 'synthetic-not-a-provider-key'


def make_demo_router():
    from .router import ModelRouter
    scope = {'tenantId': 'local', 'workspaceId': 'memory-demo', 'namespace': 'models'}
    profiles = []
    for identifier, label, protocol, model, note in [
        ('local-model', '本地开发模型', 'openai_chat', 'demo-chat-v1', '日常对话与开发调试，所有内容都留在演示环境。'),
        ('cloud-compatible', '云端兼容接口', 'openai_chat', 'demo-general-v1', '用于演示 OpenAI-compatible 供应商配置。'),
        ('reasoning-model', '推理与反思模型', 'anthropic_messages', 'demo-reasoning-v1', '用于演示 Anthropic Messages 协议与独立模型映射。')]:
        profiles.append({'id': identifier, 'displayName': label, 'notes': note, 'revision': 1, 'enabled': True,
            'protocol': protocol, 'baseUrl': 'https://' + identifier + '.example.invalid',
            'allowedHosts': [identifier + '.example.invalid'], 'secretRef': 'env://DEMO_MODEL_KEY',
            'disclosureDomain': identifier, 'apiVersion': '2023-06-01', 'capabilityRevision': 1,
            'allowedScopes': [scope], 'modelMap': {alias: {'upstreamModel': model,
                'capabilities': ['text', 'tools', 'stream'], 'contextLimit': 64000, 'outputLimit': 4096}
                for alias in ('chat-default', 'reflection', 'code-analysis')}})
    token = secrets.token_urlsafe(24)
    config = {'schemaVersion': 1, 'profiles': profiles, 'routes': [
        {'alias': alias, 'revision': 1, 'candidates': [primary], 'maxAttempts': 1, 'totalDeadlineMs': 60000}
        for alias, primary in [('chat-default', 'local-model'), ('reflection', 'reasoning-model'), ('code-analysis', 'cloud-compatible')]],
        'credentials': [{'id': 'demo-admin', 'token': token, 'roles': ['admin'], 'scopes': [scope],
                         'aliases': ['chat-default', 'reflection', 'code-analysis'], 'disclosureGrants': []}]}
    router = ModelRouter(config, transport=DemoTransport(), secret_provider=DemoSecrets())
    router.demo, router.demo_token = True, token
    return router
