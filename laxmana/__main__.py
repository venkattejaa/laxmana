"""Command line: serve | import-keys"""

import argparse
import asyncio
import contextlib
import os
import sys
import threading
import webbrowser
from pathlib import Path

import uvicorn

from . import config, providers, services, updates, vault
from .phones import COMMON, BadAddress, Phones, lan_address, listen
from .server import State, create_app


def log_to(folder: Path):
    """The installed app has no window for messages. They go to a file, next to the one from the time before."""
    folder.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        log = folder / "laxmana.log"
        if log.exists():
            log.replace(folder / "laxmana.old.log")
        sys.stderr = open(log, "w", encoding="utf-8", buffering=1)


def when_input_ends(stop):
    """Laxmana.exe and Laxmana.app hold our input open. It ends when they want us to stop, and also if they crash."""
    def wait():
        with contextlib.suppress(OSError):
            while os.read(0, 1024):
                pass
        stop()
    threading.Thread(target=wait, daemon=True).start()


async def tell_launcher(state: State):
    """Laxmana.exe and Laxmana.app say it when a request waits, because their window may be closed."""
    queue, said = asyncio.Queue(maxsize=200), 0
    state.bus.queues[queue] = False
    try:
        while (event := await queue.get()) is not None:
            if event["type"] in ("approval", "approval_closed") and (now := len(state.gate.pending())) != said:
                said = now
                print(f"WAITING {now}", flush=True)
    finally:
        state.bus.queues.pop(queue, None)


class _Server(uvicorn.Server):
    bus = None

    async def shutdown(self, sockets=None):
        """Ends the live connections first, or stopping would wait for every open page."""
        self.bus.close()
        await super().shutdown(sockets)


async def serve(args):
    settings = config.load(args.data)
    if args.provider:
        settings.provider = args.provider
    if args.port:
        settings.port = args.port
    other = f"set port in {settings.data_dir / 'config.json'}" if args.launcher else f"add --port {settings.port + 10}"
    taken, hosts = listen("127.0.0.1", settings.port, other), {"127.0.0.1", "localhost"}
    used = (settings.data_dir / "laxmana.db").exists()
    state = State(settings, providers.FakeProvider())
    state.gate.private += services.all_keys(settings)
    try:
        state.connect()
    except RuntimeError as e:  # still start, because the page is where this is fixed
        print(f"Starting in test mode: {e}")
        settings.provider = "fake"
    app = create_app(state, hosts)
    server = _Server(uvicorn.Config(app, host="127.0.0.1", port=settings.port, **COMMON))
    server.bus = state.bus
    state.phones, phone_access = Phones(app, hosts, state), "off"
    if args.lan or settings.phone_access:
        try:
            await state.phones.open(args.lan or settings.phone_address)
            phone_access = state.lan["url"]
        except (RuntimeError, BadAddress) as e:
            if args.lan:
                taken.close()
                state.store.close()
                raise
            phone_access = f"not possible now ({e}). It starts when there is a network"
            state.phones.follow()

    async def hand_over(path):
        await state.engine.stop()  # a program that runs can't be replaced
        print(f"UPDATE {path}", flush=True)
    state.updates = updates.Updates(settings.data_dir / "updates", state.bus.publish, settings.check_updates, hand_over if args.launcher else None)
    state.updates.before = updates.version_before(settings.data_dir / "version.txt", used)
    print(f"Laxmana is running ({providers.describe(settings)['name']}). Open this link on the laptop, and keep it private:")
    link = f"http://127.0.0.1:{settings.port}/#{state.owner_token}"
    print(f"  {link}", flush=True)
    print(f"Phone access: {phone_access}", flush=True)
    if args.launcher:
        def stop(loop=asyncio.get_running_loop()):
            loop.call_soon_threadsafe(setattr, server, "should_exit", True)
        print(f"LINK {link}", flush=True)
        when_input_ends(stop)

    doorway = settings.data_dir / "open.html"

    async def show_page():
        address = link
        if os.name != "nt":  # there, every user of this computer can see how a browser was started, and so the link
            doorway.touch(mode=0o600)
            doorway.write_text(f'<!DOCTYPE html><title>Laxmana</title><meta http-equiv="refresh" content="0;url={link}">', encoding="utf-8")
            address = doorway.resolve().as_uri()
        if not await asyncio.to_thread(webbrowser.open, address):
            print("No browser could be started, so open the link yourself.", flush=True)

    background = [asyncio.create_task(state.gate.run_reminders()), asyncio.create_task(state.updates.run())]
    if args.open:
        background.append(asyncio.create_task(show_page()))
    if args.launcher:
        background.append(asyncio.create_task(tell_launcher(state)))
    try:
        await server.serve(sockets=[taken])
    finally:
        await state.phones.close()
        rest = [*background, *state.turns.values(), *state.jobs]
        for task in rest:
            task.cancel()
        await asyncio.gather(*rest, return_exceptions=True)
        await state.shelf.cancel()
        await state.engine.stop()
        if doorway.exists():
            doorway.write_text("Laxmana is not running.", encoding="utf-8")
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
                   help="also allow paired phones, on this address or the detected one. The page can do this too, under Pair phone")
    s.add_argument("--provider", choices=config.PROVIDERS)
    s.add_argument("--port", type=int)
    s.add_argument("--data", type=Path)
    s.add_argument("--launcher", action="store_true", help=argparse.SUPPRESS)  # for the installed app, see packaging/
    k = sub.add_parser("import-keys", help="copy API keys from an old .env into the system password store")
    k.add_argument("env_file", type=Path)
    k.add_argument("--data", type=Path)
    args = parser.parse_args()
    if args.cmd == "import-keys":
        import_keys(args.env_file, config.load(args.data))
        return
    if args.launcher:
        log_to(args.data or config.Settings().data_dir)
    try:
        asyncio.run(serve(args))
    except KeyboardInterrupt:
        pass
    except RuntimeError as e:
        if args.launcher:
            print("ERROR", str(e).replace("\n", " "), flush=True)
        raise SystemExit(str(e))


if __name__ == "__main__":
    main()
