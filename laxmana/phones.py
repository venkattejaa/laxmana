"""Phone access: an encrypted door on this computer's own network. Off until the user opens it, and closed again at any time.

The phone trusts one certificate, whose fingerprint is in the QR code, and gets in only with a token from pairing."""

import argparse
import asyncio
import contextlib
import datetime
import errno
import hashlib
import ipaddress
import re
import socket
from pathlib import Path

import psutil
import uvicorn

COMMON = {"log_level": "warning", "proxy_headers": False, "server_header": False, "timeout_graceful_shutdown": 2}
LOOK_EVERY = 20  # seconds between two looks at this computer's address


class BadAddress(ValueError, argparse.ArgumentTypeError):
    pass


def my_address() -> str:
    """This computer's address on its main network. Connecting a UDP socket sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))
        except OSError:
            raise BadAddress("not connected to a network") from None
        return s.getsockname()[0]


def lan_address(text: str) -> str:
    if text == "auto":
        text = my_address()
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        raise BadAddress(f"{text} is not an address") from None
    tailscale = ip.version == 4 and ip in ipaddress.ip_network("100.64.0.0/10")
    if ip.version != 4 or ip.is_unspecified or ip.is_loopback or not (ip.is_private or tailscale):
        raise BadAddress("use this laptop's own private IPv4 address, e.g. 192.168.1.20")
    return str(ip)


def addresses() -> list[dict]:
    """Every address of this computer that a phone could use, the likely one first."""
    found = []
    for name, all_of_it in psutil.net_if_addrs().items():
        for a in all_of_it:
            if a.family == socket.AF_INET and not a.address.startswith("169.254."):  # those mean: not connected
                with contextlib.suppress(BadAddress):
                    found.append({"address": lan_address(a.address), "name": name})
    try:
        main = my_address()
    except BadAddress:
        main = ""
    return sorted(found, key=lambda f: f["address"] != main)


def local_name() -> str:
    """The name this computer has on its own network. The phone tries it when the address has changed."""
    name = socket.gethostname().split(".")[0].lower()
    return name + ".local" if re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", name) else ""


def certificate(folder: Path) -> tuple[Path, Path, str]:
    """Create the self-signed certificate once. The phone pins its fingerprint."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    crt, key = folder / "tls.crt", folder / "tls.key"
    if not (crt.exists() and key.exists()):
        private = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Laxmana")])
        now = datetime.datetime.now(datetime.timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(private.public_key())
                .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
                .not_valid_after(now + datetime.timedelta(days=1825)).sign(private, hashes.SHA256()))
        key.touch(mode=0o600)
        key.write_bytes(private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                              serialization.NoEncryption()))
        crt.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    der = x509.load_pem_x509_certificate(crt.read_bytes()).public_bytes(serialization.Encoding.DER)
    return crt, key, hashlib.sha256(der).hexdigest()


def listen(host: str, port: int, instead: str) -> socket.socket:
    """Takes the port before anything is printed, so a second Laxmana never says that it is running."""
    try:
        return socket.create_server((host, port))
    except OSError as e:
        if e.errno == errno.EADDRNOTAVAIL:
            raise RuntimeError(f"{host} is not an address of this computer. Use --lan alone to let Laxmana find it.") from None
        if e.errno == errno.EADDRINUSE:
            raise RuntimeError(f"Port {port} is already in use. If Laxmana is running in another window, use its page, or stop "
                               f"it there with Ctrl+C first. To use another port, {instead}.") from None
        raise RuntimeError(f"Can't use port {port}: {e.strerror}. To use another port, {instead}.") from None


class _Door(uvicorn.Server):
    @contextlib.contextmanager
    def capture_signals(self):
        """Ctrl+C belongs to the server for this computer, which closes this one too."""
        yield


def is_here(address: str) -> bool:
    """Whether this computer has this address now."""
    try:
        socket.create_server((address, 0)).close()
    except OSError:
        return False
    return True


class Phones:
    def __init__(self, app, hosts: set[str], state):
        self.app, self.hosts, self.state = app, hosts, state
        self.address, self.door, self.serving, self.following = "", None, None, None
        self.fixed = ""  # an address the user picked instead of the likely one. Never swapped for another network
        self.lock = asyncio.Lock()

    async def open(self, address: str = ""):
        """Opens the door at this address, or at the likely one. Raises RuntimeError or BadAddress."""
        before = self.fixed
        self.fixed = address if address and address != self._now() else ""
        try:
            await self._open(lan_address(address or "auto"))
        except (RuntimeError, BadAddress):
            if self.door:
                self.fixed = before  # the old door is still open
            raise
        self.follow()

    async def _open(self, address: str):
        async with self.lock:
            if address == self.address and self.door:
                return
            settings = self.state.settings
            taken = listen(address, settings.lan_port, "set lan_port in data/config.json")
            try:
                await self._shut()
                crt, key, fingerprint = await asyncio.to_thread(certificate, settings.data_dir)
            except BaseException:
                taken.close()
                raise
            self.door = _Door(uvicorn.Config(self.app, host=address, port=settings.lan_port, ssl_certfile=str(crt), ssl_keyfile=str(key),
                                             **COMMON))
            self.serving = asyncio.create_task(self.door.serve(sockets=[taken]))
            while not self.door.started:
                if self.serving.done():
                    self.door = None
                    raise RuntimeError(f"phone access could not start: {self.serving.exception()}")
                await asyncio.sleep(0.01)
            self.address, name = address, local_name()
            self.hosts |= {address, name} - {""}
            self.state.lan = {"url": f"https://{address}:{settings.lan_port}", "fingerprint": fingerprint, "name": name}

    def follow(self):
        """From now on, moves the door when this computer gets another address, for example on another Wi-Fi. A door at an
        address the user picked, such as the one of a VPN, only waits until that address is there again."""
        if not self.following:
            self.following = asyncio.create_task(self._follow())

    async def _follow(self):
        while True:
            await asyncio.sleep(LOOK_EVERY)
            now = self.fixed or self._now()
            if not now or not is_here(now):
                if self.address and not is_here(self.address):
                    async with self.lock:
                        await self._shut()  # or it would stay deaf when the address comes back
                continue
            if now == self.address:
                continue
            moved = bool(self.address)
            try:
                await self._open(now)
            except (RuntimeError, BadAddress):
                continue
            if moved:
                self.state.bus.publish({"type": "notice", "detail": f"This laptop now has the address {now} on its network. A phone that "
                                                                    "can't find it has to be paired again."})

    @staticmethod
    def _now() -> str:
        try:
            return lan_address("auto")
        except BadAddress:
            return ""

    async def _shut(self):
        if self.door:
            self.door.should_exit = True
            await asyncio.gather(self.serving, return_exceptions=True)
        self.hosts -= {self.address, local_name()} - {"127.0.0.1", "localhost"}
        self.address, self.door, self.serving, self.state.lan = "", None, None, None

    async def close(self):
        if self.following:
            self.following.cancel()
            await asyncio.gather(self.following, return_exceptions=True)
            self.following = None
        async with self.lock:
            await self._shut()
