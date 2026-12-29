"""Signs a release on the maintainer's own computer. The two keys never go to GitHub:

    uv run python packaging/sign_release.py                     fetches what GitHub built for this version, and signs it
    uv run python packaging/sign_release.py --new-key           makes the key for updates, once, and prints what belongs in updates.py
    uv run python packaging/sign_release.py --backup E:/        copies both keys, for example to a USB stick

It writes two files to dist/, which then go into the draft of the release:

- the phone app. Android installs an update only if it has the same key as the version before.
- laxmana-update.json, the signed names, sizes and SHA-256 of the Windows and Mac files. Laxmana installs an update only with it.
  GitHub often has no Mac free. Then the Mac file comes later: "Re-run failed jobs", sign again and replace this file in the release.

Keep a backup somewhere safe. If a key is lost, everybody has to install the next version by hand, and pair the phone again.
Anybody who has the keys can make updates that Laxmana accepts.

The first run makes the key for Android. Tools: a JDK in ~/Android/jdk-17 and Google's build tools in ~/Android/Sdk, or JAVA_HOME
and ANDROID_HOME."""

import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

import keyring
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat

ROOT = Path(__file__).resolve().parent.parent
TOOLS = Path.home() / "Android"
KEY = TOOLS / "signing" / "laxmana-release.jks"
STORE, NAME = "laxmana-android-signing", "laxmana-release.jks"
UPDATE_STORE, UPDATE_NAME = "laxmana-update-signing", "ed25519"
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


def public(key: Ed25519PrivateKey) -> str:
    return base64.b64encode(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()


def update_key() -> Ed25519PrivateKey:
    """The key whose other half is in laxmana/updates.py."""
    saved = keyring.get_password(UPDATE_STORE, UPDATE_NAME)
    if not saved:
        raise SystemExit("There is no key for updates in the system password store. Restore the backup, or make the first one with --new-key.")
    key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(saved))
    known = re.search(r'^KEY = "([^"]*)"', (ROOT / "laxmana" / "updates.py").read_text(encoding="utf-8"), re.M).group(1)
    if public(key) != known:
        raise SystemExit("The key for updates in the password store is not the one that laxmana/updates.py knows, so nobody would accept the update.")
    return key


def new_update_key():
    if keyring.get_password(UPDATE_STORE, UPDATE_NAME):
        raise SystemExit("There is a key for updates already. Another one would shut out everybody who has Laxmana.")
    key = Ed25519PrivateKey.generate()
    keyring.set_password(UPDATE_STORE, UPDATE_NAME, base64.b64encode(key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())).decode())
    if not keyring.get_password(UPDATE_STORE, UPDATE_NAME):
        raise SystemExit("the system password store did not keep the key")
    print(f'Put this line into laxmana/updates.py:\nKEY = "{public(key)}"\nMake a backup of the key now with --backup.')


def signed(files: dict, version: str, key: Ed25519PrivateKey) -> str:
    """Laxmana reads this in updates.opened()."""
    inner = json.dumps({"version": version, "files": files}, sort_keys=True).encode()
    return json.dumps({"signed": base64.b64encode(inner).decode(), "signature": base64.b64encode(key.sign(inner)).decode()}, indent=1) + "\n"


def fetched(version: str) -> tuple[Path, dict]:
    """The phone app, and what the files for computers are, as .github/workflows/release.yml built them for this version."""
    git("fetch", "--quiet", "--depth", "1", "origin", f"refs/unsigned/v{version}")
    said = git("log", "-1", "--format=%s", "FETCH_HEAD").decode().strip()
    tagged = git("ls-remote", "origin", f"refs/tags/v{version}^{{}}", f"refs/tags/v{version}").decode().split()
    if not tagged or not any(said.endswith(f"built from {sha}") for sha in tagged):
        raise SystemExit(f"it was not built from v{version}: {said}")
    path = ROOT / "dist" / "laxmana-unsigned.apk"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(git("cat-file", "blob", "FETCH_HEAD:laxmana-unsigned.apk"))
    print(f"{said}\nSHA-256 {hashlib.sha256(path.read_bytes()).hexdigest()}")
    files = json.loads(git("cat-file", "blob", "FETCH_HEAD:files.json"))
    for system, f in files.items():
        print(f"{system}: {f['name']}, {f['size']} bytes, SHA-256 {f['sha256']}")
    return path, files


def main(argv: list[str]):
    if len(argv) == 2 and argv[0] == "--backup":
        secret, to = password(), Path(argv[1])
        shutil.copy2(KEY, to / KEY.name)
        (to / "laxmana-release password.txt").write_text(secret, encoding="utf-8")
        if saved := keyring.get_password(UPDATE_STORE, UPDATE_NAME):
            (to / "laxmana-update key.txt").write_text(saved, encoding="utf-8")
        print(f"The keys are in {to}. Keep that place private.")
        return
    if argv == ["--new-key"]:
        return new_update_key()
    if argv:
        raise SystemExit(__doc__)
    version = re.search(r'^version = "([\d.]+)"', (ROOT / "rust" / "Cargo.toml").read_text(encoding="utf-8"), re.M).group(1)
    key = update_key()
    apk, files = fetched(version)
    if "windows" not in files or not set(files) <= {"windows", "mac"} or not all(version in f["name"] for f in files.values()):
        raise SystemExit(f"the file for Windows is missing, or a file belongs to another version: {files}")
    if "mac" not in files:
        print("NO FILE FOR THE MAC YET. Sign again when it is there.")
    about = tool("aapt2", "dump", "badging", apk).splitlines()[0]
    if not about.startswith("package: name='app.laxmana' ") or f"versionName='{version}'" not in about:
        raise SystemExit(f"this is not Laxmana {version}: {about}")
    out = apk.parent / f"Laxmana-{version}-Android.apk"
    tool("apksigner", "sign", "--ks", KEY, "--ks-key-alias", "laxmana", "--ks-pass", "env:LAXMANA_KEY", "--out", out, apk, secret=password())
    said = tool("apksigner", "verify", "--verbose", "--print-certs", out)
    print("\n".join(line for line in said.splitlines() if re.search(r"^Verifies|: true$|certificate SHA-256 digest", line)))
    news = apk.parent / "laxmana-update.json"
    news.write_text(signed(files, version, key), encoding="utf-8")
    print(f"{out}\n{news}")


if __name__ == "__main__":
    main(sys.argv[1:])
