"""Database, service, API, login and WebSocket, with simulated cameras and model."""

import contextlib
import json
import re
import sqlite3
import time
import wave
from concurrent.futures import CancelledError
from pathlib import Path

import numpy as np
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.agent.tools import definitions
from app.camera import Camera, Health
from app.config import Config, ConfigError, create_env_file, load_config
from app.db import Database
from app.detector import ModelNotReady
from app.engine import EngineConfig, Level, Sound
from app.main import create_app
from app.service import ENGINE_SETTINGS, Service
from app.sound import LocalSound
from tests.test_camera import FakeCapture, FakeDetector, marked, wait_for

PASSWORD = "correct horse"
SECRET_SOURCE = "rtsp://admin:topsecret@10.0.0.5/live"


class Site:
    """A whole FireGuard with switchable fake cameras."""

    def __init__(self, folder, detector=FakeDetector):
        self.folder = folder
        self.pixel = {}  # source -> 255 for fire, 0 for a quiet room
        self.db = Database(folder / "test.db")
        self.service = Service(self.db, folder, detector, self.camera, analyze_fps=20)
        self.app = create_app(self.service, Config(PASSWORD))

    def camera(self, source):
        return Camera(source, opener=lambda _: FakeCapture(lambda: marked(self.pixel.get(source, 0))()))


@pytest.fixture
def site(tmp_path):
    return Site(tmp_path)


@pytest.fixture
def client(site):
    with TestClient(site.app) as client:
        assert client.post("/api/login", json={"password": PASSWORD}).status_code == 200
        client.site = site
        yield client


def add(client, source="0", **more):
    reply = client.post("/api/cameras", json={"name": "Jikada", "location": "Dabaqa 1", "source": source, **more})
    assert reply.status_code == 201, reply.text
    return reply.json()["id"]


def state(client, index=0):
    return client.get("/api/state").json()["cameras"][index]


def fast(client):
    """Short times, so that the tests do not wait 15 s."""
    client.site.service.monitor.set_engine_config(EngineConfig(clear_s=1, fire_alarm_window_s=1.5,
                                                              fire_warning_window_s=1, watch_window_s=0.5))


# ------------------------------------------------------------------- login

PRIVATE = ["/api/state", "/api/cameras", "/api/cameras/1/live", "/api/events", "/api/events/1",
           "/api/events/1/snapshots/x.jpg", "/api/contacts", "/api/settings"]


def test_nothing_is_visible_without_login(site):
    with TestClient(site.app) as client:
        for path in PRIVATE:
            assert client.get(path).status_code == 401, path
        assert client.post("/api/cameras/1/acknowledge", json={}).status_code == 401
        with client.websocket_connect("/ws") as socket, pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()
        assert closed.value.code == 4401
        assert client.get("/").status_code == 200  # the login page itself


def test_every_api_route_needs_login(site):
    open_paths = {"/api/login", "/api/logout", "/api/session"}
    with TestClient(site.app) as client:
        tried = 0
        for path, methods in api_routes(site.app):
            if path in open_paths:
                continue
            for method in methods:
                url = path.replace("{camera_id}", "1").replace("{event_id}", "1").replace("{name}", "x")
                assert client.request(method, url, json={}).status_code == 401, (method, path)
                tried += 1
        assert tried >= 16


def api_routes(app):
    found, waiting = [], list(app.routes)
    while waiting:
        route = waiting.pop()
        inner = getattr(route, "original_router", None) or getattr(route, "router", None)
        if inner is not None:
            waiting += inner.routes
        elif getattr(route, "methods", None) and route.path.startswith("/api"):
            found.append((route.path, route.methods - {"HEAD"}))
    return found


def test_wrong_password_and_limit(site):
    with TestClient(site.app) as client:
        for _ in range(5):
            assert client.post("/api/login", json={"password": "wrong"}).status_code == 401
        assert client.post("/api/login", json={"password": PASSWORD}).status_code == 429


