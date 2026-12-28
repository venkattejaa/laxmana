"""Checks on the source itself: only executor.py, desktop.py, app_control.py and noca.py may act on the computer, and only
gate.py may use them. noca.py is only for app_control.py."""

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).parent.parent / "laxmana"
BANNED_NAMES = {"eval", "exec", "compile", "__import__"}
BANNED_ATTRS = {"system", "popen", "startfile", "spawnl", "spawnv", "execv", "Popen", "rmtree", "unlink",
                "create_subprocess_exec", "create_subprocess_shell"}


@pytest.mark.parametrize("path", sorted(SRC.glob("*.py")), ids=lambda p: p.name)
def test_only_four_modules_can_act(path):
    source = ast.parse(path.read_text(encoding="utf-8"))
    imports = {a.name for node in ast.walk(source) if isinstance(node, (ast.Import, ast.ImportFrom)) for a in node.names} | {
        getattr(node, "module", None) for node in ast.walk(source)}
    assert "noca" not in imports or path.name == "app_control.py", path.name
    if path.name in ("executor.py", "desktop.py", "app_control.py", "noca.py"):
        return
    for node in ast.walk(source):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = {a.name for a in node.names} | {getattr(node, "module", None)}
            assert not names & {"subprocess", "ctypes", "shutil", "pty"}, path.name
            assert not names & {"executor", "desktop", "app_control"} or path.name == "gate.py", path.name
        if isinstance(node, ast.Name):
            assert node.id not in BANNED_NAMES, (path.name, node.id)
        if isinstance(node, ast.Attribute):
            assert node.attr not in BANNED_ATTRS, (path.name, node.attr)


def test_old_password_is_never_imported():
    from laxmana import services
    assert not any(services.owner_of(n) for n in ("SUDO_PASSWORD", "SUDO_PASS", "NVIDIA_NIM_KEY_1_PASS", "PASSWORD"))
