"""Run with python3 -m services.model_router --config examples/router.example.json.

Binding is loopback only. Public deployments must place a TLS gateway in front.
"""
import argparse
import json
import pathlib
import os
import signal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from . import ModelRouter, BudgetLedger, Cancellation, RouterError


class RouterHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):
        pass  # Do not log prompts, headers, URLs or provider diagnostics.

    def do_GET(self):
        self._dispatch()

    def do_POST(self):
        self._dispatch()

    def do_PUT(self):
        self._dispatch()

    def do_DELETE(self):
        self._dispatch()

    def _json(self, status, body):
        encoded = json.dumps(body, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(encoded)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(encoded)

    def _dispatch(self):
        from .console import serve_asset, same_origin
        if serve_asset(self):
            return
        if self.path.startswith('/router/v1/') and (self.headers.get('Origin') or self.headers.get('Sec-Fetch-Site')) and not same_origin(self):
            self.close_connection = True
            self._json(403, {'error': {'code': 'local_origin_required'}})
            return
        cancel, result = Cancellation(), None
        try:
            body = None
            if self.command in ('POST', 'PUT'):
                if self.headers.get('Transfer-Encoding'):
                    self.close_connection = True
                    raise RouterError('invalid_request')
                try:
                    size = int(self.headers.get('Content-Length', '0'))
                except ValueError:
                    raise RouterError('invalid_request') from None
                if not 0 < size <= 1048576:
                    self.close_connection = True
                    raise RouterError('request_too_large', 413)
                self.connection.settimeout(15)
                try:
                    body = json.loads(self.rfile.read(size))
                except (ValueError, UnicodeError):
                    raise RouterError('invalid_request') from None
            result = self.server.router.dispatch(self.command, self.path, dict(self.headers), body, cancellation=cancel)
            if result.stream is None:
                self._json(result.status, result.body)
                return
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Connection', 'close')
            self.end_headers()
            self.close_connection = True
            for chunk in result.stream:
                self.wfile.write(chunk)
                self.wfile.flush()
        except RouterError as exc:
            self._json(exc.status, exc.envelope('anthropic_messages' if self.path == '/v1/messages' else 'openai_chat'))
        except (OSError, ConnectionError):
            cancel.cancel()
        finally:
            if result is not None and result.stream is not None:
                result.stream.close()


def main(argv=None):
    from core.utf8_io import configure_utf8_io
    configure_utf8_io()
    parser = argparse.ArgumentParser(description='Optional authenticated model router')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--config', type=pathlib.Path)
    mode.add_argument('--demo', action='store_true', help='Synthetic in-memory model manager; no provider requests')
    parser.add_argument('--ready-file', type=pathlib.Path, help='Write startup URL/PID for an explicit launcher')
    parser.add_argument('--state-dir', type=pathlib.Path, default=pathlib.Path('runtime/model-router'))
    parser.add_argument('--host', choices=['127.0.0.1'], default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8788)
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error('port must be between 0 and 65535')
    if args.ready_file and args.ready_file.exists():
        parser.error('ready file must not already exist')
    if not args.demo:
        args.state_dir.mkdir(parents=True, exist_ok=True)
    def configuration():
        return json.loads(args.config.read_text(encoding='utf-8'))
    from services.atomic_files import atomic_json
    if args.demo:
        from .console import make_demo_router
        router = make_demo_router()
    else:
        router = ModelRouter(configuration(), ledger=BudgetLedger(str(args.state_dir / 'budget.sqlite3')),
                             config_sink=lambda value: atomic_json(args.config, value))
    try:
        server = ThreadingHTTPServer((args.host, args.port), RouterHandler)
    except BaseException:
        router.close()
        raise
    server.router = router
    server.daemon_threads = True
    url = f'http://{args.host}:{server.server_port}/manage/'
    print(('Synthetic demo: ' if args.demo else 'Model manager: ') + url, flush=True)
    if hasattr(signal, 'SIGHUP') and not args.demo:
        def reload_config(_signum, _frame):
            try:
                router.configure(configuration())
            except (ValueError, OSError, RouterError):
                pass  # Invalid updates leave the validated revision active.
        signal.signal(signal.SIGHUP, reload_config)
    try:
        if args.ready_file:
            args.ready_file.parent.mkdir(parents=True, exist_ok=True)
            atomic_json(args.ready_file, {'url': url, 'pid': os.getpid(), 'demo': args.demo})
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        router.close()
        if args.ready_file:
            args.ready_file.unlink(missing_ok=True)


if __name__ == '__main__':
    main()
