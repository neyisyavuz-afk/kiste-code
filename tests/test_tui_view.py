"""The TUI as a screen: narrow windows, long lines, scrolling, dialogs that fit, and what happens when the server or the
configuration is wrong. (The conversation itself: test_tui.py, whole pictures: test_tui_snapshots.py.)"""
import asyncio
import re
import subprocess
import threading
import time

import pytest

pytest.importorskip('prompt_toolkit')

from prompt_toolkit.utils import get_cwidth  # noqa: E402

from kiste_code import models as mp  # noqa: E402
from kiste_code.model import ScriptedModel  # noqa: E402
from kiste_code.tui.panels import choice_panel  # noqa: E402
from kiste_code.tui.transcript import Block, render_block  # noqa: E402
from kiste_code.tui.view import wrap_rows  # noqa: E402

from conftest import call, step  # noqa: E402
from test_tui import CTRL_O, conversation, drive, ok_health, plain, screen, scripted, setup  # noqa: E402,F401

PGUP, PGDN = '\x1b[5~', '\x1b[6~'
DONE = dict(summary='done', result='no_change_needed')


def rows_of(fragments, width):
    return [''.join(text for _style, text in row) for row in wrap_rows(fragments, width)]


# ---- text ------------------------------------------------------------------------------------------------------
def test_long_lines_break_between_words_and_keep_their_indent():
    text = '  • The quick brown fox jumps over the lazy dog and runs away\nshort\n'
    rows = rows_of([('', text)], 24)
    assert rows[0].startswith('  • The quick') and rows[-1] == 'short'
    assert all(len(row) <= 24 for row in rows) and all(row.startswith('    ') for row in rows[1:-1])
    assert ' '.join(' '.join(rows[:-1]).split()) == ' '.join(text.splitlines()[0].split())  # nothing lost, no word cut
    wide = rows_of([('', '漢字' * 20)], 21)
    assert all(get_cwidth(row) <= 21 for row in wide) and ''.join(wide) == '漢字' * 20


def test_escape_codes_of_a_tool_do_not_reach_the_screen():
    block = Block('tool', name='shell', args='{"command": "ls"}', result='exit 0\n\x1b[31mred\x1b[0m\r\nend\x07')
    assert '\x1b' not in (text := plain(render_block(block, False, 80))) and '\x07' not in text and 'red' in text


def test_only_a_diff_is_shown_and_counted_as_one():
    listing = 'exit 0\n-rw-r--r-- 1 u u 12 a.py\n+ x\n- item'
    notes = 'Notepad saved.\n- Running task: 1\n- Tests: green'
    diff = 'calc.py changed.\n--- a/calc.py\n+++ b/calc.py\n@@ -1,2 +1,2 @@\n def add(a, b):\n-    a\n+    b\n+    c\nFacts:\n- one'
    for text in (listing, notes):
        fragments = render_block(Block('tool', name='notes_write', result=text), True, 80)
        assert not [f for f in fragments if 'diff' in f[0]] and '−' not in plain(fragments)
    fragments = render_block(Block('tool', name='edit_file', result=diff), True, 80)
    assert '+2 −1' in plain(fragments)
    assert [text for style, text in fragments if style == 'class:diff-del'] == ['-    a\n']


def test_a_plain_answer_is_not_repeated_and_nothing_empty_is_listed():
    report = ('# Report – completed\n\n**Task:** Why?\n\n## Model report\nBecause. *(ended without a finish call)*\n\n'
              '## Changed files (git)\nChanged in this task (per kcode): none\n```\n(none)\n```\n\n## Tests\nno tests run\n\n'
              '## Open points\nnone\n\n## Hints\n- No test command detected – changes are not covered by tests.\n')
    data = {'status': 'completed', 'compact': True}
    text = plain(render_block(Block('report', report, data={**data, 'answer': 'Because.'}), False, 80))
    assert 'completed' in text and 'Because.' not in text
    assert not any(word in text for word in ('Files', 'Tests', 'Open points', 'Hints', 'finish call'))
    assert 'Because.' in plain(render_block(Block('report', report, data=data), False, 80))


