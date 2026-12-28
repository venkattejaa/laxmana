"""Names, sizes and SHA-256 of the files for computers, as packaging/sign_release.py signs them: python describe.py FOLDER"""

import hashlib
import json
import sys
from pathlib import Path


def describe(folder: Path) -> dict:
    found = {}
    for system, end in (("windows", "-Windows-Setup.exe"), ("mac", "-Mac-AppleSilicon.dmg")):
        for f in folder.rglob(f"*{end}"):
            found[system] = {"name": f.name, "size": f.stat().st_size, "sha256": hashlib.sha256(f.read_bytes()).hexdigest()}
    return found


if __name__ == "__main__":
    print(json.dumps(describe(Path(sys.argv[1])), indent=1))
