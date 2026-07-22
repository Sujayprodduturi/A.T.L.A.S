"""ATLAS v5 — Intel scanner + News/Web sensor.

Every 15 minutes:
  1. Polls tech/startup RSS feeds (News · Web sensor).
  2. Extracts competitor names from the vault Competitive Landscape.
  3. Ranks headlines for relevance against vault context with Haiku (Intel).
  4. Writes findings to the vault (08 - ATLAS/Intel Feed.md).
  5. Surfaces high-relevance items as news interrupts via WebSocket.
  6. Reports progress to the agent registry throughout.
"""

import asyncio
import json
import logging
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from typing import Optional

import httpx

import config
from services import llm
from services import vault as vault_service
from services.agent_registry import registry

logger = logging.getLogger("atlas.intel")

IST = timezone(timedelta(hours=5, minutes=30))

FEEDS = [
    ("TechCrunch", "https://techcrunch.com/feed/"),
    ("Hacker News", "https://news.ycombinator.com/rss"),
    ("The Verge", "https://www.theverge.com/rss/index.xml"),
    ("VentureBeat AI", "https://venturebeat.com/category/ai/feed/"),
]

SCAN_INTERVAL = 900  # 15 minutes

# Latest scan results — served by GET /news/latest
_latest: dict = {
    "scanned_at": None,
    "sources": len(FEEDS),
    "raw_count": 0,
    "new_24h": 0,
    "competitors_tracked": 0,
    "items": [],
}
_seen_urls: set[str] = set()
_ws_manager = None


def attach_ws(ws_manager):
    global _ws_manager
    _ws_manager = ws_manager


def get_latest() -> dict:
    return _latest


def _parse_feed(xml_text: str, source: str) -> list[dict]:
    """Parse RSS 2.0 or Atom into [{title, url, published, source}]."""
    items = []
    try:
        # Strip default-namespace so Atom tags are addressable
        xml_text = re.sub(r'xmlns="[^"]+"', "", xml_text, count=1)
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        logger.warning("Feed parse error (%s): %s", source, e)
        return items

    # RSS 2.0: <channel><item>
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub = (item.findtext("pubDate") or "").strip()
        if title and link:
            items.append({"title": title, "url": link, "published": pub, "source": source})

    # Atom: <entry>
    if not items:
        for entry in root.iter("entry"):
            title = (entry.findtext("title") or "").strip()
            link_el = entry.find("link")
            link = link_el.get("href", "") if link_el is not None else ""
            pub = (entry.findtext("published") or entry.findtext("updated") or "").strip()
            if title and link:
                items.append({"title": title, "url": link, "published": pub, "source": source})

    return items


async def _fetch_all_feeds() -> list[dict]:
    """Fetch every feed concurrently; tolerate individual failures."""
    async def fetch(name: str, url: str) -> list[dict]:
        try:
            async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as c:
                r = await c.get(url, headers={"User-Agent": "ATLAS/5.0 (personal assistant)"})
                r.raise_for_status()
                return _parse_feed(r.text, name)
        except Exception as e:
            logger.warning("Feed fetch failed (%s): %s", name, e)
            return []

    results = await asyncio.gather(*(fetch(n, u) for n, u in FEEDS))
    merged = []
    for feed_items in results:
        merged.extend(feed_items[:15])  # cap per source
    return merged


def _extract_competitors() -> list[str]:
    """Competitor names = ### headings in the Competitive Landscape file."""
    text = vault_service.read_competitive_landscape() or ""
    names = re.findall(r"^###\s+(.+)$", text, re.MULTILINE)
    return [n.strip() for n in names if n.strip()]


async def _rank_with_haiku(headlines: list[dict], competitors: list[str]) -> list[dict]:
    """Ask Haiku to pick the headlines that matter for Cureo positioning."""
    context = (vault_service.read_context() or "")[:1500]
    numbered = "\n".join(
        f"{i + 1}. [{h['source']}] {h['title']}" for i, h in enumerate(headlines)
    )
    system = (
        "You are ATLAS's intel scanner. You rank news headlines by relevance to the "
        "founder's startup context. Respond with ONLY a JSON array (no markdown fences): "
        '[{"n": <headline number>, "relevance": <0.0-1.0>, "why": "<one line>", '
        '"competitor": "<matched competitor name or null>"}] '
        "Include ONLY items with relevance >= 0.5, at most 10, sorted by relevance desc."
    )
    prompt = (
        f"## Founder context\n{context}\n\n"
        f"## Tracked competitors\n{', '.join(competitors) if competitors else '(none listed)'}\n\n"
        f"## Headlines\n{numbered}"
    )

    result = await llm.complete(
        messages=[{"role": "user", "content": prompt}],
        system=system,
        route="intent_classifier",  # Haiku
        max_tokens=1024,
        temperature=0.0,
    )

    text = result["text"].strip()
    fence = re.search(r"```(?:json)?\s*(\[.*?\])\s*```", text, re.DOTALL)
    if fence:
        text = fence.group(1)
    try:
        ranked = json.loads(text)
    except json.JSONDecodeError:
        logger.warning("Intel ranking parse failed: %s", text[:200])
        return []

    items = []
    for r in ranked:
        idx = (r.get("n") or 0) - 1
        if 0 <= idx < len(headlines):
            h = headlines[idx]
            items.append({
                **h,
                "relevance": float(r.get("relevance", 0.5)),
                "why": r.get("why", ""),
                "competitor": r.get("competitor"),
            })
    return items


