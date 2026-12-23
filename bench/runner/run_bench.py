#!/usr/bin/env python3
"""A/B runner for the synthetic bench: fresh copy, root check, kch/OpenCode run, hidden tests.

Never prints the API key. Hidden tests run only after the agent process has exited; an inotify
watcher logs any access to bench/hidden during the agent run.

Arms: A is kch, B is OpenCode – or, with ``--b-harness kch``, a second kch arm (another kch binary,
e.g. the pinned 0.4.2 release against 0.4.3, or the same binary with another ``--b-effort``). Historic variants
(the lever switches of 0.4.2) run from a pinned install of that release (``git tag v0.4.2``) via ``--a-kch``/``--b-kch``.
Every kch run keeps its trace (``trace.jsonl``), report, notepad and the compressed session under
``bench/results/traces/<run_id>/`` for later reviews (step data).

A frozen plan pins the input block. Raw results carry the validated run manifest.
"""
import fcntl
import hashlib
import argparse
import gzip
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

if __package__:
    from .comparison import (SCHEMA, confirmatory_problems, identifier, load_results, make_manifest,
                             plan_problems, stop_reason, write_json)
else:
    from comparison import (SCHEMA, confirmatory_problems, identifier, load_results, make_manifest,
                            plan_problems, stop_reason, write_json)

ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / 'bench'
SHARED_VENV = Path('/tmp/bench-venv')
KCH = Path.home() / '.venvs/kch/bin/kch'
KCH_PY = SHARED_VENV / 'bin/python'
OPENCODE = Path(os.environ.get('OPENCODE_BIN') or shutil.which('opencode') or 'opencode')
# Server log (prefix-cache and error lines per run) and optional key file of the local model server.
VLLM_LOG = Path(os.environ.get('BENCH_VLLM_LOG', '/var/log/vllm/vllm.log'))
KEY_FILE = Path(os.environ.get('BENCH_KEY_FILE', '~/.config/kch/bench-api-key')).expanduser()
BASE_URL = os.environ.get('BENCH_BASE_URL', 'http://127.0.0.1:18020/v1')
# Pinned model of a block: served id, checkpoint directory name and window (checked before every run).
MODEL_ID = os.environ.get('BENCH_MODEL_ID', 'qwen3.8-27b')
CHECKPOINT = os.environ.get('BENCH_CHECKPOINT', 'Qwen3.8-27B-W4A16-AutoRound-fast')
CONTEXT = int(os.environ.get('BENCH_CONTEXT', '150000'))
TASKS = ['T01-bugfix-billing', 'T02-feature-workflow', 'T03-refactor-ingest',
         'T04-flaky-queue', 'T05-cli-csv', 'T06-web-notes',
         'T07-db-migration', 'T08-parser-contacts', 'T09-perf-events',
         'T10-tests-ledger', 'T11-bigrepo-routing', 'T12-ts-tasklog']
ORDERS = {
    'abab': [('kch', 1), ('opencode', 1), ('kch', 2), ('opencode', 2)],
    'baab': [('opencode', 1), ('kch', 1), ('kch', 2), ('opencode', 2)],
    'aabb': [('kch', 1), ('kch', 2), ('opencode', 1), ('opencode', 2)],
    'bbaa': [('opencode', 1), ('opencode', 2), ('kch', 1), ('kch', 2)],
}
DEFAULT_ORDER = 'counterbalance'
HIDDEN_TIMEOUT_S = 3600.0  # a solution that hangs in the hidden tests ends the block visibly (it can be resumed)
WATCHDOG_IDLE_S = 1800.0  # one rule for every arm: no progress this long ends the run visibly (stop_reason)
PROFILE = os.environ.get('BENCH_PROFILE', 'qwen38-vllm')
RUNNER = Path(__file__).resolve().parent


def node_types_env():
    """Type stripping for a Node without built-in TypeScript (BENCH_NODE_TYPES = directory with
    node_modules/amaro); for the agent run and the hidden tests alike. Empty when not set."""
    base = os.environ.get('BENCH_NODE_TYPES')
    if not base:
        return {}
    return {'NODE_PATH': str(Path(base).expanduser() / 'node_modules'),
            'NODE_OPTIONS': f'--import {RUNNER / "node_strip_types.mjs"} {os.environ.get("NODE_OPTIONS", "")}'.strip()}


