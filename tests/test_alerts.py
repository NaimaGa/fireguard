"""Telegram alerts against a small fake Telegram server on this computer."""

import json
import logging
import re
import sqlite3
import threading
import time
from email import message_from_bytes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

import pytest
from fastapi.testclient import TestClient

from app import alerts as alerts_module
from app import service as service_module
from app.alerts import TelegramApi
from app.config import Config, ConfigError, load_config
from app.db import Database
from app.engine import EngineConfig
from app.main import create_app
from app.service import Service
from tests.test_app import PASSWORD, Site, add, state
from tests.test_camera import FakeDetector, wait_for

TOKEN = "123456:" + "SecretSecretSecretSecret"
NAIMA, ALI, STRANGER = "11", "22", "99"


class FakeTelegram:
    def __init__(self):
        self.down = False            # like no internet
        self.slow_photos = False
        self.answers = {}            # chat id -> (status, body) instead of success
        self.calls = []              # (method, fields, photo or None)
        self.updates = []
        self.next_id = 100
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                if fake.down:
                    self.connection.close()
                    return
                status, reply = fake.answer(self.path, self.headers["Content-Type"] or "", body)
                data = json.dumps(reply).encode()
                try:
                    self.send_response(status)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.address = f"http://127.0.0.1:{self.server.server_port}"

    def answer(self, path, content_type, body):
        token, method = re.fullmatch(r"/bot([^/]+)/(\w+)", path).groups()
        if token != TOKEN:
            return 401, {"ok": False, "description": "Unauthorized"}
        photo = None
        if content_type.startswith("multipart"):
            parts = message_from_bytes(b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + body).get_payload()
            fields = {}
            for part in parts:
                name = part.get_param("name", header="content-disposition")
                if name == "photo":
                    photo = part.get_payload(decode=True)
                else:
                    fields[name] = part.get_payload(decode=True).decode()
        else:
            fields = {k: v[0] for k, v in parse_qs(body.decode()).items()}
        if method == "getMe":
            return 200, {"ok": True, "result": {"username": "test_bot"}}
        if method == "getUpdates":
            for _ in range(10):
                ready = [u for u in self.updates if u["update_id"] >= int(fields["offset"])]
                if ready:
                    break
                time.sleep(0.02)
            return 200, {"ok": True, "result": ready}
        if photo and self.slow_photos:
            time.sleep(1.5)
        if fields.get("chat_id") in self.answers:
            return self.answers[fields["chat_id"]]
        self.calls.append((method, fields, photo))
        self.next_id += 1
        return 200, {"ok": True, "result": {"message_id": self.next_id}}

    def messages(self, chat_id):
        return [(m, f, p) for m, f, p in self.calls if m in ("sendPhoto", "sendMessage") and f["chat_id"] == chat_id]

    def words(self, chat_id):
        return [f.get("caption") or f["text"] for _, f, _ in self.messages(chat_id)]

    def write(self, chat_id, text, age=0, name="Qof"):
        self.updates.append({"update_id": len(self.updates) + 1, "message": {
            "chat": {"id": int(chat_id), "first_name": name}, "date": time.time() - age, "text": text}})

    def press(self, chat_id, data):
        self.updates.append({"update_id": len(self.updates) + 1, "callback_query": {
            "id": str(len(self.updates)), "data": data, "message": {"chat": {"id": int(chat_id)}}}})

    def button(self, chat_id, index=-1):
        return json.loads(self.messages(chat_id)[index][1]["reply_markup"])["inline_keyboard"][0][0]


@pytest.fixture
def telegram():
    fake = FakeTelegram()
    yield fake
    fake.server.shutdown()


@pytest.fixture
def client(tmp_path, telegram, monkeypatch):
    monkeypatch.setattr(alerts_module, "BACKOFF_S", (0.3,))
    site = Site(tmp_path)
    site.service = Service(site.db, tmp_path, FakeDetector, site.camera, analyze_fps=20,
                           telegram=TelegramApi(TOKEN, telegram.address))
    with TestClient(create_app(site.service, Config(PASSWORD))) as client:
        client.post("/api/login", json={"password": PASSWORD})
        client.put("/api/contacts", json=[{"name": "Naima", "telegram_chat_id": NAIMA},
                                          {"name": "Ali", "telegram_chat_id": ALI}])
        client.site = site
        yield client


def engine(client, **config):
    client.site.service.monitor.set_engine_config(EngineConfig(**config))