def _write_intel_feed(items: list[dict], competitors: list[str]):
    """Persist the scan to the vault so it feeds chat context and Obsidian."""
    path = config.ATLAS_BRAIN_DIR / "Intel Feed.md"
    now = datetime.now(IST)
    lines = [
        "# Intel Feed",
        "",
        f"> Auto-generated by ATLAS Intel Scanner · {now.strftime('%Y-%m-%d %H:%M IST')}",
        f"> Tracking {len(competitors)} competitors · {len(FEEDS)} sources",
        "",
    ]
    if items:
        for i, it in enumerate(items, 1):
            comp = f" · **{it['competitor']}**" if it.get("competitor") else ""
            lines.append(f"{i}. [{it['title']}]({it['url']}) — {it['source']}{comp}")
            if it.get("why"):
                lines.append(f"   - {it['why']} (relevance {it['relevance']:.0%})")
    else:
        lines.append("_No items above relevance threshold this scan._")
    try:
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except Exception as e:
        logger.error("Intel Feed write failed: %s", e)


async def run_scan():
    """One full scan cycle. Reports progress to the registry as it goes."""
    global _latest
    competitors = _extract_competitors()
    n_comp = len(competitors)

    registry.update(
        "intel", state="thinking", progress=5,
        detail="SCANNING", sub=f"{n_comp} competitors",
        line=f"Scan started · {n_comp} competitors tracked",
    )
    registry.update("news", state="thinking", detail="polling…", sub=f"{len(FEEDS)} sources")

    headlines = await _fetch_all_feeds()
    fresh = [h for h in headlines if h["url"] not in _seen_urls]

    registry.update(
        "news", state="online",
        detail=f"{len(FEEDS)} sources · {len(fresh)} new",
        sub="poll · 15m",
        stats=[["SOURCES", str(len(FEEDS))], ["RAW", str(len(headlines))], ["NEW", str(len(fresh))]],
        line=f"Polled {len(FEEDS)} feeds · {len(headlines)} items · {len(fresh)} new",
    )
    registry.update("intel", progress=40)

    ranked = []
    if headlines:
        try:
            ranked = await _rank_with_haiku(headlines[:40], competitors)
        except Exception as e:
            logger.error("Intel ranking failed: %s", e)
    registry.update("intel", progress=85)

    for h in headlines:
        _seen_urls.add(h["url"])
    if len(_seen_urls) > 2000:
        _seen_urls.clear()

    now = datetime.now(IST)
    _latest = {
        "scanned_at": now.isoformat(),
        "sources": len(FEEDS),
        "raw_count": len(headlines),
        "new_24h": len(fresh),
        "competitors_tracked": n_comp,
        "items": ranked,
    }

    _write_intel_feed(ranked, competitors)
    registry.add_line("library", "Intel Feed.md rewritten by scanner")

    top = ranked[0] if ranked else None
    stats = [
        ["STATE", "ONLINE"],
        ["TRACKED", f"{n_comp} competitors"],
        ["LAST SCAN", now.strftime("%H:%M")],
    ]
    registry.update(
        "intel", state="online", detail="ONLINE",
        sub=f"{n_comp} competitors · {now.strftime('%H:%M')}",
        stats=stats,
        line=(f"Top signal: {top['title'][:70]}" if top else "No signals above threshold"),
    )

    # Surface high-relevance items as interrupts
    if _ws_manager:
        for it in ranked:
            if it["relevance"] >= 0.7:
                await _ws_manager.broadcast({
                    "event": "interrupt",
                    "data": {
                        "type": "news",
                        "id": it["url"],
                        "title": it["title"],
                        "subtitle": it["why"],
                        "url": it["url"],
                        "source": it["source"],
                        "competitor": it.get("competitor"),
                        "priority": "high" if it["relevance"] >= 0.85 else "normal",
                    },
                })

    logger.info("Intel scan done: %d raw, %d ranked, %d competitors",
                len(headlines), len(ranked), n_comp)
    return _latest
