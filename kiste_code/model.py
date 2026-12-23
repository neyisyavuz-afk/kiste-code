"""OpenAI-compatible chat client (stdlib only) plus a scripted model for tests.

The client sends the conversation as it is stored: assistant turns keep their
``reasoning_content`` (clean replay). The one exception is ``strip_reasoning=True``, which the
agent uses only for the retry of a notes turn that failed on a real context-length error.

Consistent with the backend manifest, reasoning is read from ``reasoning_content`` or ``reasoning``
(both are read, and with ``reasoning_field = "auto"`` replayed in the key the server used) and tool
calls are read from structured ``tool_calls`` or from text markup (``<tool_call>`` blocks), so the
loop always sees one shape.
"""
from __future__ import annotations

import http.client
import json
import re
import socket
import threading
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional

from .config import Config, endpoint_problem
from .redact import redact


def _local(url: str) -> bool:
    """A model server on this machine or in the LAN, not a remote provider."""
    import ipaddress
    from urllib.parse import urlparse
    host = urlparse(url).hostname or ''
    if host == 'localhost' or '.' not in host and ':' not in host:
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host.endswith(('.local', '.lan', '.internal'))
    return ip.is_loopback or ip.is_private


class ModelError(RuntimeError):
    """``status``: the HTTP status the server answered with (None: not reached, or no readable reply)."""

    def __init__(self, text: str = '', status: Optional[int] = None):
        super().__init__(text)
        self.status = status


class ContextLengthError(ModelError):
    """The request did not fit the served window (HTTP 400 with a length message)."""

    @property
    def window(self) -> Optional[int]:
        """The served window named in the server's message (vLLM "maximum context length is N tokens", llama.cpp
        "available context size (N tokens)" / "n_ctx": N, SGLang "context length (N tokens)" …)."""
        return self._named(_SERVED_WINDOW)

    @property
    def prompt_tokens(self) -> Optional[int]:
        """The size of the refused prompt, where the message names it: a measurement as good as a reply's usage."""
        return self._named(_REFUSED_PROMPT)

    def _named(self, pattern: re.Pattern) -> Optional[int]:
        m = pattern.search(str(self))
        return int(next(g for g in m.groups() if g)) if m else None


class ServedError(ModelError):
    """The server answered 200 and reported an error in the body or in the event stream."""


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str  # JSON object text (as the model wrote it, or normalised – see normalize_arguments)
    raw: Optional[str] = None  # the model's text when it was no JSON object (arguments is then "{}")

    def wire(self) -> dict:
        return {'id': self.id, 'type': 'function',
                'function': {'name': self.name, 'arguments': self.arguments}}


@dataclass
class Reply:
    content: str = ''
    reasoning: str = ''
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str = ''
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    cached_tokens: Optional[int] = None  # prompt tokens the server took from its prefix cache (usage details)
    reasoning_field: str = ''  # the key the server returned the reasoning in ('' = from <think> text)

    def message(self) -> dict:
        msg: dict[str, Any] = {'role': 'assistant', 'content': self.content or ''}
        if self.reasoning:
            msg['reasoning_content'] = self.reasoning
            if self.reasoning_field:
                msg['_reasoning_field'] = self.reasoning_field  # replayed in the server's own key (auto)
        if self.tool_calls:
            msg['tool_calls'] = [call.wire() for call in self.tool_calls]
        return msg


_LENGTH_HINTS = ('context length', 'context_length', 'context size', 'context window', 'too many tokens',
                 'prompt is too long', 'input tokens', 'max_model_len', 'maximum model length')
_LENGTH_STATUS = (400, 413, 422)
_SERVED_WINDOW = re.compile(r'maximum context length is (\d+)|context (?:size|length) \((\d+) tokens|'
                            r'context length of (?:only )?(\d+)|maximum model length of (\d+)|"n_ctx":\s*(\d+)')
