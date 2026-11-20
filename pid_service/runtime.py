"""Bounded local worker slots for compiler jobs."""

from dataclasses import dataclass, field
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Condition, Event, Thread
from time import monotonic, perf_counter_ns, sleep

from lifetime import linux_child_exited, reap_worker, start_worker

from .protocol import RESULT_BYTES, affinity_key, encode
from .trace import ENV as TRACE_ENV, TRACE, trace_identifier


def _forward_stderr(stream):
    try:
        with stream:
            while chunk := stream.read1(4096):
                if sys.stderr is not None:
                    encoding = sys.stderr.encoding or "utf-8"
                    sys.stderr.write(chunk.decode(encoding, errors="replace"))
                    sys.stderr.flush()
    except (OSError, ValueError):
        pass


@dataclass(frozen=True)
class WorkerOptions:
    gmp: str | None = None
    cache_dir: Path | None = None
    cache_catalog: Path | None = None
    cache_seeds: dict = field(default_factory=dict)
    work_dir: Path | None = None
    # A fixed upper bound also retires large idle caches under sustained load.
    max_jobs: int = 256
    checkpoint_every: int = 16
    job_timeout: float = 120
    ipc_timeout: float = 60
    lease_seconds: float = 15
    memory_mb: int | None = None
    idle_seconds: float | None = None


