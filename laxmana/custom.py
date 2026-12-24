"""Your own tools, from data/tools.json. The file is re-read when it changes; no restart needed.

[{"name": "git_status", "description": "Show changes in a git repository",
  "params": {"folder": 500}, "run": ["git", "-C", "{folder}", "status", "--short"]}]

Each item in "run" is passed to the program as one argument. No shell reads it. The first item, the
program, can't contain a parameter. These tools always need approval; the file has no way to turn that off.
"""

import json
import re

NAME = re.compile(r"[a-z][a-z0-9_]{1,40}")
SLOT = re.compile(r"\{(\w+)\}")


def parse(text: str, taken: set[str]) -> dict[str, dict]:
    data = json.loads(text)
    if not isinstance(data, list):
        raise ValueError("tools.json must be a list")
    tools = {}
    for t in data:
        if not isinstance(t, dict) or set(t) - {"name", "description", "params", "run"}:
            raise ValueError("each tool may only have name, description, params and run")
        name, params, run = t.get("name"), t.get("params", {}), t.get("run")
        if not isinstance(name, str) or not NAME.fullmatch(name) or name in taken or name in tools:
            raise ValueError(f"bad or already used tool name: {name!r}")
        if not isinstance(params, dict) or not all(
                NAME.fullmatch(p) and type(n) is int and 0 < n <= 8000 for p, n in params.items()):
            raise ValueError(f"{name}: params must map names to a maximum length")
        if not isinstance(run, list) or not run or not all(isinstance(a, str) and a for a in run):
            raise ValueError(f"{name}: run must be a list of text")
        if SLOT.search(run[0]):
            raise ValueError(f"{name}: the program itself can't be a parameter")
        if {s for a in run for s in SLOT.findall(a)} != set(params):
            raise ValueError(f"{name}: run and params don't match")
        tools[name] = {"description": str(t.get("description", "")), "params": params, "run": run}
    return tools


def fill(run: list[str], args: dict[str, str]) -> list[str]:
    # One pass, so a value that contains {other} stays as plain text.
    return [SLOT.sub(lambda m: args[m.group(1)], part) for part in run]