_REFUSED_PROMPT = re.compile(r'(\d+) input tokens|\((\d+) in the (?:messages|prompt)|"n_prompt_tokens":\s*(\d+)|'
                             r'(?:request|input) \((\d+) tokens\)|(\d+) tokens from the input')
_TRANSIENT_STATUS = (408, 425, 429)  # besides every 5xx: the same request can succeed a little later
RETRY_AFTER_MAX_S = 600.0  # a server that asks for a longer pause (a used-up quota) ends the task resumable instead
_CUT_REASONS = ('length', 'max_tokens', 'model_length')  # names of "cut at the reply limit"
_THINK = re.compile(r'<think>(.*?)</think>', re.S)
_TOOL_BLOCK = re.compile(r'<tool_call>(.*?)</tool_call>', re.S)
_XML_FUNC = re.compile(r'<function=([^>\s]+)>(.*?)</function>', re.S)
_XML_PARAM = re.compile(r'<parameter=([^>\s]+)>\n?(.*?)\n?</parameter>', re.S)
_JSON_NAME = re.compile(r'"name"\s*:\s*"([^"]+)"')
_MARKUP = ('<tool_call>', '</tool_call>', '<function=', '<parameter=')


def has_tool_markup(text: str) -> bool:
    """Tool-call markup the parsers could not turn into a call (broken format, not an answer)."""
    return any(mark in text for mark in _MARKUP)


def load_arguments(raw: str):
    """JSON of tool arguments, tolerant to raw newlines/tabs inside strings (strict=False)."""
    return json.loads(raw, strict=False) if raw and raw.strip() else {}


def normalize_arguments(raw) -> tuple[str, Optional[str]]:
    """(arguments to store and replay, the raw text if it was unusable).

    The stored assistant turn is sent back with every request; the server's chat template parses each
    ``arguments`` strictly and answers HTTP 400 when that fails – one broken
    call would break every later request of the session. So: a valid object stays byte-identical,
    a tolerant parse (raw newlines in strings) is stored re-encoded, anything else is stored as
    ``{}`` and the raw text goes to the error message for the model."""
    if isinstance(raw, dict):  # a server that sends arguments as an object
        return json.dumps(_clean_names(raw), ensure_ascii=False), None
    if raw is None:
        return '{}', None
    if not isinstance(raw, str):
        return '{}', json.dumps(raw)
    try:
        args = json.loads(raw)
        if isinstance(args, dict):
            clean = _clean_names(args)
            return (raw if clean == args else json.dumps(clean, ensure_ascii=False)), None
    except (ValueError, TypeError):
        pass
    try:
        parsed = load_arguments(raw)
    except (ValueError, TypeError):
        return '{}', raw
    if isinstance(parsed, dict):
        return json.dumps(_clean_names(parsed), ensure_ascii=False), None
    return '{}', raw


def _clean_names(args: dict) -> dict:
    """Parameter names without the leftovers of a slip in the XML call format (``<parameter=old_string">``)."""
    out = {}
    for key, value in args.items():
        name = key.strip(' "\'=') or key
        out[key if name in args or name in out else name] = value
    return out


def _new_id() -> str:
    return 'call_' + uuid.uuid4().hex[:12]


def _xml_call(func: re.Match) -> ToolCall:
    args = {}
    for key, value in _XML_PARAM.findall(func.group(2)):
        # Kept as text: the tool registry converts by the schema type (a JSON file's
        # content or a quoted old_string must stay exactly as written).
        args[key] = value
    return ToolCall(_new_id(), func.group(1), json.dumps(args, ensure_ascii=False))


