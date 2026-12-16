"""Host discovery, local access controls, YAML editing and real native reloads."""

import base64
import json
import os
import secrets
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
from threading import Event
from unittest.mock import patch
from urllib.parse import urlsplit

from fastapi import HTTPException
from fastapi.testclient import TestClient

from daw.api import server
from daw.api.admin import create_admin
from daw.config.files import read_config
from daw.config.parallel import available_cores
from daw.config.store import SettingsStore
from daw.plugins.inventory import discover, standard_folders
from daw.plugins.whitelist import Whitelist
from tests.fixtures import melody, smf

ORIGIN = "http://127.0.0.1:8766"


class DashboardTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.host_path = self.folder / "config.yaml"
        self.cfg = self.folder / "instruments.yaml"
        self.store = SettingsStore(self.host_path)
        self.library = Whitelist(self.cfg, host_settings=self.store.read)
        self.roots = self.enterContext(
            patch("daw.plugins.whitelist.standard_folders", return_value=[self.folder])
        )
        self.probe = self.enterContext(patch("daw.plugins.whitelist.check_instrument"))
        self.token = secrets.token_urlsafe(32)
        self.app = create_admin(self.token, 8766, self.library, settings=self.store)
        self.client = self.enterContext(
            TestClient(
                self.app,
                base_url=ORIGIN,
                client=("127.0.0.1", 49620),
                headers={"authorization": "Bearer " + self.token, "origin": ORIGIN},
            )
        )
        self.module = self.folder / "Synth.VST3"
        self.module.write_bytes(b"module")

    def scan(self):
        response = self.client.post("/api/scan", json={})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["plugins"]

    def edit(self, row, alias, allow=True, expected=200):
        response = self.client.post(
            "/api/whitelist", json={"id": row["id"], "alias": alias, "allow": allow}
        )
        self.assertEqual(response.status_code, expected, response.text)
        if expected == 200:
            return next(p for p in response.json()["plugins"] if p["alias"] == alias)

    def enable(self, items, expected=200, **options):
        response = self.client.post("/api/whitelist/enable", json={"items": items, **options})
        self.assertEqual(response.status_code, expected, response.text)
        return response.json()

    def test_parallel_load_limit_is_persisted_without_loading_or_dropping_aliases(self):
        url = "/api/server/parallel"
        self.cfg.write_text("# Example\ninstruments: {piano: {vst3: Synth.VST3}}\n")
        self.scan()
        for limit in (9, 0, True, 1.1, "3"):
            self.assertEqual(self.client.post(url, json={"parallel_loads": limit}).status_code, 422)
        for limit in (3, 1, None):
            response = self.client.post(url, json={"parallel_loads": limit})
            self.assertEqual(response.status_code, 200, response.text)
            config = read_config(self.host_path)
            self.assertEqual(config.parallel_loads, limit)
            self.assertEqual(list(config.instruments), ["piano"])
            self.assertIn("# Example", self.cfg.read_text())
        self.probe.assert_not_called()

    def test_parallel_check_limits(self):
        for cores, automatic in [(1, 1), (2, 1), (8, 5), (12, 7), (16, 10), (128, 64)]:
            with (
                self.subTest(cores=cores),
                patch("daw.config.parallel.available_cores", return_value=cores),
            ):
                scan = self.client.post("/api/scan", json={}).json()
                self.assertEqual(
                    scan["check_limits"], {"cores": cores, "auto": automatic, "max_manual": 8}
                )
        items = [{"id": scan["plugins"][0]["id"], "alias": "synth"}]
        for invalid in (0, -1, 9, 1.5, True, "2", [], {}):
            with self.subTest(invalid=invalid):
                self.enable(items, 422, parallel_checks=invalid)
        self.probe.assert_not_called()
        self.assertFalse(self.cfg.exists())
        self.assertEqual(self.enable(items, parallel_checks=8)["enabled"], ["synth"])

    def test_cores_respect_process_affinity_and_fallback(self):
        with patch("os.sched_getaffinity", create=True, return_value={1, 3, 4}):
            self.assertEqual(available_cores(), 3)
        with patch("os.sched_getaffinity", create=True, side_effect=OSError):
            with patch("os.cpu_count", return_value=6):
                self.assertEqual(available_cores(), 6)
            with patch("os.cpu_count", return_value=None):
                self.assertEqual(available_cores(), 1)

    def wait_for_progress(self, completed, running, total, failed=0):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            progress = self.client.get("/api/whitelist/progress").json()["work"]
            if progress["total"] == total and progress["completed"] == completed:
                break
            time.sleep(0.01)
        self.assertEqual(
            {k: progress[k] for k in ("total", "completed", "active", "failed")},
            {"total": total, "completed": completed, "active": running, "failed": failed},
        )

    def test_parallel_checks_refill_and_save_in_selection_order(self):
        aliases = ["bass", "keys", "synth", "violin"]
        for alias in ("Bass", "Keys", "Violin"):
            (self.folder / f"{alias}.vst3").touch()
        items = [{"id": p["id"], "alias": p["name"].lower()} for p in self.scan()]
        started = {alias: Event() for alias in aliases}
        release = {alias: Event() for alias in aliases}

        def check(settings, alias):
            started[alias].set()
            self.assertTrue(release[alias].wait(10))
            self.assertEqual(list(settings.instruments), aliases)
            if alias == "keys":
                raise HTTPException(422, "Cannot load keys")

        self.probe.side_effect = check
        with (
            ThreadPoolExecutor(max_workers=1) as pool,
            patch.object(self.library, "_save", wraps=self.library._save) as save,
        ):
            pending = pool.submit(self.enable, items, parallel_checks=2)
            try:
                for i, alias in enumerate(aliases[1:]):
                    self.assertTrue(started[alias].wait(5))
                    self.assertTrue(started["bass"].wait(5))
                    self.wait_for_progress(i, ["bass", alias], 4, failed=min(i, 1))
                    self.assertEqual(self.probe.call_count, i + 2)
                    save.assert_not_called()
                    release[alias].set()
                self.wait_for_progress(3, ["bass"], 4, failed=1)
                self.assertFalse(self.cfg.exists())
            finally:
                for event in release.values():
                    event.set()
            result = pending.result()
            save.assert_called_once()
        self.assertEqual(result["enabled"], ["bass", "synth", "violin"])
        self.assertEqual(result["failed"], {"keys": "Cannot load keys"})
        self.assertEqual(list(read_config(self.host_path).instruments), result["enabled"])
        self.assertFalse(any(row["pending"] for row in self.library.progress()["work"]["items"]))

    def test_automatic_limit_controls_real_overlap(self):
        for name in ("Keys", "Bass", "Violin"):
            (self.folder / f"{name}.vst3").touch()
        items = [{"id": p["id"], "alias": p["name"].lower()} for p in self.scan()]
        finish = Event()
        self.probe.side_effect = lambda *_: finish.wait(10)
        with (
            patch("daw.config.parallel.available_cores", return_value=5),
            ThreadPoolExecutor() as pool,
        ):
            pending = pool.submit(self.enable, items)
            try:
                self.wait_for_progress(0, ["bass", "keys", "synth"], 4)
                self.assertEqual(self.client.post("/api/scan", json={}).status_code, 200)
            finally:
                finish.set()
            self.assertEqual(len(pending.result()["enabled"]), 4)

    def test_bulk_enables_and_restores_with_one_write(self):
        (self.folder / "Piano.vst3").touch()
        self.cfg.write_text(
            """# host notes
instruments: {}
disabled_instruments:
  keys:
    vst3: Piano.vst3
    state: patches/keys.vststate
    fx: [{type: reverb, wet_level: 0.3}]
""",
            encoding="utf-8",
        )
        saved = read_config(self.host_path).disabled_instruments["keys"]
        piano, synth = self.scan()
        self.edit(piano, "renamed", expected=409)
        items = [{"id": piano["id"], "alias": "keys"}, {"id": synth["id"], "alias": "synth"}]
        with patch.object(self.library, "_save", wraps=self.library._save) as save:
            result = self.enable(items, parallel_checks=1)
        save.assert_called_once()
        self.assertEqual([call.args[1] for call in self.probe.call_args_list], ["keys", "synth"])
        self.wait_for_progress(2, [], 2)
        self.assertEqual(result["enabled"], ["keys", "synth"])
        self.assertEqual(result["failed"], {})
        self.assertEqual(result["slots_remaining"], 62)
        config = read_config(self.host_path)
        self.assertEqual(config.instruments["keys"], saved)
        self.assertIn("# host notes", self.cfg.read_text(encoding="utf-8"))
        self.assertEqual(config.disabled_instruments, {})
        self.enable(items, 409)  # Scan IDs expire after a change.

    def test_progress_and_scan_remain_available_but_same_instrument_is_locked(self):
        (row,) = self.scan()
        started, finish = Event(), Event()

        def wait_for_client(*_):
            started.set()
            finish.wait(10)

        self.probe.side_effect = wait_for_client
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.enable, [{"id": row["id"], "alias": "synth"}])
            try:
                self.assertTrue(started.wait(5))
                self.wait_for_progress(0, ["synth"], 1)
                self.assertEqual(self.client.post("/api/scan", json={}).status_code, 200)
                self.edit(row, "other", expected=409)
                self.assertFalse(self.cfg.exists())
            finally:
                finish.set()
            self.assertEqual(pending.result()["enabled"], ["synth"])

    def test_background_reservations_rescan_and_concurrent_commits(self):
        self.cfg.write_text("instruments: {old: {vst3: Old.vst3}}\n", encoding="utf-8")
        (self.folder / "Keys.vst3").touch()
        keys, old, synth = self.scan()
        finish = Event()

        def check(_, alias):
            if alias == "keys":
                self.assertTrue(finish.wait(10))

        self.probe.side_effect = check
        first = [{"id": keys["id"], "alias": "keys"}]
        result = self.enable(first, parallel_checks=2, background=True)
        try:
            self.assertEqual(result["slots_remaining"], 62)
            progress = self.client.get(
                "/api/whitelist/progress", headers={"X-Catalog-Revision": str(result["revision"])}
            ).json()
            self.assertNotIn("plugins", progress)
            self.assertEqual(progress["work"]["active"], ["keys"])
            self.assertEqual(self.scan()[0]["id"], keys["id"])
            self.enable(first, 409, background=True)
            self.edit(keys, "renamed", expected=409)
            self.edit(synth, "keys", expected=409)
            self.edit(old, "old", False)
            self.edit(synth, "synth")
            self.wait_for_progress(1, ["keys"], 2)
            self.assertEqual(list(read_config(self.host_path).instruments), ["synth"])
        finally:
            finish.set()
        self.wait_for_progress(2, [], 2)
        saved = read_config(self.host_path)
        self.assertEqual(list(saved.instruments), ["synth", "keys"])
        self.assertIn("old", saved.disabled_instruments)
        self.assertEqual(self.probe.call_count, 2)

    def test_live_limit_is_shared_and_lowering_it_does_not_interrupt_running_checks(self):
        for name in ("Bass", "Keys", "Piano"):
            (self.folder / f"{name}.vst3").touch()
        items = [{"id": p["id"], "alias": p["name"].lower()} for p in self.scan()]
        release = {i["alias"]: Event() for i in items}
        self.probe.side_effect = lambda _, alias: release[alias].wait(10)
        route = "/api/whitelist/parallel"
        for payload in (
            {},
            {"parallel_checks": 0},
            {"parallel_checks": 9},
            {"parallel_checks": True},
        ):
            self.assertEqual(self.client.post(route, json=payload).status_code, 422)
        try:
            self.enable(items[:2], parallel_checks=1, background=True)
            self.enable(items[2:], background=True)
            self.wait_for_progress(0, ["bass"], 4)
            self.assertEqual(self.client.post(route, json={"parallel_checks": 2}).status_code, 200)
            self.wait_for_progress(0, ["bass", "keys"], 4)
            self.assertEqual(self.client.post(route, json={"parallel_checks": 1}).status_code, 200)
            release["keys"].set()
            self.wait_for_progress(1, ["bass"], 4)
            release["bass"].set()
            self.wait_for_progress(2, ["piano"], 4)
            with patch("daw.config.parallel.available_cores", return_value=4):
                self.client.post(route, json={"parallel_checks": None})
            self.wait_for_progress(2, ["piano", "synth"], 4)
        finally:
            for event in release.values():
                event.set()
        self.wait_for_progress(4, [], 4)
        self.assertEqual(
            list(read_config(self.host_path).instruments), ["bass", "keys", "piano", "synth"]
        )

    def test_external_change_cancels_pending_approval_without_overwriting_config(self):
        (self.folder / "Keys.vst3").touch()
        items = [{"id": p["id"], "alias": p["name"].lower()} for p in self.scan()]
        started, finish = Event(), Event()

        def check(*_):
            started.set()
            self.assertTrue(finish.wait(10))

        self.probe.side_effect = check
        self.enable(items, parallel_checks=1, background=True)
        try:
            self.assertTrue(started.wait(5))
            self.cfg.write_bytes(b"instruments: {}\n# external change\n")
            self.assertEqual(self.client.post("/api/scan", json={}).status_code, 409)
        finally:
            finish.set()
        self.wait_for_progress(2, [], 2, failed=2)
        self.probe.assert_called_once()
        self.assertIn(b"# external change", self.cfg.read_bytes())
        self.assertIn("Rescan", self.library.progress()["work"]["items"][0]["error"])
        self.scan()

    def test_bulk_checks_every_selection_before_loading(self):
        (self.folder / "Piano.vst3").touch()
        self.cfg.write_text("instruments: {taken: {vst3: Missing.vst3}}\n", encoding="utf-8")
        original = self.cfg.read_bytes()
        rows = {p["name"]: p["id"] for p in self.scan()}
        one = {"id": rows["Synth"], "alias": "keys"}
        two = {"id": rows["Piano"], "alias": "piano"}
        for extra, status in [
            ({"id": "x" * 24}, 409),
            ({"id": one["id"]}, 422),
            ({"id": rows["Missing"], "alias": "taken"}, 409),
            ({"alias": "keys"}, 409),
            ({"alias": "taken"}, 409),
            ({"alias": "../outside"}, 422),
            ({"path": str(self.module)}, 422),
            ({"allow": False}, 422),
        ]:
            with self.subTest(extra=extra):
                self.enable([one, {**two, **extra}], status)
        self.enable([], 422)
        self.enable([one] * 65, 422)
        self.enable([{**one, "alias": "z" * 8200}], 413)
        self.assertEqual(
            self.client.post(
                "/api/whitelist/enable",
                json={"items": [one]},
                headers={"authorization": "Bearer invalid"},
            ).status_code,
            401,
        )
        self.assertEqual(
            self.client.get(
                "/api/whitelist/progress", headers={"authorization": "Bearer invalid"}
            ).status_code,
            401,
        )
        self.assertEqual(self.cfg.read_bytes(), original)
        self.probe.assert_not_called()

    def test_bulk_capacity_and_maximum_alias_lengths(self):
        for i in range(64):
            (self.folder / f"Keys{i}.vst3").touch()
        rows = self.scan()
        items = [{"id": row["id"], "alias": f"p{i:047d}"} for i, row in enumerate(rows[:64])]
        self.assertEqual(self.enable(items)["slots_remaining"], 0)
        self.assertEqual(len(read_config(self.host_path).instruments), 64)
        free = next(p for p in self.scan() if not p["allowed"])
        self.enable([{"id": free["id"], "alias": "extra"}], 409)
        self.assertEqual(self.probe.call_count, 64)

    def test_failed_probes_stay_disabled_and_do_not_block_others(self):
        (self.folder / "Piano.vst3").touch()
        self.cfg.write_text(
            "instruments: {}\ndisabled_instruments: {keys: {vst3: Piano.vst3, expose: []}}\n",
            encoding="utf-8",
        )
        original = self.cfg.read_bytes()

        def selections():
            return [{"id": p["id"], "alias": p["alias"] or "synth"} for p in self.scan()]

        failed = HTTPException(422, "Cannot load instrument")
        self.probe.side_effect = failed
        result = self.enable(selections())
        self.assertFalse(result["enabled"])
        self.assertEqual(len(result["failed"]), 2)
        self.assertEqual(self.cfg.read_bytes(), original)

        def fail_keys(_, alias):
            if alias == "keys":
                raise failed

        self.probe.side_effect = fail_keys
        result = self.enable(selections())
        self.assertEqual(result["enabled"], ["synth"])
        self.assertEqual(result["failed"], {"keys": "Cannot load instrument"})
        config = read_config(self.host_path)
        self.assertEqual(list(config.instruments), ["synth"])
        self.assertEqual(config.disabled_instruments["keys"].expose, [])

    def test_bulk_rechecks_files_before_each_probe_and_before_commit(self):
        piano = self.folder / "Piano.vst3"
        piano.touch()
        items = [{"id": p["id"], "alias": p["name"].lower()} for p in self.scan()]
        self.probe.side_effect = lambda *_: self.module.write_bytes(b"changed")
        self.enable(items, 409, parallel_checks=1)
        self.probe.assert_called_once()
        self.assertFalse(self.cfg.exists())
        self.assertFalse(any(row["pending"] for row in self.library.progress()["work"]["items"]))
        items = [{"id": p["id"], "alias": p["name"].lower()} for p in self.scan()]

        def change_first(_, alias):
            if alias == "synth":
                piano.write_bytes(b"changed")

        self.probe.side_effect = change_first
        self.enable(items, 409)
        self.assertFalse(self.cfg.exists())

    def test_loopback_secret_origin_and_fixed_assets(self):
        for page in (
            "/",
            "/admin.js",
            "/admin.css",
            "/plugin_catalog.js",
            "/plugin_catalog.json",
            "/plugin_filters.js",
        ):
            response = self.client.get(page)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn(self.token, response.text)
            self.assertIn("frame-ancestors 'none'", response.headers["content-security-policy"])
            self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(self.client.get("/config.yaml").status_code, 404)
        for headers, status in [
            ({"authorization": "Bearer " + secrets.token_urlsafe(32)}, 401),
            ({"host": "other.invalid:8766"}, 403),
            ({"origin": "http://127.0.0.1:8765"}, 403),
            ({"sec-fetch-site": "cross-site"}, 403),
        ]:
            self.assertEqual(
                self.client.post("/api/scan", json={}, headers=headers).status_code, status
            )
        self.assertEqual(self.client.post("/api/scan?token=x", json={}).status_code, 403)
        with TestClient(self.app, base_url=ORIGIN, client=("10.1.1.21", 1)) as remote:
            denied = remote.post(
                "/api/scan",
                json={},
                headers={"authorization": "Bearer " + self.token, "x-forwarded-for": "127.0.0.1"},
            )
            self.assertEqual(denied.status_code, 403)
        with TestClient(self.app, base_url=ORIGIN, client=("127.0.0.1", 1)) as local:
            self.assertEqual(local.post("/api/scan", json={}).status_code, 401)

    def test_only_server_selections_and_aliases(self):
        self.assertEqual(
            self.client.post("/api/scan", json={"root": str(self.folder)}).status_code, 422
        )
        self.assertEqual(self.client.post("/api/scan", json={"full": 1}).status_code, 422)
        self.assertEqual(self.client.post("/api/scan", content="{}").status_code, 415)
        self.assertEqual(self.client.post("/api/scan", json={"x": "X" * 4096}).status_code, 413)
        (row,) = self.scan()
        valid = {"allow": True, "alias": "synth", "id": row["id"]}
        for extra in (
            {"path": str(self.module)},
            {"vst3": "other.vst3"},
            {"alias": "../x"},
            {"id": str(self.module)},
            {"allow": "false"},
        ):
            self.assertEqual(
                self.client.post("/api/whitelist", json={**valid, **extra}).status_code, 422
            )
        self.edit({"id": "x" * 24}, "synth", expected=409)
        self.probe.assert_not_called()
        self.assertFalse(self.cfg.exists())

    def test_bundle_classes_and_deduplication_without_native_code(self):
        bundle = self.folder / "Vendor" / "Mix.vst3"
        resources = bundle / "Contents" / "Resources"
        resources.mkdir(parents=True)
        (resources / "Ignore.vst3").touch()
        (self.folder / "Legacy.dll").touch()
        (resources / "moduleinfo.json").write_text(
            """{
          "Classes": [
            {"Category": "Audio Module Class", "Name": "Keys", "Sub Categories": ["Instrument",], "Vendor": "Music", "Version": "1"},
            {"Category": "Audio Module Class", "Name": "Delay", "Sub Categories": ["Fx"]},
            {"Category": "Component Controller Class", "Name": "Hidden"},
          ],
        }""",
            encoding="utf-8",
        )
        self.roots.return_value = [self.folder, bundle.parent, self.folder / "missing"]
        rows = {r["name"]: r for r in self.scan()}
        self.assertEqual(set(rows), {"Synth", "Keys", "Delay"})
        self.assertEqual(rows["Keys"]["vendor"], "Music")
        self.assertEqual(rows["Synth"]["kind"], "unknown")
        self.edit(rows["Delay"], "delay", expected=422)
        self.enable(
            [
                {"id": rows["Keys"]["id"], "alias": "keys"},
                {"id": rows["Delay"]["id"], "alias": "delay"},
            ],
            422,
        )
        self.probe.assert_not_called()
        self.edit(rows["Keys"], "keys")
        self.assertEqual(read_config(self.host_path).instruments["keys"].plugin_name, "Keys")
        self.probe.assert_called_once()

    def test_json5_module_info_and_factory_defaults(self):
        bundle = self.folder / "Suite.vst3" / "Contents"
        bundle.mkdir(parents=True)
        (bundle / "moduleinfo.json").write_text(
            """{
              // The factory and module can supply defaults shared by the classes.
              'Factory Info': {Vendor: 'Studio'}, Version: '3.2',
              Classes: [
                {Category: 'Audio Module Class', Name: 'Lead', 'Sub Categories': 'Instrument|Synth'},
                {Category: 'Audio Module Class', Name: 'Echo', 'Sub Categories': ['Fx|Delay'],
                 Vendor: 'Delay Makers', Version: '1'},
                {Category: 'Audio Module Class', Name: 'Other', 'Sub Categories': ['NotInstrument']},
              ],
            }""",
            encoding="utf-8",
        )
        rows = {row["name"]: row for row in self.scan()}
        self.assertEqual(rows["Lead"]["kind"], "instrument")
        self.assertEqual(rows["Lead"]["categories"], ["Synth"])
        self.assertEqual(rows["Echo"]["categories"], ["Delay"])
        self.assertEqual(rows["Lead"]["vendor"], "Studio")
        self.assertEqual(rows["Lead"]["version"], "3.2")
        self.assertEqual(rows["Echo"]["kind"], "effect")
        self.assertEqual(rows["Echo"]["vendor"], "Delay Makers")
        self.assertEqual(rows["Echo"]["version"], "1")
        self.assertEqual(rows["Other"]["kind"], "unknown")
        self.probe.assert_not_called()

    def test_rescan_refreshes_changed_and_malformed_metadata(self):
        bundle = self.folder / "Sound.vst3" / "Contents" / "Resources"
        bundle.mkdir(parents=True)
        manifest = bundle / "moduleinfo.json"
        for tag, expected in [("Instrument", "instrument"), ("Fx", "effect"), (None, "unknown")]:
            text = "{Classes:[{Category:'Audio Module Class',Name:'Sound','Sub Categories':'TAG'}]}"
            manifest.write_text(text.replace("TAG", tag) if tag else "{", encoding="utf-8")
            row = next(p for p in self.scan() if p["name"] == "Sound")
            self.assertEqual(row["kind"], expected)
        self.probe.assert_not_called()

    def test_session_type_evidence_requires_a_successful_check_of_the_same_file(self):
        (row,) = self.scan()
        self.assertFalse(row["checked_instrument"])
        self.probe.side_effect = HTTPException(422, "Unavailable")
        self.edit(row, "synth", expected=422)
        self.assertFalse(self.scan()[0]["checked_instrument"])
        self.probe.side_effect = None
        active = self.edit(row, "synth")
        self.assertEqual(active["kind"], "unknown")
        self.assertTrue(active["checked_instrument"])
        self.assertTrue(self.scan()[0]["checked_instrument"])
        self.assertFalse(Whitelist(self.cfg).scan(False)["plugins"][0]["checked_instrument"])
        self.module.write_bytes(b"replacement")
        self.assertFalse(self.scan()[0]["checked_instrument"])
        self.assertEqual(self.probe.call_count, 2)

    def test_scan_scopes(self):
        with patch.dict(os.environ, DAW_VST3_DIRS=os.pathsep.join([str(self.folder), "relative"])):
            self.assertIn(self.folder, standard_folders())
            self.assertNotIn(Path("relative"), standard_folders())
        with patch("daw.plugins.whitelist.fixed_drives", return_value=[self.folder]):
            result = self.client.post("/api/scan", json={"full": True}).json()
            self.assertEqual(result["folders"], [str(self.folder)])
            self.assertEqual(len(result["plugins"]), 1)
            self.roots.assert_not_called()
        with patch("daw.plugins.whitelist.fixed_drives", return_value=[]):
            self.assertEqual(self.client.post("/api/scan", json={"full": True}).status_code, 400)

    def test_directory_links_are_skipped(self):
        elsewhere = self.folder / "elsewhere"
        elsewhere.mkdir()
        try:
            (elsewhere / "link").symlink_to(self.folder, target_is_directory=True)
        except OSError:
            self.skipTest("Host cannot create a symbolic link")
        self.assertEqual(discover([elsewhere]), (set(), 0))

    def test_yaml_keyword_is_a_valid_alias(self):
        (row,) = self.scan()
        active = self.edit(row, "off")
        self.assertIn("off", read_config(self.host_path).instruments)
        self.edit(active, "off", False)
        self.assertIn("off", read_config(self.host_path).disabled_instruments)

    def test_first_enable_revoke_last_and_restore(self):
        (row,) = self.scan()
        self.assertFalse(self.cfg.exists())
        active = self.edit(row, "keys")
        self.assertTrue(active["allowed"])
        self.edit(row, "keys", expected=409)
        self.edit(active, "different", False, expected=409)
        inactive = self.edit(active, "keys", False)
        self.assertFalse(inactive["allowed"])
        saved = read_config(self.host_path)
        self.assertFalse(saved.instruments)
        self.assertIn("keys", saved.disabled_instruments)
        self.assertEqual(self.module.read_bytes(), b"module")
        restored = self.edit(inactive, "keys")
        self.assertTrue(restored["allowed"])
        self.assertEqual(self.probe.call_count, 2)

    def test_retain_patch_defaults_comments_and_relative_paths(self):
        self.host_path.write_text("sample_rate: 48000\n")
        self.cfg.write_text(
            """# Keep this note
instruments:
  keys:
    vst3: 'Synth.VST3'
    state: 'patches/test.vststate'
    defaults: {decay: 0.5}
    expose: [decay]
    fx:
      - {type: reverb, wet_level: 0.25}
  gone:
    vst3: 'Missing.vst3'
""",
            encoding="utf-8",
        )
        before = read_config(self.host_path).model_dump()
        keys = next(p for p in self.scan() if p["alias"] == "keys")
        off = self.edit(keys, "keys", False)
        self.edit(off, "keys")
        self.assertEqual(before, read_config(self.host_path).model_dump())
        content = self.cfg.read_text(encoding="utf-8")
        self.assertIn("# Keep this note", content)
        self.assertIn("'patches/test.vststate'", content)
        gone = next(p for p in self.scan() if p["alias"] == "gone")
        self.assertFalse(gone["present"])
        removed = self.edit(gone, "gone", False)
        self.edit(removed, "gone", expected=409)
        self.assertNotIn("gone", read_config(self.host_path).instruments)

    def test_changes_during_scan_or_validation_do_not_overwrite_edits(self):
        (row,) = self.scan()
        self.module.write_bytes(b"new binary")
        self.edit(row, "keys", expected=409)
        (row,) = self.scan()
        self.cfg.write_bytes(b"instruments: {}\n# external edit\n")
        self.edit(row, "keys", expected=409)
        self.probe.assert_not_called()
        (row,) = self.scan()
        self.probe.side_effect = lambda *_: self.cfg.write_bytes(b"instruments: {}\n# changed\n")
        self.edit(row, "keys", expected=409)
        self.assertIn(b"# changed", self.cfg.read_bytes())
        self.cfg.write_bytes(b"instruments: {abc: null}\n")
        self.assertEqual(self.client.post("/api/scan", json={}).status_code, 409)

    def test_duplicate_alias_and_failed_native_check_are_safe(self):
        self.cfg.write_text("instruments: {keys: {vst3: Other.vst3}}\n", encoding="utf-8")
        original = self.cfg.read_bytes()
        row = next(p for p in self.scan() if not p["alias"])
        self.edit(row, "keys", expected=409)
        self.probe.assert_not_called()
        self.probe.side_effect = HTTPException(422, "Cannot load")
        self.edit(row, "new", expected=422)
        self.assertEqual(self.cfg.read_bytes(), original)


