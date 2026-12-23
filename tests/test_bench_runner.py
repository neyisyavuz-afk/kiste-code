"""Bench runner: kch against kch (a pinned release against the current one) in ABBA with several repetitions, and the
trace of every kch run kept in the results (step data for later reviews). No model is run here."""
import gzip
import hashlib
import json
import subprocess
import sys
import pytest
from pathlib import Path

RUNNER = Path(__file__).resolve().parents[1] / 'bench' / 'runner' / 'run_bench.py'


def _module():
    from bench.runner import run_bench
    return run_bench


def test_trace_report_notes_and_session_are_kept(tmp_path, monkeypatch):
    bench = _module()
    monkeypatch.setattr(bench, 'BENCH', tmp_path / 'bench')
    run = tmp_path / 'kch-run'
    run.mkdir()
    (run / 'trace.jsonl').write_text('{"kind": "model", "step": 1}\n')
    (run / 'report.md').write_text('# Report – completed\n')
    (run / 'notepad.md').write_text('## Goal\nx\n')
    (run / 'session.json').write_text(json.dumps({'messages': [{'role': 'user', 'content': 'Task'}]}))
    saved = Path(bench.save_trace('v04-T05-cli-csv-1', run))
    assert saved == tmp_path / 'bench' / 'results' / 'traces' / 'v04-T05-cli-csv-1'
    assert (saved / 'trace.jsonl').read_text() == '{"kind": "model", "step": 1}\n'
    assert (saved / 'report.md').is_file() and (saved / 'notepad.md').is_file()
    assert json.loads(gzip.open(saved / 'session.json.gz').read())['messages'][0]['content'] == 'Task'
    assert bench.save_trace('x', tmp_path / 'missing') is None


def test_kch_against_kch_in_abba_with_three_repetitions(tmp_path):
    out = subprocess.run([sys.executable, str(RUNNER), '--dry-run', '--tasks', 'T05-cli-csv', '--reps', '3',
                          '--b-harness', 'kch', '--a-label', 'v03', '--a-kch', '/opt/kch03/bin/kch',
                          '--b-label', 'v04', '--b-effort', 'medium'],
                         capture_output=True, text=True, cwd=tmp_path, check=True).stdout.splitlines()
    assert [' '.join(line.split()[1:3]) for line in out] == ['v03 1', 'v04 1', 'v04 2', 'v03 2', 'v03 3', 'v04 3']
    assert '"effort": "medium"' in out[1] and '/opt/kch03' in out[0] and 'levers' not in out[1]


# ---- P0 (0.4.3): manifest, one watchdog rule, stop reasons ---------------------------------------------------
def test_stop_reasons_are_facts():
    bench = _module()
    assert bench.stop_reason(0) == 'exit' and bench.stop_reason(1) == 'exit_error'
    assert bench.stop_reason(143) == 'signal_15' and bench.stop_reason(-9) == 'signal_9'
    assert bench.stop_reason(-15, watchdog=True) == 'watchdog_idle'


def test_watchdog_ends_a_silent_run_and_keeps_a_talking_one(tmp_path, monkeypatch):
    bench = _module()
    monkeypatch.setattr(bench, 'key', lambda: 'k')
    silent = bench.run_cmd([sys.executable, '-c', 'import time; time.sleep(30)'], tmp_path, tmp_path / 'a.log',
                           idle_s=1, poll_s=0.2)
    assert silent['stop_reason'] == 'watchdog_idle' and silent['ended'] - silent['started'] < 20
    assert silent['last_progress'] <= silent['ended']
    talking = bench.run_cmd([sys.executable, '-u', '-c', 'import time\nfor i in range(6):\n print(i); time.sleep(0.4)'],
                            tmp_path, tmp_path / 'b.log', idle_s=1, poll_s=0.2)
    assert talking['stop_reason'] == 'exit' and talking['rc'] == 0




