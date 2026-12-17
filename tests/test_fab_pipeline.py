"""Unit tests for Fab MCP asset gap checker, download/resume pipeline, and sellerId resolution."""

from __future__ import annotations

import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parent.parent


def _bootstrap_package() -> None:
    if "ai_biome_composer" not in sys.modules:
        pkg = types.ModuleType("ai_biome_composer")
        pkg.__path__ = [str(ROOT / "ai_biome_composer")]
        sys.modules["ai_biome_composer"] = pkg


_bootstrap_package()

from ai_biome_composer.export import ue5_asset_catalog as catalog_mod  # noqa: E402
from ai_biome_composer.export import ue5_fab_pipeline as fab_mod  # noqa: E402


class TestFabPipeline(unittest.TestCase):
    def test_search_fab_sellers_and_extract_seller_id(self):
        req = fab_mod.build_search_sellers_request()
        self.assertEqual(req["tool"], "SearchFabSellers")
        self.assertEqual(req["arguments"]["sellerName"], "Quixel Megascans")

        wrapped = json.dumps({
            "returnValue": json.dumps({
                "results": [
                    {"sellerName": "Some Other Studio", "sellerId": "seller_other"},
                    {"sellerName": "Quixel Megascans", "sellerId": "seller_quixel_123"},
                ]
            })
        })
        parsed = fab_mod.parse_tool_json(wrapped)
        self.assertEqual(fab_mod.extract_seller_id(parsed), "seller_quixel_123")

    def test_megascans_first_and_third_party_fallback_requests(self):
        p1 = fab_mod.build_megascans_search_request("mossy boulder", "seller_quixel_123", listing_types="3d-model")
        self.assertEqual(p1["tool"], "SearchFabListings")
        self.assertEqual(p1["arguments"]["sellers"], "seller_quixel_123")
        self.assertEqual(p1["arguments"]["sortBy"], "relevance")

        p2 = fab_mod.build_third_party_fallback_request("mossy boulder", "seller_quixel_123", min_rating=4)
        self.assertEqual(p2["tool"], "SearchFabListings")
        self.assertEqual(p2["arguments"]["excludedSellers"], "seller_quixel_123")
        self.assertEqual(p2["arguments"]["minAverageRating"], 4)
        self.assertEqual(p2["arguments"]["assetFormats"], "unreal-engine")
        self.assertEqual(p2["arguments"]["sortBy"], "rating")

    def test_rank_slot_candidates_prefers_owned_then_megascans_then_rating(self):
        candidates = [
            {"listingId": "a", "title": "Oak Rock", "seller": "Third Party", "rating": 4.9, "installOptions": [{"assetFormat": "unreal-engine"}]},
            {"listingId": "b", "title": "Granite Boulder", "seller": "Quixel Megascans", "sellerId": "q1", "rating": 4.5, "installOptions": [{"assetFormat": "gltf"}]},
            {"listingId": "c", "title": "Owned Boulder", "seller": "Other", "owned": True, "rating": 4.1, "installOptions": [{"assetFormat": "unreal-engine"}]},
        ]
        ranked = fab_mod.rank_slot_candidates(candidates, "alpine_tundra", quixel_seller_id="q1")
        self.assertEqual([r["listingId"] for r in ranked], ["c", "b", "a"])

    def test_classify_listing_acquisition_auto_vs_paid_and_search_only(self):
        free_url = "https://example.invalid/listings/free1"
        paid_url = "https://example.invalid/listings/paid1"
        free_listing = {
            "listingId": "free1",
            "title": "Mossy Cliff",
            "seller": "Quixel Megascans",
            "fabUrl": free_url,
            "installOptions": [{"assetFormat": "unreal-engine", "distributionMethod": "asset_pack"}],
        }
        auto = fab_mod.classify_listing_acquisition(free_listing, {"free": True, "fabUrl": free_url})
        self.assertEqual(auto["action"], "auto_install")
        self.assertEqual(auto["fabUrl"], free_url)

        owned_res = fab_mod.classify_listing_acquisition({**free_listing, "owned": True}, {"licenses": [{"price": 49.99}]})
        self.assertEqual(owned_res["action"], "auto_install")
        self.assertEqual(owned_res["price_display"], "Owned (My Library)")

        paid = fab_mod.classify_listing_acquisition(
            free_listing,
            {"licenses": [{"price": 29.99}], "fabUrl": paid_url},
        )
        self.assertEqual(paid["action"], "manual_pause")
        self.assertEqual(paid["price_display"], "$29.99")
        self.assertEqual(paid["fabUrl"], paid_url)

        search_only = fab_mod.classify_listing_acquisition(free_listing, {"free": True}, search_only=True)
        self.assertEqual(search_only["action"], "manual_pause")
        self.assertEqual(search_only["reason"], "Search-only mode")

    def test_install_request_prefers_ue_format_and_passes_file_id(self):
        listing = {
            "listingId": "uid_42",
            "title": "Nordic Pine Pack",
            "installOptions": [
                {"assetFormat": "fbx", "distributionMethod": "asset_pack"},
                {"assetFormat": "unreal-engine", "engineVersion": "5.9", "distributionMethod": "asset_pack"},
            ],
        }
        req = fab_mod.build_install_request(listing, file_id="file_high_01")
        self.assertIsNotNone(req)
        self.assertEqual(req["tool"], "InstallFabListing")
        self.assertEqual(req["arguments"]["assetFormat"], "unreal-engine")
        self.assertEqual(req["arguments"]["engineVersion"], "5.9")
        self.assertEqual(req["arguments"]["fileId"], "file_high_01")

    def test_install_statuses_handed_in_progress_and_choose_file(self):
        ctrl_path = ROOT / "ai_biome_composer" / "export" / "ue5_studio_controller.py"
        text = ctrl_path.read_text(encoding="utf-8")
        for status_token in ("handed-to-editor", "already-in-progress", "choose-file"):
            self.assertIn(status_token, text)

    def test_pending_build_state_persistence_and_reindex_and_resume(self):
        with tempfile.TemporaryDirectory() as td:
            saved = Path(td)
            spec = {"biome_id": "alpine_tundra", "season": "winter", "atmosphere": {"water_type": "NONE"}}
            pending_url = "https://example.invalid/listings/alpine-pine"
            pending = fab_mod.build_pending_state(
                slug="alpine_test",
                biome_spec=spec,
                resolved_slots=["rocks_cliffs"],
                pending_slots=[{
                    "slot": "trees",
                    "label": "Megaplants / Trees",
                    "candidates": [{
                        "title": "Paid Alpine Pine",
                        "seller": "Tree Studio",
                        "price_display": "$19.99",
                        "fabUrl": pending_url,
                    }],
                }],
            )
            p = fab_mod.save_pending_build_state(saved, pending)
            self.assertTrue(p.is_file())
            md = fab_mod.format_pending_pause_markdown(pending)
            self.assertIn(f"[Paid Alpine Pine]({pending_url})", md)

            unreal = MagicMock()
            unreal.Paths.project_saved_dir.return_value = str(saved)
            unreal.Paths.convert_relative_path_to_full.side_effect = lambda x: x
            unreal.AssetRegistryHelpers.get_asset_registry.return_value.get_assets_by_path.return_value = []

            res_missing = fab_mod.reindex_and_evaluate_pending(unreal)
            self.assertEqual(res_missing["status"], "still_missing")
            self.assertFalse(res_missing["all_satisfied"])
            self.assertTrue(p.is_file())

            cat = catalog_mod.load_catalog(saved)
            bom = fab_mod.required_bom_slots(spec)
            for req in bom:
                catalog_mod.upsert_catalog_entry(
                    cat,
                    asset_path=f"/Game/Megascans/Test_{req['slot']}_01",
                    slot=req["slot"],
                    source="megascans",
                )
            catalog_mod.save_catalog(saved, cat)

            res_ready = fab_mod.reindex_and_evaluate_pending(unreal)
            self.assertEqual(res_ready["status"], "ready_to_resume")
            self.assertTrue(res_ready["all_satisfied"])
            self.assertFalse(p.exists())


if __name__ == "__main__":
    unittest.main()