@unittest.skipUnless(os.environ.get("MDA_VST3"), "Set MDA_VST3 for native dashboard changes")
class NativeAccessTest(unittest.TestCase):
    def test_change_whitelist_while_running(self):
        vst = Path(os.environ["MDA_VST3"]).resolve(strict=True)
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        config = folder / "config.yaml"
        library = Whitelist(folder / "instruments.yaml")
        self.enterContext(patch.object(server.app.state, "library", library, create=True))
        self.enterContext(
            patch("daw.plugins.whitelist.standard_folders", return_value=[vst.parent])
        )
        token = secrets.token_urlsafe(32)
        self.enterContext(patch.dict(os.environ, DAW_API_TOKEN=token))
        self.enterContext(patch.object(server, "CONFIG_FILE", config))
        self.enterContext(
            patch.object(server, "read_config", side_effect=lambda: read_config(config))
        )
        agent = self.enterContext(
            TestClient(server.app, headers={"Authorization": f"Bearer {token}"})
        )
        self.assertEqual(agent.post("/api/scan", json={}).status_code, 404)
        self.assertEqual(agent.post("/api/editor", json={}).status_code, 404)
        self.assertEqual(agent.post("/api/whitelist/enable", json={}).status_code, 404)
        self.assertEqual(agent.get("/api/whitelist/progress").status_code, 404)
        self.assertEqual(agent.get("/instruments").json(), {})
        worker = server.app.state.worker
        piano = next(p for p in library.scan(False)["plugins"] if p["name"] == "mda Piano")

        def recommendations():
            page = agent.get("/catalog?kind=instrument&status=disabled&q=mda%20piano").json()
            return {item["name"] for item in page["plugins"]}

        self.assertIn("mda Piano", recommendations())
        self.assertFalse(worker._owners)
        active = library.change(piano["id"], True, "piano")
        native = next(row for row in active["plugins"] if row["alias"] == "piano")["native"]
        self.assertEqual(native["kind"], "instrument")
        self.assertTrue(native["vendor"])
        self.assertEqual(agent.get("/health").json()["available_instruments"], ["piano"])
        self.assertNotIn("mda Piano", recommendations())
        self.assertEqual(
            agent.get("/catalog?status=enabled").json()["plugins"][0]["alias"], "piano"
        )
        payload = {
            "instrument_id": "piano",
            "midi_base64": base64.b64encode(smf(melody())).decode(),
        }
        self.assertEqual(agent.post("/render", json=payload).status_code, 200)
        key = next(p["id"] for p in active["plugins"] if p["alias"] == "piano")
        library.change(key, False, "piano")
        self.assertIn("mda Piano", recommendations())
        self.assertEqual(agent.post("/render", json=payload).status_code, 422)
        self.assertEqual(agent.get("/instruments").json(), {})
        self.assertIs(worker, server.app.state.worker)
        # Enable two classes from the same bundle in one live update.
        rows = {p["name"]: p["id"] for p in library.scan(False)["plugins"]}
        result = library.enable_many(
            [(rows["mda Piano"], "piano"), (rows["mda DX10"], "synth")], parallel_checks=2
        )
        self.assertEqual(result["enabled"], ["piano", "synth"])
        self.assertEqual(agent.get("/health").json()["available_instruments"], ["piano", "synth"])
        self.assertIs(worker, server.app.state.worker)
        config.write_bytes(b"invalid: {}")
        self.assertEqual(agent.get("/health").status_code, 503)