def parse_text_tool_calls(content: str) -> tuple[str, list[ToolCall]]:
    """Tool calls written as text (JSON or XML, with or without the ``<tool_call>``
    wrapper) -> (remaining text, calls)."""
    calls: list[ToolCall] = []
    blocks = _TOOL_BLOCK.findall(content)
    # XML without the wrapper – only as the end of the reply (like a call), not a
    # report that merely mentions the format in its text.
    if not blocks and '<function=' in content and content.rstrip().endswith('</function>'):
        calls = [_xml_call(m) for m in _XML_FUNC.finditer(content)]
        return (_XML_FUNC.sub('', content).strip() if calls else content), calls
    for block in blocks:
        block = block.strip()
        xml = _XML_FUNC.search(block)
        if xml:
            calls.append(_xml_call(xml))
            continue
        try:
            data = load_arguments(block)
            if not isinstance(data, dict):
                raise ValueError('not an object')
        except ValueError:
            # The loop answers with a concrete JSON error (the name, if readable, for context).
            name = _JSON_NAME.search(block)
            calls.append(ToolCall(_new_id(), name.group(1) if name else '', block))
            continue
        args = data.get('arguments', data.get('parameters', {}))
        calls.append(ToolCall(_new_id(), str(data.get('name', '')),
                              args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)))
    rest = _TOOL_BLOCK.sub('', content).strip() if calls else content
    return rest, calls


def _dict(value) -> dict:
    """A payload part as a dict: ``null`` (or anything else) from another server is an empty one."""
    return value if isinstance(value, dict) else {}


def _text_of(value) -> str:
    """Message content as text: a string, ``null``, or a list of parts (``[{type: text, text}]``)."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return ''.join(str(_dict(p).get('text') or '') if not isinstance(p, str) else p for p in value)
    return '' if value is None else str(value)


def _wire_call(c: dict) -> ToolCall:
    fn = _dict(c.get('function'))
    name = fn.get('name')
    return ToolCall(str(c.get('id') or '') or _new_id(), name if isinstance(name, str) else '',
                    fn.get('arguments') or '{}')


def reply_from_payload(payload: dict, tool_call_format: str = 'auto') -> Reply:
    try:
        choice = payload['choices'][0]
    except (KeyError, IndexError, TypeError):
        raise ModelError(f'Reply without choices: {str(payload)[:300]}') from None
    if not isinstance(choice, dict):
        raise ModelError(f'Reply without readable choices: {str(payload)[:300]}')
    msg = _dict(choice.get('message'))
    content = _text_of(msg.get('content'))
    reasoning = _text_of(msg.get('reasoning_content')) or _text_of(msg.get('reasoning'))
    if msg.get('reasoning_content') and msg.get('reasoning'):
        reasoning_field = 'both'
    elif msg.get('reasoning_content'):
        reasoning_field = 'reasoning_content'
    else:
        reasoning_field = 'reasoning' if msg.get('reasoning') else ''
    if not reasoning and '<think>' in content:
        reasoning = '\n'.join(part.strip() for part in _THINK.findall(content))
        content = _THINK.sub('', content).strip()
    elif '</think>' in content and not reasoning:
        head, _, content = content.partition('</think>')
        reasoning, content = head.replace('<think>', '').strip(), content.strip()
    raw_calls = msg.get('tool_calls') if isinstance(msg.get('tool_calls'), list) else []
    # A null element (or one without a function) carries no call; a null name is an empty one.
    calls = [_wire_call(c) for c in raw_calls if isinstance(c, dict) and isinstance(c.get('function'), dict)]
    if not calls and tool_call_format != 'openai' and ('<tool_call>' in content or '<function=' in content):
        content, calls = parse_text_tool_calls(content)
    finish = str(choice.get('finish_reason') or '')
    usage = _dict(payload.get('usage'))
    cached = _dict(usage.get('prompt_tokens_details')).get('cached_tokens')
    return Reply(content=content, reasoning=reasoning, tool_calls=calls,
                 finish_reason='length' if finish in _CUT_REASONS else finish,
                 prompt_tokens=usage.get('prompt_tokens'),
                 completion_tokens=usage.get('completion_tokens'),
                 cached_tokens=cached if isinstance(cached, int) else None, reasoning_field=reasoning_field)


def wire_messages(messages: Iterable[dict], replay_reasoning: bool = True,
                  field: str = 'auto') -> list[dict]:
    """Messages as sent. Stored reasoning lives in ``reasoning_content``; ``field`` names the key
    the server's chat template reads (``reasoning_content``, ``reasoning``, ``both``) or ``auto``:
    the key the server itself returned this turn's reasoning in (server versions differ)."""
    out = []
    for msg in messages:
        clean = {k: v for k, v in msg.items() if not k.startswith('_')}
        reasoning = clean.pop('reasoning_content', None)
        if replay_reasoning and reasoning:
            key = (msg.get('_reasoning_field') or 'reasoning_content') if field == 'auto' else field
            if key in ('reasoning_content', 'both'):
                clean['reasoning_content'] = reasoning
            if key in ('reasoning', 'both'):
                clean['reasoning'] = reasoning
        out.append(clean)
    return out


