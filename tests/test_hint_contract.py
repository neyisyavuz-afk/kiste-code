from __future__ import annotations
import ast, json, re, subprocess
from dataclasses import fields
from pathlib import Path
import pytest
from kiste_code import prompt
from kiste_code.agent import Agent
from kiste_code.config import Config
from kiste_code.model import ScriptedModel
from kiste_code.notepad import Notepad
from kiste_code.sandbox import Shell, Workspace
from kiste_code.storage import OutputStore
from kiste_code.tools import (PARAM_ALIASES, TOOL_FACTS, TOOL_SUGGESTIONS, RunFacts, ToolContext,
                              ToolError, build_registry)
CALL_RE = re.compile(r'(?<![A-Za-z0-9_.])([a-z][a-z0-9_]*[a-z0-9])\(([^()\n]*)\)')
PLACEHOLDER_RE = re.compile(r'<[^>\n]+>|\{[A-Za-z_][^{}\n]*\}|…|\.\.\.')
def _sample(spec):
    if not isinstance(spec, dict) or isinstance(spec.get('type'), list) or not spec.get('type'):
        return 'x'
    kind = spec['type']
    if kind == 'integer':
        return max(int(spec.get('minimum', 1)), 1)
    if kind == 'boolean':
        return False
    if kind == 'array':
        return []
    if kind == 'object':
        return {k: _sample((spec.get('properties') or {}).get(k, {})) for k in spec.get('required', [])}
    return spec['enum'][0] if spec.get('enum') else 'x'
def _value(node, spec):
    if isinstance(node, ast.Name):
        return _sample(spec)
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) and isinstance(node.operand, ast.Constant):
        return -node.operand.value
    if isinstance(node, ast.List):
        return [_value(v, (spec.get('items', {}) if isinstance(spec, dict) else {})) for v in node.elts]
    if isinstance(node, ast.Tuple):
        return [_value(v, {}) for v in node.elts]
    if isinstance(node, ast.Dict):
        return {_value(k, {}): _value(v, {}) for k, v in zip(node.keys, node.values)}
    raise ValueError(f'unsupported example value {type(node).__name__}')
def _args(name, argstr, tool):
    call = ast.parse(f'f({PLACEHOLDER_RE.sub("x", argstr)})', mode='eval').body
    assert isinstance(call, ast.Call)
    props = tool.parameters.get('properties', {})
    args = {}
    for i, node in enumerate(call.args):
        if i >= len(props):
            raise ValueError(f'{name}: too many positional arguments')
        key = list(props)[i]
        args[key] = _value(node, props[key])
    for kw in call.keywords:
        if kw.arg is None or kw.arg not in props:
            raise ValueError(f'{name}: parameter {kw.arg!r} is not a property (allowed: {", ".join(props)})')
        args[kw.arg] = _value(kw.value, props[kw.arg])
    return args
def _module_texts():
    root = Path(__file__).resolve().parents[1] / 'kiste_code'
    out = []
    for path in sorted(root.rglob('*.py')):
        tree = ast.parse(path.read_text(encoding='utf-8'))
        docs = {id(n.body[0].value) for n in ast.walk(tree)
                if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                and n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)
                and isinstance(n.body[0].value.value, str)}
        def visit(node):
            if isinstance(node, ast.JoinedStr):
                out.append((f'{path.name}:{node.lineno}', ''.join(
                    v.value if isinstance(v, ast.Constant) and isinstance(v.value, str) else 'x'
                    for v in node.values)))
                return
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
                out.append((f'{path.name}:{node.lineno}', node.value))
            for child in ast.iter_child_nodes(node):
                visit(child)
        visit(tree)
    return out
def _schema_texts(registry):
    out = []
    for schema in registry.schemas():
        fn = schema['function']
        out.append((f'schema:{fn["name"]}', fn.get('description', '')))
        def walk(value, where):
            if isinstance(value, dict):
                if isinstance(value.get('description'), str):
                    out.append((f'schema:{fn["name"]}:{where}', value['description']))
                for k, v in value.items():
                    walk(v, f'{where}.{k}')
            elif isinstance(value, list):
                for i, v in enumerate(value):
                    walk(v, f'{where}[{i}]')
        walk(fn.get('parameters', {}), 'parameters')
    return out