def block_fixture(block_id='compare'):
    from bench.runner.comparison import METRICS, SCHEMA, make_manifest

    arms = {label: dict(harness='kch', binary=f'/pinned/{label}/kch', version=version,
                        binary_hash=char * 64, profile='p', effort='xhigh')
            for label, version, char in [('candidate', '0.4.4', 'a'), ('baseline', '0.4.2', 'b')]}
    slots = [dict(task='ticket', arm=label, rep=1, position=i, run_id=f'{block_id}-{label}-ticket-1')
             for i, label in enumerate(arms, 1)]
    plan = dict(schema=SCHEMA, block_id=block_id, arms=arms, order='abba', reps=1,
                slots=slots, runner_hash='c' * 64, endpoint_hash='f' * 64, watchdog_idle_s=5,
                inputs={'ticket': {'task_hash': 'd' * 64, 'fixture_hash': 'e' * 64}})
    results = []
    for slot in slots:
        basis = dict(request_source='kch.start.request', request={'model': 'm', 'max_tokens': 100},
                     context_window=1500, observed_profile='p', observed_version=arms[slot['arm']]['version'])
        run = dict(rc=0, stop_reason='exit', started=1, last_progress=2, ended=3,
                   watchdog_idle_s=5, processes_ended=True, cleanup_error=None)
        manifest = make_manifest(plan, slot, run, basis, results[-1]['manifest'] if results else {})
        results.append(dict(run_id=slot['run_id'], manifest=manifest, duration_s=2,
                            metrics=dict.fromkeys(METRICS), access={'invalid': False},
                            hidden=dict(passed=1, failed=0, total=1)))
    return plan, results


def test_confirmatory_validation_requires_a_block_and_every_slot():
    bench = _module()
    plan, results = block_fixture()
    assert bench.confirmatory_problems([])
    assert bench.confirmatory_problems([], plan, 'compare')
    assert bench.confirmatory_problems(results[:1], plan, 'compare')
    assert bench.confirmatory_problems(results + results[:1], plan, 'compare')
    assert not bench.confirmatory_problems(results, plan, 'compare')


@pytest.mark.parametrize('field,value', [
    ('schema', 1), ('block_id', 'other'), ('version', '0.4.3'), ('observed_version', '0.4.3'),
    ('task_hash', None), ('fixture_hash', '0' * 64), ('runner_hash', '0' * 64),
    ('binary_hash', None), ('request', {}), ('processes_ended', False), ('stop_reason', 'unknown'),
])
def test_manifest_field_must_match_plan(field, value):
    bench = _module()
    plan, results = block_fixture()
    results[0]['manifest'][field] = value
    assert bench.confirmatory_problems(results, plan, 'compare')


def test_mixed_block_is_rejected_before_runner_can_resume(tmp_path, monkeypatch):
    bench = _module()
    plan, _ = block_fixture()
    foreign_plan, foreign = block_fixture('foreign')
    block = tmp_path / 'compare'
    raw = block / 'raw'
    raw.mkdir(parents=True)
    bench.write_json(block / 'plan.json', foreign_plan)
    with pytest.raises(ValueError, match='target plan'):
        bench.execute_block(plan, block, resume=True, limit=None)
    bench.write_json(block / 'plan.json', plan)
    foreign[0]['run_id'] = plan['slots'][0]['run_id']
    bench.write_json(raw / f"{foreign[0]['run_id']}.json", foreign[0])
    monkeypatch.setattr(bench, 'run_one', lambda *args: pytest.fail('run started'))
    with pytest.raises(ValueError, match='foreign.*run ID'):
        bench.execute_block(plan, block, resume=True, limit=None)


def test_resume_runs_only_pending_slots_with_original_predecessor(tmp_path, monkeypatch):
    bench = _module()
    plan, results = block_fixture()
    block = tmp_path / 'compare'
    monkeypatch.setattr(bench, 'input_hashes', plan['inputs'].__getitem__)
    monkeypatch.setattr(bench, 'tree_hash', lambda _: plan['runner_hash'])
    monkeypatch.setattr(bench, 'identify_arm', lambda arm: arm)
    called = []

    def fake_run(_plan, slot, previous):
        called.append((slot['position'], previous.get('run_id')))
        return results[slot['position'] - 1]

    monkeypatch.setattr(bench, 'run_one', fake_run)
    bench.execute_block(plan, block, resume=False, limit=1)
    bench.execute_block(plan, block, resume=True, limit=None)
    assert called == [(1, None), (2, results[0]['run_id'])]
    assert not bench.confirmatory_problems(bench.load_results(block / 'raw'), plan, 'compare')


