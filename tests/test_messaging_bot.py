"""The Telegram bot with a fake Telegram and a fake app: no network, no models."""

import pytest

from messaging import card
from messaging.telegram import PER_MINUTE, ApiError, Bot, State, Telegram, parse_allowed

CHAT = 42


class FakeTelegram:
    def __init__(self):
        self.calls = []

    def call(self, method, http_timeout=30, **params):
        self.calls.append((method, params))

    def sent(self):
        return [p for m, p in self.calls if m == "sendMessage"]


def result(**kw):
    base = {"claim": {"claim_id": "c1", "text": "Garlic cures dengue"}, "path": "evidence", "verdict": "Refuted",
            "confidence": 0.5, "abstained": False, "passages": [], "live_sources": []}
    return base | kw


LIVE_FALSE = result(
    live_sources=["wikipedia"], claim_en="Garlic cures dengue",
    passages=[{"passage_id": "p1", "doc_id": "d", "title": "Dengue fever", "url": "https://en.wikipedia.org/wiki/Dengue",
               "premise": "There is no specific cure for dengue. Garlic does not cure it.", "stance": "Refutes",
               "stance_prob": 0.9, "retrieval_score": 1.0}])


class FakeApp:
    def __init__(self, offline=None, live=LIVE_FALSE, fail_live=False, inp=None, live_search=True):
        self.offline, self.live, self.fail_live = offline or result(), live, fail_live
        self.inp = inp or {"lang": "en", "script": "latn"}
        self.live_search = live_search
        self.calls = []

    def version(self):
        return {"config": {"live_search": self.live_search}, "confidence_bands": {"high": 0.6, "medium": 0.4}}

    def verify(self, text, *, live=False, force=False):
        self.calls.append((text, live, force))
        if live and self.fail_live:
            raise ApiError(503, "down")
        chosen = self.live if live else self.offline
        return {"input": self.inp, "results": [dict(chosen)], "unchecked_claims": []}


def make(app=None, *, allowed=None, state=None, greeted=True, clock=None):
    tg, app = FakeTelegram(), app or FakeApp()
    state = state or State()
    if greeted:
        state.greeted.add(CHAT)
    kw = {"clock": clock} if clock else {}
    return Bot(tg, app, allowed=allowed, state=state, log=lambda _l: None, **kw), tg, app


def message(text=None, *, chat=CHAT, kind="private", lang="en", **extra):
    msg = {"message_id": 7, "chat": {"id": chat, "type": kind}, "from": {"language_code": lang}, **extra}
    if text is not None:
        msg["text"] = text
    return {"update_id": 1, "message": msg}


def test_a_forward_is_checked_offline_then_looked_up():
    bot, tg, app = make()
    bot.handle(message("Garlic cures dengue"))
    assert app.calls == [("Garlic cures dengue", False, False), ("Garlic cures dengue", True, False)]
    reply = tg.sent()[0]["text"]
    assert "PROBABLY FALSE" in reply
    assert "https://en.wikipedia.org/wiki/Dengue" in reply
    assert "TruthLens can be wrong" in reply
    assert tg.sent()[0]["reply_parameters"]["message_id"] == 7


def test_offline_stops_the_look_up_and_online_restores_it():
    bot, tg, app = make()
    bot.handle(message("/offline"))
    bot.handle(message("Garlic cures dengue"))
    assert [live for _t, live, _f in app.calls] == [False]
    assert card.text("en", "bot.offline_hint") in tg.sent()[-1]["text"]
    bot.handle(message("/online"))
    bot.handle(message("Garlic cures dengue"))
    assert app.calls[-1][1] is True


def test_offline_choice_survives_a_restart(tmp_path):
    path = tmp_path / "state.json"
    bot, _tg, _app = make(state=State(path))
    bot.handle(message("/offline"))
    assert CHAT in State(path).offline


def test_first_message_gets_the_notice_before_any_answer():
    bot, tg, _app = make(greeted=False)
    bot.handle(message("Garlic cures dengue"))
    assert tg.sent()[0]["text"] == card.text("en", "bot.welcome")
    assert len(tg.sent()) == 2


def test_a_matched_fact_check_never_goes_online():
    fast = result(path="fast", match={"publisher": "AltNews", "title": "No, it does not", "url": "https://altnews.in/x"})
    bot, tg, app = make(FakeApp(offline=fast))
    bot.handle(message("Garlic cures dengue"))
    assert len(app.calls) == 1
    assert "FACT-CHECKERS SAY: FALSE" in tg.sent()[0]["text"]
    assert "https://altnews.in/x" in tg.sent()[0]["text"]


def test_a_greeting_is_neither_looked_up_nor_offered_a_check():
    greeting = result(verdict="NotAClaim", path="none", gate_reason="greeting")
    bot, tg, app = make(FakeApp(offline=greeting))
    bot.handle(message("Good morning"))
    assert len(app.calls) == 1
    assert "reply_markup" not in tg.sent()[0]


def test_check_it_anyway_button_forces_the_claim_once():
    fragment = result(verdict="NotAClaim", path="none", gate_reason="too_short")
    bot, tg, app = make(FakeApp(offline=fragment))
    bot.handle(message("JEE paper leaked"))
    key = tg.sent()[0]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    press = {"update_id": 2, "callback_query": {"id": "q", "data": key, "message": {"chat": {"id": CHAT}}}}
    bot.handle(press)
    assert app.calls[-1] == ("JEE paper leaked", False, True)
    bot.handle(press)
    assert tg.sent()[-1]["text"] == card.text("en", "bot.button_expired")


