"""A fake OpenAI-compatible server that behaves like vLLM serving a Qwen reasoning model.

No real model: a script returns the *raw text* the model would generate (``<think>`` reasoning,
``<tool_call><function=…><parameter=…>`` blocks in the qwen3_coder format, or anything broken).
The server then does what vLLM does with it, so the client sees realistic payloads:

* request validation like vLLM: assistant ``tool_calls[].function.arguments`` must be a JSON
  object string (vLLM ``json.loads`` it for the chat template -> HTTP 400 otherwise), and
  prompt tokens + ``max_tokens`` must fit ``max_model_len`` (HTTP 400 with vLLM's message);
* generation limit: a reply longer than ``max_tokens`` is cut and gets ``finish_reason=length``;
* reasoning parser (``qwen3``): text up to ``</think>`` goes to ``reasoning_content``;
* tool-call parser (``qwen3_coder``): ``<tool_call>`` blocks become structured ``tool_calls``,
  including the parser's tolerance for an unclosed last block (a reply cut mid tool call yields a
  call with a truncated last parameter – exactly the dangerous case); parameter values are
  converted by the tool schema type like vLLM does.

Token counts are estimated at ``chars_per_token`` characters per token.
"""
from __future__ import annotations

import ast
import json
import re
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer as HTTPServer
from typing import Callable, Optional

_TOOL_CALL = re.compile(r'<tool_call>(.*?)</tool_call>|<tool_call>(.*?)$', re.S)
_FUNCTION = re.compile(r'<function=(.*?)</function>|<function=(.*)$', re.S)
_PARAM = re.compile(r'<parameter=(.*?)(?:</parameter>|(?=<parameter=)|(?=</function>)|$)', re.S)


class Raw:
    """What the script returns: the raw generated text (plus optional overrides)."""

    def __init__(self, text: str, finish_reason: Optional[str] = None, tool_parser: bool = True,
                 reasoning_parser: bool = True):
        self.text = text
        self.finish_reason = finish_reason
        self.tool_parser = tool_parser
        self.reasoning_parser = reasoning_parser


def xml_call(name: str, **params) -> str:
    """One tool call in the qwen3_coder format, as the model writes it."""
    body = ''.join(f'<parameter={k}>\n{v if isinstance(v, str) else json.dumps(v)}\n</parameter>\n'
                   for k, v in params.items())
    return f'<tool_call>\n<function={name}>\n{body}</function>\n</tool_call>'


def _convert(value: str, spec: dict):
    kind = spec.get('type')
    if kind == 'string' or isinstance(kind, list) or kind is None:
        return value
    if kind == 'integer':
        try:
            return int(value)
        except ValueError:
            return value
    if kind == 'boolean':
        return value.strip().lower() == 'true'
    try:
        return json.loads(value)
    except ValueError:
        try:
            return ast.literal_eval(value)
        except (ValueError, SyntaxError):
            return value


def parse_qwen3_coder(text: str, tools: list) -> tuple[str, list]:
    """vLLM qwen3_coder parser (non-streaming), reduced: (content before the first call, calls)."""
    if '<tool_call>' not in text:
        return text, []
    schemas = {t['function']['name']: t['function'].get('parameters', {}).get('properties', {}) for t in tools}
    calls = []
    for complete, open_tail in _TOOL_CALL.findall(text):
        block = complete or open_tail
        fm = _FUNCTION.search(block)
        if not fm:
            continue
        inner = fm.group(1) or fm.group(2)
        name, _, rest = inner.partition('>')
        name = name.strip()
        props = schemas.get(name, {})
        args = {}
        for param in _PARAM.findall(rest):
            key, _, value = param.partition('>')
            value = value[1:] if value.startswith('\n') else value
            value = value[:-1] if value.endswith('\n') else value
            args[key.strip()] = _convert(value, props.get(key.strip(), {}))
        calls.append({'id': 'chatcmpl-tool-' + uuid.uuid4().hex[:16], 'type': 'function',
                      'function': {'name': name, 'arguments': json.dumps(args, ensure_ascii=False)}})
    content = text[:text.find('<tool_call>')].strip()
    return content, calls


