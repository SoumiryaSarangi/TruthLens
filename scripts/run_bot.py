"""Run the Telegram bot beside the app (docs/MESSAGING.md, route D). Any shell:

    .venv\Scripts\python.exe scripts\run_bot.py --check      token, allow-list and app: is everything ready?
    .venv\Scripts\python.exe scripts\run_bot.py              run it (Ctrl+C stops it)
    .venv\Scripts\python.exe scripts\run_bot.py --try "..."  show the reply here; no Telegram, no token

Settings come from the environment or the git-ignored `.env`: TELEGRAM_BOT_TOKEN, MSG_ALLOWED (chat IDs, comma
separated, or * for anyone) and TRUTHLENS_URL (default http://127.0.0.1:8000). Start the app first.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from messaging.telegram import ApiError, App, Bot, State, Telegram, parse_allowed  # noqa: E402

SETTINGS = ("TELEGRAM_BOT_TOKEN", "MSG_ALLOWED", "TRUTHLENS_URL")
STATE = ROOT / "data" / "private" / "telegram_state.json"


def settings(dotenv: Path = ROOT / ".env") -> dict[str, str]:
    found: dict[str, str] = {}
    if dotenv.is_file():
        for line in dotenv.read_text(encoding="utf-8-sig").splitlines():
            name, sep, value = line.partition("=")
            if sep and name.strip() in SETTINGS:
                found[name.strip()] = value.strip().strip("'\"")
    return found | {k: os.environ[k] for k in SETTINGS if os.environ.get(k)}


def log(line: str) -> None:
    print(f"{time.strftime('%H:%M:%S')} {line}", flush=True)


class Console:
    """Stands in for Telegram in --try: prints what would be sent."""

    def call(self, method: str, http_timeout: float = 30, **params):
        if method == "sendMessage":
            keys = params.get("reply_markup", {}).get("inline_keyboard", [])
            print("\n--- bot ---\n" + params["text"] + "".join(f"\n[ {b['text']} ]" for row in keys for b in row))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--try", dest="try_text", metavar="TEXT", action="append")
    ap.add_argument("--offline", action="store_true", help="with --try: as a reader who sent /offline")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    cfg = settings()
    app = App(cfg.get("TRUTHLENS_URL") or "http://127.0.0.1:8000")

    try:
        version = app.version()
    except ApiError:
        log(f"the app is not answering at {app.base}. Start it first: scripts/serve.py")
        return 1

    if args.try_text:
        state = State()
        state.greeted.add(1)
        if args.offline:
            state.offline.add(1)
        bot = Bot(Console(), app, allowed=None, state=state, log=log)
        for i, text in enumerate(args.try_text):
            print(f"\n=== sent: {text}")
            bot.handle({"message": {"message_id": i, "chat": {"id": 1, "type": "private"}, "text": text}})
        return 0

    token = cfg.get("TELEGRAM_BOT_TOKEN")
    if not token:
        log("TELEGRAM_BOT_TOKEN is not set. Create a bot with @BotFather and put the token in .env")
        return 1
    try:
        allowed = parse_allowed(cfg.get("MSG_ALLOWED", ""))
    except ValueError:
        log("MSG_ALLOWED must be chat IDs separated by commas, or *")
        return 1
    api = Telegram(token)
    try:
        me = api.call("getMe")
    except ApiError as exc:
        log(f"Telegram refused or is unreachable ({exc}). Check the token and the connection.")
        return 1

    live = bool((version.get("config") or {}).get("live_search"))
    who = "anyone" if allowed is None else f"{len(allowed)} chat(s)" if allowed else "nobody yet"
    log(f"bot @{me['username']}  |  app {app.base}  |  online look-up {'on' if live else 'OFF'}  |  answers {who}")
    if not allowed and allowed is not None:
        log("message the bot once: it replies with your ID. Add it to MSG_ALLOWED in .env and restart the bot.")
    if args.check:
        return 0

    log(f"open https://t.me/{me['username']} and press Start. Ctrl+C stops the bot.")
    try:
        Bot(api, app, allowed=allowed, state=State(STATE), log=log).run()
    except KeyboardInterrupt:
        log("stopped")
        return 0
    except ApiError as exc:
        log(f"stopped: Telegram says {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
