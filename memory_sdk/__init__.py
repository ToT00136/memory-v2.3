"""Small v2 host SDK. Credentials are supplied by the host, never a model tool."""
from __future__ import annotations
import json
from urllib.parse import urlencode, quote
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError
from .types import (Scope, SourceRef, RememberRequest, RecallRequest, ForgetRequest,
                    RevokeRequest, WorkingSetRequest, EvidenceRequest, SourceStatusRequest, Versioned)


class MemoryError(Exception):
    def __init__(self, status, response):
        self.status, self.response = status, response
        self.code = response.get('error', {}).get('code', 'invalid_response')
        super().__init__(self.code)


from ._wire import API_VERSION, AST_PREVIEW, AST_PATHS, AST_READ_PATHS
from ._operations import MemoryOperations, AsyncMemoryOperations


class MemoryClient(MemoryOperations):
    def __init__(self, base_url, token_provider, *, api_version='2', timeout=10, transport=None):
        if api_version != API_VERSION:
            raise ValueError('unsupported API version')
        self.base_url, self.token_provider = base_url.rstrip('/'), token_provider
        self.timeout, self.transport = timeout, transport or self._http
        self.ast = ASTClient(self)

    def _http(self, method, url, headers, body):
        request = Request(url, data=json.dumps(body, ensure_ascii=False).encode() if body is not None else None,
                          headers=headers, method=method)
        try:
            class NoRedirect(HTTPRedirectHandler):
                def redirect_request(self, *args, **kwargs):
                    return None
            with build_opener(NoRedirect).open(request, timeout=self.timeout) as response:
                return response.status, json.loads(response.read())
        except HTTPError as error:
            return error.code, json.loads(error.read())

    def _call(self, path, body=None, *, method='POST', preview=False):
        headers = {'Authorization': 'Bearer ' + self.token_provider(), 'Content-Type': 'application/json'}
        if preview:
            headers['X-Memory-Preview'] = AST_PREVIEW
        status, result = self.transport(method, self.base_url + '/v2/' + path, headers, body)
        if status >= 400 or not result.get('ok'):
            raise MemoryError(status, result)
        return result



class ASTClient:
    def __init__(self, client): self.client = client
    def index(self, request): return self.client._call('ast/' + AST_PATHS['index'], request, preview=True)
    def index_async(self, request): return self.index({**request, 'async': True})
    def query_refs(self, request): return self.client._call('ast/' + AST_PATHS['query_refs'], request, preview=True)
    def impact(self, request): return self.client._call('ast/' + AST_PATHS['impact'], request, preview=True)
    def create_snapshot(self, request): return self.client._call('ast/' + AST_PATHS['create_snapshot'], request, preview=True)
    def snapshot_diff(self, request): return self.client._call('ast/' + AST_PATHS['snapshot_diff'], request, preview=True)
    def list_snapshots(self, request):
        scope, rest = request['scope'], {k: v for k, v in request.items() if k != 'scope'}
        return self.client._call(AST_READ_PATHS['snapshots'] + '?' + urlencode({**scope, **rest}), method='GET', preview=True)
    def get_job(self, request):
        query = {**request['scope'], 'repoId': request['repoId']}
        return self.client._call(AST_READ_PATHS['jobs'] + '/' + quote(request['jobId'], safe='') + '?' + urlencode(query),
                                 method='GET', preview=True)

    def get_snapshot(self, request):
        query = {**request['scope'], 'repoId': request['repoId']}
        return self.client._call(AST_READ_PATHS['snapshots'] + '/' + quote(request['snapshotId'], safe='') + '?' + urlencode(query),
                                 method='GET', preview=True)


class AsyncMemoryClient(AsyncMemoryOperations):
    """Async scheduling wrapper over the synchronous client; token_provider is sync."""
    def __init__(self, *args, **kwargs): self.sync = MemoryClient(*args, **kwargs)
