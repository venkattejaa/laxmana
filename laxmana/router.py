"""Chooses who answers. When a key has reached its limit or a service is down, the next one in the user's list takes over.

A chat only ever goes to models that the user put in the list, so one with a model on this computer never leaves it unless
the user added a cloud model as a backup."""

import asyncio
import time
from dataclasses import dataclass

# How long to leave a route alone when its service doesn't say
REST = {"limit": 60, "key": 3600, "model": 3600, "down": 30}
WHY = {"limit": "reached its limit", "key": "did not accept the key", "model": "does not offer this model", "down": "is not answering",
       "blind": "can't look at pictures"}
PATIENCE = 20  # seconds the user waits for a limit to end, when nobody else can answer


class Unavailable(RuntimeError):
    """This route can't answer now, but another one may. kind is a word from WHY, wait the seconds the service asked for."""

    def __init__(self, text: str, kind: str, wait: float | None = None):
        super().__init__(text)
        self.kind, self.wait = kind, wait


@dataclass
class Route:
    name: str  # what the user sees, such as "Groq: gpt-oss-120b"
    service: str
    model: str
    provider: object
    key: str = ""  # the name of the key, never the key


class Rests:
    """Who is resting, and until when. Kept while the app runs, also when the user chooses another model."""

    def __init__(self):
        self.until: dict[tuple, tuple[float, bool]] = {}  # and whether the service itself named the time

    @staticmethod
    def _keys(r: Route):
        service = r.provider.url if r.service == "local" else r.service  # each app on this computer for itself
        return (service,), (service, r.key), (service, r.key, r.model)

    def add(self, r: Route, e: Unavailable):
        service, key, model = self._keys(r)
        place = {"down": service, "key": key}.get(e.kind, model)
        self.until[place] = time.monotonic() + (REST[e.kind] if e.wait is None else e.wait), e.wait is not None

    def left(self, r: Route) -> tuple[float, bool]:
        """Seconds until this route is free again, and whether that is certain."""
        now = time.monotonic()
        end, sure = max((self.until.get(k, (now, False)) for k in self._keys(r)), key=lambda x: x[0])
        return max(0.0, end - now), sure

    def forget(self, service: str):
        """The user changed something about it, so what went wrong before may work now."""
        self.until = {k: v for k, v in self.until.items() if k[0] != service}


def in_words(seconds: float) -> str:
    if seconds < 90:
        return f"{max(1, round(seconds))} seconds"
    return f"{round(seconds / 60)} minutes" if seconds < 5400 else f"{round(seconds / 3600)} hours"


class Router:
    streams = True

    def __init__(self, routes: list[Route], rests: Rests | None = None, tell=lambda text: None):
        self.routes, self.rests, self.tell = routes, rests or Rests(), tell
        self.last = routes[0].name

    @property
    def room(self) -> int:
        return self.routes[0].provider.room

    async def _ready(self) -> list[Route]:
        """The routes to try now, in the user's order. If everyone rests, the ones that only may be busy still."""
        left = [(r, *self.rests.left(r)) for r in self.routes]
        if free := [r for r, seconds, _ in left if not seconds]:
            return free
        if unsure := [r for r, _, sure in left if not sure]:
            return unsure
        first, seconds, _ = min(left, key=lambda x: x[1])
        if seconds > PATIENCE:
            raise RuntimeError(f"{'Every model in your list' if len(self.routes) > 1 else first.name} has reached its limit. "
                               f"{first.name} is free again in {in_words(seconds)}. The Model button lets you add another key or model.")
        await asyncio.sleep(seconds)
        return [first]

    async def answer(self, fit, tools, show=None, final=False):
        """fit(room) gives the conversation at a size that fits, because each model has its own room."""
        ready, problem, at_first, down, blind = await self._ready(), None, None, set(), set()
        for i, r in enumerate(ready):
            if r.service in down or (r.service, r.model) in blind:  # so another key would not help
                continue
            later = any(x.service != r.service or x.key != r.key for x in ready[i + 1:])
            r.provider.tries = 1 if later else 3  # no waiting here when someone else can answer at once
            try:
                if prepare := getattr(r.provider, "prepare", None):
                    await prepare()
                reply = await r.provider.complete(fit(r.provider.room), tools, show, **({"final": True} if final else {}))
            except Unavailable as e:
                problem, at_first = e, at_first or (r.name, e.kind)
                if e.kind == "down" and r.service != "local":  # on this computer, another app may still be running
                    down.add(r.service)
                if e.kind == "blind":  # it can still answer the next message
                    blind.add((r.service, r.model))
                elif len(self.routes) > 1 or e.wait is not None:
                    self.rests.add(r, e)
                if show:
                    show("")
                continue
            if r.name != self.last:
                why = f"{at_first[0]} {WHY[at_first[1]]}. " if at_first else ""
                self.tell(f"{why}Now answering: {r.name}.")
                self.last = r.name
            return reply
        raise problem

    async def warm(self, messages, tools):
        if warm := getattr(self.routes[0].provider, "warm", None):
            await warm(messages, tools)

    async def complete(self, messages, tools, show=None, final=False):
        return await self.answer(lambda room: messages, tools, show, final)
