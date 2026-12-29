"""Gets a file from the internet, and tries again if the other side has a bad moment. Whoever calls this checks the SHA-256."""

import http.client
import time
import urllib.error
import urllib.request

WAITS = (5, 15, 30, 60)  # seconds


def download(url: str) -> bytes:
    for wait in (*WAITS, None):
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                return r.read()
        except (OSError, http.client.HTTPException) as e:
            missing = isinstance(e, urllib.error.HTTPError) and e.code < 500 and e.code not in (408, 429)
            if wait is None or missing:  # what does not exist will not exist in a minute
                raise
            print(f"{e}. Trying again in {wait} seconds ...", flush=True)
            time.sleep(wait)
    raise AssertionError
