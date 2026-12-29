"""Delete the bot's own Telegram messages sent since a moment, from the phones of all contacts.

    python scripts/delete_private_alerts.py "2026-12-29 22:08"

Telegram does not list old messages, so each recent message is forwarded without a sound to the first
contact only, to read its date, and that copy is deleted at once. Telegram allows this for 48 hours.
"""
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.alerts import TelegramApi, TelegramError  # noqa: E402

LOOK_BACK = 400  # message numbers


def clean(api, owner: str, contacts: list[dict], since: float) -> tuple[dict, list]:
    """-> number of deleted messages of each contact, and what could not be deleted."""
    def call(method, **data):
        for _ in range(6):
            try:
                return api.call(method, data)
            except TelegramError as error:
                if error.permanent:
                    return None
                if error.code not in ("busy", "no_connection"):
                    raise
                time.sleep(error.wait + 1)
        raise TelegramError("no_connection")

    me = call("getMe")["id"]
    probe = call("sendMessage", chat_id=owner, text="...", disable_notification=True)
    if not probe:
        raise TelegramError("not_started")
    call("deleteMessage", chat_id=owner, message_id=probe["message_id"])
    deleted, failed, older = {c["name"]: 0 for c in contacts}, [], 0
    for number in range(probe["message_id"] - 1, max(0, probe["message_id"] - 1 - LOOK_BACK), -1):
        for contact in contacts:
            chat = contact["telegram_chat_id"]
            copy = call("forwardMessage", chat_id=owner, from_chat_id=chat, message_id=number, disable_notification=True)
            if not copy:
                continue  # that number belongs to another chat, or is already deleted
            call("deleteMessage", chat_id=owner, message_id=copy["message_id"])
            origin = copy.get("forward_origin") or {}
            if (origin.get("sender_user") or {}).get("id") != me:
                continue
            if origin["date"] < since:
                older += 1
            elif call("deleteMessage", chat_id=chat, message_id=number):
                deleted[contact["name"]] += 1
                print("  tirtiray / deleted:", contact["name"], datetime.fromtimestamp(origin["date"]).strftime("%H:%M:%S"), flush=True)
            else:
                failed.append((contact["name"], number))
        if older >= 3:
            break
    return deleted, failed


def main() -> int:
    from app.config import load_config
    from app.db import Database

    since = datetime.strptime(sys.argv[1], "%Y-%m-%d %H:%M").timestamp()
    config = load_config()
    if not config.telegram_token:
        print("TELEGRAM_BOT_TOKEN .env kuma jiro.")
        return 1
    contacts = Database(config.data_dir / "fireguard.db").contacts()
    owner = contacts[0]
    print(f"Fariimaha bot-ka laga bilaabo {sys.argv[1]} waa la tirtirayaa: {', '.join(c['name'] for c in contacts)}.")
    try:
        deleted, failed = clean(TelegramApi(config.telegram_token), owner["telegram_chat_id"], contacts, since)
    except TelegramError as error:
        print("Ma dhammaan. Mar kale isku day. Sababta:", error.code)
        return 1
    print("\nLa tirtiray:", ", ".join(f"{name} {n}" for name, n in deleted.items()))
    if failed:
        print("Lama tirtiri karin:", len(failed), "- gacanta ka tirtir.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
