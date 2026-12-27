"""Docker build step: download the exported knowledge store, verify its checksum and unpack it.

Usage: python fetch_db.py URL SHA256 TARGET
"""

import gzip
import hashlib
import shutil
import sys
import tempfile
import urllib.request
from pathlib import Path


def fetch(url: str, expected_sha256: str, target: Path) -> None:
    if not url or not expected_sha256:
        raise SystemExit("ATLAS_DB_URL and ATLAS_DB_SHA256 must be set (see docs/DEPLOYMENT.md)")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryFile() as packed:
        with urllib.request.urlopen(url, timeout=120) as response:
            shutil.copyfileobj(response, packed)
        packed.seek(0)
        actual = hashlib.file_digest(packed, "sha256").hexdigest()
        if actual != expected_sha256.strip().lower():
            raise SystemExit(f"Checksum mismatch for {url}: expected {expected_sha256}, got {actual}")
        packed.seek(0)
        with gzip.open(packed) as plain, target.open("wb") as out:
            shutil.copyfileobj(plain, out)
    print(f"Knowledge store ready: {target} ({target.stat().st_size:,} bytes)")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    fetch(sys.argv[1], sys.argv[2], Path(sys.argv[3]))
