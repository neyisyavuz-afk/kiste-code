"""K: every visible cap names what it cut and how to get the rest."""
import json
from pathlib import Path
from kiste_code import browser as browser_mod
from kiste_code import github as gh
from kiste_code import web
from kiste_code.config import Config
from kiste_code.instructions import _fit
from kiste_code.notepad import Notepad
from kiste_code.sandbox import Shell, Workspace
from kiste_code.storage import OutputStore, page_lines
from kiste_code.tools import RunFacts, ToolContext, ToolError, build_registry
def _ctx(repo, tmp_path, **kw):
    ws = Workspace(repo)
    shell = Shell(ws, 'none')
    cfg = Config(sandbox='none', state_dir=str(tmp_path / 'state'), **kw)
    return ToolContext(ws, shell, OutputStore(tmp_path / 'run'), Notepad(), RunFacts(),
                       inline_chars=4000, cfg=cfg)
def _run(ctx, name, **args):
    tool, clean = build_registry(ctx.cfg).parse(name, json.dumps(args))
    return tool.handler(ctx, clean)
def test_page_lines_default_names_how_to_get_the_full_line():
    page, *_ = page_lines('x' * 300, 1, 1, 50)
    assert 'line shortened, 300 chars' in page and "sed -n '1p'" in page and 'cut -c51-' in page
def test_long_lines_in_output_and_search_results_name_cut_and_pointer(repo, tmp_path):
    ctx = _ctx(repo, tmp_path)
    ctx.store.put('short\n' + 'y' * 500 + '\n', 'long output')
    out = _run(ctx, 'read_output', id='T1', pattern='y')
    assert '2:' in out and '…' in out and 'full line: read_output(id=\'T1\', offset=<line>)' in out
    (ctx.ws.repo / 'long.txt').write_text('needle ' + 'z' * 500 + '\n')
    found = _run(ctx, 'search', pattern='needle')
    assert 'needle' in found and 'long lines cut at 300 characters' in found and 'read_file(path=' in found
def test_edit_error_names_extra_occurrences_and_full_lines(repo, tmp_path):
    ctx = _ctx(repo, tmp_path)
    lines = ['header']
    for i in range(30):
        lines.append('needle = "a very long line that is cut in the excerpt ' + 'x' * 170 + f' {i}"')
    (repo / 'many.py').write_text('\n'.join(lines) + '\n')
    try:
        _run(ctx, 'edit_file', path='many.py', old_string='needle = ', new_string='other = ')
        raise AssertionError('expected ToolError')
    except ToolError as err:
        msg = str(err)
    assert 'occurs 30×' in msg and 'more lines' in msg and 'read_file' in msg
    assert 'lines cut at 160 chars' in msg and 'full lines' in msg
def test_closest_hint_cap_is_named_with_a_way_to_search(repo, tmp_path):
    ctx = _ctx(repo, tmp_path)
    (repo / 'huge.py').write_text(''.join(f'v{i} = {i}\n' for i in range(20005)))
    try:
        _run(ctx, 'edit_file', path='huge.py', old_string='not_there_anywhere', new_string='x')
        raise AssertionError('expected ToolError')
    except ToolError as err:
        msg = str(err)
    assert 'closest-match hint skipped' in msg and '20005 lines' in msg and 'search(pattern=...)' in msg
