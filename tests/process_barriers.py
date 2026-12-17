"""Portable stdout barriers for owned synthetic children, not POSIX pipe select."""
import queue
import threading


def read_line(process, timeout=15):
    result = queue.Queue(maxsize=1)
    def read():
        try:
            result.put((True, process.stdout.readline()))
        except (OSError, ValueError) as error:
            result.put((False, error))
    thread = threading.Thread(target=read, daemon=True)
    thread.start()
    try:
        ok, value = result.get(timeout=timeout)
    except queue.Empty:
        raise TimeoutError('owned child did not reach its deterministic stdout barrier') from None
    thread.join(timeout=1)
    if not ok:
        raise value
    return value


def kill_owned(process, timeout=10):
    """SIGKILL on POSIX, TerminateProcess on Windows; no graceful shutdown."""
    process.kill()
    process.wait(timeout=timeout)
    if process.returncode == 0:
        raise AssertionError('force-killed child unexpectedly reported success')
    return process.returncode
