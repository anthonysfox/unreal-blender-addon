"""Package ai_biome_composer into a Blender 5.0 extension zip ready for 'Install from Disk...'."""

from __future__ import annotations

import os
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PKG_DIR = ROOT / "ai_biome_composer"
OUT_DIR = ROOT / "dist"
OUT_ZIP = OUT_DIR / "ai_biome_composer-1.4.0-blender5.zip"


def build_extension_zip() -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(OUT_ZIP, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for dirpath, dirnames, filenames in os.walk(PKG_DIR):
            dirnames[:] = [d for d in dirnames if d != "__pycache__"]
            for fname in sorted(filenames):
                if fname.endswith((".pyc", ".pyo")):
                    continue
                full_path = Path(dirpath) / fname
                # Blender 5.0 extension zip requires a single root folder matching the manifest 'id'
                arcname = full_path.relative_to(ROOT)
                zf.write(full_path, arcname.as_posix())
    return OUT_ZIP


if __name__ == "__main__":
    zip_path = build_extension_zip()
    print(f"Built Blender 5.0 extension archive: {zip_path}")