ONLY_WARNING = {"fire_alarm_ratio": 1.0, "fire_alarm_window_s": 60, "growth_ratio": 100}


# ----------------------------------------------------------------- alerts

def test_alarm_goes_to_everyone_with_picture_and_exact_text(client, telegram):
    camera_id = add(client)
    client.site.pixel["0"] = 255
    assert wait_for(lambda: state(client)["level"] == "ALARM", 10)
    assert wait_for(lambda: any("DAB!" in w for w in telegram.words(ALI)), 5)
    assert wait_for(lambda: len(telegram.words(NAIMA)) == 2, 5)         # each contact has a separate queue
    assert [w[:4] for w in telegram.words(NAIMA)] == ["Dign", "DAB!"]   # early warning, then alarm
    assert len(telegram.words(ALI)) == 1                               # the warning was not for Ali
    method, fields, photo = telegram.messages(ALI)[0]
    assert method == "sendPhoto" and photo[:2] == b"\xff\xd8"
    assert re.fullmatch(r"DAB! Kaamirada: Jikada\. Goobta: Dabaqa 1\. Waqtiga: \d\d:\d\d:\d\d\. "
                        r"Dadka ka saar goobta, kadibna wac dab-damiska\.", fields["caption"])
    button = telegram.button(ALI)
    assert button["text"] == "Waan arkay"

    telegram.press(ALI, button["callback_data"])
    assert wait_for(lambda: state(client)["acknowledged"])
    event = client.get("/api/events").json()[0]
    assert event["acknowledged_by"] == "Ali" and event["camera_id"] == camera_id
    # Every message shows who it was, and has no button any more.
    assert wait_for(lambda: sum(m == "editMessageCaption" for m, *_ in telegram.calls) == 3)
    edit = next(f for m, f, _ in telegram.calls if m == "editMessageCaption")
    assert "✔ Ali ayaa arkay" in edit["caption"] and "reply_markup" not in edit
    assert client.get("/api/telegram").json()["last_delivery_s"] < 5


def test_warning_goes_down_the_list_and_starts_again(client, telegram):
    add(client)
    engine(client, next_contact_s=1, **ONLY_WARNING)
    client.site.pixel["0"] = 255
    assert wait_for(lambda: len(telegram.words(NAIMA)) >= 2 and len(telegram.words(ALI)) >= 1, 12)
    assert state(client)["level"] == "WARNING"
    client.post(f"/api/cameras/{state(client)['id']}/acknowledge", json={})
    time.sleep(0.5)
    count = len(telegram.calls)
    time.sleep(1.5)
    assert len(telegram.calls) == count


def test_demo_messages_say_that_they_are_a_test(client, telegram):
    client.site.service.alerts.demo = True
    add(client)
    client.site.pixel["0"] = 255
    assert wait_for(lambda: telegram.words(ALI), 10)
    assert all(w.startswith("TIJAABO KELIYA.") for w in telegram.words(NAIMA) + telegram.words(ALI))


def test_reminders_until_acknowledged(client, telegram):
    add(client)
    engine(client, reminder_s=1)
    client.site.pixel["0"] = 255
    assert wait_for(lambda: sum("XUSUUSIN" in w for w in telegram.words(ALI)) >= 2, 15)


# --------------------------------------------------------------- the button

def test_old_buttons_cannot_silence_a_new_alarm(client, telegram):
    camera_id = add(client)
    engine(client, clear_s=1)
    client.site.pixel["0"] = 255
    assert wait_for(lambda: len(telegram.messages(ALI)) == 1, 10)
    warning, alarm = telegram.button(NAIMA, 0)["callback_data"], telegram.button(ALI)["callback_data"]

    def answers():
        return [f["text"] for m, f, _ in telegram.calls if m == "answerCallbackQuery"]

    telegram.press(NAIMA, warning)  # the early warning, but it is an ALARM now
    assert wait_for(lambda: len(answers()) == 1)
    assert "sii xumaatay" in answers()[0] and not state(client)["acknowledged"]

    telegram.press(NAIMA, alarm)
    assert wait_for(lambda: state(client)["acknowledged"])
    telegram.press(ALI, alarm)
    assert wait_for(lambda: "Hore ayaa loo aqbalay." in answers())
    client.site.pixel["0"] = 0
    assert wait_for(lambda: state(client)["level"] == "NORMAL", 10)
    client.site.pixel["0"] = 255
    assert wait_for(lambda: state(client)["level"] == "ALARM", 10)
    telegram.press(NAIMA, alarm)    # from the first fire
    assert wait_for(lambda: "Dhacdadan way dhammaatay." in answers())
    assert not state(client)["acknowledged"] and state(client)["id"] == camera_id


