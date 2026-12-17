"""Local read-only memory viewer; never constructs MemoryStore or its write pipeline.

Run ``python3 -m services.MemoryGraphService --root platform`` and open the
printed loopback URL. The browser and JSON endpoint share an origin. No tokens,
embedding services, schema migrations, or store initialization are required.
"""
from __future__ import annotations

import argparse
import json
import os
import uuid
from pathlib import Path
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from core.memory.MemoryGraphExport import MemoryGraphUnavailable, export_memory_graph
from memory_sdk import MemoryError as MemoryClientError


REPOSITORY = Path(__file__).resolve().parents[1]
ASSET_DIR = REPOSITORY / 'visualization' / 'memory-graph'
ASSETS = {
    '/': ('index.html', 'text/html; charset=utf-8'),
    '/index.html': ('index.html', 'text/html; charset=utf-8'),
    '/app.js': ('app.js', 'text/javascript; charset=utf-8'),
    '/data.js': ('data.js', 'text/javascript; charset=utf-8'),
    '/graph-model.js': ('graph-model.js', 'text/javascript; charset=utf-8'),
    '/unified-view.js': ('unified-view.js', 'text/javascript; charset=utf-8'),
    '/overview-graph.js': ('overview-graph.js', 'text/javascript; charset=utf-8'),
    '/memory-space.js': ('memory-space.js', 'text/javascript; charset=utf-8'),
    '/vendor/three-bundle.js': ('vendor/three-bundle.js', 'text/javascript; charset=utf-8'),
    '/styles.css': ('styles.css', 'text/css; charset=utf-8'),
}
POLICY = ("default-src 'none'; script-src 'self'; style-src 'self'; "
          "img-src 'self' data:; connect-src 'self'; object-src 'none'; "
          "base-uri 'none'; frame-ancestors 'none'; form-action 'none'")


def resolve_db_path(root=None, state_dir=None, db_path=None):
    """Match MemoryService's runtime paths without creating directories/files."""
    if db_path is not None and state_dir is not None:
        raise ValueError('choose db_path or state_dir')
    if db_path is not None:
        return Path(db_path).resolve()
    runtime_root = Path(root).resolve() if root is not None else REPOSITORY / 'platform'
    state = Path(state_dir).resolve() if state_dir is not None else runtime_root / 'state' / 'memory'
    return state / 'memory.sqlite3'


