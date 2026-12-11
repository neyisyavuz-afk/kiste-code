"""The suite never sees the user's own kcode files or environment, and test commands use the
interpreter running the tests (a bare ``python3`` on PATH may lack pytest)."""
import os
import shlex
import sys
from pathlib import Path

from kiste_code.config import Config, global_config_path

from conftest import PYTEST, TEST_GLOBAL_CONFIG


def test_global_config_and_state_are_per_test_temporary(tmp_path):
    home_config = Path.home() / '.config' / 'kcode' / 'config.toml'
    assert global_config_path() != home_config
    assert os.environ.get('XDG_CONFIG_HOME') and os.environ.get('XDG_STATE_HOME')
    # only the suite's test endpoint (conftest), never the user's file
    assert global_config_path().read_text(encoding='utf-8') == TEST_GLOBAL_CONFIG
    assert str(Config().runs_dir()).startswith(os.environ['XDG_STATE_HOME'])
    assert not [k for k in os.environ if k.startswith('KCODE_')]


def test_test_command_uses_the_test_interpreter():
    assert shlex.split(PYTEST)[:3] == [sys.executable, '-m', 'pytest']