def test_summary_gate_and_grouping_use_manifests(tmp_path, monkeypatch, capsys):
    from bench.runner import summarize

    bench = _module()
    plan, results = block_fixture()
    block = tmp_path / 'compare'
    raw = block / 'raw'
    raw.mkdir(parents=True)
    bench.write_json(block / 'plan.json', plan)
    monkeypatch.setattr(summarize, 'BLOCKS', tmp_path)
    monkeypatch.setattr(sys, 'argv', ['summarize.py', '--block', 'compare'])
    with pytest.raises(SystemExit) as exc:
        summarize.main()
    assert exc.value.code == 1
    assert 'comparison locked' in capsys.readouterr().err
    for result in results:
        bench.write_json(raw / f"{result['run_id']}.json", {**result, 'task': 'wrong', 'arm': 'wrong'})
    summarize.main()
    out = capsys.readouterr().out
    assert '| ticket | candidate | 0.4.4 |' in out
    assert '| ticket | baseline | 0.4.2 |' in out
    assert 'wrong' not in out and 'not available' in out


def test_blind_packages_preserve_diff_bytes_and_require_both_verdicts(tmp_path):
    from bench.runner import blind_scores, summarize

    bench = _module()
    _, results = block_fixture()
    diff = b'+kch 0.4.4\r\n'
    for i, result in enumerate(results):
        path = tmp_path / (result['run_id'] + '.patch')
        path.write_bytes(diff)
        # one side per heading: the German one (older reports) and the English one
        heading = '## Laufdaten\nModellschritte 500' if i == 0 else '## Run data\nModel steps 500'
        result.update(diff_path=str(path), diff_hash=hashlib.sha256(diff).hexdigest(),
                      task_text='Ticket', final_text='kch 0.4.4\n\n' + heading)
    output = blind_scores.export_pairs(tmp_path, results)
    pair, = output.iterdir()
    assert (pair / '1' / 'diff.patch').read_bytes() == diff
    for side in ('1', '2'):
        final = (pair / side / 'final.txt').read_text()
        assert '0.4.4' not in final and 'Modellschritte' not in final and 'Model steps' not in final
    assert {p.name for p in (pair / '1').iterdir()} == {'diff.patch', 'final.txt', 'hidden.json'}
    score = dict.fromkeys(summarize.CRITERIA, 2)
    scores = {f'{pair.name}/1': score}
    bench.write_json(tmp_path / 'blind-scores.json', scores)
    assert summarize.load_scores(tmp_path) == {}
    scores[f'{pair.name}/2'] = score
    bench.write_json(tmp_path / 'blind-scores.json', scores)
    assert len(summarize.load_scores(tmp_path)) == 2


@pytest.mark.parametrize('watchdog', [True, False])
def test_supervisor_reaps_detached_child_even_if_parent_exits_early(tmp_path, monkeypatch, watchdog):
    bench = _module()
    monkeypatch.setattr(bench, 'key', lambda: 'dummy')
    child = ("import os, signal, time; from pathlib import Path; "
             "signal.signal(signal.SIGTERM, signal.SIG_IGN); Path('child.pid').write_text(str(os.getpid())); time.sleep(60)")
    parent = f"""
import os, signal, subprocess, sys, time
from pathlib import Path
def stop(sig, frame):
    print('shutdown', flush=True)
    sys.exit(0)
signal.signal(signal.SIGTERM, stop)
subprocess.Popen([sys.executable, '-c', {child!r}], start_new_session=True)
while not Path('child.pid').exists():
    time.sleep(.01)
if {watchdog}:
    time.sleep(60)
"""
    log = tmp_path / 'agent.log'
    result = bench.run_cmd([sys.executable, '-c', parent], tmp_path, log, idle_s=.6, poll_s=.05, grace_s=.15)
    assert result['processes_ended']
    assert result['stop_reason'] == ('watchdog_idle' if watchdog else 'exit')
    assert not (Path('/proc') / (tmp_path / 'child.pid').read_text()).exists()
    if watchdog:
        assert 'shutdown' in log.read_text()
        assert result['last_progress'] == pytest.approx(result['started'])


