"""Builds what people download, on the system it is for. GitHub does this for every release (.github/workflows/package.yml):

    uv run --no-project --python 3.12 python packaging/build.py

Windows gets an installer and a Mac with Apple silicon gets a disk image, both in dist/. Each has its own ordinary Python,
the exact packages from uv.lock and the files of laxmana/ that are in git. --folder stops before the installer is made."""

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import webview2

ROOT = Path(__file__).resolve().parent.parent
HERE = ROOT / "packaging"
STAGE = ROOT / "build" / "stage"
DIST = ROOT / "dist"
VERSION = re.search(r'^version = "(\d+\.\d+\.\d+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M).group(1)
MAC = sys.platform == "darwin"
# Parts of Python that Laxmana does not use. They would make the download a third bigger.
NOT_NEEDED = ["test", "idlelib", "tkinter", "turtledemo", "ensurepip", "lib2to3", "pydoc_data", "__pycache__", "tcl", "tcl8*", "tk8*",
              "tcl9*", "tk9*", "itcl*", "thread*[0-9]", "include", "libs", "share", "Scripts", "pip*", "config-3*", "pkgconfig", "tcl*.dll",
              "tk*.dll", "_tkinter*", "_test*", "_ctypes_test*", "_xxtestfuzz*", "libtcl*", "libtk*", "*.a", "EXTERNALLY-MANAGED",
              "idle3*", "pydoc3*", "2to3*", "python3*-config", "BUILD"]


def run(*argv, **more) -> str:
    print(">", *argv, flush=True)
    r = subprocess.run([str(a) for a in argv], text=True, encoding="utf-8", stdout=subprocess.PIPE, **more)
    if r.returncode:
        raise SystemExit(f"{argv[0]} failed ({r.returncode})\n{r.stdout}")
    return r.stdout.strip()


def python_in(folder: Path) -> Path:
    return folder / ("bin/python3" if MAC else "python.exe")


def fill(folder: Path):
    """Everything both systems share: Python, the packages and Laxmana itself."""
    run("uv", "python", "install", "3.12")
    found = Path(run("uv", "python", "find", "--managed-python", "--system", "--no-project", "3.12")).resolve()
    home = found.parent.parent if MAC else found.parent
    assert (home / ("lib/python3.12" if MAC else "Lib") / "os.py").exists(), f"not a whole Python: {home}"
    keep_a_few = shutil.ignore_patterns(*NOT_NEEDED)

    def leave_out(where, names):
        # Only Python's own parts. A package may have a folder with one of these names.
        return set() if "site-packages" in Path(where).parts and Path(where).name != "site-packages" else keep_a_few(where, names)
    shutil.copytree(home, folder / "python", symlinks=True, ignore=leave_out)
    python = python_in(folder / "python")

    wanted = ROOT / "build" / "requirements.txt"
    run("uv", "export", "--frozen", "--no-dev", "--quiet", "--output-file", wanted, cwd=ROOT)
    run("uv", "pip", "install", "--python", python, "--no-deps", "--require-hashes", "--only-binary", ":all:", "--link-mode", "copy",
        "-r", wanted)
    for name in run("git", "ls-files", "laxmana", cwd=ROOT).splitlines():
        to = folder / "app" / name
        to.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, to)
    shutil.copy2(HERE / "start.py", folder / "app")
    print(run(sys.executable, HERE / "llama.py", folder / "app" / "llama"))
    shutil.copy2(ROOT / "LICENSE", folder / "LICENSE.txt")
    # Made now and never checked again, so that nothing inside a signed Mac app changes later.
    subprocess.run([str(python), "-E", "-s", "-m", "compileall", "-q", "--invalidation-mode", "unchecked-hash", str(folder)],
                   stdout=subprocess.DEVNULL)
    run(python, "-E", "-s", "-B", "-c", "import cryptography, fastapi, httpx, keyring, psutil, segno, uvicorn")