@pytest.fixture
def probe(tmp_path):
    repo = tmp_path / 'repo'
    (repo / 'tests').mkdir(parents=True)
    (repo / 'calc.py').write_text('def add(a, b):\n    return a - b\n')
    (repo / 'tests' / 'test_calc.py').write_text('from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n')
    (repo / 'big.py').write_text(''.join(f'line_{i:04d} = {i}\n' for i in range(900)))
    for i in range(220):
        (repo / f'item_{i:03d}.txt').write_text(f'{i}\n')
    (repo / 'needle.txt').write_text(''.join(f'needle line {i}\n' for i in range(80)))
    (repo / 'big2.py').write_text(''.join(f'V{i} = {i}\n' for i in range(700)))
    subprocess.run(['git', 'init', '-q', '-b', 'main'], cwd=repo, check=True)
    subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'add', '-A'],
                   cwd=repo, check=True)
    subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-qm', 'start'],
                   cwd=repo, check=True)
    (repo / 'changes.py').write_text(''.join(f'X{i} = {i}\n' for i in range(900)))
    cfg = Config(sandbox='none', state_dir=str(tmp_path / 'state'), base_url='http://127.0.0.1:1/v1',
                 model='test-model', test_command='true', sandbox_network=False)
    ws = Workspace(repo)
    ctx = ToolContext(ws, Shell(ws, 'none'), OutputStore(tmp_path / 'run'), Notepad(tmp_path / 'n.md'),
                      RunFacts(), inline_chars=12000, cfg=cfg)
    return build_registry(cfg, browser=True, search=True, github=True), ctx, repo
def _call(registry, ctx, name, **args):
    tool, clean = registry.parse(name, json.dumps(args))
    return tool.handler(ctx, clean)
def _contiguous(outputs, pattern):
    rx = re.compile(pattern)
    pages = [tuple(int(x) for x in m.groups()) for out in outputs if (m := rx.search(out))]
    assert pages, outputs[:1]
    total = pages[0][2]
    assert pages[0][0] == 1 and pages[-1][1] == total, pages
    for (_, end, count), (first, _, _) in zip(pages, pages[1:]):
        assert count == total and first == end + 1, pages
    return total
def _run(registry, ctx, name, argstr):
    _, clean = registry.parse(name, json.dumps(_args(name, argstr, registry.tools[name])))
    return registry.tools[name].handler(ctx, clean)
def _calls(text, names):
    return [(m.group(1), m.group(2)) for m in CALL_RE.finditer(text) if m.group(1) in names]