class _Tracked:
    """urllib handlers that remember the socket of the open request, so another thread can abort
    it (TUI: Ctrl+C ends a running model step at once instead of after the reply). The socket is
    kept apart: http.client drops ``conn.sock`` once a response will close the connection."""

    @staticmethod
    def handlers(track: Callable[[Any], None]) -> list:
        def tracking(base):
            class Conn(base):
                def connect(self):
                    super().connect()
                    track(self.sock)
            return Conn

        http_conn, https_conn = tracking(http.client.HTTPConnection), tracking(http.client.HTTPSConnection)

        class HTTP(urllib.request.HTTPHandler):
            def http_open(self, req):
                return self.do_open(http_conn, req)

        class HTTPS(urllib.request.HTTPSHandler):
            def https_open(self, req):
                extra = {'context': self._context}
                if hasattr(self, '_check_hostname'):  # Python 3.11
                    extra['check_hostname'] = self._check_hostname
                return self.do_open(https_conn, req, **extra)
        return [HTTP(), HTTPS()]


def _call_index(tc: dict, fn: dict, calls: dict) -> int:
    """The slot of a streamed tool-call part. With ``index`` that one; without (some servers omit it),
    a part continues the last call unless it starts a new one: another id, or a name after the last call
    already has its name and arguments. Parts without index never merge two calls into one."""
    index = tc.get('index')
    if isinstance(index, int) and not isinstance(index, bool):
        return index
    if isinstance(index, str) and index.isdigit():
        return int(index)
    if not calls:
        return 0
    last_key = max(calls)
    last = calls[last_key]
    new_id = tc.get('id') and last['id'] and tc['id'] != last['id']
    new_name = fn.get('name') and last['name'] and (last['arguments'] or tc.get('id'))
    return last_key + 1 if new_id or new_name else last_key


def _raise_served_error(payload) -> None:
    """An error the server put into a 200 answer or a stream event (``{"error": …}``, vLLM ``{"object": "error"}``)."""
    if not isinstance(payload, dict):
        return
    err = payload.get('error') or (payload if payload.get('object') == 'error' else None)
    if err:
        text = json.dumps(err, ensure_ascii=False)[:500]
        code = str(_dict(err).get('code'))
        too_long = any(h in text.lower() for h in _LENGTH_HINTS)
        raise ServedError(f'Error in the reply: {text}', int(code) if code.isdigit() else 400 if too_long else 500)


class StreamCutError(ConnectionError):
    """The event stream ended without its end ([DONE] or a choice with finish_reason): the turn may be incomplete
    (half a tool call). A transport error: the same request is sent again from the last reliable state."""


