"""The documentation against the program: every documented kcode command parses, every setting and slash command exists,
every link leads somewhere, and the configuration of the README works as printed."""
import re
import shlex
from dataclasses import fields
from pathlib import Path

import pytest

from kiste_code import cli, models as mp
from kiste_code.config import Config, load_config

ROOT = Path(__file__).resolve().parents[1]
DOCS = [ROOT / 'README.md', *sorted((ROOT / 'docs').glob('*.md'))]


def bash_lines(text):
    for block in re.findall(r'```bash\n(.*?)```', text, re.S):
        block = re.sub(r"<<'EOF'\n.*?\nEOF\n", '\n', block, flags=re.S)  # a file that is written
        yield from block.replace('\\\n', ' ').splitlines()


def commands():
    """The kcode calls of the docs: in shell blocks and as `kcode …` in the text."""
    for path in DOCS:
        text = path.read_text(encoding='utf-8')
        calls = [m.group(1) for line in bash_lines(text)
                 if (m := re.match(r'(?:\S*/)?(kcode(?: .*)?)$', line.split(' && ')[-1]))]
        calls += re.findall(r'`(kcode(?: [^`]*)?)`', re.sub(r'```.*?```', '', text, flags=re.S))
        for call in calls:
            yield pytest.param(call, id=f'{path.name}: {call[:60]}')


@pytest.mark.parametrize('call', list(commands()))
def test_every_documented_command_exists(call, monkeypatch, capsys):
    call = re.sub(r'\s*#.*', '', call).split('|')[0]  # `[list|check|…]`: the first one stands for all
    argv = shlex.split(re.sub(r'[\[\]]', '', call))[1:]  # optional parts of a usage line belong to it
    if argv and not argv[0].startswith('-'):
        try:
            cli._parser().parse_args(argv)
        except SystemExit as end:  # --help, or named in the text without its task; an unknown option is an error
            assert 'arguments are required' in (error := capsys.readouterr().err) or end.code == 0, error
        return
    seen = []
    monkeypatch.setattr(cli, '_tui', lambda args: seen.append(args) or 0)
    monkeypatch.setattr(cli, '_interactive', lambda: True)
    if argv[:1] not in (['--version'], ['--cli'], ['--help']):  # the rest opens the full-screen interface
        assert cli.main(argv) == 0 and seen


def test_the_readme_configuration_works_as_printed(tmp_path):
    text = (ROOT / 'README.md').read_text(encoding='utf-8')
    path = tmp_path / 'config.toml'
    path.write_text(re.search(r"config.toml <<'EOF'\n(.*?)\nEOF\n", text, re.S).group(1))
    cfg = load_config(str(path))
    assert (cfg.profile, cfg.context_window) == ('local', 32768) and cfg.base_url.endswith('/v1')


def test_every_setting_of_the_example_exists():
    text = (ROOT / 'kcode.example.toml').read_text(encoding='utf-8')
    general, profiles = text.split('# ---- Model profiles', 1)
    keys = re.compile(r'^(?:# )?([a-z_]+) = ', re.M)  # the commented ones too: they are there to be switched on
    server = {'thv', 'command', 'args', 'tools'}
    assert set(keys.findall(general)) - server <= {f.name for f in fields(Config)}
    assert set(keys.findall(profiles)) <= {*mp.CONFIG_KEYS, *mp.META_KEYS}


def test_every_link_leads_to_a_file():
    broken = [f'{path.name}: {link}' for path in [*DOCS, ROOT / 'CHANGELOG.md']
              for link in re.findall(r'\]\((?!https?://|#)([^)#]+)', path.read_text(encoding='utf-8'))
              if not (path.parent / link).exists()]
    assert broken == []


def test_every_documented_slash_command_exists():
    pytest.importorskip('prompt_toolkit')
    from kiste_code.mentions import BUILTIN
    from kiste_code.tui.commands import COMMANDS
    known = {*COMMANDS, *cli.CHAT_COMMANDS, *(f'/{name}' for name in BUILTIN)}
    for name in ('README.md', 'docs/installation.md', 'docs/smoke.md'):
        used = set(re.findall(r'`(/[a-z]+)(?: [^`]*)?`', (ROOT / name).read_text(encoding='utf-8')))
        assert used <= known, name