def windows(make_installer: bool):
    fill(STAGE)
    webview2.fetch(STAGE)
    code = (HERE / "windows" / "Laxmana.cs").read_text(encoding="utf-8").replace("VERSION", VERSION)
    source = ROOT / "build" / "Laxmana.cs"
    source.write_text(code, encoding="utf-8")
    shutil.copy2(HERE / "windows" / "Laxmana.exe.config", STAGE)
    icon = HERE / "icons" / "Laxmana.ico"
    shutil.copy2(icon, STAGE)
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
    run(compiler, "/nologo", "/target:winexe", "/platform:x64", "/optimize", "/codepage:65001", f"/win32icon:{icon}",
        f"/win32manifest:{HERE / 'windows' / 'Laxmana.manifest'}", f"/out:{STAGE / 'Laxmana.exe'}", "/r:System.Windows.Forms.dll",
        "/r:System.Drawing.dll", f"/r:{STAGE / 'Microsoft.Web.WebView2.Core.dll'}", f"/r:{STAGE / 'Microsoft.Web.WebView2.WinForms.dll'}",
        source, HERE / "windows" / "PageWindow.cs")
    if make_installer:
        inno = next(p for p in (Path(os.environ[v]) / "Inno Setup 6" / "ISCC.exe" for v in ("ProgramFiles(x86)", "ProgramFiles")) if p.exists())
        run(inno, "/Q", f"/DVersion={VERSION}", f"/DStage={STAGE}", f"/DOut={DIST}", HERE / "windows" / "Laxmana.iss")


def mac(make_installer: bool):
    app = STAGE / "Laxmana.app"
    inside = app / "Contents"
    (inside / "MacOS").mkdir(parents=True)
    fill(inside / "Resources")
    (inside / "Info.plist").write_text((HERE / "mac" / "Info.plist").read_text(encoding="utf-8").replace("VERSION", VERSION), encoding="utf-8")
    shutil.copy2(HERE / "icons" / "menu.png", inside / "Resources")
    sizes = ROOT / "build" / "Laxmana.iconset"
    sizes.mkdir()
    for s in (16, 32, 128, 256, 512):
        for times, name in ((1, ""), (2, "@2x")):
            run("sips", "-z", s * times, s * times, HERE / "icons" / "mac.png", "--out", sizes / f"icon_{s}x{s}{name}.png")
    run("iconutil", "-c", "icns", sizes, "-o", inside / "Resources" / "Laxmana.icns")
    run("swiftc", "-O", "-swift-version", "5", "-target", "arm64-apple-macos12.0", "-o", inside / "MacOS" / "Laxmana",
        HERE / "mac" / "Laxmana.swift")

    # Without a paid Apple account the signature only proves that nothing changed since this moment.
    for f in inside.rglob("*"):
        if f.is_file() and not f.is_symlink() and f.open("rb").read(4) in (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe"):
            if subprocess.run(["codesign", "--verify", "--strict", str(f)], capture_output=True).returncode:
                run("codesign", "--force", "--sign", "-", f)
    run("codesign", "--force", "--sign", "-", "--identifier", "app.laxmana.mac", app)
    run("codesign", "--verify", "--deep", "--strict", app)
    if make_installer:
        (STAGE / "Applications").symlink_to("/Applications")
        shutil.copy2(HERE / "mac" / "If your Mac says Not Opened.txt", STAGE)
        for tries in range(5):  # a Mac sometimes still looks at the new files and says "Resource busy"
            try:
                run("hdiutil", "create", "-volname", "Laxmana", "-srcfolder", STAGE, "-ov", "-format", "UDZO",
                    DIST / f"Laxmana-{VERSION}-Mac-AppleSilicon.dmg")
                break
            except SystemExit:
                if tries == 4:
                    raise
                time.sleep(5)


def main():
    for folder in (ROOT / "build", DIST):  # both are only ever written by this file
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir()
    STAGE.mkdir()
    (mac if MAC else windows)("--folder" not in sys.argv)
    size = sum(f.stat().st_size for f in STAGE.rglob("*") if f.is_file() and not f.is_symlink())
    print(f"installed size {size / 1e6:.0f} MB")
    for f in DIST.iterdir():
        print(f"{f.name}  {f.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