def test_strangers_can_do_nothing(client, telegram):
    camera_id = add(client)
    client.site.pixel["0"] = 255
    assert wait_for(lambda: len(telegram.messages(ALI)) == 1, 10)
    telegram.press(STRANGER, telegram.button(ALI)["callback_data"])
    telegram.write(STRANGER, "/start", name="<b>Qof</b>")
    telegram.press(NAIMA, f"ack:{camera_id}:0:ALARM; drop")
    assert wait_for(lambda: client.get("/api/telegram").json()["strangers"])
    time.sleep(0.5)
    assert not state(client)["acknowledged"]
    assert telegram.messages(STRANGER) == []
    [person] = client.get("/api/telegram").json()["strangers"]
    assert person == {"name": "<b>Qof</b>", "telegram_chat_id": STRANGER}
    client.put("/api/contacts", json=[person])
    assert client.get("/api/telegram").json()["strangers"] == []


def test_a_contact_who_writes_gets_the_status(client, telegram):
    add(client)
    assert wait_for(lambda: state(client)["label"] == "NORMAL")
    telegram.write(NAIMA, "hello", age=3600)  # from before the start
    telegram.write(NAIMA, "Maxaa ka dhacay jikada?")
    assert wait_for(lambda: telegram.words(NAIMA))
    time.sleep(0.3)
    assert len(telegram.words(NAIMA)) == 1 and "Jikada: Caadi" in telegram.words(NAIMA)[0]


# ----------------------------------------------------------------- failures

def test_no_internet_alerts_wait_and_the_siren_works(client, telegram):
    telegram.down = True
    add(client)
    engine(client, reminder_s=0.5)
    client.site.pixel["0"] = 255
    assert wait_for(lambda: state(client)["level"] == "ALARM", 10)
    assert client.get("/api/state").json()["sound"] == "siren"
    assert wait_for(lambda: client.get("/api/state").json()["telegram"] == "no_connection", 15)
    time.sleep(2)
    assert client.get("/api/telegram").json()["waiting"] == 3   # not one more for every reminder
    telegram.down = False
    assert wait_for(lambda: any(w.startswith("DAB!") for w in telegram.words(ALI)), 5)
    assert telegram.messages(ALI)[0][2]                         # the picture is still there
    assert wait_for(lambda: client.get("/api/state").json()["telegram"] == "ok", 35)


def test_waiting_alerts_survive_a_restart(tmp_path, telegram):
    db = Database(tmp_path / "a.db")
    db.replace_contacts([{"name": "Naima", "telegram_chat_id": NAIMA}])
    event = db.add_event(db.add_camera("a", "", "0", False, []), "ALARM", time.time(), 0.5)
    for age, text in ((60, "recent"), (2 * 86400, "too old")):
        db.add_alert(event, 1, "level", "ALARM", text, time.time() - age)
    service = Service(db, tmp_path, FakeDetector, telegram=TelegramApi(TOKEN, telegram.address))
    service.start()
    assert wait_for(lambda: telegram.words(NAIMA) == ["recent"])
    assert wait_for(lambda: db._all("SELECT status, attempts FROM alerts WHERE id = 1") == [{"status": "sent", "attempts": 1}])
    service.stop()


def test_slow_picture_is_replaced_by_words(client, telegram, monkeypatch):
    call = client.site.service.alerts._api.call
    monkeypatch.setattr(client.site.service.alerts._api, "call",
                        lambda m, d, p=None, timeout=15: call(m, d, p, 0.5 if p else timeout))
    telegram.slow_photos = True
    add(client)
    client.site.pixel["0"] = 255
    assert wait_for(lambda: any(m == "sendMessage" and "DAB!" in f["text"] for m, f, _ in telegram.messages(ALI)), 12)


def test_one_blocked_contact_does_not_stop_the_other(client, telegram):
    telegram.answers[NAIMA] = 403, {"ok": False, "description": "Forbidden: bot was blocked by the user"}
    add(client)
    client.site.pixel["0"] = 255
    assert wait_for(lambda: telegram.words(ALI), 10)
    assert wait_for(lambda: client.get("/api/telegram").json()["waiting"] == 0)
    results = client.post("/api/telegram/test").json()
    assert results == [{"name": "Naima", "error": "not_started"}, {"name": "Ali", "error": ""}]