def test_every_model_facing_hint_is_valid(probe):
    registry, ctx, repo = probe
    tools = registry.tools
    all_props = {p for t in tools.values() for p in t.parameters.get('properties', {})}
    texts = _module_texts() + _schema_texts(registry) + [
        ('prompt.system', prompt.system_prompt('repo')), ('prompt.notes_turn', prompt.NOTES_TURN)]
    failures = []
    for where, text in texts:
        for m in CALL_RE.finditer(text):
            name, argstr = m.group(1), m.group(2)
            if name not in tools:
                call_like = ('_' in name or re.match(r'^\s*[a-z_][a-z0-9_]*\s*=', argstr)
                             or re.fullmatch(r'\s*(?:…|\.\.\.|["\'][^"\']*["\']|\d+)\s*', argstr))
                if call_like:
                    failures.append(f'{where}: unknown tool in call form {m.group(0)}')
                continue
            try:
                args = _args(name, argstr, tools[name])
                parsed_tool, _ = registry.parse(name, json.dumps(args))
                if parsed_tool is not tools[name]:
                    failures.append(f'{where}: {name} resolved to another tool')
            except (ValueError, ToolError, SyntaxError) as err:
                failures.append(f'{where}: {name}({argstr}) failed: {err}')
    prose_param = re.compile(r'\b([a-z][a-z0-9_]*)\s*=\s*\[\s*(?:\.\.\.|…)\s*\]')
    for where, text in texts:
        names = {m.group(1) for m in CALL_RE.finditer(text) if m.group(1) in tools}
        for m in prose_param.finditer(text):
            p = m.group(1)
            if p not in all_props and p not in PARAM_ALIASES:
                failures.append(f'{where}: prose names parameter {p!r}: {m.group(0)}')
            elif len(names) == 1 and p not in tools[next(iter(names))].parameters.get('properties', {}) \
                    and p not in PARAM_ALIASES:
                failures.append(f'{where}: {next(iter(names))} has no parameter {p!r}: {m.group(0)}')
    vocab = set(tools) | all_props | set(PARAM_ALIASES) | set(PARAM_ALIASES.values())
    vocab |= {f.name for f in fields(Config)} | {'kiste_code'}
    for tool in tools.values():
        for spec in tool.parameters.get('properties', {}).values():
            if isinstance(spec, dict):
                vocab.update(map(str, spec.get('enum') or []))
    prompt_texts = [('prompt.system', prompt.system_prompt('repo')), ('prompt.notes_turn', prompt.NOTES_TURN)]
    for key, value in vars(prompt).items():
        if isinstance(value, str) and not key.startswith('__') and key != 'system_prompt':
            prompt_texts.append((f'prompt.{key}', value))
    for _where, value in prompt_texts:
        vocab.update(re.findall(r'\{([a-z_][a-z0-9_]*)\}', value))
        vocab.update(re.findall(r'<([a-z_][a-z0-9_]*)', value))
    for where, text in prompt_texts:
        for m in re.finditer(r'\(([a-z][a-z0-9_]*)\)', text):
            if m.group(1) not in vocab:
                failures.append(f'{where}: unknown parameter/tool name {m.group(1)!r} in ({m.group(0)})')
    for schema in registry.schemas():
        fn = schema['function']
        tool = tools[fn['name']]
        desc = [fn.get('description', '')]
        def walk_desc(value):
            if isinstance(value, dict):
                if isinstance(value.get('description'), str):
                    desc.append(value['description'])
                for x in value.values():
                    walk_desc(x)
            elif isinstance(value, list):
                for x in value:
                    walk_desc(x)
        walk_desc(fn.get('parameters', {}))
        props = tool.parameters.get('properties', {})
        arrays = [k for k, v in props.items() if isinstance(v, dict) and v.get('type') == 'array']
        if not arrays:
            continue
        key = arrays[0]
        base = {k: _sample(props[k]) for k in tool.parameters.get('required', [])}
        item = _sample(props[key].get('items', {}))
        joined = '\n'.join(desc)
        for claim in ('JSON list', 'one-item list'):
            if claim in joined:
                value = json.dumps([item, item]) if claim == 'JSON list' else str(item)
                try:
                    _, clean = registry.parse(tool.name, json.dumps({**base, key: value}))
                    assert isinstance(clean.get(key), list) and len(clean[key]) == 2
                except (ToolError, AssertionError) as err:
                    failures.append(f'schema:{tool.name}: promises {claim} for {key!r}: {err}')
        if 'comma-separated list' in joined.lower():
            part = json.dumps(item) if isinstance(item, (dict, list)) else str(item)
            try:
                _, clean = registry.parse(tool.name, json.dumps({**base, key: f'{part}, {part}'}))
                assert isinstance(clean.get(key), list) and len(clean[key]) == 2
            except (ToolError, AssertionError) as err:
                failures.append(f'schema:{tool.name}: promises comma-separated list for {key!r}: {err}')
    followups = []
    def run_pages(first, first_args, max_pages=20):
        out = _call(registry, ctx, first, **first_args)
        outputs = [out]
        for _ in range(max_pages):
            if not (calls := [c for c in _calls(out, {first})]):
                break
            name, argstr = calls[0]
            try:
                args = _args(name, argstr.replace('…', "'x'"), tools[name])
                _, clean = registry.parse(name, json.dumps(args))
                out = tools[name].handler(ctx, clean)
            except Exception as err:
                followups.append(f'{name}({argstr}) failed: {err}')
                break
            outputs.append(out)
        return outputs
    assert _contiguous(run_pages('read_file', {'path': 'big.py'}), r' lines (\d+)–(\d+) of (\d+)') == 900
    assert _contiguous(run_pages('search', {'pattern': 'needle line'}), r'Hits (\d+)–(\d+) of (\d+)') == 80
    assert _contiguous(run_pages('glob', {'pattern': 'item_*.txt'}), r'Files (\d+)–(\d+) of (\d+)') == 220
    ident = ctx.store.put(''.join(f'out line {i}\n' for i in range(3000)), 'big output')
    assert _contiguous(run_pages('read_output', {'id': ident, 'limit': 400}),
                       r' lines (\d+)–(\d+) of (\d+)') == 3000
    assert _contiguous(run_pages('git_diff', {'path': 'changes.py'}, max_pages=3),
                       r'Diff lines (\d+)–(\d+) of (\d+)') >= 900
    from kiste_code.procs import ProcessManager
    ctx.procs = ProcessManager(ctx.shell, repo.parent / 'procs')
    started = _call(registry, ctx, 'proc_start', command='seq 1 900', wait_for='exit', timeout_s=30)
    assert (pid_match := re.search(r'\b(P\d+) started', started))
    assert _contiguous(run_pages('proc_logs', {'id': pid_match.group(1)}),
                       r'log lines (\d+)–(\d+) of (\d+)') == 900
    assert not followups, '\n'.join(followups)
    corrections = []
    for name, tool in tools.items():
        props = tool.parameters.get('properties', {})
        required = tool.parameters.get('required', [])
        base = {k: _sample(props[k]) for k in required}
        if required:
            try:
                registry.parse(name, json.dumps({k: v for k, v in base.items() if k != required[0]}))
                corrections.append(f'{name}: missing {required[0]} accepted')
            except ToolError as err:
                if required[0] not in str(err):
                    corrections.append(f'{name}: missing error does not name {required[0]}: {err}')
        if props and not tool.free_args:
            try:
                registry.parse(name, json.dumps({**base, '__nope__': 1}))
                corrections.append(f'{name}: unknown parameter accepted')
            except ToolError as err:
                msg = str(err)
                if 'allowed:' not in msg or any(p not in msg for p in props):
                    corrections.append(f'{name}: unknown error does not list properties: {msg}')
        for pname, pspec in props.items():
            if isinstance(pspec, dict) and pspec.get('enum'):
                try:
                    registry.parse(name, json.dumps({**base, pname: '__no_such_enum_value__'}))
                    corrections.append(f'{name}.{pname}: invalid enum accepted')
                except ToolError as err:
                    if any(str(v) not in str(err) for v in pspec['enum']):
                        corrections.append(f'{name}.{pname}: enum error omits allowed values: {err}')
    for alias, target in TOOL_SUGGESTIONS.items():
        assert target in tools, f'TOOL_SUGGESTIONS[{alias!r}] -> missing tool {target!r}'
        try:
            registry.parse(alias, '{}')
            corrections.append(f'tool alias {alias!r} was accepted')
        except ToolError as err:
            if target not in str(err):
                corrections.append(f'tool alias {alias!r} does not suggest {target!r}: {err}')
    for fact_name in TOOL_FACTS:
        if fact_name in tools:
            corrections.append(f'TOOL_FACTS names the real tool {fact_name!r}')
        try:
            registry.parse(fact_name, '{}')
            corrections.append(f'TOOL_FACTS name {fact_name!r} was accepted')
        except ToolError as err:
            if 'notepad' not in str(err):
                corrections.append(f'TOOL_FACTS[{fact_name!r}] not in error: {err}')
    for alias, target in PARAM_ALIASES.items():
        users = [t for t in tools.values() if target in t.parameters.get('properties', {})]
        if not users:
            corrections.append(f'PARAM_ALIASES[{alias!r}] -> no tool has {target!r}')
            continue
        tool, props = users[0], users[0].parameters.get('properties', {})
        args = {k: _sample(props[k]) for k in tool.parameters.get('required', []) if k != target}
        args[alias] = _sample(props[target])
        try:
            _, clean = registry.parse(tool.name, json.dumps(args))
            if alias in clean:
                corrections.append(f'alias {alias!r} not applied on {tool.name}')
        except ToolError as err:
            corrections.append(f'alias {alias!r} on {tool.name} rejected: {err}')
    assert not failures, '\n'.join(failures)
    assert not corrections, '\n'.join(corrections)