def test_github_log_and_views_report_cut_and_full_command(monkeypatch):
    monkeypatch.setattr(gh, '_gh', lambda ctx, *a, **k: '\n'.join(f'line {i} ok' for i in range(500))
                        + '\nERROR: failed')
    text = gh.ci_log(None, {'run_id': '42'})
    assert 'log lines omitted' in text and 'showing' in text and 'gh run view 42 --log-failed' in text
    monkeypatch.setattr(gh, '_git', lambda ctx, *a: 'main')
    monkeypatch.setattr(gh, '_json', lambda ctx, *a, **k: [{'workflowName': 'tests', 'conclusion': 'success'}])
    text = gh.ci_log(None, {})
    assert 'last 20 runs' in text and '--limit 100' in text
    def fake_json(ctx, kind, *args, **kw):
        if kind == 'pr':
            return {'number': 7, 'title': 't', 'state': 'OPEN', 'url': 'u', 'author': {'login': 'a'},
                    'headRefName': 'f', 'baseRefName': 'main', 'body': 'b' * 3100,
                    'files': [{'path': f'f{i}.py', 'additions': 1, 'deletions': 0} for i in range(45)],
                    'reviews': [{'author': {'login': 'r'}, 'state': 'CHANGES_REQUESTED', 'body': 'R' * 600}],
                    'comments': [{'author': {'login': 'c'}, 'body': 'C' * 600}],
                    'statusCheckRollup': []}
        if kind == 'repo':
            return {'nameWithOwner': 'o/r'}
        if kind == 'api':
            return [{'path': 'a.py', 'line': 1, 'user': {'login': 'r'}, 'body': 'I' * 600}]
        if kind == 'issue':
            return {'number': 8, 'title': 'i', 'state': 'OPEN', 'url': 'u', 'labels': [],
                    'body': 'B' * 4100, 'comments': [{'author': {'login': 'c'}, 'body': 'C' * 1600}]}
        return []
    monkeypatch.setattr(gh, '_json', fake_json)
    pr = gh.pr_view(None, {'number': 7})
    assert 'body cut: 3100 chars' in pr and 'more files' in pr and 'gh pr view 7 --json files' in pr
    assert 'gh pr view 7 --json reviews' in pr and 'gh api repos/o/r/pulls/7/comments' in pr
    issue = gh.issue_view(None, {'number': 8})
    assert 'body cut: 4100 chars' in issue and 'gh issue view 8 --json body' in issue
    assert 'gh issue view 8 --json comments' in issue
def test_web_caps_report_cut_and_rest(repo, tmp_path, monkeypatch):
    ctx = _ctx(repo, tmp_path, search_provider='searxng', search_url='http://127.0.0.1:9')
    monkeypatch.setattr(web, '_search', lambda cfg, query, count, timeout:
                        [{'title': 'T', 'url': 'http://example.invalid/', 'snippet': 's' * 500}])
    out = web.t_web_search(ctx, {'query': 'q'})
    assert '…[cut]' in out and 'snippets cut at 300 characters' in out and 'web_fetch(url=...)' in out
    monkeypatch.setattr(web, 'MAX_DOWNLOAD_BYTES', 1000)
    monkeypatch.setattr(web, 'fetch', lambda *a, **k: (200, 'text/plain', b'a' * 1100, 'http://example.invalid/'))
    out = web.t_web_fetch(ctx, {'url': 'http://example.invalid/', 'refresh': True})
    assert 'download truncated at 0 MB' in out and 'rest not downloaded' in out and 'curl' in out
def test_browser_event_and_layout_caps_name_cut_and_way(repo, tmp_path):
    session = browser_mod.BrowserSession(Config(sandbox='none'), tmp_path / 'run', repo)
    session._add('error', 'e' * 2100)
    text = session.events[-1]['text']
    assert 'chars cut at 2000' in text and 'browser_eval' in text
    facts = browser_mod.layout_text({'width': 390, 'height': 844, 'page_width': 500,
                                     'wide': [['w', 500]] * 10, 'wide_count': 12,
                                     'cut': [['c', 20, 10, 'visible']] * 2, 'cut_count': 4,
                                     'overlaps': [['a', 'b', 5, 5]] * 10})
    assert '2 more (full list: browser_eval' in facts and '2 more (full list: browser_eval' in facts
    assert 'list capped at 10' in facts
def test_instruction_long_first_line_is_named_cut(repo, tmp_path):
    text = 'L' * 500 + '\nsecond\n' + 'third\n' * 5
    fitted = _fit(text, 100, 'AGENTS.md', OutputStore(tmp_path / 'store'))
    assert 'first line cut at 70 chars' in fitted and "read_output(id='T1', offset=1)" in fitted
def test_diagnostics_hint_names_the_real_paths_parameter(repo, tmp_path):
    ctx = _ctx(repo, tmp_path)
    for i in range(25):
        (repo / f'd{i}.py').write_text('import os\n')
    out = _run(ctx, 'diagnostics')
    assert 'paths=[...]' in out and 'files=[' not in out
    _run(ctx, 'diagnostics', paths=['d0.py'])
def test_outline_long_line_hint_names_the_file_line(repo, tmp_path):
    ctx = _ctx(repo, tmp_path)
    (repo / 'p.py').write_text('# c\n' * 70 + 'class ' + 'A' * 13000 + ':\n    pass\n')
    out = _run(ctx, 'outline', path='p.py')
    assert 'line shortened' in out and "read_file(path='p.py', offset=71)" in out