def _stream_payload(lines: Iterable[bytes], on_delta: Optional[Callable[[str, str], None]]) -> dict:
    """Server-sent events of a streamed chat completion -> the payload a non-streamed request
    would have returned. The reply is then parsed by the same ``reply_from_payload``, so a
    streamed turn is stored (and replayed) exactly like a non-streamed one; the deltas only feed
    the live display. Reasoning keeps the key the server used (``reasoning_content`` and/or
    ``reasoning``), which ``reasoning_field = "auto"`` replays."""
    content: list[str] = []
    reasoning: dict[str, list[str]] = {}
    calls: dict[int, dict] = {}
    finish = ''
    usage: Optional[dict] = None
    seen = done = False
    other: list[str] = []
    for raw in lines:
        line = raw.decode('utf-8', 'replace').strip()
        if not line.startswith('data:'):
            if not seen:
                other.append(line)
            continue
        seen = True
        data = line[5:].strip()
        if data == '[DONE]':
            done = True
            break
        try:
            chunk = json.loads(data)
        except ValueError:
            continue
        if not isinstance(chunk, dict):
            continue
        if isinstance(chunk.get('usage'), dict):
            usage = chunk['usage']
        _raise_served_error(chunk)
        for choice in chunk.get('choices') or []:
            if not isinstance(choice, dict):
                continue
            delta = _dict(choice.get('delta'))
            for key in ('reasoning_content', 'reasoning'):
                piece = delta.get(key)
                if piece:
                    reasoning.setdefault(key, []).append(piece)
                    if on_delta and (key == 'reasoning_content' or 'reasoning_content' not in reasoning):
                        on_delta('reasoning', piece)
            if delta.get('content'):
                content.append(delta['content'])
                if on_delta:
                    on_delta('content', delta['content'])
            for tc in delta.get('tool_calls') or []:
                if not isinstance(tc, dict):
                    continue
                fn = _dict(tc.get('function'))
                slot = calls.setdefault(_call_index(tc, fn, calls), {'id': '', 'name': '', 'arguments': []})
                if tc.get('id'):
                    slot['id'] = tc['id']
                if isinstance(fn.get('name'), str) and fn['name']:
                    slot['name'] += fn['name']
                    if on_delta:
                        on_delta('tool', fn['name'])
                if fn.get('arguments'):
                    slot['arguments'].append(fn['arguments'] if isinstance(fn['arguments'], str)
                                             else json.dumps(fn['arguments'], ensure_ascii=False))
                    if on_delta:
                        on_delta('tool_args', slot['arguments'][-1])
            if choice.get('finish_reason'):
                finish = choice['finish_reason']
    if not seen:  # a server that ignores "stream": a plain JSON answer
        try:
            return json.loads('\n'.join(other))
        except ValueError:
            raise ModelError(f'Reply neither stream nor JSON: {" ".join(other)[:300]}') from None
    if not done and not finish:  # a provider without [DONE] ends with a finish_reason; neither: cut in transport
        raise StreamCutError('Stream cut off without an end ([DONE]/finish_reason) – reply incomplete')
    message: dict[str, Any] = {'role': 'assistant', 'content': ''.join(content) or None}
    for key, parts in reasoning.items():
        message[key] = ''.join(parts)
    if calls:
        message['tool_calls'] = [{'id': c['id'] or _new_id(), 'type': 'function',
                                  'function': {'name': c['name'], 'arguments': ''.join(c['arguments']) or '{}'}}
                                 for _, c in sorted(calls.items())]
    payload: dict[str, Any] = {'choices': [{'index': 0, 'message': message, 'finish_reason': finish}]}
    if usage:
        payload['usage'] = usage
    return payload


def effort_fields(cfg: Config, effort: Optional[str]) -> dict:
    """Request fields for the Denkstufe (``effort``; None = the configured one), generic over the profile:
    ``reasoning_effort_via`` names the place, ``reasoning_effort_map`` the provider's value. Into
    ``chat_template_kwargs`` it is merged with what ``extra_body`` already puts there (the dedicated
    setting wins for its own key)."""
    from .config import effort_value, effort_via
    level = cfg.reasoning_effort if effort is None else effort
    via = effort_via(cfg)
    kwargs = (cfg.extra_body or {}).get('chat_template_kwargs') or {}
    if level == 'off' and via == 'chat_template_kwargs':  # the template's own switch (no reasoning_effort then)
        return {'chat_template_kwargs': {**{k: v for k, v in kwargs.items() if k != 'reasoning_effort'},
                                         'enable_thinking': False}}
    if not level or level == 'off' or via == 'none':
        return {}
    value = effort_value(cfg, level)
    if via == 'reasoning_effort':
        return {'reasoning_effort': value}
    if via == 'reasoning':
        return {'reasoning': {**((cfg.extra_body or {}).get('reasoning') or {}), 'effort': value}}
    # the human's level wins over a switch inherited from extra_body (enable_thinking=false next to xhigh)
    kwargs = {k: v for k, v in kwargs.items() if not (k == 'enable_thinking' and v is False)}
    return {'chat_template_kwargs': {**kwargs, 'reasoning_effort': value}}


