"""Builds the Unreal plugin and checks that it stands on its own, without Blender."""

from __future__ import annotations

import ast
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


builder = _load("build_unreal_plugin", ROOT / "build_unreal_plugin.py")


class TestUnrealPlugin(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.plugin = builder.build(self.tmp / "out")
        self.python = self.plugin / "Content" / "Python"

    def test_descriptor(self):
        data = json.loads((self.plugin / "AIBiomeComposer.uplugin").read_text(encoding="utf-8"))
        self.assertTrue(data["CanContainContent"], "Unreal only runs init_unreal.py from content plugins")
        for block in data["PythonRequirements"]:
            for line in block["Requirements"]:
                self.assertRegex(line, r"^[a-z0-9-]+==[0-9.]+ --hash=sha256:[0-9a-f]{64}$")

    def test_no_blender_code_at_import_time(self):
        files = list(self.python.rglob("*.py"))
        self.assertGreater(len(files), 20)
        self.assertFalse((self.python / "ai_biome_composer" / "blender").exists())
        for path in files:
            for node in ast.parse(path.read_text(encoding="utf-8")).body:
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                    [node.module or ""] if isinstance(node, ast.ImportFrom) else []
                self.assertFalse({n.split(".")[0] for n in names} & {"bpy", "bmesh", "mathutils"}, path.name)

    def test_generates_a_pack_from_the_plugin_folder(self):
        controller = _load("plugin_controller", self.python / "ai_biome_composer/export/ue5_studio_controller.py")
        exe, numpy_path = controller.editor_numpy_python()
        # Match the Studio worker's fallback when the test host lacks NumPy.
        if not exe:
            exe = controller.find_numpy_python()
            numpy_path = ""
        self.assertTrue(exe, "Run with a Python interpreter that has NumPy installed")
        cmd = controller.build_native_pack_command(exe, str(self.python), str(self.tmp / "packs"), resolution=505, tier="FAST")
        env = controller.native_pack_environment(python_path=numpy_path)
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, cwd=self.tmp)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(list((self.tmp / "packs").glob("*/layout.json"))), 1)

    def test_install_replaces_only_this_plugin(self):
        project = self.tmp / "Game"
        project.mkdir()
        with self.assertRaises(SystemExit):
            builder.install(self.plugin, project)
        (project / "Game.uproject").write_text("{}", encoding="utf-8")
        target = builder.install(self.plugin, project)
        (target / "stale.txt").write_text("x", encoding="utf-8")
        self.assertFalse((builder.install(self.plugin, project) / "stale.txt").exists())
        (target / "AIBiomeComposer.uplugin").unlink()
        with self.assertRaises(SystemExit):
            builder.install(self.plugin, project)
        self.assertTrue(target.exists())


if __name__ == "__main__":
    unittest.main()
