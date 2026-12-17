"""Exercise the real HTTP handler without opening a sandbox-blocked socket."""
import io
import json
from types import SimpleNamespace
from email.message import Message
from services.MemoryService import Handler


def request(app, path, body=None, *, token=None, method='POST', headers=None, handler_type=Handler):
    handler = handler_type.__new__(handler_type)
    handler.server = SimpleNamespace(app=app)
    handler.path, handler.command = path, method
    handler.headers = Message()
    raw = json.dumps(body or {}, ensure_ascii=False).encode()
    handler.headers['Content-Length'] = str(len(raw))
    handler.headers['Content-Type'] = 'application/json'
    handler.headers['Authorization'] = 'Bearer ' + (app.token if token is None else token)
    for key, value in (headers or {}).items():
        handler.headers[key] = value
    handler.rfile = io.BytesIO(raw)
    result = []
    handler.send_json = lambda status, data: result.extend((status, json.loads(json.dumps(data))))
    handler.dispatch_request()
    return tuple(result)