def request_params(cfg: Config, effort: Optional[str] = None, max_tokens: Optional[int] = None) -> dict:
    """The request fields besides messages and tools – the one place that builds them (sent with every request, and
    recorded once in the trace's start event so a bench manifest names the effective parameters).

    The reply budget is the one kcode computed for this request (it never exceeds the window's room); a max_tokens in
    extra_body is the profile's cap on it, never a replacement. With the Denkstufe "off", a level left in extra_body
    for another wire format is not sent either."""
    from .config import effort_via
    extra = dict(cfg.extra_body or {})
    budget = max_tokens or cfg.reply_tokens
    cap = extra.pop('max_tokens', None)
    if isinstance(cap, int) and not isinstance(cap, bool) and cap > 0:
        budget = min(budget, cap)
    level = cfg.reasoning_effort if effort is None else effort
    if level == 'off' and effort_via(cfg) != 'chat_template_kwargs':
        extra.pop('reasoning_effort', None)
        extra.pop('reasoning', None)
    return {'model': cfg.model, 'tool_choice': 'auto', 'temperature': cfg.temperature, 'top_p': cfg.top_p,
            'top_k': cfg.top_k, **extra, 'max_tokens': budget, **effort_fields(cfg, effort)}


def _retry_after(headers) -> float:
    """The pause a server asks for (``Retry-After``: seconds or an HTTP date); 0 = none named."""
    value = str((headers or {}).get('Retry-After') or '').strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    from email.utils import parsedate_to_datetime
    try:
        return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
    except (ValueError, TypeError):
        return 0.0


