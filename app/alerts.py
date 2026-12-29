"""Telegram: alerts with a snapshot, a retry queue and the "Waan arkay" button.

The queue lives in memory and is copied to the database, so alerts still go out when
the disk is full and are not forgotten when the program restarts. Nothing here can
delay the engine or the siren. The acknowledge button is handled by this code only.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import httpx

from app.db import Database
from app.engine import EngineEvent, EventKind, Level

log = logging.getLogger("fireguard.alerts")
# These loggers write full addresses, and the bot token is part of the address.
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)

BACKOFF_S = (2, 4, 8, 15)
GIVE_UP_S = 24 * 3600
POLL_S = 20
OLD_MESSAGE_S = 300
TEXTS_FILE = Path(__file__).resolve().parent / "static" / "i18n.json"


class Texts:
    """The same translation file as the dashboard."""

    def __init__(self) -> None:
        self._all = json.loads(TEXTS_FILE.read_text(encoding="utf-8"))
        self.language = "so"

    def __call__(self, key: str, **values) -> str:
        text = self._all[self.language].get(key) or self._all["en"].get(key, key)
        return re.sub(r"{(\w+)}", lambda m: str(values.get(m[1], m[0])), text)

    def server(self, text: str) -> str:
        return self._all[self.language]["server"].get(text, text)


class TelegramError(Exception):
    """`code` is safe to show and to log: it never contains the token."""

    def __init__(self, code: str, permanent: bool = False, slow: bool = False, wait: float = 0) -> None:
        super().__init__(code)
        self.code, self.permanent, self.slow, self.wait = code, permanent, slow, wait


class TelegramApi:
    def __init__(self, token: str, address: str = "https://api.telegram.org") -> None:
        self._base = f"{address}/bot{token}/"
        self._client = httpx.Client(timeout=15)

    def __repr__(self) -> str:
        return "TelegramApi(...)"

    def call(self, method: str, data: dict, photo: Optional[bytes] = None, timeout: float = 15):
        fields = {k: json.dumps(v) if isinstance(v, (dict, list)) else v for k, v in data.items()}
        files = {"photo": ("snapshot.jpg", photo, "image/jpeg")} if photo else None
        try:
            reply = self._client.post(self._base + method, data=fields, files=files, timeout=timeout)
            body = reply.json()
        except httpx.TimeoutException as error:
            slow = not isinstance(error, httpx.ConnectTimeout)
            raise TelegramError("no_connection", slow=slow) from None
        except (httpx.HTTPError, OSError, ValueError):
            raise TelegramError("no_connection") from None
        if isinstance(body, dict) and body.get("ok"):
            return body["result"]
        code = reply.status_code
        if code == 429:
            raise TelegramError("busy", wait=float((body.get("parameters") or {}).get("retry_after", 5)))
        if code in (401, 404):
            raise TelegramError("bad_token")
        if code == 409:
            raise TelegramError("conflict")
        if code >= 500:
            raise TelegramError("no_connection")
        description = str(body.get("description", "")).lower() if isinstance(body, dict) else ""
        if "chat not found" in description or code == 403:
            raise TelegramError("not_started", permanent=True)  # the person must press Start, or blocked the bot
        raise TelegramError("refused", permanent=True)

    def close(self) -> None:
        self._client.close()


@dataclass
class Alert:
    contact_id: int
    camera_id: Optional[int]
    event_id: Optional[int]
    kind: str                       # "level", "next_contact", "reminder", "update" or "camera"
    level: str
    text: str
    created_at: float
    photo: Optional[bytes] = None
    button: bool = False
    row_id: Optional[int] = None
    attempts: int = 0
    next_try: float = 0.0           # monotonic
    sending: bool = False
    text_only: bool = False
    label: bool = False             # buttons: real fire or false alarm
    message_id: Optional[int] = None
    sent_with_photo: bool = False

    @property
    def incident(self) -> tuple:
        return self.camera_id, self.event_id


class Alerts:
    def __init__(self, db: Database, api: Optional[TelegramApi], snapshots_dir: Path) -> None:
        self._db = db
        self._api = api
        self._snapshots_dir = snapshots_dir
        self.texts = Texts()
        self.demo = False  # True: every message says first that it is only a test
        self._contacts: list[dict] = []
        self._lock = threading.RLock()
        self._queue: list[Alert] = []
        self._sent: deque[Alert] = deque(maxlen=300)
        self._acknowledged: dict[tuple, str] = {}   # incident -> line to add
        self._strangers: dict[str, dict] = {}       # wrote to the bot, not a contact
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="telegram")
        self._threads: list[threading.Thread] = []
        self.connection = "connecting" if api else "off"
        self.bot_name = ""
        self.last_delivery_s: Optional[float] = None
        # Set by the service:
        self.acknowledge: Callable[[int, int, Level, str], str] = lambda *_: "ended"
        self.on_message: Callable[[dict, str], None] = lambda *_: None
        self.on_label: Callable[[int, str], object] = lambda *_: None

    # -- control

    def start(self) -> None:
        self.reload()
        if self._api is None:
            return
        self._restore()
        for work in (self._dispatch, self._receive):
            thread = threading.Thread(target=work, name=f"telegram {work.__name__}", daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        self._pool.shutdown(wait=False, cancel_futures=True)
        if self._threads:
            self._threads[0].join(timeout=2)  # the receiver may still wait for Telegram; it is a daemon
            self._api.close()

    def reload(self) -> None:
        """Read contacts and language again. They are kept in memory in case the disk fails."""
        contacts = self._db.contacts()
        with self._lock:
            self._contacts = contacts
            self.texts.language = self._db.setting("language", "so")
            for contact in contacts:
                self._strangers.pop(contact["telegram_chat_id"], None)

    def _restore(self) -> None:
        """Alerts that were waiting when the program stopped."""
        for row in self._db.waiting_alerts(time.time() - GIVE_UP_S):
            photo = None
            if row["snapshot_path"]:
                path = self._snapshots_dir / row["snapshot_path"]
                photo = path.read_bytes() if path.is_file() else None
            # No button: that incident was closed at the restart.
            self._queue.append(Alert(row["contact_id"], None, row["event_id"], row["kind"], row["level"],
                                     row["message"], row["created_at"], photo, row_id=row["id"]))

    def info(self) -> dict:
        with self._lock:
            return {"connection": self.connection, "bot_name": self.bot_name, "waiting": len(self._queue),
                    "last_delivery_s": self.last_delivery_s, "strangers": list(self._strangers.values())}

    # -- what to send

    def on_event(self, event: EngineEvent, camera: dict, event_id: Optional[int], started_at: float,
                 photo: Optional[bytes], by: str = "") -> None:
        """Called on the analysis thread: only puts work in the queue."""
        if self._api is None:
            return
        if event.kind == EventKind.ACKNOWLEDGED:
            self._on_acknowledged((camera["id"], event_id), by)
            return
        if event.kind == EventKind.CLOSED or event.level < Level.WARNING:
            return
        if event.kind == EventKind.LEVEL_RAISED:
            self._acknowledged.pop((camera["id"], event_id), None)  # the higher level is not acknowledged
        values = {"camera": camera["name"], "location": camera["location"] or "-",
                  "time": time.strftime("%H:%M:%S", time.localtime(started_at))}
        if event.level == Level.ALARM:
            text = self.texts("alarm.message", **values)
            if event.kind == EventKind.REMINDER:
                text = f"{self.texts('telegram.reminder')}\n\n{text}"
        else:
            text = (f"{self.texts('status.WARNING')}!\n\n{self.texts('warning.message', **values)}\n\n"
                    f"{self.texts('telegram.careful')}")
        kind = {EventKind.LEVEL_RAISED: "level", EventKind.NEXT_CONTACT: "next_contact"}.get(event.kind, "reminder")
        for contact in self._receivers(event.contact_rank):
            self._put(Alert(contact["id"], camera["id"], event_id, kind, event.level.name, text, time.time(),
                            photo, button=True))
        self._wake.set()

    def _receivers(self, rank: Optional[int]) -> list[dict]:
        with self._lock:
            if rank is None or not self._contacts:
                return list(self._contacts)
            return [self._contacts[rank % len(self._contacts)]]  # after the last contact, the first again

    def send_text(self, text: str, camera_id: Optional[int] = None, event_id: Optional[int] = None,
                  level: str = "", kind: str = "update", photo: Optional[bytes] = None,
                  people: Optional[int] = None, contact_id: Optional[int] = None, label: bool = False) -> int:
        """Other messages, to the first `people` contacts (None = all) or to one contact.
        Returns the number of receivers."""
        if self._api is None:
            return 0
        receivers = self._receivers(None)[:people]
        if contact_id is not None:
            receivers = [c for c in receivers if c["id"] == contact_id]
        for contact in receivers:
            self._put(Alert(contact["id"], camera_id, event_id, kind, level, text, time.time(), photo, label=label))
        self._wake.set()
        return len(receivers)

    def _put(self, alert: Alert) -> None:
        if self.demo:
            alert.text = f"{self.texts('telegram.demo')}\n\n{alert.text}"
        with self._lock:
            if alert.kind in ("reminder", "next_contact") and any(
                    a.contact_id == alert.contact_id and a.incident == alert.incident and a.level == alert.level
                    for a in self._queue):
                return  # still waiting for the internet: one message is enough
            self._queue.append(alert)
        try:
            alert.row_id = self._db.add_alert(alert.event_id, alert.contact_id, alert.kind, alert.level,
                                              alert.text, alert.created_at)
        except Exception:
            log.exception("could not save an alert; it is sent anyway")

    def _on_acknowledged(self, incident: tuple, by: str) -> None:
        line = self.texts("telegram.acknowledged", name=by or "dashboard", time=time.strftime("%H:%M:%S"))
        with self._lock:
            if len(self._acknowledged) > 100:
                self._acknowledged.clear()
            self._acknowledged[incident] = line
            # Nobody needs to be woken any more. First messages still go out, without a button.
            for alert in [a for a in self._queue if a.incident == incident and not a.sending
                          and a.kind in ("reminder", "next_contact")]:
                self._finish(alert, "cancelled")
            shown = [a for a in self._sent if a.incident == incident and a.button]
        for alert in shown:
            self._submit(self._mark_acknowledged, alert, line)

    # -- sending

    def _dispatch(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(0.5)
            self._wake.clear()
            now = time.monotonic()
            with self._lock:
                due = [a for a in self._queue if not a.sending and a.next_try <= now]
                due.sort(key=lambda a: (a.level != "ALARM", a.created_at))
                for alert in due:
                    alert.sending = True
            for alert in due:
                self._submit(self._send, alert)

    def _submit(self, work, *args) -> None:
        try:
            self._pool.submit(self._guard, work, *args)
        except RuntimeError:
            pass  # the program is stopping

    @staticmethod
    def _guard(work, *args) -> None:
        try:
            work(*args)
        except Exception:
            log.exception("telegram work failed")

    def _send(self, alert: Alert) -> None:
        with self._lock:
            chat_id = next((c["telegram_chat_id"] for c in self._contacts if c["id"] == alert.contact_id), None)
            line = self._acknowledged.get(alert.incident) if alert.button else None
        if chat_id is None:
            return self._finish(alert, "cancelled")
        if time.time() - alert.created_at > GIVE_UP_S:
            return self._finish(alert, "failed")
        text = f"{alert.text}\n\n{line}" if line else alert.text
        data: dict = {"chat_id": chat_id}
        if alert.button and not line:
            data["reply_markup"] = {"inline_keyboard": [[{
                "text": self.texts("acknowledge"),
                "callback_data": f"ack:{alert.camera_id}:{alert.event_id or 0}:{alert.level}"}]]}
        if alert.label:
            data["reply_markup"] = {"inline_keyboard": [[
                {"text": self.texts(f"events.{short}"), "callback_data": f"label:{alert.event_id}:{label}"}
                for short, label in (("real", "real_fire"), ("false", "false_alarm"))]]}
        photo = None if alert.text_only else alert.photo
        alert.attempts += 1
        try:
            if photo:
                sent = self._api.call("sendPhoto", {**data, "caption": text[:1024]}, photo, timeout=12)
            else:
                sent = self._api.call("sendMessage", {**data, "text": text[:4096]})
        except TelegramError as error:
            return self._not_sent(alert, error, bool(photo))
        except Exception:
            log.exception("sending failed")
            return self._not_sent(alert, TelegramError("no_connection"), bool(photo))
        alert.message_id = sent.get("message_id")
        alert.sent_with_photo = bool(photo)
        alert.photo = None
        self._finish(alert, "sent")
        with self._lock:
            self.last_delivery_s = round(time.time() - alert.created_at, 1)
            self._sent.append(alert)
            late = self._acknowledged.get(alert.incident)
        if late and alert.button and not line:  # acknowledged while this message was on its way
            self._mark_acknowledged(alert, late)

    def _not_sent(self, alert: Alert, error: TelegramError, had_photo: bool) -> None:
        if had_photo and (error.permanent or error.slow) and error.code != "not_started":
            alert.text_only = True  # the words matter most
            wait = 0.0
        elif error.permanent:
            log.warning("telegram did not accept an alert: %s", error.code)
            return self._finish(alert, "failed")
        else:
            wait = error.wait or BACKOFF_S[min(alert.attempts, len(BACKOFF_S)) - 1]
        with self._lock:
            alert.next_try = time.monotonic() + wait
            alert.sending = False
        self._save(alert, "queued")
        self._wake.set()

    def _finish(self, alert: Alert, status: str) -> None:
        with self._lock:
            if alert in self._queue:
                self._queue.remove(alert)
        self._save(alert, status)

    def _save(self, alert: Alert, status: str) -> None:
        if alert.row_id is None:
            return
        try:
            self._db.update_alert(alert.row_id, status=status, attempts=alert.attempts,
                                  sent_at=time.time() if status == "sent" else None)
        except Exception:
            log.exception("could not save the state of an alert")

    def _mark_acknowledged(self, alert: Alert, line: str) -> None:
        """Change the sent message: show who acknowledged, and remove the button."""
        with self._lock:
            chat_id = next((c["telegram_chat_id"] for c in self._contacts if c["id"] == alert.contact_id), None)
        if chat_id is None or alert.message_id is None:
            return
        method, field = ("editMessageCaption", "caption") if alert.sent_with_photo else ("editMessageText", "text")
        for wait in (3, 10, 0):
            try:
                self._api.call(method, {"chat_id": chat_id, "message_id": alert.message_id,
                                        field: f"{alert.text}\n\n{line}"})
                return
            except TelegramError as error:
                if error.permanent or self._stop.wait(max(wait, error.wait)):
                    return

    def send_test(self) -> list[dict]:
        """Send to every contact now and report each result."""
        if self._api is None:
            raise ValueError("Telegram is not set up")
        contacts = self._receivers(None)

        def send(contact: dict) -> dict:
            try:
                self._api.call("sendMessage", {"chat_id": contact["telegram_chat_id"], "text": self.texts("telegram.test")})
                return {"name": contact["name"], "error": ""}
            except TelegramError as error:
                return {"name": contact["name"], "error": error.code}

        return list(self._pool.map(send, contacts))

    # -- receiving

    def _receive(self) -> None:
        offset, failures = 0, 0
        while not self._stop.is_set():
            try:
                if not self.bot_name:
                    self.bot_name = str(self._api.call("getMe", {}).get("username", ""))
                    self._api.call("deleteWebhook", {})
                updates = self._api.call("getUpdates", {
                    "offset": offset, "timeout": POLL_S, "allowed_updates": ["message", "callback_query"],
                }, timeout=POLL_S + 10)
                if failures:  # the internet is back: do not wait for the next retry
                    with self._lock:
                        for alert in self._queue:
                            alert.next_try = 0.0
                    self._wake.set()
                self.connection, failures = "ok", 0
            except TelegramError as error:
                if self._stop.is_set():
                    return
                failures += 1
                if error.code != "busy" and (failures > 1 or error.code != "no_connection"):
                    self.connection = error.code
                self._stop.wait(error.wait or min(2 ** failures, 15))
                continue
            except Exception:
                if self._stop.is_set():
                    return
                log.exception("receiving from telegram failed")
                self._stop.wait(5)
                continue
            for update in updates:
                offset = max(offset, update["update_id"] + 1)
                self._guard(self._handle, update)

    def _contact_for(self, chat: dict) -> Optional[dict]:
        chat_id = str(chat.get("id"))
        with self._lock:
            return next((c for c in self._contacts if c["telegram_chat_id"] == chat_id), None)

    def _handle(self, update: dict) -> None:
        if "callback_query" in update:
            self._handle_button(update["callback_query"])
            return
        message = update.get("message") or {}
        chat = message.get("chat") or {}
        if not chat.get("id"):
            return
        contact = self._contact_for(chat)
        if contact is None:
            # No answer and no action. The owner sees the name in the settings and decides.
            name = " ".join(str(chat.get(k) or "") for k in ("first_name", "last_name")).strip() or chat.get("title")
            with self._lock:
                if len(self._strangers) < 20:
                    self._strangers[str(chat["id"])] = {"name": str(name or "?")[:60], "telegram_chat_id": str(chat["id"])}
            return
        if time.time() - message.get("date", 0) > OLD_MESSAGE_S or not message.get("text"):
            return
        self.on_message(contact, str(message["text"]))

    def _handle_button(self, query: dict) -> None:
        contact = self._contact_for((query.get("message") or {}).get("chat") or {})
        label = re.fullmatch(r"label:(\d+):(real_fire|false_alarm)", str(query.get("data")))
        if contact is not None and label is not None:
            self.on_label(int(label[1]), label[2])
            self._api.call("answerCallbackQuery", {"callback_query_id": query["id"], "text": self.texts("telegram.labelled")})
            return
        match = re.fullmatch(r"ack:(\d+):(\d+):(WARNING|ALARM)", str(query.get("data")))
        if contact is None or match is None:
            return
        result = self.acknowledge(int(match[1]), int(match[2]), Level[match[3]], contact["name"])
        self._api.call("answerCallbackQuery", {
            "callback_query_id": query["id"], "text": self.texts(f"telegram.button.{result}"),
            "show_alert": result == "higher"})
