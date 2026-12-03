"""Dev-time script to fetch and verify pinned Latin-subset WOFF2 fonts and OFL licenses."""

from __future__ import annotations

import hashlib
import io
import shutil
import tarfile
from dataclasses import dataclass
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
UI_FONTS = ROOT / "ui" / "static" / "fonts"
WEB_FONTS = ROOT / "src" / "voiceguard" / "web" / "fonts"


@dataclass(frozen=True)
class FontPackage:
    name: str
    url: str
    sha256: str
    license_filename: str
    files: tuple[str, ...]


PACKAGES: tuple[FontPackage, ...] = (
    FontPackage(
        name="source-serif-4",
        url="https://registry.npmjs.org/@fontsource/source-serif-4/-/source-serif-4-5.3.1.tgz",
        sha256="54b7898afa20cf4b2d807bbf2b5a2f865e28a83db8a5fcc563dafce5ecb5e7c8",
        license_filename="OFL-source-serif-4.txt",
        files=(
            "package/files/source-serif-4-latin-400-normal.woff2",
            "package/files/source-serif-4-latin-600-normal.woff2",
        ),
    ),
    FontPackage(
        name="ibm-plex-sans",
        url="https://registry.npmjs.org/@fontsource/ibm-plex-sans/-/ibm-plex-sans-5.3.0.tgz",
        sha256="232592af20ae413026cc705fc9c104135fb760432fd710f06a02c39e062d3213",
        license_filename="OFL-ibm-plex.txt",
        files=(
            "package/files/ibm-plex-sans-latin-400-normal.woff2",
            "package/files/ibm-plex-sans-latin-500-normal.woff2",
            "package/files/ibm-plex-sans-latin-600-normal.woff2",
        ),
    ),
    FontPackage(
        name="ibm-plex-mono",
        url="https://registry.npmjs.org/@fontsource/ibm-plex-mono/-/ibm-plex-mono-5.3.0.tgz",
        sha256="60d3c0cfa549cb06fcb8867ee83f994d78e212abfac3bef3275436acb5c4d029",
        license_filename="OFL-ibm-plex-mono.txt",
        files=(
            "package/files/ibm-plex-mono-latin-400-normal.woff2",
            "package/files/ibm-plex-mono-latin-500-normal.woff2",
        ),
    ),
)


def fetch_all() -> None:
    UI_FONTS.mkdir(parents=True, exist_ok=True)
    WEB_FONTS.mkdir(parents=True, exist_ok=True)
    for pkg in PACKAGES:
        response = httpx.get(pkg.url, timeout=30.0)
        response.raise_for_status()
        digest = hashlib.sha256(response.content).hexdigest()
        if digest != pkg.sha256:
            raise RuntimeError(f"Checksum mismatch for {pkg.name}: {digest} != {pkg.sha256}")
        with tarfile.open(fileobj=io.BytesIO(response.content), mode="r:gz") as tf:
            license_member = tf.getmember("package/LICENSE")
            license_stream = tf.extractfile(license_member)
            if license_stream is None:
                raise RuntimeError(f"Missing LICENSE in {pkg.name}")
            license_bytes = license_stream.read()
            if b"SIL OPEN FONT LICENSE" not in license_bytes.upper():
                raise RuntimeError(f"Unexpected license in {pkg.name}")
            (UI_FONTS / pkg.license_filename).write_bytes(license_bytes)
            shutil.copy2(UI_FONTS / pkg.license_filename, WEB_FONTS / pkg.license_filename)
            for member_path in pkg.files:
                member = tf.getmember(member_path)
                stream = tf.extractfile(member)
                if stream is None:
                    raise RuntimeError(f"Missing {member_path} in {pkg.name}")
                target_name = Path(member_path).name
                data = stream.read()
                (UI_FONTS / target_name).write_bytes(data)
                shutil.copy2(UI_FONTS / target_name, WEB_FONTS / target_name)
                print(f"Fetched {target_name} ({len(data)} bytes)")


if __name__ == "__main__":
    fetch_all()
