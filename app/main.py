"""Web server: login, API, live video and the WebSocket for live status."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal, Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response, WebSocket
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from starlette.websockets import WebSocketDisconnect

from app.config import Config
from app.engine import Level
from app.service import Conflict, NotFound, Service

log = logging.getLogger("fireguard.web")

STATIC = Path(__file__).resolve().parent / "static"
COOKIE = "fireguard_session"
SESSION_S = 30 * 86400
STATE_EVERY_S = 0.5

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


# ------------------------------------------------------------------- login

class Sessions:
    """Signed cookies: they survive a restart and end when the password changes."""

    def __init__(self, password: str, secret: str) -> None:
        self._password = password.encode()
        self._key = hashlib.sha256(f"{secret}:{password}".encode()).digest()
        self._failures: dict[str, list[float]] = {}

    def _sign(self, text: str) -> str:
        return hmac.new(self._key, text.encode(), hashlib.sha256).hexdigest()

    def login(self, password: str, address: str) -> Optional[str]:
        now = time.monotonic()
        recent = [t for t in self._failures.get(address, []) if now - t < 60]
        if len(recent) >= 5:
            raise HTTPException(429, "too many attempts, wait one minute")
        if not hmac.compare_digest(password.encode(), self._password):
            if len(self._failures) > 1000:
                self._failures.clear()
            self._failures[address] = [*recent, now]
            return None
        self._failures.pop(address, None)
        text = f"{int(time.time()) + SESSION_S}.{secrets.token_hex(8)}"
        return f"{text}.{self._sign(text)}"

    def valid(self, cookie: Optional[str]) -> bool:
        text, _, signature = (cookie or "").rpartition(".")
        if not text or not hmac.compare_digest(signature.encode(), self._sign(text).encode()):
            return False
        return int(text.split(".")[0]) > time.time()


def same_origin(headers) -> bool:
    """Refuse requests that another website makes in this browser."""
    origin = headers.get("origin")
    return origin is None or urlsplit(origin).netloc == headers.get("host")


# ------------------------------------------------------------------ bodies

class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Login(Body):
    password: str = Field(max_length=200)


class Zone(Body):
    x1: float = Field(ge=0, le=1)
    y1: float = Field(ge=0, le=1)
    x2: float = Field(ge=0, le=1)
    y2: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def in_order(self):
        if self.x2 <= self.x1 or self.y2 <= self.y1:
            raise ValueError("an ignore zone needs x2 > x1 and y2 > y1")
        return self


Location = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)]
Source = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class NewCamera(Body):
    name: Text
    location: Location = ""
    source: Source
    enabled: bool = True
    ignore_zones: list[Zone] = Field(default=[], max_length=20)


class CameraChange(Body):
    name: Optional[Text] = None
    location: Optional[Location] = None
    source: Optional[Source] = None
    enabled: Optional[bool] = None
    ignore_zones: Optional[list[Zone]] = Field(default=None, max_length=20)


class Acknowledge(Body):
    level: Optional[Literal["WARNING", "ALARM"]] = None


class Label(Body):
    label: Optional[Literal["real_fire", "false_alarm"]]


class Chat(Body):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class Decision(Body):
    approve: bool


class Contact(Body):
    name: Text
    telegram_chat_id: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^-?\d{1,20}$")]


class SettingsChange(Body):
    engine: Optional[dict[str, float]] = None
    language: Optional[Literal["so", "en"]] = None
    retention_days: Optional[int] = Field(default=None, ge=1, le=365)
    agent_enabled: Optional[bool] = None
    local_sound: Optional[bool] = None
    site_name: Optional[Annotated[str, StringConstraints(strip_whitespace=True, max_length=60)]] = None


# --------------------------------------------------------------------- app

def create_app(service: Service, config: Config) -> FastAPI:
    secret = service.db.setting("session_secret")
    if not secret:
        secret = secrets.token_hex(32)
        service.db.set_setting("session_secret", secret)
    sessions = Sessions(config.password, secret)
    wakeups: set[asyncio.Event] = set()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        loop = asyncio.get_running_loop()

        def wake_all() -> None:
            for event in wakeups:
                event.set()

        def changed() -> None:  # called from other threads
            if not loop.is_closed():
                loop.call_soon_threadsafe(wake_all)

        service.on_change(changed)
        await run_in_threadpool(service.start)
        try:
            yield
        finally:
            await run_in_threadpool(service.stop)

    app = FastAPI(title="FireGuard AI", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def protect(request: Request, call_next):
        if request.method not in ("GET", "HEAD") and not same_origin(request.headers):
            return JSONResponse({"detail": "wrong origin"}, 403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.exception_handler(NotFound)
    async def not_found(_request, error):
        return JSONResponse({"detail": str(error)}, 404)

    @app.exception_handler(Conflict)
    async def conflict(_request, error):
        return JSONResponse({"detail": str(error)}, 409)

    @app.exception_handler(ValueError)
    async def bad_value(_request, error):
        return JSONResponse({"detail": str(error)}, 422)

    @app.exception_handler(RequestValidationError)
    async def bad_request(_request, error):
        # The default answer repeats the input, which can be a camera password.
        return JSONResponse({"detail": "; ".join(
            f"{'.'.join(str(p) for p in e['loc'][1:])}: {e['msg']}" for e in error.errors())}, 422)

    # -- login

    @app.post("/api/login")
    def login(body: Login, request: Request, response: Response):
        token = sessions.login(body.password, request.client.host if request.client else "")
        if token is None:
            raise HTTPException(401, "wrong password")
        response.set_cookie(COOKIE, token, max_age=SESSION_S, httponly=True, samesite="strict",
                            secure=request.url.scheme == "https")  # https when it comes through the tunnel
        return {"ok": True}

    @app.get("/api/session")
    def session(request: Request):
        """Some proxies lose the close code of /ws, so the page also asks here whether it must log in."""
        return {"valid": sessions.valid(request.cookies.get(COOKIE))}

    @app.post("/api/logout")
    def logout(response: Response):
        response.delete_cookie(COOKIE)
        return {"ok": True}

    def logged_in(request: Request) -> None:
        if not sessions.valid(request.cookies.get(COOKIE)):
            raise HTTPException(401, "log in first")

    api = APIRouter(prefix="/api", dependencies=[Depends(logged_in)])

    # -- live

    @api.get("/state")
    def state():
        return service.state()

    @api.post("/model/reload")
    def reload_model():
        return {"error": service.load_model()}

    @api.get("/cameras/{camera_id}/live")
    def live(camera_id: int, after: int = -1, boxes: bool = True):
        """One picture. The page asks for the next one when this one has arrived, so slow
        connections cannot fill the browser's few places and block the acknowledge button."""
        image = service.live_image(camera_id, after, boxes)
        if image is None:
            return Response(status_code=204)
        headers = {"X-Frame": str(image[0])}
        if not boxes:  # the page draws them, so that they stay sharp at every size
            headers["X-Detections"] = json.dumps(service.detections(camera_id))
        return Response(image[1], media_type="image/jpeg", headers=headers)

    @app.websocket("/ws")
    async def live_status(socket: WebSocket):
        cookie = socket.cookies.get(COOKIE)
        await socket.accept()
        if not same_origin(socket.headers) or not sessions.valid(cookie):
            await socket.close(4401)
            return
        wake = asyncio.Event()
        wakeups.add(wake)

        async def send() -> None:
            while sessions.valid(cookie):
                wake.clear()
                await socket.send_json(await run_in_threadpool(service.state))
                try:
                    await asyncio.wait_for(wake.wait(), STATE_EVERY_S)
                except asyncio.TimeoutError:
                    pass
            await socket.close(4401)

        async def receive() -> None:  # notices when the browser leaves
            while True:
                await socket.receive_text()

        tasks = [asyncio.create_task(send()), asyncio.create_task(receive())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            wakeups.discard(wake)
            for task in tasks:
                task.cancel()
            for result in await asyncio.gather(*tasks, return_exceptions=True):
                if isinstance(result, Exception) and not isinstance(result, (WebSocketDisconnect, RuntimeError)):
                    log.error("live status failed: %r", result)

    # -- cameras

    @api.get("/cameras")
    def cameras():
        return service.camera_rows()

    @api.post("/cameras", status_code=201)
    def add_camera(body: NewCamera):
        return service.add_camera(**body.model_dump())

    @api.put("/cameras/{camera_id}")
    def change_camera(camera_id: int, body: CameraChange):
        return service.update_camera(camera_id, body.model_dump(exclude_none=True))

    @api.delete("/cameras/{camera_id}")
    def remove_camera(camera_id: int):
        service.remove_camera(camera_id)
        return {"ok": True}

    @api.post("/cameras/{camera_id}/acknowledge")
    def acknowledge(camera_id: int, body: Acknowledge):
        """`level` is what the person saw: a late press cannot silence a newer ALARM."""
        done = service.acknowledge(camera_id, Level[body.level] if body.level else None)
        return {"acknowledged": done}

    # -- events

    def find_event(event_id: int) -> dict:
        event = service.db.event(event_id)
        if event is None:
            raise NotFound("no such event")
        return event

    @api.get("/events")
    def events(camera_id: Optional[int] = None, before_id: Optional[int] = None,
               limit: Annotated[int, Query(ge=1, le=200)] = 50, fire_only: bool = False):
        return service.db.events(camera_id, before_id, limit, fire_only)

    @api.get("/events/{event_id}")
    def event(event_id: int):
        return {**find_event(event_id), "snapshots": service.snapshots(event_id),
                "report": service.agent.memory.report(event_id)}

    @api.post("/events/{event_id}/label")
    def label_event(event_id: int, body: Label):
        return service.label_event(event_id, body.label)

    @api.get("/events/{event_id}/snapshots/{name}")
    def snapshot(event_id: int, name: str):
        if name not in service.snapshots(event_id):  # only names from our own list
            raise NotFound("no such snapshot")
        return FileResponse(service.snapshots_dir / str(event_id) / name, media_type="image/jpeg")

    # -- agent

    @api.get("/agent")
    def agent():
        memory = service.agent.memory
        return {**service.agent.info(), "steps": memory.steps(limit=80), "chat": memory.all_chat(),
                "proposals": memory.proposals()}

    @api.post("/agent/chat")
    def chat(body: Chat):
        service.ask_agent("dashboard", "dashboard", body.text)
        return {"ok": True}

    @api.post("/agent/retry")
    def retry_agent():
        service.agent.retry_now()
        return {"ok": True}

    @api.post("/proposals/{proposal_id}")
    def decide(proposal_id: int, body: Decision):
        service.decide_proposal(proposal_id, body.approve)
        return {"ok": True}

    # -- contacts and settings

    @api.get("/contacts")
    def contacts():
        return service.db.contacts()

    @api.put("/contacts")
    def save_contacts(body: Annotated[list[Contact], Field(max_length=20)]):
        if len({c.telegram_chat_id for c in body}) != len(body):
            raise ValueError("the same Telegram chat id is there twice")
        return service.set_contacts([c.model_dump() for c in body])

    @api.get("/telegram")
    def telegram():
        return service.alerts.info()

    @api.post("/telegram/test")
    def telegram_test():
        return service.alerts.send_test()

    @api.get("/settings")
    def settings():
        return service.settings()

    @api.put("/settings")
    def change_settings(body: SettingsChange):
        return service.update_settings(body.model_dump(exclude_none=True))

    app.include_router(api)
    app.mount("/", StaticFiles(directory=STATIC, html=True))
    return app
