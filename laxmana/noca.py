"""Other apps on a Mac, through NOCA, NVIDIA's open source helper: https://github.com/NVIDIA/NOCA (Apache-2.0).

Optional, and only for a Mac with Apple silicon. Nothing is fetched before the owner turns it on, on the page. NOCA comes as three
programs. Laxmana keeps only computer_controller, which reads and uses controls the way a screen reader does. The ones that run
commands and drive a browser are never written to the disk.

While it runs, it can use apps for whoever has its token. So it listens on this Mac only, gets a new token and a new certificate at
every start, has only the hash of that token on the disk, and is stopped when nobody needs it.

Acts on the computer and checks no approval, so only app_control.py may import it (tests/test_static.py).
"""

import contextlib
import datetime
import hashlib
import ipaddress
import os
import platform
import plistlib
import secrets
import shutil
import socket
import ssl
import tarfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

import httpx

from . import executor
from .executor import _run
from .paths import Blocked

ARCHIVE = "https://github.com/NVIDIA/NOCA/releases/download/v0.0.2/noca-controllers-macos-arm64-v0.0.2.tar.gz"
ARCHIVE_SHA256 = "63b3c825de632cabe83d98576e8634061e8f4c7c2b8ea2bdacc12f3aa6f70ce9"
ARCHIVE_BYTES = 77_400_000  # about, to show how far it is
LARGEST = 400_000_000  # of what is unpacked
PROGRAM = "computer_controller"
PROGRAM_SHA256 = "17303041cbd6e11c41427e374f4edacb5d7bff22dbdfe52ab838786e2a1f8d0a"  # of the one in that archive
LABEL = "app.laxmana.noca"
SETTINGS = "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"
SCOPES = "computer.observe.semantic,computer.act.semantic"  # controls only: no pictures of the screen, no mouse, no keyboard
IDLE = 600  # seconds without use, then it is stopped

OFF = "using other apps is turned off on this Mac. The user can turn it on, on Laxmana's page under Mac apps"
NOT_ALLOWED = ("macOS does not let Laxmana's helper use other apps yet. The user can allow it, on Laxmana's page under Mac apps")
CLOSED = "the window was closed"
UNSURE = "it may or may not have happened. Read the window before you try it again"
REASONS = {"root_gone": CLOSED, "root_not_found": CLOSED, "unsupported_capability": NOT_ALLOWED, "protected_target": "it is a password box",
           "target_gone": "that control is not there any more", "state_stale": "the window changed at that moment, so nothing was done",
           "state_expired": "the window changed at that moment, so nothing was done"}
ONLY = "the only one without a name"  # stands for a control's id


def possible() -> bool:
    return executor.OS == "Darwin" and platform.machine() == "arm64"


@dataclass
class Control:
    ref: str
    type: str
    name: str
    id: str = ""
    value: str = ""
    on: bool | None = None  # None: not a switch, or partly on
    selected: bool = False
    open: bool | None = None
    disabled: bool = False
    password: bool = False
    unclear: bool = False  # its name was too long to get all of it
    ways: frozenset = frozenset()  # what NOCA can do with it


@dataclass
class Look:
    """A window at one moment. A control can only be used through the look it was seen in."""
    state: str
    title: str
    cut: bool  # there is more in the window than this
    controls: list[Control] = field(default_factory=list)


def _said(node: dict, key: str) -> str:
    part = node.get(key) or {}
    value = part.get("value")
    return value.strip() if part.get("status") == "present" and isinstance(value, str) else ""


NAMED_BY_TEXT = {"row", "cell", "link", "button", "menu_item", "tree_item"}  # often without a name, but with text inside