class MemoryGraphApplication:
    def __init__(self, db_path=None, *, v2_reader=None):
        if db_path is None and v2_reader is None:
            raise ValueError('explicit graph source required')
        self.db_path = Path(db_path).resolve() if db_path is not None else None
        self.v2_reader = v2_reader

    def response(self, method, target, headers, expected_host):
        """A socket-free request boundary, also used by the HTTP handler."""
        headers = {key.lower(): value for key, value in headers.items()}
        response_headers = {
            'Cache-Control': 'no-store',
            'X-Content-Type-Options': 'nosniff',
            'X-Frame-Options': 'DENY',
            'Referrer-Policy': 'no-referrer',
            'Content-Security-Policy': POLICY,
        }

        def reply(status, body, content_type='application/json; charset=utf-8'):
            raw = (json.dumps(body, ensure_ascii=False, allow_nan=False).encode('utf-8')
                   if content_type.startswith('application/json') else body)
            return status, {**response_headers, 'Content-Type': content_type,
                            'Content-Length': str(len(raw))}, raw

        # Keep local memory behind the loopback origin, including DNS rebinding.
        origin = 'http://' + expected_host
        is_top_level_document = (method == 'GET' and target.split('?', 1)[0] in {'/', '/index.html'}
                                 and headers.get('sec-fetch-mode') == 'navigate'
                                 and headers.get('sec-fetch-dest') == 'document')
        if (headers.get('host') != expected_host
                or (headers.get('origin', origin) != origin and not is_top_level_document)
                or (headers.get('sec-fetch-site') == 'cross-site' and not is_top_level_document)):
            return reply(403, {'ok': False, 'error': 'local_origin_required'})
        if method != 'GET':
            response_headers['Allow'] = 'GET'
            return reply(405, {'ok': False, 'error': 'read_only'})
        try:
            url = urlsplit(target)
        except ValueError:
            return reply(400, {'ok': False, 'error': 'invalid_request'})
        if url.scheme or url.netloc or not target.startswith('/'):
            return reply(400, {'ok': False, 'error': 'invalid_request'})
        if url.path == '/memory/viewer-info':
            if url.query:
                return reply(400, {'ok': False, 'error': 'invalid_query'})
            return reply(200, {'format': 'memory-graph-viewer-info', 'readOnly': True,
                               'viewerId': uuid.uuid5(uuid.NAMESPACE_URL, str(self.db_path) if self.v2_reader is None else self.v2_reader.identity).hex, 'pid': os.getpid()})
        if url.path == '/memory/graph':
            try:
                params = parse_qs(url.query, keep_blank_values=True, strict_parsing=True) if url.query else {}
            except ValueError:
                return reply(400, {'ok': False, 'error': 'invalid_query'})
            if set(params) - {'perspective'} or any(len(values) != 1 for values in params.values()):
                return reply(400, {'ok': False, 'error': 'invalid_query'})
            perspective = params.get('perspective', ['self'])[0]
            if perspective not in {'self', 'user', 'third-person', 'hypothetical'}:
                return reply(400, {'ok': False, 'error': 'invalid_perspective'})
            try:
                if self.v2_reader is not None:
                    return reply(200, self.v2_reader.export(perspective=perspective))
                return reply(200, export_memory_graph(self.db_path, perspective=perspective))
            except (MemoryGraphUnavailable, OSError, sqlite3.DatabaseError, ValueError, MemoryClientError):
                # Do not disclose filesystem paths, source text, or SQL errors.
                return reply(503, {'ok': False, 'error': 'memory_unavailable'})
        asset = ASSETS.get(url.path)
        if asset is None:
            return reply(404, {'ok': False, 'error': 'not_found'})
        filename, content_type = asset
        try:
            return reply(200, (ASSET_DIR / filename).read_bytes(), content_type)
        except OSError:
            return reply(503, {'ok': False, 'error': 'viewer_unavailable'})


class Handler(BaseHTTPRequestHandler):
    server_version = 'MemoryGraph/1'
    sys_version = ''

    def log_message(self, fmt, *args):
        return

    def dispatch(self):
        expected_host = '127.0.0.1:' + str(self.server.server_port)
        status, headers, body = self.server.app.response(
            self.command, self.path, self.headers, expected_host)
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = dispatch


def main():
    from core.utf8_io import configure_utf8_io
    configure_utf8_io()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', help='MemoryService root (default: repository/platform)')
    target = parser.add_mutually_exclusive_group()
    target.add_argument('--state-dir', help='MemoryService state directory override')
    target.add_argument('--db', help='Explicit existing memory.sqlite3 path')
    target.add_argument('--v2-config', type=Path, help='Opt-in v2 viewer config; token is supplied through tokenEnv')
    parser.add_argument('--port', type=int, default=5033)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('port must be between 1 and 65535')
    if args.v2_config:
        from adapters.graph import V2GraphReader
        from memory_sdk import MemoryClient
        cfg = json.loads(args.v2_config.read_text(encoding='utf-8'))
        if cfg.get('enabled') is not True or not os.environ.get(cfg.get('tokenEnv', '')):
            parser.error('v2 graph requires enabled=true and an explicit tokenEnv')
        client = MemoryClient(cfg['baseUrl'], lambda: os.environ[cfg['tokenEnv']])
        app = MemoryGraphApplication(v2_reader=V2GraphReader(client, cfg['scope'], cfg['subjectIds']))
    else:
        app = MemoryGraphApplication(resolve_db_path(args.root, args.state_dir, args.db))
    server = ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    server.daemon_threads = True
    server.app = app
    print(f'Memory graph (read-only): http://127.0.0.1:{args.port}/', flush=True)
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