def test_a_refused_finish_says_why():
    for result, shown in (("Error: finish: result got 'x'; allowed: open", True), ('Accepted.', False)):
        assert (result in plain(render_block(Block('tool', name='finish', result=result), False, 80))) is shown


def test_details_show_a_long_command_and_result_in_full():
    result = 'exit 0\n' + '\n'.join(f'line {i}' for i in range(40))
    block = Block('tool', name='shell', args='{"command": "echo a\\necho the end"}', result=result)
    short, full = (plain(render_block(block, details, 80)) for details in (False, True))
    assert 'line 30' not in short and 'Ctrl-O shows all' in short
    assert 'line 30' in full and '\n    echo the end\n' in full


# ---- dialogs ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize('cols, max_rows', [(40, 12), (60, 12), (80, 16), (160, 30)])
def test_a_dialog_fits_and_keeps_command_choices_and_hint(cols, max_rows):
    body = ['deletes files', '', '$ rm -rf build ' + 'x' * 1500 + '\nls -l the-end']
    labels = ['Yes, once', 'Always', 'No']
    text = plain(choice_panel('Approval needed', body, labels, 0, 'y once · n no', {'head': 1, 'full': 'Ctrl-O shows it'}, cols, max_rows))
    lines = text.split('\n')
    assert len(lines) <= max_rows and lines[-1].startswith('╰') and max(map(len, lines)) <= cols
    assert '$ rm -rf build' in text and all(label in text for label in labels) and 'y once · n no' in text
    assert 'deletes files' in text and 'ls -l the-end' in text
    whole = plain(choice_panel('Approval needed', body, labels, 0, 'y once · n no', {'head': 1}, cols, 99))
    rows = lambda panel: len(re.findall(r'│ (?:\$|x|ls)', panel))
    missing = re.search(r'… (\d+) more lines, Ctrl-O shows it', ' '.join(text.replace('│', ' ').split()))
    assert rows(text) + (int(missing[1]) if missing else 0) == rows(whole)


def test_a_long_question_names_its_reason_and_is_shown_whole_with_ctrl_o(repo, setup, monkeypatch):  # noqa: F811
    message = '\n'.join(f'point {i}' for i in range(60))
    script = [step(call('shell', command=f'git commit -m "{message}"\ngit push origin main')), step(call('finish', **DONE))]

    async def scenario(p):
        monkeypatch.setattr(p.tui, '_size', lambda: (80, 24))
        await p.until(lambda: p.tui.agent is not None)
        await p.idle()
        p.tui.view('other view', [('', 'x')])
        await p.type('Publish the state')
        await p.until(lambda: p.tui.modal is not None)
        dialog = plain(p.tui._modal_fragments())
        assert 'push' in dialog.split('$ git commit')[0].lower() and 'git push origin main' in dialog and 'point 30' not in dialog
        assert re.search(r'… 5\d more lines, Ctrl-O shows', dialog)
        await p.keys(CTRL_O)
        whole = [''.join(text for _style, text in row) for row in p.tui._viewer_rows(80)]
        assert 'point 30' in '\n'.join(whole) and 'push' in whole[0].lower() and len(whole) > 60
        assert 'Yes, once' in plain(p.tui._modal_fragments()) and 'point' not in plain(p.tui._modal_fragments())
        await asyncio.sleep(0.5)
        await p.keys('n')
        await p.until(lambda: p.tui.modal is None)
        assert p.tui.viewer[0] == 'other view'  # as before the question
        p.tui.viewer = None
        await p.idle()
    drive(setup(repo), scenario, scripted(script))


def test_a_long_choice_list_scrolls_with_the_selection():
    labels, state = [f'session {i}' for i in range(20)], {}
    for selected in (0, 7, 19, 3):
        text = plain(choice_panel('sessions', ['Continue:'], labels, selected, 'hint', state, 80, 14))
        assert len(text.split('\n')) <= 14 and f'session {selected} ' in text and '❯' in text
        assert ('more' in text) == (selected != 19)


