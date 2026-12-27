"""Signs the phone app for a release, on the maintainer's own computer. The key never goes to GitHub:

    uv run python packaging/sign_android.py                     fetches the app that GitHub built for this version, and signs it
    uv run python packaging/sign_android.py path/to/laxmana-unsigned.apk
    uv run python packaging/sign_android.py --backup E:/        copies the key and its password, for example to a USB stick

Android installs an update only if it has the same key as the version before. If the key is lost, everybody has to remove the app
and pair again, so keep a backup somewhere safe. Anybody who has it can make updates that phones accept.

The first run makes the key. Tools: a JDK in ~/Android/jdk-17 and Google's build tools in ~/Android/Sdk, or JAVA_HOME and ANDROID_HOME."""

import hashlib
import os
import re
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

import keyring

ROOT = Path(__file__).resolve().parent.parent
TOOLS = Path.home() / "Android"
KEY = TOOLS / "signing" / "laxmana-release.jks"
STORE, NAME = "laxmana-android-signing", "laxmana-release.jks"
END = ".exe" if os.name == "nt" else ""


def password() -> str:
    saved = keyring.get_password(STORE, NAME)
    if KEY.exists() and saved:
        return saved
    if KEY.exists() or saved:
        raise SystemExit(f"{KEY} and its password in the system password store belong together, but one is missing. Restore the backup.")
    new = secrets.token_urlsafe(32)
    KEY.parent.mkdir(parents=True, exist_ok=True)
    keyring.set_password(STORE, NAME, new)
    if keyring.get_password(STORE, NAME) != new:
        raise SystemExit("the system password store did not keep the password")
    tool("keytool", "-genkeypair", "-keystore", KEY, "-storetype", "PKCS12", "-storepass:env", "LAXMANA_KEY", "-alias", "laxmana",
         "-keyalg", "RSA", "-keysize", "4096", "-validity", "18250", "-dname", "CN=Laxmana", secret=new)
    print(f"Made a new signing key: {KEY}\nMake a backup of it now with --backup.")
    return new


def tool(name: str, *argv, secret: str = "") -> str:
    """The password goes through the environment, because other programs can see a command line."""
    java = Path(os.environ.get("JAVA_HOME") or TOOLS / "jdk-17")
    if name == "keytool":
        command = [java / "bin" / f"keytool{END}"]
    else:
        builds = Path(os.environ.get("ANDROID_HOME") or TOOLS / "Sdk") / "build-tools"
        newest = max(builds.iterdir(), key=lambda p: [int(n) for n in re.findall(r"\d+", p.name)])
        command = [newest / f"aapt2{END}"] if name == "aapt2" else [java / "bin" / f"java{END}", "-jar", newest / "lib" / "apksigner.jar"]
    r = subprocess.run([str(a) for a in [*command, *argv]], capture_output=True, text=True, env={**os.environ, "LAXMANA_KEY": secret})
    if r.returncode:
        raise SystemExit(f"{name} failed: {r.stderr or r.stdout}")
    return r.stdout


def git(*argv) -> bytes:
    r = subprocess.run([shutil.which("git"), *argv], cwd=ROOT, capture_output=True)
    if r.returncode:
        raise SystemExit(f"git {argv[0]} failed: {r.stderr.decode(errors='replace')}")
    return r.stdout


def fetched(version: str) -> Path:
    """The app that .github/workflows/release.yml built for this version"""
    git("fetch", "--quiet", "--depth", "1", "origin", f"refs/unsigned/v{version}")
    said = git("log", "-1", "--format=%s", "FETCH_HEAD").decode().strip()
    tagged = git("ls-remote", "origin", f"refs/tags/v{version}^{{}}", f"refs/tags/v{version}").decode().split()
    if not tagged or not any(said.endswith(f"built from {sha}") for sha in tagged):
        raise SystemExit(f"it was not built from v{version}: {said}")
    path = ROOT / "dist" / "laxmana-unsigned.apk"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(git("cat-file", "blob", "FETCH_HEAD:laxmana-unsigned.apk"))
    print(f"{said}\nSHA-256 {hashlib.sha256(path.read_bytes()).hexdigest()}")
    return path


def main(argv: list[str]):
    if len(argv) == 2 and argv[0] == "--backup":
        secret, to = password(), Path(argv[1])
        shutil.copy2(KEY, to / KEY.name)
        (to / "laxmana-release password.txt").write_text(secret, encoding="utf-8")
        print(f"The key and its password are in {to}. Keep that place private.")
        return
    if len(argv) > 1 or (argv and not Path(argv[0]).is_file()):
        raise SystemExit(__doc__)
    version = re.search(r'^version = "([\d.]+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M).group(1)
    apk = Path(argv[0]).resolve() if argv else fetched(version)
    about = tool("aapt2", "dump", "badging", apk).splitlines()[0]
    if not about.startswith("package: name='app.laxmana' ") or f"versionName='{version}'" not in about:
        raise SystemExit(f"this is not Laxmana {version}: {about}")
    out = apk.parent / f"Laxmana-{version}-Android.apk"
    tool("apksigner", "sign", "--ks", KEY, "--ks-key-alias", "laxmana", "--ks-pass", "env:LAXMANA_KEY", "--out", out, apk, secret=password())
    said = tool("apksigner", "verify", "--verbose", "--print-certs", out)
    print("\n".join(line for line in said.splitlines() if re.search(r"^Verifies|: true$|certificate SHA-256 digest", line)))
    print(out)


if __name__ == "__main__":
    main(sys.argv[1:])
