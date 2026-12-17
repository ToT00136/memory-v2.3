"""Portable, single-instance launcher for this copy's local read-only viewer."""
from __future__ import annotations
import argparse
import ctypes
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.request
import uuid
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / 'platform' / 'state' / 'memory' / 'memory.sqlite3'
STATE = DB.parent
EXPECTED = uuid.uuid5(uuid.NAMESPACE_URL, str(DB.resolve())).hex
INSTANCE = STATE / 'graph-viewer-instance.json'

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

def atomic_json(path, data):
    temp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.writing')
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(temp, path)

def info(port):
    if type(port) is not int or not 1 <= port <= 65535:
        return None
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=.08):
            pass
        with HTTP.open('http://127.0.0.1:%d/memory/viewer-info' % port, timeout=.8) as response:
            data = json.loads(response.read(4096))
        if data.get('format') == 'memory-graph-viewer-info' and data.get('readOnly') is True and data.get('viewerId') == EXPECTED:
            return data
    except (OSError, ValueError):
        pass
    return None

def finish(port, pid, reused, no_browser):
    result = dict(ok=True, url='http://127.0.0.1:%d/?perspective=third-person' % port,
                  port=port, pid=pid, reused=reused, viewerId=EXPECTED)
    atomic_json(INSTANCE, result)
    if not no_browser:
        if not webbrowser.open(result['url'], new=2):
            raise RuntimeError('浏览器未能自动打开；副本面板已启动：' + result['url'])
    if sys.stdout is not None:
        print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0

def existing(preferred):
    candidates = [preferred]
    try:
        saved = json.loads(INSTANCE.read_text(encoding='utf-8'))
        candidates.insert(0, saved.get('port'))
    except (OSError, ValueError):
        pass
    for port in dict.fromkeys(p for p in candidates if type(p) is int):
        result = info(port)
        if result:
            return port, result.get('pid')
    return None

def runtime_python():
    """Use the local runtime or asset pointer, then the launcher's interpreter."""
    local = ROOT / 'runtime' / 'python313' / 'python.exe'
    if local.is_file():
        return local
    sys.path.insert(0, str(ROOT))
    from core.assets import asset_path
    relocated = asset_path(local)
    if relocated.is_file():
        return relocated
    return Path(os.environ.get('MEMORY_PYTHON') or sys.executable)

def launch(args):
    if not DB.is_file():
        raise FileNotFoundError('副本内未找到记忆数据库：' + str(DB))
    python = runtime_python()
    runner = ROOT / 'scripts' / 'Run-MemoryGraph.py'
    if not python.is_file() or not runner.is_file():
        raise FileNotFoundError('副本运行时或面板启动文件不完整：' + str(python))
    STATE.mkdir(parents=True, exist_ok=True)
    import msvcrt
    with (STATE / 'graph-viewer.launch.lock').open('a+b') as lock:
        if lock.tell() == 0:
            lock.write(b'\0'); lock.flush()
        deadline = time.monotonic() + 20
        while True:
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                found = existing(args.port)
                if found:
                    return finish(*found, True, args.no_browser)
                if time.monotonic() > deadline:
                    raise RuntimeError('另一个面板启动请求未完成；详情保留在副本 state/memory 日志中。')
                time.sleep(.1)
        try:
            found = existing(args.port)
            if found:
                return finish(*found, True, args.no_browser)
            for preferred in [*range(args.port, min(args.port + 20, 65536)), 0]:
                with socket.socket() as reservation:
                    try:
                        reservation.bind(('127.0.0.1', preferred))
                    except OSError:
                        continue
                    port = reservation.getsockname()[1]
                flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
                logfile = STATE / ('graph-viewer-%d.log' % port)
                with logfile.open('ab') as log:
                    process = subprocess.Popen([str(python), '-B', str(runner), '--db', str(DB), '--port', str(port)],
                        cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, creationflags=flags)
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    if info(port):
                        return finish(port, process.pid, False, args.no_browser)
                    if process.poll() is not None:
                        break  # A race for this port can safely try the next one.
                    time.sleep(.1)
                if process.poll() is None:
                    raise RuntimeError('面板进程尚未就绪；请查看 ' + str(logfile))
            raise RuntimeError('面板启动失败；请查看副本 platform/state/memory 中的 graph-viewer 日志。')
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)

def main():
    from core.utf8_io import configure_utf8_io
    configure_utf8_io()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--no-browser', action='store_true')
    parser.add_argument('--port', type=int, default=5033)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('--port must be 1..65535')
    return launch(args)

if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as error:
        message = '启动记忆面板失败：' + str(error)
        if sys.stderr is not None:
            print(message, file=sys.stderr)
        if '--no-browser' not in sys.argv:
            ctypes.windll.user32.MessageBoxW(None, message, '记忆副本', 0x10)
        raise SystemExit(1)
