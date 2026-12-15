"""bundle.py GitHub reads: token auth, anonymous fallback, and error propagation.

The 2026-12-05 and 2026-12-14 cycles crashed at bundle_build with an anonymous 429 on /commits/master
(shared Azure egress IP exhausted the 60/h unauthenticated quota)."""
from __future__ import annotations

import os
import sys

import pytest
import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import learning.bundle as bundle  # noqa: E402


class _Resp:
    def __init__(self, status: int, payload=None, text: str = ""):
        self.status_code, self._payload, self.text = status, payload, text

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Client Error")


class _Session:
    def __init__(self, *responses):
        self.responses, self.calls = list(responses), []

    def get(self, url, headers=None, timeout=None):
        self.calls.append({"url": url, "headers": dict(headers or {})})
        return self.responses.pop(0)


def test_token_sent_when_configured(monkeypatch):
    monkeypatch.setenv("GITHUB_READ_TOKEN", "tok123")
    s = _Session(_Resp(200, {"sha": "abc"}))
    assert bundle.fetch_master_sha(s) == "abc"
    assert s.calls[0]["headers"]["Authorization"] == "Bearer tok123"
    assert s.calls[0]["headers"]["Accept"] == "application/vnd.github+json"


def test_no_token_is_anonymous(monkeypatch):
    monkeypatch.delenv("GITHUB_READ_TOKEN", raising=False)
    s = _Session(_Resp(200, {"sha": "abc"}))
    assert bundle.fetch_master_sha(s) == "abc"
    assert "Authorization" not in s.calls[0]["headers"]


def test_unresolved_kv_reference_is_treated_as_no_token(monkeypatch):
    monkeypatch.setenv("GITHUB_READ_TOKEN", "@Microsoft.KeyVault(SecretUri=https://x/secrets/y/)")
    s = _Session(_Resp(200, {"sha": "abc"}))
    bundle.fetch_master_sha(s)
    assert len(s.calls) == 1 and "Authorization" not in s.calls[0]["headers"]


def test_401_falls_back_to_anonymous_once(monkeypatch):
    monkeypatch.setenv("GITHUB_READ_TOKEN", "expired")
    s = _Session(_Resp(401), _Resp(200, {"sha": "abc"}))
    assert bundle.fetch_master_sha(s) == "abc"
    assert len(s.calls) == 2 and "Authorization" not in s.calls[1]["headers"]


def test_429_with_token_raises_without_anonymous_retry(monkeypatch):
    monkeypatch.setenv("GITHUB_READ_TOKEN", "tok")
    s = _Session(_Resp(429))
    with pytest.raises(requests.HTTPError):
        bundle.fetch_master_sha(s)
    assert len(s.calls) == 1


def test_raw_reads_use_token(monkeypatch):
    monkeypatch.setenv("GITHUB_READ_TOKEN", "tok")
    s = _Session(*[_Resp(200, text=f"f{i}") for i in range(len(bundle.LIVE_CONFIG_FILES))])
    out = bundle.fetch_live_config(s)
    assert list(out) == list(bundle.LIVE_CONFIG_FILES)
    assert all(c["headers"]["Authorization"] == "Bearer tok" for c in s.calls)
