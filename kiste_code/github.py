"""GitHub bridge: one tool ``github`` over the human's own ``gh`` CLI (facts, not raw pages).

Reading actions return compact facts – the PR of the current branch with its checks, failing CI log
lines, review comments as ``file:line`` – so a small model does not page through JSON. Writing
actions (``pr_create``, ``comment``) publish something in the human's name: they go through the
permission check (``kcode/permissions.py``; rule ``tool:github.<action>``, grant ``github``), free only in
the mode "allow everything". Branch, commit and push stay ordinary git in the shell (``commit``/``push``
ask as before).

The tool is part of the fixed tool list when ``gh`` is installed and the project has a GitHub remote
(``github = "auto"``; ``on``/``off``). ``gh`` runs outside the sandbox with the human's login, like the
browser; its token is never read by kcode.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from typing import Any, Optional

from .gitguard import own_git

READ_ACTIONS = ('status', 'pr_view', 'pr_checks', 'ci_log', 'pr_list', 'issue_view', 'issue_list')
WRITE_ACTIONS = ('pr_create', 'comment')
ACTIONS = READ_ACTIONS + WRITE_ACTIONS
LOG_LINES = 120  # failing CI log lines shown (the rest is stored like any large output)


class GitHubError(ValueError):
    pass


def remote_url(repo) -> str:
    proc = own_git(['remote', 'get-url', 'origin'], repo, text=True)
    if proc.returncode:
        proc = own_git(['remote', '-v'], repo, text=True)
    return proc.stdout.strip() if proc.returncode == 0 else ''


def github_available(cfg, repo, shadow: bool = False) -> tuple[bool, str]:
    mode = getattr(cfg, 'github', 'auto')
    if mode == 'off':
        return False, 'github = off'
    if not getattr(cfg, 'sandbox_network', True):
        return False, 'network off (sandbox_network = false)'
    if shutil.which('gh') is None:
        return False, 'gh (GitHub CLI) not installed'
    if shadow:
        return False, 'folder without Git (no GitHub remote)'
    if mode == 'on':
        return True, 'github = on'
    url = remote_url(repo)
    if 'github.com' not in url and 'github' not in url:
        return False, 'no GitHub remote (git remote)'
    return True, 'gh + GitHub remote'


def _gh(ctx, *args: str, data: Optional[str] = None) -> str:
    proc = subprocess.run(['gh', *args], cwd=ctx.ws.repo, capture_output=True, text=True, errors='replace',
                          input=data, env=_env())
    if proc.returncode:
        full = (proc.stderr or proc.stdout).strip()
        err = full[:600] + (f'…[+{len(full) - 600} chars; full: shell gh {" ".join(args)}]'
                            if len(full) > 600 else '')
        hint = (' – gh auth login in the terminal (human)' if 'auth' in err.lower() or 'login' in err.lower() else '')
        raise GitHubError(f'gh {" ".join(args[:3])}: {err}{hint}')
    return proc.stdout


def _env() -> dict:
    import os
    # never a pager or a prompt: the call has no terminal; gh calls git itself (a pull request may push)
    return {**os.environ, 'GIT_NO_LAZY_FETCH': '1', 'GH_PAGER': 'cat', 'GH_PROMPT_DISABLED': '1', 'NO_COLOR': '1', 'GH_NO_UPDATE_NOTIFIER': '1'}


def _json(ctx, *args: str) -> Any:
    out = _gh(ctx, *args)
    try:
        return json.loads(out or 'null')
    except ValueError as err:
        raise GitHubError(f'gh {" ".join(args[:3])}: no JSON answer ({err})') from None


def _git(ctx, *args: str) -> str:
    from .tools import git
    return git(ctx.ws, *args).stdout.strip()


def _checks_lines(rollup: list) -> list[str]:
    lines = []
    for c in rollup or []:
        name = c.get('name') or c.get('context') or '?'
        state = (c.get('conclusion') or c.get('state') or c.get('status') or '?').lower()
        link = c.get('detailsUrl') or c.get('targetUrl') or c.get('link') or ''
        lines.append(f'- {name}: {state}' + (f' ({link})' if link and state not in ('success', 'pass') else ''))
    return lines


def _number(a: dict) -> str:
    value = a.get('number')
    if value in (None, ''):
        return ''
    if not re.fullmatch(r'\d+', str(value)):
        raise GitHubError(f'number: got {value!r}; allowed: the number of the PR/issue (e.g. 42)')
    return str(value)


def status(ctx, a: dict) -> str:
    branch = _git(ctx, 'rev-parse', '--abbrev-ref', 'HEAD') or '?'
    upstream = _git(ctx, 'rev-parse', '--abbrev-ref', '--symbolic-full-name', '@{u}')
    counts = _git(ctx, 'rev-list', '--left-right', '--count', '@{u}...HEAD') if upstream else ''
    behind, _, ahead = counts.partition('\t')
    lines = [f'Branch {branch}' + (f', upstream {upstream} (ahead {ahead or 0}, behind {behind or 0})'
                                   if upstream else ', no upstream (not pushed yet)')]
    try:
        pr = _json(ctx, 'pr', 'view', '--json', 'number,title,state,url,isDraft,reviewDecision,statusCheckRollup,'
                   'mergeable,baseRefName')
    except GitHubError as err:
        if 'no pull requests found' in str(err).lower() or 'no open pull request' in str(err).lower():
            return '\n'.join(lines + ['No PR for this branch (create: github action=pr_create, push first).'])
        raise
    lines.append(f'PR #{pr.get("number")}: {pr.get("title")} [{pr.get("state")}{", draft" if pr.get("isDraft") else ""}]'
                 f' → {pr.get("baseRefName")} – {pr.get("url")}')
    lines.append(f'Review: {pr.get("reviewDecision") or "no decision"}; mergeable: {pr.get("mergeable") or "?"}')
    checks = _checks_lines(pr.get('statusCheckRollup'))
    failed = [c for c in checks if any(w in c for w in ('failure', 'fail', 'error', 'cancelled', 'timed_out'))]
    lines.append(f'Checks: {len(checks)} total, {len(failed)} failed' + (':' if checks else ''))
    lines += checks
    if failed:
        lines.append('Error lines: github action=ci_log (without run_id: the last failed run of this branch).')
    return '\n'.join(lines)


def pr_view(ctx, a: dict) -> str:
    number = _number(a)
    pr = _json(ctx, 'pr', 'view', *([number] if number else []), '--json',
               'number,title,state,url,author,body,baseRefName,headRefName,files,reviews,comments,statusCheckRollup')
    num = pr['number']
    lines = [f'PR #{num}: {pr["title"]} [{pr["state"]}] {pr.get("headRefName")} → {pr.get("baseRefName")}',
             f'{pr.get("url")} by {(pr.get("author") or {}).get("login", "?")}', '']
    body = (pr.get('body') or '').strip()
    if body:
        lines.append('Description:')
        if len(body) > 3000:
            lines.append(body[:3000] + f'…[body cut: {len(body)} chars, showing 3000; full: shell gh pr view {num} '
                                       '--json body -q .body]')
        else:
            lines.append(body)
        lines.append('')
    files = pr.get('files') or []
    files_text = ', '.join(f'{f["path"]} (+{f.get("additions", 0)}/−{f.get("deletions", 0)})' for f in files[:40])
    if len(files) > 40:
        files_text += (f', … +{len(files) - 40} more files; full: shell gh pr view {num} --json files -q '
                       '".files[].path"')
    lines.append(f'Files ({len(files)}): {files_text}')
    for r in pr.get('reviews') or []:
        if r.get('body') or r.get('state') not in ('COMMENTED',):
            rbody = (r.get('body') or '').strip()
            cut = rbody[:500] + (f'…[+{len(rbody) - 500} chars; full: shell gh pr view {num} --json reviews]'
                                 if len(rbody) > 500 else '')
            lines.append(f'Review {(r.get("author") or {}).get("login", "?")}: {r.get("state")} – {cut}')
    repo = _json(ctx, 'repo', 'view', '--json', 'nameWithOwner')['nameWithOwner']
    inline = _json(ctx, 'api', f'repos/{repo}/pulls/{num}/comments', '--paginate')
    if inline:
        lines.append(f'Review comments in the code ({len(inline)}):')
        for c in inline:
            line = c.get('line') or c.get('original_line') or '?'
            cbody = (c.get('body') or '').strip()
            cut = cbody[:500] + (f'…[+{len(cbody) - 500} chars; full: shell gh api '
                                 f'repos/{repo}/pulls/{num}/comments]' if len(cbody) > 500 else '')
            lines.append(f'- {c.get("path")}:{line} {(c.get("user") or {}).get("login", "?")}: {cut}')
    for c in pr.get('comments') or []:
        cbody = (c.get('body') or '').strip()
        cut = cbody[:500] + (f'…[+{len(cbody) - 500} chars; full: shell gh pr view {num} --json comments]'
                             if len(cbody) > 500 else '')
        lines.append(f'Comment {(c.get("author") or {}).get("login", "?")}: {cut}')
    checks = _checks_lines(pr.get('statusCheckRollup'))
    if checks:
        lines += ['Checks:'] + checks
    return '\n'.join(lines)


def pr_checks(ctx, a: dict) -> str:
    number = _number(a)
    pr = _json(ctx, 'pr', 'view', *([number] if number else []), '--json', 'number,statusCheckRollup')
    checks = _checks_lines(pr.get('statusCheckRollup'))
    return f'Checks of PR #{pr["number"]}:\n' + ('\n'.join(checks) if checks else '(no checks)')


def ci_log(ctx, a: dict) -> str:
    run_id = str(a.get('run_id') or '').strip()
    if run_id and not re.fullmatch(r'\d+', run_id):
        raise GitHubError(f'run_id: got {run_id!r}; allowed: the number of a workflow run (gh run list)')
    if not run_id:
        branch = _git(ctx, 'rev-parse', '--abbrev-ref', 'HEAD')
        # only the last 20 runs are listed when no run_id is given: say so instead of pretending it is all
        runs = _json(ctx, 'run', 'list', '--branch', branch, '--limit', '20', '--json',
                     'databaseId,conclusion,status,workflowName,displayTitle,url')
        failed = [r for r in runs or [] if r.get('conclusion') in ('failure', 'timed_out', 'cancelled', 'startup_failure')]
        if not failed:
            states = ', '.join(f'{r.get("workflowName")}: {r.get("conclusion") or r.get("status")}' for r in (runs or [])[:5])
            return (f'No failed run on {branch} among the last 20 runs (last: {states or "none"}); '
                    f'older runs: shell gh run list --branch {branch} --limit 100)')
        run_id = str(failed[0]['databaseId'])
        head = f'Run {run_id} ({failed[0].get("workflowName")}: {failed[0].get("displayTitle")}) – {failed[0].get("url")}\n'
    else:
        head = f'Run {run_id}\n'
    log = _gh(ctx, 'run', 'view', run_id, '--log-failed')
    lines = [ln.split('\t', 2)[-1] if ln.count('\t') >= 2 else ln for ln in log.splitlines()]
    marked = [i for i, ln in enumerate(lines) if re.search(r'(?i)\b(error|failed|failure|assert|traceback|exception)\b', ln)]
    if marked and len(lines) > LOG_LINES:  # around the first error, then the end (where the summary is)
        start = max(0, marked[0] - 20)
        shown = lines[start:start + LOG_LINES // 2] + ['…'] + lines[-LOG_LINES // 2:]
    else:
        shown = lines[-LOG_LINES:] if len(lines) > LOG_LINES else lines
    omitted = max(0, len(lines) - sum(1 for s in shown if s != '…'))
    tail = (f'\n… {omitted} of {len(lines)} log lines omitted; full log: shell gh run view {run_id} --log-failed'
            if omitted else '')
    return head + f'Failed steps ({len(lines)} lines, showing {len(shown)}):\n' + '\n'.join(shown) + tail


def _list(ctx, kind: str, a: dict) -> str:
    args = [kind, 'list', '--limit', str(int(a.get('limit') or 20)), '--json', 'number,title,state,author,updatedAt']
    if a.get('state'):
        if a['state'] not in ('open', 'closed', 'merged', 'all'):
            raise GitHubError(f'state: got {a["state"]!r}; allowed: open, closed, merged, all')
        args += ['--state', a['state']]
    if a.get('query'):
        args += ['--search', str(a['query'])]
    items = _json(ctx, *args) or []
    return '\n'.join(f'#{i["number"]} [{i["state"]}] {i["title"]} ({(i.get("author") or {}).get("login", "?")}, '
                     f'{str(i.get("updatedAt"))[:10]})' for i in items) or '(no matches)'


def issue_view(ctx, a: dict) -> str:
    number = _number(a)
    if not number:
        raise GitHubError('issue_view needs number (the number of the issue)')
    issue = _json(ctx, 'issue', 'view', number, '--json', 'number,title,state,url,author,body,labels,comments')
    num = issue['number']
    raw_body = (issue.get('body') or '').strip()
    body = raw_body if len(raw_body) <= 4000 else (
        raw_body[:4000] + f'…[body cut: {len(raw_body)} chars, showing 4000; full: shell gh issue view {num} '
                          '--json body -q .body]')
    lines = [f'Issue #{num}: {issue["title"]} [{issue["state"]}] – {issue.get("url")}',
             'Labels: ' + (', '.join(lab['name'] for lab in issue.get('labels') or []) or 'none'), '', body]
    for c in issue.get('comments') or []:
        cbody = (c.get('body') or '').strip()
        cut = cbody[:1500] + (f'…[+{len(cbody) - 1500} chars; full: shell gh issue view {num} --json comments]'
                              if len(cbody) > 1500 else '')
        lines.append(f'\nComment {(c.get("author") or {}).get("login", "?")}: {cut}')
    return '\n'.join(lines)


def pr_create(ctx, a: dict) -> str:
    title = str(a.get('title') or '').strip()
    if not title:
        raise GitHubError('pr_create needs title (and body: what changed, how it was checked)')
    branch = _git(ctx, 'rev-parse', '--abbrev-ref', 'HEAD')
    if not _git(ctx, 'rev-parse', '--abbrev-ref', '--symbolic-full-name', '@{u}'):
        raise GitHubError(f'Branch {branch} is not pushed yet; first git push -u origin {branch} (shell, asks the '
                          'human), then pr_create')
    args = ['pr', 'create', '--title', title, '--body-file', '-']
    if a.get('base'):
        args += ['--base', str(a['base'])]
    if a.get('draft'):
        args.append('--draft')
    url = _gh(ctx, *args, data=str(a.get('body') or ''))
    return f'PR created: {url.strip()}'


def comment(ctx, a: dict) -> str:
    number, body = _number(a), str(a.get('body') or '').strip()
    if not number or not body:
        raise GitHubError('comment needs number and body')
    kind = 'pr' if a.get('kind', 'pr') == 'pr' else 'issue'
    out = _gh(ctx, kind, 'comment', number, '--body-file', '-', data=body)
    return f'Comment posted: {out.strip()}'


HANDLERS = {'status': status, 'pr_view': pr_view, 'pr_checks': pr_checks, 'ci_log': ci_log,
            'pr_list': lambda ctx, a: _list(ctx, 'pr', a), 'issue_list': lambda ctx, a: _list(ctx, 'issue', a),
            'issue_view': issue_view, 'pr_create': pr_create, 'comment': comment}


def t_github(ctx, a: dict) -> str:
    from .redact import redact
    action = a['action']
    try:
        text = HANDLERS[action](ctx, a)
    except (OSError, subprocess.SubprocessError) as err:
        raise GitHubError(f'gh not runnable: {err}') from None
    return redact(text) if getattr(ctx.cfg, 'redact_secrets', True) else text


def tool_schema() -> dict:
    s = {'type': 'string'}
    return {'type': 'object', 'additionalProperties': False, 'required': ['action'], 'properties': {
        'action': {'type': 'string', 'enum': list(ACTIONS),
                   'description': 'status = branch, PR and checks; pr_view = PR with description, files, reviews and '
                                  'review comments (file:line); pr_checks; ci_log = error lines of the last '
                                  'failed CI run; pr_list/issue_list; issue_view; pr_create and comment '
                                  'publish (ask the human).'},
        'number': {'type': 'integer', 'minimum': 1, 'description': 'PR/issue number (default: the branch\'s PR).'},
        'run_id': {'type': 'integer', 'minimum': 1}, 'query': s,
        'state': {'type': 'string', 'enum': ['open', 'closed', 'merged', 'all']},
        'limit': {'type': 'integer', 'minimum': 1},
        'title': s, 'body': s, 'base': s, 'draft': {'type': 'boolean'},
        'kind': {'type': 'string', 'enum': ['pr', 'issue'], 'description': 'comment: on a PR or an issue.'}}}