class OpenAIChatModel:
    """POST {base_url}/chat/completions; the same request is sent again after a transport error, a server error (5xx)
    or a throttled request (429, with the server's Retry-After), after a reply timeout only once. ``on_retry(text)``
    hears about every wait.

    Non-streaming by default (headless ``kcode run``/``chat``). ``stream=True`` (the TUI) asks for
    server-sent events and reports each delta to ``on_delta(kind, text)``; the assembled reply is
    the same ``Reply`` a non-streamed request gives. ``abort()`` (another thread) ends the request
    in flight; the call then raises ``KeyboardInterrupt`` like Ctrl-C in the terminal."""

    def __init__(self, cfg: Config, retries: int = 5, stream: bool = False,
                 on_delta: Optional[Callable[[str, str], None]] = None):
        self.cfg = cfg
        self.retries = retries
        self.stream = stream
        self.on_delta = on_delta
        self.on_retry: Optional[Callable[[str], None]] = None
        self._conn: Optional[socket.socket] = None
        self._active = False           # a complete() call is running (also while connecting or backing off)
        self._aborted = threading.Event()
        self._lock = threading.Lock()
        self._opener = urllib.request.build_opener(*_Tracked.handlers(self._track))
        self.named_tool_choice = True  # False after the endpoint refused a named tool_choice once
        self.tool_choice_refused = ''

    def _track(self, sock) -> None:
        with self._lock:
            self._conn = sock
            aborted = self._aborted.is_set()
        if aborted:  # abort() came while connecting: the request never gets going
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def abort(self) -> bool:
        """End the running ``complete()`` (True if one runs): the open request is cut, a retry
        back-off ends at once. Safe from any thread; without a running call nothing is kept."""
        with self._lock:
            if not self._active:
                return False
            self._aborted.set()
            sock = self._conn
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        return True

    def _check_abort(self) -> None:
        with self._lock:
            self._conn = None
        if self._aborted.is_set():
            raise KeyboardInterrupt

    def _back_off(self, delay: float) -> None:
        if self._aborted.wait(delay):
            raise KeyboardInterrupt

    def complete(self, messages: list[dict], tools: list[dict], *, strip_reasoning: bool = False,
                 max_tokens: Optional[int] = None, effort: Optional[str] = None,
                 tool_choice: Optional[str] = None) -> Reply:
        """``tool_choice``: the name of one tool the reply must call (named tool_choice, only the notes turn). An
        endpoint that refuses it or fails on it (an HTTP error) gets the same request once more with 'auto', and from
        then on only 'auto' – the way without it."""
        cfg = self.cfg
        problem = endpoint_problem(cfg)
        if problem:
            raise ModelError(problem)
        body = {'messages': wire_messages(messages, cfg.replay_reasoning and not strip_reasoning, cfg.reasoning_field),
                'tools': tools, **request_params(cfg, effort, max_tokens)}
        if tool_choice and self.named_tool_choice:
            body['tool_choice'] = {'type': 'function', 'function': {'name': tool_choice}}
            try:
                return self._request(body)
            except ContextLengthError:
                raise
            except ModelError as err:
                if err.status in (None, 401, 403, 429):  # not reached, not allowed or throttled: not the tool_choice
                    raise
                body['tool_choice'] = 'auto'
                reply = self._request(body)  # fails the same way when the error had another cause
                self.named_tool_choice = False  # this endpoint cannot: the way without it from now on
                self.tool_choice_refused = str(err)[:300]
                return reply
        return self._request(body)

    def _request(self, body: dict) -> Reply:
        cfg = self.cfg
        if self.stream:
            body['stream'] = True
            body['stream_options'] = {'include_usage': True}  # measured context usage, as without streaming
        data = json.dumps(body, ensure_ascii=False).encode('utf-8')
        headers = {'Content-Type': 'application/json', **{str(k): str(v) for k, v in (cfg.headers or {}).items()}}
        if cfg.api_key:
            headers['Authorization'] = f'Bearer {cfg.api_key}'
        from .backends import endpoint_url, tool_call_format
        url = endpoint_url(cfg)
        self._tool_call_format = tool_call_format(cfg)
        with self._lock:
            self._active = True
            self._aborted.clear()
        try:
            return self._send(url, data, headers)
        finally:
            with self._lock:
                self._active = False
                self._conn = None
                self._aborted.clear()

    def _send(self, url: str, data: bytes, headers: dict) -> Reply:
        cfg = self.cfg
        delay = 2.0
        server_error = ''
        timeouts = 0
        for attempt in range(self.retries + 1):
            self._check_abort()
            request = urllib.request.Request(url, data=data, headers=headers, method='POST')
            wait = 0.0
            try:
                try:
                    with self._opener.open(request, timeout=cfg.request_timeout_s) as resp:
                        if self.stream:
                            payload = _stream_payload(resp, self.on_delta)
                        else:
                            payload = _json_payload(resp.read())
                finally:
                    self._check_abort()
                _raise_served_error(payload)
                return reply_from_payload(payload, getattr(self, '_tool_call_format', 'auto'))
            except (urllib.error.HTTPError, ServedError) as err:
                if isinstance(err, ServedError):
                    status, text = err.status, redact(str(err))
                else:
                    status, text = err.code, redact(err.read().decode('utf-8', 'replace'))
                    wait = _retry_after(err.headers)
                problem = _status_error(cfg, url, status, text)  # raised here when sending again cannot help
                if attempt >= self.retries:
                    raise ModelError(problem, status) from None
                if wait > RETRY_AFTER_MAX_S:
                    raise ModelError(f'{problem} The server asks to wait {wait:.0f} s – continue later '
                                     '(session stays saved: kcode resume last)', status) from None
                if status >= 500:  # an engine crash (e.g. out of memory) answers 500
                    server_error = problem
                reason = f'HTTP {status}'
            except (urllib.error.URLError, http.client.HTTPException, ConnectionError, TimeoutError, OSError) as err:
                if isinstance(err, TimeoutError):  # connected, but no reply in time (urllib wraps a failed connect)
                    timeouts += 1
                    if timeouts > 1:  # the same request waits as long again: once more, not every attempt
                        raise ModelError(f'No reply from {url} within {cfg.request_timeout_s:g} s (request_timeout_s), '
                                         f'{timeouts} attempts (session stays saved: kcode resume last)') from None
                if attempt >= self.retries:
                    if server_error:  # the 500 was the server dying; its hint matters more than the refused retries
                        raise ModelError(f'{server_error} Unreachable afterwards: {err} '
                                         '(session stays saved: kcode resume last)') from None
                    raise ModelError(f'Endpoint {url} unreachable after {self.retries + 1} attempts: {err} '
                                     '(session stays saved: kcode resume last)') from None
                reason = str(getattr(err, 'reason', '') or err or type(err).__name__)
            wait = max(wait, delay)  # a restarting local server: 2+4+8+16+32 s
            delay *= 2
            if self.on_retry:
                self.on_retry(f'model server: {reason[:200]} – sending again in {wait:.0f} s '
                              f'({attempt + 1} of {self.retries})')
            self._back_off(wait)
        raise ModelError('unreachable')