def controls(nodes: list[dict]) -> list[Control]:
    """What the window's controls are called and can do. Used for reading, for the card and for finding them again, so they agree."""
    by_ref, inside, taken = {n["ref"]: n for n in nodes}, {}, set()
    unnamed = {n["ref"] for n in nodes if n["role"] in NAMED_BY_TEXT and not (_said(n, "name") or _said(n, "description"))}
    for n in nodes:
        if n["role"] != "text" or n.get("protected") or not (text := _said(n, "value") or _said(n, "name")):
            continue
        up = n
        while up := by_ref.get(up.get("parent_ref")):
            if up["ref"] in unnamed:
                inside.setdefault(up["ref"], []).append(text)
                taken.add(n["ref"])
    found = []
    for n in nodes:
        if n["ref"] in taken:
            continue
        states, part, password = set(n.get("states", [])), n.get("value") or {}, bool(n.get("protected"))
        value = part.get("value") if part.get("status") == "present" and not password else None
        name = _said(n, "name") or _said(n, "description") or " ".join(inside.get(n["ref"], []))
        on = None
        if n["role"] in ("checkbox", "radio_button"):
            on, value = {0: False, 1: True}.get(value) if isinstance(value, (bool, int, float)) else None, None
        elif n["role"] == "text" and not name and isinstance(value, str):
            name, value = value.strip(), None
        found.append(Control(
            n["ref"], n["role"], name, value="" if value is None else str(value), on=on,
            selected="selected" in states or (n["role"] == "radio_button" and bool(on)),
            open=True if "expanded" in states else False if "collapsed" in states else None,
            disabled="disabled" in states or n.get("enabled") is False, password=password,
            unclear=any((n.get(k) or {}).get("truncated") for k in ("name", "description")), ways=frozenset(n.get("actions", []))))
    nameless = [c for c in found if not c.name]
    for c in nameless:
        if sum(other.type == c.type for other in nameless) == 1:
            c.id = ONLY
    return found


