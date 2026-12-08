"""A `/verify` result as a plain-text chat reply.

This is the web page's plain card (`app/static/app.js`) in text: the same cases, the same wording from the same
`app/static/i18n/*.json`, the same sources. `tests/test_messaging_card.py` runs both on the same results and compares,
so the bot cannot quietly say something the page would not. Nothing is recomputed: every fact comes from the response.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
WEB_STRINGS = ROOT / "app" / "static" / "i18n"
BOT_STRINGS = Path(__file__).with_name("strings.json")
LANGS = ("en", "hi", "pa")

QUOTE_STOP = frozenset({
    "the", "a", "an", "of", "in", "on", "is", "are", "was", "were", "to", "and", "or", "that", "this", "it",
    "for", "by", "with", "as", "at", "from", "be", "has", "have", "had", "than", "but", "not", "can", "will",
})
QUOTE_MAX = 240


@lru_cache
def _tables() -> dict[str, dict[str, Any]]:
    bot = json.loads(BOT_STRINGS.read_text(encoding="utf-8"))
    return {
        lang: {**json.loads((WEB_STRINGS / f"{lang}.json").read_text(encoding="utf-8")), "bot": bot[lang]}
        for lang in LANGS
    }


def text(lang: str, key: str, **values: Any) -> str:
    """The string for `key` in `lang`, falling back to English."""
    tables = _tables()
    for table in (tables.get(lang, {}), tables["en"]):
        node: Any = table
        for part in key.split("."):
            node = node.get(part) if isinstance(node, dict) else None
        if isinstance(node, str):
            return re.sub(r"\{(\w+)\}", lambda m: str(values.get(m[1], m[0])), node)
    return key


def card_lang(inp: dict[str, Any], fallback: str = "en") -> str:
    """Hindi or Punjabi in its own script is answered in it; typed in Latin letters, in English."""
    lang = (inp or {}).get("lang")
    if lang in ("hi", "pa"):
        return "en" if inp.get("script") == "latn" else lang
    return "en" if lang == "en" else fallback


# --- which card (mirrors app.js) ----------------------------------------------------------------


def plain_case(r: dict[str, Any]) -> dict[str, Any]:
    if r.get("verdict") == "NotAClaim":
        return {"kind": "none"}
    live = bool(r.get("live_sources"))
    v = r.get("verdict")
    if r.get("path") == "fast" and r.get("match") and not r.get("abstained"):
        return {"kind": "fast", "v": v, "live": live}
    if r.get("abstained"):
        return {"kind": "abstained", "v": v, "live": live, "careful": bool(r.get("_careful")),
                "conflict": bool(r.get("sources_disagree"))}
    # The offline evidence path is never presented as an answer (see app.js plainCase).
    if not live:
        return {"kind": "lean", "v": v, "live": live, "forced": bool(r.get("_forced"))}
    return {"kind": "verdict", "v": v, "live": live}


def is_careful(c: dict[str, Any]) -> bool:
    if c["kind"] == "abstained":
        return bool(c["live"] and c["careful"] and not c["conflict"])
    return c["kind"] == "lean" and c["v"] == "Refuted" and not c["forced"]


def similar_of(c: dict[str, Any], r: dict[str, Any]) -> dict[str, Any] | None:
    sim = r.get("similar_match")
    return sim if c["kind"] in ("lean", "abstained") and sim and sim.get("url") else None


def shows_similar(c: dict[str, Any], sim: dict[str, Any] | None) -> bool:
    return sim is not None and (not c["live"] or c["kind"] == "abstained")


def needs_live(r: dict[str, Any], *, live_enabled: bool, bands: dict[str, float] | None) -> bool:
    """True exactly where the web page offers "Look this up online"."""
    c = plain_case(r)
    if c["kind"] == "none" or c["live"] or not live_enabled or r.get("path") == "fast":
        return False
    if not (r.get("claim") or {}).get("text"):
        return False
    high = bool(bands) and r.get("confidence", 0.0) >= bands["high"]
    return c["kind"] == "lean" or bool(r.get("abstained")) or not high


# --- the words ----------------------------------------------------------------------------------


def title_of(c: dict[str, Any], lang: str, sim: dict[str, Any] | None) -> str:
    if shows_similar(c, sim):
        return text(lang, "plain.title.similar")
    if is_careful(c):
        return text(lang, "plain.title.careful")
    if c["kind"] == "fast":
        return text(lang, f"plain.fast_title.{c['v']}")
    if c["kind"] in ("abstained", "lean"):
        return text(lang, "plain.title.abstained")
    return text(lang, f"plain.title.{c['v']}")


def reason_of(c: dict[str, Any], r: dict[str, Any], lang: str, sim: dict[str, Any] | None) -> str:
    if shows_similar(c, sim):
        publisher = sim.get("publisher") or ""
        if sim.get("verdict"):
            rating = text(lang, f"plain.similar.rating.{sim['verdict']}")
            return text(lang, "plain.similar.reason", publisher=publisher, rating=rating)
        return text(lang, "plain.similar.reason_unrated", publisher=publisher)
    if c["kind"] == "fast":
        return text(lang, "plain.reason.fast", publisher=(r.get("match") or {}).get("publisher") or "")
    if is_careful(c):
        return text(lang, "plain.reason.careful_live" if c["live"] else "plain.reason.careful")
    if c["kind"] == "lean":
        return text(lang, "plain.no_exact")
    if c["kind"] == "abstained":
        if c["live"]:
            return text(lang, "plain.reason.sources_disagree" if c["conflict"] else "plain.reason.live_none")
        if c["v"] in ("Supported", "Refuted"):
            return text(lang, f"plain.reason.abstained_{c['v']}")
        return text(lang, "plain.reason.abstained_other")
    if c["live"] and c["v"] in ("Supported", "Refuted"):
        return text(lang, f"plain.reason.live_{c['v']}")
    return text(lang, f"plain.reason.{c['v']}")


def action_of(c: dict[str, Any], lang: str, sim: dict[str, Any] | None) -> str:
    if shows_similar(c, sim):
        return text(lang, "plain.similar.action")
    v = None if c["kind"] in ("abstained", "lean") else c["v"]
    return text(lang, f"plain.action.{v}" if v in ("Refuted", "Supported") else "plain.action.check")


def _web_url(url: str | None) -> bool:
    return bool(url) and url.startswith(("http://", "https://"))


def sources_of(c: dict[str, Any], r: dict[str, Any], sim: dict[str, Any] | None) -> list[tuple[str, str]]:
    """(title, url) for up to three sources, the same ones the page lists."""
    if shows_similar(c, sim) and c["kind"] == "lean":
        return []
    out: list[tuple[str, str]] = []
    passages = [p for p in r.get("passages") or [] if _web_url(p.get("url"))]
    if c["kind"] == "fast":
        m = r.get("match") or {}
        out = [(m.get("title", ""), m.get("url", ""))] if m else []
    elif c["live"] or c["kind"] == "lean":
        out = [(p.get("title") or p.get("doc_id", ""), p["url"]) for p in passages[:3]]
    elif c["kind"] == "verdict" and c["v"] in ("Supported", "Refuted"):
        want = "Supports" if c["v"] == "Supported" else "Refutes"
        cited = set(r.get("cited") or [])
        out = [(p.get("title") or p.get("doc_id", ""), p["url"]) for p in passages
               if p.get("passage_id") in cited and p.get("stance") == want][:2]
    if shows_similar(c, sim):
        out = [(t, u) for t, u in out if u != sim["url"]]
    return out


def _words(s: str) -> list[str]:
    return [w for w in re.findall(r"[^\W_]+", (s or "").lower()) if w not in QUOTE_STOP]


def quote_of(c: dict[str, Any], r: dict[str, Any]) -> tuple[str, str, str] | None:
    """For a live TRUE or FALSE, the source sentence it rests on: (sentence, title, url). Extractive only."""
    if c["kind"] != "verdict" or not c["live"] or c["v"] not in ("Supported", "Refuted"):
        return None
    want = "Supports" if c["v"] == "Supported" else "Refutes"
    found = sorted((p for p in r.get("passages") or []
                    if p.get("premise") and p.get("stance") == want and _web_url(p.get("url"))),
                   key=lambda p: -(p.get("stance_prob") or 0))
    if not found:
        return None
    best = found[0]
    claim = set(_words(r.get("claim_en") or (r.get("claim") or {}).get("text", "")))
    sentences = [s.strip() for s in re.split(r"(?<=[.!?।])\s+", best["premise"]) if s.strip()]
    if not sentences:
        return None
    pick = max(sentences, key=lambda s: sum(w in claim for w in _words(s)))
    if len(pick) > QUOTE_MAX:
        pick = re.sub(r"\s+\S*$", "", pick[:QUOTE_MAX]) + "…"
    return pick, best.get("title") or urlsplit(best["url"]).hostname or "", best["url"]


def render(r: dict[str, Any], inp: dict[str, Any], *, ui_lang: str = "en") -> str:
    """One result as a chat message. Words carry the meaning; there is no colour or emoji."""
    lang = card_lang(inp, ui_lang)
    c = plain_case(r)
    if c["kind"] == "none":
        key = "greeting" if r.get("gate_reason") == "greeting" else "none"
        return f"{text(lang, f'plain.{key}_title')}\n\n{text(lang, f'plain.{key}_note')}"

    sim = similar_of(c, r)
    blocks = ["\n".join([title_of(c, lang, sim).upper() if lang == "en" else title_of(c, lang, sim),
                         reason_of(c, r, lang, sim), action_of(c, lang, sim)])]
    quote = quote_of(c, r)
    if quote:
        sentence, title, url = quote
        block = f"{text(lang, 'plain.why.label')}\n“{sentence}”\n{title}\n{url}"
        if lang != "en":
            block += f"\n{text(lang, 'plain.why.english')}"
        blocks.append(block)
    if sim:
        blocks.append(f"{text(lang, 'plain.similar.label')}\n{sim.get('title', '')}\n{sim['url']}")
    sources = [(t, u) for t, u in sources_of(c, r, sim) if not (quote and u == quote[2])]
    if sources:
        if c["kind"] == "lean":
            label = "plain.related_label"
        elif c["live"] or c["kind"] == "abstained":
            label = "plain.found_label"
        else:
            label = "plain.sources_label" if c["kind"] == "fast" else "plain.closest_label"
        blocks.append("\n".join([text(lang, label)] + [f"{t}\n{u}" for t, u in sources]))
    flags = r.get("manipulation_flags") or []
    if flags:
        listed = ", ".join(text(lang, f"plain.technique.{f}") for f in flags)
        blocks.append(text(lang, "plain.flags", list=listed))
    claim = (r.get("claim") or {}).get("text")
    tail = [f"{text(lang, 'plain.claim_label')} “{claim[:300]}”"] if claim else []
    blocks.append("\n".join([*tail, text(lang, "disclaimer")]))
    return "\n\n".join(blocks)
