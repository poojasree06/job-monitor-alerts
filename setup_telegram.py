"""One-time Telegram setup. Run: python setup_telegram.py

Asks for the bot token (hidden while you paste), finds your chat ID, saves both to .env in this
folder and sends you a test message. The token is never printed.
"""
import getpass
import re
import time
from pathlib import Path

import requests

ENV_FILE = Path(__file__).with_name(".env")
WAIT_SECONDS = 120


def call(token: str, method: str, **params):
    """Calls the Telegram API. Errors never include the URL, because it contains the token."""
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/{method}", json=params, timeout=40)
        data = r.json()
    except (requests.RequestException, ValueError) as e:
        raise SystemExit(f"Could not reach Telegram ({type(e).__name__}). Check your internet and retry.") from None
    if not data.get("ok"):
        raise SystemExit(f"Telegram said: {data.get('description', 'unknown error')}")
    return data["result"]


def find_chat(token: str):
    """Waits for a private message to the bot and returns its chat, once you confirm it's yours."""
    offset, deadline = 0, time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        for update in call(token, "getUpdates", offset=offset, timeout=20):
            offset = update["update_id"] + 1
            chat = (update.get("message") or {}).get("chat") or {}
            if chat.get("type") != "private":
                continue
            name = " ".join(p for p in [chat.get("first_name"), chat.get("last_name")] if p)
            if input(f"Got a message from {name}. Is that you? (y/n) ").strip().lower().startswith("y"):
                return chat
    raise SystemExit("No message arrived. Send your bot any message, then run this again.")


def save_env(token: str, chat_id) -> None:
    keep = []
    if ENV_FILE.exists():
        keep = [line for line in ENV_FILE.read_text(encoding="utf-8").splitlines()
                if not line.startswith(("TELEGRAM_BOT_TOKEN=", "TELEGRAM_CHAT_ID="))]
    keep += [f"TELEGRAM_BOT_TOKEN={token}", f"TELEGRAM_CHAT_ID={chat_id}"]
    ENV_FILE.write_text("\n".join(keep) + "\n", encoding="utf-8")


def main():
    token = getpass.getpass("Paste the bot token from @BotFather (it stays hidden), then press Enter: ").strip()
    if not re.fullmatch(r"\d+:[\w-]{30,}", token):
        raise SystemExit("That doesn't look like a bot token. It should look like 123456789:AAE...")
    bot = call(token, "getMe")
    print(f"Token works. Now open https://t.me/{bot['username']} , tap Start and send it any message.")
    chat = find_chat(token)
    save_env(token, chat["id"])
    call(token, "sendMessage", chat_id=chat["id"], text="Your job alerts bot is connected.")
    print("Done. Check your phone for a test message.")


if __name__ == "__main__":
    main()