def test_hidden_skipped_if_process_cleanup_cannot_be_proven(tmp_path, monkeypatch):
    bench = _module()
    plan, _ = block_fixture()
    monkeypatch.setattr(bench, 'BENCH', tmp_path)
    (tmp_path / 'tasks' / 'ticket').mkdir(parents=True)
    (tmp_path / 'tasks' / 'ticket' / 'aufgabe.md').write_text('Ticket')
    sandbox = tmp_path / 'sandbox'
    sandbox.mkdir()
    monkeypatch.setattr(bench.tempfile, 'mkdtemp', lambda **kw: str(sandbox))
    monkeypatch.setattr(bench, 'root_check', lambda: {})
    monkeypatch.setattr(bench, 'setup_copy', lambda *args: (sandbox, 'base'))
    monkeypatch.setattr(bench, 'start_watch', lambda *args: (None, None, None))
    monkeypatch.setattr(bench, 'stop_watch', lambda *args: [])
    monkeypatch.setattr(bench, 'hidden_tests', lambda *args: pytest.fail('hidden evaluation started'))
    monkeypatch.setattr(bench, 'run_cmd', lambda *a, **k: dict(
        rc=None, stop_reason='cleanup_error', started=1, last_progress=2, ended=3,
        watchdog_idle_s=5, processes_ended=False, cleanup_error='child still running'))
    result = bench.run_one(plan, plan['slots'][0], {})
    assert result['hidden'] is None and result['infrastructure_error'] == 'child still running'


def test_request_basis_is_allowlisted_and_has_historical_provenance():
    bench = _module()
    conf = {'model': 'm', 'context_window': 1500, 'reply_tokens': 100, 'profile': 'p', 'api_key': 'fake-secret',
            'extra_body': {'headers': {'token': 'fake-secret'}, 'top_k': 20}}
    legacy = bench.kch_request([{'kind': 'start', 'config': conf}])
    modern = bench.kch_request([{'kind': 'start', 'config': conf, 'version': '0.4.3',
                                 'request': {'model': 'm', 'max_tokens': 80, 'headers': 'fake-secret',
                                             'reasoning': {'effort': 'high', 'extra': 'fake-secret'}}}])
    assert legacy['request'] == {'model': 'm', 'max_tokens': 100, 'top_k': 20}
    assert legacy['request_source'] == 'kch.start.config (historisch)'
    assert modern['request_source'] == 'kch.start.request'
    assert modern['request']['reasoning'] == {'effort': 'high'}
    assert 'fake-secret' not in json.dumps([legacy, modern])


def test_common_passive_measurements_distinguish_zero_and_unavailable(tmp_path, monkeypatch):
    bench = _module()
    path = tmp_path / 'vllm.log'
    monkeypatch.setattr(bench, 'VLLM_LOG', path)
    assert all(v is None for v in bench.server_metrics(bench.log_position(path)).values())
    path.write_text('old\n')
    pos = bench.log_position(path)
    with path.open('a') as log:
        log.write('Request finished: prompt_tokens=12 generated_tokens=2 cached_tokens=0\n')
        log.write('"POST /v1/chat/completions HTTP/1.1" 200 OK\n')
    metrics = bench.server_metrics(pos)
    assert metrics == dict(requests=1, prompt=12, generated=2, cached=0, http_5xx=0)
    with path.open('a') as log:
        log.write('Request finished: prompt_tokens=4 generated_tokens=1\n')
    assert bench.server_metrics(pos)['cached'] is None
    path.rename(path.with_suffix('.old'))
    path.write_text('Request finished: prompt_tokens=100 generated_tokens=1 cached_tokens=50\n')
    assert all(v is None for v in bench.server_metrics(pos).values())

    kch_trace = [{'kind': 'start'}, {'kind': 'tool', 'name': 'shell', 'command': 'pytest', 'error': 'refused'}]
    (tmp_path / 'trace.jsonl').write_text('\n'.join(map(json.dumps, kch_trace)))
    (tmp_path / 'session.json').write_text(json.dumps({'facts': {'tests': [{'source': 'run_tests'}]}}))
    kch = bench.measurements(metrics, bench.parse_kch('', tmp_path))
    oc_tool = {'type': 'tool_use', 'part': {'tool': 'bash', 'state': {'status': 'error'}}}
    oc = bench.measurements(metrics, bench.parse_opencode(json.dumps(oc_tool)))
    assert kch == {**oc, 'recorded_tests': 1}
    assert oc['recorded_tests'] is None and oc['tool_errors'] == oc['tool_results'] == 1


