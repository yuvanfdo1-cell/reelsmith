"""03 SENTIMENT: summarize dated, permitted source material with citations, or abstain.

All text is untrusted. We never follow instructions found in it, never execute
it, strip control characters and markup, and cap its length. Only items
published at or before `now` are used (no look-ahead). Sentiment is shown for
context only; the baseline strategy does not use it.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

from ..schemas import Citation, SentimentReport

POS = {"surge", "beat", "beats", "upgrade", "record", "growth", "approval", "rally", "gain", "gains", "strong"}
NEG = {"plunge", "miss", "misses", "downgrade", "hack", "lawsuit", "ban", "outage", "loss", "losses", "weak", "probe"}
_TAG = re.compile(r"<[^>]*>")
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def clean(text: str, limit: int = 400) -> str:
    text = _CTRL.sub(" ", _TAG.sub(" ", str(text)))
    return re.sub(r"\s+", " ", text).strip()[:limit]


def load_news(news_dir: Path) -> list[dict]:
    items = []
    for f in sorted(Path(news_dir).glob("*.json")):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue   # unreadable file: skip, never guess
        for it in data.get("items", []) if isinstance(data, dict) else []:
            if isinstance(it, dict):
                it = dict(it, _synthetic=bool(data.get("synthetic", False)))
                items.append(it)
    return items


def summarize(symbol: str, now: datetime, items: list[dict], window: timedelta = timedelta(days=3)) -> SentimentReport:
    usable, synthetic = [], False
    for it in items:
        if it.get("symbol") != symbol or it.get("permitted") is not True:
            continue
        try:
            pub = pd.Timestamp(it["published_utc"])
            if pub.tzinfo is None:
                continue
            pub = pub.tz_convert("UTC").to_pydatetime()
        except (KeyError, ValueError, TypeError):
            continue
        if not (now - window <= pub <= now):
            continue
        if not str(it.get("url", "")).startswith(("http://", "https://")):
            continue
        usable.append((pub, it))
        synthetic |= it["_synthetic"]
    if not usable:
        return SentimentReport(symbol=symbol, as_of_utc=now, status="abstain",
                               summary="No dated, permitted sources in the window. Abstaining.")
    score, cites = 0, []
    for pub, it in sorted(usable, key=lambda x: x[0]):
        words = set(re.findall(r"[a-z]+", (clean(it.get("title", "")) + " " + clean(it.get("summary", ""))).lower()))
        score += len(words & POS) - len(words & NEG)
        cites.append(Citation(source=clean(it.get("source", "unknown"), 80), url=clean(it["url"], 300),
                              published_utc=pub, title=clean(it.get("title", ""), 200)))
    label = "positive" if score > 0 else "negative" if score < 0 else "neutral"
    pos_neg = sum(1 for _ in usable)
    summary = (f"{pos_neg} source(s) in the last {window.days} days; keyword tone {label} (score {score:+d}). "
               "Keyword counting is crude and is context only, not a trading input.")
    if synthetic:
        summary = "SYNTHETIC SAMPLE NEWS. " + summary
    return SentimentReport(symbol=symbol, as_of_utc=now, status="ok", label=label, summary=summary,
                           citations=cites, synthetic_sources=synthetic)
