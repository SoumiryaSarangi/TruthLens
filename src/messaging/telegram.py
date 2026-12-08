"""The Telegram bot (route D in docs/MESSAGING.md), by long polling: outbound calls only, nothing to expose.

The bot is a client of the running app. It checks a message offline first and then, where the web page would offer
"Look this up online", looks that claim up straight away (owner decision, 2026-12-08: in chat the look-up is on by
default; `/offline` turns it off and the web page keeps its button). Only message IDs and timings are logged, never
text; the bot token is never logged and never put in an error.
"""

from __future__ import annotations

import json
import secrets
import time
import urllib.error
import urllib.request
from collections import OrderedDict, deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

from messaging import card

MAX_CHARS = 4000          # the app's own limit (FR-1)
MAX_REPLY = 4096          # Telegram's limit for one message
PER_MINUTE = 8
PER_DAY = 200
PENDING_BUTTONS = 200     # texts kept in memory for "Check it anyway"; gone on restart


class ApiError(Exception):
    """A failed HTTP call. Carries no URL, because Telegram URLs contain the token."""

    def __init__(self, code: int | None, description: str, retry_after: int = 0):
        super().__init__(f"{code}: {description}")
        self.code = code
        self.retry_after = retry_after


def _post_json(url: str, payload: dict[str, Any] | None, timeout: float) -> Any:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            return json.load(res)
    except urllib.error.HTTPError as exc:
        try:
            body = json.load(exc)
        except ValueError:
            body = {}
        raise ApiError(exc.code, str(body.get("description") or exc.reason),
                       int((body.get("parameters") or {}).get("retry_after") or 0)) from None
    except (OSError, ValueError) as exc:        # refused, timed out, not JSON
        raise ApiError(None, type(exc).__name__) from None


class Telegram:
    def __init__(self, token: str, base: str = "https://api.telegram.org"):
        self._url = f"{base}/bot{token}"

    def call(self, method: str, http_timeout: float = 30, **params: Any) -> Any:
        body = _post_json(f"{self._url}/{method}", params, http_timeout)
        return body.get("result")


class App:
    """The running TruthLens server."""

    def __init__(self, base: str = "http://127.0.0.1:8000"):
        self.base = base.rstrip("/")

    def version(self) -> dict[str, Any]:
        return _post_json(f"{self.base}/version", None, 30)

    def verify(self, text: str, *, live: bool = False, force: bool = False) -> dict[str, Any]:
        payload = {"text": text, "include_trace": False, "live_search": live, "force_claim": force}
        return _post_json(f"{self.base}/verify", payload, 180)


class State:
    """Who turned the look-up off, and who has seen the welcome. Survives a restart, so a "/offline" is kept."""

    def __init__(self, path: Path | None = None):
        self.path = path
        self.offline: set[int] = set()
        self.greeted: set[int] = set()
        if path and path.is_file():
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.offline = set(saved.get("offline", []))
            self.greeted = set(saved.get("greeted", []))

    def save(self) -> None:
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({"offline": sorted(self.offline), "greeted": sorted(self.greeted)}),
                                 encoding="utf-8")


def parse_allowed(value: str) -> set[int] | None:
    """`*` -> None (anyone). Otherwise the listed chat IDs; empty means nobody."""
    items = [v.strip() for v in (value or "").split(",") if v.strip()]
    if "*" in items:
        return None
    return {int(v) for v in items}