def test_keys_typed_while_a_dialog_appears_do_not_answer_it(repo, setup):  # noqa: F811
    """Typing goes on when an approval pops up: a "y" in the middle of a word is no yes, however long the word is."""
    script = [step(call('shell', command='git push origin main')), step(call('finish', **DONE))]

    async def scenario(p):
        await p.until(lambda: p.tui.agent is not None)
        await p.idle()
        await p.type('Publish the state')
        await p.until(lambda: p.tui.modal is not None)
        for char in 'many ways to say yes':  # about 0.05 s apart, much longer than the pause itself
            await p.keys(char)
        assert p.tui.modal is not None and p.tui.modal.result is None
        await asyncio.sleep(0.5)
        await p.keys('n')
        await p.until(lambda: p.tui.modal is None)
        await p.idle()
    drive(setup(repo), scenario, scripted(script))


# ---- header, status, input, scrolling ---------------------------------------------------------------------------
def test_the_lines_fit_any_width_and_always_name_the_mode(repo, setup, monkeypatch):  # noqa: F811
    async def scenario(p):
        await p.until(lambda: p.tui.agent is not None)
        await p.idle()
        for cols in range(40, 170, 7):
            monkeypatch.setattr(p.tui, '_size', lambda: (cols, 24))
            for line in (p.tui._header_fragments(), p.tui._status_fragments(), p.tui._footer_fragments()):
                assert get_cwidth(plain(line)) <= cols, (cols, plain(line))
            assert 'Auto-edit' in plain(p.tui._status_fragments()) and '/150k' in plain(p.tui._header_fragments())
    drive(setup(repo), scenario, scripted([]))


def test_a_long_draft_is_shown_whole(repo, setup, monkeypatch):  # noqa: F811
    async def scenario(p):
        await p.until(lambda: p.tui.agent is not None)
        monkeypatch.setattr(p.tui, '_size', lambda: (80, 24))
        assert p.tui._input_rows() == 1
        p.tui.input.text = 'word ' * 60  # 300 cells and the prompt
        assert p.tui._input_rows() == 4
        p.tui.input.text = ''
    drive(setup(repo), scenario, scripted([]))


def test_page_up_scrolls_at_once_and_the_end_is_followed_again(repo, setup):  # noqa: F811
    async def scenario(p):
        await p.until(lambda: p.tui.agent is not None)
        await p.idle()
        p.tui._note('info', '\n'.join(f'row {i}' for i in range(200)))
        await asyncio.sleep(0.3)
        view = p.tui.conversation
        end = view.current_top()
        await p.keys(PGUP, 0.2)
        assert end - view.current_top() == view.height - 2 and 'more rows below' in plain(p.tui._footer_fragments())
        p.tui._note('info', 'something new')  # reading goes on undisturbed
        await asyncio.sleep(0.2)
        assert view.top is not None
        for _ in range(2):
            await p.keys(PGDN, 0.2)
        assert view.top is None and '/help' in plain(p.tui._footer_fragments())
    drive(setup(repo), scenario, scripted([]))


def test_ctrl_o_shows_everything(repo, setup):  # noqa: F811
    script = [step(call('shell', command='seq 1 50')), step(call('finish', **DONE))]

    async def scenario(p):
        await p.until(lambda: p.tui.agent is not None)
        await p.type('Count')
        await p.until(lambda: p.tui.last_result is not None)
        await p.idle()
        assert '\n    50\n' not in screen(p.tui)
        await p.keys(CTRL_O)
        assert '\n    50\n' in screen(p.tui)
    drive(setup(repo), scenario, scripted(script))