# Words of the model-facing texts that look like a name but are none of ours (test ids, placeholders, server terms).
OTHER_NAMES = {'kiste_code', 'test_a', 'test_x', 'x86_64', 'parse_row', 'tool_call', 'finish_reason', 'mcp__', 'mcp__github__',
               'keep_recent', 'thv_start', 'page_width', 'wide_count', 'cut_count',        # layout script, sandbox probe
               'api_key_env', 'checkpoint_match', 'start_timeout_s',                       # [models.x] fields
               'n_ctx', 'n_prompt_tokens'}                                                 # llama.cpp's error fields
OTHER_VALUES = {('permissions.py', 'shell')}  # permission rules: shell=<command>
def test_no_outdated_name_and_no_foreign_parameter_in_any_text(probe):
    """Every snake_case name in prompts, tool descriptions, hints and error texts exists; every ``name=value`` is a
    parameter of the tool that says it, of a tool named in the same text, or a config field."""
    registry, _ctx, _repo = probe
    tools = registry.tools
    props = {n: set(t.parameters.get('properties', {})) for n, t in tools.items()}
    config = {f.name for f in fields(Config)}
    vocab = set(tools) | config | set(PARAM_ALIASES) | OTHER_NAMES | set().union(*props.values())
    module: dict = {}
    for name, tool in tools.items():
        vocab.update(str(v) for s in tool.parameters.get('properties', {}).values() if isinstance(s, dict)
                     for v in s.get('enum') or [])
        module.setdefault(tool.handler.__module__.rsplit('.', 1)[-1] + '.py', set()).update(props[name])
    module.pop('tools.py')  # it also describes the tools of the other modules (checked per tool below)
    failures = []
    for where, text in _module_texts() + _schema_texts(registry):
        if len(text.split()) < 3:
            continue
        for m in re.finditer(r'(?<![A-Za-z0-9_.{-])([a-z][a-z0-9]*_[a-z0-9_]+)(?![A-Za-z0-9_])', text):
            if m.group(1) not in vocab:
                failures.append(f'{where}: outdated name {m.group(1)!r}')
        source = where.split(':')
        own = (props[source[1]] if source[0] == 'schema' else module.get(source[0], set().union(*props.values())))
        allowed = own | config | set().union(*(props[n] for n in re.findall(r'[a-z_]+', text) if n in props))
        for m in re.finditer(r'(?<![A-Za-z0-9_.-])([a-z][a-z0-9_]*)=(?=["\'<\[{…]|true|false|\d)', text):
            if m.group(1) not in allowed and (source[0], m.group(1)) not in OTHER_VALUES:
                failures.append(f'{where}: {m.group(1)}= is no parameter here')
    assert not failures, '\n'.join(failures)
