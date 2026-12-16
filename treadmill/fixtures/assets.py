"""Private assets: files a test needs that the suite cannot carry, such as a
KERNAL that is sold rather than given away. The bench host declares them in
``data/sdcard/private/manifest.json``, which is never committed:

    {"files": [{"name": "jiffydos601.bin", "sha256": "29f2...", "path": "JiffyDOS_C64.bin"}]}

``name`` is what a test asks for with ``needs_asset`` and the file name it
gets on the card; ``path`` is where the file is on the host, from the
manifest's folder when relative; ``sha256`` pins the exact file, since a test
expects bytes of that image (a vector, a detection byte). A test skips while
an asset it names is undeclared, missing or not the file the manifest pins.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from treadmill.fixtures.sdcard import FixtureError

MANIFEST = Path("sdcard") / "private" / "manifest.json"     # under the data directory


class AssetError(FixtureError):
    pass


@dataclass(frozen=True)
class Asset:
    name: str
    sha256: str
    path: Path


class Assets:
    def __init__(self, manifest: Path, declared: dict[str, Asset], problem: str | None = None):
        self.manifest = manifest
        self.declared = declared
        self.problem = problem          # why the manifest itself could not be read

    @classmethod
    def load(cls, manifest: Path) -> "Assets":
        """The manifest's assets; none when there is no manifest, and none,
        with the reason kept, when it cannot be read."""
        if not manifest.is_file():
            return cls(manifest, {})
        try:
            files = json.loads(manifest.read_text(encoding="utf-8"))["files"]
            declared: dict[str, Asset] = {}
            for entry in files:
                name = entry["name"]
                if name in declared:
                    raise AssetError(f"{name} is declared twice")
                path = Path(entry["path"])
                declared[name] = Asset(name, entry["sha256"].lower(), path if path.is_absolute()
                                       else manifest.parent / path)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, AssetError) as e:
            return cls(manifest, {}, f"{manifest} cannot be read: {type(e).__name__}: {e}")
        return cls(manifest, declared)

    def read(self, name: str) -> bytes:
        """The asset's bytes, once they are the file the manifest pins."""
        if self.problem:
            raise AssetError(self.problem)
        asset = self.declared.get(name)
        if asset is None:
            raise AssetError(f"asset {name} is not declared in {self.manifest}")
        try:
            data = asset.path.read_bytes()
        except OSError as e:
            raise AssetError(f"asset {name}: {asset.path} cannot be read: {e.strerror or e}") from e
        if hashlib.sha256(data).hexdigest() != asset.sha256:
            raise AssetError(f"asset {name}: {asset.path} is not the file the manifest pins (sha256 differs)")
        return data

    def problems(self, names: tuple[str, ...]) -> list[str]:
        """Why each of ``names`` cannot be had, if any cannot."""
        if self.problem:
            return [self.problem]
        out = []
        for name in names:
            try:
                self.read(name)
            except AssetError as e:
                out.append(str(e))
        return out
