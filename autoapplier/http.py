"""Small polite HTTP helper: shared session, retries, rate limiting."""
from __future__ import annotations

import logging
import random
import time

import requests

log = logging.getLogger(__name__)

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
)


class Http:
    def __init__(self, delay: float = 0.5, timeout: float = 30, retries: int = 3):
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
        self.delay = delay
        self.timeout = timeout
        self.retries = retries
        self._last = 0.0

    def _wait(self):
        gap = time.monotonic() - self._last
        if gap < self.delay:
            time.sleep(self.delay - gap + random.uniform(0, self.delay / 2))
        self._last = time.monotonic()

    def request(self, method: str, url: str, **kw) -> requests.Response:
        kw.setdefault("timeout", self.timeout)
        last_exc = None
        for attempt in range(self.retries):
            self._wait()
            try:
                r = self.s.request(method, url, **kw)
                if r.status_code in (429, 500, 502, 503, 504):
                    try:
                        wait = max(float(r.headers.get("Retry-After", 0)), 2 ** (attempt + 1))
                    except ValueError:
                        wait = 2 ** (attempt + 1)
                    log.warning("%s %s -> %s, retrying in %.0fs", method, url, r.status_code, wait)
                    time.sleep(min(wait, 60))
                    continue
                r.raise_for_status()
                return r
            except requests.RequestException as e:
                last_exc = e
                if getattr(e, "response", None) is not None and e.response.status_code < 500 \
                        and e.response.status_code != 429:
                    raise
                time.sleep(2 ** (attempt + 1))
        raise last_exc or RuntimeError(f"Failed: {method} {url}")

    def get_json(self, url: str, **kw):
        return self.request("GET", url, **kw).json()

    def post_json(self, url: str, payload: dict, **kw):
        return self.request("POST", url, json=payload, **kw).json()

    def get_text(self, url: str, **kw) -> str:
        r = self.request("GET", url, **kw)
        if "charset" not in r.headers.get("content-type", "").lower():
            try:
                return r.content.decode("utf-8")
            except UnicodeDecodeError:
                pass
        return r.text