def certificate() -> tuple[bytes, bytes]:
    """A new one for every start. The client trusts this one and no other, so nobody can stand in for the helper."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    private = ec.generate_private_key(ec.SECP256R1())
    public, now = private.public_key(), datetime.datetime.now(datetime.timezone.utc)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Laxmana's helper")])
    usage = {k: k in ("digital_signature", "key_cert_sign") for k in (
        "digital_signature", "content_commitment", "key_encipherment", "data_encipherment", "key_agreement", "key_cert_sign", "crl_sign",
        "encipher_only", "decipher_only")}
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(public)
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=30))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(**usage), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(public), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(public), critical=False)
            .sign(private, hashes.SHA256()))
    return (cert.public_bytes(serialization.Encoding.PEM),
            private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _digest(path: Path) -> str:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _private(path: Path, data: bytes):
    """Only this user may read it, from its first moment."""
    path.unlink(missing_ok=True)
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
        f.write(data)


class Helper:
    def __init__(self):
        self.lock = threading.RLock()
        self.client: httpx.Client | None = None  # while it runs
        self.idle: threading.Timer | None = None
        self.getting: int | None = None  # how far the download is, 0 to 100
        self.problem = ""

    @property
    def folder(self) -> Path:
        # Not Laxmana's data folder: started from the source, that is in Documents, which macOS keeps from background programs.
        return Path.home() / "Library" / "Application Support" / "Laxmana" / "noca"

    @property
    def program(self) -> Path:
        return self.folder / PROGRAM

    @property
    def domain(self) -> str:
        return f"gui/{os.getuid() if hasattr(os, 'getuid') else 501}"

    # Getting it, and getting rid of it

    def install(self):
        """Fetches the release this version of Laxmana was written for, checks that it is exactly that one, and keeps one file of it."""
        self.folder.mkdir(parents=True, exist_ok=True)
        self.folder.chmod(0o700)
        archive, fresh = self.folder / "download", self.folder / "new"
        try:
            digest, got = hashlib.sha256(), 0
            _private(archive, b"")
            with httpx.stream("GET", ARCHIVE, follow_redirects=True, timeout=60) as r, open(archive, "wb") as f:
                if r.status_code != 200:
                    raise Blocked(f"GitHub did not give the file (code {r.status_code})")
                for piece in r.iter_bytes(1 << 16):
                    got += len(piece)
                    if got > LARGEST:
                        raise Blocked("the file is much larger than it should be")
                    digest.update(piece)
                    f.write(piece)
                    self.getting = min(99, got * 100 // ARCHIVE_BYTES)
            if digest.hexdigest() != ARCHIVE_SHA256:
                raise Blocked("the file is not the one it should be, so it was thrown away")
            with tarfile.open(archive, "r:gz") as tar:
                for item in tar:
                    where = PurePosixPath(item.name).parts
                    if item.isreg() and where[-1:] == (PROGRAM,) and len(where) <= 3 and item.size <= LARGEST:
                        _private(fresh, b"")
                        with tar.extractfile(item) as source, open(fresh, "wb") as f:
                            shutil.copyfileobj(source, f)
                        break
                else:
                    raise Blocked("the helper is not in the file")
            if _digest(fresh) != PROGRAM_SHA256:
                raise Blocked("the helper is not the one it should be, so it was thrown away")
            fresh.chmod(0o700)
            fresh.replace(self.program)
        except (httpx.HTTPError, OSError, tarfile.TarError, EOFError) as e:
            raise Blocked(f"the download did not work ({type(e).__name__}). Try again") from None
        finally:
            archive.unlink(missing_ok=True)
            fresh.unlink(missing_ok=True)

    def turn_on(self):
        """Starts the download and comes back at once. state() says how it goes."""
        with self.lock:
            if self.getting is not None or self.program.is_file():
                return
            self.getting, self.problem = 0, ""

        def work():
            try:
                self.install()
            except Exception as e:
                self.problem = str(e) if isinstance(e, Blocked) else f"it could not be set up ({type(e).__name__})"
            finally:
                self.getting = None
        threading.Thread(target=work, daemon=True).start()

    def turn_off(self):
        """Nothing of it stays, except the name in macOS's list of allowed apps."""
        with self.lock:
            if self.getting is not None:
                raise Blocked("wait until the download has ended")
            self.stop()
            self.problem = ""
            if self.folder.is_dir():
                shutil.rmtree(self.folder)

    # Running it

    def start(self):
        self.stop()
        if not self.program.is_file():
            raise Blocked(OFF)
        if _digest(self.program) != PROGRAM_SHA256:
            raise Blocked("the helper's file is damaged. The user can turn Mac apps off and on again on Laxmana's page")
        token, port, (cert, key) = secrets.token_urlsafe(32), _free_port(), certificate()
        files = {n: self.folder / n for n in ("token.txt", "noca.crt", "noca.key", "noca.log", "noca.plist")}
        _private(files["token.txt"], f"sha256:{hashlib.sha256(token.encode()).hexdigest()}\t{SCOPES}\n".encode())
        _private(files["noca.crt"], cert)
        _private(files["noca.key"], key)
        _private(files["noca.log"], b"")
        shutil.rmtree(self.folder / "logs", ignore_errors=True)
        _private(files["noca.plist"], plistlib.dumps({
            "Label": LABEL, "ProgramArguments": [str(self.program)], "WorkingDirectory": str(self.folder), "RunAtLoad": True,
            "ProcessType": "Interactive", "LimitLoadToSessionType": "Aqua", "Umask": 0o077,
            "StandardOutPath": str(files["noca.log"]), "StandardErrorPath": str(files["noca.log"]),
            "EnvironmentVariables": {
                "COMPUTER_INTERACTION_HOST": "127.0.0.1", "COMPUTER_INTERACTION_PORT": str(port), "COMPUTER_INTERACTION_LOG_LEVEL": "WARNING",
                "NOCA_SERVICE_AUTH_TOKEN_FILE": str(files["token.txt"]), "NOCA_SERVICE_CREDENTIAL_FORMAT": "sha256-v1",
                "NOCA_SERVICE_AUTH_PUBLIC_DOCS": "false",
                "NOCA_SERVICE_TLS_CERT_FILE": str(files["noca.crt"]), "NOCA_SERVICE_TLS_KEY_FILE": str(files["noca.key"])}}))
        for _ in range(8):  # macOS may still be ending the one from before
            r = _run(["launchctl", "bootstrap", self.domain, str(files["noca.plist"])], 20, threading.Event())
            if r["ok"]:
                break
            time.sleep(0.5)
        else:
            raise Blocked("macOS did not start the helper" + (f": {r['stderr'][:200]}" if r.get("stderr") else ""))
        self.client = httpx.Client(base_url=f"https://127.0.0.1:{port}", verify=ssl.create_default_context(cadata=cert.decode()),
                                   headers={"Authorization": f"Bearer {token}"}, trust_env=False, timeout=40)
        end = time.monotonic() + 60
        while not self._answers():
            if time.monotonic() > end:
                self.stop()
                raise Blocked("the helper did not start in time. noca.log in its folder may say why")
            time.sleep(0.25)

    def _answers(self) -> bool:
        try:
            return self.client.get("/health/live", timeout=5).status_code == 200
        except httpx.HTTPError:
            return False

    def stop(self):
        with self.lock:
            if self.idle:
                self.idle.cancel()
                self.idle = None
            running, self.client = self.client, None
            if running:
                running.close()
            if executor.OS != "Darwin" or not self.folder.is_dir():
                return
            with contextlib.suppress(OSError):
                _private(self.folder / "token.txt", b"")  # with no token in it, the helper refuses everybody
            _run(["launchctl", "bootout", f"{self.domain}/{LABEL}"], 20, threading.Event())

    def close(self):
        """When Laxmana ends."""
        if self.client:
            self.stop()

    def _ready(self):
        if not possible():
            raise Blocked("using other apps works only on Macs with Apple silicon (M1 or newer)")
        if not self.program.is_file():
            raise Blocked(OFF)
        if not self.client:
            self.start()
        if self.idle:
            self.idle.cancel()
        self.idle = threading.Timer(IDLE, self.stop)
        self.idle.daemon = True
        self.idle.start()

    def ask(self, method: str, path: str, **more) -> dict:
        """Only for looking. A second try does no harm here, so a helper that had ended is started again."""
        with self.lock:
            for again in (True, False):
                self._ready()
                try:
                    answer = self.client.request(method, path, **more).json()
                    break
                except (httpx.HTTPError, ValueError):
                    self.stop()
                    if not again:
                        raise Blocked("the helper for other apps does not answer") from None
        if not answer.get("ok"):
            raise Blocked(self._why(answer))
        return answer["data"]

    @staticmethod
    def _why(answer: dict) -> str:
        error = answer.get("error") or {}
        return REASONS.get(error.get("code")) or f"the helper for other apps said: {error.get('message') or 'no'}"[:300]

    def allowed(self) -> bool:
        """Whether macOS lets it use other apps. Without that it answers, but its list of windows is simply empty."""
        parts = self.ask("GET", "/health/ready")["components"]
        return any(p["name"] == "semantic_worker" and p["status"] == "ready" for p in parts)

    def state(self) -> dict:
        """For the owner's page."""
        now = {"possible": possible(), "state": "off", "progress": self.getting or 0, "problem": self.problem, "file": str(self.program)}
        if self.getting is not None:
            now["state"] = "getting"
        elif now["possible"] and self.program.is_file():
            try:
                now["state"] = "on" if self.allowed() else "blocked"
            except Blocked as e:
                now |= {"state": "error", "problem": str(e)}
        return now

    # Using it

    def windows(self) -> list[dict]:
        data = self.ask("GET", "/accessibility/roots", params={"include_transient": "true", "limit": 500})
        mine = [r for r in data["roots"] if r["provider"] == "macos_ax"]
        if not mine and not self.allowed():
            raise Blocked(NOT_ALLOWED)
        if data["truncated"]:
            raise Blocked("too many windows are open")
        return [r for r in mine if r["kind"] in ("window", "dialog", "sheet", "popover")]

    def look(self, root: str) -> Look:
        seen = self.ask("POST", "/accessibility/snapshot", json={
            "scope": {"type": "root", "root_id": root}, "view": "tree", "retain": True, "max_nodes": 4000, "max_depth": 100,
            "deadline_ms": 20_000, "value_limit": 3000})["state"]
        nodes, cut = seen["outline"], seen["truncation"]
        top = next((n for n in nodes if not n["depth"]), {})
        return Look(seen["header"]["state_id"], _said(top, "name"), cut["truncated"] and cut.get("reason") != "field_limit",
                    controls([n for n in nodes if n["depth"]]))

    def act(self, look: Look, control: Control, action: str, text: str | None = None) -> str | None:
        """Does one thing, once. Returns why it was not done. It is never tried again, because nobody knows what the first try did."""
        ask = {"action": action, "target": {"ref": control.ref}, **({} if text is None else {"text": text})}
        with self.lock:
            if not self.client:
                return "the helper for other apps was stopped, so nothing was done"
            try:
                r = self.client.post("/actions", json={"state_id": look.state, "actions": [ask], "deadline_ms": 20_000})
                answer = r.json()
            except (httpx.HTTPError, ValueError):
                return UNSURE
        if not answer.get("ok"):
            return UNSURE if r.status_code >= 500 else self._why(answer)
        results = answer["data"]["results"]
        done = results[0]["execution"] if results else {}
        if done.get("status") == "dispatched":
            return None
        if done.get("status") in ("refused", "not_run") or done.get("native_call_started") is False:
            return self._why(results[0])
        return UNSURE


helper = Helper()