def test_session_cookie(site, tmp_path):
    with TestClient(site.app) as client:
        header = client.post("/api/login", json={"password": PASSWORD}).headers["set-cookie"].lower()
        assert "httponly" in header and "samesite=strict" in header
        good = client.cookies["fireguard_session"]
        client.cookies.clear()
        expiry, nonce, signature = good.split(".")
        for bad in ("", "x", good[:-1], f"{int(expiry) + 1}.{nonce}.{signature}", f"1.{nonce}.{signature}"):
            client.cookies.set("fireguard_session", bad)
            assert client.get("/api/state").status_code == 401
            client.cookies.clear()
    # The login survives a restart, but not a new password.
    db = Database(tmp_path / "test.db")
    for password, expected in ((PASSWORD, 200), ("another password", 401)):
        app = create_app(Service(db, tmp_path, FakeDetector), Config(password))
        client = TestClient(app, cookies={"fireguard_session": good})
        assert client.get("/api/settings").status_code == expected


def test_other_websites_are_refused(client):
    evil = {"Origin": "http://evil.example"}
    assert client.post("/api/logout", headers=evil).status_code == 403
    assert client.post("/api/logout", headers={"Origin": "http://testserver"}).status_code == 200
    with client.websocket_connect("/ws", headers=evil) as socket, pytest.raises(WebSocketDisconnect):
        socket.receive_json()


# ----------------------------------------------------------------- cameras

def test_camera_password_never_leaves(client):
    camera_id = add(client, SECRET_SOURCE)
    replies = [client.get("/api/cameras"), client.get("/api/state"),
               client.put(f"/api/cameras/{camera_id}", json={"name": "Bakhaar"}),
               client.post("/api/cameras", json={"name": "x", "source": SECRET_SOURCE, "bad": SECRET_SOURCE}),
               client.post("/api/cameras", json={"name": "x", "source": [SECRET_SOURCE]})]
    assert all("topsecret" not in reply.text for reply in replies)
    row = replies[2].json()
    assert row["source"] == "rtsp://10.0.0.5/live" and row["source_has_secret"]
    # Saving the form with the shown address keeps the real one.
    client.put(f"/api/cameras/{camera_id}", json={"source": row["source"], "location": "Albaabka"})
    assert client.site.db.camera(camera_id)["source"] == SECRET_SOURCE
    client.delete(f"/api/cameras/{camera_id}")
    assert b"topsecret" not in str(client.site.db._all("SELECT * FROM cameras")).encode()


def test_camera_rules(client):
    ids = [add(client, str(i)) for i in range(4)]
    assert client.post("/api/cameras", json={"name": "5", "source": "9"}).status_code == 409   # at most 4
    assert client.put(f"/api/cameras/{ids[0]}", json={"source": "1"}).status_code == 409       # webcam in use
    assert client.put("/api/cameras/99", json={"name": "x"}).status_code == 404
    assert client.get("/api/cameras/99/live").status_code == 404
    zone = {"x1": 0.5, "y1": 0.5, "x2": 0.2, "y2": 0.9}
    assert client.put(f"/api/cameras/{ids[0]}", json={"ignore_zones": [zone]}).status_code == 422
    client.put(f"/api/cameras/{ids[0]}", json={"enabled": False})
    assert state(client)["label"] == "DISABLED"
    client.put(f"/api/cameras/{ids[0]}", json={"enabled": True})
    assert wait_for(lambda: state(client)["label"] == "NORMAL")
    client.delete(f"/api/cameras/{ids[3]}")
    assert len(client.get("/api/cameras").json()) == 3


def test_ignore_zone_is_used_at_once(client):
    client.site.pixel["0"] = 255
    add(client, ignore_zones=[{"x1": 0.3, "y1": 0.3, "x2": 0.7, "y2": 0.7}])
    assert wait_for(lambda: state(client)["label"] == "NORMAL")
    time.sleep(3)
    assert state(client)["label"] == "NORMAL"
    camera_id = state(client)["id"]
    client.put(f"/api/cameras/{camera_id}", json={"ignore_zones": []})
    assert wait_for(lambda: state(client)["level"] == "ALARM", 10)


# ------------------------------------------------------------ whole incident

