"""GitHub bridge: one tool ``github`` over the human's own ``gh`` CLI (facts, not raw pages).

Reading actions return compact facts – the PR of the current branch with its checks, failing CI log
lines, review comments as ``datei:zeile`` – so a small model does not page through JSON. Writing
actions (``pr_create``, ``comment``) publish something in the human's name: they go through the
permission check (``kch/permissions.py``; rule ``tool:github.<action>``, grant ``github``), free only in
the mode "Alles erlaubt". Branch, commit and push stay ordinary git in the shell (``commit``/``push``
ask as before).

The tool is part of the fixed tool list when ``gh`` is installed and the project has a GitHub remote
(``github = "auto"``; ``on``/``off``). ``gh`` runs outside the sandbox with the human's login, like the
browser; its token is never read by kch.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from typing import Any, Optional

READ_ACTIONS = ('status', 'pr_view', 'pr_checks', 'ci_log', 'pr_list', 'issue_view', 'issue_list')
WRITE_ACTIONS = ('pr_create', 'comment')
ACTIONS = READ_ACTIONS + WRITE_ACTIONS
LOG_LINES = 120  # failing CI log lines shown (the rest is stored like any large output)


class GitHubError(ValueError):
    pass


def remote_url(repo) -> str:
    proc = subprocess.run(['git', 'remote', 'get-url', 'origin'], cwd=repo, capture_output=True, text=True)
    if proc.returncode:
        proc = subprocess.run(['git', 'remote', '-v'], cwd=repo, capture_output=True, text=True)
    return proc.stdout.strip() if proc.returncode == 0 else ''


def github_available(cfg, repo, shadow: bool = False) -> tuple[bool, str]:
    mode = getattr(cfg, 'github', 'auto')
    if mode == 'off':
        return False, 'github = off'
    if shutil.which('gh') is None:
        return False, 'gh (GitHub CLI) nicht installiert'
    if shadow:
        return False, 'Ordner ohne Git (kein GitHub-Remote)'
    if mode == 'on':
        return True, 'github = on'
    url = remote_url(repo)
    if 'github.com' not in url and 'github' not in url:
        return False, 'kein GitHub-Remote (git remote)'
    return True, 'gh + GitHub-Remote'


def _gh(ctx, *args: str, data: Optional[str] = None) -> str:
    proc = subprocess.run(['gh', *args], cwd=ctx.ws.repo, capture_output=True, text=True, errors='replace',
                          input=data, env=_env())
    if proc.returncode:
        err = (proc.stderr or proc.stdout).strip()[:600]
        hint = (' – gh auth login im Terminal (Mensch)' if 'auth' in err.lower() or 'login' in err.lower() else '')
        raise GitHubError(f'gh {" ".join(args[:3])}: {err}{hint}')
    return proc.stdout


def _env() -> dict:
    import os
    # never a pager or a prompt: the call has no terminal
    return {**os.environ, 'GH_PAGER': 'cat', 'GH_PROMPT_DISABLED': '1', 'NO_COLOR': '1', 'GH_NO_UPDATE_NOTIFIER': '1'}


def _json(ctx, *args: str) -> Any:
    out = _gh(ctx, *args)
    try:
        return json.loads(out or 'null')
    except ValueError as err:
        raise GitHubError(f'gh {" ".join(args[:3])}: keine JSON-Antwort ({err})') from None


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
        raise GitHubError(f'number erhalten {value!r}; erlaubt: Nummer des PR/Issues (z. B. 42)')
    return str(value)


def status(ctx, a: dict) -> str:
    branch = _git(ctx, 'rev-parse', '--abbrev-ref', 'HEAD') or '?'
    upstream = _git(ctx, 'rev-parse', '--abbrev-ref', '--symbolic-full-name', '@{u}')
    counts = _git(ctx, 'rev-list', '--left-right', '--count', '@{u}...HEAD') if upstream else ''
    behind, _, ahead = counts.partition('\t')
    lines = [f'Branch {branch}' + (f', Upstream {upstream} (voraus {ahead or 0}, zurück {behind or 0})'
                                   if upstream else ', kein Upstream (noch nicht gepusht)')]
    try:
        pr = _json(ctx, 'pr', 'view', '--json', 'number,title,state,url,isDraft,reviewDecision,statusCheckRollup,'
                   'mergeable,baseRefName')
    except GitHubError as err:
        if 'no pull requests found' in str(err).lower() or 'no open pull request' in str(err).lower():
            return '\n'.join(lines + ['Kein PR für diesen Branch (anlegen: github action=pr_create, vorher pushen).'])
        raise
    lines.append(f'PR #{pr.get("number")}: {pr.get("title")} [{pr.get("state")}{", Entwurf" if pr.get("isDraft") else ""}]'
                 f' → {pr.get("baseRefName")} – {pr.get("url")}')
    lines.append(f'Review: {pr.get("reviewDecision") or "keine Entscheidung"}; mergeable: {pr.get("mergeable") or "?"}')
    checks = _checks_lines(pr.get('statusCheckRollup'))
    failed = [c for c in checks if any(w in c for w in ('failure', 'fail', 'error', 'cancelled', 'timed_out'))]
    lines.append(f'Checks: {len(checks)} gesamt, {len(failed)} fehlgeschlagen' + (':' if checks else ''))
    lines += checks
    if failed:
        lines.append('Fehlerzeilen: github action=ci_log (ohne run_id: letzter fehlgeschlagener Lauf dieses Branches).')
    return '\n'.join(lines)


def pr_view(ctx, a: dict) -> str:
    number = _number(a)
    pr = _json(ctx, 'pr', 'view', *([number] if number else []), '--json',
               'number,title,state,url,author,body,baseRefName,headRefName,files,reviews,comments,statusCheckRollup')
    lines = [f'PR #{pr["number"]}: {pr["title"]} [{pr["state"]}] {pr.get("headRefName")} → {pr.get("baseRefName")}',
             f'{pr.get("url")} von {(pr.get("author") or {}).get("login", "?")}', '']
    body = (pr.get('body') or '').strip()
    if body:
        lines += ['Beschreibung:', body[:3000], '']
    files = pr.get('files') or []
    lines.append(f'Dateien ({len(files)}): ' + ', '.join(f'{f["path"]} (+{f.get("additions", 0)}/−{f.get("deletions", 0)})'
                                                       for f in files[:40]))
    for r in pr.get('reviews') or []:
        if r.get('body') or r.get('state') not in ('COMMENTED',):
            lines.append(f'Review {(r.get("author") or {}).get("login", "?")}: {r.get("state")} – {(r.get("body") or "").strip()[:500]}')
    repo = _json(ctx, 'repo', 'view', '--json', 'nameWithOwner')['nameWithOwner']
    inline = _json(ctx, 'api', f'repos/{repo}/pulls/{pr["number"]}/comments', '--paginate')
    if inline:
        lines.append(f'Review-Kommentare im Code ({len(inline)}):')
        for c in inline:
            line = c.get('line') or c.get('original_line') or '?'
            lines.append(f'- {c.get("path")}:{line} {(c.get("user") or {}).get("login", "?")}: '
                         f'{(c.get("body") or "").strip()[:500]}')
    for c in pr.get('comments') or []:
        lines.append(f'Kommentar {(c.get("author") or {}).get("login", "?")}: {(c.get("body") or "").strip()[:500]}')
    checks = _checks_lines(pr.get('statusCheckRollup'))
    if checks:
        lines += ['Checks:'] + checks
    return '\n'.join(lines)


def pr_checks(ctx, a: dict) -> str:
    number = _number(a)
    pr = _json(ctx, 'pr', 'view', *([number] if number else []), '--json', 'number,statusCheckRollup')
    checks = _checks_lines(pr.get('statusCheckRollup'))
    return f'Checks von PR #{pr["number"]}:\n' + ('\n'.join(checks) if checks else '(keine Checks)')


def ci_log(ctx, a: dict) -> str:
    run_id = str(a.get('run_id') or '').strip()
    if run_id and not re.fullmatch(r'\d+', run_id):
        raise GitHubError(f'run_id erhalten {run_id!r}; erlaubt: Nummer eines Workflow-Laufs (gh run list)')
    if not run_id:
        branch = _git(ctx, 'rev-parse', '--abbrev-ref', 'HEAD')
        runs = _json(ctx, 'run', 'list', '--branch', branch, '--limit', '20', '--json',
                     'databaseId,conclusion,status,workflowName,displayTitle,url')
        failed = [r for r in runs or [] if r.get('conclusion') in ('failure', 'timed_out', 'cancelled', 'startup_failure')]
        if not failed:
            states = ', '.join(f'{r.get("workflowName")}: {r.get("conclusion") or r.get("status")}' for r in (runs or [])[:5])
            return f'Kein fehlgeschlagener Lauf auf {branch} (letzte: {states or "keine"}).'
        run_id = str(failed[0]['databaseId'])
        head = f'Lauf {run_id} ({failed[0].get("workflowName")}: {failed[0].get("displayTitle")}) – {failed[0].get("url")}\n'
    else:
        head = f'Lauf {run_id}\n'
    log = _gh(ctx, 'run', 'view', run_id, '--log-failed')
    lines = [ln.split('\t', 2)[-1] if ln.count('\t') >= 2 else ln for ln in log.splitlines()]
    marked = [i for i, ln in enumerate(lines) if re.search(r'(?i)\b(error|failed|failure|assert|traceback|exception)\b', ln)]
    if marked and len(lines) > LOG_LINES:  # around the first error, then the end (where the summary is)
        start = max(0, marked[0] - 20)
        shown = lines[start:start + LOG_LINES // 2] + ['…'] + lines[-LOG_LINES // 2:]
    else:
        shown = lines[-LOG_LINES:]
    return head + f'Fehlgeschlagene Schritte ({len(lines)} Zeilen, gezeigt {len(shown)}):\n' + '\n'.join(shown)


def _list(ctx, kind: str, a: dict) -> str:
    args = [kind, 'list', '--limit', str(int(a.get('limit') or 20)), '--json', 'number,title,state,author,updatedAt']
    if a.get('state'):
        if a['state'] not in ('open', 'closed', 'merged', 'all'):
            raise GitHubError(f'state erhalten {a["state"]!r}; erlaubt: open, closed, merged, all')
        args += ['--state', a['state']]
    if a.get('query'):
        args += ['--search', str(a['query'])]
    items = _json(ctx, *args) or []
    return '\n'.join(f'#{i["number"]} [{i["state"]}] {i["title"]} ({(i.get("author") or {}).get("login", "?")}, '
                     f'{str(i.get("updatedAt"))[:10]})' for i in items) or '(keine Treffer)'


def issue_view(ctx, a: dict) -> str:
    number = _number(a)
    if not number:
        raise GitHubError('issue_view braucht number (Nummer des Issues)')
    issue = _json(ctx, 'issue', 'view', number, '--json', 'number,title,state,url,author,body,labels,comments')
    lines = [f'Issue #{issue["number"]}: {issue["title"]} [{issue["state"]}] – {issue.get("url")}',
             'Labels: ' + (', '.join(lab['name'] for lab in issue.get('labels') or []) or 'keine'), '',
             (issue.get('body') or '').strip()[:4000]]
    for c in issue.get('comments') or []:
        lines.append(f'\nKommentar {(c.get("author") or {}).get("login", "?")}: {(c.get("body") or "").strip()[:1500]}')
    return '\n'.join(lines)


def pr_create(ctx, a: dict) -> str:
    title = str(a.get('title') or '').strip()
    if not title:
        raise GitHubError('pr_create braucht title (und body: was geändert, wie geprüft)')
    branch = _git(ctx, 'rev-parse', '--abbrev-ref', 'HEAD')
    if not _git(ctx, 'rev-parse', '--abbrev-ref', '--symbolic-full-name', '@{u}'):
        raise GitHubError(f'Branch {branch} ist noch nicht gepusht; erst git push -u origin {branch} (shell, fragt den '
                          'Menschen), dann pr_create')
    args = ['pr', 'create', '--title', title, '--body-file', '-']
    if a.get('base'):
        args += ['--base', str(a['base'])]
    if a.get('draft'):
        args.append('--draft')
    url = _gh(ctx, *args, data=str(a.get('body') or ''))
    return f'PR angelegt: {url.strip()}'


def comment(ctx, a: dict) -> str:
    number, body = _number(a), str(a.get('body') or '').strip()
    if not number or not body:
        raise GitHubError('comment braucht number und body')
    kind = 'pr' if a.get('kind', 'pr') == 'pr' else 'issue'
    out = _gh(ctx, kind, 'comment', number, '--body-file', '-', data=body)
    return f'Kommentar gepostet: {out.strip()}'


HANDLERS = {'status': status, 'pr_view': pr_view, 'pr_checks': pr_checks, 'ci_log': ci_log,
            'pr_list': lambda ctx, a: _list(ctx, 'pr', a), 'issue_list': lambda ctx, a: _list(ctx, 'issue', a),
            'issue_view': issue_view, 'pr_create': pr_create, 'comment': comment}


def t_github(ctx, a: dict) -> str:
    from .redact import redact
    action = a['action']
    try:
        text = HANDLERS[action](ctx, a)
    except (OSError, subprocess.SubprocessError) as err:
        raise GitHubError(f'gh nicht ausführbar: {err}') from None
    return redact(text) if getattr(ctx.cfg, 'redact_secrets', True) else text


def tool_schema() -> dict:
    s = {'type': 'string'}
    return {'type': 'object', 'additionalProperties': False, 'required': ['action'], 'properties': {
        'action': {'type': 'string', 'enum': list(ACTIONS),
                   'description': 'status = Branch, PR und Checks; pr_view = PR mit Beschreibung, Dateien, Reviews und '
                                  'Review-Kommentaren (datei:zeile); pr_checks; ci_log = Fehlerzeilen des letzten '
                                  'fehlgeschlagenen CI-Laufs; pr_list/issue_list; issue_view; pr_create und comment '
                                  'veröffentlichen (fragen den Menschen).'},
        'number': {'type': 'integer', 'minimum': 1, 'description': 'PR-/Issue-Nummer (Standard: PR des Branches).'},
        'run_id': {'type': 'integer', 'minimum': 1}, 'query': s,
        'state': {'type': 'string', 'enum': ['open', 'closed', 'merged', 'all']},
        'limit': {'type': 'integer', 'minimum': 1},
        'title': s, 'body': s, 'base': s, 'draft': {'type': 'boolean'},
        'kind': {'type': 'string', 'enum': ['pr', 'issue'], 'description': 'comment: an PR oder Issue.'}}}
