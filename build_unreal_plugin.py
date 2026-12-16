"""Assemble the Unreal plugin from this repo's shared code.

    python build_unreal_plugin.py                              -> dist/unreal/AIBiomeComposer + a zip
    python build_unreal_plugin.py --install "C:/My/UEProject"  -> also copies it into <project>/Plugins

Restart Unreal Editor after installing.
"""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PLUGIN = "AIBiomeComposer"
TEMPLATE = ROOT / "unreal" / PLUGIN
PACKAGE = ROOT / "ai_biome_composer"
BLENDER_ONLY = {"ue5_exporter.py", "ue5_bridge_worker.py"}
PACKAGE_INIT = '"""AI Biome Composer code shared with the Blender add-on (Unreal build, no bpy)."""\n'


def _ignore(_folder: str, names: list[str]) -> set[str]:
    return {n for n in names if n == "__pycache__" or n.endswith((".pyc", ".pyo")) or n in BLENDER_ONLY}


def _replace_tree(source: Path, target: Path) -> None:
    if target.exists():
        if not (target / f"{PLUGIN}.uplugin").is_file():
            raise SystemExit(f"{target} exists but is not this plugin; not touching it.")
        shutil.rmtree(target)
    shutil.copytree(source, target, ignore=_ignore)


def build(out_dir: Path | None = None) -> Path:
    target = (out_dir or ROOT / "dist" / "unreal") / PLUGIN
    _replace_tree(TEMPLATE, target)
    package = target / "Content" / "Python" / "ai_biome_composer"
    for part in ("core", "export"):
        shutil.copytree(PACKAGE / part, package / part, ignore=_ignore)
    (package / "__init__.py").write_text(PACKAGE_INIT, encoding="utf-8")
    return target


def install(plugin_dir: Path, project_dir: Path) -> Path:
    if not list(project_dir.glob("*.uproject")):
        raise SystemExit(f"No .uproject file in {project_dir}")
    target = project_dir / "Plugins" / PLUGIN
    target.parent.mkdir(exist_ok=True)
    _replace_tree(plugin_dir, target)
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--install", metavar="PROJECT_DIR", type=Path, help="Unreal project folder to install into")
    args = parser.parse_args()
    plugin_dir = build()
    version = json.loads((plugin_dir / f"{PLUGIN}.uplugin").read_text(encoding="utf-8"))["VersionName"]
    archive = shutil.make_archive(str(plugin_dir.parent / f"{PLUGIN}-{version}"), "zip", plugin_dir.parent, PLUGIN)
    print(f"Built {plugin_dir}\nBuilt {archive}")
    if args.install:
        print(f"Installed to {install(plugin_dir, args.install)}. Restart Unreal Editor to load it.")


if __name__ == "__main__":
    main()
