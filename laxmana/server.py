"""HTTP API used by the laptop page and the phone app."""

import asyncio
import base64
import dataclasses
import hmac
import io
import json
import secrets
import time
from pathlib import Path
from urllib.parse import urlencode

import segno
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from . import config, providers, textfiles
from .agent import Agent
from .gate import Gate
from .store import Store

WEB = Path(__file__).parent / "web"
PUBLIC = {("GET", "/"), ("GET", "/app.js"), ("GET", "/app.css"), ("POST", "/api/pair")}
SESSION = r"^[\w\-]{1,64}$"
CODE_LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
PAIR_SECONDS = 300


class Bus:
    """Sends live events to every connected client."""

    def __init__(self):
        self.queues: set[asyncio.Queue] = set()

    def publish(self, event: dict):
        for q in list(self.queues):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:  # stuck client: drop it, it reloads state when it reconnects
                self.queues.discard(q)
                q.get_nowait()
                q.put_nowait(None)


class AuthMiddleware:
    """Refuses everything that is not public or carrying a valid token."""

    def __init__(self, app, state, hosts: set[str]):
        self.app, self.state, self.hosts = app, state, hosts

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":
            return  # no websockets
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}

        async def refuse(status: int, detail: str):
            await JSONResponse({"detail": detail}, status)(scope, receive, send)

        # Stops a web page from reaching us through a DNS name it controls.
        if headers.get("host", "").rsplit(":", 1)[0] not in self.hosts:
            return await refuse(400, "wrong host")
        if (scope["method"], scope["path"]) not in PUBLIC:
            scheme, _, token = headers.get("authorization", "").partition(" ")
            identity = self.state.identify(token, scope["client"]) if scheme.lower() == "bearer" else None
            if not identity:
                return await refuse(401, "not signed in")
            scope["identity"], scope["token"] = identity, token

        async def send_safe(message):
            if message["type"] == "http.response.start":
                message["headers"] = [*message["headers"],
                    (b"cache-control", b"no-store"), (b"x-content-type-options", b"nosniff"),
                    (b"referrer-policy", b"no-referrer"),
                    (b"content-security-policy", b"default-src 'none'; script-src 'self'; style-src 'self'; "
                     b"connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")]
            await send(message)

        await self.app(scope, receive, send_safe)


class State:
    def __init__(self, settings, provider, lan: dict | None = None):
        self.settings, self.lan = settings, lan  # lan = {"url", "fingerprint"} when phone access is on
        self.store = Store(settings.data_dir / "laxmana.db")
        self.bus = Bus()
        self.gate = Gate(settings, self.store, self.bus.publish)
        self.agent = Agent(provider, self.gate, self.store, self.bus.publish)
        self.owner_token = secrets.token_urlsafe(32)  # new on every start, never written to disk
        self.gate.private.append(self.owner_token)  # so a copied link never reaches the model
        self.turns: dict[str, asyncio.Task] = {}
        self.jobs: set[asyncio.Task] = set()  # started from the page, without the model
        self.pair_code, self.pair_expires, self.pair_tries = "", 0.0, 0

    def identify(self, token: str, client) -> dict | None:
        if not token:
            return None
        if hmac.compare_digest(token.encode(), self.owner_token.encode()):
            local = client and client[0] in ("127.0.0.1", "testclient")
            return {"name": "laptop", "owner": True} if local else None
        device = self.store.device_for(token)
        return {"name": device["name"], "owner": False} if device else None


class ChatIn(BaseModel):
    session_id: str = Field(pattern=SESSION)
    text: str = Field(min_length=1, max_length=20_000)


class AnswerIn(BaseModel):
    digest: str = Field(max_length=64)
    approve: bool


class ProviderIn(BaseModel):
    provider: str = Field(max_length=20)


class InstructionsIn(BaseModel):
    text: str = Field(max_length=2000)


class RestoreIn(BaseModel):
    session_id: str = Field(pattern=SESSION)
    path: str = Field(min_length=1, max_length=500)


class PairIn(BaseModel):
    code: str = Field(max_length=20)
    name: str = Field(min_length=1, max_length=60)