def test_a_failed_look_up_keeps_the_offline_card_and_says_so():
    bot, tg, _app = make(FakeApp(fail_live=True))
    bot.handle(message("Garlic cures dengue"))
    reply = tg.sent()[0]["text"]
    assert "BE CAREFUL" in reply
    assert card.text("en", "live_unavailable") in reply


def test_be_careful_stays_after_a_look_up_that_found_nothing():
    nothing = result(abstained=True, live_sources=["wikipedia"])
    bot, tg, _app = make(FakeApp(live=nothing))
    bot.handle(message("Garlic cures dengue"))
    assert "BE CAREFUL" in tg.sent()[0]["text"]


def test_a_server_without_live_search_is_never_asked_for_it():
    bot, _tg, app = make(FakeApp(live_search=False))
    bot.handle(message("Garlic cures dengue"))
    assert [live for _t, live, _f in app.calls] == [False]


def test_the_app_being_down_is_said_plainly():
    class Down(FakeApp):
        def verify(self, *a, **k):
            raise ApiError(None, "URLError")

    bot, tg, _app = make(Down())
    bot.handle(message("Garlic cures dengue"))
    assert tg.sent()[0]["text"] == card.text("en", "error_server")


def test_hindi_script_is_answered_in_hindi_and_roman_in_english():
    bot, tg, _app = make(FakeApp(inp={"lang": "hi", "script": "deva"}))
    bot.handle(message("लहसुन से डेंगू ठीक होता है"))
    assert card.text("hi", "disclaimer") in tg.sent()[0]["text"]
    bot, tg, _app = make(FakeApp(inp={"lang": "hi", "script": "latn"}))
    bot.handle(message("lahsun se dengue theek hota hai"))
    assert card.text("en", "disclaimer") in tg.sent()[0]["text"]


def test_strangers_get_only_their_id_and_no_check():
    bot, tg, app = make(allowed={1})
    bot.handle(message("Garlic cures dengue"))
    assert app.calls == []
    assert str(CHAT) in tg.sent()[0]["text"]


def test_groups_are_ignored():
    bot, tg, app = make()
    bot.handle(message("Garlic cures dengue", kind="group"))
    assert app.calls == [] and tg.calls == []


def test_a_flood_is_cut_off_with_one_notice():
    now = [1000.0]
    bot, tg, app = make(clock=lambda: now[0])
    for _ in range(PER_MINUTE + 4):
        bot.handle(message("Garlic cures dengue"))
    assert len(app.calls) == PER_MINUTE * 2
    assert sum(p["text"] == card.text("en", "bot.too_fast") for p in tg.sent()) == 1
    now[0] += 61
    bot.handle(message("Garlic cures dengue"))
    assert len(app.calls) == PER_MINUTE * 2 + 2


def test_media_without_text_is_refused_and_a_caption_is_checked_with_a_note():
    bot, tg, app = make()
    bot.handle(message(photo=[{}]))
    assert app.calls == [] and tg.sent()[0]["text"] == card.text("en", "bot.not_text")
    bot.handle(message(caption="Garlic cures dengue", photo=[{}]))
    assert card.text("en", "bot.caption_only") in tg.sent()[-1]["text"]


def test_a_long_reply_fits_one_message():
    bot, tg, _app = make()
    bot.send(CHAT, "x" * 5000)
    assert len(tg.sent()[0]["text"]) == 4096


def test_one_bad_update_does_not_stop_the_loop():
    class Stop(Exception):
        pass

    class Scripted(FakeTelegram):
        def __init__(self):
            super().__init__()
            self.batches = [[{"update_id": 5, "message": {}}, message("/help")]]
            self.offsets = []

        def call(self, method, http_timeout=30, **params):
            if method != "getUpdates":
                return super().call(method, **params)
            self.offsets.append(params["offset"])
            if not self.batches:
                raise Stop
            return self.batches.pop(0)

    tg = Scripted()
    bot = Bot(tg, FakeApp(), allowed=None, state=State(), log=lambda _l: None)
    bot.handle = lambda u, real=bot.handle: (_ for _ in ()).throw(KeyError()) if u["update_id"] == 5 else real(u)
    with pytest.raises(Stop):
        bot.run()
    assert tg.sent() and tg.offsets == [0, 2]


def test_the_token_never_appears_in_an_error():
    api = Telegram("123:SECRET", base="http://127.0.0.1:9")
    with pytest.raises(ApiError) as caught:
        api.call("getMe", http_timeout=2)
    assert "SECRET" not in str(caught.value)
    assert caught.value.__cause__ is None and caught.value.__suppress_context__


def test_allow_list_parsing():
    assert parse_allowed("*") is None
    assert parse_allowed("") == set()
    assert parse_allowed(" 12, 34 ") == {12, 34}


def test_every_language_has_every_bot_string_without_exclamation_marks():
    import json

    table = json.loads(card.BOT_STRINGS.read_text(encoding="utf-8"))
    assert set(table) == set(card.LANGS)
    for lang in card.LANGS:
        assert set(table[lang]) == set(table["en"])
        assert not any("!" in v for v in table[lang].values())
