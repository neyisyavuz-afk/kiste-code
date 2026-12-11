"""Linux agent supervisor. A private subreaper owns even children that call setsid()."""
import ctypes
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path


def drain(agent, grace_s):
    """Return only after waitpid proves that this supervisor has no children."""
    deadline = time.monotonic() + grace_s
    limit = deadline + 5
    children = Path(f'/proc/self/task/{os.getpid()}/children')
    signalled = set()
    while True:
        if agent.poll() is not None:
            try:
                while os.waitpid(-1, os.WNOHANG)[0]:
                    pass
            except ChildProcessError:
                return
        now = time.monotonic()
        if now >= limit:
            raise TimeoutError('Agentenkinder konnten nicht vollständig beendet werden')
        sig = signal.SIGTERM if now < deadline else signal.SIGKILL
        for pid in map(int, children.read_text().split()):
            if (pid, sig) not in signalled:
                try:
                    os.kill(pid, sig)
                except ProcessLookupError:
                    continue
                signalled.add((pid, sig))
        time.sleep(0.02)


def supervise(cmd, log_path, idle_s, poll_s, grace_s):
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0):  # PR_SET_CHILD_SUBREAPER
        raise OSError(ctypes.get_errno(), 'PR_SET_CHILD_SUBREAPER')
    interrupted = False

    def stop(_sig, _frame):
        nonlocal interrupted
        interrupted = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    started = time.time()
    origin = progress = time.monotonic()
    size = 0
    idle = False
    with open(log_path, 'wb') as out:
        agent = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out,
                                 stderr=subprocess.STDOUT, start_new_session=True)
        try:
            while not interrupted:
                try:
                    agent.wait(timeout=poll_s)
                except subprocess.TimeoutExpired:
                    pass
                now = time.monotonic()
                current = os.fstat(out.fileno()).st_size
                if current != size:
                    size, progress = current, now
                if agent.returncode is not None:
                    break
                if idle_s and now - progress >= idle_s:
                    idle = True
                    break
        finally:
            try:
                drain(agent, grace_s)
                cleanup_error = None
            except (OSError, TimeoutError) as err:
                cleanup_error = str(err)
    elapsed = time.monotonic() - origin
    return {'rc': agent.returncode, 'idle': idle, 'interrupted': interrupted,
            'cleanup_error': cleanup_error, 'started': started,
            'last_progress': started + progress - origin, 'ended': started + elapsed,
            'duration_s': elapsed}


if __name__ == '__main__':
    print(json.dumps(supervise(**json.load(sys.stdin))))
