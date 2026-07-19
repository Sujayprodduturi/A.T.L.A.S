"""ATLAS v5 — News article fetcher + extractor.

Fetches a URL and extracts the article's title + body text. Uses the stdlib
`html.parser` — no extra deps. Good enough for tech blogs, news sites, and
most content-driven pages. Fails gracefully on paywalls / JS-only sites so
ATLAS can say so honestly instead of inventing content.
"""

import logging
import re
from html.parser import HTMLParser
from html import unescape
from typing import Optional

import httpx

logger = logging.getLogger("atlas.article")

_SKIP_TAGS = {"script", "style", "noscript", "svg", "iframe", "form", "template"}
_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
_MIN_CHARS = 300      # below this we call it a failed extraction
_MAX_CHARS = 6000     # cap sent to the LLM
_MAX_PARAS = 30


class _Extractor(HTMLParser):
    """Collects <p> text from <article> / <main> / <body> in that priority."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_p = 0
        self._buf: list[str] = []
        self.title = ""
        self._in_title = False
        self._article_paras: list[str] = []
        self._main_paras: list[str] = []
        self._body_paras: list[str] = []
        self._container_stack: list[str] = []  # "article" / "main" / "body"

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if tag == "title":
            self._in_title = True
            self._buf = []
        elif tag in ("article", "main"):
            self._container_stack.append(tag)
        elif tag == "body" and not self._container_stack:
            self._container_stack.append("body")
        elif tag == "p":
            self._in_p += 1
            self._buf = []

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            if self._skip_depth:
                self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if tag == "title" and self._in_title:
            self.title = " ".join("".join(self._buf).split()).strip()
            self._in_title = False
            self._buf = []
        elif tag == "p" and self._in_p:
            self._in_p -= 1
            text = " ".join("".join(self._buf).split()).strip()
            if len(text) >= 40:
                target = self._current_container_paras()
                target.append(text)
            self._buf = []
        elif tag in ("article", "main", "body") and self._container_stack and self._container_stack[-1] == tag:
            self._container_stack.pop()

    def handle_data(self, data):
        if self._skip_depth:
            return
        if self._in_title:
            self._buf.append(data)
        elif self._in_p:
            self._buf.append(data)

    def _current_container_paras(self) -> list[str]:
        # Priority: article > main > body
        for container in self._container_stack[::-1]:
            if container == "article":
                return self._article_paras
            if container == "main":
                return self._main_paras
        return self._body_paras

    def result(self) -> str:
        paras = self._article_paras or self._main_paras or self._body_paras
        text = "\n\n".join(paras[:_MAX_PARAS])
        return text[:_MAX_CHARS]


def extract_article(html: str) -> dict:
    parser = _Extractor()
    try:
        parser.feed(html)
    except Exception as e:
        logger.warning("HTML parse failed: %s", e)
    return {"title": parser.title, "text": parser.result()}


async def fetch(url: str) -> dict:
    """Fetch a URL and extract the article body. Returns:
      {"ok": True, "title": str, "text": str, "url": str, "chars": int}
      {"ok": False, "reason": str}
    """
    if not url or not url.startswith(("http://", "https://")):
        return {"ok": False, "reason": "invalid URL"}

    headers = {"User-Agent": _UA, "Accept": "text/html,application/xhtml+xml"}
    try:
        async with httpx.AsyncClient(
            timeout=20.0, follow_redirects=True, headers=headers
        ) as c:
            r = await c.get(url)
            if r.status_code >= 400:
                return {"ok": False, "reason": f"HTTP {r.status_code}"}
            ctype = r.headers.get("content-type", "")
            if "html" not in ctype.lower():
                return {"ok": False, "reason": f"non-HTML content ({ctype})"}
            extracted = extract_article(r.text)
    except httpx.TimeoutException:
        return {"ok": False, "reason": "timed out fetching URL"}
    except Exception as e:
        logger.warning("Article fetch failed for %s: %s", url, e)
        return {"ok": False, "reason": str(e)[:120]}

    text = extracted["text"]
    if len(text) < _MIN_CHARS:
        return {
            "ok": False,
            "reason": "extracted content too short (paywall or JS-rendered page?)",
            "title": extracted["title"],
            "chars": len(text),
        }
    return {
        "ok": True,
        "title": extracted["title"],
        "text": text,
        "url": url,
        "chars": len(text),
    }
