"""Karaoke song pads survive Fetch, gen_padinfo, patterns and the karaoke set, and the web card builder."""
import json
import os
import struct
import sys
import tempfile
import time
import unittest
from unittest import mock

import yaml
from flask import Flask

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (os.path.join(REPO_ROOT, "scripts"), os.path.join(REPO_ROOT, "web")):
    if path not in sys.path:
        sys.path.insert(0, path)

import fetch_samples  # noqa: E402
import gen_padinfo  # noqa: E402
import gen_patterns  # noqa: E402
import karaoke_card  # noqa: E402
import song_pads  # noqa: E402
from api import pipeline as pipeline_api  # noqa: E402
from api.audio import audio_bp  # noqa: E402
from api.karaoke import _card_tracker, karaoke_bp, pad_range, plan_karaoke_set  # noqa: E402
from wav_utils import build_sp404_wav  # noqa: E402

QUIET = {"log": lambda *_: None}


def tone(_src, channels, ffmpeg=None):
    """Stands in for ffmpeg: 20 s of a constant level."""
    return struct.pack("<h", 1000) * channels * 44100 * 20


class CardCase(unittest.TestCase):
    """A scratch card template, bank config and song folder."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.join(tmp.name, "Karaoke")
        self.smpl = os.path.join(tmp.name, "SMPL")
        self.staging = os.path.join(tmp.name, "staging")
        self.config_path = os.path.join(tmp.name, "bank_config.yaml")
        for folder in (self.root, self.smpl, self.staging):
            os.makedirs(folder)
        self.write_config({
            "bank_c": {"preset": "genre/x", "name": "Dreamstack", "bpm": 108, "key": "Ab",
                       "pads": {n: f"BRK groove {n} loop" for n in range(1, 13)}},
            "bank_d": {"name": "Breakbeats", "bpm": 130, "pads": {n: f"KIK hard {n} one-shot" for n in range(1, 13)}},
        })

    def write_config(self, config):
        with open(self.config_path, "w", encoding="utf-8") as fh:
            yaml.safe_dump(config, fh)

    def config(self):
        with open(self.config_path, encoding="utf-8") as fh:
            return yaml.safe_load(fh)

    def song(self, name, bpm=120.0, **extra):
        folder = os.path.join(self.root, name)
        os.makedirs(folder)
        for stem in ("backing.flac", "guide.flac"):
            open(os.path.join(folder, stem), "wb").close()
        artist, title = name.split(" - ")
        with open(os.path.join(folder, "song.json"), "w", encoding="utf-8") as fh:
            json.dump({"artist": artist, "title": title, "bpm": bpm, "key": "Gs", "duration_s": 184.6,
                       "beat_offset_s": 0.0, "choruses": [[4.0, 6.0], [12.0, 15.0]], **extra}, fh)
        return name

    def strips(self, names, bank="C", **kwargs):
        return karaoke_card.build_strips(self.root, bank, names=names, smpl_dir=self.smpl,
                                         config_path=self.config_path, **{"convert": tone, **QUIET, **kwargs})

    def wav(self, pad_name):
        return os.path.join(self.smpl, f"{pad_name[0]}{int(pad_name[1:]):07d}.WAV")

    def padinfo(self):
        with open(os.path.join(self.smpl, "PAD_INFO.BIN"), "rb") as fh:
            return fh.read()

    def backups(self):
        return [n for n in os.listdir(os.path.dirname(self.config_path)) if ".bak-karaoke-" in n]


class DescriptionTests(unittest.TestCase):
    def test_round_trip_even_with_awkward_names(self):
        for name in ("Le Tigre - Deceptacon", "A | B - loop | song", "KIK - SNR one-shot"):
            for part in song_pads.PARTS:
                self.assertEqual(song_pads.parse(song_pads.describe(name, part, 78.3)), (name, part, 78.3))

    def test_library_queries_are_not_song_pads(self):
        for text in (None, "", 7, "BRK funk loop", "SONG", "SONG Le Tigre - Deceptacon", "SONG x | verse | 120 bpm"):
            self.assertIsNone(song_pads.parse(text))
        with self.assertRaises(ValueError):
            song_pads.describe("x", "verse", 120)

    def test_find_takes_string_pad_keys_and_scopes(self):
        song = song_pads.describe("A - B", "song", 100.0)
        config = {"bank_c": {"pads": {"1": song, 2: "BRK loop"}}, "bank_d": {"pads": {3: song}}, "bank_e": None}
        self.assertEqual(set(song_pads.find(config)), {("C", 1), ("D", 3)})
        self.assertEqual(set(song_pads.find(config, bank="d")), {("D", 3)})
        self.assertEqual(song_pads.find(config, bank="c", pad=2), {})


class CardConfigTests(CardCase):
    def test_strips_are_recorded_and_the_rest_of_the_bank_stays(self):
        self.strips([self.song(f"Band - S{i}") for i in range(4)])
        config = self.config()
        self.assertEqual(config["bank_c"]["name"], song_pads.SONG_BANK_NAME)      # 12 of 12 pads are songs
        self.assertNotIn("bpm", config["bank_c"])
        self.assertNotIn("preset", config["bank_c"])
        self.assertEqual(config["bank_d"]["name"], "Breakbeats")                  # 4 of 12
        self.assertEqual(config["bank_d"]["bpm"], 130)
        self.assertEqual(config["bank_d"]["pads"][2], "SONG Band - S3 | last chorus | 120.0 bpm")
        self.assertEqual(config["bank_d"]["pads"][5], "KIK hard 5 one-shot")
        self.assertEqual(len(self.backups()), 1)

    def test_padinfo_rebuild_gives_song_pads_the_same_settings(self):
        self.strips([self.song("Band - Slow", 78.3), self.song("Band - Fast", 161.5)])
        built = self.padinfo()
        with mock.patch.object(gen_padinfo, "CONFIG_PATH", self.config_path), mock.patch("builtins.print"):
            gen_padinfo.generate_padinfo(self.smpl)
        at = 2 * 12 * 32                                      # bank C
        self.assertEqual(self.padinfo()[at:at + 8 * 32], built[at:at + 8 * 32])

    def test_a_song_that_wont_convert_changes_nothing(self):
        names = [self.song("Band - One"), self.song("Band - Two")]
        with open(self.wav("C1"), "wb") as fh:
            fh.write(b"old sample")
        before = self.config()

        def convert(src, channels):
            if "Two" in src:
                raise RuntimeError("ffmpeg couldn't convert")
            return tone(src, channels)

        with self.assertRaisesRegex(RuntimeError, "couldn't convert"):
            self.strips(names, convert=convert)
        self.assertEqual(os.listdir(self.smpl), ["C0000001.WAV"])                 # no parts, no PAD_INFO
        with open(self.wav("C1"), "rb") as fh:
            self.assertEqual(fh.read(), b"old sample")
        self.assertEqual((self.config(), self.backups()), (before, []))

    def test_a_missing_backing_track_or_broken_config_stops_first(self):
        name = self.song("Band - Gone")
        os.remove(os.path.join(self.root, name, "backing.flac"))
        with self.assertRaisesRegex(ValueError, "no backing.flac"):
            self.strips([name])
        with open(self.config_path, "w", encoding="utf-8") as fh:
            fh.write("bank_c: [unclosed")
        with self.assertRaisesRegex(ValueError, "invalid YAML"):
            self.strips([self.song("Band - Fine")])
        self.assertEqual(os.listdir(self.smpl), [])

    def test_replace_empties_only_songs_from_the_earlier_build(self):
        names = [self.song(f"Band - S{i}") for i in range(5)]
        self.strips(names)
        with open(self.wav("D9"), "wb") as fh:
            fh.write(b"a library sample")
        self.strips(names[:3], replace=True)
        self.assertFalse(os.path.exists(self.wav("D1")))
        self.assertTrue(os.path.exists(self.wav("D9")))
        self.assertEqual(sorted(self.config()["bank_d"]["pads"]), [9, 10, 11, 12])
        at = (3 * 12) * 32
        self.assertEqual(self.padinfo()[at:at + 32], gen_padinfo.encode_pad())
        self.strips(names[3:], bank="E")                                          # without replace, both stay
        self.assertEqual({b for b, _ in song_pads.find(self.config())}, {"C", "E"})

    def test_a_scratch_folder_leaves_the_bank_config_alone(self):
        before = self.config()
        with mock.patch.object(karaoke_card, "pcm_s16", tone), \
                mock.patch.dict(karaoke_card.SETTINGS, {"CONFIG_PATH": self.config_path}), \
                mock.patch("builtins.print"), \
                mock.patch.object(karaoke_card.build_strips, "__kwdefaults__",
                                  {**karaoke_card.build_strips.__kwdefaults__, "convert": tone}):
            args = ["--root", self.root, "--strips", "--songs", self.song("Band - One")]
            karaoke_card.main(args + ["--smpl", self.smpl])
            self.assertEqual(self.config(), before)
            with mock.patch.dict(karaoke_card.SETTINGS, {"SMPL_DIR": self.smpl}):
                karaoke_card.main(args)
        self.assertEqual(len(song_pads.find(self.config())), 4)


class PipelineTests(CardCase):
    def fetch(self, runner):
        """Run a fetch where every library pad finds a sample; returns the pads it filled."""
        filled = []

        def fetch_pad(letter, num, *_args, **_kwargs):
            name = f"{letter.upper()}{num:07d}.WAV"
            with open(os.path.join(self.staging, name), "wb") as fh:
                fh.write(b"library")
            filled.append(f"{letter.upper()}{num}")
            return name

        with mock.patch.multiple(fetch_samples, STAGING=self.staging, SMPL_DIR=self.smpl,
                                 CONFIG_PATH=self.config_path, LIBRARY=self.staging,
                                 fetch_pad=fetch_pad, require_ffmpeg=lambda: None, load_tag_db=lambda: {"a": {}},
                                 load_score_cache=lambda *_: {}, save_score_cache=lambda *_: None), \
                mock.patch("jambox_cache.load_score_cache", return_value={}), \
                mock.patch("jambox_cache.save_score_cache"), mock.patch("builtins.print"):
            self.summary = runner()
        return filled

    def read(self, pad_name):
        with open(self.wav(pad_name), "rb") as fh:
            return fh.read()

    def test_fetch_keeps_song_pads_from_the_web_and_the_command_line(self):
        self.strips([self.song("Band - One")])
        song = self.read("C1")
        with open(os.path.join(self.staging, "C0000001.WAV"), "wb") as fh:
            fh.write(b"stale staging from before the build")

        def web():
            return pipeline_api.execute_fetch_scope({"REPO_DIR": REPO_ROOT})

        def cli():
            with mock.patch.object(sys, "argv", ["fetch_samples.py"]):
                fetch_samples.main()

        for runner in (web, cli):
            filled = self.fetch(runner)
            self.assertEqual(len(filled), 20)
            self.assertFalse({"C1", "C2", "C3", "C4"} & set(filled))
            self.assertEqual(self.read("C1"), song)
            self.assertEqual(self.read("C5"), b"library")
            if runner is web:
                self.assertEqual((self.summary["total_pads"], self.summary["song_pads_kept"]), (20, 4))

    def test_fetching_one_song_pad_does_nothing(self):
        self.strips([self.song("Band - One")])
        song = self.read("C2")
        self.assertEqual(self.fetch(lambda: pipeline_api.execute_fetch_scope(
            {"REPO_DIR": REPO_ROOT}, bank="c", pad=2)), [])
        self.assertEqual(self.read("C2"), song)
        self.assertEqual(self.summary["total_pads"], 0)

    def test_a_preset_loaded_over_songs_lets_fetch_take_the_pads_back(self):
        self.strips([self.song("Band - One")])
        config = self.config()
        config["bank_c"]["pads"] = {1: "BRK funk loop"}
        self.write_config(config)
        self.assertIn("C1", self.fetch(lambda: pipeline_api.execute_fetch_scope({"REPO_DIR": REPO_ROOT}, bank="c")))
        self.assertEqual(self.read("C1"), b"library")
        self.assertFalse(os.path.exists(self.wav("C2")))

    def test_song_titles_are_never_drum_roles(self):
        pads = {1: song_pads.describe("KIK - one-shot", "song", 120.0),
                2: song_pads.describe("SNR - one-shot", "song", 120.0), 3: "KIK hard one-shot"}
        self.assertEqual(gen_patterns.drum_roles(pads), {1: 3})

    def test_the_karaoke_set_leaves_song_banks_alone(self):
        plan = plan_karaoke_set(["genre/riot-mode"], ["c", "d"])
        self.assertEqual([bank for bank, _ in plan], list("abefghij"))
        self.assertEqual(plan[2:4], [("e", "genre/karaoke-metal"), ("f", "genre/riot-mode")])


class CardApiTests(CardCase):
    def setUp(self):
        super().setUp()
        app = Flask(__name__, template_folder=os.path.join(REPO_ROOT, "web", "templates"))
        app.config.update(TESTING=True, KARAOKE_DIR=self.root, SMPL_DIR=self.smpl, CONFIG_PATH=self.config_path,
                          FFMPEG_BIN=sys.executable, REPO_DIR=os.path.dirname(self.config_path),
                          SAMPLE_LIBRARY=self.staging)
        app.register_blueprint(karaoke_bp, url_prefix="/api")
        app.register_blueprint(audio_bp, url_prefix="/api")
        self.client = app.test_client()
        self.addCleanup(_card_tracker.clear)
        patcher = mock.patch.object(karaoke_card, "pcm_s16", tone)
        patcher.start()
        self.addCleanup(patcher.stop)

    def build(self, **body):
        started = self.client.post("/api/karaoke/card", json=body)
        self.assertEqual(started.status_code, 200, started.get_json())
        for _ in range(500):
            job = self.client.get(f"/api/karaoke/card-status/{started.get_json()['job_id']}").get_json()
            if job["status"] in ("done", "error"):
                return job
            time.sleep(0.02)
        self.fail(f"build never finished: {job}")

    def test_pad_range(self):
        self.assertEqual(pad_range([("C", 1), ("C", 2), ("C", 3), ("D", 1), ("C", 6)]), "C1-3, C6, D1")
        self.assertEqual(pad_range([("C", 12), ("D", 1)]), "C12, D1")

    def test_plan_says_what_moves_and_writes_nothing(self):
        names = [self.song(f"Band - S{i}") for i in range(4)]
        before = self.config()
        plan = self.client.post("/api/karaoke/card/plan", json={"songs": names}).get_json()
        self.assertEqual([s["pads"] for s in plan["songs"]], ["C1-4", "C5-8", "C9-12", "D1-4"])
        self.assertEqual(plan["replaces"], [{"bank": "C", "name": "Dreamstack", "pads": 12},
                                            {"bank": "D", "name": "Breakbeats", "pads": 4}])
        self.assertEqual(plan["cleared"], "")
        self.assertEqual((self.config(), os.listdir(self.smpl)), (before, []))

    def test_build_then_rebuild_with_fewer_songs(self):
        names = [self.song(f"Band - S{i}") for i in range(4)]
        self.assertEqual(self.build(songs=names)["status"], "done")
        plan = self.client.post("/api/karaoke/card/plan", json={"songs": names[:1], "layout": "pads"}).get_json()
        self.assertEqual((plan["replaces"], plan["cleared"]), ([], "C2-12, D1-4"))
        self.assertEqual(self.build(songs=names[:1], layout="pads")["status"], "done")
        card = self.client.get("/api/karaoke/card").get_json()["songs"]
        self.assertEqual([(s["dir"], s["pads"], s["built"]) for s in card], [(names[0], "C1", True)])

    def test_bad_requests_are_refused(self):
        name = self.song("Band - One")
        for body, status in (({"songs": []}, 400), ({"songs": "x"}, 400), ({"songs": [name], "bank": "b"}, 400),
                             ({"songs": [name], "layout": "zigzag"}, 400), ({"songs": ["../etc"]}, 400),
                             ({"songs": ["Nobody - Nothing"]}, 404)):
            for url in ("/api/karaoke/card/plan", "/api/karaoke/card"):
                self.assertEqual(self.client.post(url, json=body).status_code, status, (url, body))
        many = [self.song(f"Many - S{i}") for i in range(4)]
        self.assertEqual(self.client.post("/api/karaoke/card", json={"songs": many, "bank": "j"}).status_code, 400)
        self.assertEqual(os.listdir(self.smpl), [])

    def test_a_build_and_a_fetch_never_overlap(self):
        name = self.song("Band - One")
        with pipeline_api._FETCH_LOCK:
            self.assertEqual(self.client.post("/api/karaoke/card", json={"songs": [name]}).status_code, 409)
        self.assertEqual(self.build(songs=[name])["status"], "done")
        self.assertFalse(pipeline_api.fetch_running())                            # the lock is given back

    def test_a_failed_build_reports_why_and_gives_the_lock_back(self):
        name = self.song("Band - One")
        with mock.patch.object(karaoke_card, "pcm_s16", side_effect=RuntimeError("bad flac")):
            job = self.build(songs=[name])
        self.assertEqual((job["status"], job["error"]), ("error", "bad flac"))
        self.assertFalse(pipeline_api.fetch_running())

    def test_songbook_lists_songs_by_artist(self):
        self.build(songs=[self.song("Zed - Last", title="<b>Last</b>"), self.song("Abba - First")])
        page = self.client.get("/api/karaoke/songbook").get_data(as_text=True)
        self.assertLess(page.index("First"), page.index("Zed"))
        self.assertIn("&lt;b&gt;Last&lt;/b&gt;", page)
        for text in ("C1-4", "C5-8", "G#", "3:04", "row of 4 pads"):
            self.assertIn(text, page)
        self.assertNotIn("not built", page)
        os.remove(self.wav("C5"))
        self.assertIn("not built", self.client.get("/api/karaoke/songbook").get_data(as_text=True))

    def test_a_sample_assigned_to_a_song_pad_frees_it(self):
        self.build(songs=[self.song("Band - One")])
        with open(os.path.join(self.staging, "kick.wav"), "wb") as fh:
            fh.write(b"x")
        with mock.patch("wav_utils.convert_and_tag", return_value=True):
            for pad in (2, 9):
                target = os.path.join(os.path.dirname(self.config_path), "sd-card-template", "ROLAND", "SP-404SX",
                                      "SMPL", f"C{pad:07d}.WAV")
                os.makedirs(os.path.dirname(target), exist_ok=True)
                open(target, "wb").close()
                resp = self.client.post("/api/audio/assign", json={"bank": "c", "pad": pad,
                                                                   "library_path": "kick.wav"})
                self.assertEqual(resp.status_code, 200, resp.get_json())
        pads = self.config()["bank_c"]["pads"]
        self.assertNotIn(2, pads)
        self.assertEqual(pads[9], "BRK groove 9 loop")                            # not a song: left as it was
        self.assertEqual(len(song_pads.find(self.config())), 3)

    def test_waveform_of_a_stereo_pad_has_the_right_length_and_peaks(self):
        folder = os.path.join(os.path.dirname(self.config_path), "sd-card-template", "ROLAND", "SP-404SX", "SMPL")
        os.makedirs(folder)
        half = struct.pack("<hh", -32768, 100) * 44100 + struct.pack("<hh", 0, 8192) * 44100
        with open(os.path.join(folder, "C0000001.WAV"), "wb") as fh:
            fh.write(build_sp404_wav(half, "C", 1, channels=2))
        data = self.client.get("/api/audio/waveform/c/1").get_json()
        self.assertEqual(data["duration"], 2.0)
        self.assertEqual((data["peaks"][0], data["peaks"][-1]), (1.0, 0.25))
        self.assertIn(len(data["peaks"]), (80, 81))


if __name__ == "__main__":
    unittest.main()
