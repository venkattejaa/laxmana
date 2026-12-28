"""HTTP API used by the laptop page and the phone app."""

import asyncio
import base64
import contextlib
import dataclasses
import hmac
import io
import json
import secrets
import sys
import time
from pathlib import Path
from urllib.parse import urlencode

import segno
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from . import __version__, config, connect, engine, models, phones, pictures, providers, readers, services, textfiles, updates, vault, voice
from .agent import Agent
from .gate import Gate, visible
from .router import Rests
from .store import Store

WEB = Path(__file__).parent / "web"
PUBLIC = {("GET", "/"), ("GET", "/app.js"), ("GET", "/theme.js"), ("GET", "/app.css"), ("GET", "/figtree.ttf"), ("POST", "/api/pair")}
SESSION = r"^[\w\-]{1,64}$"
CODE_LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
PAIR_SECONDS = 300
NVIDIA_KEY = services.SERVICES["nvidia"].key
MAX_BACKUPS = 20
OWN_LIMIT = 1_000_000_000  # received() stops much earlier, and says what was too big


class Bus:
    """Sends live events to every connected client."""

    def __init__(self):
        self.queues: dict[asyncio.Queue, bool] = {}  # and whether it wants to see answers while they are written

    def publish(self, event: dict):
        draft = event["type"] == "draft"
        for q, wants_drafts in list(self.queues.items()):
            if draft and (not wants_drafts or (event["content"] and q.qsize() > 20)):
                continue  # a slow page can do without some of them, because the next one has the whole text again
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:  # stuck client: drop it, it reloads state when it reconnects
                self.end(q)

    def end(self, q: asyncio.Queue):
        self.queues.pop(q, None)
        if q.full():
            q.get_nowait()
        q.put_nowait(None)

    def close(self):
        for q in list(self.queues):
            self.end(q)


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
                    (b"content-security-policy", b"default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; "
                     b"connect-src 'self'; img-src data: blob:; media-src blob:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")]
            await send(message)

        await self.app(scope, receive, send_safe)


class State:
    def __init__(self, settings, provider, lan: dict | None = None):
        self.settings, self.lan = settings, lan  # lan = {"url", "fingerprint", "name"} when phone access is on
        self.phones = None  # opens and closes phone access
        self.updates = None  # looks for newer versions
        self.store = Store(settings.data_dir / "laxmana.db")
        self.bus = Bus()
        self.gate = Gate(settings, self.store, self.bus.publish)
        self.shelf = models.Shelf(settings, self.bus.publish)
        self.engine = engine.Engine(settings.data_dir, self.shelf.files, self.bus.publish, self.gate.private)
        self.graphics: int | None = None  # MB, once it is known
        self.looking: asyncio.Task | None = None
        self.wanted = ""  # the download that will be used as soon as it is here
        self.agent = Agent(provider, self.gate, self.store, self.bus.publish)
        self.rests = Rests()
        self.owner_token = secrets.token_urlsafe(32)  # new on every start, never written to disk
        self.gate.private.append(self.owner_token)  # so a copied link never reaches the model
        self.turns: dict[str, asyncio.Task] = {}
        self.jobs: set[asyncio.Task] = set()  # started from the page, without the model
        self.pair_code, self.pair_expires, self.pair_tries = "", 0.0, 0

    def connect(self, settings=None):
        """Use the model in the settings, and its backups. Raises RuntimeError."""
        self.agent.provider = providers.make(settings or self.settings, self.rests,
                                             lambda text: self.bus.publish({"type": "notice", "detail": text}), self.engine)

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
    text: str = Field(max_length=20_000)
    media: list[str] = Field(default=[], max_length=pictures.MOST)


class AnswerIn(BaseModel):
    digest: str = Field(max_length=64)
    approve: bool


class ModelIn(BaseModel):
    provider: str = Field(max_length=70)
    model: str = Field(default="", max_length=200, pattern=r"^[\w\-./:@+ ]*$")
    url: str = Field(default="", max_length=100)