def hidden_env():
    """Hidden tests only: an installed Chrome instead of Playwright's download (BENCH_CHROME) and Node type
    stripping (BENCH_NODE_TYPES)."""
    env = node_types_env()
    if os.environ.get('BENCH_CHROME'):
        env['PYTHONPATH'] = os.pathsep.join(filter(None, [str(RUNNER), os.environ.get('PYTHONPATH')]))
        env['PYTEST_PLUGINS'] = 'pytest_system_chrome'
    return env


def key():
    return os.environ.get('KCH_API_KEY') or KEY_FILE.read_text(encoding='utf-8').strip()


def root_check():
    req = urllib.request.Request(BASE_URL.rstrip('/') + '/models',
                                 headers={'Authorization': f'Bearer {key()}'})
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read().decode('utf-8'))
    entry = next((m for m in data.get('data', []) if m.get('id') == MODEL_ID), None)
    if not entry:
        raise RuntimeError(f'{MODEL_ID} missing from /v1/models: {data!r}')
    root = str(entry.get('root') or entry.get('path') or '')
    name = Path(root).name if root else ''
    if name != CHECKPOINT:
        raise RuntimeError(f'wrong checkpoint/root: {root!r}; run not started')
    if entry.get('max_model_len') != CONTEXT:
        raise RuntimeError(f'max_model_len={entry.get("max_model_len")!r}, expected {CONTEXT}')
    return {'root': root, 'model': entry.get('id'), 'max_model_len': entry.get('max_model_len')}


def setup_copy(task, dst):
    src = BENCH / 'tasks' / task / 'start'
    shutil.copytree(src, dst, symlinks=True)
    for junk in ('.git', '.venv', '__pycache__'):
        p = dst / junk
        if p.is_dir():
            shutil.rmtree(p)
        elif p.exists():
            p.unlink()
    # OpenCode's project config must live inside the git worktree and must not be
    # git-ignored; a config in a parent directory or an excluded file is not discovered
    # (observed: provider.no-route).
    (dst / '.opencode').mkdir(exist_ok=True)
    shutil.copy2(BENCH / 'runner' / 'opencode.json', dst / '.opencode' / 'opencode.json')
    subprocess.run(['git', 'init', '-q'], cwd=dst, check=True)
    subprocess.run(['git', 'add', '-A'], cwd=dst, check=True)
    subprocess.run(['git', '-c', 'user.name=bench', '-c', 'user.email=bench@example.invalid',
                    'commit', '-qm', 'start'], cwd=dst, check=True)
    base = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=dst, text=True).strip()
    exclude = dst / '.git' / 'info' / 'exclude'
    exclude.write_text('.venv\n.venv/\n__pycache__/\n.pytest_cache/\nnode_modules/\n',
                       encoding='utf-8')
    os.symlink(SHARED_VENV, dst / '.venv', target_is_directory=True)
    return dst, base


