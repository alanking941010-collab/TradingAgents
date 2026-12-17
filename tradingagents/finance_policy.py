"""One machine-local model policy. No credentials, URLs or executable settings in JSON."""

import json
import os
import re
from pathlib import Path

ROOT = Path(
    "E:/curious_twinkle/tools/finance_labs"
    if os.name == "nt"
    else "/mnt/e/curious_twinkle/tools/finance_labs"
)
POLICY = ROOT / "model_policy.json"
PROVIDERS = {
    "deepseek": ("https://api.deepseek.com/v1/chat/completions", "DEEPSEEK_API_KEY"),
    "kimi-coding": ("https://api.kimi.com/coding/v1/chat/completions", "KIMI_API_KEY"),
}


def read_policy(path=POLICY):
    def unique(items):
        if len(dict(items)) != len(items):
            raise ValueError("Duplicate setting")
        return dict(items)

    value = json.loads(Path(path).read_text(encoding="utf-8-sig"), object_pairs_hook=unique)
    if set(value) != {"primary", "fallback", "timeout_seconds"}:
        raise ValueError("Invalid model policy fields")
    if type(value["timeout_seconds"]) is not int or not 2 <= value["timeout_seconds"] <= 100:
        raise ValueError("Invalid timeout")
    chain = []
    for role in ["primary", "fallback"]:
        name = value[role]
        if name is None and role == "fallback":
            continue
        if not isinstance(name, str) or not re.fullmatch(r"[a-z-]+/[a-zA-Z0-9._-]{1,96}", name):
            raise ValueError("Use provider/model in " + role)
        provider, model = name.split("/")
        if provider not in PROVIDERS or (provider, model) in chain:
            raise ValueError("Unsupported or duplicate provider/model")
        chain.append((provider, model))
    return tuple(chain), value["timeout_seconds"]


def defaults():
    chain, _ = read_policy()
    model = chain[0][1]
    return dict(llm_provider="finance", deep_think_llm=model, quick_think_llm=model, backend_url=None)