# ---- session ----------------------------------------------------------------------------------------------------
def test_all_tasks_run_on_one_thread_and_the_end_closes_the_session(repo, setup):  # noqa: F811
    """The sandbox ends a background process with the thread that started it: a thread per task ended every dev server
    together with the task it was started in."""
    threads = []

    class Model(ScriptedModel):
        def complete(self, *args, **kwargs):
            threads.append(threading.current_thread())
            return super().complete(*args, **kwargs)

    async def scenario(p):
        await p.until(lambda: p.tui.agent is not None)
        for n in (1, 2):
            await p.idle()
            await p.type(f'Task {n}')
            await p.until(lambda: p.tui.agent is not None and len(p.tui.agent.tasks) == n and not p.tui.busy)
    tui = drive(setup(repo), scenario, lambda cfg, on_delta: Model([step(call('finish', **DONE))] * 4))
    assert len(threads) >= 2 and len(set(threads)) == 1 and not threads[0].is_alive()
    assert tui.agent.closed


def test_a_server_that_is_down_is_named_and_the_task_is_not_sent(repo, setup):  # noqa: F811
    state = {'down': False}

    def health(profile, others=()):
        if state['down']:
            return mp.Health(summary='unreachable (refused)', down=True, hint='start the server at x')
        return ok_health(profile)

    async def scenario(p):
        await p.until(lambda: p.tui.agent is not None)
        await p.idle()
        state['down'] = True
        begin = time.monotonic()
        await p.type('Fix it')
        await p.until(lambda: 'Not sent' in screen(p.tui) and not p.tui.busy)
        assert time.monotonic() - begin < 5 and 'start the server at x' in screen(p.tui) and not p.tui.agent.tasks
        state['down'] = False
        await p.type('Fix it')
        await p.until(lambda: p.tui.last_result is not None)
        await p.idle()
    drive(setup(repo), scenario, scripted([step(call('finish', **DONE))] * 2), health_fn=health)


def test_a_corrected_configuration_counts_without_a_restart(repo, setup, tmp_path):  # noqa: F811
    args = setup(repo)
    path = tmp_path / 'kcode.toml'
    right = path.read_text()
    path.write_text(right.replace('default_model', 'defualt_model'))

    async def scenario(p):
        await asyncio.sleep(0.2)
        text = screen(p.tui)
        assert text.count('config error') == 1 and "did you mean 'default_model'" in text
        await p.type('Fix it')
        assert 'Not sent' in screen(p.tui)
        path.write_text(right)
        await p.type('Fix it')
        await p.until(lambda: p.tui.last_result is not None)
        await p.idle()
        assert p.tui.agent.tasks == ['Fix it']
    drive(args, scenario, scripted([step(call('finish', **DONE))] * 2))


def test_an_unknown_command_names_the_likely_one(repo, setup):  # noqa: F811
    async def scenario(p):
        await p.until(lambda: p.tui.agent is not None)
        await p.idle()
        await p.type('/reprot')
        text = screen(p.tui)
        assert "unknown command '/reprot' – did you mean /report?" in text and '/permissions' not in text
    drive(setup(repo), scenario, scripted([]))


def test_a_command_typed_right_after_escape_keeps_its_slash(repo, setup):  # noqa: F811
    async def scenario(p):
        await p.until(lambda: p.tui.agent is not None)
        await p.idle()
        await p.keys('\x1b')
        await asyncio.sleep(0.3)
        await p.type('/status')
        assert p.tui.viewer and p.tui.viewer[0] == 'Status'
        assert '› ' not in conversation(p.tui)  # not sent as a task
    drive(setup(repo), scenario, scripted([]))


def test_the_diff_shows_new_files_with_their_content(repo, setup):  # noqa: F811
    (repo / 'new.py').write_text('answer = 42\n')
    (repo / 'staged.py').write_text('question = 6\n')
    (repo / 'calc.py').rename(repo / 'math.py')
    subprocess.run(['git', 'add', 'staged.py', 'calc.py', 'math.py'], cwd=repo, check=True)  # as `git add`/`git mv` leave it

    async def scenario(p):
        await p.until(lambda: p.tui.agent is not None)
        await p.idle()
        await p.type('/diff')
        shown = plain(p.tui.viewer[1])
        assert '+answer = 42\n' in shown and 'new.py' in shown
        assert '+question = 6\n' in shown and 'rename to math.py' in shown and 'new: ' not in shown
    drive(setup(repo), scenario, scripted([]))