def _json_payload(data: bytes):
    """The body of a non-streamed answer. No JSON (a proxy's error page, a body cut in transport) counts as a transport
    error."""
    try:
        return json.loads(data.decode('utf-8', 'replace'))
    except ValueError:
        text = ' '.join(data[:300].decode('utf-8', 'replace').split())
        raise ConnectionError(f'the reply is no JSON: {text or "(empty)"}') from None


def _status_error(cfg: Config, url: str, status: int, text: str) -> str:
    """The message for an HTTP error that may pass (5xx, throttled); every other status raises at once."""
    if status in _LENGTH_STATUS and any(h in text.lower() for h in _LENGTH_HINTS):
        raise ContextLengthError(text[:500], status)
    if status >= 500:
        return _server_error(cfg, url, status, text)
    message = f'HTTP {status} from {url}: {text[:500]}'
    if status not in _TRANSIENT_STATUS:
        raise ModelError(message, status)
    return message


def _server_error(cfg: Config, url: str, code: int, text: str) -> str:
    from .backends import manifest_for
    from .models import server_error_hint
    hint = server_error_hint(cfg)
    from_hint = manifest_for(cfg).log_hint
    what = from_hint or ('check the server log' if _local(url) else 'check the provider status/log')
    return f'Model server error {code} – {what}' + (f'; {hint}' if hint else '') + f'. Reply from {url}: {text[:500]}'


class ScriptedModel:
    """Test model: a callable ``(messages, tools, call_index) -> Reply`` or a list of Replies.

    Every request is recorded (``self.requests``) with the messages as sent, so tests can check
    what the model saw (notes turn, boundary, offloaded stubs, replayed reasoning).
    """

    def __init__(self, script: Callable[[list[dict], list[dict], int], Reply] | list[Reply],
                 fail_with: Optional[Callable[[list[dict], bool], Optional[Exception]]] = None):
        self.script = script
        self.fail_with = fail_with
        self.requests: list[dict] = []

    def complete(self, messages, tools, *, strip_reasoning: bool = False, max_tokens=None, effort=None,
                 tool_choice=None) -> Reply:
        sent = wire_messages(messages, not strip_reasoning)
        self.requests.append({'messages': sent, 'strip_reasoning': strip_reasoning, 'max_tokens': max_tokens,
                              'effort': effort, 'tool_choice': tool_choice})
        if self.fail_with:
            error = self.fail_with(sent, strip_reasoning)
            if error:
                raise error
        index = len(self.requests) - 1
        if callable(self.script):
            return self.script(sent, tools, index)
        if index >= len(self.script):
            return Reply(content='(script ended)')
        return self.script[index]