class BackupsIn(BaseModel):
    backups: list[ModelIn] = Field(max_length=MAX_BACKUPS)


class ListenIn(ModelIn):
    language: str = Field(default="", max_length=8, pattern=r"^[A-Za-z\-]*$")


class SpeakIn(ModelIn):
    voice: str = Field(default="", max_length=100, pattern=r"^[\w\-./:@+ ]*$")


class TextIn(BaseModel):
    text: str = Field(min_length=1, max_length=1000)


class ServiceIn(BaseModel):
    url: str = Field(max_length=300)


class KeyIn(BaseModel):
    key: str = Field(max_length=400)


class InstructionsIn(BaseModel):
    text: str = Field(max_length=2000)


class RestoreIn(BaseModel):
    session_id: str = Field(pattern=SESSION)
    path: str = Field(min_length=1, max_length=500)


class PhoneIn(BaseModel):
    on: bool
    address: str = Field(default="", max_length=15)


class PathIn(BaseModel):
    path: str = Field(min_length=1, max_length=1000)


class UpdateIn(BaseModel):
    version: str = Field(max_length=20)


class SwitchIn(BaseModel):
    on: bool


class PairIn(BaseModel):
    code: str = Field(max_length=20)
    name: str = Field(min_length=1, max_length=60)


def create_app(state: State, hosts: set[str]) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, max_body_size=1_000_000)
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

    @app.get("/theme.js")
    async def theme():
        return FileResponse(WEB / "theme.js", media_type="text/javascript")

    @app.get("/app.css")
    async def style():
        return FileResponse(WEB / "app.css")

    @app.get("/figtree.ttf")
    async def font():
        return FileResponse(WEB / "figtree.ttf", media_type="font/ttf")

    @app.get("/api/status")
    async def status(request: Request):
        return {"you": request.scope["identity"], "version": __version__, "model": providers.describe(state.settings), "tools": sorted(state.gate.tools()),
                "phone_access": state.lan is not None, "busy": sorted(state.turns), "voice": voice.describe(state.settings)}

    def use(**changes) -> dict:
        """Switch to other settings for the model, and remember them."""
        if state.turns:
            raise HTTPException(409, "wait for the current answer first")
        try:
            state.connect(dataclasses.replace(state.settings, **changes))
        except RuntimeError as e:
            raise HTTPException(409, str(e))
        config.save(state.settings, **changes)
        for name, value in changes.items():
            setattr(state.settings, name, value)
        return providers.describe(state.settings)

    async def checked(body: ModelIn) -> dict:
        """A choice that can be used, or a clear refusal."""
        if body.provider == "builtin":
            try:
                if not state.engine.there:
                    raise engine.NoEngine("This copy of Laxmana came without llama.cpp, so it can't run a model itself.")
                state.shelf.files(body.model)
            except engine.NoEngine as e:
                raise HTTPException(409, str(e))
            return {"provider": "builtin", "model": body.model}
        if body.provider == "local" and body.model.strip():
            try:
                return {"provider": "local", "model": body.model, "url": connect.local_url(body.url)}
            except ValueError as e:
                raise HTTPException(422, str(e))
        if body.provider not in services.everything(state.settings) or not body.model.strip():
            raise HTTPException(422, "choose a model")
        keys = await asyncio.to_thread(services.keys, state.settings, body.provider)
        if not keys:
            raise HTTPException(409, f"No {services.find(state.settings, body.provider).name} key saved. Add one first.")
        try:  # so a model that is gone is reported now, not in the middle of a chat
            await connect.check_key(services.find(state.settings, body.provider), services.url(state.settings, body.provider),
                                    next(iter(keys.values())), body.model)
        except RuntimeError as e:
            raise HTTPException(409, str(e))
        return {"provider": body.provider, "model": body.model}

    @app.post("/api/model")
    async def set_model(body: ModelIn, request: Request):
        owner(request)
        if body.provider == "fake":
            return switch({"provider": "fake"})
        if state.turns:
            raise HTTPException(409, "wait for the current answer first")
        return switch(await checked(body))

    def switch(choice: dict) -> dict:
        """The owner's choice, already checked."""
        s, id = state.settings, choice["provider"]
        if id in providers.HERE:  # coming from a cloud, its backups go, so that nothing leaves this computer by surprise
            here = {"backups": [b for b in s.backups if s.provider in providers.HERE or b["provider"] in providers.HERE]}
            now = use(provider="local", local_model=choice["model"], local_url=choice["url"], **here) if id == "local" else use(
                provider="builtin", builtin_model=choice["model"], **here)
        else:
            now = use(provider=id, **({"model": choice["model"]} if id != "fake" else {}))
        state.wanted = ""
        if id == "builtin":
            state.rests.forget("builtin")
            work(warm(choice["model"]))
        elif not any(b["provider"] == "builtin" for b in s.backups):
            work(state.engine.stop())  # gives its memory back
        return now

    def work(job) -> asyncio.Task:
        """Goes on without the page that asked for it."""
        task = asyncio.create_task(job)
        state.jobs.add(task)
        task.add_done_callback(state.jobs.discard)
        return task

    async def look_at_graphics():
        try:
            state.graphics = await asyncio.to_thread(state.engine.graphics)
        except OSError:
            state.graphics = 0
        state.bus.publish({"type": "builtin"})

    async def warm(id: str):
        """Loads the model now, so that the first question does not have to wait for it."""
        with contextlib.suppress(engine.NoEngine):  # the page shows what went wrong
            await state.engine.ready(id)
            await state.agent.warm()

    @app.get("/api/builtin")
    async def builtin(request: Request):
        """The models that Laxmana can run itself, and how far a download or the loading is."""
        owner(request)
        e, s = state.engine, state.shelf
        if state.looking is None:  # that takes a moment, so the page does not wait for it
            state.looking = work(look_at_graphics())
        used = [state.settings.builtin_model] if state.settings.provider == "builtin" else []
        return {"there": e.there, "state": e.state, "problem": s.problem or e.problem, "failed": s.failed or e.id, "getting": s.progress(),
                "used": used[0] if used else "", "models": await asyncio.to_thread(s.describe, state.graphics)}

    @app.get("/api/builtin/nearby")
    async def nearby(request: Request):
        owner(request)
        return await asyncio.to_thread(state.shelf.nearby)

    @app.post("/api/builtin/stop")
    async def stop_download(request: Request):
        owner(request)
        await state.shelf.cancel()
        return {"ok": True}

    @app.post("/api/builtin/own")
    async def own_file(body: PathIn, request: Request):
        """A model file that is already on this computer. It stays where it is."""
        owner(request)
        try:
            return {"id": state.shelf.add(body.path)}
        except engine.NoEngine as e:
            raise HTTPException(422, str(e))

    @app.post("/api/builtin/{id}")
    async def get_model(id: str, request: Request):
        """Downloads a model and then uses it. Only the owner's button gets here, never the model in the chat."""
        owner(request)
        if not state.engine.there:
            raise HTTPException(409, "This copy of Laxmana came without llama.cpp, so it can't run a model itself.")
        try:
            download = state.shelf.get(id)
        except engine.NoEngine as e:
            raise HTTPException(409, str(e))
        state.wanted = id

        async def then_use_it():
            if not await download:
                return
            while state.turns:  # a running answer goes on with its own model
                await asyncio.sleep(0.3)
            if state.wanted == id:  # unless another one was chosen meanwhile
                now = switch({"provider": "builtin", "model": id})
                state.bus.publish({"type": "notice", "detail": f"{now['name'].partition(': ')[2]} is here, and answers from now on."})
        work(then_use_it())
        return {"ok": True}

    @app.delete("/api/builtin/{id}")
    async def remove_model(id: str, request: Request):
        owner(request)
        s = state.settings
        if {"provider": "builtin", "model": id} in providers.choices(s):
            raise HTTPException(409, "This model is in use. Choose another one first.")
        try:
            await asyncio.to_thread(state.shelf.remove, id)
        except (engine.NoEngine, OSError) as e:
            raise HTTPException(409, str(e))
        return {"ok": True}

    @app.post("/api/backups")
    async def set_backups(body: BackupsIn, request: Request):
        """The whole list, in the order they are asked. Only new ones are checked."""
        owner(request)
        old, out = state.settings.backups, []
        for b in body.backups:
            choice = {"provider": b.provider, "model": b.model, **({"url": b.url} if b.provider == "local" else {})}
            out.append(choice if choice in old else await checked(b))
        return use(backups=[c for i, c in enumerate(out) if c not in out[:i]])

    @app.get("/api/services")
    async def list_services(request: Request):
        """Which services there are and which keys are saved, by name and last letters only."""
        owner(request)
        found = await asyncio.to_thread(lambda: {id: services.keys(state.settings, id) for id in services.everything(state.settings)})
        return [{"id": id, "name": s.name, "page": s.page, "own": id in state.settings.services,
                 "keys": [{"name": name, "ends": key[-4:]} for name, key in found[id].items()]}
                for id, s in services.everything(state.settings).items()]

    @app.post("/api/services")
    async def add_service(body: ServiceIn, request: Request):
        owner(request)
        try:
            url = services.own_url(body.url)
        except ValueError as e:
            raise HTTPException(422, str(e))
        id = services.own_id(url)
        use(services={**state.settings.services, id: url})
        return {"id": id}

    @app.delete("/api/services/{service}")
    async def remove_service(service: str, request: Request):
        """Only one the user added. Its keys go too."""
        owner(request)
        if service not in state.settings.services:
            raise HTTPException(404, "no such service")
        await forget_keys(service, None)
        return use(services={k: v for k, v in state.settings.services.items() if k != service},
                   backups=[b for b in state.settings.backups if b["provider"] != service])

    @app.get("/api/models/local")
    async def local_models(request: Request, address: str = ""):
        owner(request)
        try:
            return await connect.scan(address[:100])
        except ValueError as e:
            raise HTTPException(422, str(e))

    def service_for(id: str):
        try:
            return services.find(state.settings, id), services.url(state.settings, id)
        except LookupError:
            raise HTTPException(404, "no such service")

    @app.get("/api/models/{service}")
    async def cloud_models(service: str, request: Request):
        owner(request)
        about, url = service_for(service)
        keys = await asyncio.to_thread(services.keys, state.settings, service)
        models, problem = [], ""
        if keys or about.asks:  # some services show their list to everyone
            try:
                models = await connect.cloud_models(about.name, url, next(iter(keys.values()), ""))
            except RuntimeError as e:
                problem = str(e)
        return {"key_saved": bool(keys), "models": models, "problem": problem, "suggested": about.asks}

    @app.post("/api/keys/{service}")
    async def save_key(service: str, body: KeyIn, request: Request):
        """Adds one more key. It goes to its service to be checked and to the system password store. It is never sent back or logged."""
        owner(request)
        about, url = service_for(service)
        key = body.key.strip()
        if not connect.KEY.fullmatch(key):
            raise HTTPException(422, "that does not look like a key" + (". NVIDIA's start with nvapi-" if service == "nvidia" else ""))
        try:
            if key in (await asyncio.to_thread(services.keys, state.settings, service)).values():
                raise RuntimeError("this key is already saved")
            await connect.check_key(about, url, key)
            name = await asyncio.to_thread(services.new_name, state.settings, service)
            await asyncio.to_thread(vault.save, name, key)
        except (RuntimeError, ValueError) as e:
            raise HTTPException(409, str(e))
        state.gate.private.append(key)
        if name != about.key:
            state.settings.keys = {**state.settings.keys, service: [*state.settings.keys.get(service, []), name]}
            config.save(state.settings, keys=state.settings.keys)
        state.rests.forget(service)
        again()
        return {"key_saved": True}

    def again():
        """The keys changed. A running answer goes on with the old ones."""
        try:
            state.connect()
        except RuntimeError:  # the last key of the model in use is gone
            use(provider="fake")

    async def forget_keys(service: str, wanted: str | None):
        names = await asyncio.to_thread(services.key_names, state.settings, service)
        for name in names if wanted is None else [n for n in names if n == wanted]:
            await asyncio.to_thread(vault.forget, name)
            names = [n for n in names if n != name]
        state.settings.keys = {**state.settings.keys, service: [n for n in names if n in state.settings.keys.get(service, [])]}
        config.save(state.settings, keys=state.settings.keys)
        state.rests.forget(service)

    @app.delete("/api/keys/{service}")
    async def forget_all_keys(service: str, request: Request, name: str | None = None):
        """One key, or without a name all keys of this service."""
        owner(request)
        service_for(service)
        if state.turns:
            raise HTTPException(409, "wait for the current answer first")
        await forget_keys(service, name)
        again()
        return {"key_saved": bool(await asyncio.to_thread(services.keys, state.settings, service)), "model": providers.describe(state.settings)}

    @app.get("/api/voice")
    async def voices(request: Request):
        owner(request)
        found = await asyncio.to_thread(lambda: {id: bool(services.keys(state.settings, id)) for id in services.everything(state.settings)})
        return {"listen": voice.chosen(state.settings, "listen"), "speak": voice.chosen(state.settings, "speak"),
                "services": [{"id": id, "name": s.name, "key_saved": found[id], **(vars(voice.KNOWN[id]) if id in voice.KNOWN else {})}
                             for id, s in services.everything(state.settings).items() if id in voice.KNOWN or id in state.settings.services]}

    @app.get("/api/voice/models")
    async def voice_models(request: Request, address: str = ""):
        owner(request)
        return await voice.models(address[:100])

    def spoken(body: ModelIn, *more: str) -> dict:
        """A choice for speech in the form that the settings keep."""
        if body.provider not in ("local", *services.everything(state.settings)) or not body.model.strip():
            raise HTTPException(422, "choose who does it, and a model")
        choice = {"provider": body.provider, "model": body.model.strip(), **{k: getattr(body, k).strip() for k in more}}
        if body.provider == "local":
            try:
                choice["url"] = connect.local_url(body.url)
            except ValueError as e:
                raise HTTPException(422, str(e))
        return choice

    def keep(kind: str, choice: dict) -> dict:
        setattr(state.settings, kind, choice)
        config.save(state.settings, **{kind: choice})
        return voice.describe(state.settings)

    @app.post("/api/voice/listen")
    async def set_listen(body: ListenIn, request: Request):
        """Used only if it answers now. It gets one second of silence."""
        owner(request)
        if not body.provider:
            return keep("listen", {})
        choice = spoken(body, "language")
        try:
            await voice.transcribe(state.settings, voice.silence(), choice)
        except RuntimeError as e:
            raise HTTPException(409, str(e))
        return keep("listen", choice)

    @app.post("/api/voice/speak")
    async def set_speak(body: SpeakIn, request: Request):
        """Used only if it answers now. It has to say one word."""
        owner(request)
        if not body.provider:
            return keep("speak", {})
        choice = spoken(body, "voice")
        try:
            await voice.say(state.settings, "Hello.", choice)
        except RuntimeError as e:
            raise HTTPException(409, str(e))
        return keep("speak", choice)

    async def received(request: Request, most: int, too_big: str) -> bytes:
        """The body of a request, but never more than this."""
        data = bytearray()
        async for part in request.stream():
            data += part
            if len(data) > most:
                raise HTTPException(413, too_big)
        return bytes(data)

    @app.post("/api/listen", max_body_size=OWN_LIMIT)
    async def listen(request: Request):
        """A WAV recording becomes text for the message box. It is not kept, and it is not sent as a message."""
        sound = await received(request, voice.LONGEST, "this recording is too long")
        if not sound.startswith(b"RIFF"):
            raise HTTPException(422, "send a WAV recording")
        try:
            return {"text": await voice.transcribe(state.settings, sound)}
        except RuntimeError as e:
            raise HTTPException(409, str(e))

    @app.post("/api/speak")
    async def speak(body: TextIn):
        try:
            kind, sound = await voice.say(state.settings, body.text)
        except RuntimeError as e:
            raise HTTPException(409, str(e))
        return Response(sound, media_type=kind)

    @app.get("/api/instructions")
    async def instructions(request: Request):
        owner(request)
        return {"text": state.settings.instructions}

    @app.post("/api/instructions")
    async def set_instructions(body: InstructionsIn, request: Request):
        owner(request)
        state.settings.instructions = body.text.strip()
        config.save(state.settings, instructions=state.settings.instructions)
        return {"text": state.settings.instructions}

    @app.post("/api/chat", status_code=202)
    async def chat(body: ChatIn):
        if not (body.text or body.media):
            raise HTTPException(422, "write something first")
        media = state.store.waiting_media(body.session_id, body.media) if body.media else []
        if media is None:
            raise HTTPException(409, "the pictures are gone. Add them again")
        if body.session_id in state.turns:
            state.agent.steer(body.session_id, body.text, media)
            return {"started": False, "added": True}

        async def work():
            sid = body.session_id
            try:
                await state.agent.turn(sid, body.text, media)
            except asyncio.CancelledError:
                state.bus.publish({"type": "error", "session_id": sid, "detail": "Stopped. An admin command that already started may still be running."})
            except Exception as e:
                state.bus.publish({"type": "error", "session_id": sid, "detail": str(e) if isinstance(e, RuntimeError) else f"{type(e).__name__}: {e}"})
            finally:
                state.turns.pop(sid, None)
                state.bus.publish({"type": "idle", "session_id": sid})

        state.turns[body.session_id] = asyncio.create_task(work())
        return {"started": True}

    @app.post("/api/media", max_body_size=OWN_LIMIT)
    async def add_media(request: Request, session_id: str = Query(pattern=SESSION), label: str = Query("Picture", min_length=1, max_length=120)):
        """One picture for the next message in this chat, as the body of the request."""
        data = await received(request, pictures.LARGEST, "this picture is too big")
        try:
            mime, tokens = pictures.check(data)
        except ValueError as e:
            raise HTTPException(422, str(e))
        return {"id": state.store.add_media(session_id, " ".join(label.split()), mime, tokens, data)}

    @app.get("/api/media/{media_id}")
    async def media(media_id: str):
        if found := state.store.media(media_id):
            return Response(found["data"], media_type=found["mime"])
        raise HTTPException(404, "no such picture")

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
    async def messages(session_id: str, before: int = 2**62):
        return state.store.messages(session_id, 100, before)  # app.js knows this number

    @app.get("/api/events")
    async def events(request: Request, drafts: bool = False):
        token, client = request.scope["token"], request.scope["client"]
        queue: asyncio.Queue = asyncio.Queue(maxsize=200)
        state.bus.queues[queue] = drafts
        if request.scope["identity"]["owner"] and request.headers.get("user-agent", "").endswith(" Laxmana"):
            print("Laxmana's own window opened the page", file=sys.stderr, flush=True)  # for the log, if somebody sees an empty window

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
                state.bus.queues.pop(queue, None)

        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.get("/api/approvals")
    async def approvals():
        return state.gate.pending()

    @app.post("/api/approvals/{approval_id}")
    async def answer(approval_id: str, body: AnswerIn, request: Request):
        you = request.scope["identity"]
        result = state.gate.answer(approval_id, body.digest, body.approve, you["name"] if you["owner"] else f"phone: {you['name']}")
        if result != "ok":
            raise HTTPException(410 if result == "gone" else 409, result)
        return {"ok": True}

    def phone_access() -> dict:
        return {"on": state.lan is not None, "url": state.lan["url"] if state.lan else "", "addresses": phones.addresses()}

    @app.get("/api/phone")
    async def phone(request: Request):
        owner(request)
        return await asyncio.to_thread(phone_access)

    @app.post("/api/phone")
    async def set_phone(body: PhoneIn, request: Request):
        """Lets paired phones in from this computer's own network, or shuts them all out. Remembered for the next start."""
        owner(request)
        if not state.phones:
            raise HTTPException(409, "phone access is not possible here")
        try:
            await (state.phones.open(body.address) if body.on else state.phones.close())
        except (RuntimeError, phones.BadAddress) as e:
            raise HTTPException(409, str(e))
        state.settings.phone_access, state.settings.phone_address = body.on, state.phones.fixed if body.on else ""
        config.save(state.settings, phone_access=body.on, phone_address=state.settings.phone_address)
        return await asyncio.to_thread(phone_access)

    @app.post("/api/pair/start")
    async def pair_start(request: Request):
        owner(request)
        if not state.lan:
            raise HTTPException(409, "phone access is off. Turn it on first")
        state.pair_code = "".join(secrets.choice(CODE_LETTERS) for _ in range(10))
        state.pair_expires, state.pair_tries = time.time() + PAIR_SECONDS, 0
        link = "laxmana://pair?" + urlencode({"u": state.lan["url"], "c": state.pair_code, "f": state.lan["fingerprint"],
                                                 **({"n": state.lan["name"]} if state.lan.get("name") else {})})
        out = io.BytesIO()
        segno.make(link, error="m").save(out, kind="png", scale=6, border=4)
        return {"link": link, "expires": state.pair_expires,
                "qr": "data:image/png;base64," + base64.b64encode(out.getvalue()).decode()}

    @app.post("/api/pair", max_body_size=2000)  # the only door that is open to strangers
    async def pair(body: PairIn):
        state.pair_tries += 1
        good = (state.pair_code and time.time() < state.pair_expires and state.pair_tries <= 5
                and hmac.compare_digest(body.code.upper().encode(), state.pair_code.encode()))
        if not good:
            if state.pair_tries >= 5:
                state.pair_code = ""
            raise HTTPException(403, "wrong or expired code")
        state.pair_code = ""  # single use
        name = visible(" ".join(body.name.split()))[:80] or "Phone"
        state.bus.publish({"type": "paired", "name": name})
        return {"token": state.store.add_device(name)}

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

    def newest() -> updates.Updates:
        if not state.updates:
            raise HTTPException(409, "updates are not possible here")
        return state.updates

    @app.get("/api/update")
    async def update(request: Request):
        owner(request)
        return newest().describe()

    @app.post("/api/update/look")
    async def look_for_update(request: Request):
        owner(request)
        try:
            await newest().look()
        except updates.NoUpdate as e:
            raise HTTPException(409, str(e))
        return newest().describe()

    @app.post("/api/update/automatic")
    async def look_every_day(body: SwitchIn, request: Request):
        owner(request)
        newest().wanted = state.settings.check_updates = body.on
        config.save(state.settings, check_updates=body.on)
        return newest().describe()

    @app.post("/api/update/install")
    async def install_update(body: UpdateIn, request: Request):
        """Only the owner's button gets here, never the model. The page shows how far it is."""
        owner(request)
        if state.turns or state.gate.pending():
            raise HTTPException(409, "wait for the current answer first")
        try:
            await newest().install(body.version)
        except updates.NoUpdate as e:
            raise HTTPException(409, str(e))
        return newest().describe()

    @app.get("/api/now")
    async def now(request: Request):
        owner(request)
        return {**await asyncio.to_thread(readers.figures), "next": next(iter(state.store.reminders()), None)}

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
