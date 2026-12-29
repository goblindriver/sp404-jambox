import io
import os
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from flask import Flask


REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS_DIR = os.path.join(REPO_ROOT, "scripts")
WEB_DIR = os.path.join(REPO_ROOT, "web")

for path in (SCRIPTS_DIR, WEB_DIR):
    if path not in sys.path:
        sys.path.insert(0, path)

from api.audio import audio_bp
from api.sdcard import sdcard_bp


class AudioSdcardApiTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)

        repo_dir = os.path.join(self.tmpdir.name, "repo")
        sample_library = os.path.join(self.tmpdir.name, "library")
        sd_card = os.path.join(self.tmpdir.name, "sd-card")
        sd_smpl = os.path.join(sd_card, "ROLAND", "SP-404SX", "SMPL")
        gold_dir = os.path.join(sample_library, "_GOLD", "Bank-A")
        os.makedirs(repo_dir, exist_ok=True)
        os.makedirs(sample_library, exist_ok=True)
        os.makedirs(sd_smpl, exist_ok=True)
        os.makedirs(gold_dir, exist_ok=True)

        self.app = Flask(__name__)
        self.app.config.update(
            REPO_DIR=repo_dir,
            SAMPLE_LIBRARY=sample_library,
            FFMPEG_BIN="ffmpeg",
            SD_CARD=sd_card,
            SD_SMPL_DIR=sd_smpl,
            GOLD_BANK_A_DIR=gold_dir,
        )
        self.app.register_blueprint(audio_bp, url_prefix="/api")
        self.app.register_blueprint(sdcard_bp, url_prefix="/api")
        self.client = self.app.test_client()

    def test_audio_assign_rejects_non_object_json_body(self):
        response = self.client.post("/api/audio/assign", json=["a", 1, "Loops/foo.wav"])

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error"], "Request body must be a JSON object")

    def test_audio_assign_rejects_invalid_pad(self):
        response = self.client.post("/api/audio/assign", json={"bank": "a", "pad": "thirteen", "library_path": "Loops/foo.wav"})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error"], "pad must be an integer")

    def test_convert_to_pad_reports_failure(self):
        with self.app.app_context():
            with patch("wav_utils.convert_and_tag", return_value=False):
                target, error = __import__("api.audio", fromlist=[""])._convert_to_pad("/tmp/source.wav", "a", 1)

        self.assertIsNone(target)
        self.assertIn("failed", error.lower())

    def test_audio_upload_rejects_missing_file(self):
        response = self.client.post(
            "/api/audio/upload",
            data={"bank": "a", "pad": "1", "file": (io.BytesIO(b"data"), "")},
            content_type="multipart/form-data",
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error"], "Missing file")

    def test_gold_sessions_ignores_non_directory_entries(self):
        gold_dir = self.app.config["GOLD_BANK_A_DIR"]
        with open(os.path.join(gold_dir, "session-note.txt"), "w", encoding="utf-8") as handle:
            handle.write("ignore")
        with open(os.path.join(gold_dir, "session-bad"), "w", encoding="utf-8") as handle:
            handle.write("not a directory")
        session_dir = os.path.join(gold_dir, "session-2026-04-02")
        os.makedirs(session_dir, exist_ok=True)
        with open(os.path.join(session_dir, "A0000001.WAV"), "wb") as handle:
            handle.write(b"wav")

        response = self.client.get("/api/gold/sessions")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["sessions"], [{"name": "session-2026-04-02", "count": 1}])

    def test_sdcard_status_reports_mount_and_sample_counts(self):
        with open(os.path.join(self.app.config["SD_SMPL_DIR"], "A0000001.WAV"), "wb") as handle:
            handle.write(b"wav")

        response = self.client.get("/api/sdcard/status")

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertTrue(payload["mounted"])
        self.assertEqual(payload["sample_count"], 1)
        self.assertEqual(payload["bank_a_count"], 1)

    def test_eject_runs_the_eject_command_on_the_card(self):
        done = SimpleNamespace(returncode=0, stdout="", stderr="")
        with patch("api.sdcard.subprocess.run", return_value=done) as run:
            response = self.client.post("/api/sdcard/eject")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["ok"])
        self.assertEqual(run.call_count, 1)

    def test_eject_without_a_card_says_so(self):
        with patch("api.sdcard._sd_card", return_value=None):
            response = self.client.post("/api/sdcard/eject")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error"], "SD card is not mounted")

    def test_sdcard_scan_rejects_when_not_mounted(self):
        sd_smpl = self.app.config["SD_SMPL_DIR"]
        os.rmdir(sd_smpl)

        response = self.client.get("/api/sdcard/scan")

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.get_json()["ok"])

    def test_pull_bank_a_returns_saved_count(self):
        fake_sync = SimpleNamespace(pull_bank_a=lambda: 7)
        with patch.dict("sys.modules", {"sync_bank_a": fake_sync}):
            response = self.client.post("/api/sdcard/pull-bank-a")

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["saved"], 7)

    def test_pull_intelligence_also_runs_bank_a_gold_pull(self):
        session = {
            "session_date": "2026-04-07T00:00:00",
            "bed_context": {"files": []},
            "toolkit": {},
            "session_banks": {"adjustments": [], "pattern_usage": {"most_used": []}},
        }
        fake_ci = SimpleNamespace(
            pull_intelligence=lambda **kwargs: session,
            save_session=lambda s, sessions_dir=None: "/tmp/session.json",
            load_latest_session=lambda sessions_dir=None: None,
            diff_sessions=lambda cur, prev: [{"type": "first_session", "message": "ok"}],
        )
        fake_sync = SimpleNamespace(pull_bank_a=lambda: 3)
        with patch.dict(
            "sys.modules",
            {"card_intelligence": fake_ci, "sync_bank_a": fake_sync},
        ):
            response = self.client.post("/api/sdcard/pull-intelligence")

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["session"], session)
        self.assertEqual(payload["gold_saved"], 3)


if __name__ == "__main__":
    unittest.main()
