"""Song pads in bank_config.yaml: pads that hold a piece of a prepped karaoke song.

A normal pad description is a library query that Fetch fills. A song pad names
the song and the piece instead::

    1: SONG Cat Stevens - Wild World | song | 152.0 bpm
    2: SONG Cat Stevens - Wild World | last chorus | 152.0 bpm

``karaoke_card.py`` writes them. Fetch leaves those pads alone, and
``gen_padinfo.py`` rebuilds their settings from the description, so neither
needs the song folder. Typing a normal description over one (or loading a
preset into the bank) turns the pad back into a library pad.
"""
import re
import shutil
import time
from collections import namedtuple

BANKS = "ABCDEFGHIJ"
PARTS = ("song", "last chorus", "hook vocal", "loop")
SONG_BANK_NAME = "Karaoke Songs"

SongPad = namedtuple("SongPad", "dir part bpm")

_SONG_RE = re.compile(rf"SONG (?P<dir>.+) \| (?P<part>{'|'.join(PARTS)}) \| (?P<bpm>\d+(?:\.\d+)?) bpm")


def describe(song_dir, part, bpm):
    """The bank_config description of one song pad."""
    if part not in PARTS:
        raise ValueError(f"part must be one of {PARTS}")
    return f"SONG {song_dir} | {part} | {bpm} bpm"


def parse(description):
    """A ``SongPad`` for a song pad's description, None for any other pad."""
    match = _SONG_RE.fullmatch(description.strip()) if isinstance(description, str) else None
    return SongPad(match["dir"], match["part"], float(match["bpm"])) if match else None


def find(config, bank=None, pad=None):
    """``{(BANK, pad): SongPad}`` in a bank config, for one bank or pad when given."""
    found = {}
    for letter in BANKS:
        if bank and letter != str(bank).upper():
            continue
        entry = (config or {}).get(f"bank_{letter.lower()}")
        pads = entry.get("pads") if isinstance(entry, dict) else None
        for num, description in (pads or {}).items():
            song = parse(description)
            if song and str(num).isdigit() and (pad is None or int(num) == int(pad)):
                found[(letter, int(num))] = song
    return found


def backup_config(path):
    """One copy of bank_config.yaml beside itself, before any bank is written.

    ``path.bak-karaoke-YYYYMMDD-HHMMSS``. Raises OSError if the copy fails;
    the caller must not write the banks in that case.
    """
    dest = f"{path}.bak-karaoke-{time.strftime('%Y%m%d-%H%M%S')}"
    shutil.copy2(path, dest)
    return dest


def update_config(config, descriptions, cleared=()):
    """Put ``{(BANK, pad): description}`` into a bank config, in place, and drop the ``cleared`` pads.

    A bank whose 12 pads are all songs loses its preset, BPM and key: they
    described the samples that were there.
    """
    touched = set()
    for letter, num in cleared:
        pads = (config.get(f"bank_{letter.lower()}") or {}).get("pads") or {}
        for key in (num, str(num)):
            pads.pop(key, None)
        touched.add(letter)
    for (letter, num), description in descriptions.items():
        key = f"bank_{letter.lower()}"
        if not isinstance(config.get(key), dict):
            config[key] = {"name": letter}
        pads = config[key].get("pads")
        if not isinstance(pads, dict):
            pads = config[key]["pads"] = {}
        pads.pop(str(num), None)
        pads[num] = description
        touched.add(letter)
    for letter in touched:
        entry = config.get(f"bank_{letter.lower()}")
        if not isinstance(entry, dict):
            continue
        entry["pads"] = dict(sorted((entry.get("pads") or {}).items(), key=lambda kv: int(kv[0])))
        songs = len(find(config, bank=letter))
        if songs == 12:
            config[f"bank_{letter.lower()}"] = {"name": SONG_BANK_NAME, "notes": "", "pads": entry["pads"]}
        elif not songs and entry.get("name") == SONG_BANK_NAME:
            entry["name"] = letter
    return config