def test_incident_from_start_to_end(client):
    camera_id = add(client)
    fast(client)
    client.site.pixel["0"] = 255
    assert wait_for(lambda: state(client)["level"] == "ALARM", 10)
    now = state(client)
    assert client.get("/api/state").json()["sound"] == "siren"
    assert now["detections"][0]["label"] == "fire"

    # An unseen alert cannot be thrown away by changing the camera.
    for reply in (client.put(f"/api/cameras/{camera_id}", json={"enabled": False}),
                  client.put(f"/api/cameras/{camera_id}", json={"source": "3"}),
                  client.delete(f"/api/cameras/{camera_id}")):
        assert reply.status_code == 409
    assert client.put(f"/api/cameras/{camera_id}", json={"name": "Jikada weyn"}).status_code == 200

    path = f"/api/cameras/{camera_id}/acknowledge"
    assert client.post(path, json={"level": "WARNING"}).json() == {"acknowledged": False}  # an old button
    assert client.post(path, json={"level": "ALARM"}).json() == {"acknowledged": True}
    assert client.get("/api/state").json()["sound"] == "none"
    assert state(client)["level"] == "ALARM"

    client.site.pixel["0"] = 0
    assert wait_for(lambda: state(client)["label"] == "NORMAL", 10)
    [event] = client.get("/api/events").json()
    assert event["highest_level"] == "ALARM" and event["camera_name"] == "Jikada weyn"
    assert event["started_at"] < event["acknowledged_at"] < event["ended_at"]
    assert abs(event["ended_at"] - time.time()) < 5
    assert event["max_confidence"] == pytest.approx(0.9)

    details = client.get(f"/api/events/{event['id']}").json()
    assert len(details["snapshots"]) >= 3
    assert event["snapshot_path"].endswith("ALARM.jpg")
    picture = client.get(f"/api/events/{event['id']}/snapshots/{details['snapshots'][0]}")
    assert picture.content[:2] == b"\xff\xd8"
    for name in ("..%2F..%2Ftest.db", "..%5Ctest.db", "nothing.jpg"):
        assert client.get(f"/api/events/{event['id']}/snapshots/{name}").status_code == 404

    label = f"/api/events/{event['id']}/label"
    assert client.post(label, json={"label": "false_alarm"}).json()["label"] == "false_alarm"
    assert client.post(label, json={"label": "maybe"}).status_code == 422
    assert client.post(label, json={"label": None}).json()["label"] is None


def test_alarm_works_when_the_database_fails(client, monkeypatch):
    add(client)

    def broken(*_, **__):
        raise sqlite3.OperationalError("disk is full")

    monkeypatch.setattr(client.site.db, "add_event", broken)
    client.site.pixel["0"] = 255
    assert wait_for(lambda: state(client)["level"] == "ALARM", 10)
    assert client.get("/api/state").json()["sound"] == "siren"


def test_without_a_model_nothing_is_normal(tmp_path):
    def missing():
        raise ModelNotReady("No model at models/fire_smoke.pt")

    site = Site(tmp_path, missing)
    with TestClient(site.app) as client:
        client.post("/api/login", json={"password": PASSWORD})
        add(client)
        time.sleep(1)
        assert state(client)["label"] == "NO MODEL"
        assert "No model" in client.get("/api/state").json()["model"]["error"]
        site.service._load_detector = FakeDetector
        assert client.post("/api/model/reload").json() == {"error": ""}
        assert wait_for(lambda: state(client)["label"] == "NORMAL")


def test_websocket_reports_a_change_quickly(client):
    # The test client cancels the server side when the block ends; a browser does not.
    with contextlib.suppress(CancelledError), client.websocket_connect("/ws") as socket:
        assert socket.receive_json()["cameras"] == []
        add(client)
        started = time.monotonic()
        while not socket.receive_json()["cameras"]:
            assert time.monotonic() - started < 2
        seen = True
    assert seen


# ------------------------------------------------------ settings, contacts

def test_settings(client):
    add(client)
    reply = client.put("/api/settings", json={"engine": {"fire_confidence": 0.2}, "language": "en"}).json()
    assert reply["engine"]["fire_confidence"] == 0.2 and reply["language"] == "en"
    service = client.site.service
    assert service.monitor.engine(state(client)["id"]).config.fire_confidence == 0.2
    assert service.monitor.detector.min_confidence == 0.2  # the model reports weak detections too
    for bad in ({"engine": {"fire_confidence": 1.0}}, {"engine": {"min_frames": 9}},
                {"retention_days": 0}, {"language": "fr"}, {"unknown": 1}):
        assert client.put("/api/settings", json=bad).status_code == 422, bad
    assert client.get("/api/settings").json()["engine"]["fire_confidence"] == 0.2


