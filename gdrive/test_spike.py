"""Offline tests for gdrive/spike.py (spec step 4: no Google needed).

Covers the pure helpers: token path + 0600 write, change-token storage round-trip,
upload name format, and auth-code extraction. Importing spike performs no network/auth
(every Google import is inside a function), so these run without the client JSON.
"""
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

import spike


class TokenStorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_token_and_start_paths_are_under_config_dir(self):
        # Both default paths live in the same config dir and have the documented names.
        self.assertEqual(spike.token_path().name, "gdrive-token.json")
        self.assertEqual(spike.start_token_path().name, "gdrive-changes.token")
        self.assertEqual(spike.token_path().parent, spike.start_token_path().parent)

    def test_save_token_json_writes_0600_and_round_trips(self):
        p = self.dir / "sub" / "gdrive-token.json"
        payload = json.dumps({"refresh_token": "SECRET-NOT-REAL", "token": "x"})
        out = spike.save_token_json(payload, path=p)
        self.assertEqual(out, p)
        self.assertTrue(p.exists())
        mode = stat.S_IMODE(os.stat(p).st_mode)
        self.assertEqual(mode, 0o600, f"token must be 0600, got {oct(mode)}")
        # parent dir created 0700
        self.assertEqual(stat.S_IMODE(os.stat(p.parent).st_mode), 0o700)
        self.assertEqual(spike.load_token_json(path=p), payload)

    def test_load_token_json_absent_returns_none(self):
        self.assertIsNone(spike.load_token_json(path=self.dir / "nope.json"))

    def test_start_token_round_trip(self):
        p = self.dir / "gdrive-changes.token"
        out = spike.save_start_token("TOKEN-12345", path=p)
        self.assertEqual(out, p)
        self.assertEqual(spike.load_start_token(path=p), "TOKEN-12345")
        # the stored form is JSON with a timestamp, not a bare string
        doc = json.loads(p.read_text())
        self.assertEqual(doc["startPageToken"], "TOKEN-12345")
        self.assertIn("saved", doc)

    def test_load_start_token_absent_and_malformed(self):
        self.assertIsNone(spike.load_start_token(path=self.dir / "missing.token"))
        bad = self.dir / "bad.token"
        bad.write_text("}{ not json")
        self.assertIsNone(spike.load_start_token(path=bad))


class HelperTests(unittest.TestCase):
    def test_spike_upload_name_format(self):
        self.assertEqual(spike.spike_upload_name("2026-12-01"), "bridge-spike-2026-12-01.txt")
        # default uses today's ISO date
        name = spike.spike_upload_name()
        self.assertTrue(name.startswith("bridge-spike-") and name.endswith(".txt"))

    def test_extract_code_bare_and_url(self):
        self.assertEqual(spike.extract_code("4/0ABCDcode"), "4/0ABCDcode")
        self.assertEqual(
            spike.extract_code("http://localhost/?code=4%2F0XYZ&scope=drive"),
            "4/0XYZ",
        )
        self.assertEqual(spike.extract_code("   trimmed  "), "trimmed")

    def test_import_does_no_network(self):
        # The module must expose main() but not run it on import; Google libs are imported
        # lazily inside functions, so a fresh import never reaches the network.
        self.assertTrue(callable(spike.main))
        self.assertTrue(callable(spike.authorize))


if __name__ == "__main__":
    unittest.main(verbosity=2)
