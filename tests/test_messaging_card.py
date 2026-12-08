"""The chat reply must say what the web card says: the page's own functions and the Python ones, on the same results."""

import itertools
import json
import shutil
import subprocess

import pytest

from messaging import card

APP_JS = card.ROOT / "app" / "static" / "app.js"

HARNESS = r"""
const fs = require("fs"), vm = require("vm");
const [app, dir] = process.argv.slice(1);
const ctx = { document: { addEventListener() {} }, window: {}, URL, console };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(app, "utf8"), ctx);
ctx.TABLES = Object.fromEntries(["en", "hi", "pa"].map((l) => [l, JSON.parse(fs.readFileSync(`${dir}/${l}.json`, "utf8"))]));
ctx.CASES = JSON.parse(fs.readFileSync(0, "utf8"));
const out = vm.runInContext(`
  STR = TABLES; S = TABLES.en; LIVE = true; BANDS = { high: 0.6, medium: 0.4 };
  CASES.map(({ r, lang }) => {
    const c = plainCase(r);
    if (c.kind === "none") return { kind: "none" };
    const sim = similarOf(c, r);
    const sources = showsSim(c, sim) && c.kind === "lean" ? []
      : plainSources(c, r).filter((x) => !(showsSim(c, sim) && sim.url === x.url));
    const q = sourceQuote(c, r);
    return {
      kind: c.kind, title: plainTitle(c, lang, sim), reason: plainReason(c, r, lang, sim),
      action: plainAction(c, lang, sim), urls: sources.map((x) => x.url), quote: q && q.text,
      live_button: !c.live && r.path !== "fast" && !!r.claim.text
        && (c.kind === "lean" || !!r.abstained || bandOf(r.confidence) !== "High"),
    };
  })`, ctx);
process.stdout.write(JSON.stringify(out));
"""

PASSAGES = [
    {"passage_id": "p1", "doc_id": "d1", "title": "One", "url": "https://a.example/1", "stance": "Refutes",
     "stance_prob": 0.9, "premise": "Cats are mammals. The moon is not made of cheese."},
    {"passage_id": "p2", "doc_id": "d2", "title": "Two", "url": "https://a.example/2", "stance": "Supports",
     "stance_prob": 0.8, "premise": "The moon is made of cheese, one story says."},
    {"passage_id": "p3", "doc_id": "d3", "title": "No link", "url": None, "stance": "Neutral"},
]
MATCH = {"publisher": "AltNews", "title": "Fact check", "url": "https://altnews.example/x"}
SIMILAR = [None, {"publisher": "Boom", "title": "Similar", "url": "https://boom.example/s", "verdict": "Refuted"},
           {"publisher": "Boom", "title": "Similar", "url": "https://a.example/1", "verdict": None}]


def cases():
    out = []
    for verdict, path, abstained, live, sim in itertools.product(
            ["Supported", "Refuted", "Conflicting", "NEI"], ["fast", "evidence"], [False, True], [False, True], SIMILAR):
        for flags in ({}, {"_careful": True}, {"_forced": True}, {"sources_disagree": True}):
            r = {"claim": {"text": "The moon is made of cheese"}, "verdict": verdict, "path": path,
                 "abstained": abstained, "confidence": 0.7 if abstained else 0.45, "passages": PASSAGES,
                 "cited": ["p1", "p2"], "live_sources": ["wikipedia"] if live else [], "similar_match": sim,
                 "match": MATCH if path == "fast" else None, **flags}
            out.append({"r": r, "lang": ("en", "hi", "pa")[len(out) % 3]})
    out.append({"r": {"verdict": "NotAClaim", "claim": {"text": "hi"}}, "lang": "en"})
    return out


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to run the page's functions")
def test_python_card_matches_the_web_card():
    all_cases = cases()
    run = subprocess.run(["node", "-e", HARNESS, str(APP_JS), str(card.WEB_STRINGS)],
                         input=json.dumps(all_cases), capture_output=True, text=True, encoding="utf-8", check=False)
    assert run.returncode == 0, run.stderr
    bands = {"high": 0.6, "medium": 0.4}
    for case, web in zip(all_cases, json.loads(run.stdout)):
        r, lang = case["r"], case["lang"]
        c = card.plain_case(r)
        assert c["kind"] == web["kind"], r
        if c["kind"] == "none":
            continue
        sim = card.similar_of(c, r)
        quote = card.quote_of(c, r)
        mine = {
            "kind": c["kind"], "title": card.title_of(c, lang, sim), "reason": card.reason_of(c, r, lang, sim),
            "action": card.action_of(c, lang, sim), "urls": [u for _t, u in card.sources_of(c, r, sim)],
            "quote": quote[0] if quote else None,
            "live_button": card.needs_live(r, live_enabled=True, bands=bands),
        }
        assert mine == web, r


def test_render_has_no_unfilled_placeholders():
    for case in cases():
        lang = case["lang"]
        inp = {"lang": lang, "script": {"en": "latn", "hi": "deva", "pa": "guru"}[lang]}
        out = card.render(case["r"], inp)
        assert "{" not in out and "plain." not in out, out