class FakeQwen:
    def __init__(self, script: Callable[[dict, int], object], window: int = 150000, chars_per_token: float = 3.5,
                 reasoning_key: str = 'reasoning_content', models: Optional[list] = None, delay: float = 0.0):
        self.script = script
        # GET /v1/models: like vLLM (id, root = checkpoint path, max_model_len); None = the served name only
        self.models = models
        self.delay = delay  # seconds between streamed chunks (interrupt tests)
        self.model_requests = 0
        self.reasoning_key = reasoning_key  # newer vLLM versions answer with "reasoning"
        self.window = window
        self.cpt = chars_per_token
        self.requests: list[dict] = []
        self.errors: list[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                outer.model_requests += 1
                outer.headers_seen = dict(self.headers)
                if not self.path.rstrip('/').endswith('/models'):
                    self.send_error(404)
                    return
                entries = outer.models if outer.models is not None else [
                    {'id': 'qwen3.8-27b', 'object': 'model', 'root': 'qwen3.8-27b', 'max_model_len': outer.window}]
                data = json.dumps({'object': 'list', 'data': entries}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                status, answer = outer.handle(body)
                if body.get('stream') and status == 200:
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/event-stream')
                    self.end_headers()
                    try:
                        for chunk in outer.chunks(answer, body):
                            self.wfile.write(b'data: ' + json.dumps(chunk).encode() + b'\n\n')
                            self.wfile.flush()
                            if outer.delay:
                                import time
                                time.sleep(outer.delay)
                        self.wfile.write(b'data: [DONE]\n\n')
                    except (BrokenPipeError, ConnectionResetError):
                        outer.aborted += 1
                    return
                data = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.httpd = HTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.httpd.server_port}/v1'
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    aborted = 0
    headers_seen: dict = {}

    def chunks(self, answer: dict, body: dict, size: int = 7):
        """A non-streamed answer as vLLM's SSE deltas (reasoning, content, tool-call pieces, usage)."""
        msg = answer['choices'][0]['message']
        base = {'id': answer['id'], 'object': 'chat.completion.chunk', 'model': answer['model']}
        yield {**base, 'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': ''}}]}
        for key in ('reasoning_content', 'reasoning', 'content'):
            text = msg.get(key) or ''
            for i in range(0, len(text), size):
                yield {**base, 'choices': [{'index': 0, 'delta': {key: text[i:i + size]}}]}
        for index, call in enumerate(msg.get('tool_calls') or []):
            yield {**base, 'choices': [{'index': 0, 'delta': {'tool_calls': [
                {'index': index, 'id': call['id'], 'type': 'function',
                 'function': {'name': call['function']['name'], 'arguments': ''}}]}}]}
            args = call['function']['arguments']
            for i in range(0, len(args), size):
                yield {**base, 'choices': [{'index': 0, 'delta': {'tool_calls': [
                    {'index': index, 'function': {'arguments': args[i:i + size]}}]}}]}
        yield {**base, 'choices': [{'index': 0, 'delta': {}, 'finish_reason': answer['choices'][0]['finish_reason']}]}
        if (body.get('stream_options') or {}).get('include_usage'):
            yield {**base, 'choices': [], 'usage': answer['usage']}

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def tokens(self, text: str) -> int:
        return int(len(text) / self.cpt) + 1

    def _error(self, text: str) -> tuple[int, dict]:
        self.errors.append(text)
        return 400, {'object': 'error', 'message': text, 'type': 'BadRequestError', 'param': None, 'code': 400}

    def handle(self, body: dict) -> tuple[int, dict]:
        self.requests.append(body)
        index = len(self.requests) - 1
        for msg in body.get('messages', []):
            for call in msg.get('tool_calls') or []:
                raw = call['function'].get('arguments')
                if raw:
                    try:  # vLLM _postprocess_messages: json.loads (strict) for the chat template
                        parsed = json.loads(raw)
                    except ValueError as err:
                        return self._error(f'{err} None')
                    if not isinstance(parsed, dict):
                        return self._error("Can only get item pairs from a mapping.")
        prompt = self.tokens(json.dumps(body.get('messages', []), ensure_ascii=False)
                             + json.dumps(body.get('tools', []), ensure_ascii=False))
        max_tokens = int(body.get('max_tokens') or 0)
        if prompt + max_tokens > self.window:
            return self._error(f"This model's maximum context length is {self.window} tokens. However, you "
                               f"requested {max_tokens} output tokens and your prompt contains at least "
                               f"{prompt} input tokens, for a total of at least {prompt + max_tokens} tokens. "
                               'Please reduce the length of the input prompt or the number of requested output tokens.')
        out = self.script(body, index)
        if isinstance(out, tuple):  # (status, payload) passthrough
            return out
        raw = out if isinstance(out, Raw) else Raw(str(out))
        text = raw.text
        finish = raw.finish_reason or 'stop'
        limit_chars = int(max_tokens * self.cpt) if max_tokens else None
        if limit_chars is not None and len(text) > limit_chars:
            text, finish = text[:limit_chars], 'length'
        reasoning = None
        if raw.reasoning_parser and '</think>' in text:
            head, _, text = text.partition('</think>')
            reasoning = head.replace('<think>', '').strip('\n')
            text = text.lstrip('\n')
        elif raw.reasoning_parser and finish == 'length' and '<tool_call>' not in text:
            reasoning, text = text.replace('<think>', ''), ''  # cut inside the reasoning
        calls = []
        if raw.tool_parser:
            text, calls = parse_qwen3_coder(text, body.get('tools', []))
            if calls and finish == 'stop':
                finish = 'tool_calls'
        message = {'role': 'assistant', 'content': text or None, 'tool_calls': calls}
        if reasoning is not None:
            message[self.reasoning_key] = reasoning
        completion = self.tokens((reasoning or '') + raw.text[:len(raw.text)])
        return 200, {'id': f'chatcmpl-{index}', 'object': 'chat.completion', 'model': body.get('model'),
                     'choices': [{'index': 0, 'message': message, 'finish_reason': finish}],
                     'usage': {'prompt_tokens': prompt, 'completion_tokens': min(completion, max_tokens or completion),
                               'total_tokens': prompt + completion}}
