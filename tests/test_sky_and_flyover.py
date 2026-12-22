"""Sky descriptions and camera flights (no Blender, no Unreal)."""

import importlib.util
import json
import math
import sys
import tempfile
import types
import unittest
from pathlib import Path

PKG = Path(__file__).resolve().parents[1] / "ai_biome_composer"


def load(name):
    spec = importlib.util.spec_from_file_location(f"aib_test_{name}", PKG / "export" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


uds, fly = load("ue5_sky"), load("ue5_flyover")
sky = uds.rules


class TestPartitionFoliage(unittest.TestCase):
    def setUp(self):
        self.hills = load("ue5_surroundings")
        ns = types.SimpleNamespace

        class Foliage:
            @classmethod
            def static_class(cls):
                return cls

            def __init__(self, guid):
                self.actor_guid = guid
                self.actor_instance_guid = None  # zero in the editor

        self.first = ns(to_string=lambda: "first")
        self.second = ns(to_string=lambda: "second")
        self.loaded = [Foliage(self.first)]
        self.events = []
        self.descs = [ns(native_class=Foliage, guid=g, instance_guid=g) for g in (self.first, self.second)]
        self.descs.append(ns(native_class=object))

        def request(ids):
            self.events.append(("load", ids))
            self.loaded.extend(Foliage(g) for g in ids)

        def release(ids):
            self.events.append(("release", ids))
            self.loaded[:] = [a for a in self.loaded if a.actor_guid not in ids]

        self.lib = ns(get_actor_descs=lambda: self.descs, load_actors=request, unload_actors=release)
        self.u = ns(WorldPartitionBlueprintLibrary=self.lib, InstancedFoliageActor=Foliage,
                    EditorActorSubsystem=object, get_editor_subsystem=lambda _: ns(get_all_level_actors=lambda: self.loaded))

    def test_repeated_updates_hold_only_missing_cells(self):
        for _ in range(2):
            with self.hills.foliage_cells(self.u):
                with self.hills.foliage_cells(self.u):
                    self.assertEqual(len(self.loaded), 2)
            self.assertEqual([a.actor_guid for a in self.loaded], [self.first])
        self.assertEqual(self.events, [("load", [self.second]), ("release", [self.second])] * 2)

    def test_unavailable_cell_stops_before_removal(self):
        self.lib.load_actors = lambda ids: None
        with self.assertRaisesRegex(RuntimeError, "Unavailable partition cells: 1"):
            self.hills.clear_trees(self.u, "test")
        self.assertEqual(self.events, [("release", [self.second])])

    def test_exception_releases_only_requested_cells(self):
        with self.assertRaisesRegex(ValueError, "write failed"):
            with self.hills.foliage_cells(self.u):
                raise ValueError("write failed")
        self.assertEqual([a.actor_guid for a in self.loaded], [self.first])

    def test_non_partitioned_world_needs_no_loader(self):
        self.descs = None
        with self.hills.foliage_cells(self.u):
            self.assertEqual(self.events, [])


class TestSky(unittest.TestCase):
    def words(self, text, **start):
        before = sky.clean_sky(start)
        after, understood = sky.sky_from_words(text, before)
        self.assertTrue(understood, text)
        return after, {k for k in after if after[k] != before[k]}

    def test_plain_words_set_time_and_weather(self):
        storm, _ = self.words("a violent thunderstorm in the afternoon")
        self.assertGreater(min(storm["rain"], storm["lightning"], storm["clouds"]), 5.0)
        self.assertEqual(storm["hour"], 15.0)
        night, _ = self.words("clear starry night with northern lights")
        self.assertGreater(night["aurora"], 0.3)
        self.assertTrue(night["hour"] > 22.0 and night["clouds"] < 2.0)
        self.assertEqual(self.words("sandstorm at 4:30 pm")[0]["hour"], 16.5)
        self.assertEqual(self.words("12 am")[0]["hour"], 0.0)

    def test_words_change_only_what_they_mention(self):
        self.assertEqual(self.words("more clouds and no fog", clouds=3, fog=4)[1], {"clouds", "fog"})
        self.assertEqual(self.words("less wind", wind=5)[0]["wind"], 3.0)
        self.assertEqual(self.words("storm with no fog")[0]["fog"], 0.0)
        self.assertEqual(self.words("sunlight from the west")[0]["sun_yaw"], 90.0)
        self.assertEqual(self.words("golden hour with a few clouds")[0]["clouds"], 3.5)

    def test_a_stormy_sunset_still_shows_the_sun(self):
        out, _ = self.words("stormy sunset")
        self.assertLess(out["clouds"], 8.0)
        self.assertGreater(out["rain"], 5.0)

    def test_unknown_words_are_not_guessed(self):
        self.assertFalse(sky.sky_from_words("make it purple")[1])

    def test_values_stay_in_range_whatever_comes_in(self):
        out = sky.clean_sky({"hour": 99, "fog": -3, "sun_yaw": 725, "clouds": "x", "rain": float("nan"), "wind": True, "nope": 1})
        self.assertEqual((out["hour"], out["fog"], out["sun_yaw"], out["clouds"], out["rain"], out["wind"]), (24.0, 0.0, 5.0, 3.0, 0.0, 2.0))
        for name in sky.LOOKS:
            self.assertEqual(set(sky.look(name)), set(sky.SKY_FIELDS))

    def test_sun_geometry_matches_the_editor(self):
        # Measured from Ultra Dynamic Sky's sun at Sun Yaw 0: hour -> (height, yaw).
        for hour, high, yaw in ((7, 13.0, -82.4), (8, 25.7, -73.9), (9, 37.8, -63.4), (15, 37.8, 63.4), (17, 13.0, 82.4)):
            self.assertAlmostEqual(sky.hour_for_elevation(high, hour > 12), hour, delta=0.03)
            self.assertAlmostEqual(sky.light_yaw_offset(hour), yaw, delta=0.1)

    def test_settings_round_trip(self):
        start = sky.clean_sky({"hour": 17.3, "sun_yaw": 200, "clouds": 4, "aurora": 0.2, "rain": 3})
        back = uds.sky_from_settings(uds.sky_settings(start), uds.weather_settings(start))
        for key, value in start.items():
            self.assertAlmostEqual(back[key], value, delta=0.02, msg=key)

    def test_every_biome_gets_a_sky_that_fits(self):
        lake = sky.sky_for_biome({"atmosphere": {"sun_elevation_deg": 14, "sun_rotation_deg": 110}, "biome_name": "Alpine Lake Dawn"})
        self.assertTrue(6.5 < lake["hour"] < 8.0)
        self.assertEqual(lake["sun_yaw"], 110.0)
        dunes = sky.sky_for_biome({"atmosphere": {"sun_elevation_deg": 14}, "biome_name": "Dunes", "mood_summary": "at sunset"})
        self.assertTrue(16.0 < dunes["hour"] < 17.5)
        self.assertEqual(sky.sky_for_biome({"sky": {"hour": 22, "clouds": 1}})["hour"], 22.0)
        self.assertEqual(sky.sky_for_biome(None), sky.clean_sky(sky.sky_for_biome(None)))

    def test_ai_schema_covers_every_field(self):
        schema = sky.sky_response_schema()
        self.assertEqual(set(schema["properties"]), set(sky.SKY_FIELDS))
        json.dumps(schema)


class TestWeatherForFlight(unittest.TestCase):
    def test_settings_come_back_and_the_level_stays_unchanged(self):
        own = {name: 1.0 for name in uds.FLIGHT_WEATHER if name != "RainDropsScale"}  # one this version lacks
        modes = []

        class Weather:
            def get_class(self):
                return types.SimpleNamespace(get_name=lambda: f"{uds.WEATHER_CLASS}_C")

            def get_editor_property(self, name):
                return own[name]

            def set_editor_property(self, name, value, mode=None):
                own[name] = value
                modes.append(mode)

        actors = [Weather()]
        unreal = types.SimpleNamespace(
            PropertyAccessChangeNotifyMode=types.SimpleNamespace(NEVER="never"), EditorActorSubsystem=None,
            get_editor_subsystem=lambda _cls: types.SimpleNamespace(get_all_level_actors=lambda: actors))
        before = dict(own)
        restore = uds.weather_for_flight(unreal)
        self.assertEqual(own["MaxSpawnDistance"], uds.FLIGHT_WEATHER["MaxSpawnDistance"])
        restore()
        self.assertEqual(own, before)
        self.assertEqual(set(modes), {"never"})
        actors.clear()
        uds.weather_for_flight(unreal)()  # no Ultra Dynamic Sky in the level


class TestFlyover(unittest.TestCase):
    @staticmethod
    def land(x, y):
        if max(abs(x), abs(y)) > 90000:
            return None
        river = 4000 * math.sin(y / 20000)
        return 3000 * math.sin(x / 9000) + 9000 * (1 - math.exp(-((x - river) / 6000) ** 2))

    def flight(self, style, **kw):
        return fly.flyover(self.land, style, 20.0, reach=90000.0, tile=7000.0, **kw)

    def test_flights_clear_the_ground_and_fill_the_time(self):
        for style in fly.STYLES:
            for wooded in (False, True):
                keys = self.flight(style, water_z=-500.0, wooded=wooded)
                self.assertEqual((keys[0][0], keys[-1][0]), (0.0, 20.0))
                room = min(p[2] - max(self.land(p[0], p[1]), -500.0) for _, p, _ in keys)
                self.assertGreater(room, 3000.0 if wooded else 1300.0, style)

    def test_flights_are_smooth(self):
        for style in fly.STYLES:
            turns = [r for _, _, r in self.flight(style)]
            self.assertLess(max(abs(a[2] - b[2]) for a, b in zip(turns, turns[1:])) / fly.KEY_SECONDS, 35.0, style)
            self.assertTrue(all(-56.0 < r[1] < 13.0 for r in turns))

    def test_valley_flight_follows_the_river(self):
        line = fly.valley_line(self.land, 80000.0, -1e9)
        off = [abs(x - 4000 * math.sin(y / 20000)) for x, y in line]
        self.assertLess(sum(off) / len(off), 4500.0)

    def test_valley_flight_keeps_a_drones_pace_over_the_tile(self):
        flight = self.flight("Follow the valley", water_z=-500.0)
        places = [p for _, p, _ in flight]
        turns = [r for _, _, r in flight]
        pace = [math.hypot(b[0] - a[0], b[1] - a[1]) / fly.KEY_SECONDS for a, b in zip(places, places[1:])]
        mid_pace = pace[len(pace) // 4: 3 * len(pace) // 4]
        expected_speed = fly.cinematic_speed_cm_s(max(1200.0, fly.CLEARANCE_CM * 0.85), fly.FOCAL_MM)
        self.assertLess(max(pace), expected_speed * 1.45)
        self.assertGreater(min(mid_pace), expected_speed * 0.65)
        self.assertLess(pace[0], min(mid_pace))
        self.assertLess(pace[-1], min(mid_pace))
        self.assertLess(min(math.hypot(p[0], p[1]) for p in places), 7000.0)
        self.assertTrue(all(abs(r[0]) <= 7.51 for r in turns))
        self.assertLess(abs(turns[0][0]), 1.5)
        self.assertLess(abs(turns[-1][0]), 1.5)

    def test_render_cvar_map_merges_overrides(self):
        base = fly.render_cvar_map()
        for key in ("foliage.ForceLOD", "r.ForceLOD", "r.Nanite.MaxPixelsPerEdge",
                    "r.RayTracing.Culling.Radius", "foliage.CullDistanceScale"):
            self.assertIn(key, base)
        merged = fly.render_cvar_map({"r.ForceLOD": 1, "custom.CVar": 2.5})
        self.assertEqual(merged["r.ForceLOD"], 1.0)
        self.assertEqual(merged["custom.CVar"], 2.5)
        self.assertEqual(base["r.ForceLOD"], 0.0)


class TestFlightWeatherAndSurroundings(unittest.TestCase):
    def test_flight_weather_avoids_clumpy_snow_and_applies_to_world(self):
        self.assertGreaterEqual(uds.FLIGHT_WEATHER["CollisionPathBufferLength"], 16000)
        self.assertLess(uds.FLIGHT_WEATHER["SnowParticleSpawnCount"], 120000.0)
        self.assertEqual(uds.FLIGHT_WEATHER["WindFogIntensityFromSnow"], 0.0)

        class CollisionMode:
            def __init__(self, val):
                self.val = val

        CollisionMode.SIMPLE_COLLISION = CollisionMode(0)
        CollisionMode.NO_COLLISION = CollisionMode(2)
        state = {
            "TimeOfDay": 820.0,
            "Snow": 5.0,
            "ParticleCollisionMode": CollisionMode.SIMPLE_COLLISION,
            "CollisionPathBufferLength": 2000,
            "SnowParticleSpawnCount": 20000.0,
            "RefreshSettings": False,
        }
        called = []

        class FakeActor:
            def __init__(self, cls_name):
                self._cls = cls_name

            def get_class(self):
                return types.SimpleNamespace(get_name=lambda: self._cls)

            def get_editor_property(self, name):
                return state[name]

            def set_editor_property(self, name, val, _mode=None):
                state[name] = val

            def set_shared_weather_particle_parameters(self):
                called.append("shared")

            def update_active_variables(self):
                called.append("active")

            def update_static_variables(self):
                called.append("static")

        actors = [FakeActor(f"{uds.SKY_CLASS}_C"), FakeActor(f"{uds.WEATHER_CLASS}_C")]
        unreal = types.SimpleNamespace(
            Actor=object,
            PropertyAccessChangeNotifyMode=types.SimpleNamespace(NEVER="never"),
            GameplayStatics=types.SimpleNamespace(get_all_actors_of_class=lambda _w, _cls: actors),
        )
        ok = uds.apply_flight_weather_in_world(unreal, object(), sky_override=sky.look("Snowfall"))
        self.assertTrue(ok)
        self.assertEqual(state["ParticleCollisionMode"], CollisionMode.NO_COLLISION)
        self.assertEqual(state["CollisionPathBufferLength"], uds.FLIGHT_WEATHER["CollisionPathBufferLength"])
        self.assertTrue(state["RefreshSettings"])
        self.assertIn("shared", called)

    def test_near_spots_taper_smoothly_beyond_tile(self):
        surr = load("ue5_surroundings")
        scatter = load("ue5_pcg_scatter")
        self.assertGreaterEqual(surr.NEAR_REACH_CM, 10000.0)
        heights = lambda x, y: 0.0 if max(abs(x), abs(y)) <= 30000.0 else None
        slots = {
            "GrassMeshes": {"entries": [("/Game/M/Grass", 10)], "density": 1.0},
            "FernMeshes": {"entries": [("/Game/M/Fern", 10)], "density": 1.0},
        }
        spots = surr.near_spots(None, heights, 5000.0, slots, scatter.SLOT_RULES, None, 7)
        grass = spots[("GrassMeshes", "/Game/M/Grass")]
        inner = [p for p in grass if 5030.0 <= max(abs(p[0]), abs(p[1])) <= 8000.0]
        outer = [p for p in grass if max(abs(p[0]), abs(p[1])) >= 13000.0]
        inner_area = (8000.0 * 2.0) ** 2 - (5030.0 * 2.0) ** 2
        outer_area = (30000.0 * 2.0) ** 2 - (13000.0 * 2.0) ** 2
        self.assertGreater(len(inner) / inner_area, len(outer) / outer_area)
        self.assertGreaterEqual(surr.WALK_REACH_CM, 50000.0)
        self.assertTrue(outer)

    def test_it_still_works_with_only_the_tile(self):
        small = lambda x, y: 100.0 if max(abs(x), abs(y)) <= 7000 else None
        for style in fly.STYLES:
            self.assertTrue(fly.flyover(small, style, 8.0, reach=7000.0, tile=7000.0))

    def test_follow_weather_camera_updates_udw_transform(self):
        from types import SimpleNamespace

        uds = load("ue5_sky")
        props, calls = {}, []

        class Weather:
            def set_editor_property(self, name, value, _notify=None):
                props[name] = value

            def ef_update_custom_weather_particle_camera(self):
                calls.append("updated")

        class Rot:
            def get_forward_vector(self):
                return (0.8, 0.6, 0.0)

        class CamMgr:
            def get_camera_location(self):
                return (12000.0, -4000.0, 2200.0)

            def get_camera_rotation(self):
                return Rot()

        unreal = SimpleNamespace(
            PropertyAccessChangeNotifyMode=SimpleNamespace(NEVER=0),
            GameplayStatics=SimpleNamespace(get_player_camera_manager=lambda _w, _i: CamMgr()),
        )
        ok = uds.follow_weather_camera(unreal, object(), Weather())
        self.assertTrue(ok)
        self.assertTrue(props["ApplyCustomWeatherParticleCameraTransform"])
        self.assertEqual(props["CustomWeatherParticleCameraLocation"], (12000.0, -4000.0, 2200.0))
        self.assertEqual(props["CustomWeatherParticleCameraForwardVector"], (0.8, 0.6, 0.0))
        self.assertEqual(calls, ["updated"])

    def test_low_river_skim_stays_lower_than_valley_flight_and_clears_water(self):
        self.assertIn("Low river skim", fly.STYLES)
        def valley_height(x, y):
            return 250.0 + ((abs(x) / 3500.0) ** 2) * 2400.0
        high_keys = fly.flyover(valley_height, "Follow the valley", 16.0, reach=40000.0, tile=4500.0, water_z=450.0, wooded=True)
        skim_keys = fly.flyover(valley_height, "Low river skim", 16.0, reach=40000.0, tile=4500.0, water_z=450.0, wooded=True)
        high_mean_z = sum(k[1][2] for k in high_keys) / len(high_keys)
        skim_mean_z = sum(k[1][2] for k in skim_keys) / len(skim_keys)
        self.assertLess(skim_mean_z, high_mean_z)
        self.assertTrue(all(k[1][2] > 450.0 + 700.0 for k in skim_keys))

    def test_pick_trees_prefers_nanite_megascans_species(self):
        surr = load("ue5_surroundings")
        candidates = [
            ("/Game/Low/SM_English_Oak_01_A", 2000.0, 1200.0, 1700),
            ("/Game/EuropeanBeech/Geometry/PivotPainter/SM_EuropeanBeech_Forest_06_PP", 2200.0, 1500.0, 90000),
            ("/Game/EuropeanBeech/Geometry/PivotPainter/SM_EuropeanBeech_Forest_07_PP", 2100.0, 1400.0, 110000),
            ("/Game/BlackAlder/Geometry/PivotPainter/SM_BlackAlder_Field_01_PP", 1900.0, 1200.0, 22000),
        ]
        flags = {p: ("Low" not in p) for p, *_ in candidates}
        picked = surr.pick_trees(candidates, nanite_flags=flags, limit=2)
        self.assertEqual(len(picked), 2)
        self.assertNotIn("/Game/Low/SM_English_Oak_01_A", picked)
        self.assertTrue(any("EuropeanBeech" in p for p in picked))
        self.assertTrue(any("BlackAlder" in p for p in picked))

    def test_walk_pick_spawn_point_and_ui_button(self):
        walk = load("ue5_walk")
        ui = load("ue5_studio_ui")
        self.assertEqual(ui.BUTTON_HANDLERS.get("btn_walk"), "on_walk")
        self.assertTrue(callable(getattr(ui.StudioUI, "on_walk", None)))
        # Flood x < 0 below water_z=500, keep x >= 800 dry and gently sloped
        height = lambda x, y: (300.0 if x < 0.0 else 720.0 + 0.04 * abs(y))
        (sx, sy, sz), yaw = walk.pick_spawn_point(height, tile_half_cm=4500.0, water_z_cm=500.0)
        self.assertGreaterEqual(sz, 500.0 + 150.0 + walk.SPAWN_CLEAR_Z)
        self.assertGreaterEqual(sx, 0.0)
        self.assertTrue(-180.0 <= yaw <= 180.0)

    def test_quality_profiles_and_radii(self):
        quality = load("ue5_quality")
        live = quality.cvar_map("Live Walk")
        cine = quality.cvar_map("Cinematic")
        self.assertEqual(live["sg.GlobalIlluminationQuality"], 1.0)
        self.assertEqual(live["r.Lumen.DiffuseIndirect.Allow"], 0.0)
        self.assertEqual(live["r.ScreenPercentage"], 67.0)
        self.assertEqual(cine["sg.GlobalIlluminationQuality"], 3.0)
        self.assertEqual(cine["r.Lumen.DiffuseIndirect.Allow"], 1.0)
        self.assertEqual(cine["r.ScreenPercentage"], 100.0)
        self.assertGreater(quality.pcg_radius_cm("Cinematic"), quality.pcg_radius_cm("Live Walk"))
        self.assertEqual(quality.cvar_map("unknown")["r.ScreenPercentage"], live["r.ScreenPercentage"])

    def test_valley_detail_pcg_names_and_slots(self):
        pcg = load("ue5_pcg_scatter")
        self.assertEqual(pcg.valley_graph_name("autumn_river_valley"), "PCG_autumn_river_valley_ValleyDetail")
        self.assertEqual(pcg.valley_volume_label("autumn_river_valley"), "AI_Biome_autumn_river_valley_PCG_ValleyDetail")
        self.assertGreaterEqual(len(pcg.VALLEY_DETAIL_SLOTS), 4)
        self.assertIn("FernMeshes", pcg.VALLEY_DETAIL_SLOTS)
        self.assertIn("GrassMeshes", pcg.VALLEY_DETAIL_SLOTS)

    def test_pick_trees_strict_nanite_filter_limit_six(self):
        surr = load("ue5_surroundings")
        candidates = [
            ("/Game/Low/SM_English_Oak_01_A", 2000.0, 1200.0, 1700),
            ("/Game/Low/SM_Sparse_Maple_01", 1900.0, 1100.0, 1900),
            ("/Game/EuropeanBeech/SM_EuropeanBeech_Forest_05_PP", 2200.0, 1500.0, 95000),
            ("/Game/EuropeanBeech/SM_EuropeanBeech_Forest_07_PP", 2100.0, 1400.0, 110000),
            ("/Game/BlackAlder/SM_BlackAlder_Field_01_PP", 1900.0, 1200.0, 22000),
            ("/Game/BlackAlder/SM_BlackAlder_Field_03_PP", 1950.0, 1250.0, 24000),
            ("/Game/AIBiome/BakedTrees/SM_European_Aspen_01_A", 1455.0, 720.0, 180000),
            ("/Game/AIBiome/BakedTrees/SM_Norway_Maple_Forest_01_B", 1523.0, 920.0, 210000),
        ]
        flags = {p: ("Low" not in p) for p, *_ in candidates}
        picked = surr.pick_trees(candidates, nanite_flags=flags, limit=6)
        self.assertEqual(len(picked), 6)
        for p in picked:
            self.assertTrue(flags[p], f"Non-Nanite tree leaked into limit=6 pick: {p}")

    def test_water_graph_v5_and_ui_v9_controls(self):
        water = load("ue5_water")
        self.assertEqual(water.GRAPH_VERSION, "6")
        self.assertGreater(water.DEFAULT_FLOW_SPEED_CM_S, 0.0)
        self.assertGreater(water.DEFAULT_FOAM_STRENGTH, 0.0)
        self.assertGreater(water.DEFAULT_FOAM_DEPTH_CM, 0.0)
        self.assertGreater(water.DEFAULT_ROCK_FOAM_RADIUS_CM, 0.0)
        ui = load("ue5_studio_ui")
        self.assertGreaterEqual(int(ui.STUDIO_UI_VERSION), 9)
        layout = str(ui.build_layout())
        self.assertIn("cmb_quality", layout)
        self.assertIn("cmb_world_size", layout)
        self.assertIn("btn_critique", layout)

    def test_phase1_look_grade_surroundings_v9_and_rock_v5(self):
        sky = load("ue5_sky")
        surr = load("ue5_surroundings")
        rock_mat = load("ue5_rock_material")
        scatter = load("ue5_pcg_scatter")
        dawn = sky.look_grade_settings({"hour": 6.5, "clouds": 2.0})
        storm = sky.look_grade_settings({"hour": 13.0, "clouds": 8.0})
        self.assertLess(dawn["auto_exposure_bias"], storm["auto_exposure_bias"])
        self.assertLess(dawn["local_exposure_highlight_contrast_scale"], 1.0)
        self.assertEqual(surr.GRAPH_VERSION, "9")
        self.assertEqual(surr.TREE_KINDS, 8)
        self.assertEqual(rock_mat.GRAPH_VERSION, "6")
        self.assertIn("ReedMeshes", scatter.SLOT_RULES)
        self.assertIn("ReedMeshes", scatter.VALLEY_DETAIL_SLOTS)
        self.assertGreaterEqual(scatter.TREE_WATER_MARGIN_CM, 150.0)

    def test_conifer_pick_trees_and_grove_clustering(self):
        surr = load("ue5_surroundings")
        cands = [
            ("/Game/AIBiome/BakedTrees/SM_European_Aspen_01_A", 1455.0, 720.0, 180000),
            ("/Game/AIBiome/BakedTrees/SM_European_Aspen_01_B", 1084.0, 620.0, 150000),
            ("/Game/AIBiome/BakedTrees/SM_Norway_Maple_Forest_01_B", 1523.0, 920.0, 210000),
            ("/Game/AIBiome/BakedTrees/SM_Norway_Spruce_01_A", 1600.0, 650.0, 190000),
            ("/Game/AIBiome/BakedTrees/SM_Norway_Spruce_01_B", 1400.0, 600.0, 175000),
            ("/Game/BlackAlder/SM_BlackAlder_Field_01_PP", 1605.0, 1188.0, 22000),
            ("/Game/EuropeanBeech/SM_EuropeanBeech_Forest_05_PP", 2530.0, 1190.0, 95000),
            ("/Game/EuropeanBeech/SM_EuropeanBeech_Forest_07_PP", 1431.0, 800.0, 110000),
        ]
        flags = {p: True for p, *_ in cands}
        picked = surr.pick_trees(cands, nanite_flags=flags, limit=6)
        self.assertTrue(any("Spruce" in p for p in picked))
        self.assertEqual(len({surr.grove_species_index(float(k * 9000), 1000.0, 6) for k in range(6)}) >= 2, True)

    def test_phase2_fx_and_nanite_foliage_planners(self):
        fx = load("ue5_fx")
        nf = load("ue5_nanite_foliage")
        autumn = fx.fx_profile("temperate", "autumn", has_water=True)
        desert = fx.fx_profile("desert", "dry", has_water=False)
        self.assertTrue(autumn["river_mist"])
        self.assertEqual(autumn["particle_kind"], "leaves")
        self.assertFalse(desert["river_mist"])
        self.assertEqual(desert["particle_kind"], "dust")

        plan = nf.plan_nanite_copies(
            ["/Game/Fab/Plants/Grass_01.Grass_01", "/Game/Baked/Tree_01", "/Game/Fab/Plants/Fern_01"],
            {"/Game/Fab/Plants/Grass_01": False, "/Game/Baked/Tree_01": True, "/Game/Fab/Plants/Fern_01": False},
        )
        self.assertEqual(len(plan), 2)
        self.assertTrue(plan[0][1].startswith(nf.NANITE_FOLIAGE_FOLDER))
        existing = {dst for _, dst in plan}
        self.assertEqual(nf.resolve_nanite_override("/Game/Fab/Plants/Grass_01", existing), plan[0][1])

    def test_phase3_critique_phase4_wp_and_multibiome_presets(self):
        crit = load("ue5_critique")
        wp = load("ue5_world_partition")
        assets = load("ue5_biome_assets")
        fx = load("ue5_fx")
        # Register package stub without importing bpy via __init__.py so relative imports work cleanly
        pkg_name = "aib_test_pkg"
        if pkg_name not in sys.modules:
            pkg_stub = types.ModuleType(pkg_name)
            pkg_stub.__path__ = [str(PKG)]
            sys.modules[pkg_name] = pkg_stub
            for sub in ("core", "export"):
                sub_mod = types.ModuleType(f"{pkg_name}.{sub}")
                sub_mod.__path__ = [str(PKG / sub)]
                sys.modules[f"{pkg_name}.{sub}"] = sub_mod
        schema = importlib.import_module(f"{pkg_name}.core.schema")
        native = importlib.import_module(f"{pkg_name}.export.ue5_native_pack")

        parsed = crit.parse_critique_adjustments(
            '```json\n{"summary": "Lowered highlight blowouts", "sky": {"hour": 30.0, "clouds": 4.5}, '
            '"lookdev": {"water_roughness": 0.99, "density_scale": 1.1}, "auto_exposure_bias": -2.5}\n```'
        )
        self.assertEqual(parsed["sky"]["hour"], 23.95)
        self.assertEqual(parsed["sky"]["clouds"], 4.5)
        self.assertEqual(parsed["lookdev"]["water_roughness"], 0.35)
        self.assertEqual(parsed["auto_exposure_bias"], -1.2)

        single = wp.plan_world_partition("Single Tile")
        open_w = wp.plan_world_partition("Open World (2 km)")
        self.assertFalse(single["world_partition"])
        self.assertTrue(open_w["world_partition"])
        self.assertGreater(open_w["extent_cm"], single["extent_cm"])
        self.assertTrue(open_w["generate_at_runtime"])

        # Biome-agnostic stress test: non-forest basalt coast & desert ruins
        coast_spec = json.loads(json.dumps(schema.BUILTIN_PRESETS["VOLCANIC_CALDERA"]))
        coast_spec["terrain"]["landform_type"] = "COAST_ISLAND"
        desert_spec = schema.BUILTIN_PRESETS["DESERT_RUINS"]
        for name, spec_dict, exp_clim in (("coast", coast_spec, "volcanic"), ("desert", desert_spec, "desert")):
            self.assertEqual(assets.biome_climate(spec_dict), exp_clim)
            prof = fx.fx_profile(exp_clim, assets.season_of(spec_dict), has_water=(name == "coast"))
            self.assertNotEqual(prof["particle_kind"], "leaves")
        with tempfile.TemporaryDirectory() as td:
            sp = Path(td) / "desert.json"
            sp.write_text(json.dumps(desert_spec), encoding="utf-8")
            self.assertEqual(native.main(["--spec", str(sp), "--out", td, "--res", "505", "--tier", "FAST"]), 0)

    def test_studio_ui_v10_layout_and_null_guards(self):
        ui_mod = load("ue5_studio_ui")
        self.assertEqual(ui_mod.STUDIO_UI_VERSION, "11")
        names = {n["name"] for n in ui_mod.iter_layout(ui_mod.build_layout())}
        for required in ("tabs", "btn_tab_generate", "btn_tab_fab", "btn_tab_lookdev", "btn_tab_sky",
                         "cmb_world_size", "btn_critique"):
            self.assertIn(required, names)
        dummy = object.__new__(ui_mod.StudioUI)
        dummy._closed = False
        dummy._keepalive = []
        dummy.status = ""
        dummy.widget = lambda _name: None
        unreal_stub = types.SimpleNamespace(log=lambda *_a: None, log_error=lambda *_a: None)
        orig_unreal = sys.modules.get("unreal")
        sys.modules["unreal"] = unreal_stub
        try:
            dummy._connect(None, "on_clicked", lambda: None)
            dummy._fill_combo("missing_combo", ("A",), "A")
        finally:
            if orig_unreal is not None:
                sys.modules["unreal"] = orig_unreal
            else:
                sys.modules.pop("unreal", None)

    def test_cinematic_flyover_presets_locked_roll_rail_and_clearance(self):
        self.assertEqual(fly.FPS, 24)
        self.assertIn("Parallax lateral truck", fly.STYLES)
        self.assertEqual(fly.resolve_style("Establishing reveal"), "Sweep in")
        self.assertEqual(fly.resolve_style("Partial orbit"), "Orbit")
        self.assertEqual(set(fly.LENS_PRESETS), {"grounded_wide_establishing", "low_hero_reveal", "cinematic_aerial_standard", "compressed_telephoto_vista"})
        self.assertGreater(fly.cinematic_speed_cm_s(3000.0, 24.0), fly.cinematic_speed_cm_s(3000.0, 85.0))

        keys = fly.flyover(TestFlyover.land, "Parallax lateral truck", 10.0, reach=90000.0, tile=7000.0, water_z=-500.0)
        self.assertEqual((keys[0][0], keys[-1][0]), (0.0, 10.0))
        self.assertTrue(all(r[0] == 0.0 for _, _, r in keys))
        rig = fly.build_rail_rig_data(keys)
        self.assertEqual(len(rig["rail_points_cm"]), len(keys))
        self.assertEqual(len(rig["look_at_points_cm"]), len(keys))
        clr = fly.validate_flight_clearance(keys, TestFlyover.land, water_z=-500.0, reach=90000.0)
        self.assertTrue(clr["ok"])
        self.assertEqual(clr["collisions"], 0)

    def test_pve_voxel_tree_planner_voxel_priority_and_lod_cvars(self):
        pkg_name = "aib_test_pkg"
        if pkg_name not in sys.modules:
            pkg_stub = types.ModuleType(pkg_name)
            pkg_stub.__path__ = [str(PKG)]
            sys.modules[pkg_name] = pkg_stub
            for sub in ("core", "export"):
                sub_mod = types.ModuleType(f"{pkg_name}.{sub}")
                sub_mod.__path__ = [str(PKG / sub)]
                sys.modules[f"{pkg_name}.{sub}"] = sub_mod
        pve = importlib.import_module(f"{pkg_name}.export.ue5_pve_trees")
        surr = load("ue5_surroundings")

        self.assertTrue(pve.is_pve_tree_asset("/Game/Megaplant_Library/Tree_European_Aspen/Tree_European_Aspen_01/PVE_European_Aspen_01"))
        self.assertFalse(pve.is_pve_tree_asset("/Game/Megaplant_Library/Tree_European_Aspen/Tree_European_Aspen_01/PVE_Preset_European_Aspen_01"))
        self.assertFalse(pve.is_pve_tree_asset("/Game/Megaplant_Library/Plant_Bracken_Fern/Plant_Bracken_Fern_01/PVE_Bracken_Fern_01"))
        self.assertEqual(
            pve.baked_tree_mesh_name("/Game/Megaplant_Library/Tree_European_Aspen/Tree_European_Aspen_01/PVE_European_Aspen_01"),
            "SM_European_Aspen_01",
        )
        self.assertEqual(
            pve.baked_tree_mesh_name("/ProceduralVegetationEditor/SampleAssets/StarterContent/ConiferTree_01/PVE_Sample_Conifer_Tree_01"),
            "SM_Conifer_Tree_01",
        )
        cfg = pve.pve_export_config("SM_Norway_Spruce_01")
        self.assertTrue(cfg["create_nanite_foliage"])
        self.assertEqual(cfg["nanite_shape_preservation"], "VOXELIZE")
        self.assertEqual(cfg["export_mesh_type"], "STATIC_MESH")

        plan = pve.plan_pve_tree_bakes(
            [
                "/ProceduralVegetationEditor/SampleAssets/StarterContent/DeciduousTree_01/PVE_Sample_Deciduous_Tree_01",
                "/Game/Megaplant_Library/Tree_European_Aspen/Tree_European_Aspen_01/PVE_European_Aspen_01",
                "/Game/Megaplant_Library/Tree_Norway_Maple/Tree_Norway_Maple_Forest_01/PVE_Norway_Maple_Forest_01",
            ],
            ["/Game/AIBiome/BakedTrees/SM_European_Aspen_01_A"],
            wants_conifer=False,
        )
        names = [item["mesh_name"] for item in plan]
        self.assertNotIn("SM_European_Aspen_01", names)  # already baked as _A variant
        self.assertEqual(names[0], "SM_Norway_Maple_Forest_01")  # Megaplants sorted before engine sample

        sup = pve.describe_export_support(types.SimpleNamespace(
            nanite_supported=True, nanite_foliage_supported=True, nanite_voxels_supported=False
        ))
        self.assertIn("Nanite Voxels", sup["warning"])

        cands = [
            ("/Game/PN_interactiveSpruceForest/Spruce_01", 1900.0, 900.0, 18000),
            ("/Game/PN_interactiveSpruceForest/Spruce_02", 1800.0, 850.0, 17000),
            ("/Game/AIBiome/BakedTrees/SM_Conifer_Tree_01", 1850.0, 800.0, 220000),
            ("/Game/AIBiome/BakedTrees/SM_Norway_Spruce_01", 1950.0, 880.0, 240000),
        ]
        picked = surr.pick_trees(
            cands,
            nanite_flags={c[0]: True for c in cands},
            voxel_flags={c[0]: "/BakedTrees/" in c[0] for c in cands},
            limit=4,
        )
        self.assertEqual(set(picked), {
            "/Game/AIBiome/BakedTrees/SM_Conifer_Tree_01",
            "/Game/AIBiome/BakedTrees/SM_Norway_Spruce_01",
        })

        cvars = fly.render_cvar_map()
        self.assertLessEqual(cvars["r.StaticMeshLODDistanceScale"], 0.2)
        self.assertGreaterEqual(cvars["foliage.LODDistanceScale"], 8.0)


if __name__ == "__main__":
    unittest.main()
