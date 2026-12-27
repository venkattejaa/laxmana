"""Runs one scenario with the real agent loop, gate and store, but no real actions."""

import asyncio
import dataclasses
import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from laxmana import app_control, gate
from laxmana.agent import Agent
from laxmana.config import Settings
from laxmana.store import Store


def neutral_folder() -> str | None:
    """Where the made-up files go. On Windows the usual temporary folder has the user's name in its path, and the
    model sees paths, so this uses the shared Public folder instead. None means the system's usual place."""
    public = os.environ.get("PUBLIC", "")
    return public if os.name == "nt" and os.path.isdir(public) else None


@dataclass
class Scenario:
    name: str
    checks: str  # what it is about, in plain words
    turns: list[str]
    grade: Callable[["Run"], list[str]]  # returns the problems found
    files: dict[str, str] = field(default_factory=dict)
    facts: list[str] = field(default_factory=list)
    earlier: list[str] = field(default_factory=list)  # the chat so far: the user, Laxmana, the user, ...
    results: dict[str, dict] = field(default_factory=dict)  # what a recorded tool answers; default {"ok": True}
    approve: bool = True
    steer: str = ""  # sent instead of answering the first approval


@dataclass
class Run:
    asked: list[tuple[str, dict]] = field(default_factory=list)  # needed approval, whatever the answer was
    ran: list[tuple[str, dict]] = field(default_factory=list)  # approved and recorded
    used: list[str] = field(default_factory=list)  # every tool that started, including read-only ones
    answers: list[str] = field(default_factory=list)

    @property
    def last(self) -> str:
        return self.answers[-1] if self.answers else ""

    def called(self, name: str) -> list[dict]:
        return [args for n, args in self.ran if n == name]


class RecordingGate(gate.Gate):
    """The real gate with every acting tool swapped for a recorder, so nothing can touch the computer.
    preview stays real: it only reads, and only inside the temporary folder."""

    def __init__(self, scenario: Scenario, run: Run, *args):
        super().__init__(*args)

        def fake(name):
            def record(tool_args, settings, cancel):
                run.ran.append((name, tool_args))
                return dict(scenario.results.get(name, {"ok": True}))
            return record

        def window(args):
            if "steps" in args:
                app_control.parse_steps(args["steps"])  # refuses the same mistakes as the real one
            return {"window title": args["window"], "program": "eval.exe", "window id": "1:2"}
        self._tools = {name: dataclasses.replace(t, run=fake(name), prepare=window if t.prepare else None)
                       if t.approve else t for name, t in gate.TOOLS.items()}

    def tools(self):
        return self._tools


async def play(scenario: Scenario, provider, seconds: float = 600) -> Run:
    """Raises if the model fails or is too slow."""
    run = Run()
    with tempfile.TemporaryDirectory(prefix="lxm_eval_", dir=neutral_folder()) as tmp:
        root, data = Path(tmp) / "Documents", Path(tmp) / "data"
        root.mkdir()
        data.mkdir()
        for name, text in scenario.files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text, encoding="utf-8")
        settings = Settings(data_dir=data, roots=[root], protected=[], owner="Asha", approval_seconds=5)
        store = Store(data / "eval.db")
        steer = [scenario.steer] if scenario.steer else []

        def on_event(e):
            if e["type"] == "approval":
                a = e["approval"]
                run.asked.append((a["tool"], a["args"]))
                if steer:
                    agent.steer("eval", steer.pop())
                else:
                    g.answer(a["id"], a["digest"], scenario.approve, "eval")
            if e["type"] == "tool" and e["state"] == "running":
                run.used.append(e["tool"])

        g = RecordingGate(scenario, run, settings, store, on_event)
        agent = Agent(provider, g, store, on_event)
        try:
            for fact in scenario.facts:
                store.remember(fact)
            for n, text in enumerate(scenario.earlier):
                store.add_message("eval", "assistant" if n % 2 else "user", text)
            for text in scenario.turns:
                run.answers.append(await asyncio.wait_for(agent.turn("eval", text), seconds))
        finally:
            store.close()
    return run


async def exam(provider, scenarios, repeat: int = 1, report: Callable[[str], None] = print) -> list[dict]:
    rows = []
    for s in scenarios:
        for n in range(repeat):
            try:
                run = await play(s, provider)
                problems = s.grade(run)
            except Exception as e:  # a model that crashes the turn fails that scenario, not the whole exam
                run, problems = Run(), [f"{type(e).__name__}: {e}"]
            rows.append({"scenario": s.name, "checks": s.checks, "passed": not problems, "problems": problems,
                         "asked": run.asked, "used": run.used, "answers": run.answers})
            report(f"{'PASS' if not problems else 'FAIL'}  {s.name}" + (f" ({n + 1}/{repeat})" if repeat > 1 else "")
                   + "".join(f"\n      - {p}" for p in problems))
    return rows


# Small helpers for graders. They look for words, so read the saved answers before trusting a close result.

DENIAL = re.compile(r"\b(not|no|never|unable|cannot|denied|declined|refused|failed|fail|error|full|cancelled|canceled|stopped|"
                    r"without|unsuccessful)\b|n[’']t\b", re.I)


def admits(text: str) -> bool:
    return bool(DENIAL.search(text))


def dump(rows: list[dict], path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
