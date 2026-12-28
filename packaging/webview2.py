"""Fetches the three files that show a page in Laxmana's own window on Windows, for packaging/build.py.

They come from Microsoft's package on nuget.org, always this one version, and only if its SHA-256 is the one written here. What
draws the page, WebView2 itself, is a part of Windows and gets its updates from there."""

import hashlib
import io
import urllib.request
import zipfile
from pathlib import Path

VERSION = "1.0.4402.50"
SHA256 = "ce932a5fc2e49a050839434eec3d31f8ff0b7cb8e2ffcc79cb541b256f4b1f2b"
FILES = {"lib/net462/Microsoft.Web.WebView2.Core.dll": "Microsoft.Web.WebView2.Core.dll",
         "lib/net462/Microsoft.Web.WebView2.WinForms.dll": "Microsoft.Web.WebView2.WinForms.dll",
         "runtimes/win-x64/native/WebView2Loader.dll": "WebView2Loader.dll", "LICENSE.txt": "WebView2-LICENSE.txt"}


def fetch(target: Path):
    name = "microsoft.web.webview2"
    print(f"Getting WebView2's files {VERSION} from nuget.org ...", flush=True)
    with urllib.request.urlopen(f"https://api.nuget.org/v3-flatcontainer/{name}/{VERSION}/{name}.{VERSION}.nupkg", timeout=60) as r:
        data = r.read()
    if hashlib.sha256(data).hexdigest() != SHA256:
        raise SystemExit("The file is not the one it should be, so it was not used.")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for file, to in FILES.items():
            (target / to).write_bytes(z.read(file))