def create_app(state: State, hosts: set[str]) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(AuthMiddleware, state=state, hosts=hosts)

    def owner(request: Request):
        if not request.scope["identity"]["owner"]:
            raise HTTPException(403, "only from the laptop")

    @app.get("/")
    async def page():
        return FileResponse(WEB / "index.html")

    @app.get("/app.js")
    async def script():
        return FileResponse(WEB / "app.js", media_type="text/javascript")

    @app.get("/app.css")
    async def style():
        return FileResponse(WEB / "app.css")

    @app.get("/api/status")
    async def status(request: Request):
        return {"you": request.scope["identity"], "provider": state.settings.provider,
                "providers": config.PROVIDERS, "tools": sorted(state.gate.tools()),
                "phone_access": state.lan is not None, "busy": sorted(state.turns)}

    @app.post("/api/provider")
    async def set_provider(body: ProviderIn, request: Request):
        owner(request)
        if body.provider not in config.PROVIDERS:
            raise HTTPException(422, "unknown provider")
        if state.turns:
            raise HTTPException(409, "wait for the current answer first")
        try:
            new = providers.make(dataclasses.replace(state.settings, provider=body.provider))
        except RuntimeError as e:
            raise HTTPException(409, str(e))
        state.agent.provider, state.settings.provider = new, body.provider
        config.save(state.settings, "provider", body.provider)
        return {"provider": body.provider}

    @app.get("/api/instructions")
    async def instructions(request: Request):
        owner(request)
        return {"text": state.settings.instructions}

    @app.post("/api/instructions")
    async def set_instructions(body: InstructionsIn, request: Request):
        owner(request)
        state.settings.instructions = body.text.strip()
        config.save(state.settings, "instructions", state.settings.instructions)
        return {"text": state.settings.instructions}

    @app.post("/api/chat", status_code=202)
    async def chat(body: ChatIn):
        if body.session_id in state.turns:
            state.agent.steer(body.session_id, body.text)
            return {"started": False, "added": True}

        async def work():
            sid = body.session_id
            try:
                await state.agent.turn(sid, body.text)
            except asyncio.CancelledError:
                state.bus.publish({"type": "error", "session_id": sid, "detail": "Stopped. An admin command that already started may still be running."})
            except Exception as e:
                state.bus.publish({"type": "error", "session_id": sid, "detail": f"{type(e).__name__}: {e}"})
            finally:
                state.turns.pop(sid, None)
                state.bus.publish({"type": "idle", "session_id": sid})

        state.turns[body.session_id] = asyncio.create_task(work())
        return {"started": True}

    @app.post("/api/sessions/{session_id}/stop")
    async def stop(session_id: str):
        if task := state.turns.get(session_id):
            task.cancel()
        return {"ok": True}

    @app.get("/api/sessions")
    async def chats():
        return state.store.chats()

    @app.delete("/api/sessions/{session_id}")
    async def delete_chat(session_id: str, request: Request):
        owner(request)
        if session_id in state.turns:
            raise HTTPException(409, "press Stop in that chat first")
        state.store.delete_chat(session_id)
        state.bus.publish({"type": "chat_deleted", "session_id": session_id})
        return {"ok": True}

    @app.get("/api/sessions/{session_id}/messages")
    async def messages(session_id: str):
        return state.store.messages(session_id, 100)

    @app.get("/api/events")
    async def events(request: Request):
        token, client = request.scope["token"], request.scope["client"]
        queue: asyncio.Queue = asyncio.Queue(maxsize=200)
        state.bus.queues.add(queue)

        async def stream():
            try:
                yield "event: ready\ndata: {}\n\n"
                while True:
                    try:
                        event = await asyncio.wait_for(queue.get(), 15)
                    except asyncio.TimeoutError:
                        event = {}
                    # A revoked phone loses its open stream too.
                    if event is None or not state.identify(token, client):
                        return
                    yield f"data: {json.dumps(event)}\n\n" if event else ": ping\n\n"
            finally:
                state.bus.queues.discard(queue)

        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.get("/api/approvals")
    async def approvals():
        return state.gate.pending()

    @app.post("/api/approvals/{approval_id}")
    async def answer(approval_id: str, body: AnswerIn, request: Request):
        result = state.gate.answer(approval_id, body.digest, body.approve, request.scope["identity"]["name"])
        if result != "ok":
            raise HTTPException(410 if result == "gone" else 409, result)
        return {"ok": True}

    @app.post("/api/pair/start")
    async def pair_start(request: Request):
        owner(request)
        if not state.lan:
            raise HTTPException(409, "phone access is off; restart with --lan <this laptop's address>")
        state.pair_code = "".join(secrets.choice(CODE_LETTERS) for _ in range(10))
        state.pair_expires, state.pair_tries = time.time() + PAIR_SECONDS, 0
        link = "laxmana://pair?" + urlencode({"u": state.lan["url"], "c": state.pair_code, "f": state.lan["fingerprint"]})
        out = io.BytesIO()
        segno.make(link, error="m").save(out, kind="png", scale=6, border=4)
        return {"link": link, "expires": state.pair_expires,
                "qr": "data:image/png;base64," + base64.b64encode(out.getvalue()).decode()}

    @app.post("/api/pair")
    async def pair(body: PairIn):
        state.pair_tries += 1
        good = (state.pair_code and time.time() < state.pair_expires and state.pair_tries <= 5
                and hmac.compare_digest(body.code.upper().encode(), state.pair_code.encode()))
        if not good:
            if state.pair_tries >= 5:
                state.pair_code = ""
            raise HTTPException(403, "wrong or expired code")
        state.pair_code = ""  # single use
        state.bus.publish({"type": "paired", "name": body.name})
        return {"token": state.store.add_device(body.name)}

    @app.get("/api/devices")
    async def devices(request: Request):
        owner(request)
        return state.store.devices()

    @app.delete("/api/devices/{device_id}")
    async def revoke(device_id: int, request: Request):
        owner(request)
        state.store.revoke(device_id)
        return {"ok": True}

    @app.get("/api/memory")
    async def memory():
        return state.store.all_memory()

    @app.delete("/api/memory/{memory_id}")
    async def forget(memory_id: int):
        state.store.forget(memory_id)
        return {"ok": True}

    @app.get("/api/files")
    async def changed_files(request: Request):
        owner(request)
        newest = {}
        for row in textfiles.history(state.settings):
            newest.setdefault(row["path"], row)
        return list(newest.values())[:100]

    @app.post("/api/files/restore", status_code=202)
    async def restore(body: RestoreIn, request: Request):
        """Asks like any other action, so the user sees what will change first."""
        owner(request)

        async def work():
            r = await state.gate.dispatch(body.session_id, "restore_file", {"path": body.path})
            state.bus.publish({"type": "notice", "detail": "File restored." if r.get("ok") else f"Not restored: {r.get('error')}"})
        task = asyncio.create_task(work())
        state.jobs.add(task)
        task.add_done_callback(state.jobs.discard)
        return {"asked": True}

    @app.get("/api/reminders")
    async def reminders():
        return state.store.reminders()

    @app.delete("/api/reminders/{reminder_id}")
    async def cancel_reminder(reminder_id: int):
        state.store.delete_reminder(reminder_id)
        return {"ok": True}

    @app.get("/api/audit")
    async def audit():
        return state.store.audit_rows()

    return app