def test_site_name(client):
    assert client.get("/api/settings").json()["site_name"] == ""
    assert client.put("/api/settings", json={"site_name": "  Suuqa Waaheen "}).json()["site_name"] == "Suuqa Waaheen"
    assert client.put("/api/settings", json={"site_name": "x" * 61}).status_code == 422


def test_new_settings_never_lower_an_active_alarm(client):
    add(client)
    client.site.pixel["0"] = 255
    assert wait_for(lambda: state(client)["level"] == "ALARM", 10)
    client.put("/api/settings", json={"engine": {"fire_confidence": 0.9, "smoke_confidence": 0.9}})
    time.sleep(1)
    assert state(client)["level"] == "ALARM"


def test_contacts_keep_their_order(client):
    people = [{"name": "Naima", "telegram_chat_id": "11"}, {"name": "Ali", "telegram_chat_id": "-22"}]
    first = client.put("/api/contacts", json=people).json()
    again = client.put("/api/contacts", json=people[::-1]).json()
    assert [c["name"] for c in again] == ["Ali", "Naima"]
    assert {c["id"] for c in first} == {c["id"] for c in again}
    assert client.put("/api/contacts", json=[people[0], people[0]]).status_code == 422
    assert client.put("/api/contacts", json=[{"name": "x", "telegram_chat_id": "@me"}]).status_code == 422
    assert client.put("/api/contacts", json=[]).json() == []


# ---------------------------------------------------------------- database

def test_old_events_are_deleted_with_their_pictures(tmp_path):
    db = Database(tmp_path / "a.db")
    service = Service(db, tmp_path, FakeDetector)
    camera = db.add_camera("a", "", "0", True, [])
    now = time.time()
    old, recent, still_open = (db.add_event(camera, "ALARM", now - days * 86400, 0.5) for days in (40, 5, 40))
    db.update_event(old, ended_at=now - 40 * 86400)
    db.update_event(recent, ended_at=now - 5 * 86400)
    picture = tmp_path / "snapshots" / str(old) / "001_ALARM.jpg"
    picture.parent.mkdir(parents=True)
    picture.write_bytes(b"x")
    assert service.cleanup() == 1
    assert {e["id"] for e in db.events()} == {recent, still_open}
    assert not picture.parent.exists()


def test_fire_only_leaves_out_watch_and_finished_false_alarms(tmp_path):
    db = Database(tmp_path / "a.db")
    camera, now = db.add_camera("a", "", "0", True, []), time.time()
    def add(level, label=None, ended=True):
        event = db.add_event(camera, level, now, 0.5)
        db.update_event(event, label=label, **({"ended_at": now} if ended else {}))
        return event
    shown = {add("WARNING"), add("ALARM"), add("WATCH", "real_fire"), add("ALARM", "real_fire"),
             add("ALARM", "false_alarm", ended=False)}           # still going on: never hidden
    hidden = {add("WATCH"), add("WATCH", ended=False), add("WARNING", "false_alarm"), add("ALARM", "false_alarm")}
    assert {e["id"] for e in db.events(fire_only=True)} == shown
    assert {e["id"] for e in db.events()} == shown | hidden


def test_events_left_open_by_a_crash_are_closed(tmp_path):
    db = Database(tmp_path / "a.db")
    event = db.add_event(db.add_camera("a", "", "0", False, []), "ALARM", time.time(), 0.5)
    db.close()
    db = Database(tmp_path / "a.db")
    service = Service(db, tmp_path, FakeDetector)
    service.start()
    service.stop()
    assert db.event(event)["ended_at"] is not None


# ------------------------------------------------------------------ config