def test_every_call_in_a_real_boundary_reads_what_its_line_says(tmp_path, probe):
    """The calls of a compaction boundary run, and each line's core stands in the output that its call returns."""
    _registry, _ctx, repo = probe
    cfg = Config(sandbox='none', state_dir=str(tmp_path / 'state-agent'), base_url='http://127.0.0.1:1/v1',
                 model='test-model', context_window=12000, keep_recent_tokens=100)
    agent = Agent(cfg, ScriptedModel([]), repo)
    agent._notes_turn = lambda: ''
    agent.start_messages('Inspect output')
    agent.tasks = ['Inspect output']
    for i in range(60):
        cid = f'c{i}'
        if i % 5 == 4:
            agent.tasks.append(f'human wish {i}\nsecond line {i}' + ' and more' * 60)
            agent.messages.append({'role': 'user', '_task': True, '_task_no': len(agent.tasks),
                                   'content': prompt.followup_message(agent.tasks[-1])})
        agent.messages += [
            {'role': 'assistant', 'content': '', 'tool_calls': [{'id': cid, 'type': 'function', 'function': {
                'name': 'shell', 'arguments': json.dumps({'command': f'echo {i}'})}}]},
            {'role': 'tool', 'tool_call_id': cid, 'content': f'output marker {i} ' + 'y' * 300, '_label': f'shell({i})'}]
    agent._compact(agent.meter.tokens(agent.messages) + 50000)
    boundary = next(m['content'] for m in agent.messages if m.get('_boundary'))
    def plain(text):
        return ' '.join(re.sub(r'(?m)^ *\d+\| ?', '', text).split())
    seen, rests = [], []
    for name, argstr in _calls(boundary, set(agent.registry.tools)):
        if not any(token in argstr for token in ('…', '...', '<', '{')):
            _run(agent.registry, agent.ctx, name, argstr)  # raises when the hint does not work
    for line in boundary.splitlines():
        if m := re.fullmatch(r"- (T\d+) (.+?): (.*) \((\d+) chars; read_output\((.*)\)\)", line):
            text = plain(_run(agent.registry, agent.ctx, 'read_output', m.group(5)))
            assert m.group(2) in text and plain(m.group(3)).rstrip('…') in text, line
            seen.append(m.group(1))
        elif m := re.match(r"- … (\d+) more stored (?:result|message)\(s\): read_output\(id='(T\d+)'\)(.*)", line):
            rests.append((m.group(2), int(m.group(1)), re.findall(r'T\d+', m.group(3))))
    assert len(rests) == 2 and len(set(seen)) == len(seen)
    assert any('human wish' in line for line in boundary.splitlines() if line.startswith('- T'))
    for ident, count, more in rests:  # the rest names an output that no line above names
        assert ident not in seen and not set(more) & set(seen) and len(more) in (0, count - 1)
    agent.close()
