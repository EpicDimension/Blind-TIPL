"""Bounded I/O and cleanup for workers using request and response pipes."""

from contextlib import contextmanager
import os
import sys
from subprocess import TimeoutExpired
from threading import Event, Thread, Timer, TIMEOUT_MAX, current_thread, main_thread


_CLOSE_GRACE = 2


def linux_child_exited(process, *, block=False):
    """True for an exited child, False if running, None if ownership was lost.

    WNOWAIT keeps an exited leader's PID reserved until its owner reaps it.
    """
    if process.returncode is not None:
        return None
    flags = os.WEXITED | os.WNOWAIT
    if not block:
        flags |= os.WNOHANG
    try:
        return os.waitid(os.P_PID, process.pid, flags) is not None
    except ChildProcessError:
        return None


def start_worker(popen, args, *, preserve_group=False, **options):
    if (sys.platform == 'win32' and sys.implementation.name == 'cpython'
            and sys.prefix != sys.base_prefix and args[0] == sys.executable
            and options.get('executable') is None):
        executable = getattr(sys, '_base_executable', None)
        if executable and os.path.normcase(executable) != os.path.normcase(sys.executable):
            # Start the interpreter itself so the handle and Job Object own
            # it directly. CPython takes the venv identity from the environment
            # and the base executable for nested launches from argv[0].
            env = options.get('env')
            options['env'] = dict(os.environ if env is None else env, __PYVENV_LAUNCHER__=sys.executable)
            args = [executable, *args[1:]]
    if sys.platform != 'linux' or current_thread() is main_thread():
        return popen(args, **options)

    from queue import SimpleQueue

    started = SimpleQueue()

    def launch():
        try:
            child = popen(args, **options)
        except BaseException as error:
            started.put(error)
            return
        started.put(child)
        # Linux names the thread that called fork as the parent of the child.
        # Keep that thread alive while a session started off-main is in use.
        if preserve_group:
            # The slot owns the group until it has signalled it or closed
            # normally. Only its owner may reap the leader and release its PID.
            linux_child_exited(child, block=True)
        else:
            child.wait()

    Thread(target=launch, daemon=True).start()
    child = started.get()
    if isinstance(child, BaseException):
        raise child
    return child


def watch_parent(expected):
    from ctypes import CDLL, c_int, c_ulong
    from signal import SIGKILL

    prctl = CDLL(None, use_errno=True).prctl
    prctl.argtypes = (c_int, c_ulong, c_ulong, c_ulong, c_ulong)
    prctl.restype = c_int
    # Arm before checking so the parent's exit cannot fall between the two.
    if prctl(1, SIGKILL, 0, 0, 0) or os.getppid() != expected:  # PR_SET_PDEATHSIG
        os._exit(1)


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


class WorkerIOTimeout(TimeoutError):
    """A worker's pipe timed out and the process was killed."""


def ipc_timeout(value):
    if value is not None and (type(value) not in (int, float) or not 0 < value <= TIMEOUT_MAX):
        raise ValueError('IPC timeout must be a finite positive number of seconds')
    return value


@contextmanager
def ipc_deadline(process, timeout):
    expired = Event()

    def expire():
        expired.set()
        _kill(process)

    timer = Timer(timeout, expire)
    timer.daemon = True
    timer.start()
    interrupted = False
    try:
        yield
    except (GeneratorExit, KeyboardInterrupt, SystemExit):
        interrupted = True
        raise
    finally:
        timer.cancel()
        timer.join()
        if expired.is_set() and not interrupted:
            raise WorkerIOTimeout('Se agotó el plazo de comunicación con el trabajador.')