def test_config(tmp_path, monkeypatch):
    for name in ("FIREGUARD_PASSWORD", "FIREGUARD_HOST", "FIREGUARD_PORT"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / ".env"
    with pytest.raises(ConfigError):
        load_config(path)
    assert create_env_file(path)
    first = load_config(path)
    assert len(first.password) >= 12 and first.host == "127.0.0.1" and first.port == 8000
    assert first.password not in repr(first)
    assert not create_env_file(path)          # never overwritten
    assert load_config(path).password == first.password
    path.write_text("FIREGUARD_PASSWORD=short\n")
    with pytest.raises(ConfigError):
        load_config(path)
    monkeypatch.setenv("FIREGUARD_PASSWORD", "from environment")
    assert load_config(path).password == "from environment"


# --------------------------------------------------------- dashboard, sound

STATIC = Path(__file__).resolve().parent.parent / "app" / "static"


def page_source():
    return ((STATIC / "index.html").read_text(encoding="utf-8"),
            "\n".join(path.read_text(encoding="utf-8") for path in sorted((STATIC / "js").glob("*.js"))))


def test_page_needs_nothing_from_the_internet():
    """Fonts, icons and scripts are local, so the design works without internet, and every icon exists."""
    html, script = page_source()
    styles = "\n".join(path.read_text(encoding="utf-8") for path in STATIC.glob("*.css"))
    for text in (html, script, styles):
        assert not re.findall(r"(?:https?:)?//(?!www\.w3\.org)[\w-]+\.\w+", re.sub(r"/\*.*?\*/", "", text, flags=re.S))
    files = re.findall(r"url\(([^)]+)\)", styles) + re.findall(r'(?:src|href)="([^"#]+)"', html)
    assert files and all((STATIC / name).is_file() for name in files)
    icons = set(re.findall(r'id="icon-([\w-]+)"', (STATIC / "icons.svg").read_text(encoding="utf-8")))
    used = set(re.findall(r'#icon-([\w-]+)"', html)) | set(re.findall(r'\bicon\("([\w-]+)"', script))
    used |= set(re.findall(r'data-icon="([\w-]+)"', html)) | set(re.findall(r'(?:icon|(?:get|raise|send|ask|schedule|save|propose|write)_\w+): "([\w-]+)"', script))
    assert used <= icons, used - icons


def test_every_text_exists_in_both_languages():
    texts = json.loads((STATIC / "i18n.json").read_text(encoding="utf-8"))
    somali, english = texts["so"], texts["en"]
    assert somali.keys() == english.keys()
    for key in somali:
        if key != "server":
            assert set(re.findall(r"{\w+}", somali[key])) == set(re.findall(r"{\w+}", english[key])), key
    html, script = page_source()
    used = set(re.findall(r'data-i18n(?:-\w+)?="([^"]+)"', html)) | set(re.findall(r'\bt\("([\w.]+)"[,)]', script))
    used |= set(re.findall(r'"((?:alert|alarm|warning|help|step|note|events|box|landing|settings)\.[\w.]+)"', script))
    used |= set(ENGINE_SETTINGS) | {"help." + name for name in ENGINE_SETTINGS} | {"tool." + tool["name"] for tool in definitions()}
    used |= {f"agent.{kind}.{status}" for kind in ("short", "status") for status in ("ok", "busy", "off", "no_key", "limit", "offline")}
    used |= {"level." + level.name for level in Level}
    assert used <= somali.keys(), used - somali.keys()


def test_front_page_is_public_but_shows_nothing_private(site):
    with TestClient(site.app) as visitor:
        page = visitor.get("/")
        assert page.status_code == 200 and 'id="landing"' in page.text
        for name in ("landing.css", "tokens.css", "icons.svg", "js/app.js", "landing-fire.jpg", "landing-steam.jpg"):
            assert visitor.get("/" + name).status_code == 200
        assert "style=" not in page.text  # the security policy blocks it
        assert visitor.get("/api/state").status_code == visitor.get("/api/cameras").status_code == 401


def test_somali_wording_from_the_specification():
    somali = json.loads((STATIC / "i18n.json").read_text(encoding="utf-8"))["so"]
    assert somali["status.NORMAL"] == "Caadi"
    assert somali["status.WATCH"] == "Feejignaan"
    assert somali["status.WARNING"] == "Digniin Hore"
    assert somali["status.ALARM"] == "DAB! Ka bax goobta"
    assert somali["acknowledge"] == "Waan arkay"
    assert somali["status.CAMERA OFFLINE"] == "Kaamiradu ma shaqaynayso"
    assert somali["alarm.message"] == ("DAB! Kaamirada: {camera}. Goobta: {location}. Waqtiga: {time}. "
                                       "Dadka ka saar goobta, kadibna wac dab-damiska.")


def test_siren_loops_without_a_click():
    with wave.open(str(STATIC / "siren.wav")) as file:
        data = np.frombuffer(file.readframes(file.getnframes()), dtype=np.int16).astype(int)
        assert file.getnframes() / file.getframerate() == pytest.approx(2, abs=0.01)
    biggest_step = np.abs(np.diff(data)).max()
    assert abs(data[0] - data[-1]) <= biggest_step
    assert data.max() > 25000


def test_live_picture_only_when_new(client):
    camera_id = add(client)
    assert wait_for(lambda: client.get(f"/api/cameras/{camera_id}/live").status_code == 200)
    reply = client.get(f"/api/cameras/{camera_id}/live?boxes=false")
    assert reply.content[:2] == b"\xff\xd8" and int(reply.headers["x-frame"]) > 0
    assert json.loads(reply.headers["x-detections"]) == []
    client.site.pixel["0"] = 255
    assert wait_for(lambda: json.loads(client.get(f"/api/cameras/{camera_id}/live?boxes=false").headers["x-detections"]))
    found = json.loads(client.get(f"/api/cameras/{camera_id}/live?boxes=false").headers["x-detections"])[0]
    assert found["label"] in ("fire", "smoke") and len(found["box"]) == 4
    client.put(f"/api/cameras/{camera_id}", json={"enabled": False})
    assert client.get(f"/api/cameras/{camera_id}/live").status_code == 204


class FakePlayer:
    def __init__(self):
        self.log, self.broken, self.done = [], False, False

    def play(self, path, loop):
        if self.broken:
            raise OSError("no sound card")
        self.log.append((path.name, loop))
        self.done = False

    def stop(self):
        self.log.append("stop")

    def finished(self):
        return self.done


def test_computer_sound_follows_the_alarm():
    wanted, player = [Sound.NONE], FakePlayer()
    sound = LocalSound(lambda: wanted[0], player)
    sound.start()
    wanted[0] = Sound.BEEP
    assert wait_for(lambda: player.log == [("beep.wav", False)])
    player.done = True
    time.sleep(0.5)
    assert len(player.log) == 1            # the beep does not repeat
    player.broken = True
    wanted[0] = Sound.SIREN
    time.sleep(0.5)
    player.broken = False                  # it keeps trying after an error
    assert wait_for(lambda: player.log[-1] == ("siren.wav", True))
    count = len(player.log)
    player.done = True
    assert wait_for(lambda: len(player.log) == count + 1)  # the siren does
    wanted[0] = Sound.NONE
    assert wait_for(lambda: player.log[-1] == "stop")
    sound.stop()


def test_computer_sound_works_without_the_database_and_can_be_turned_off(client, monkeypatch):
    add(client)
    service = client.site.service
    client.site.pixel["0"] = 255
    monkeypatch.setattr(client.site.db, "add_event", lambda *_: 1 / 0)
    assert wait_for(lambda: service.wanted_sound() == Sound.SIREN, 10)
    client.put("/api/settings", json={"local_sound": False})
    assert service.wanted_sound() == Sound.NONE


def test_demo_video_plays_for_a_visitor_and_then_switches_itself_off(client):
    from app.replay import Replay
    from tests.test_camera import wait_for
    service = client.site.service
    camera = client.post("/api/cameras", json={"name": "Demo", "source": "0", "enabled": False}).json()["id"]
    replay = Replay(service, camera)
    assert not service.monitor.watches(camera)
    replay.play()
    client.site.pixel["0"] = 255
    assert wait_for(lambda: service.monitor.engine(camera).level.name == "ALARM", 12)
    replay._finish_if_ended()
    assert service.monitor.watches(camera)            # still playing
    real = service.monitor.status
    service.monitor.status = lambda i: SimpleNamespace(**{f: getattr(real(i), f) for f in real(i).__dataclass_fields__} | {"health": Health.OFFLINE, "health_reason": "video ended", "label": "CAMERA OFFLINE"})
    replay._finish_if_ended()
    service.monitor.status = real
    event = service.db.events()[0]
    assert not service.monitor.watches(camera) and event["acknowledged_by"] == "demo" and event["ended_at"]
    replay.play()                                     # the next visitor sees it from the start
    assert service.monitor.watches(camera)


def test_page_can_ask_whether_it_must_log_in(client):
    assert client.get("/api/session").json() == {"valid": True}
    client.post("/api/logout")
    assert client.get("/api/session").json() == {"valid": False}
