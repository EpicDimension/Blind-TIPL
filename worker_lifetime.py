"""Bounded cleanup for workers using request and response pipes."""

from subprocess import TimeoutExpired
from threading import Thread


_CLOSE_GRACE = 2


def _kill(process):
    if process.poll() is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass


def reap_worker(process, *, force=False):
    if force:
        _kill(process)
    for stream in (process.stdin, process.stdout):
        try:
            stream.close()
        except OSError:
            pass
    try:
        return process.wait(timeout=_CLOSE_GRACE)
    except TimeoutExpired:
        _kill(process)
    try:
        return process.wait(timeout=_CLOSE_GRACE)
    except TimeoutExpired:
        # A child stuck in the kernel may take longer to become reapable.
        Thread(target=process.wait, daemon=True).start()
        return None
