"""Minimal Anthropic Messages API client (plain requests, no SDK needed)."""
from __future__ import annotations

import json
import os
import re
import time

import requests

API = "https://api.anthropic.com/v1/messages"


def endpoint(base_url: str | None = None, foundry_resource: str | None = None) -> str:
    """Anthropic API by default; Microsoft Foundry (Azure) when a resource or base URL is given."""
    base_url = base_url or os.environ.get("ANTHROPIC_FOUNDRY_BASE_URL") or os.environ.get("ANTHROPIC_BASE_URL")
    foundry_resource = foundry_resource or os.environ.get("ANTHROPIC_FOUNDRY_RESOURCE")
    if not base_url and foundry_resource:
        base_url = f"https://{foundry_resource}.services.ai.azure.com/anthropic"
    if not base_url:
        return API
    base_url = base_url.rstrip("/")
    if base_url.endswith("/v1/messages"):
        return base_url
    if base_url.endswith("/v1"):
        return base_url + "/messages"
    return base_url + "/v1/messages"


class LLM:
    def __init__(self, model: str, api_key: str | None = None, max_tokens: int = 1500,
                 base_url: str | None = None, foundry_resource: str | None = None):
        self.url = endpoint(base_url, foundry_resource)
        azure = self.url != API
        self.key = api_key or (os.environ.get("ANTHROPIC_FOUNDRY_API_KEY") if azure else None) \
            or os.environ.get("ANTHROPIC_API_KEY")
        if not self.key:
            raise RuntimeError(
                "Set ANTHROPIC_FOUNDRY_API_KEY (Azure Foundry key)" if azure else
                "Set ANTHROPIC_API_KEY (env var or llm.api_key in config).")
        self.model = model
        self.max_tokens = max_tokens
        self.usage = {"input": 0, "output": 0, "cache_read": 0}

    def complete(self, system_blocks: list[dict], user: str, max_tokens: int | None = None,
                 temperature: float | None = None) -> str:
        body = {
            "model": self.model,
            "max_tokens": max_tokens or self.max_tokens,
            "system": system_blocks,
            "messages": [{"role": "user", "content": user}],
        }
        if temperature is not None:
            body["temperature"] = temperature
        headers = {"x-api-key": self.key, "anthropic-version": "2023-06-01",
                   "content-type": "application/json"}
        for attempt in range(8):
            r = requests.post(self.url, headers=headers, json=body, timeout=120)
            if r.status_code >= 400 and out_of_credit(r.status_code, getattr(r, "text", "")):
                raise_for(r.status_code, self.url, r.text)
            if r.status_code in (429, 500, 502, 503, 529):
                time.sleep(min(60.0, float(r.headers.get("retry-after", 2 ** (attempt + 1)))))
                continue
            if r.status_code >= 400:
                raise_for(r.status_code, self.url, r.text)
            data = r.json()
            u = data.get("usage", {})
            self.usage["input"] += u.get("input_tokens", 0)
            self.usage["output"] += u.get("output_tokens", 0)
            self.usage["cache_read"] += u.get("cache_read_input_tokens", 0)
            return "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        raise RuntimeError("Anthropic API kept failing (rate limited / overloaded).")


HF_ROUTER = "https://router.huggingface.co/v1/chat/completions"


class FatalLLMError(RuntimeError):
    """Account/model problem: every further request would fail the same way."""


class OutOfCredit(FatalLLMError):
    """The account's credit or quota is used up: resume later, or switch to the fallback provider."""


# How providers say "no credit left": Hugging Face 402, Anthropic 400 "credit balance is too low",
# OpenAI-style 429 "insufficient_quota", Azure "quota"...
CREDIT_WORDS = ("credit balance", "insufficient_quota", "insufficient quota", "exceeded your monthly",
                "included credits", "out of credits", "no credits", "billing", "quota exceeded",
                "exceeded your current quota", "payment required", "pre-paid credits", "prepaid credits")


def out_of_credit(status: int, text: str) -> bool:
    t = (text or "").lower()
    return status == 402 or (status in (400, 403, 429) and any(w in t for w in CREDIT_WORDS))


FATAL_HINTS = {
    401: "the API key/token is missing or not valid",
    402: "the account has no credits left (buy credits, or switch provider in config.yaml)",
    403: "the key/token lacks permission (Hugging Face: enable 'Make calls to Inference Providers')",
    404: "the model name was not found (check score_model / letter_model in config.yaml)",
}


