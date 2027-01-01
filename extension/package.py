"""Build an installable ZIP archive of the AKY V4 Chrome Extension."""

from __future__ import annotations

import pathlib
import sys
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent
INCLUDE = (
    "manifest.json",
    "README.md",
    "sidepanel.html",
    "sidepanel.css",
    "icons/icon16.png",
    "icons/icon48.png",
    "icons/icon128.png",
    "src/api.js",
    "src/background.js",
    "src/content.js",
    "src/contract.js",
    "src/extractor.js",
    "src/form_engine.js",
    "src/sidepanel.js",
)


def build(output_path: pathlib.Path) -> pathlib.Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel in INCLUDE:
            src = ROOT / rel
            if not src.is_file():
                raise FileNotFoundError(f"Missing extension file: {rel}")
            zf.write(src, arcname=rel)
    return output_path


if __name__ == "__main__":
    dest = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT.parent / "dist" / "aky-v4-chrome-extension.zip"
    built = build(dest)
    print(f"Built {built} ({built.stat().st_size} bytes)")