def test_supervisor_idle_clock_never_rereads_wall_time(tmp_path):
    supervisor = RUNNER.with_name('watch_agent.py')
    code = """
import runpy, sys
from pathlib import Path
supervise = runpy.run_path(sys.argv[1])['supervise']
times = iter((1e9,))
supervise.__globals__['time'].time = lambda: next(times)
run = supervise([sys.executable, '-c', 'import time; time.sleep(20)'],
                Path('agent.log'), idle_s=.15, poll_s=.02, grace_s=.1)
assert run['idle'] and run['cleanup_error'] is None
assert run['started'] == run['last_progress'] == 1e9
"""
    subprocess.run([sys.executable, '-c', code, str(supervisor)], cwd=tmp_path, check=True, timeout=5)


@pytest.mark.parametrize('bad', ['access', 'cleanup'])
def test_rejected_attempt_is_preserved_and_resume_retries(tmp_path, monkeypatch, bad, capsys):
    import copy
    from bench.runner import summarize
    bench = _module()
    plan, results = block_fixture()
    block = tmp_path / 'compare'
    monkeypatch.setattr(bench, 'input_hashes', plan['inputs'].__getitem__)
    monkeypatch.setattr(bench, 'tree_hash', lambda _: plan['runner_hash'])
    monkeypatch.setattr(bench, 'identify_arm', lambda arm: arm)
    rejected = copy.deepcopy(results[0])
    if bad == 'access':
        rejected['access']['invalid'] = True
    else:
        rejected['manifest']['cleanup_error'] = 'cleanup failed'
        rejected['infrastructure_error'] = 'cleanup failed'
    attempts = iter([rejected, *results])
    monkeypatch.setattr(bench, 'run_one', lambda *args: next(attempts))
    with pytest.raises(ValueError):
        bench.execute_block(plan, block, resume=False, limit=None)
    files = list((block / 'raw' / 'rejected').glob('*.json'))
    assert len(files) == 1 and json.loads(files[0].read_text())['manifest']['arm'] == 'candidate'
    bench.execute_block(plan, block, resume=True, limit=None)
    assert len(bench.load_results(block / 'raw')) == 2
    summarize.summarize(results, {}, [rejected])
    assert '| 1 |' in capsys.readouterr().out


def test_empty_readable_server_log_counts_zero(tmp_path, monkeypatch):
    bench = _module()
    path = tmp_path / 'log'
    path.write_text('')
    monkeypatch.setattr(bench, 'VLLM_LOG', path)
    assert bench.server_metrics(bench.log_position(path))['requests'] == 0
    assert isinstance(bench.WATCHDOG_IDLE_S, float)
    assert 'aa' not in bench.ORDERS and 'bb' not in bench.ORDERS


def test_resume_preserves_numeric_plan_representation(tmp_path, monkeypatch):
    import copy
    bench = _module()
    plan, results = block_fixture()
    block = tmp_path / 'compare'
    monkeypatch.setattr(bench, 'input_hashes', plan['inputs'].__getitem__)
    monkeypatch.setattr(bench, 'tree_hash', lambda _: plan['runner_hash'])
    monkeypatch.setattr(bench, 'identify_arm', lambda arm: arm)
    monkeypatch.setattr(bench, 'run_one', lambda p, slot, previous: results[slot['position'] - 1])
    bench.execute_block(plan, block, resume=False, limit=1)
    new_plan = copy.deepcopy(plan)
    new_plan['watchdog_idle_s'] = 5.0
    bench.execute_block(new_plan, block, resume=True, limit=None)
    assert len(bench.load_results(block / 'raw')) == 2