class LauncherTest(unittest.TestCase):
    def test_admin_launcher_outside_checkout_without_config(self):
        root = Path(__file__).resolve().parents[1]
        checkout = Path(self.enterContext(tempfile.TemporaryDirectory())) / "host with spaces"
        checkout.mkdir()
        script = "run-admin.bat" if os.name == "nt" else "run-admin.sh"
        for name in (
            script,
            script.replace("admin", "server"),
            ".python-version",
            "pyproject.toml",
            "uv.lock",
            "README.md",
        ):
            shutil.copy(root / name, checkout)
        shutil.copytree(
            root / "daw", checkout / "daw", ignore=shutil.ignore_patterns("__pycache__")
        )
        shutil.copytree(root / "admin_ui", checkout / "admin_ui")
        (checkout / "Test.vst3").touch()
        env = dict(os.environ, DAW_VST3_DIRS=str(checkout))
        env.pop("DAW_PUBLIC_URL", None)
        for key in ("UV_PROJECT_ENVIRONMENT", "VIRTUAL_ENV", "DAW_API_TOKEN", "VST3_PATH"):
            env.pop(key, None)
        command = [str(checkout / script), "--no-browser", "--port", "0", "--admin-port", "0"]
        command.extend(["--host", "127.0.0.1"])
        if os.name == "nt":
            command = [os.environ["COMSPEC"], "/d", "/c", "call", *command]
        # Keep the temporary private URL out of CI logs.
        output = checkout / "launch.log"
        with output.open("wb") as log:
            process = subprocess.Popen(
                command, cwd=checkout.parent, env=env, stdout=log, start_new_session=os.name != "nt"
            )
        try:
            deadline = time.monotonic() + 45
            while process.poll() is None and time.monotonic() < deadline:
                line = [row for row in output.read_bytes().splitlines() if b"/#" in row]
                if line and b"127.0.0.1:" in line[-1] and b"/#" in line[-1]:
                    url = urlsplit(line[-1].decode().split()[-1])
                    break
                time.sleep(0.1)
            else:
                self.fail("Admin launcher failed to provide a private URL")
            self.assertEqual(url.hostname, "127.0.0.1")
            client = HTTPConnection(url.hostname, url.port, timeout=10)
            try:
                client.request("GET", "/")
                self.assertIn(b"Plugin library", client.getresponse().read())
                client.request(
                    "POST",
                    "/api/scan",
                    body=b"{}",
                    headers={
                        "Authorization": "Bearer " + url.fragment,
                        "Content-Type": "application/json",
                    },
                )
                response = client.getresponse()
                self.assertEqual(response.status, 200)
                self.assertIn("Test", [p["name"] for p in json.load(response)["plugins"]])
                self.assertFalse((checkout / "config.yaml").exists())
                self.assertFalse((checkout / "instruments.yaml").exists())
                headers = {"Authorization": "Bearer " + url.fragment}
                while time.monotonic() < deadline:
                    client.request("GET", "/api/server", headers=headers)
                    status = json.load(client.getresponse())
                    if status["phase"] != "starting":
                        break
                    time.sleep(0.05)
                self.assertEqual(status["phase"], "empty")
                self.assertIn("--host", status["invite_error"])
                self.assertFalse(status["address"])
                self.assertNotIn(b"/ai#token=", output.read_bytes())
                client.request("POST", "/api/server/invite", headers=headers)
                self.assertEqual(client.getresponse().status, 409)
            finally:
                client.close()
        finally:
            if process.poll() is None:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], check=False)
                else:
                    os.killpg(process.pid, signal.SIGTERM)
                process.wait(timeout=10)