class Slot:
    def __init__(self, identity, options):
        self.identity = identity
        self.options = options
        self.process = None
        self._kill_sent = False
        self.release = None
        self.scratch = None
        self.project = None
        self.completed = 0
        self.shapes = {}
        self.checkpoints = {}

    def _checkpoint_path(self, project):
        if self.options.gmp and self.options.cache_dir:
            digest = sha256(encode([self.identity, project])).hexdigest()
            return self.options.cache_dir / (digest + ".sqlite")
        return None

    @staticmethod
    def _checkpoint_identity(path):
        try:
            info = path.lstat()
        except OSError:
            return None
        if stat.S_ISREG(info.st_mode) and info.st_size:
            return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns
        return None

    def _remember_checkpoint(self, project):
        path = self._checkpoint_path(project)
        if path is not None and (identity := self._checkpoint_identity(path)) is not None:
            self.checkpoints.pop(project, None)
            self.checkpoints[project] = path, identity
            if len(self.checkpoints) > 16:
                del self.checkpoints[next(iter(self.checkpoints))]

    def preference(self, project, shape):
        if self.project == project:
            if self.completed < self.options.max_jobs:
                return 0 if shape in self.shapes else 1
            path = self._checkpoint_path(project)
            if path is not None and self._checkpoint_identity(path) is not None:
                return 2
        if project in self.checkpoints:
            path, identity = self.checkpoints[project]
            if self._checkpoint_identity(path) == identity:
                return 2
            del self.checkpoints[project]
        return 3 if self.process is None else 4

    def remember(self, shape):
        if shape is not None and self.process is not None:
            self.shapes.pop(shape, None)
            self.shapes[shape] = None
            if len(self.shapes) > 64:
                del self.shapes[next(iter(self.shapes))]

    def _start(self, project):
        options = self.options
        if sys.platform == "linux" and signal.getsignal(signal.SIGCHLD) == signal.SIG_IGN:
            raise OSError("cannot reserve a slot's process group while SIGCHLD is ignored")
        command = [sys.executable, "-m", "pid_service.execution", "--parent", str(os.getpid()),
                   "--ipc-timeout", str(options.ipc_timeout), "--checkpoint-every", str(options.checkpoint_every)]
        if options.memory_mb:
            command.extend(("--memory-mb", str(options.memory_mb)))
        if options.gmp:
            command.extend(("--gmp", options.gmp))
            if (checkpoint := self._checkpoint_path(project)) is not None:
                command.extend(("--checkpoint", str(checkpoint)))
                if project in options.cache_seeds:
                    command.extend(("--cache-catalog", str(options.cache_catalog),
                                    "--seed", options.cache_seeds[project]))
        # Each subprocess is confined to this slot's process tree, even when
        # a cancelled compiler request is blocked inside a native child.
        env = {key: value for key, value in os.environ.items() if not key.startswith("PID_SERVICE_")}
        if TRACE is not None:
            env[TRACE_ENV] = TRACE.prefix
        if options.memory_mb:
            env["PID_WORKER_MEMORY_MB"] = str(options.memory_mb)
        scratch = TemporaryDirectory(prefix="pid-slot-", dir=options.work_dir)
        command.extend(("--work-dir", scratch.name))
        if options.gmp:
            env['PID_WORKER_RECOVERY_DIR'] = scratch.name
        try:
            # A detached child must not keep the gateway's log handle after
            # the gateway exits and its Job Object starts terminating children.
            diagnostics = subprocess.PIPE if os.name == "nt" else None
            process = start_worker(subprocess.Popen, command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=diagnostics, start_new_session=os.name != "nt", preserve_group=True, env=env,
                                   creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
            try:
                if os.name == "nt":
                    from pid_worker import _own_worker_windows

                    self.release = _own_worker_windows(process.pid, (options.memory_mb or 0) << 20)
                    Thread(target=_forward_stderr, args=(process.stderr,), daemon=True,
                           name="pid-slot-stderr").start()
            except BaseException:
                if self.release is not None:
                    self.release()
                    self.release = None
                reap_worker(process, force=True)
                if process.stderr is not None:
                    process.stderr.close()
                raise
        except BaseException:
            scratch.cleanup()
            raise
        self.scratch = scratch
        self._kill_sent = False
        self.process, self.project, self.completed = process, project, 0

    def _kill(self, process):
        if self._kill_sent:
            return
        if self.release is not None:
            self.release()
            self.release = None
        else:
            try:
                if os.name == "nt":
                    process.kill()
                # The Linux slot is the sole reaper. Exit between waitid and
                # killpg leaves the leader's PID reserved for this group.
                elif (process.returncode is None and
                      (sys.platform != "linux" or linux_child_exited(process) is not None)):
                    os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        self._kill_sent = True

    def _wait_for_exit(self, process, stop):
        grace = min(5, self.options.ipc_timeout)
        linux = sys.platform == "linux"
        if not linux and stop is None:
            try:
                process.wait(timeout=grace)
            except subprocess.TimeoutExpired:
                return False
            return True
        deadline = monotonic() + grace
        while True:
            exited = linux_child_exited(process) if linux else process.poll() is not None
            if exited is not False:
                return True
            remaining = deadline - monotonic()
            if remaining <= 0:
                return False
            delay = min(.025, remaining)
            if stop is None:
                sleep(delay)
            elif stop.wait(delay):
                return False

    def close(self, *, force=False, stop=None):
        self.shapes.clear()
        process, self.process = self.process, None
        if process is None:
            return
        if force:
            self._kill(process)
        else:
            try:
                process.stdin.close()
            except OSError:
                self._kill(process)
            exited = self._wait_for_exit(process, stop)
            # On Linux the group may still have members after the leader exits.
            # Signal it while waitid(WNOWAIT) still reserves the leader's PID.
            if sys.platform == "linux" or not exited:
                self._kill(process)
        status = reap_worker(process)
        if not force and status == 0:
            self._remember_checkpoint(self.project)
        if self.release is not None:
            self.release()
            self.release = None
        self.project = None
        try:
            self.scratch.cleanup()
        except OSError:
            logging.exception("could not clean scratch for %s", self.identity)
        finally:
            self.scratch = None

    def park(self, stop):
        process = self.process
        done = Event()
        deadline = monotonic() + self.options.ipc_timeout
        interrupted = False

        def watch():
            nonlocal interrupted
            while not done.wait(min(.25, max(0., deadline - monotonic()))):
                if stop.is_set() or monotonic() >= deadline:
                    interrupted = True
                    self._kill(process)
                    return

        monitor = Thread(target=watch, daemon=True)
        monitor.start()
        try:
            process.stdin.write(b'{"checkpoint":true}\n')
            process.stdin.flush()
            frame = process.stdout.readline(256)
            reply = json.loads(frame) if frame.endswith(b"\n") else None
            if not isinstance(reply, dict) or reply.keys() != {"checkpoint"} or type(reply["checkpoint"]) is not bool:
                raise ValueError("invalid checkpoint acknowledgement")
            acknowledged = reply["checkpoint"]
        except (OSError, ValueError) as error:
            logging.warning("cannot confirm checkpoint for slot %s: %s", self.identity, error)
            acknowledged = None
        finally:
            done.set()
            monitor.join()
        retire = interrupted or stop.is_set() or acknowledged is None or monotonic() >= deadline
        if not retire:
            # Popen.poll() would reap the Linux leader before forced cleanup.
            retire = (linux_child_exited(process) is not False if sys.platform == "linux"
                      else process.poll() is not None)
        if retire:
            self.close(force=True)
        elif acknowledged:
            self.close()

    def execute(self, job, refresh, stop):
        started = perf_counter_ns() if TRACE is not None else None
        changed = Condition()
        finished = revoked = expired = False
        check_start = start_checked = starting = False
        active = deadline = None

        def revoke():
            nonlocal revoked
            revoked = True
            if not finished and active is not None and not expired:
                self._kill(active)
            changed.notify_all()

        def retire():
            if answer is None or expired or self._kill_sent or stop.is_set():
                self.close(force=True)
            else:
                # This response is complete. EOF lets the slot checkpoint its
                # learning while the revoked attempt remains fenced below.
                self.close(stop=stop)

        def watch():
            nonlocal expired
            with changed:
                while not (finished or revoked):
                    if stop.is_set():
                        revoke()
                        return
                    delay = .25
                    if deadline is not None and not expired:
                        delay = min(delay, deadline - monotonic())
                        if delay <= 0:
                            expired = True
                            self._kill(active)
                            changed.notify_all()
                            continue
                    changed.wait(delay)

        def renew():
            nonlocal start_checked
            interval = min(1.0, self.options.lease_seconds / 4)
            last_contact = monotonic()
            while True:
                with changed:
                    changed.wait_for(lambda: finished or revoked or check_start and not start_checked,
                                     timeout=interval)
                    if finished or revoked or stop.is_set():
                        return
                    startup = check_start and not start_checked
                try:
                    live = refresh()
                    last_contact = monotonic()
                except Exception:
                    if startup:
                        logging.exception("cannot verify the lease after starting slot %s", self.identity)
                    live = not startup and monotonic() - last_contact < self.options.lease_seconds / 2
                with changed:
                    if not live:
                        revoke()
                        return
                    if startup:
                        start_checked = True
                        changed.notify_all()

        monitor = Thread(target=watch, daemon=True)
        renewer = Thread(target=renew, daemon=True)
        monitor.start()
        answer = process = sent = pipe_start = None
        try:
            renewer.start()
            if not stop.is_set() and (self.project != job["project"] or self.completed >= self.options.max_jobs):
                self.close()
            if not stop.is_set() and not revoked:
                cold = self.process is None
                if cold:
                    starting = True
                    self._start(job["project"])
                    starting = False
                process = self.process
                with changed:
                    if not revoked and not stop.is_set():
                        active = process
                        deadline = monotonic() + self.options.job_timeout
                        # A cold slot requires a lease check started after its launch.
                        check_start = cold
                        changed.notify_all()
                        if cold:
                            changed.wait_for(lambda: start_checked or expired or revoked)
                if active is not None and not (expired or revoked or stop.is_set()):
                    if TRACE is not None:
                        TRACE.event('slot.start', start_ns=started, job=job['id'], slot=self.identity,
                                    worker=process.pid, completed=self.completed, cold=cold)
                        pipe_start = perf_counter_ns()
                    payload = job['payload']
                    if TRACE is not None and (trace_job := trace_identifier(job['id'])) is not None:
                        payload = {**payload, 'trace_job': trace_job}
                    process.stdin.write(encode(payload) + b"\n")
                    process.stdin.flush()
                    if TRACE is not None:
                        sent = perf_counter_ns()
                    frame = process.stdout.readline(RESULT_BYTES + 2)
                    if frame.endswith(b"\n") and len(frame) <= RESULT_BYTES + 1:
                        result = json.loads(frame)
                        if (isinstance(result, dict) and type(result.get("returncode")) is int
                                and isinstance(result.get("stdout"), str)
                                and isinstance(result.get("stderr"), str)
                                and isinstance(result.get("reason", ""), str)):
                            answer = result
        except (OSError, ValueError, RecursionError):
            if starting:
                logging.exception("cannot start slot %s", self.identity)
            else:
                logging.debug("slot transport lost its response", exc_info=True)
        finally:
            with changed:
                if deadline is not None and monotonic() >= deadline:
                    expired = True
                active = deadline = None
                changed.notify_all()
            try:
                if TRACE is not None and pipe_start is not None:
                    TRACE.event('slot.pipe', start_ns=pipe_start, sent_ns=sent, job=job['id'],
                                slot=self.identity, worker=process.pid)
                if self.process is not None and (answer is None or expired or revoked or stop.is_set()):
                    retire()
            finally:
                with changed:
                    finished = True
                    changed.notify_all()
                monitor.join()
                # Never release an attempt while its heartbeat can still write.
                if renewer.ident is not None:
                    renewer.join()
        if revoked or stop.is_set():
            if self.process is not None:
                retire()
            return None
        if answer is None or expired:
            reason = "timeout" if expired else "worker_lost"
            return {"stdout": "", "stderr": f"pid-service: {reason}\n", "returncode": 2, "reason": reason}
        self.completed += 1
        return answer


class Workers:
    """One in-flight script per slot and one fencing lease per execution."""

    def __init__(self, queue, count, identity, options):
        self.queue = queue
        self.options = options
        self.on_finished = None
        self.drain = Event()
        self.stop = Event()
        self.available = Condition()
        self.revision = 0
        self.hints = {}
        self.slots = [Slot(f"{identity}-{index}", options) for index in range(count)]
        self.mailboxes = [None] * count
        self.free = set(range(count))
        self.dispatch_done = False
        self.dispatcher = Thread(target=self._dispatch, name="pid-dispatch")
        self.threads = [Thread(target=self._run, args=(index,), name=f"pid-slot-{index}")
                        for index in range(count)]

    def wake(self, job):
        started = perf_counter_ns() if TRACE is not None else None
        shape = affinity_key(job["payload"]) if len(self.slots) > 1 else None
        fingerprint = perf_counter_ns() if TRACE is not None else None
        with self.available:
            if shape is not None:
                self.hints[job["id"]] = shape
                if len(self.hints) > 4096:
                    del self.hints[next(iter(self.hints))]
            self.revision += 1
            self.available.notify_all()
        if TRACE is not None:
            TRACE.event('dispatch.wake', start_ns=started, fingerprint_ns=fingerprint, job=job['id'])

    def begin_drain(self):
        self.drain.set()
        with self.available:
            self.available.notify_all()

    def start(self):
        for thread in self.threads:
            thread.start()
        self.dispatcher.start()

    def close(self, grace=10):
        self.begin_drain()
        deadline = monotonic() + grace
        self.dispatcher.join()
        for thread in self.threads:
            thread.join(max(0, deadline - monotonic()))
        self.stop.set()
        for thread in self.threads:
            thread.join()

    def _assign(self, rows, idle):
        candidates = []
        for row in rows[:len(idle)]:
            with self.available:
                shape = self.hints.get(row["id"])
            if shape is None and len(self.slots) > 1:
                job = self.queue.get(row["project"], row["id"])
                if job is not None:
                    shape = affinity_key(job["payload"])
            candidates.append((row, shape))

        with self.available:
            idle.intersection_update(self.free)
            candidates = candidates[:len(idle)]
            selected = {}
            # Reserve learned slots before a cold job borrows one.
            # The leases are still issued in FIFO order.
            for position, (row, shape) in enumerate(candidates):
                exact = [i for i in idle if self.slots[i].project == row["project"]
                         and self.slots[i].completed < self.options.max_jobs
                         and shape in self.slots[i].shapes]
                if exact:
                    selected[position] = index = min(exact)
                    idle.remove(index)
            if self.options.gmp and self.options.cache_dir:
                for position, (row, shape) in enumerate(candidates):
                    if position not in selected:
                        rank, index = min((self.slots[i].preference(row["project"], shape), i) for i in idle)
                        if rank <= 2:
                            selected[position] = index
                            idle.remove(index)
            for position, (row, shape) in enumerate(candidates):
                if position not in selected:
                    selected[position] = index = min(idle, key=lambda i: (
                        self.slots[i].preference(row["project"], shape), i))
                    idle.remove(index)
            self.free.difference_update(selected.values())
            for row, _ in candidates:
                self.hints.pop(row["id"], None)
        return [(selected[position], row["id"], shape)
                for position, (row, shape) in enumerate(candidates)]

    def _dispatch(self):
        observed = -1
        repolled = None
        try:
            while not self.drain.is_set():
                with self.available:
                    self.available.wait_for(lambda: self.free or self.drain.is_set())
                    self.available.wait_for(lambda: self.revision != observed or self.drain.is_set(), timeout=1)
                    if self.drain.is_set():
                        return
                    observed, idle = self.revision, self.free.copy()
                try:
                    targets = []
                    delivered = False
                    started = perf_counter_ns() if TRACE is not None else None
                    rows = self.queue.waiting(len(idle))
                    if TRACE is not None and rows:
                        TRACE.event('dispatch.ready', start_ns=started, free=len(idle), ready=len(rows),
                                    jobs=[row['id'] for row in rows[:64]])
                    targets = self._assign(rows, idle)
                    if targets and not self.drain.is_set():
                        if TRACE is not None:
                            TRACE.event('dispatch.assign', jobs=[job_id for _, job_id, _ in targets[:64]])
                        assignments = [(self.slots[index].identity, job_id) for index, job_id, _ in targets]
                        jobs = self.queue.claim_many(assignments, self.options.lease_seconds)
                        with self.available:
                            missed = claimed = False
                            for (index, _, shape), job in zip(targets, jobs, strict=True):
                                if job is None:
                                    self.free.add(index)
                                    missed = True
                                else:
                                    self.mailboxes[index] = job, shape
                                    claimed = True
                            if missed and (repolled != observed or claimed):
                                # Retry immediately once when there is no progress.
                                repolled, observed = observed, -1
                            mailed = perf_counter_ns() if TRACE is not None else None
                            delivered = True
                            self.available.notify_all()
                        if TRACE is not None:
                            for (index, _, _), job in zip(targets, jobs, strict=True):
                                if job is not None:
                                    TRACE.event('dispatch.mailbox', ns=mailed, job=job['id'],
                                                slot=self.slots[index].identity)
                except Exception:
                    logging.exception("cannot dispatch local jobs")
                    self.drain.wait(.25)
                finally:
                    if not delivered and targets:
                        with self.available:
                            self.free.update(index for index, _, _ in targets)
                            self.available.notify_all()
        finally:
            with self.available:
                self.dispatch_done = True
                self.available.notify_all()

    def _run(self, index):
        slot = self.slots[index]
        try:
            while True:
                assignment = self._next(index, slot)
                if assignment is None:
                    return
                job, shape = assignment
                job_id, attempt = job["id"], job["attempt"]
                if TRACE is not None:
                    TRACE.event('dispatch.receive', job=job_id, slot=slot.identity)
                logging.debug("%s claimed %s", slot.identity, job_id)

                def refresh():
                    return self.queue.heartbeat(job_id, attempt, self.options.lease_seconds)

                try:
                    self._evaluate(slot, job, shape, refresh)
                except Exception:
                    logging.exception("local queue or worker failed")
                finally:
                    with self.available:
                        self.free.add(index)
                        self.revision += 1
                        self.available.notify_all()
        finally:
            slot.close()

    def _next(self, index, slot):
        while True:
            with self.available:
                timeout = self.options.idle_seconds if slot.process is not None else None
                ready = self.available.wait_for(lambda: self.mailboxes[index] is not None or self.dispatch_done,
                                                timeout=timeout)
                if ready:
                    assignment = self.mailboxes[index]
                    self.mailboxes[index] = None
                    return assignment
                if index not in self.free or self.drain.is_set():
                    continue
                self.free.remove(index)
            try:
                slot.park(self.stop)
            finally:
                with self.available:
                    self.free.add(index)
                    self.revision += 1
                    self.available.notify_all()

    def _evaluate(self, slot, job, shape, refresh):
        try:
            result = slot.execute(job, refresh, self.stop)
        except (OSError, ValueError, RuntimeError):
            logging.exception("cannot execute a job in %s", slot.identity)
            result = {"stdout": "", "stderr": "pid-service: worker unavailable\n",
                      "returncode": 2, "reason": "worker_lost"}
        if result is not None:
            state = "failed" if result["returncode"] else "succeeded"
            started = perf_counter_ns() if TRACE is not None else None
            accepted = self.queue.finish(job["id"], job["attempt"], state, result)
            if TRACE is not None:
                TRACE.event('dispatch.finish', start_ns=started, job=job['id'], slot=slot.identity,
                            accepted=accepted, state=state)
            if accepted:
                if state == "succeeded":
                    slot.remember(shape)
                if self.on_finished is not None:
                    self.on_finished(job["project"], job["id"], state, result)
            logging.debug("%s finished %s with state %s, accepted=%s",
                          slot.identity, job["id"], state, accepted)