def raise_for(status: int, url: str, text: str):
    msg = f"{status} at {url}: {text[:300]}"
    if out_of_credit(status, text):
        raise OutOfCredit(f"Stopped: {FATAL_HINTS[402]}. ({msg})")
    if status in FATAL_HINTS:
        raise FatalLLMError(f"Stopped: {FATAL_HINTS[status]}. ({msg})")
    raise RuntimeError(f"Model API {msg}")


class OpenAICompatLLM:
    """Any OpenAI-style chat-completions API: Hugging Face Inference Providers (default),
    Ollama / LM Studio on your own PC, etc. Same .complete() interface as LLM."""

    def __init__(self, model: str, api_key: str | None = None, base_url: str | None = None,
                 max_tokens: int = 1500, key_env: str = "HF_TOKEN"):
        if base_url:
            b = base_url.rstrip("/")
            self.url = b if b.endswith("/chat/completions") else b + "/chat/completions"
        else:
            self.url = HF_ROUTER
        self.key = api_key or os.environ.get(key_env) or os.environ.get("HUGGINGFACE_HUB_TOKEN")
        local = "localhost" in self.url or "127.0.0.1" in self.url
        if not self.key and not local:
            raise RuntimeError(f"Set {key_env} (your Hugging Face access token, starts with hf_).")
        self.model = model
        self.max_tokens = max_tokens
        self.usage = {"input": 0, "output": 0, "cache_read": 0}

    def complete(self, system_blocks: list[dict], user: str, max_tokens: int | None = None,
                 temperature: float | None = None) -> str:
        system = "\n\n".join(b.get("text", "") for b in system_blocks)
        # Reasoning models spend part of max_tokens on hidden reasoning; leave room for the answer.
        body = {"model": self.model, "max_tokens": max(4000, max_tokens or self.max_tokens),
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": user}]}
        if "gpt-oss" in self.model:
            body["reasoning_effort"] = "low"  # enough for screening; faster and cheaper
        if temperature is not None:
            body["temperature"] = temperature
        headers = {"content-type": "application/json"}
        if self.key:
            headers["authorization"] = f"Bearer {self.key}"
        for attempt in range(8):
            r = requests.post(self.url, headers=headers, json=body, timeout=180)
            if r.status_code >= 400 and out_of_credit(r.status_code, getattr(r, "text", "")):
                raise_for(r.status_code, self.url, r.text)
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(min(60.0, float(r.headers.get("retry-after", 2 ** (attempt + 1)))))
                continue
            if r.status_code >= 400:
                raise_for(r.status_code, self.url, r.text)
            data = r.json()
            u = data.get("usage") or {}
            self.usage["input"] += u.get("prompt_tokens", 0) or 0
            self.usage["output"] += u.get("completion_tokens", 0) or 0
            msg = ((data.get("choices") or [{}])[0].get("message") or {})
            return strip_thinking(msg.get("content") or "")
        raise RuntimeError("Model API kept failing (rate limited / overloaded).")


class FallbackLLM:
    """Use `first` until it runs out of credit, then `make_second()` for the rest of the run."""

    def __init__(self, first, make_second, label: str):
        import threading
        self.cur, self.make_second, self.label = first, make_second, label
        self.switched = False
        self.lock = threading.Lock()
        self.used = [first]

    @property
    def model(self):
        return self.cur.model

    @property
    def usage(self):
        out = {"input": 0, "output": 0, "cache_read": 0}
        for l in self.used:
            for k in out:
                out[k] += l.usage.get(k, 0)
        return out

    def complete(self, *a, **k):
        cur = self.cur
        try:
            return cur.complete(*a, **k)
        except OutOfCredit as e:
            with self.lock:
                if self.switched:
                    if self.cur is cur:
                        raise
                else:
                    try:
                        second = self.make_second()
                    except Exception as e2:  # no key for the fallback either
                        raise OutOfCredit(f"{e} The fallback provider could not start: {e2}") from e
                    print(f"\n  {cur.model}: out of credit. Continuing with the fallback, {self.label}.")
                    self.cur, self.switched = second, True
                    self.used.append(second)
            return self.cur.complete(*a, **k)


def strip_thinking(text: str) -> str:
    """Open reasoning models (Qwen3, DeepSeek-R1...) may prepend <think>...</think>."""
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()


def cached(text: str) -> dict:
    """System block marked for prompt caching (CV is re-sent for every job)."""
    return {"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}


def parse_json(text: str) -> dict:
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            raise
        return json.loads(m.group(0))
