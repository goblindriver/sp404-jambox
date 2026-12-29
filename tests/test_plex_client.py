"""Plex lookups against a small stand-in for Plex's own database."""
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from flask import Flask

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (os.path.join(REPO_ROOT, "scripts"), os.path.join(REPO_ROOT, "web")):
    if path not in sys.path:
        sys.path.insert(0, path)

import api.music as music_api
import karaoke_prep
import plex_client

THUMB = "metadata://posters/tv.plex.agents.music_abc123"
JPEG = b"\xff\xd8\xff\xe0 cover"


class PlexClientTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        db = os.path.join(self.root, "Plug-in Support", "Databases", "library.db")
        os.makedirs(os.path.dirname(db))
        conn = sqlite3.connect(db)
        conn.executescript("""
            CREATE TABLE library_sections (id INTEGER, section_type INTEGER);
            CREATE TABLE metadata_items (id INTEGER, parent_id INTEGER, metadata_type INTEGER, title TEXT,
                "index" INTEGER, duration INTEGER, year INTEGER, guid TEXT, studio TEXT, summary TEXT,
                user_thumb_url TEXT, hash TEXT);
            CREATE TABLE media_items (id INTEGER, metadata_item_id INTEGER, bitrate INTEGER, container TEXT, audio_codec TEXT);
            CREATE TABLE media_parts (media_item_id INTEGER, file TEXT, size INTEGER);
            CREATE TABLE media_streams (media_item_id INTEGER, stream_type_id INTEGER, extra_data TEXT);
            CREATE TABLE metadata_item_settings (guid TEXT, view_count INTEGER, last_viewed_at INTEGER);
            CREATE TABLE tags (id INTEGER, tag TEXT, tag_type INTEGER);
            CREATE TABLE taggings (metadata_item_id INTEGER, tag_id INTEGER);
            INSERT INTO library_sections VALUES (1, 8);
            INSERT INTO tags VALUES (1, 'Pop/Rock', 1), (2, 'Contemporary Country', 301), (3, 'Outlaw Country', 301);
            -- the artist has a style; only the first album has one of its own
            INSERT INTO taggings VALUES (1, 1), (1, 2), (10, 3), (100, 1);
        """)
        conn.executemany(
            "INSERT INTO metadata_items (id, parent_id, metadata_type, title, guid, user_thumb_url, hash) VALUES (?,?,?,?,?,?,?)",
            [(1, None, 8, "Artist", "a", "", "ffff"), (10, 1, 9, "Tagged", "b", THUMB, "1f00d"), (11, 1, 9, "Plain", "c", "", "2beef"),
             (100, 10, 10, "One", "d", "", "x"), (101, 11, 10, "Two", "e", "", "y")])
        conn.commit()
        conn.close()
        art = os.path.join(self.root, "Metadata", "Albums", "1", "f00d.bundle", "Contents", "_combined", "posters")
        os.makedirs(art)
        self.art = os.path.join(art, "tv.plex.agents.music_abc123")
        with open(self.art, "wb") as fh:
            fh.write(JPEG)
        self.plex = plex_client.PlexMusicDB(db)

    def test_a_track_takes_its_styles_from_the_album_then_the_artist(self):
        self.assertEqual(self.plex.track(100)["styles"], ["Outlaw Country"])
        self.assertEqual(self.plex.track(101)["styles"], ["Contemporary Country"])
        self.assertEqual(self.plex.track(101)["genres"], ["Pop/Rock"])

    def test_art_path_finds_the_file_plex_keeps(self):
        self.assertEqual(os.path.realpath(self.plex.art_path(THUMB)), os.path.realpath(self.art))
        for bad in ("", None, "metadata://posters/nope", "metadata://../../library.db", "/etc/passwd"):
            self.assertIsNone(self.plex.art_path(bad), bad)

    def test_art_endpoint_serves_it(self):
        app = Flask(__name__)
        app.register_blueprint(music_api.music_bp, url_prefix="/api")
        with patch.object(music_api, "_get_plex", return_value=self.plex):
            found = app.test_client().get("/api/music/art", query_string={"thumb": THUMB})
            missing = app.test_client().get("/api/music/art", query_string={"thumb": "metadata://posters/nope"})
        self.assertEqual((found.status_code, found.mimetype, found.data), (200, "image/jpeg", JPEG))
        found.close()
        self.assertEqual(missing.status_code, 404)

    def test_karaoke_cover_falls_back_to_plex(self):
        dst = os.path.join(self.root, "cover.jpg")
        with patch.object(plex_client, "PlexMusicDB", return_value=self.plex):
            self.assertFalse(karaoke_prep.plex_cover("metadata://posters/nope", dst))
            self.assertFalse(os.path.exists(dst))
            self.assertTrue(karaoke_prep.plex_cover(THUMB, dst))
        with open(dst, "rb") as fh:
            self.assertEqual(fh.read(), JPEG)


if __name__ == "__main__":
    unittest.main()
