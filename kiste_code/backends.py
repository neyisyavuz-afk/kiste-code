"""Backend manifests: endpoint paths, tool-call format and reasoning place per server kind;
resolved from the explicit backend, the profile's provider or a model-name pattern."""
from __future__ import annotations
from dataclasses import dataclass
@dataclass(frozen=True)
class BackendManifest:
    name: str
    provider: str
    endpoint: str = '/chat/completions'
    models_endpoint: str = '/models'
    tool_call_format: str = 'auto'  # auto | openai
    reasoning_via: str = 'none'     # chat_template_kwargs | reasoning_effort | reasoning | none
    match_models: tuple = ()
    log_hint: str = ''
MANIFESTS = {
    'openai-compatible': BackendManifest('openai-compatible', 'openai'),
    'vllm': BackendManifest('vllm', 'vllm', reasoning_via='chat_template_kwargs', match_models=('qwen',),
                            log_hint='check the vLLM log (e.g. CUDA out of memory)'),
}
DEFAULT = 'openai-compatible'
TOOL_CALL_FORMATS = ('auto', 'openai')
def manifest_for_values(backend: str = '', provider: str = '', model: str = '') -> BackendManifest:
    """Resolve a manifest from the explicit backend, else provider, else model-name pattern, else default."""
    name = (backend or '').strip().lower()
    if name:
        if name not in MANIFESTS:
            raise ValueError(f'backend {backend!r} unknown; allowed: {", ".join(MANIFESTS)}')
        return MANIFESTS[name]
    prov = (provider or '').strip().lower()
    if prov:
        for manifest in MANIFESTS.values():
            if prov in (manifest.name.lower(), manifest.provider.lower()):
                return manifest
        return MANIFESTS[DEFAULT]
    low_model = (model or '').lower()
    for manifest in MANIFESTS.values():
        if any(pattern in low_model for pattern in manifest.match_models):
            return manifest
    return MANIFESTS[DEFAULT]
def manifest_for(cfg) -> BackendManifest:
    return manifest_for_values(getattr(cfg, 'backend', '') or '', getattr(cfg, 'provider', '') or '',
                               getattr(cfg, 'model', '') or '')
def reasoning_via(cfg) -> str:
    return getattr(cfg, 'reasoning_effort_via', '') or manifest_for(cfg).reasoning_via
def tool_call_format(cfg) -> str:
    return getattr(cfg, 'tool_call_format', '') or manifest_for(cfg).tool_call_format
def endpoint_url(cfg) -> str:
    return cfg.base_url.rstrip('/') + manifest_for(cfg).endpoint
def models_endpoint(base_url: str, manifest: BackendManifest) -> str:
    return base_url.rstrip('/') + manifest.models_endpoint
