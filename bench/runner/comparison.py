"""One validation gate for resuming and publishing a benchmark block."""
import hashlib
import json
import re
import signal
from itertools import product
from math import isfinite

SCHEMA = 2
METRICS = ('requests', 'prompt', 'generated', 'cached', 'http_5xx', 'tool_results', 'tool_errors', 'recorded_tests')


def block_hash(plan):
    return hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def is_hash(value):
    return isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value) is not None


def identifier(value):
    return isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', value) is not None


def number(value):
    return type(value) is int or (type(value) is float and isfinite(value))


def stop_reason(rc, watchdog=False):
    if watchdog:
        return 'watchdog_idle'
    if rc == 0:
        return 'exit'
    if rc is not None and rc < 0:
        return f'signal_{-rc}'
    if rc is not None and rc > 128 and rc - 128 in {s.value for s in signal.Signals}:
        return f'signal_{rc - 128}'
    return 'exit_error'


def make_manifest(plan, slot, run, basis, previous):
    return {
        'schema': SCHEMA, 'block_id': plan['block_id'], 'plan_hash': block_hash(plan),
        **slot, **plan['arms'][slot['arm']], **plan['inputs'][slot['task']],
        'runner_hash': plan['runner_hash'], **basis,
        **{k: run[k] for k in ('started', 'last_progress', 'ended', 'watchdog_idle_s',
                               'stop_reason', 'processes_ended')},
        'exit_code': run['rc'], 'cleanup_error': run['cleanup_error'],
        'cache': {'previous_run': previous.get('run_id'), 'previous_ended': previous.get('ended'),
                  'server_restarted_before': None},
    }


def plan_problems(plan, block_id, *, partial=False):
    if not isinstance(plan, dict) or plan.get('block_id') != block_id or not identifier(block_id):
        return ['Block-ID fehlt oder stimmt nicht']
    if plan.get('schema') != SCHEMA or not all(is_hash(plan.get(k)) for k in ('runner_hash', 'endpoint_hash')):
        return ['Planschema, Runner- oder Endpunkt-Hash fehlt oder ist falsch']
    if not number(plan.get('watchdog_idle_s')) or plan['watchdog_idle_s'] < 0:
        return ['Watchdog-Regel fehlt oder ist ungültig']
    arms, inputs, slots, reps = (plan.get(k) for k in ('arms', 'inputs', 'slots', 'reps'))
    if (not isinstance(arms, dict) or not arms or not isinstance(inputs, dict) or not inputs
            or not isinstance(slots, list) or not slots or type(reps) is not int or reps < 1):
        return ['Leerer oder unvollständiger Sollplan']
    if not isinstance(plan.get('order'), str) or not plan['order']:
        return ['Laufreihenfolge fehlt']
    for label, arm in arms.items():
        if (not identifier(label) or not isinstance(arm, dict)
                or set(arm) != {'harness', 'version', 'binary', 'binary_hash', 'profile', 'effort'}
                or arm.get('harness') not in ('kch', 'opencode')
                or not all(isinstance(arm.get(k), str) and arm[k] for k in ('version', 'binary', 'profile'))
                or not is_hash(arm.get('binary_hash')) or not isinstance(arm.get('effort'), str)):
            return [f'{label}: Arm-Pin oder Profil fehlt oder ist ungültig']
    for task, hashes in inputs.items():
        if (not identifier(task) or not isinstance(hashes, dict) or set(hashes) != {'task_hash', 'fixture_hash'}
                or not all(
                is_hash(hashes.get(k)) for k in ('task_hash', 'fixture_hash'))):
            return [f'{task}: Aufgaben-/Fixture-Hash fehlt oder ist ungültig']
    expected = set(product(inputs, arms, range(1, reps + 1)))
    seen = set()
    for pos, slot in enumerate(slots, 1):
        if not isinstance(slot, dict) or set(slot) != {'task', 'arm', 'rep', 'run_id', 'position'}:
            return ['Ungültige Sollposition']
        task, arm, rep = (slot.get(k) for k in ('task', 'arm', 'rep'))
        if (not identifier(task) or not identifier(arm) or type(rep) is not int
                or (task, arm, rep) not in expected - seen
                or slot.get('position') != pos or slot.get('run_id') != f'{block_id}-{arm}-{task}-{rep}'):
            return [f'Ungültige oder doppelte Sollposition {pos}']
        seen.add((task, arm, rep))
    if len({s['run_id'] for s in slots}) != len(slots):
        return ['Doppelte Lauf-ID im Sollplan']
    if not partial and (len(arms) != 2 or seen != expected):
        return ['Sollplan enthält keinen vollständigen A/B-Block']
    return []


