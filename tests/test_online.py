"""The online address: reading it from cloudflared, restarting, stopping, and login through the tunnel."""

import stat
import sys

import pytest
from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

import run
from app.online import ADDRESS, Tunnel, find_cloudflared
from tests.test_app import PASSWORD, Site
from tests.test_camera import wait_for


def test_address_is_not_the_service_address():
    assert ADDRESS.search('ERR failed to request quick Tunnel: Post "https://api.trycloudflare.com/tunnel"') is None
    assert ADDRESS.search("INF |  https://two-red-cats.trycloudflare.com   |")[0] == \
        "https://two-red-cats.trycloudflare.com"


@pytest.fixture
def program(tmp_path):
    if sys.platform == "win32":
        pytest.skip("the pretend program is a script with a shebang")

    def make(body):
        path = tmp_path / "cloudflared"
        path.write_text(f"#!{sys.executable}\nimport sys, time\n"
                        "print('INF https://two-red-cats.trycloudflare.com', file=sys.stderr, flush=True)\n"
                        "print('INF Registered tunnel connection connIndex=0', file=sys.stderr, flush=True)\n" + body)
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
        return str(path)
    return make


def test_tunnel_reports_the_address_and_stops(program):
    seen = []
    tunnel = Tunnel(program("time.sleep(60)"), 8000, seen.append, exists=lambda _: True)
    tunnel.start()
    wait_for(lambda: seen)
    assert seen == ["https://two-red-cats.trycloudflare.com"]
    tunnel.stop()
    assert tunnel._process.poll() is not None and not tunnel._thread.is_alive()


def test_tunnel_starts_again_when_it_ends(program):
    seen = []
    tunnel = Tunnel(program("time.sleep(.3)"), 8000, seen.append, retry_s=0.05, exists=lambda _: True)
    tunnel.start()
    wait_for(lambda: len(seen) >= 2)
    tunnel.stop()


def test_address_is_shown_when_its_name_exists_and_replaced_when_it_is_gone(program, caplog):
    seen, answers = [], [False, False, True, None, False, False, False]
    calls = []

    def exists(address):
        calls.append(address)
        assert len(calls) > 3 or not seen  # not shown before the name exists
        return answers[len(calls) - 1] if len(calls) <= len(answers) else True

    tunnel = Tunnel(program("time.sleep(60)"), 8000, seen.append, retry_s=0.05, exists=exists, check_s=0.01)
    tunnel.start()
    wait_for(lambda: len(seen) >= 2)
    tunnel.stop()
    assert len(seen) == 2 and "does not exist any more" in caplog.text


def test_address_is_shown_when_the_name_cannot_be_checked(program):
    seen = []
    tunnel = Tunnel(program("time.sleep(60)"), 8000, seen.append, exists=lambda _: None, check_s=0.01)
    tunnel.start()
    wait_for(lambda: seen)
    tunnel.stop()
    assert len(seen) == 1


def test_no_address_before_the_connection(program, caplog):
    path = program("")
    text = open(path).read().replace("INF Registered tunnel connection", "x ERR port 7844 blocked")
    open(path, "w").write(text)
    seen = []
    tunnel = Tunnel(path, 8000, seen.append, retry_s=0.05, exists=lambda _: True)
    tunnel.start()
    wait_for(lambda: "port 7844 blocked" in caplog.text)
    tunnel.stop()
    assert seen == []


def test_says_why_there_is_no_address(tmp_path, program, caplog):
    path = program("")
    text = open(path).read().replace("INF https://two-red-cats.trycloudflare.com", "no network here").replace(
        "INF Registered tunnel connection connIndex=0", "no network here")
    open(path, "w").write(text)
    tunnel = Tunnel(path, 8000, print, retry_s=0.05, exists=lambda _: True)
    tunnel.start()
    wait_for(lambda: "cloudflared said: no network here" in caplog.text)
    tunnel.stop()


def test_missing_program_does_not_stop_fireguard(tmp_path):
    tunnel = Tunnel(str(tmp_path / "nothing"), 8000, print, retry_s=0.05, exists=lambda _: True)
    tunnel.start()
    tunnel.stop()
    assert not tunnel._thread.is_alive()


def test_finds_a_fresh_windows_installation(tmp_path, monkeypatch):
    monkeypatch.setattr("app.online.shutil.which", lambda _: None)
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path))
    monkeypatch.delenv("ProgramFiles", raising=False)
    assert find_cloudflared() is None
    path = tmp_path / "cloudflared" / "cloudflared.exe"
    path.parent.mkdir()
    path.touch()
    assert find_cloudflared() == str(path)


@pytest.mark.parametrize("password, program, message", [
    ("long enough 123", None, "needs the free program"), ("short pw", "cloudflared", "at least 12")])
def test_online_refuses_to_start(monkeypatch, capsys, password, program, message):
    monkeypatch.setenv("FIREGUARD_PASSWORD", password)
    monkeypatch.setenv("FIREGUARD_PORT", "18765")
    monkeypatch.setattr(run, "create_env_file", lambda: False)
    monkeypatch.setattr(run, "find_cloudflared", lambda: program)
    monkeypatch.setattr(sys, "argv", ["run.py", "--online"])
    assert run.main() == 2
    assert message in capsys.readouterr().err


def through_tunnel(address):
    return {"x-forwarded-for": address, "x-forwarded-proto": "https"}


def test_login_through_the_tunnel(tmp_path):
    """As uvicorn does it: the tunnel connects from 127.0.0.1 and names the real visitor."""
    app = ProxyHeadersMiddleware(Site(tmp_path).app, trusted_hosts="127.0.0.1")
    with TestClient(app, client=("127.0.0.1", 5000)) as client:
        for n in range(5):  # a guesser who also invents an address of his own
            assert client.post("/api/login", json={"password": "wrong"},
                               headers=through_tunnel(f"10.9.9.{n}, 203.0.113.5")).status_code == 401
        assert client.post("/api/login", json={"password": PASSWORD},
                           headers=through_tunnel("203.0.113.5")).status_code == 429
        reply = client.post("/api/login", json={"password": PASSWORD}, headers=through_tunnel("198.51.100.7"))
        assert reply.status_code == 200 and "secure" in reply.headers["set-cookie"].lower()
        local = client.post("/api/login", json={"password": PASSWORD})
        assert local.status_code == 200 and "secure" not in local.headers["set-cookie"].lower()