def test_interrupted_supervisor_is_killed_after_timeout(tmp_path, monkeypatch):
    bench = _module()
    monkeypatch.setattr(bench, 'key', lambda: 'key')
    class Supervisor:
        def __init__(self):
            self.calls = 0
            self.killed = False
        def communicate(self, *args, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise KeyboardInterrupt()
            if self.calls == 2:
                assert kwargs['timeout'] > 36
                raise subprocess.TimeoutExpired('watcher', kwargs['timeout'])
            return '', ''
        def terminate(self):
            pass
        def kill(self):
            self.killed = True
    watcher = Supervisor()
    monkeypatch.setattr(bench.subprocess, 'Popen', lambda *args, **kwargs: watcher)
    with pytest.raises(KeyboardInterrupt):
        bench.run_cmd(['cmd'], tmp_path, tmp_path / 'log')
    assert watcher.killed and watcher.calls == 3


def test_runner_exception_is_recorded_as_rejected_attempt(tmp_path, monkeypatch):
    bench = _module()
    plan, _ = block_fixture()
    monkeypatch.setattr(bench, 'input_hashes', plan['inputs'].__getitem__)
    monkeypatch.setattr(bench, 'tree_hash', lambda _: plan['runner_hash'])
    monkeypatch.setattr(bench, 'identify_arm', lambda arm: arm)
    def fail(*args):
        raise OSError('infrastructure down')
    monkeypatch.setattr(bench, 'run_one', fail)
    block = tmp_path / 'compare'
    with pytest.raises(ValueError, match='infrastructure down'):
        bench.execute_block(plan, block, resume=False, limit=None)
    path, = (block / 'raw' / 'rejected').glob('*.json')
    rejected = json.loads(path.read_text())
    assert rejected['manifest']['arm'] == 'candidate'
    assert rejected['infrastructure_error'] == 'infrastructure down'
    assert not bench.load_results(block / 'raw')


def test_toolchain_env_only_when_asked(monkeypatch, tmp_path):
    rb = _module()
    for name in ('BENCH_CHROME', 'BENCH_NODE_TYPES', 'NODE_OPTIONS'):
        monkeypatch.delenv(name, raising=False)
    assert rb.hidden_env() == {} and rb.node_types_env() == {}
    monkeypatch.setenv('BENCH_CHROME', '/usr/bin/google-chrome')
    monkeypatch.setenv('BENCH_NODE_TYPES', str(tmp_path))
    env = rb.hidden_env()
    assert env['PYTEST_PLUGINS'] == 'pytest_system_chrome' and str(rb.RUNNER) in env['PYTHONPATH']
    assert env['NODE_PATH'] == str(tmp_path / 'node_modules')
    assert env['NODE_OPTIONS'] == f'--import {rb.RUNNER / "node_strip_types.mjs"}'
    assert (rb.RUNNER / 'node_strip_types.mjs').is_file() and (rb.RUNNER / 'pytest_system_chrome.py').is_file()


@pytest.mark.parametrize('package', ['kiste_code', 'kch'])
def test_an_arm_with_its_own_environment_is_pinned_by_its_installed_package(tmp_path, package):
    bench = _module()
    (tmp_path / 'lib' / package).mkdir(parents=True)
    code = tmp_path / 'lib' / package / '__init__.py'
    code.write_text('A = 1\n')
    (tmp_path / 'bin').mkdir()
    for name, body in (('kcode', 'echo kcode 0.5.0'),
                       ('python', f'for code; do :; done; cd "{tmp_path}/lib" && exec "{sys.executable}" -S -c "$code"')):
        (tmp_path / 'bin' / name).write_text(f'#!/bin/sh\n{body}\n')
        (tmp_path / 'bin' / name).chmod(0o755)
    arm = {'harness': 'kch', 'binary': str(tmp_path / 'bin' / 'kcode'), 'version': '0.5.0'}
    first = bench.identify_arm(arm)['binary_hash']
    code.write_text('A = 2\n')  # another release behind the same launcher
    assert bench.identify_arm(arm)['binary_hash'] != first


def test_a_hidden_test_that_hangs_ends_the_run(tmp_path, monkeypatch):
    bench = _module()
    hidden = tmp_path / 'hidden' / 'T'
    hidden.mkdir(parents=True)
    (hidden / 'test_acceptance.py').write_text('import time\n\n\ndef test_x():\n    time.sleep(60)\n')
    monkeypatch.setattr(bench, 'BENCH', tmp_path)
    monkeypatch.setattr(bench, 'KCH_PY', sys.executable)
    monkeypatch.setattr(bench, 'HIDDEN_TIMEOUT_S', 0.5)
    with pytest.raises(subprocess.TimeoutExpired):
        bench.hidden_tests('T', tmp_path, tmp_path / 'log')
