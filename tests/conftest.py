import json
import os
import shlex
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from kiste_code.config import Config
from kiste_code.model import Reply, ToolCall

CALC = '''def add(a, b):
    return a - b


def mul(a, b):
    return a * b
'''
TEST_CALC = '''from calc import add, mul


def test_add():
    assert add(2, 3) == 5


def test_mul():
    assert mul(2, 3) == 6
'''


# Test commands run with the interpreter running the suite: a bare ``python3`` on PATH may be a
# system Python without pytest.
PYTEST = f'{shlex.quote(sys.executable)} -m pytest'

TEST_MODEL = 'qwen3.8-27b'


class _ModelList(BaseHTTPRequestHandler):
    """What a running server answers to the check before a session; the tests bring the model itself."""
    def do_GET(self):
        body = json.dumps({'data': [{'id': TEST_MODEL}]}).encode()
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


_server = ThreadingHTTPServer(('127.0.0.1', 0), _ModelList)
threading.Thread(target=_server.serve_forever, daemon=True).start()
# The endpoint every test uses unless it sets its own (the fake servers answer any model id).
TEST_BASE_URL = f'http://127.0.0.1:{_server.server_port}/v1'
TEST_GLOBAL_CONFIG = f'[kcode]\nbase_url = "{TEST_BASE_URL}"\nmodel = "{TEST_MODEL}"\n'


@pytest.fixture(autouse=True)
def _isolated_user_environment(tmp_path_factory, monkeypatch):
    """No test reads the user's ~/.config/kcode (or kch), writes ~/.local/state/kcode or picks up KCODE_*/KCH_* variables."""
    base = tmp_path_factory.mktemp('xdg')
    monkeypatch.setenv('XDG_CONFIG_HOME', str(base / 'config'))
    monkeypatch.setenv('XDG_STATE_HOME', str(base / 'state'))
    for name in [n for n in os.environ if n.startswith(('KCODE_', 'KCH_'))]:
        monkeypatch.delenv(name)
    # kcode has no built-in endpoint (Config.base_url/model are empty): the suite configures one like a user
    # would, in the (temporary) global config.toml – the lowest layer, so every test's own file, profile,
    # KCODE_* variable or flag still wins. Tests of the missing-endpoint error delete this file.
    glob = base / 'config' / 'kcode' / 'config.toml'
    glob.parent.mkdir(parents=True)
    glob.write_text(TEST_GLOBAL_CONFIG, encoding='utf-8')


def git(repo, *args):
    subprocess.run(['git', *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / 'repo'
    (root / 'tests').mkdir(parents=True)
    (root / 'calc.py').write_text(CALC)
    (root / 'tests' / 'test_calc.py').write_text(TEST_CALC)
    (root / 'conftest.py').write_text('import sys, os\nsys.path.insert(0, os.path.dirname(__file__))\n')
    git(root, 'init', '-q', '-b', 'main')
    git(root, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'add', '-A')
    git(root, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-q', '-m', 'start')
    return root


@pytest.fixture
def cfg(tmp_path):
    return Config(sandbox='none', state_dir=str(tmp_path / 'state'), test_command=PYTEST + ' -q',
                  base_url=TEST_BASE_URL, model=TEST_MODEL)


_n = [0]


def call(name, **args):
    _n[0] += 1
    return ToolCall(f'c{_n[0]}', name, json.dumps(args))


def step(*calls, reasoning='', content='', prompt_tokens=None):
    return Reply(content=content, reasoning=reasoning, tool_calls=list(calls), prompt_tokens=prompt_tokens)


def last_user(messages):
    return next((m['content'] for m in reversed(messages) if m['role'] == 'user'), '')


def estimate(messages):
    return sum(len(m.get('content') or '') + len(m.get('reasoning_content') or '')
               + sum(len(c['function']['arguments']) for c in m.get('tool_calls') or []) for m in messages) // 3


FINDINGS = 'Not done yet'  # the answer to a first finish with findings (prompt.FINISH_FINDINGS)


def finish_findings(messages):
    """The final check's answer to the model's last finish, if it had findings ('' otherwise)."""
    last = messages[-1] if messages else {}
    if last.get('role') == 'tool' and str(last.get('content') or '').startswith(FINDINGS):
        return last['content']
    return ''
