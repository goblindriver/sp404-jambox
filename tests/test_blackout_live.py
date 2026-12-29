"""The Power panel's live section shows a retag only while it is running or recent."""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (os.path.join(REPO_ROOT, "scripts"), os.path.join(REPO_ROOT, "web")):
    if path not in sys.path:
        sys.path.insert(0, path)

from api import blackout


class LiveCrunchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        os.makedirs(os.path.join(self.root, "data"))
        self.files = [os.path.join(self.root, "data", n) for n in ("retag_checkpoint.json", "crunch_retag.log")]
        with open(self.files[0], "w", encoding="utf-8") as fh:
            json.dump({"processed": 5, "total_files": 9}, fh)
        with open(self.files[1], "w", encoding="utf-8") as fh:
            fh.write("tagging 5/9\n")

    def _live(self, running=False):
        with patch.object(blackout, "_pgrep_script_running", return_value=running):
            live = blackout._live_crunch(self.root, "app_repo", False)
        return live["retag_checkpoint"], live["log_snippets"]["retag"]

    def test_recent_or_running_is_shown_and_old_is_not(self):
        checkpoint, log = self._live()
        self.assertEqual((checkpoint["processed"], log), (5, ["tagging 5/9"]))

        old = time.time() - 30 * 86400
        for path in self.files:
            os.utime(path, (old, old))
        self.assertEqual(self._live(), (None, []))
        self.assertEqual(self._live(running=True)[0]["processed"], 5)


if __name__ == "__main__":
    unittest.main()
