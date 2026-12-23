"""Context budget for a 150k window: measuring, offloading old tool output, compaction.

Rules (from the KIste agent runtime: the model authors its own state, replay stays clean):
* Measuring: the last reply's real usage (prompt + completion tokens) is the anchor; messages
  added since are estimated at 3 chars/token. A change of old messages drops the anchor.
* Trigger = window - window/10 - window/7 (113572 at 150000): above it one full tool step and
  the reply incl. reasoning (or the notes turn) still fit.
* Step 1 at the trigger – offload: old tool results outside the protected recent tail are stored
  and replaced in place by a reference (id, size, how to read). Reasoning and the model's own
  turns are never touched. If that brings the prompt below the low-water mark, done.
* Step 2 – compaction: a notes turn first (the model updates its own notepad; only notes_write
  runs), then the context becomes system + task + boundary (notepad verbatim + system facts) +
  the recent tail in whole turn groups (assistant turn with its tool results, reasoning kept). The
  human's task messages have a budget of their own; what leaves the context is stored and named there.
  No summary is written by anyone but the model itself.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Optional

from .config import ESTIMATE_CHARS_PER_TOKEN, Config

OFFLOAD_MIN_CHARS = 600
OFFLOAD_MARK = ('[offloaded', '[ausgelagert')  # also the German stub of older sessions
CORE_CHARS = 160  # one short core line per dropped tool result at a boundary (the full text stays stored)
BOUNDARY_LISTS_CHARS = 4000  # one budget for the boundary's earlier-results cores and read register


def condense_tool_result(text: str, max_chars: int = CORE_CHARS) -> str:
    """The short core of a tool result: its first meaningful line, shortened with a marker."""
    lines = [ln.strip() for ln in (text or '').splitlines() if ln.strip()]
    core = lines[0] if lines else '(empty)'
    if len(core) > max_chars:
        core = core[:max_chars - 1] + '…'
    return core


IMAGE_CHARS = 4500  # planning value for one screenshot (~1500 tokens) until the usage anchor measures it


def content_chars(content) -> int:
    if isinstance(content, list):  # multimodal: text parts + images
        return sum(len(p.get('text') or '') if p.get('type') == 'text' else IMAGE_CHARS for p in content)
    return len(content or '')


def msg_chars(msg: dict) -> int:
    size = content_chars(msg.get('content')) + len(msg.get('reasoning_content') or '')
    for call in msg.get('tool_calls') or []:
        size += len(call['function'].get('arguments') or '') + len(call['function'].get('name') or '') + 20
    return size + 12


def estimate_tokens(messages: list[dict], extra_chars: int = 0) -> int:
    return (sum(msg_chars(m) for m in messages) + extra_chars) // ESTIMATE_CHARS_PER_TOKEN


RATIO_BOUNDS = (0.5, 2.0)  # sanity bounds of the measured tokens-per-estimate ratio (images, odd usage reports)


@dataclass
class Meter:
    """Prompt-size estimate anchored on the last measured request. Between anchors (after an offload or a
    compaction) the character estimate is scaled by the ratio last measured for this model and conversation
    (P3: one measure before and after a boundary, not real tokens before and a raw estimate after)."""
    tools_chars: int = 0
    anchor_tokens: Optional[int] = None
    anchor_len: int = 0
    ratio: float = 1.0  # measured prompt tokens / character estimate of the same request

    def record(self, messages_sent: int, prompt_tokens: Optional[int], completion_tokens: Optional[int],
               estimate: Optional[int] = None) -> None:
        if prompt_tokens is None:
            self.anchor_tokens = None
            return
        if estimate:
            low, high = RATIO_BOUNDS
            self.ratio = min(max(prompt_tokens / estimate, low), high)
        self.anchor_tokens = prompt_tokens + (completion_tokens or 0)
        self.anchor_len = messages_sent + 1  # the reply is part of the anchor

    def refused(self, prompt_tokens: int, estimate: int) -> None:
        """The server refused a request for its length and named the size of its prompt."""
        self.record(0, prompt_tokens, 0, estimate)
        self.invalidate()

    def estimate(self, messages: list[dict]) -> int:
        """Calibrated estimate of a whole prompt (tool schemas included), without an anchor."""
        return int(estimate_tokens(messages, self.tools_chars) * self.ratio)

    def shrink(self, removed_chars: int) -> None:
        """Old messages got shorter (offloading): keep the anchor, subtract a cautious (3/4) calibrated estimate."""
        if self.anchor_tokens is not None:
            self.anchor_tokens -= int(removed_chars / ESTIMATE_CHARS_PER_TOKEN * self.ratio * 3 / 4)

    def invalidate(self) -> None:
        self.anchor_tokens = None

    def tokens(self, messages: list[dict]) -> int:
        if self.anchor_tokens is not None and self.anchor_len <= len(messages):
            return self.anchor_tokens + int(estimate_tokens(messages[self.anchor_len:]) * self.ratio)
        return self.estimate(messages)


def turn_groups(messages: list[dict], start: int) -> list[tuple[int, int]]:
    """Index ranges [a, b) of whole groups from ``start``: a user message, or an assistant turn
    with all its tool results. A tail cut at a group border never orphans a tool result."""
    groups: list[tuple[int, int]] = []
    i = start
    while i < len(messages):
        j = i + 1
        if messages[i].get('role') == 'assistant':
            while j < len(messages) and messages[j].get('role') == 'tool':
                j += 1
        groups.append((i, j))
        i = j
    return groups


def protected_from(messages: list[dict], start: int, cfg: Config) -> int:
    """Index from which messages belong to the recent tail (kept verbatim)."""
    budget = cfg.keep_recent_budget()
    tools_seen = 0
    used = 0
    first = len(messages)
    for a, b in reversed(turn_groups(messages, start)):
        size = sum(msg_chars(m) for m in messages[a:b]) // ESTIMATE_CHARS_PER_TOKEN
        n_tools = sum(1 for m in messages[a:b] if m.get('role') == 'tool')
        if first < len(messages) and used + size > budget and tools_seen >= cfg.keep_recent_tool_results:
            break
        used += size
        tools_seen += n_tools
        first = a
    return first


def offload_old_results(messages: list[dict], start: int, cfg: Config, store) -> tuple[int, int]:
    """Store old tool results outside the recent tail; returns (count, characters removed)."""
    limit = protected_from(messages, start, cfg)
    count = removed = 0
    for msg in messages[start:limit]:
        if msg.get('_image') and isinstance(msg.get('content'), list):
            removed += content_chars(msg['content'])
            msg['content'] = f'[Image offloaded: {msg["_image"]} – take a new screenshot if needed]'
            removed -= len(msg['content'])
            count += 1
            continue
        content = msg.get('content') or ''
        if msg.get('role') != 'tool' or len(content) < OFFLOAD_MIN_CHARS or content.startswith(OFFLOAD_MARK):
            continue
        ident = msg.get('_stored') or store.put(content, msg.get('_label', 'tool output'))
        msg.setdefault('_core', condense_tool_result(content))
        msg.setdefault('_chars', len(content))
        msg['_stored'] = ident
        msg['content'] = store.reference(ident, store.get(ident), 'offloaded')
        count += 1
        removed += len(content) - len(msg['content'])
    return count, removed


def select_tail(messages: list[dict], start: int, budget_tokens: int, ratio: float = 1.0) -> list[dict]:
    """Recent whole groups within ``budget_tokens`` (at least the newest model step), measured like the whole prompt: the
    character estimate scaled by the ratio measured for this model (Meter.ratio). Task messages of the human are
    preferred: newest first, within a budget of the same size of their own – none when the newest does not fit (the
    boundary then names it as the current task, and no older task may follow it). Everything else (screenshots and
    nudges of the loop included) shares the normal budget. Collected backwards then flattened once, so
    selecting across many groups stays linear in the message count."""
    selected: list[list[dict]] = []
    used = used_tasks = 0
    full = has_step = False
    task_budget = budget_tokens
    for a, b in reversed(turn_groups(messages, start)):
        group = messages[a:b]
        if any(m.get('_notes_turn') or m.get('_boundary') for m in group):
            continue
        size = int(sum(msg_chars(m) for m in group) / ESTIMATE_CHARS_PER_TOKEN * ratio)
        if group[0].get('_task'):
            if used_tasks + size <= task_budget:
                selected.append(group)
                used_tasks += size
            elif not used_tasks:
                task_budget = 0
            continue
        if has_step and (full or used + size > budget_tokens):
            full = True
            continue
        selected.append(group)
        used += size
        has_step = has_step or group[0].get('role') == 'assistant'
    # A tail must not begin with tool results or a dangling user hint of the loop; it may begin
    # with an assistant turn (the boundary message precedes it).
    return [m for group in reversed(selected) for m in group]


def tools_chars(schemas: list[dict]) -> int:
    return len(json.dumps(schemas, ensure_ascii=False))