def test_busy_server_is_obeyed(client, telegram):
    telegram.answers[ALI] = 429, {"ok": False, "parameters": {"retry_after": 1}}
    add(client)
    client.site.pixel["0"] = 255
    assert wait_for(lambda: telegram.words(NAIMA), 10)
    time.sleep(1)
    telegram.answers.clear()
    assert wait_for(lambda: telegram.words(ALI), 5)


def test_alerts_go_out_when_the_database_fails(client, telegram, monkeypatch):
    add(client)

    def broken(*_, **__):
        raise sqlite3.OperationalError("disk is full")

    for name in ("add_event", "add_alert", "update_alert", "update_event"):
        monkeypatch.setattr(client.site.db, name, broken)
    client.site.pixel["0"] = 255
    assert wait_for(lambda: any("DAB!" in w for w in telegram.words(ALI)), 12)
    telegram.press(ALI, telegram.button(ALI)["callback_data"])
    assert wait_for(lambda: state(client)["acknowledged"])


def test_camera_that_stops_seeing_is_reported(client, telegram, monkeypatch):
    monkeypatch.setattr(service_module, "CAMERA_NOTICE_AFTER_S", 1.0)
    camera_id = add(client, "/no/such/file.mp4")
    assert wait_for(lambda: telegram.words(NAIMA), 8)
    assert "Kaamiradu ma shaqaynayso: Jikada" in telegram.words(NAIMA)[0]
    assert "faylka lama helin" in telegram.words(NAIMA)[0]
    assert telegram.words(ALI) == []
    client.put(f"/api/cameras/{camera_id}", json={"source": "0"})
    assert wait_for(lambda: len(telegram.words(NAIMA)) == 2, 8)
    assert "mar kale way shaqaynaysaa" in telegram.words(NAIMA)[1]


# ------------------------------------------------------------------- token

def test_token_never_appears(tmp_path, telegram, caplog, capfd, monkeypatch):
    caplog.set_level(logging.DEBUG)
    api = TelegramApi(TOKEN, telegram.address)
    db = Database(tmp_path / "a.db")
    db.replace_contacts([{"name": "Naima", "telegram_chat_id": NAIMA}])
    service = Service(db, tmp_path, FakeDetector, telegram=api)
    with TestClient(create_app(service, Config(PASSWORD, telegram_token=TOKEN))) as client:
        client.post("/api/login", json={"password": PASSWORD})
        service.alerts.send_text("ok")
        assert wait_for(lambda: telegram.words(NAIMA))
        telegram.down = True
        service.alerts.send_text("again")
        time.sleep(1)
        pages = [client.get(p).text for p in ("/api/state", "/api/settings", "/api/telegram")]
    secret = TOKEN.split(":")[1]
    out, err = capfd.readouterr()
    for text in (*pages, out, err, caplog.text, repr(api), repr(Config(PASSWORD, telegram_token=TOKEN))):
        assert secret not in text


def test_wrong_token(tmp_path, telegram):
    service = Service(Database(tmp_path / "a.db"), tmp_path, FakeDetector,
                      telegram=TelegramApi("1:wrong", telegram.address))
    service.start()
    assert wait_for(lambda: service.state()["telegram"] == "bad_token")
    service.stop()


def test_token_format(tmp_path, monkeypatch):
    monkeypatch.setenv("FIREGUARD_PASSWORD", PASSWORD)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    assert load_config(tmp_path / ".env").telegram_token == TOKEN
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "my token")
    with pytest.raises(ConfigError) as error:
        load_config(tmp_path / ".env")
    assert "my token" not in str(error.value)


def test_database_from_phase_5_gets_the_new_columns(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE events (id INTEGER PRIMARY KEY, camera_id INTEGER, highest_level TEXT, started_at REAL, "
                "ended_at REAL, max_confidence REAL, snapshot_path TEXT, acknowledged_at REAL, label TEXT)")
    old.execute("INSERT INTO events (id, camera_id, highest_level, started_at) VALUES (7, 1, 'ALARM', 1)")
    old.commit()
    old.close()
    for _ in range(2):  # also when it is opened again
        db = Database(path)
        assert db._one("SELECT id, acknowledged_by FROM events") == {"id": 7, "acknowledged_by": None}
        db.close()