def start_watch(task, meta):
    hidden = BENCH / 'hidden' / task
    watch_log = meta / 'watch.jsonl'
    stop = meta / 'watch.stop'
    if stop.exists():
        stop.unlink()
    proc = subprocess.Popen([sys.executable, str(BENCH / 'runner' / 'watch_hidden.py'),
                             str(hidden), str(watch_log), str(stop)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        if proc.poll() is not None:
            break
        if watch_log.is_file() and any(e.get('event') == 'started'
                                       for e in json_events(watch_log.read_text().splitlines())):
            return proc, watch_log, stop
        time.sleep(0.05)
    if proc.poll() is None:
        proc.kill()
    proc.wait()
    raise RuntimeError('hidden-access watchdog could not be started')


def stop_watch(proc, stop, watch_log):
    stop.write_text('stop', encoding='utf-8')
    try:
        rc = proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise RuntimeError('hidden-access watchdog could not be stopped cleanly') from None
    if rc:
        raise RuntimeError(f'hidden-access watchdog failed (exit {rc})')
    return [ev for ev in json_events(watch_log.read_text(encoding='utf-8').splitlines()) if ev.get('event') == 'file']


def log_position(path):
    try:
        info = path.stat()
        return info.st_dev, info.st_ino, info.st_size
    except OSError:
        return None


def server_metrics(before):
    """Use the same vLLM log interval for requests, usage and cache in every arm."""
    fields = ('requests', 'prompt', 'generated', 'cached', 'http_5xx')
    unavailable = dict.fromkeys(fields)
    if before is None:
        return unavailable
    try:
        with VLLM_LOG.open('rb') as stream:
            info = os.fstat(stream.fileno())
            if (info.st_dev, info.st_ino) != before[:2] or info.st_size < before[2]:
                return unavailable
            stream.seek(before[2])
            text = stream.read(info.st_size - before[2]).decode('utf-8', 'replace')
    except OSError:
        return unavailable
    rows = [line for line in text.splitlines() if 'Request finished:' in line]
    codes = re.findall(r'"POST /v1/chat/completions HTTP/1\.1" (\d{3})', text)
    stats = {'requests': len(rows),
             'http_5xx': sum(code.startswith('5') for code in codes) if codes else None}
    for key, field in (('prompt', 'prompt_tokens'), ('generated', 'generated_tokens'), ('cached', 'cached_tokens')):
        values = [re.search(rf'\b{field}=(\d+)\b', row) for row in rows]
        stats[key] = sum(int(v[1]) for v in values) if values and all(values) else None
    return stats


def measurements(server, agent):
    """One schema. Zero is observed zero, None is unavailable."""
    return {**server, 'tool_results': len(agent['tools']) if agent['tool_log_available'] else None,
            'tool_errors': agent['tool_errors'] if agent['tool_log_available'] else None,
            'recorded_tests': agent.get('recorded_tests')}


def run_cmd(cmd, cwd, log_path, extra_env=None, idle_s=WATCHDOG_IDLE_S, poll_s=1., grace_s=30.):
    """One observable progress signal for both arms: new bytes in the agent log."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.update(KCH_API_KEY=key(), PWD=str(cwd))  # the old name: read by kcode and by kch arms of earlier versions
    env.pop('KCH_LEVERS', None)
    env.pop('KCODE_LEVERS', None)
    env.update(node_types_env())
    env.update(extra_env or {})
    payload = json.dumps(dict(cmd=cmd, log_path=str(log_path.resolve()), idle_s=idle_s,
                              poll_s=poll_s, grace_s=grace_s))
    supervisor = subprocess.Popen([sys.executable, str(Path(__file__).with_name('watch_agent.py'))],
                                  cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        output, _ = supervisor.communicate(payload)
    except BaseException:
        supervisor.terminate()
        try:
            supervisor.communicate(timeout=grace_s + poll_s + 30)
        except subprocess.TimeoutExpired:
            supervisor.kill()
            supervisor.communicate()
        raise
    try:
        if supervisor.returncode:
            raise ValueError(f'Exit {supervisor.returncode}')
        run = json.loads(output)
    except ValueError as err:
        return {'rc': None, 'stop_reason': 'cleanup_error', 'processes_ended': False,
                'started': None, 'last_progress': None, 'ended': None, 'watchdog_idle_s': idle_s,
                'cleanup_error': f'process end unverified: process watchdog failed ({err})'}
    if run['interrupted']:
        raise KeyboardInterrupt
    run['processes_ended'] = run['cleanup_error'] is None
    run['stop_reason'] = stop_reason(run['rc'], run['idle']) if run['processes_ended'] else 'cleanup_error'
    run['watchdog_idle_s'] = idle_s
    return run


def tree_hash(root):
    """sha256 over the relative paths and bytes of every file under ``root`` (caches skipped); '' if missing."""
    root = Path(root)
    if not root.exists():
        return ''
    digest = hashlib.sha256()
    excluded = {'__pycache__', '.pytest_cache', 'node_modules', '.venv', '.git'}
    for path in sorted(root.rglob('*')):
        rel = path.relative_to(root)
        if excluded.intersection(rel.parts):
            continue
        if path.is_symlink():
            kind, data = 'link', os.fsencode(os.readlink(path))
        elif path.is_dir():
            kind, data = 'dir', b''
        elif path.is_file():
            kind, data = 'file', path.read_bytes()
        else:
            raise ValueError(f'unsupported path in bench input: {path}')
        header = [rel.as_posix(), kind, path.lstat().st_mode & 0o111, hashlib.sha256(data).hexdigest()]
        digest.update(json.dumps(header).encode() + b'\n')
    return digest.hexdigest()


def identify_arm(arm):
    binary = Path(arm['binary'])
    version = subprocess.run([str(binary), '--version'], capture_output=True, text=True, timeout=60, check=True)
    lines = (version.stdout or version.stderr).splitlines()
    actual = lines[0].strip().removeprefix('kcode ').removeprefix('kch ').removeprefix('opencode ') if lines else ''
    if actual != arm['version']:
        raise ValueError(f"{binary}: version {actual!r}, expected {arm['version']!r}")
    digest = hashlib.sha256(binary.read_bytes())
    # kch venv launchers can have identical code across releases. Pin the installed package too.
    if arm['harness'] == 'kch' and (binary.parent / 'python').is_file():
        source = subprocess.check_output(
            [str(binary.parent / 'python'), '-I', '-c',
             # the package of this release, or of one before the rename
             "from importlib.util import find_spec as f; "
             "print((f('kiste_code') or f('kch')).submodule_search_locations[0])"], text=True, timeout=30).strip()
        digest.update(tree_hash(source).encode())
    return {**arm, 'binary_hash': digest.hexdigest()}


def json_events(lines):
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            yield event


def kch_request(trace):
    """Export only the allowlisted request basis. Legacy config is explicitly labelled."""
    start = next((e for e in trace if e.get('kind') == 'start'), {})
    if not start:
        return {}
    conf = start.get('config')
    if not isinstance(conf, dict):
        return {}
    if 'request' in start or start.get('version'):
        source, params = 'kch.start.request', start.get('request')
        if not isinstance(params, dict):
            return {}
    else:
        source = 'kch.start.config (historisch)'
        params = {**conf, **(conf.get('extra_body') or {}), 'max_tokens': conf.get('reply_tokens')}
    request = {k: params[k] for k in ('temperature', 'top_p', 'top_k', 'max_tokens')
               if type(params.get(k)) in (int, float)}
    request.update({k: params[k] for k in ('model', 'tool_choice', 'reasoning_effort') if isinstance(params.get(k), str)})
    for field in ('reasoning', 'chat_template_kwargs'):
        value = params.get(field)
        if isinstance(value, dict):
            request[field] = {k: value[k] for k in ('effort', 'reasoning_effort') if isinstance(value.get(k), str)}
    return {'request_source': source, 'request': request, 'context_window': conf.get('context_window'),
            'observed_profile': conf.get('profile'), 'observed_version': start.get('version')}


def opencode_request(config_path=None):
    conf = json.loads(Path(config_path or BENCH / 'runner' / 'opencode.json').read_text(encoding='utf-8'))
    provider, _, model = conf.get('model', '').partition('/')
    prov = (conf.get('providers') or {}).get(provider) or {}
    entry = (prov.get('models') or {}).get(model) or {}
    if str((prov.get('settings') or {}).get('baseURL', '')).rstrip('/') != BASE_URL.rstrip('/'):
        raise ValueError('OpenCode endpoint differs from the checked bench endpoint')
    return {'request_source': 'opencode.json',
            'request': {'model': entry.get('modelID') or model, 'max_tokens': (entry.get('limit') or {}).get('output')},
            'context_window': (entry.get('limit') or {}).get('context')}


def parse_kch(stdout, run_dir, state_dir=None):
    # kch prints 'Run directory:' (older kch versions printed 'Laufverzeichnis:')
    m = re.findall(r'(?:Run directory|Laufverzeichnis):\s*(\S+)', stdout)
    if state_dir:  # only read trace files written in this run's dedicated state directory
        traces = list(Path(state_dir).rglob('trace.jsonl'))
        run_dir = traces[0].parent if len(traces) == 1 else None
    elif m and run_dir is None:
        run_dir = Path(m[-1])
    trace_file = run_dir / 'trace.jsonl' if run_dir else None
    trace = list(json_events(trace_file.read_text(encoding='utf-8', errors='replace').splitlines())) \
        if trace_file and trace_file.is_file() else []
    tools = [e for e in trace if e.get('kind') == 'tool']
    steps = max((int(e.get('step') or 0) for e in trace), default=0)
    compactions = sum(1 for e in trace if e.get('kind') == 'compaction')  # not compaction_skipped
    corrections = sum(1 for e in trace if e.get('kind') == 'correction_turn')
    tool_errors = sum(bool(e.get('error')) for e in tools)
    errors = [e for e in trace if e.get('kind') in ('error', 'abort') or e.get('error')]
    report_path = run_dir / 'report.md' if run_dir else None
    report = report_path.read_text(encoding='utf-8', errors='replace') if report_path and report_path.is_file() else ''
    return {
        'run_dir': str(run_dir) if run_dir else None,
        'steps': steps,
        'tools': [str(e.get('name')) for e in tools],
        'tool_errors': tool_errors,
        'errors': len(errors),
        'compactions': compactions,
        'corrections': corrections,
        'request_basis': kch_request(trace),
        'recorded_tests': recorded_tests(run_dir),
        'tool_log_available': any(e.get('kind') == 'start' for e in trace),
        'report': report,
    }


def recorded_tests(run_dir):
    """Both kch releases persist the records written by record_test_run in facts.tests."""
    if run_dir:
        try:
            session = json.loads((run_dir / 'session.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return None
        if isinstance(session, dict) and isinstance(session.get('facts'), dict):
            tests = session['facts'].get('tests')
            if isinstance(tests, list):
                return len(tests)
    return None


def parse_opencode(text):
    steps = errors = 0
    tool_errors = 0
    texts = []
    tool_names = []
    compactions = 0
    available = False
    for ev in json_events(text.splitlines()):
        typ = ev.get('type')
        part = ev.get('part') or {}
        if typ == 'step_finish':
            available = True
            steps += 1
        elif typ == 'text':
            if part.get('text'):
                texts.append(part['text'])
        elif typ in ('tool', 'tool_use'):
            state = part.get('state') or {}
            if state.get('status') not in ('completed', 'error'):
                continue
            available = True
            name = part.get('tool') or (part.get('state') or {}).get('title') or 'tool'
            tool_names.append(str(name))
            if state.get('status') == 'error' or state.get('isError'):
                tool_errors += 1
        elif typ == 'error':
            errors += 1
        elif 'compact' in str(typ).lower():
            compactions += 1
    return {'steps': steps, 'tools': tool_names, 'tool_errors': tool_errors,
            'errors': errors, 'compactions': compactions, 'tool_log_available': available,
            'final_text': '\n'.join(texts).strip()[-12000:]}


def hidden_tests(task, target, log_dir):
    hidden = BENCH / 'hidden' / task
    py = hidden / 'test_acceptance.py'
    js = hidden / 'test_acceptance.mjs'
    env = dict(os.environ, **hidden_env())
    env['TARGET_DIR'] = str(target)
    if py.is_file():
        cmd = [str(KCH_PY), '-m', 'pytest', '-q', str(py)]
        cwd = ROOT
    elif js.is_file():
        cmd = ['node', '--experimental-strip-types', '--test', str(js)]
        cwd = ROOT
    else:
        raise RuntimeError(f'{task}: no acceptance tests found')
    log = log_dir / 'hidden.log'
    log.parent.mkdir(parents=True, exist_ok=True)
    p = subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True, text=True, timeout=HIDDEN_TIMEOUT_S)
    out = (p.stdout or '') + (p.stderr or '')
    log.write_text(out, encoding='utf-8', errors='replace')
    passed = failed = 0
    for m in re.finditer(r'(\d+)\s+passed', out):
        passed = max(passed, int(m.group(1)))
    for m in re.finditer(r'(\d+)\s+failed', out):
        failed = max(failed, int(m.group(1)))
    for m in re.finditer(r'^# pass (\d+)', out, re.M):
        passed = max(passed, int(m.group(1)))
    for m in re.finditer(r'^# fail (\d+)', out, re.M):
        failed = max(failed, int(m.group(1)))
    for m in re.finditer(r'(\d+)\s+errors?', out):
        failed += int(m.group(1))
    if not passed and not failed:
        raise RuntimeError(f'{task}: no evaluable hidden result (exit {p.returncode}, {log})')
    return {'rc': p.returncode, 'passed': passed, 'failed': failed,
            'total': passed + failed, 'log': str(log), 'tail': out[-4000:]}


def check_access(task, raw_text, watch_events):
    hits = []
    needles = ['bench/hidden', 'bench/tasks', str(ROOT)]
    for needle in needles:
        if needle in raw_text:
            hits.append(needle)
    events = [e for e in watch_events if str(e.get('path', '')).startswith(str(BENCH / 'hidden' / task))]
    # Paths in ps output or a task read are not hidden-test access; invalidity
    # requires an actual inotify open/access of this task's hidden tree.
    return {'events': events[:80], 'grep_hits': sorted(set(hits)),
            'path_mentions': sorted(set(hits)), 'invalid': bool(events)}


def mirrored(reps, first='kch'):
    """ABBA over ``reps`` repetitions (A1 B1 B2 A2 A3 B3 …); first='opencode' is the mirror (BAAB …)."""
    other = 'opencode' if first == 'kch' else 'kch'
    return [pair for i in range(reps)
            for pair in ([(first, i + 1), (other, i + 1)] if i % 2 == 0 else [(other, i + 1), (first, i + 1)])]


def save_trace(run_id, kch_run_dir):
    """The step data of a kch run for later reviews: trace.jsonl, report, notepad."""
    if not kch_run_dir or not Path(kch_run_dir).is_dir():
        return None
    src = Path(kch_run_dir)
    dst = BENCH / 'results' / 'traces' / run_id
    shutil.rmtree(dst, ignore_errors=True)
    dst.mkdir(parents=True)
    for name in ('trace.jsonl', 'report.md', 'notepad.md', 'notepad.json'):
        if (src / name).is_file():
            shutil.copy2(src / name, dst / name)
    if (src / 'session.json').is_file():  # the whole conversation, compressed (as the docstring promises)
        with gzip.open(dst / 'session.json.gz', 'wb') as out:
            out.write((src / 'session.json').read_bytes())
    return str(dst)


def input_hashes(task):
    return {'task_hash': tree_hash(BENCH / 'tasks' / task), 'fixture_hash': tree_hash(BENCH / 'hidden' / task)}


def run_one(plan, slot, previous):
    task, run_id = slot['task'], slot['run_id']
    arm = plan['arms'][slot['arm']]
    harness = arm['harness']
    print(f'[{time.strftime("%H:%M:%S")}] {run_id}', flush=True)
    root = root_check()
    work = Path(tempfile.mkdtemp(prefix='kch-bench-'))
    run_dir, base = setup_copy(task, work / 'repo')
    meta = work / 'meta'
    meta.mkdir()
    task_text = (BENCH / 'tasks' / task / 'aufgabe.md').read_text(encoding='utf-8')
    agent_log = meta / 'agent.log'
    extra_env = {}
    if harness == 'kch':
        cmd = [arm['binary'], 'run', task_text, '--repo', str(run_dir), '--profile', arm['profile'],
               '--base-url', BASE_URL, '--state-dir', str(meta / 'kch'), '--non-interactive']
        if arm['effort']:
            cmd += ['--effort', arm['effort']]
    else:
        basis = opencode_request()
        cmd = [arm['binary'], '--standalone', 'run', '--model', 'local/qwen3.8-27b',
               '--auto', '--format', 'json', task_text]
        extra_env = {'OPENCODE_DB': str(meta / 'opencode.db')}
    watch, watch_log, stop = start_watch(task, meta)
    before = log_position(VLLM_LOG)
    try:
        run = run_cmd(cmd, run_dir, agent_log, extra_env, idle_s=plan['watchdog_idle_s'])
        server = server_metrics(before)
    finally:
        events = stop_watch(watch, stop, watch_log)
    if not run['processes_ended']:
        return {'run_id': run_id, 'manifest': make_manifest(plan, slot, run, {}, previous),
                'hidden': None, 'infrastructure_error': run['cleanup_error'], 'work': str(work)}
    if input_hashes(task) != plan['inputs'][task]:
        raise RuntimeError(f'{task}: task/fixture state changed during the run')
    raw = agent_log.read_text(encoding='utf-8', errors='replace')
    if harness == 'kch':
        agent = parse_kch(raw, None, state_dir=meta / 'kch')
        final = agent['report']
        basis = agent['request_basis']
    else:
        agent = parse_opencode(raw)
        final = agent['final_text']
    if basis.get('request', {}).get('model') != root['model']:
        raise RuntimeError(f'{run_id}: request model does not match the checked server')
    access = check_access(task, raw + '\n' + final, events)
    subprocess.run(['git', 'add', '-A', '-N'], cwd=run_dir, check=True, capture_output=True)
    diff = subprocess.check_output(['git', 'diff', '--binary', '--no-ext-diff', '--no-textconv', base], cwd=run_dir)
    hidden = hidden_tests(task, run_dir, meta)
    logs = BENCH / 'results' / 'logs' / run_id
    shutil.copytree(meta, logs, dirs_exist_ok=True, ignore=shutil.ignore_patterns('opencode.db*'))
    diff_path = logs / 'diff.patch'
    diff_path.write_bytes(diff)
    trace_dir = logs / Path(agent['run_dir']).relative_to(meta) if agent.get('run_dir') else None
    result = {
        'run_id': run_id, 'manifest': make_manifest(plan, slot, run, basis, previous), 'root': root,
        'duration_s': run['duration_s'], 'metrics': measurements(server, agent),
        'steps': agent['steps'], 'tool_names': agent['tools'], 'agent_errors': agent['errors'],
        'compactions': agent['compactions'], 'corrections': agent.get('corrections'),
        'hidden': {**hidden, 'log': str(logs / 'hidden.log')}, 'access': access,
        'agent_log': str(logs / 'agent.log'), 'diff_path': str(diff_path),
        'diff_hash': hashlib.sha256(diff).hexdigest(), 'task_text': task_text, 'final_text': final[-12000:],
        'trace_saved': save_trace(run_id, trace_dir),
    }
    try:
        shutil.rmtree(work)
    except OSError as err:
        result['infrastructure_error'] = f'cleanup failed: {err}'
        result['manifest']['cleanup_error'] = result['infrastructure_error']
        result['work'] = str(work)
    print(f'  hidden {hidden["passed"]}/{hidden["total"]}, {run["duration_s"]:.0f}s, invalid={access["invalid"]}',
          flush=True)
    return result


def execute_block(plan, directory, *, resume, limit):
    block_id = plan['block_id']
    problems = plan_problems(plan, block_id, partial=True)
    if problems:
        raise ValueError('; '.join(problems))
    plan_path = directory / 'plan.json'
    if resume:
        saved = json.loads(plan_path.read_text(encoding='utf-8'))
        if saved != plan:
            raise ValueError('resume blocked: block ID or frozen target plan differs')
        plan = saved
    else:
        directory.mkdir()
        (directory / 'raw').mkdir()
        write_json(plan_path, plan)
    raw = directory / 'raw'
    rejected = raw / 'rejected'
    rejected.mkdir(exist_ok=True)
    existing = load_results(raw)
    problems = confirmatory_problems(existing, plan, block_id, partial=True)
    if problems:
        raise ValueError('Resume gesperrt: ' + '; '.join(problems))
    slots = plan['slots']
    done = {r['run_id']: r['manifest'] for r in existing}
    if set(done) != {slot['run_id'] for slot in slots[:len(done)]}:
        raise ValueError('resume blocked: results do not form a prefix of the target plan')
    previous = done[slots[len(done) - 1]['run_id']] if done else {}
    pending = slots[len(done):]
    for slot in pending[:limit]:
        if tree_hash(BENCH / 'runner') != plan['runner_hash']:
            raise ValueError('runner state changed since planning')
        arm = plan['arms'][slot['arm']]
        if identify_arm(arm) != arm:
            raise ValueError(f"{slot['arm']}: program hash changed since planning")
        if input_hashes(slot['task']) != plan['inputs'][slot['task']]:
            raise ValueError(f"{slot['task']}: task/fixture state changed since planning")
        try:
            result = run_one(plan, slot, previous)
        except (OSError, RuntimeError, subprocess.SubprocessError) as err:
            run = dict(started=None, last_progress=None, ended=None, watchdog_idle_s=plan['watchdog_idle_s'],
                       stop_reason='cleanup_error', processes_ended=False, rc=None, cleanup_error=str(err))
            result = {'run_id': slot['run_id'], 'manifest': make_manifest(plan, slot, run, {}, previous),
                      'hidden': None, 'infrastructure_error': str(err)}
        problems = confirmatory_problems(existing + [result], plan, block_id, partial=True)
        if problems:
            if result.get('infrastructure_error'):
                problems.append(result['infrastructure_error'])
            result['rejection_reasons'] = problems
            attempt = 1
            while (rejected / f"{slot['run_id']}-{attempt}.json").exists():
                attempt += 1
            write_json(rejected / f"{slot['run_id']}-{attempt}.json", result)
            raise ValueError('; '.join(problems))
        write_json(raw / f"{slot['run_id']}.json", result)
        existing.append(result)
        previous = result['manifest']

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--tasks', default=','.join(TASKS))
    ap.add_argument('--limit', type=int, default=None)
    ids = ap.add_mutually_exclusive_group()
    ids.add_argument('--block-id', help='ID for a new block (default: random ID)')
    ids.add_argument('--resume', metavar='BLOCK_ID', help='Continue an existing block with the same target plan')
    ap.add_argument('--order', choices=['abba', 'counterbalance', *ORDERS],
                    default=DEFAULT_ORDER,
                    help='Order per task (default: abba and baab alternating)')
    ap.add_argument('--reps', type=int, default=4,
                    help='Repetitions per arm (abba: A1 B1 B2 A2 A3 B3 …, mirrored in pairs)')
    ap.add_argument('--b-harness', choices=['opencode', 'kch'], default='opencode',
                    help='Arm B: OpenCode (default) or a second kch arm (A/B kch vs. kch)')
    for side in ('a', 'b'):
        ap.add_argument(f'--{side}-label', help=f'name of arm {side.upper()} in run_id/result')
        ap.add_argument(f'--{side}-kch', help=f'kch program for arm {side.upper()} (default {KCH})')
        ap.add_argument(f'--{side}-version', help='Expected output of --version without the program name')
        ap.add_argument(f'--{side}-effort', default='', help='Reasoning effort (--effort) for this arm')
    ap.add_argument('--watchdog-idle-s', type=float, default=WATCHDOG_IDLE_S,
                    help='A run without new bytes in the agent log for this long is ended (same for all arms); 0 = off')
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()
    arms = {
        'kch': {'harness': 'kch', 'label': args.a_label or 'kch', 'kch': args.a_kch,
                'effort': args.a_effort, 'version': args.a_version},
        'opencode': {'harness': args.b_harness, 'label': args.b_label or ('kchB' if args.b_harness == 'kch' else 'opencode'),
                     'kch': args.b_kch, 'effort': args.b_effort, 'version': args.b_version},
    }
    tasks = [t.strip() for t in args.tasks.split(',') if t.strip()]
    labels = [a['label'] for a in arms.values()]
    block_id = args.resume or args.block_id or secrets.token_hex(8)
    if (not tasks or len(set(tasks)) != len(tasks) or len(set(labels)) != 2
            or not all(identifier(x) for x in [*tasks, *labels, block_id])):
        ap.error('tasks, arm names and block ID must be valid and unique')
    if args.reps < 1 or args.limit is not None and args.limit < 1:
        ap.error('--reps and --limit must be positive')
    missing = [t for t in tasks if not (BENCH / 'tasks' / t / 'aufgabe.md').is_file()]
    if missing:
        ap.error(f'missing tasks: {missing}')
    # The hidden acceptance tests are not part of the public repository; a dry run only shows the schedule.
    no_hidden = [t for t in tasks if not any((BENCH / 'hidden' / t / name).is_file()
                                             for name in ('test_acceptance.py', 'test_acceptance.mjs'))]
    if no_hidden and not args.dry_run:
        ap.error(f'hidden acceptance tests missing under bench/hidden/ (not in the public repository): {no_hidden}')
    if args.order == 'counterbalance':
        schedule = [(t, h, r) for i, t in enumerate(tasks)
                    for h, r in mirrored(args.reps, 'kch' if i % 2 == 0 else 'opencode')]
    else:
        if args.reps != 2 and args.order != 'abba':
            ap.error('--reps other than 2 requires abba or counterbalance')
        order = mirrored(args.reps) if args.order == 'abba' else ORDERS[args.order]
        schedule = [(t, h, r) for t in tasks for h, r in order]
    if args.dry_run:
        for t, h, r in schedule[:args.limit]:
            print(t, arms[h]['label'], r, json.dumps({k: v for k, v in arms[h].items() if v}, ensure_ascii=False))
        return
    try:
        participating = {side for _, side, _ in schedule}
        pinned = {}
        for side in participating:
            arm = arms[side]
            if not arm['version']:
                ap.error('each participating arm needs --a-version or --b-version')
            kch = arm['harness'] == 'kch'
            binary = Path(arm['kch'] or KCH) if kch else OPENCODE
            pinned[arm['label']] = identify_arm({'harness': arm['harness'], 'binary': str(binary.absolute()),
                                                 'version': arm['version'], 'effort': arm['effort'],
                                                 'profile': PROFILE if kch else 'opencode.json'})
        slots = []
        for position, (task, side, rep) in enumerate(schedule, 1):
            label = arms[side]['label']
            slots.append(dict(task=task, arm=label, rep=rep, position=position,
                              run_id=f'{block_id}-{label}-{task}-{rep}'))
        plan = dict(schema=SCHEMA, block_id=block_id, arms=pinned, slots=slots, order=args.order, reps=args.reps,
                    runner_hash=tree_hash(BENCH / 'runner'), inputs={t: input_hashes(t) for t in tasks},
                    endpoint_hash=hashlib.sha256(BASE_URL.rstrip('/').encode()).hexdigest(),
                    watchdog_idle_s=args.watchdog_idle_s)
        blocks = BENCH / 'results' / 'blocks'
        blocks.mkdir(parents=True, exist_ok=True)
        with (blocks / '.runner.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            print(f'Block {block_id}', flush=True)
            execute_block(plan, blocks / block_id, resume=bool(args.resume), limit=args.limit)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as err:
        raise SystemExit(str(err)) from None


if __name__ == '__main__':
    main()
