"""Builds what people download, on the system it is for. GitHub does this after every change (.github/workflows/package.yml):

    python packaging/build.py

Windows gets an installer and a Mac with Apple silicon gets a disk image, both in dist/. Inside are Laxmana's program from rust/, the
small program that shows its window (packaging/windows and packaging/mac), and llama.cpp. --folder stops before the installer is made."""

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
VERSION = re.search(r'^version = "(\d+\.\d+\.\d+)"', (ROOT / "rust" / "Cargo.toml").read_text(encoding="utf-8"), re.M).group(1)
MAC = sys.platform == "darwin"
PROGRAM = "laxmana" if MAC else "laxmana.exe"
TESTS = [name for name in os.environ if name.startswith("LAXMANA_TEST_UPDATE")]


def run(*argv, **more) -> str:
    print(">", *argv, flush=True)
    r = subprocess.run([str(a) for a in argv], text=True, encoding="utf-8", stdout=subprocess.PIPE, **more)
    if r.returncode:
        raise SystemExit(f"{argv[0]} failed ({r.returncode})\n{r.stdout}")
    return r.stdout.strip()


def flags() -> dict:
    """The environment for cargo."""
    if MAC:
        return {**os.environ, "MACOSX_DEPLOYMENT_TARGET": "12.0"}
    if "windows-msvc" in run("rustc", "-vV"):
        return {**os.environ, "RUSTFLAGS": "-C target-feature=+crt-static"}  # or it would need files that not every Windows has
    return dict(os.environ)


def server(folder: Path):
    """Laxmana itself: one program, made from rust/. The page and everything else it shows is inside it."""
    if TESTS:
        raise SystemExit(f"This would build a program that trusts somebody else's updates. Remove {', '.join(TESTS)} first.")
    folder.mkdir(parents=True, exist_ok=True)
    run("cargo", "build", "--release", "--locked", "--bin", "laxmana", cwd=ROOT / "rust", env=flags())
    made = ROOT / "rust" / "target" / "release" / PROGRAM
    if b"VCRUNTIME140" in made.read_bytes().upper():
        raise SystemExit("The program needs Microsoft's C++ files, and not every Windows has them.")
    shutil.copy2(made, folder)
    said = run(folder / PROGRAM, "--version")
    assert said == f"Laxmana {VERSION}", said


def runtime(folder: Path):
    """llama.cpp needs Microsoft's C++ files. Many programs install them, but a new Windows does not have them. Visual Studio brings
    copies that may be passed on with a program."""
    places = [Path(os.environ[v]) for v in ("ProgramFiles", "ProgramFiles(x86)") if v in os.environ]
    found = sorted(f for p in places for f in p.glob("Microsoft Visual Studio/*/*/VC/Redist/MSVC/*/x64/Microsoft.VC14*.CRT"))
    if not found:
        return print("NOTE: no Visual Studio here, so Microsoft's C++ files are not in this package. Don't publish it.")
    for f in (*found[-1].glob("msvcp140*.dll"), *found[-1].glob("vcruntime140*.dll")):
        shutil.copy2(f, folder)
        print("with", f.name)


def fill(folder: Path):
    """What both systems share. The program is in a folder of its own, because the window's program has the same name."""
    server(folder / "app")
    print(run(sys.executable, HERE / "llama.py", folder / "app" / "llama"))
    shutil.copy2(ROOT / "LICENSE", folder / "LICENSE.txt")


def windows(make_installer: bool):
    fill(STAGE)
    runtime(STAGE / "app" / "llama")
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
