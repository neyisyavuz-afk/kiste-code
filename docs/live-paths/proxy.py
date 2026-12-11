#!/usr/bin/env python3
"""Pass-through proxy in front of an OpenAI-compatible endpoint for the kcode path smokes.

Logs per chat request: tool_choice, max_tokens, whether replayed assistant messages carry reasoning.
--refuse-notes-once: the first request with a named tool_choice (the notes turn) gets the HTTP 400
context-length answer a vLLM-style server gives; everything else is forwarded unchanged.
Usage: proxy.py UPSTREAM_URL PORT LOGFILE [--refuse-notes-once]
"""
import json, sys, urllib.request, urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UP, PORT, LOG = sys.argv[1].rstrip('/'), int(sys.argv[2]), sys.argv[3]
REFUSE = '--refuse-notes-once' in sys.argv
state = {'refused': False}


def log(entry):
    with open(LOG, 'a') as f:
        f.write(json.dumps(entry) + '\n')


class H(BaseHTTPRequestHandler):
    def _forward(self, body=None):
        req = urllib.request.Request(UP + self.path[len('/v1'):] if self.path.startswith('/v1') else UP + self.path,
                                     data=body, method=self.command,
                                     headers={k: v for k, v in self.headers.items() if k.lower() in ('content-type', 'authorization', 'accept')})
        try:
            with urllib.request.urlopen(req, timeout=3600) as r:
                status, data, ctype = r.status, r.read(), r.headers.get('Content-Type', 'application/json')
        except urllib.error.HTTPError as e:
            status, data, ctype = e.code, e.read(), e.headers.get('Content-Type', 'application/json')
        self._send(status, data, ctype)
        return status, data

    def _send(self, status, data, ctype='application/json'):
        self.send_response(status)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._forward()

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
        try:
            req = json.loads(body)
        except ValueError:
            req = {}
        msgs = req.get('messages') or []
        tc = req.get('tool_choice')
        named = isinstance(tc, dict)
        entry = {'path': self.path, 'tool_choice': tc, 'max_tokens': req.get('max_tokens'), 'messages': len(msgs),
                 'replayed_reasoning': sum(1 for m in msgs if m.get('role') == 'assistant'
                                           and (m.get('reasoning_content') or m.get('reasoning')))}
        if REFUSE and named and not state['refused']:
            state['refused'] = True
            entry['injected'] = 'HTTP 400 context length'
            log(entry)
            msg = ("This model's maximum context length is 262144 tokens. However, you requested more tokens "
                   "(injected by the smoke proxy). Please reduce the length of the messages or completion.")
            self._send(400, json.dumps({'error': {'message': msg, 'type': 'BadRequestError', 'code': 400}}).encode())
            return
        status, data = self._forward(body)
        try:
            ch = json.loads(data)['choices'][0]
            entry.update(status=status, finish_reason=ch.get('finish_reason'),
                         tool_calls=[c['function']['name'] for c in (ch['message'].get('tool_calls') or [])],
                         completion_tokens=json.loads(data).get('usage', {}).get('completion_tokens'))
        except Exception:
            entry['status'] = status
        log(entry)

    def log_message(self, *a):
        pass


ThreadingHTTPServer(('127.0.0.1', PORT), H).serve_forever()