class Bot:
    def __init__(self, api: Telegram, app: App, *, allowed: set[int] | None, state: State,
                 clock: Callable[[], float] = time.monotonic, log: Callable[[str], None] = print):
        self.api, self.app, self.allowed, self.state = api, app, allowed, state
        self.clock, self.log = clock, log
        self.hits: dict[int, deque[float]] = {}
        self.pending: OrderedDict[str, tuple[int, str]] = OrderedDict()
        self._version: dict[str, Any] | None = None

    # --- plumbing ---------------------------------------------------------------------------

    def version(self) -> dict[str, Any]:
        """`/version`, read once: the confidence bands and whether this server may search online."""
        if self._version is None:
            self._version = self.app.version()
        return self._version

    def limited(self, chat: int) -> bool:
        now = self.clock()
        q = self.hits.setdefault(chat, deque())
        while q and now - q[0] > 86400:
            q.popleft()
        if len(q) >= PER_DAY or sum(now - t < 60 for t in q) >= PER_MINUTE:
            return True
        q.append(now)
        return False

    def send(self, chat: int, body: str, *, reply_to: int | None = None, button: tuple[str, str] | None = None) -> None:
        params: dict[str, Any] = {"chat_id": chat, "text": body if len(body) <= MAX_REPLY else body[: MAX_REPLY - 1] + "…",
                                  "link_preview_options": {"is_disabled": True}}
        if reply_to is not None:
            params["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        if button:
            params["reply_markup"] = {"inline_keyboard": [[{"text": button[0], "callback_data": button[1]}]]}
        self.api.call("sendMessage", **params)

    # --- updates ----------------------------------------------------------------------------

    def handle(self, update: dict[str, Any]) -> None:
        if "callback_query" in update:
            self.on_button(update["callback_query"])
        elif "message" in update:
            self.on_message(update["message"])

    def admit(self, chat: int, lang: str) -> bool:
        limited = self.limited(chat)
        if self.allowed is not None and chat not in self.allowed:
            if not limited:
                self.log(f"refused chat {chat} (not in MSG_ALLOWED)")
                self.send(chat, card.text(lang, "bot.not_allowed", id=chat))
            return False
        if limited:
            # Said once per burst, then silence: replying to every message would be the flood.
            if sum(self.clock() - t < 60 for t in self.hits[chat]) == PER_MINUTE:
                self.hits[chat].append(self.clock())
                self.send(chat, card.text(lang, "bot.too_fast"))
            return False
        return True

    def on_message(self, msg: dict[str, Any]) -> None:
        chat = msg.get("chat") or {}
        if chat.get("type") != "private":
            return
        cid, mid = chat["id"], msg["message_id"]
        code = ((msg.get("from") or {}).get("language_code") or "en")[:2]
        lang = code if code in card.LANGS else "en"
        if not self.admit(cid, lang):
            return

        raw = (msg.get("text") or msg.get("caption") or "").strip()
        command = raw.split()[0].split("@")[0].lower() if raw.startswith("/") else ""
        first = cid not in self.state.greeted
        if first:
            self.state.greeted.add(cid)
            self.state.save()
        if command in ("/offline", "/online"):
            (self.state.offline.add if command == "/offline" else self.state.offline.discard)(cid)
            self.state.save()
            self.send(cid, card.text(lang, "bot.offline_on" if command == "/offline" else "bot.online_on"))
            return
        # The welcome says what is sent where, so it comes before the first look-up.
        if first or command in ("/start", "/help"):
            self.send(cid, card.text(lang, "bot.welcome"))
        if command:
            return
        if not raw:
            self.send(cid, card.text(lang, "bot.not_text"), reply_to=mid)
            return
        if len(raw) > MAX_CHARS:
            self.send(cid, card.text(lang, "too_long"), reply_to=mid)
            return
        media = "text" not in msg
        self.check(cid, raw, reply_to=mid, lang=lang, note="bot.caption_only" if media else None)

    def on_button(self, query: dict[str, Any]) -> None:
        self.api.call("answerCallbackQuery", callback_query_id=query["id"])
        msg = query.get("message") or {}
        cid = (msg.get("chat") or {}).get("id")
        code = ((query.get("from") or {}).get("language_code") or "en")[:2]
        lang = code if code in card.LANGS else "en"
        if cid is None or not self.admit(cid, lang):
            return
        owner, original = self.pending.pop(str(query.get("data", "")), (None, ""))
        if owner != cid:
            self.send(cid, card.text(lang, "bot.button_expired"))
            return
        self.check(cid, original, reply_to=None, lang=lang, force=True)

    def check(self, chat: int, message: str, *, reply_to: int | None, lang: str, force: bool = False,
              note: str | None = None) -> None:
        started = self.clock()
        self.api.call("sendChatAction", chat_id=chat, action="typing")
        try:
            version = self.version()
            body = self.app.verify(message, force=force)
        except ApiError as exc:
            self.log(f"chat {chat}: app unavailable ({exc.code})")
            self.send(chat, card.text(lang, "error_server"), reply_to=reply_to)
            return

        inp, results = body.get("input") or {}, body.get("results") or []
        if inp.get("lang") == "other" or not results:
            self.send(chat, card.text(lang, "unsupported"), reply_to=reply_to)
            return

        live_enabled = bool((version.get("config") or {}).get("live_search"))
        bands = version.get("confidence_bands")
        offline = chat in self.state.offline
        for result in results:
            if force:
                result["_forced"] = True
            shown, shown_inp, extra = result, inp, []
            if card.needs_live(result, live_enabled=live_enabled, bands=bands):
                if offline:
                    extra.append(card.text(card.card_lang(inp, lang), "bot.offline_hint"))
                else:
                    self.api.call("sendChatAction", chat_id=chat, action="typing")
                    looked = self.look_up(result, force=force)
                    if looked:
                        shown, shown_inp = looked
                    else:
                        extra.append(card.text(card.card_lang(inp, lang), "live_unavailable"))
            if note:
                extra.append(card.text(card.card_lang(shown_inp, lang), note))
            button = None
            if shown.get("verdict") == "NotAClaim" and shown.get("gate_reason") != "greeting" and not force:
                key = secrets.token_hex(8)
                self.pending[key] = (chat, message)
                while len(self.pending) > PENDING_BUTTONS:
                    self.pending.popitem(last=False)
                button = (card.text(card.card_lang(shown_inp, lang), "plain.check_anyway"), key)
            reply = "\n\n".join([card.render(shown, shown_inp, ui_lang=lang), *extra])
            self.send(chat, reply, reply_to=reply_to, button=button)

        unchecked = len(body.get("unchecked_claims") or [])
        if unchecked:
            key = "unchecked_one" if unchecked == 1 else "unchecked"
            self.send(chat, card.text(card.card_lang(inp, lang), key, n=unchecked))
        self.log(f"chat {chat}: {len(results)} claim(s) answered in {self.clock() - started:.1f} s")

    def look_up(self, before: dict[str, Any], *, force: bool) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """The page's "Look this up online" for one claim. None if no source answered: the offline card stays."""
        try:
            body = self.app.verify(before["claim"]["text"], live=True, force=force)
        except ApiError as exc:
            self.log(f"look-up failed ({exc.code})")
            return None
        result = (body.get("results") or [None])[0]
        if not result or not result.get("live_sources"):
            return None
        if force:
            result["_forced"] = True
        # "Be careful" must not soften to "Hard to say" because the look-up found nothing (app.js searchLive).
        if card.is_careful(card.plain_case(before)):
            result["_careful"] = True
        return result, body.get("input") or {}

    # --- the loop ---------------------------------------------------------------------------

    def run(self, sleep: Callable[[float], None] = time.sleep) -> None:
        self.api.call("deleteWebhook")          # getUpdates is refused while a webhook is set
        offset = 0
        while True:
            try:
                updates = self.api.call("getUpdates", http_timeout=40, timeout=25, offset=offset,
                                        allowed_updates=["message", "callback_query"])
            except ApiError as exc:
                if exc.code in (401, 404):
                    raise
                self.log(f"getUpdates failed ({exc}); retrying")
                sleep(exc.retry_after or 5)
                continue
            for update in updates or []:
                offset = update["update_id"] + 1      # taken before handling: a poisoned update is never retried
                try:
                    self.handle(update)
                except Exception as exc:              # one bad message must not stop the bot
                    self.log(f"update {update['update_id']} failed: {type(exc).__name__}")
