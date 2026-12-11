"""Secret redaction for text that comes from outside (web pages, browser snapshots/console).

Pattern selection taken over from Hermes-Agent ``agent/redact.py`` (MIT, © 2025 Nous Research),
reduced to the token families with an unambiguous prefix plus private keys, auth headers, JWTs
and ``*_KEY=``/``*_TOKEN=`` assignments. A redacted value keeps its first 4 characters so the
model can still tell which key was meant.
"""
from __future__ import annotations

import re

_PREFIX = [
    r'sk-[A-Za-z0-9_-](?:\.?[A-Za-z0-9_-]){9,}', r'ghp_[A-Za-z0-9]{10,}', r'github_pat_[A-Za-z0-9_]{10,}',
    r'gh[ousr]_[A-Za-z0-9]{10,}', r'xox[baprs]-[A-Za-z0-9-]{10,}', r'xapp-\d+-[A-Za-z0-9-]{10,}',
    r'AIza[A-Za-z0-9_-]{30,}', r'AKIA[A-Z0-9]{16}', r'sk_(?:live|test)_[A-Za-z0-9]{10,}', r'rk_live_[A-Za-z0-9]{10,}',
    r'SG\.[A-Za-z0-9_-]{10,}', r'hf_[A-Za-z0-9]{10,}', r'npm_[A-Za-z0-9]{10,}', r'pypi-[A-Za-z0-9_-]{10,}',
    r'glpat-[A-Za-z0-9_\-]{10,}', r'tvly-[A-Za-z0-9]{10,}', r'xai-[A-Za-z0-9]{30,}', r'gsk_[A-Za-z0-9]{10,}',
    r'pplx-[A-Za-z0-9]{10,}', r'dop_v1_[A-Za-z0-9]{10,}',
]
_PREFIX_RE = re.compile(r'(?<![A-Za-z0-9_-])(' + '|'.join(_PREFIX) + r')(?![A-Za-z0-9_-])')
_PRIVATE_KEY_RE = re.compile(r'-----BEGIN[A-Z ]*PRIVATE KEY-----[\s\S]*?-----END[A-Z ]*PRIVATE KEY-----')
_AUTH_HEADER_RE = re.compile(r"((?:Proxy-)?Authorization:\s*)([A-Za-z][\w.+-]*\s+)?([^\s\"']+)", re.I)
_BEARER_RE = re.compile(r'\b(Bearer\s+)([A-Za-z0-9._~+/-]{20,}=*)', re.I)
_JWT_RE = re.compile(r'eyJ[A-Za-z0-9_-]{10,}(?:\.[A-Za-z0-9_=-]{4,}){1,2}')
_ENV_RE = re.compile(r"\b([A-Z0-9_]{0,50}(?:API_?KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL)[A-Z0-9_]{0,50})"
                     r"(\s*[=:]\s*)(['\"]?)([^\s'\"]{6,})\3")


def _mask(value: str) -> str:
    return value[:4] + '…[redacted]'


def redact(text: str) -> str:
    if not text:
        return text
    text = _PRIVATE_KEY_RE.sub('[privater Schlüssel redacted]', text)
    text = _PREFIX_RE.sub(lambda m: _mask(m.group(1)), text)
    text = _AUTH_HEADER_RE.sub(lambda m: m.group(1) + (m.group(2) or '') + _mask(m.group(3)), text)
    text = _BEARER_RE.sub(lambda m: m.group(1) + _mask(m.group(2)), text)
    text = _JWT_RE.sub(lambda m: _mask(m.group(0)), text)
    text = _ENV_RE.sub(lambda m: m.group(1) + m.group(2) + m.group(3) + _mask(m.group(4)) + m.group(3), text)
    return text