def test_pages_of_outline_and_pattern_hits_leave_no_gap(probe):
    registry, ctx, repo = probe
    (repo / 'many.py').write_text(''.join(f'def f{i:04d}():\n    pass\n' for i in range(900)))
    ident = ctx.store.put(''.join(('hit' if i % 3 == 0 else 'other') + f' {i}\n' for i in range(1, 2001)), 'mixed')
    for name, args, row, expected in (
            ('outline', {'path': 'many.py'}, r'(?m)^.*\bf(\d{4})\b', list(range(900))),
            ('read_output', {'id': ident, 'pattern': '^hit'}, r'(?m)^(\d+):hit', list(range(3, 2001, 3)))):
        out, found, pages = _call(registry, ctx, name, **args), [], 0
        while True:
            found += [int(n) for n in re.findall(row, out)]
            calls = [c for c in _calls(out.rsplit('\n…', 1)[-1], {name}) if '<' not in c[1]] if '\n…' in out else []
            if not calls or pages > 20:
                break
            out, pages = _run(registry, ctx, *calls[0]), pages + 1
        assert pages > 1 and found == expected, (name, pages, len(found))
# What models trained on other harnesses write -> our tool: a fixed table, so that no entry disappears or moves unseen.
EXPECTED_SUGGESTIONS = {
    'shell': 'bash run_shell_command execute_command terminal run_command run_terminal_cmd exec',
    'search': 'grep grep_search search_files codebase_search', 'read_file': 'view cat open_file',
    'glob': 'list_files list_directory list_dir dir tree ls find find_files file_search', 'write_file': 'create_file',
    'edit_file': 'str_replace str_replace_editor replace search_replace replace_in_file', 'apply_patch': 'patch',
    'notes_write': 'todo_write', 'finish': 'attempt_completion task_complete'}
def test_known_foreign_tool_names_get_the_right_suggestion(probe):
    registry = probe[0]
    table = {alias: target for target, names in EXPECTED_SUGGESTIONS.items() for alias in names.split()}
    assert TOOL_SUGGESTIONS == table
    for alias, target in table.items():
        with pytest.raises(ToolError, match=f'Did you mean {target}\\?'):
            registry.parse(alias, '{}')
