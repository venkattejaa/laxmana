"""Stands in for llama.cpp's server. The "model file" says how it behaves: GGUF and then JSON with load (seconds), fail (what it
prints before it ends), sees, room, ends_after (answers) and says. What it was started with goes into a file next to the model."""

import json
import os
import socketserver
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

if "--list-devices" in sys.argv:
    print("Available devices:\n  Vulkan0: Some Card (8151 MiB, 7600 MiB free)\n  Vulkan1: Small One (2048 MiB, 2000 MiB free)")
    sys.exit()


def option(name):
    return sys.argv[sys.argv.index(name) + 1]


model = Path(option("--model"))
how = json.loads(model.read_bytes()[4:] or b"{}")
model.with_suffix(".seen").write_text(json.dumps({"argv": sys.argv[1:], "env": dict(os.environ), "pid": os.getpid()}), encoding="utf-8")
began, answers = time.monotonic(), 0
if "fail" in how:
    print(how["fail"], flush=True)
    sys.exit(1)


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def loading(self):
        if time.monotonic() - began < how.get("load", 0):
            self.reply(503, {"error": {"code": 503, "message": "Loading model", "type": "unavailable_error"}})
            return True

    def known(self):
        if self.headers.get("Authorization") == "Bearer " + os.environ["LLAMA_API_KEY"]:
            return True
        self.reply(401, {"error": {"code": 401, "message": "Invalid API Key"}})

    def do_GET(self):
        if self.path == "/health":
            return self.loading() or self.reply(200, {"status": "ok"})
        if self.known() and self.path == "/props":
            self.reply(200, {"default_generation_settings": {"n_ctx": how.get("room", 16384)}, "modalities": {"vision": how.get("sees", False)}})

    def do_POST(self):
        global answers
        asked = self.rfile.read(int(self.headers["Content-Length"]))
        if not self.known() or self.loading():
            return
        answers += 1
        model.with_suffix(".asked").write_bytes(asked)
        if answers > how.get("ends_after", 1000):
            os._exit(1)
        self.reply(200, {"choices": [{"message": {"content": how.get("says", "hello from llama")}, "finish_reason": "stop"}]})

    def log_message(self, *args):
        pass


class Server(ThreadingHTTPServer):
    def server_bind(self):  # Python's own one also asks the network for this computer's name. On a Mac that can take half a minute
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address


Server((option("--host"), int(option("--port"))), Handler).serve_forever()
