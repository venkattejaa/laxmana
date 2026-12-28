"""Checks on the source itself: only executor.py, desktop.py and app_control.py may act on the computer for a model, and only
gate.py may use them. Three more files may do exactly one thing each, and only for the owner's own buttons."""

import ast
import shutil
import subprocess
from pathlib import Path

import pytest

SRC = Path(__file__).parent.parent / "laxmana"
BANNED_NAMES = {"eval", "exec", "compile", "__import__"}
BANNED_ATTRS = {"system", "popen", "startfile", "spawnl", "spawnv", "execv", "Popen", "rmtree", "unlink",
                "create_subprocess_exec", "create_subprocess_shell"}
ONE_THING = {"engine.py": {"subprocess", "Popen", "ctypes"},  # starts llama.cpp's server, and lets Windows end it with us
             "models.py": {"shutil", "unlink"},  # looks how full the disk is, and deletes a model it downloaded
             "updates.py": {"unlink"}}  # deletes the update it fetched before
OWNERS = {"engine", "models", "updates"}


@pytest.mark.parametrize("path", sorted(SRC.glob("*.py")), ids=lambda p: p.name)
def test_only_three_modules_can_act(path):
    if path.name in ("executor.py", "desktop.py", "app_control.py"):
        return
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = {a.name for a in node.names} | {getattr(node, "module", None)}
            assert not names & {"subprocess", "ctypes", "shutil", "pty"} - ONE_THING.get(path.name, set()), path.name
            assert not names & {"executor", "desktop", "app_control"} or path.name == "gate.py", path.name
        if isinstance(node, ast.Name):
            assert node.id not in BANNED_NAMES, (path.name, node.id)
        if isinstance(node, ast.Attribute):
            assert node.attr not in BANNED_ATTRS - ONE_THING.get(path.name, set()), (path.name, node.attr)


@pytest.mark.parametrize("name", ["gate.py", "agent.py", "executor.py", "desktop.py", "app_control.py", "phones.py"])
def test_no_tool_and_no_phone_can_download_a_model_start_one_or_update(name):
    for node in ast.walk(ast.parse((SRC / name).read_text(encoding="utf-8"))):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            assert not ({a.name for a in node.names} | {getattr(node, "module", None)}) & OWNERS, name
        if isinstance(node, ast.Attribute):
            assert node.attr not in {"shelf", "updates"}, (name, node.attr)


def test_old_password_is_never_imported():
    from laxmana import services
    assert not any(services.owner_of(n) for n in ("SUDO_PASSWORD", "SUDO_PASS", "NVIDIA_NIM_KEY_1_PASS", "PASSWORD"))


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
@pytest.mark.parametrize("path", sorted((SRC / "web").glob("*.js")), ids=lambda p: p.name)
def test_the_page_can_be_read(path):
    """Two things with one name stopped the whole page. test_page.py notices that too, but it takes minutes."""
    r = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
