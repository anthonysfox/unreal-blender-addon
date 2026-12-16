"""Seating rocks in the terrain (no Blender, no Unreal)."""

import importlib.util
import math
import struct
import unittest
import zlib
from array import array
from pathlib import Path

EXPORT = Path(__file__).resolve().parents[1] / "ai_biome_composer" / "export"


def load(name):
    spec = importlib.util.spec_from_file_location(f"aib_test_{name}", EXPORT / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


rp, rm, sc, cw = (load(n) for n in ("ue5_rock_placement", "ue5_rock_material", "ue5_pcg_scatter", "ue5_catalog_wirer"))


def dome(radius=100.0, rings=10, around=24, closed=False):
    """A half ball, open underneath; or a whole ball."""
    span = math.pi if closed else math.pi / 2
    pts = [(0.0, 0.0, radius)]
    for i in range(1, rings + 1):
        t = span * i / rings
        for k in range(around):
            a = 2 * math.pi * k / around
            pts.append((radius * math.sin(t) * math.cos(a), radius * math.sin(t) * math.sin(a), radius * math.cos(t)))
    tris = [(0, 1 + k, 1 + (k + 1) % around) for k in range(around)]
    for i in range(rings - 1):
        for k in range(around):
            a, b = 1 + i * around + k, 1 + i * around + (k + 1) % around
            tris += [(a, a + around, b), (b, a + around, b + around)]
    return pts, tris


def terrain(f, n=201, step=50.0):
    half = (n - 1) * step / 2
    return rp.HeightField((-half, -half), (step, step), (n, n),
                          array("d", (f(-half + i * step, -half + j * step) for j in range(n) for i in range(n))))


BOULDERS = {"seed": 7, "density": 0.03, "scale": ((0.6,) * 3, (1.4,) * 3), "normal_z": (0.6, 1.0)}
CLIFFS = {"seed": 7, "density": 0.002, "scale": ((0.5,) * 3, (1.0,) * 3), "normal_z": (0.0, 0.8)}


class TestRockPlacement(unittest.TestCase):
    def seat_all(self, ground, shape, rule, slot="BoulderMeshes", **kw):
        return rp.place(ground, (-4500, -4500, 4500, 4500), {"m": shape}, [("m", 1)], rule, slot, **kw)["m"]

    def worst(self, ground, shape, places):
        out = []
        for p in places:
            z, x = p["z"], p["x"]
            frame = (x, rp._cross(z, x), z)
            out.append(rp.floating_cm(ground, shape, p["at"][0], p["at"][1], p["at"][2], frame, p["scale"]))
        return max(out)

    def test_open_and_closed_rocks_are_told_apart(self):
        self.assertTrue(rp.describe_shape(*dome())["open"])
        self.assertFalse(rp.describe_shape(*dome(closed=True))["open"])

    def test_nothing_floats_on_dunes(self):
        dunes = terrain(lambda x, y: 220 * math.sin(x / 600) + 90 * math.sin(y / 250))
        for closed in (False, True):
            shape = rp.describe_shape(*dome(closed=closed))
            places = self.seat_all(dunes, shape, BOULDERS)
            self.assertGreater(len(places), 20)
            self.assertLess(self.worst(dunes, shape, places), 0.0)

    def test_arch_of_a_closed_slab_is_buried(self):
        pts = [(x, y, z) for x in range(-200, 201, 10) for y in range(-60, 61, 10)
               for z in (80.0, 0.0 if abs(x) > 150 else 40.0)]
        rim = rp._rim(pts, -200.0, -60.0, 400.0)
        self.assertEqual(max(p[2] for p in rim if abs(p[0]) < 90), 40.0)

    def test_cliffs_stand_upright_in_the_hillside(self):
        hill = terrain(lambda x, y: 0.9 * x)
        shape = rp.describe_shape(*dome(400.0))
        places = self.seat_all(hill, shape, CLIFFS, "CliffMeshes")
        self.assertTrue(places)
        self.assertTrue(all(p["z"][2] > 0.95 for p in places))
        self.assertLess(self.worst(hill, shape, places), 0.0)

    def test_same_input_gives_the_same_rocks_and_water_keeps_them_out(self):
        flat, shape = terrain(lambda x, y: 0.0), rp.describe_shape(*dome())
        self.assertEqual(self.seat_all(flat, shape, BOULDERS), self.seat_all(flat, shape, BOULDERS))
        self.assertEqual(self.seat_all(flat, shape, BOULDERS, water_z=500.0), [])

    def test_rock_piles_are_seated_like_boulders(self):
        slots = {"DebrisMeshes": {"entries": [("/G/Mossy_Rocks", 15), ("/G/Twig", 15), ("/G/Rock_Tiny", 15)], "proxy": False},
                 "BoulderMeshes": {"entries": [("/G/Big", 20)], "proxy": False}}
        size = {"/G/Mossy_Rocks": (302, 28), "/G/Twig": (167, 8), "/G/Rock_Tiny": (40, 20)}.get
        out = cw.rock_piles_to_boulders(slots, size)
        self.assertEqual(out["BoulderMeshes"]["entries"], [("/G/Big", 20), ("/G/Mossy_Rocks", 20)])
        self.assertEqual([m for m, _ in out["DebrisMeshes"]["entries"]], ["/G/Twig", "/G/Rock_Tiny"])
        self.assertEqual(cw.rock_piles_to_boulders(out, size), out)

    def test_rocks_past_the_tile_stay_outside_it_and_on_the_ground(self):
        hills = load("ue5_surroundings")
        land, shape = terrain(lambda x, y: 150 * math.sin(x / 900) + 0.02 * y, 401, 450.0), rp.describe_shape(*dome())
        spots = hills.rock_spots(rp, land, 7500.0, {"m": shape}, {"BoulderMeshes": [("m", 1)]}, None, 5, False)["m"]
        self.assertGreater(len(spots), 300)
        self.assertFalse([p for p in spots if abs(p["at"][0]) < 7500 and abs(p["at"][1]) < 7500])
        self.assertLess(self.worst(land, shape, spots), 0.0)

    def test_graph_record_round_trips(self):
        slots = {"BoulderMeshes": {"entries": [("/G/Rock", 5)], "proxy": False, "density": 1.0, "looks": {}, "scale": None}}
        plan = sc.scatter_plan("x", slots, water_z_cm=None, path_mask=None, projection=None, z_range_cm=(0, 1), density_scale=0.5)
        self.assertEqual(sc.slots_from_record(sc.slots_record(plan)), (slots, 0.5))
        self.assertIsNone(sc.slots_from_record(""))

    def test_height_image_keeps_the_terrain(self):
        values = array("d", (10.0, 20.0, 30.0, 50.0, 40.0, 10.0))
        png, low, span = rm.height_png(values, 3, 2)
        self.assertEqual((low, span), (10.0, 40.0))
        self.assertEqual(struct.unpack(">IIBB", png[16:26]), (3, 2, 16, 0))
        start = png.index(b"IDAT") + 4
        raw = zlib.decompress(png[start:start + struct.unpack(">I", png[start - 8:start - 4])[0]])
        got = struct.unpack(">3H", raw[1:7]) + struct.unpack(">3H", raw[8:14])
        for g, v in zip(got, values):
            self.assertAlmostEqual(low + g / 65535 * span, v, delta=0.01)

    def test_blend_height_follows_rock_size(self):
        self.assertLess(rm.blend_height_cm(12), 4)
        self.assertEqual(rm.blend_height_cm(1500), 50)


if __name__ == "__main__":
    unittest.main()
