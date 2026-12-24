"""The phone trusts one certificate, by fingerprint. Checks that the server really presents it (loopback only)."""

import argparse
import hashlib
import socket
import ssl
import threading
import time

import pytest
import uvicorn

from laxmana.__main__ import certificate, lan_address


def test_served_certificate_matches_the_pairing_fingerprint(tmp_path):
    crt, key, fingerprint = certificate(tmp_path)
    assert certificate(tmp_path)[2] == fingerprint  # stays the same after a restart
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    async def app(scope, receive, send):
        pass
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, lifespan="off", log_level="error",
                                           ssl_certfile=str(crt), ssl_keyfile=str(key)))
    thread = threading.Thread(target=server.run)
    thread.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.05)
        pem = ssl.get_server_certificate(("127.0.0.1", port))
        assert hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest() == fingerprint
    finally:
        server.should_exit = True
        thread.join(10)


@pytest.mark.parametrize("bad", ["0.0.0.0", "127.0.0.1", "8.8.8.8", "::"])
def test_phone_access_refuses_unsafe_addresses(bad):
    with pytest.raises(argparse.ArgumentTypeError):
        lan_address(bad)


def test_phone_access_accepts_wifi_and_tailscale():
    assert lan_address("192.168.1.20") and lan_address("100.101.102.103")
