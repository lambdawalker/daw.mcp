"""An AI session can recommend a local plugin but cannot grant itself access."""

import base64
import json
import os
import secrets
import tempfile
import unittest
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from daw.api import server
from daw.config.files import read_config
from daw.plugins.whitelist import Whitelist
from tests.fixtures import melody, smf


class RecommendationTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.host_path = self.folder / "config.yaml"
        self.config = self.folder / "instruments.yaml"
        self.config.write_text(
            "instruments: {keys: {vst3: Pianoteq 8.vst3}}\n"
            "disabled_instruments:\n"
            "  hidden_alias: {vst3: SWAM Cello 3.vst3, state: confidential.vststate}\n"
            "  missing: {vst3: Vital.vst3}\n"
        )
        for name in ("Pianoteq 8", "SWAM Cello 3", "EZdrummer 3", "Raum", "Unnamed"):
            (self.folder / f"{name}.vst3").touch()
        self.library = Whitelist(self.config)
        self.enterContext(patch.object(server.app.state, "library", self.library, create=True))
        self.enterContext(
            patch("daw.plugins.whitelist.standard_folders", return_value=[self.folder])
        )
        self.discovery = self.enterContext(
            patch("daw.plugins.catalog.standard_folders", return_value=[self.folder])
        )
        self.enterContext(patch.object(server, "CONFIG_FILE", self.host_path))
        self.enterContext(patch.object(server, "read_config", lambda: read_config(self.host_path)))
        self.loader = self.enterContext(patch("daw.render.pool.RenderWorker"))
        self.check = self.enterContext(
            patch("daw.plugins.whitelist.check_instrument", return_value={})
        )
        owner = secrets.token_urlsafe(32)
        self.enterContext(patch.dict(os.environ, DAW_API_TOKEN=owner))
        self.client = self.enterContext(TestClient(server.app))
        link = self.client.post("/ai/invite", headers={"Authorization": "Bearer " + owner}).json()[
            "link"
        ]
        token = link.split("#token=")[1]
        session = self.client.post("/session", headers={"Authorization": "Bearer " + token})
        self.client.headers["Authorization"] = "Bearer " + session.json()["access_token"]

    def page(self, **params):
        response = self.client.get("/catalog", params=params)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        for private in (
            self.folder.name,
            "hidden_alias",
            "confidential",
            ".vst3",
            '"path"',
            '"id"',
        ):
            self.assertNotIn(private, response.text)
        return response.json()

    def test_find_disabled_sound_without_granting_access(self):
        original = self.config.read_bytes()
        self.discovery.assert_not_called()
        suggestion = self.page(status="disabled", kind="instrument", q="WARM strings")
        self.assertEqual(suggestion["total"], 1)
        (cello,) = suggestion["plugins"]
        self.assertEqual(cello["name"], "SWAM Cello 3")
        self.assertEqual(cello["kind_source"], "catalog")
        self.assertEqual(cello["developer"], "Audio Modeling")
        self.assertTrue(cello["present"])
        self.assertFalse(cello["enabled"])
        self.assertIsNone(cello["alias"])
        self.assertIn("solo cello", cello["description"])
        self.assertEqual(self.page(kind="effect")["plugins"][0]["name"], "Raum")
        self.assertEqual(self.page(status="missing")["plugins"][0]["name"], "Vital")
        self.assertEqual(self.page(status="enabled")["plugins"][0]["alias"], "keys")
        self.discovery.assert_called_once()
        self.assertFalse(self.library.entries)
        self.assertEqual(list(self.client.get("/instruments").json()), ["keys"])
        result = self.client.post("/instruments/load", json={"aliases": ["hidden_alias"]})
        self.assertEqual(result.status_code, 422)
        body = {
            "instrument_id": "hidden_alias",
            "midi_base64": base64.b64encode(smf(melody())).decode(),
        }
        self.assertEqual(self.client.post("/render", json=body).status_code, 422)
        for url in ("/api/whitelist", "/api/scan", "/api/editor"):
            self.assertEqual(self.client.post(url, json={}).status_code, 404)
        self.assertEqual(self.config.read_bytes(), original)
        self.loader.assert_not_called()
        self.check.assert_not_called()

    def test_live_approval_and_revocation_in_one_session(self):
        scan = self.library.scan(False)
        kit = next(row for row in scan["plugins"] if row["name"] == "EZdrummer 3")
        query = {"kind": "instrument", "q": "drum"}
        self.assertEqual(self.page(**query)["plugins"][0]["status"], "disabled")
        self.assertEqual(self.library.progress()["revision"], scan["revision"])
        self.check.return_value = {"kind": "instrument", "vendor": "Checked vendor"}
        result = self.library.change(kit["id"], True, "acoustic_kit")
        enabled = self.page(**query)["plugins"][0]
        self.assertEqual(enabled["status"], "enabled")
        self.assertEqual(enabled["developer"], "Checked vendor")
        self.assertEqual(enabled["alias"], "acoustic_kit")
        self.assertIn("acoustic_kit", self.client.get("/health").json()["available_instruments"])
        key = next(row["id"] for row in result["plugins"] if row["alias"] == "acoustic_kit")
        self.library.change(key, False, "acoustic_kit")
        self.assertEqual(self.page(**query)["plugins"][0]["status"], "disabled")
        self.assertNotIn("acoustic_kit", self.client.get("/instruments").json())
        self.discovery.assert_not_called()
        self.loader.assert_not_called()

    def test_full_scan_and_editor_evidence_override_hints(self):
        bundle = self.folder / "Bundle.vst3" / "Contents"
        bundle.mkdir(parents=True)
        cls = {
            "Category": "Audio Module Class",
            "Name": "SWAM Violin 3",
            "Vendor": "Real FX",
            "Sub Categories": ["Fx|Filter|Stereo"],
        }
        (bundle / "moduleinfo.json").write_text(json.dumps({"Classes": [cls]}))
        with patch("daw.plugins.whitelist.fixed_drives", return_value=[self.folder]):
            self.library.scan(True)
        pages = self.page(kind="effect", q="violin")
        self.assertEqual(pages["scope"], "all_drives")
        (effect,) = pages["plugins"]
        self.assertEqual(effect["kind_source"], "vst3")
        self.assertEqual(effect["categories"], ["Filter", "Stereo"])
        self.assertFalse(effect["description"])
        unknown = next(stamp for p, stamp in self.library.entries.values() if p.name == "Unnamed")
        self.library._editors[unknown] = SimpleNamespace(
            state={
                "metadata": {
                    "kind": "instrument",
                    "vendor": r"C:\Private\Vendor",
                    "categories": ["Keys"],
                    "description": "Vintage organ",
                    "name": "Native name",
                }
            }
        )
        (item,) = self.page(kind="instrument", q="organ")["plugins"]
        self.assertEqual(item["kind_source"], "native")
        self.assertFalse(item["developer"])
        self.library._editors[unknown].state["member"] = "Different member"
        self.assertEqual(self.page(q="organ")["total"], 0)
        self.discovery.assert_not_called()

    def test_failed_checks_and_rescans_update_suggestions(self):
        self.assertEqual(self.page(q="drum")["total"], 1)
        scan = self.library.scan(False)
        kit = next(row for row in scan["plugins"] if row["name"] == "EZdrummer 3")
        self.check.side_effect = HTTPException(422, "Private check failure")
        with self.assertRaises(HTTPException):
            self.library.change(kit["id"], True, "kit")
        self.assertEqual(self.page(status="disabled", q="drum")["total"], 0)
        self.assertEqual(self.page(status="failed")["plugins"][0]["name"], "EZdrummer 3")
        (self.folder / "EZdrummer 3.vst3").unlink()
        self.library.scan(False)
        self.assertEqual(self.page(q="drum")["total"], 0)

    def test_pending_instrument_is_not_suggested_during_a_background_check(self):
        scan = self.library.scan(False)
        kit = next(row for row in scan["plugins"] if row["name"] == "EZdrummer 3")
        started, release = Event(), Event()

        def check(*_):
            started.set()
            release.wait(5)
            raise HTTPException(422, "Private failure reason")

        self.check.side_effect = check
        try:
            self.library.enable_many([(kit["id"], "kit")], background=True)
            self.assertTrue(started.wait(3))
            self.assertEqual(self.page(status="disabled", q="drum")["total"], 0)
            self.assertEqual(self.page(status="checking")["plugins"][0]["name"], "EZdrummer 3")
            self.assertEqual(self.client.get("/health").json()["available_instruments"], ["keys"])
        finally:
            release.set()
            self.library._pool.shutdown()
        self.assertEqual(self.page(status="failed")["total"], 1)

    def test_pagination_and_filters(self):
        first = self.page(kind="instrument", status="disabled", limit=1)
        self.assertEqual((first["total"], first["next_offset"]), (2, 1))
        last = self.page(kind="instrument", status="disabled", limit=1, offset=1)
        self.assertIsNone(last["next_offset"])
        self.assertNotEqual(first["plugins"], last["plugins"])
        for params in ({"limit": 101}, {"offset": -1}, {"q": "x" * 121}, {"kind": "all"}):
            self.assertEqual(self.client.get("/catalog", params=params).status_code, 422)
