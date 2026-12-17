"""No-proxy HTTP transport with DNS/IP pinning and verified TLS.

The selected IP is pinned for the connection while the registered hostname is
used for TLS verification/SNI. Redirects are never followed.
"""
import http.client
import ipaddress
import json
import socket
import ssl
import threading
import time
from urllib.parse import urlsplit
from .errors import RouterError


class Cancellation:
    def __init__(self):
        self._event, self._lock, self._callbacks = threading.Event(), threading.Lock(), []

    @property
    def cancelled(self):
        return self._event.is_set()

    def check(self):
        if self.cancelled:
            raise RouterError('request_cancelled', 499, outcome_unknown=True)

    def add_callback(self, callback):
        with self._lock:
            if self.cancelled:
                callback()
            else:
                self._callbacks.append(callback)

    def cancel(self):
        with self._lock:
            self._event.set()
            callbacks, self._callbacks = self._callbacks, []
        for callback in callbacks:
            try:
                callback()
            except Exception:
                pass


def endpoint(profile):
    try:
        parsed = urlsplit(profile['baseUrl'])
        host, port = parsed.hostname, parsed.port or (443 if parsed.scheme == 'https' else 80)
        if not host or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError()
        if host not in profile.get('allowedHosts', []):
            raise ValueError()
        if parsed.scheme not in ('https', 'http') or parsed.scheme == 'http' and not profile.get('allowInsecureHttp', False):
            raise ValueError()
        if port not in profile.get('allowedPorts', [443] if parsed.scheme == 'https' else [80]):
            raise ValueError()
        route = profile.get('endpointPaths', {}).get('generate', '/v1/messages' if profile['protocol'] == 'anthropic_messages' else '/v1/chat/completions')
        if not isinstance(route, str) or not route.startswith('/') or route.startswith('//') or any(c in route for c in ('?', '#', '\r', '\n', '\\')):
            raise ValueError()
        return parsed.scheme, host, port, parsed.path.rstrip('/') + route
    except (ValueError, KeyError, TypeError):
        raise RouterError('invalid_provider_endpoint', 503) from None


class Response:
    def __init__(self, status, *, body=None, chunks=None, headers=None, close=None):
        self.status, self.body, self.chunks = status, body, chunks
        self.headers = headers or {}
        self._close = close or (lambda: None)

    def close(self):
        self._close()


class HttpTransport:
    def __init__(self, *, resolver=socket.getaddrinfo, clock=time.monotonic, max_response_bytes=2097152):
        self.resolver, self.clock = resolver, clock
        self.max_response_bytes = max_response_bytes

    def prepare(self, profile):
        scheme, host, port, path = endpoint(profile)
        try:
            addresses = self.resolver(host, port, type=socket.SOCK_STREAM)
        except OSError:
            raise RouterError('upstream_unavailable', 503, retryable=True) from None
        ips = list(dict.fromkeys(row[4][0] for row in addresses))
        if not ips:
            raise RouterError('upstream_unavailable', 503, retryable=True)
        for ip in ips:
            address = ipaddress.ip_address(ip)
            if not address.is_global and profile.get('allowPrivateNetworks') is not True:
                raise RouterError('invalid_provider_endpoint', 503)
            if address.is_unspecified or address.is_multicast:
                raise RouterError('invalid_provider_endpoint', 503)
        return scheme, host, port, path, ips[0]

    def send(self, prepared, profile, headers, body, *, deadline, cancellation):
        scheme, host, port, path, address = prepared
        timeout_cfg = profile.get('timeoutMs', {})
        def timeout(name, default):
            remaining = deadline - self.clock()
            if remaining <= 0:
                raise RouterError('deadline_exceeded', 504, outcome_unknown=True)
            return max(0.001, min(remaining, timeout_cfg.get(name, default) / 1000))
        connection = (http.client.HTTPSConnection(host, port, context=ssl.create_default_context(), timeout=timeout('connect', 3000))
                      if scheme == 'https' else http.client.HTTPConnection(host, port, timeout=timeout('connect', 3000)))
        connection._create_connection = lambda _address, timeout=None, source_address=None: socket.create_connection((address, port), timeout, source_address)
        def close():
            sock = connection.sock
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            connection.close()
        cancellation.add_callback(close)
        sent = False
        try:
            cancellation.check()
            connection.connect()
            connection.sock.settimeout(timeout('firstByte', 20000))
            cancellation.check()
            sent = True
            connection.request('POST', path, body=json.dumps(body, ensure_ascii=False, allow_nan=False).encode('utf-8'), headers=headers)
            response = connection.getresponse()
            response_headers = {key.lower(): value for key, value in response.getheaders() if key.lower() in ('retry-after', 'content-type')}
            if response.status != 200:
                close()
                return Response(response.status, headers=response_headers)
            def chunks():
                count = 0
                try:
                    while True:
                        cancellation.check()
                        if connection.sock is not None:
                            connection.sock.settimeout(timeout('idle', 15000))
                        data = response.read1(8192)
                        cancellation.check()
                        if not data:
                            break
                        count += len(data)
                        if count > self.max_response_bytes:
                            raise RouterError('upstream_response_too_large', 502, outcome_unknown=True)
                        yield data
                except RouterError:
                    raise
                except OSError:
                    raise RouterError('stream_interrupted', 502, outcome_unknown=True) from None
                finally:
                    close()
            if body.get('stream'):
                return Response(200, chunks=chunks(), headers=response_headers, close=close)
            try:
                raw = b''.join(chunks())
                result = json.loads(raw)
            except (ValueError, UnicodeError):
                raise RouterError('upstream_protocol_error', 502, outcome_unknown=True) from None
            return Response(200, body=result, headers=response_headers, close=close)
        except ssl.SSLError:
            close()
            raise RouterError('upstream_tls_error', 502, outcome_unknown=sent) from None
        except RouterError:
            close()
            raise
        except (OSError, http.client.HTTPException):
            close()
            cancellation.check()
            raise RouterError('outcome_unknown' if sent else 'upstream_unavailable', 502,
                              retryable=not sent, outcome_unknown=sent) from None