def confirmatory_problems(results, plan=None, block_id=None, *, partial=False):
    """Validate embedded manifests against the independent, frozen schedule."""
    problems = plan_problems(plan, block_id, partial=partial)
    if problems:
        return problems
    expected = {s['run_id']: s for s in plan['slots']}
    seen = set()
    bases = {}
    manifests = {}
    digest = block_hash(plan)
    for result in results:
        m = result.get('manifest') if isinstance(result, dict) else None
        if not isinstance(m, dict):
            problems.append('Lauf ohne Pflichtmanifest')
            continue
        run_id = m.get('run_id')
        if not identifier(run_id) or run_id not in expected or run_id in seen:
            problems.append(f'{run_id}: fremde oder doppelte Lauf-ID')
            continue
        seen.add(run_id)
        manifests[run_id] = m
        slot = expected[run_id]
        required = {'schema': SCHEMA, 'block_id': block_id, 'plan_hash': digest, **slot,
                    **plan['arms'][slot['arm']], **plan['inputs'][slot['task']],
                    'runner_hash': plan['runner_hash'], 'watchdog_idle_s': plan['watchdog_idle_s']}
        wrong = [k for k, v in required.items() if type(m.get(k)) is not type(v) or m[k] != v]
        if wrong or result.get('run_id') != run_id:
            problems.append(f'{run_id}: Manifest weicht vom Sollplan ab ({", ".join(wrong or ["run_id"])})')
        request = m.get('request')
        source = m.get('request_source')
        observed_version = m.get('observed_version')
        if (source not in ('kch.start.request', 'kch.start.config (historisch)', 'opencode.json')
                or (source == 'opencode.json') != (required['harness'] == 'opencode')
                or not isinstance(request, dict) or not isinstance(request.get('model'), str) or not request['model']
                or type(request.get('max_tokens')) is not int or request['max_tokens'] < 1
                or type(m.get('context_window')) is not int or m['context_window'] < 1
                or (required['harness'] == 'kch' and m.get('observed_profile') != required['profile'])
                or (source == 'kch.start.request' and observed_version != required['version'])
                or (observed_version is not None and observed_version != required['version'])):
            problems.append(f'{run_id}: Request-Basis, beobachtete Version oder Profil fehlt oder weicht ab')
        basis = (source, request, m.get('context_window'))
        if bases.setdefault(slot['arm'], basis) != basis:
            problems.append(f'{run_id}: Request-Basis innerhalb des Arms weicht ab')
        marks = [m.get(k) for k in ('started', 'last_progress', 'ended')]
        stop = m.get('stop_reason')
        rc = m.get('exit_code')
        if (not all(map(number, marks)) or marks != sorted(marks) or type(rc) is not int
                or stop != stop_reason(rc, watchdog=stop == 'watchdog_idle')
                or (stop == 'watchdog_idle' and plan['watchdog_idle_s'] == 0)
                or m.get('processes_ended') is not True or 'cleanup_error' not in m or m['cleanup_error'] is not None):
            problems.append(f'{run_id}: Stop oder Prozessende unbelegt')
        cache = m.get('cache')
        previous_id = plan['slots'][slot['position'] - 2]['run_id'] if slot['position'] > 1 else None
        if (not isinstance(cache, dict) or set(cache) != {'previous_run', 'previous_ended', 'server_restarted_before'}
                or cache['previous_run'] != previous_id
                or (cache['previous_ended'] is not None if previous_id is None else not number(cache['previous_ended']))
                or (cache['server_restarted_before'] is not None and type(cache['server_restarted_before']) is not bool)):
            problems.append(f'{run_id}: Cache-Zustand fehlt')
        hidden, access = result.get('hidden'), result.get('access')
        if (not isinstance(access, dict) or access.get('invalid') is not False
                or not isinstance(hidden, dict)
                or any(type(hidden.get(k)) is not int or hidden[k] < 0 for k in ('passed', 'failed', 'total'))
                or hidden['total'] < 1 or hidden['passed'] + hidden['failed'] != hidden['total']):
            problems.append(f'{run_id}: Hidden-Ergebnis fehlt oder ist ungültig')
        metrics = result.get('metrics')
        if (not number(result.get('duration_s')) or result['duration_s'] < 0
                or not isinstance(metrics, dict) or set(metrics) != set(METRICS)
                or any(v is not None and (type(v) is not int or v < 0) for v in metrics.values())):
            problems.append(f'{run_id}: Metrikfelder fehlen oder sind ungültig')
    for m in manifests.values():
        cache = m.get('cache')
        if isinstance(cache, dict) and identifier(cache.get('previous_run')):
            previous = manifests.get(cache['previous_run'])
            if previous and cache.get('previous_ended') != previous.get('ended'):
                problems.append(f"{m['run_id']}: Ende des Vorgängerlaufs stimmt nicht")
    if not partial:
        missing = expected.keys() - seen
        if missing:
            problems.append('Fehlende Läufe: ' + ', '.join(sorted(missing)))
    return problems


def write_json(path, value):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    tmp.replace(path)


def load_results(directory):
    results = []
    for path in sorted(directory.glob('*.json')):
        result = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(result, dict) or result.get('run_id') != path.stem:
            raise ValueError(f'{path.name}: Lauf-ID stimmt nicht mit der Datei überein')
        results.append(result)
    return results


def load_comparison(blocks, block_id):
    if not identifier(block_id):
        raise ValueError('Ungültige Block-ID')
    directory = blocks / block_id
    plan = json.loads((directory / 'plan.json').read_text(encoding='utf-8'))
    results = load_results(directory / 'raw')
    problems = confirmatory_problems(results, plan, block_id)
    if problems:
        raise ValueError('Vergleich gesperrt: ' + '; '.join(problems))
    return directory, results
