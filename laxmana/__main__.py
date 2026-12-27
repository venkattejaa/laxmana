"""Command line: serve | import-keys"""

import argparse
import asyncio
import datetime
import errno
import hashlib
import ipaddress
import socket
import webbrowser
from pathlib import Path

import uvicorn

from . import config, providers, services, vault
from .server import State, create_app


def my_address() -> str:
    """This computer's address on its main network. Connecting a UDP socket sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))
        except OSError:
            raise argparse.ArgumentTypeError("not connected to a network") from None
        return s.getsockname()[0]


def lan_address(text: str) -> str:
    if text == "auto":
        text = my_address()
    ip = ipaddress.ip_address(text)
    tailscale = ip.version == 4 and ip in ipaddress.ip_network("100.64.0.0/10")
    if ip.version != 4 or ip.is_unspecified or ip.is_loopback or not (ip.is_private or tailscale):
        raise argparse.ArgumentTypeError("use this laptop's own private IPv4 address, e.g. 192.168.1.20")
    return str(ip)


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


async def serve(args):
    settings = config.load(args.data)
    if args.provider:
        settings.provider = args.provider
    if args.port:
        settings.port = args.port
    sockets = [listen("127.0.0.1", settings.port, f"add --port {settings.port + 10}")]
    lan, hosts, tls = None, {"127.0.0.1", "localhost"}, {}
    if args.lan:
        sockets.append(listen(args.lan, settings.lan_port, "set lan_port in data/config.json"))
        crt, key, fingerprint = certificate(settings.data_dir)
        lan = {"url": f"https://{args.lan}:{settings.lan_port}", "fingerprint": fingerprint}
        hosts.add(args.lan)
        tls = {"ssl_certfile": str(crt), "ssl_keyfile": str(key)}
    state = State(settings, providers.FakeProvider(), lan)
    state.gate.private += services.all_keys(settings)
    try:
        state.connect()
    except RuntimeError as e:  # still start, because the page is where this is fixed
        print(f"Starting in test mode: {e}")
        settings.provider = "fake"
    app = create_app(state, hosts)
    common = dict(log_level="warning", proxy_headers=False, server_header=False, timeout_graceful_shutdown=2)
    servers = [uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=settings.port, **common))]
    if lan:
        servers.append(uvicorn.Server(uvicorn.Config(app, host=args.lan, port=settings.lan_port, **tls, **common)))

    print(f"Laxmana is running ({providers.describe(settings)['name']}). Open this link on the laptop, and keep it private:")
    link = f"http://127.0.0.1:{settings.port}/#{state.owner_token}"
    print(f"  {link}", flush=True)
    print(f"Phone access: {lan['url'] if lan else 'off'}", flush=True)

    async def run(server, taken):
        try:
            await server.serve(sockets=[taken])
        finally:
            for other in servers:
                other.should_exit = True

    async def show_page():
        if not await asyncio.to_thread(webbrowser.open, link):
            print("No browser could be started, so open the link yourself.", flush=True)

    background = [asyncio.create_task(state.gate.run_reminders())]
    if args.open:
        background.append(asyncio.create_task(show_page()))
    try:
        await asyncio.gather(*(run(*pair) for pair in zip(servers, sockets, strict=True)))
    finally:
        rest = [*background, *state.turns.values(), *state.jobs]
        for task in rest:
            task.cancel()
        await asyncio.gather(*rest, return_exceptions=True)
        state.store.close()


def import_keys(path: Path, settings):
    """Only the keys of the services Laxmana knows, as many as there are. Never anything else, such as SUDO_PASSWORD."""
    names = vault.import_env(path, services.owner_of)
    for name in names:
        id = services.owner_of(name)
        settings.keys[id] = list(dict.fromkeys([*settings.keys.get(id, []), name]))
    if names:
        config.save(settings, keys=settings.keys)
    print("Saved to the system password store:", ", ".join(names) or "nothing found")


def main():
    parser = argparse.ArgumentParser(prog="laxmana")
    sub = parser.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="start the assistant")
    s.add_argument("--open", action="store_true", help="open the page in your browser")
    s.add_argument("--lan", type=lan_address, nargs="?", const="auto",
                   help="also allow paired phones, on this address or the detected one (off by default)")
    s.add_argument("--provider", choices=config.PROVIDERS)
    s.add_argument("--port", type=int)
    s.add_argument("--data", type=Path)
    k = sub.add_parser("import-keys", help="copy API keys from an old .env into the system password store")
    k.add_argument("env_file", type=Path)
    k.add_argument("--data", type=Path)
    args = parser.parse_args()
    if args.cmd == "import-keys":
        import_keys(args.env_file, config.load(args.data))
        return
    try:
        asyncio.run(serve(args))
    except KeyboardInterrupt:
        pass
    except RuntimeError as e:
        raise SystemExit(str(e))


if __name__ == "__main__":
    main()
