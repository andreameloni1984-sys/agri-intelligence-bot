import json
import os
import tempfile
import unittest
from unittest.mock import patch

from oracle import ig_registro, storage


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patch = patch("oracle.storage.DB_PATH", os.path.join(self.tmp.name, "t.sqlite3"))
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_export_gives_one_json_line_per_registry_entry(self):
        storage.save(ig_registro.REGISTRY_KEY, [
            {"quando": "2026-12-10T14:00:00+00:00", "tipo": "evento", "evento": "E1"},
            {"quando": "2026-12-10T14:00:00+00:00", "tipo": "ordine", "asset": "Gold", "esito": "aperta"},
        ])
        lines = ig_registro.export_lines()
        self.assertEqual([json.loads(line)["tipo"] for line in lines], ["evento", "ordine"])

    def test_empty_registry_exports_nothing(self):
        self.assertEqual(ig_registro.export_lines(), [])


if __name__ == "__main__":
    unittest.main()
