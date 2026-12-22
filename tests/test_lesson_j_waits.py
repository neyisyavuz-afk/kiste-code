"""J: waits need a condition that can occur and report progress instead of waiting silently."""
import sys
import time
from kiste_code.procs import ProcessManager, wait_until
from kiste_code.sandbox import Shell, Workspace
def _mgr(repo, tmp_path):
    shell = Shell(Workspace(repo), 'none')
    return ProcessManager(shell, tmp_path / 'run')
def test_exit_waits_for_child_processes_in_the_group(repo, tmp_path):
    mgr = _mgr(repo, tmp_path)
    command = (f'{sys.executable} -c "import subprocess; '
               'subprocess.Popen([\'sleep\', \'300\'])"')
    proc = mgr.start(command)
    deadline = time.monotonic() + 5
    while proc.popen.poll() is None and time.monotonic() < deadline:
        time.sleep(0.05)
    assert proc.popen.poll() == 0 and mgr.group_alive(proc)  # leader gone, child still runs
    try:
        out = wait_until(mgr, proc, 'exit', 1)
        assert 'not reached' in out and 'child processes still running' in out and 'not stopped' in out
    finally:
        mgr.stop(proc)
def test_impossible_wait_returns_early_when_the_process_has_ended(repo, tmp_path):
    mgr = _mgr(repo, tmp_path)
    proc = mgr.start('echo done')
    deadline = time.monotonic() + 5
    while (proc.popen.poll() is None or mgr.group_alive(proc)) and time.monotonic() < deadline:
        time.sleep(0.05)
    start = time.monotonic()
    out = wait_until(mgr, proc, 'never-appears', 5)
    assert time.monotonic() - start < 2
    assert 'process exited earlier (exit 0)' in out
    out = wait_until(mgr, proc, 'port:9', 5)
    assert 'process exited earlier (exit 0)' in out
def test_timeout_reports_progress_and_calls_progress(repo, tmp_path):
    mgr = _mgr(repo, tmp_path)
    proc = mgr.start('echo start; sleep 5')
    seen = []
    try:
        out = wait_until(mgr, proc, 'never-appears', 0.9, progress=seen.append, progress_every_s=0.2)
    finally:
        mgr.stop(proc)
    assert 'not reached' in out and 'not stopped' in out
    assert 'waited' in out and 'log ' in out and 'bytes' in out
    assert len(seen) >= 2 and all('waiting' in line and 'log ' in line for line in seen)
