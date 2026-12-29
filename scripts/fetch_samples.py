#!/usr/bin/env python3
"""
Fetch samples for the SP-404 based on bank_config.yaml.
Search local library TAG DATABASE for matches and stage for SD card.

Usage:
    python scripts/fetch_samples.py              # all banks
    python scripts/fetch_samples.py --bank b     # single bank
    python scripts/fetch_samples.py --bank b --pad 1  # single pad
"""
import os, sys, re, json, argparse, hashlib, random, shutil, time

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_DIR = os.path.dirname(SCRIPT_DIR)
sys.path.insert(0, SCRIPT_DIR)

from jambox_config import (
    get_score_version,
    is_excluded_rel_path,
    resolve_command,
    load_bank_config,
    load_scoring_config,
    load_settings_for_script,
    library_rel_path,
    merge_tag_fields,
)
from jambox_cache import load_score_cache, save_score_cache, score_cache_key, tags_freshness_marker
import song_pads
from wav_utils import convert_and_tag, wav_identity
from tag_vocab import (
    TYPE_CODES as _VOCAB_TYPE_CODES,
    PLAYABILITIES as _VOCAB_PLAYABILITIES,
    GENRE_ALIASES, TEXTURE_ALIASES, VIBE_ALIASES,
    TEXTURES as _VOCAB_TEXTURES,
    VIBES as _VOCAB_VIBES,
    GENRES as _VOCAB_GENRES,
    TYPE_CODE_ALIASES,
    canonical_key,
)
from clap_engine import EmbeddingStore, embed_text, cosine_similarity
from discogs_fetch_bridge import discogs_keyword_tokens
from scoring_engine import (
    score_sample as _unified_score,
    bpm_score as _bpm_score_smooth,
)

# Lazy-initialized module globals. These exist at the module level so tests
# and other modules can still patch them by name (e.g. patch.object(
# fetch_samples, "LIBRARY", ...)). The values are populated on the first
# call to _ensure_settings() from inside a function, deferring the config
# read until it's actually needed. Subsequent calls are no-ops, so test
# patches applied after initialization stay in effect.
SETTINGS = None
SCORING_CONFIG = None
SCORING_WEIGHTS = None
SCORING_VERSION = None
LIBRARY = None
TAGS_FILE = None
CONFIG_PATH = None
STAGING = None
SMPL_DIR = None
FETCH_HISTORY_FILE = None
FETCH_TOP_N = None
FETCH_DETERMINISTIC = None
FETCH_COOLDOWN_SECONDS = None

def _ensure_settings():
    """Populate module-level settings on first access.

    Safe to call from any public function. Only fills globals that are
    still None, so test patches applied before the call (via
    patch.object) are preserved rather than clobbered. Reading config
    defers the expensive work until actually needed; once a field is
    populated subsequent calls are cheap no-ops for it.
    """
    global SETTINGS, SCORING_CONFIG, SCORING_WEIGHTS, SCORING_VERSION
    global LIBRARY, TAGS_FILE, CONFIG_PATH, STAGING, SMPL_DIR
    global FETCH_HISTORY_FILE, FETCH_TOP_N, FETCH_DETERMINISTIC, FETCH_COOLDOWN_SECONDS
    global _WEIGHTS_HASH
    if SETTINGS is None:
        SETTINGS = load_settings_for_script(__file__)
    if SCORING_CONFIG is None:
        SCORING_CONFIG = load_scoring_config()
    if SCORING_WEIGHTS is None:
        SCORING_WEIGHTS = SCORING_CONFIG["weights"]
    if SCORING_VERSION is None:
        SCORING_VERSION = SCORING_CONFIG["score_version"]
    if LIBRARY is None:
        LIBRARY = SETTINGS["SAMPLE_LIBRARY"]
    if TAGS_FILE is None:
        TAGS_FILE = SETTINGS["TAGS_FILE"]
    if CONFIG_PATH is None:
        CONFIG_PATH = SETTINGS["CONFIG_PATH"]
    if STAGING is None:
        STAGING = SETTINGS["STAGING_DIR"]
    if SMPL_DIR is None:
        SMPL_DIR = SETTINGS["SMPL_DIR"]
    if FETCH_HISTORY_FILE is None:
        FETCH_HISTORY_FILE = SETTINGS.get("FETCH_HISTORY_FILE", os.path.join(REPO_DIR, "data", "fetch_history.json"))
    if FETCH_TOP_N is None:
        FETCH_TOP_N = int(SETTINGS.get("FETCH_DIVERSITY_TOP_N", 8) or 8)
    if FETCH_DETERMINISTIC is None:
        FETCH_DETERMINISTIC = str(SETTINGS.get("FETCH_DETERMINISTIC", "0")).strip().lower() in ("1", "true", "yes", "on")
    if FETCH_COOLDOWN_SECONDS is None:
        FETCH_COOLDOWN_SECONDS = int(SETTINGS.get("FETCH_DIVERSITY_COOLDOWN_SECONDS", 6 * 3600) or 21600)
    if _WEIGHTS_HASH is None:
        # Hash the whole scoring config: clap/performance edits change results too.
        _WEIGHTS_HASH = hashlib.md5(
            json.dumps(SCORING_CONFIG, sort_keys=True, default=str).encode()
        ).hexdigest()[:8]

# SD Card Intelligence — performance data for scoring boosts
_PERFORMANCE_PROFILE = None


def _perf_profile_cell(profile, identity):
    """Return mutable stats dict for one WAV content identity (hex sha256)."""
    if not identity:
        return None
    return profile.setdefault(identity, {
        "sessions_seen": 0,
        "bpm_adjustments": [],
        "pattern_hits": 0,
        "avg_velocity": 0.0,
    })


def _parse_pattern_pad_key(key):
    """Pattern keys look like ``E2`` (bank E, pad 2) or ``A10``."""
    if not key or not isinstance(key, str) or len(key) < 2:
        return None, None
    bank = key[0].upper()
    if bank not in "ABCDEFGHIJ":
        return None, None
    try:
        pad_num = int(key[1:])
    except ValueError:
        return None, None
    if not 1 <= pad_num <= 12:
        return None, None
    return bank, pad_num


def _identity_session_bank_pad(banks, bank, pad_num):
    blk = banks.get(bank) or {}
    for p in blk.get("pads", []):
        if int(p.get("pad", -1)) == int(pad_num) and p.get("on_card") and p.get("identity"):
            return p["identity"]
    return None


def _identity_toolkit_pad(toolkit, pad_num):
    for f in toolkit.get("files", []):
        if int(f.get("pad", -1)) == int(pad_num) and f.get("identity"):
            return f["identity"]
    return None


def _identity_bed_pad(bed_context, pad_num):
    name = f"A{int(pad_num):07d}.WAV"
    for f in bed_context.get("files", []):
        if str(f.get("name", "")).upper() == name:
            return f.get("identity")
    return None


def _ingest_card_session(profile, session):
    """Merge one archived card intelligence JSON into ``profile`` keyed by wav identity."""
    sb = session.get("session_banks") or {}
    banks = sb.get("banks") or {}
    toolkit = session.get("toolkit") or {}
    bed = session.get("bed_context") or {}

    # BPM tweaks: C–J from session_banks.adjustments (Bank A omitted — no reliable PAD_INFO).
    for adj in sb.get("adjustments", []):
        bank = str(adj.get("bank", "")).upper()
        try:
            pad_num = int(adj.get("pad", 0))
        except (TypeError, ValueError):
            continue
        if bank == "A":
            continue
        ident = _identity_toolkit_pad(toolkit, pad_num) if bank == "B" else _identity_session_bank_pad(banks, bank, pad_num)
        if adj.get("field") == "bpm" and ident:
            cell = _perf_profile_cell(profile, ident)
            cell["bpm_adjustments"].append({
                "original": adj.get("original"), "user": adj.get("user"),
            })

    # Bank B toolkit adjustments (separate list in session JSON).
    for adj in toolkit.get("adjustments", []):
        if str(adj.get("bank", "")).upper() != "B":
            continue
        try:
            pad_num = int(adj.get("pad", 0))
        except (TypeError, ValueError):
            continue
        ident = _identity_toolkit_pad(toolkit, pad_num)
        if adj.get("field") == "bpm" and ident:
            cell = _perf_profile_cell(profile, ident)
            cell["bpm_adjustments"].append({
                "original": adj.get("original"), "user": adj.get("user"),
            })

    # Pattern favorites: all banks including A (resolve A from bed filenames).
    ptn = sb.get("pattern_usage") or {}
    for item in ptn.get("most_used", []):
        bank, pad_num = _parse_pattern_pad_key(item.get("pad", ""))
        if not bank:
            continue
        if bank == "A":
            ident = _identity_bed_pad(bed, pad_num)
        elif bank == "B":
            ident = _identity_toolkit_pad(toolkit, pad_num)
        else:
            ident = _identity_session_bank_pad(banks, bank, pad_num)
        if not ident:
            continue
        cell = _perf_profile_cell(profile, ident)
        cell["pattern_hits"] += int(item.get("hit_count", 0) or 0)
        cell["avg_velocity"] = max(
            float(cell["avg_velocity"]),
            float(item.get("avg_velocity", 0) or 0),
        )


def _load_performance_profile():
    """Build per-WAV-identity performance profile from ``data/card_sessions/*.json``."""
    global _PERFORMANCE_PROFILE
    if _PERFORMANCE_PROFILE is not None:
        return _PERFORMANCE_PROFILE

    _PERFORMANCE_PROFILE = {}
    sessions_dir = os.path.join(REPO_DIR, "data", "card_sessions")
    if not os.path.isdir(sessions_dir):
        return _PERFORMANCE_PROFILE

    for sess_file in sorted(f for f in os.listdir(sessions_dir) if f.endswith(".json")):
        try:
            with open(os.path.join(sessions_dir, sess_file), encoding="utf-8") as fh:
                session = json.load(fh)
        except (OSError, json.JSONDecodeError):
            continue
        _ingest_card_session(_PERFORMANCE_PROFILE, session)

    return _PERFORMANCE_PROFILE


def _library_rel_path(full_path):
    """Tag DB keys are relative to the sample library root."""
    return library_rel_path(full_path, LIBRARY)


def _persist_sp404_wav_identity(tag_db, rel_path, staged_path):
    """Store SP-404 output identity on the tag row after a successful fetch convert.

    Returns True if the tag row was updated (caller may invalidate score cache).
    """
    ident = wav_identity(staged_path)
    if not ident or not rel_path:
        return False
    entry = tag_db.get(rel_path)
    if not isinstance(entry, dict):
        return False
    if entry.get("sp404_wav_identity") == ident:
        return False
    updated = dict(entry)
    updated["sp404_wav_identity"] = ident
    tag_db[rel_path] = updated
    try:
        merge_tag_fields(TAGS_FILE, {rel_path: {"sp404_wav_identity": ident}})
    except Exception:
        return False
    return True

# ═══════════════════════════════════════════════════════════
# Tag database scoring
# ═══════════════════════════════════════════════════════════

TYPE_CODES = _VOCAB_TYPE_CODES
PLAYABILITY_KEYWORDS = _VOCAB_PLAYABILITIES

STOP_WORDS = {"a", "an", "the", "or", "and", "in", "for", "not", "but", "with", "style", "of"}

# Words already canonical in some dimension are never aliased: "warm",
# "dusty" and "raw" are textures, so the vibe aliases (warm -> comforting,
# ...) must not rewrite them in pad descriptions.
_CANONICAL_WORDS = _VOCAB_TEXTURES | _VOCAB_VIBES | _VOCAB_GENRES
_ALIAS_TABLES = (GENRE_ALIASES, TEXTURE_ALIASES, VIBE_ALIASES)
_MULTIWORD_ALIASES = sorted(
    {k: v for table in _ALIAS_TABLES for k, v in table.items() if " " in k}.items(),
    key=lambda kv: -len(kv[0]),
)


def _canonical_keyword(word):
    if word in _CANONICAL_WORDS:
        return word
    for table in _ALIAS_TABLES:
        if word in table:
            return table[word]
    return word


def _join_multiword_aliases(query):
    """'boom bap' -> 'boom-bap', 'hip hop' -> 'hiphop' before tokenizing."""
    for phrase, canonical in _MULTIWORD_ALIASES:
        query = re.sub(r"(?i)(?<!\S)" + re.escape(phrase) + r"(?!\S)", canonical, query)
    return query

# Populated by _ensure_settings() on first use.
_WEIGHTS_HASH = None

_RELATED_TYPE_CODES_RAW = {
    "KIK": {"DRM"}, "SNR": {"DRM"}, "HAT": {"DRM"}, "CLP": {"DRM", "SNR"},
    "CYM": {"HAT"}, "RIM": {"PRC", "SNR"}, "PRC": {"DRM"},
    "BRK": {"DRM"},
    "SYN": {"PAD", "KEY"}, "PAD": {"SYN", "AMB"}, "KEY": {"SYN"},
    "FX": {"SFX", "RSR"}, "SFX": {"FX"}, "RSR": {"FX"},
    "AMB": {"PAD", "TPE"}, "TPE": {"AMB"},
    "HRN": {"BRS"}, "BRS": {"HRN"},
    "DRM": {"KIK", "SNR", "HAT", "BRK", "PRC"},
}
# Ensure bidirectional: if A relates to B, B relates to A
_RELATED_TYPE_CODES = {}
for tc, relatives in _RELATED_TYPE_CODES_RAW.items():
    _RELATED_TYPE_CODES.setdefault(tc, set()).update(relatives)
    for rel in relatives:
        _RELATED_TYPE_CODES.setdefault(rel, set()).add(tc)


def parse_pad_query(query):
    """Parse a pad description into structured search terms.

    Returns dict with:
      type_code: str or None
      playability: str or None
      bpm: int or None
      key: str or None
      keywords: set of remaining search words
    """
    _ensure_settings()
    query = "" if query is None else str(query)
    words = _join_multiword_aliases(query).strip().split()
    result = {
        "type_code": None,
        "playability": None,
        "bpm": None,
        "key": None,
        "keywords": set(),
    }

    for word in words:
        upper = word.upper()
        lower = word.lower()

        # Type code (always uppercase in pad descriptions). Aliases only
        # apply to all-caps words so lowercase keywords like "bass" or "ska"
        # stay keywords.
        if word == upper and upper in TYPE_CODE_ALIASES and not result["type_code"]:
            canonical, extra = TYPE_CODE_ALIASES[upper]
            result["type_code"] = canonical
            if extra:
                result["keywords"].add(extra)
            continue
        if upper in TYPE_CODES and not result["type_code"]:
            result["type_code"] = upper
            continue

        # Playability
        if lower in PLAYABILITY_KEYWORDS:
            result["playability"] = lower
            continue

        # BPM (e.g., "112bpm" or "120")
        bpm_match = re.match(r"^(\d{2,3})(?:bpm)?$", lower)
        if bpm_match:
            val = int(bpm_match.group(1))
            if 50 <= val <= 250:
                result["bpm"] = val
                continue

        # Musical key (e.g., "Am", "Dm", "F", "Fs")
        key = canonical_key(word) if word[:1] in "ABCDEFG" and lower not in STOP_WORDS else None
        if key:
            result["key"] = key
            continue

        # Regular keyword
        if lower not in STOP_WORDS and len(lower) >= 2:
            result["keywords"].add(lower)

    result["keywords"] = {_canonical_keyword(kw) for kw in result["keywords"]}

    result["energy"] = None
    for kw in result["keywords"]:
        if kw in ("low", "mid", "high"):
            result["energy"] = kw
            result["keywords"].discard(kw)
            break

    return result


def score_from_tags(entry, parsed_query, bank_config):
    """Score a library entry against a parsed pad query using the unified scoring engine.

    Legacy wrapper — delegates to scoring_engine.score_sample() without CLAP similarity.
    Returns a float score on the legacy 0-30+ scale (converted from unified 0-1 range).
    """
    _ensure_settings()
    perf = _load_performance_profile()
    unified, _breakdown = _unified_score(
        entry, parsed_query, bank_config,
        clap_similarity=None,
        performance_profile=perf,
        discogs_tokens_fn=discogs_keyword_tokens,
    )
    # Scale unified 0-1 score to legacy ~0-30 range for backward compatibility
    # with min_score thresholds and cache consumers
    return round(unified * 30, 2)


# ═══════════════════════════════════════════════════════════
# Local library search (tag-database-powered)
# ═══════════════════════════════════════════════════════════

def load_tag_db():
    """Load the tag database."""
    _ensure_settings()
    from jambox_config import load_tag_db as _load
    db = _load(TAGS_FILE)
    if not db:
        print("  WARNING: No tag database found. Run: python scripts/tag_library.py")
    return db


# ---------------------------------------------------------------------------
# CLAP embedding store (lazy singleton)
# ---------------------------------------------------------------------------

_embed_store = None

def _get_embed_store():
    global _embed_store
    if _embed_store is None:
        _embed_store = EmbeddingStore(LIBRARY)
    return _embed_store


def _clap_available():
    """Check if CLAP embeddings exist for this library."""
    store = _get_embed_store()
    return store.count > 0


# ---------------------------------------------------------------------------
# CLAP-powered search and ranking
# ---------------------------------------------------------------------------

import numpy as np


def _build_clap_query_text(parsed, bank_config):
    """Build the text string for CLAP embedding from a parsed pad query.

    Strips out structural tokens (type_code, BPM number, key) and keeps
    the descriptive keywords that carry subjective meaning.
    """
    parts = []
    if parsed["keywords"]:
        parts.extend(sorted(parsed["keywords"]))
    if parsed.get("playability"):
        parts.append(parsed["playability"])
    return " ".join(parts) if parts else "general audio sample"


def rank_library_clap(query, bank_config=None, tag_db=None, used_files=None, limit=12, min_score=0.0):
    """Rank library matches using CLAP embedding similarity.

    Scoring: CLAP cosine similarity (dominant) + BPM/key structural bonuses.
    Type_code and playability act as hard filters when specified in the query.
    Falls back to tag-based scoring if CLAP store is empty.
    """
    _ensure_settings()
    parsed = parse_pad_query(query)
    bank_config = bank_config or {}
    tag_db = tag_db if tag_db is not None else load_tag_db()
    tag_db = tag_db if isinstance(tag_db, dict) else {}
    used_files = used_files or set()

    store = _get_embed_store()
    if store.count == 0:
        return rank_library_matches_legacy(
            query, bank_config=bank_config, tag_db=tag_db,
            used_files=used_files, limit=limit, min_score=int(min_score * 30),
        )

    query_text = _build_clap_query_text(parsed, bank_config)
    text_emb = embed_text(query_text)[0]

    matrix = store.load_matrix()
    paths = store.paths_array()
    scores = cosine_similarity(text_emb, matrix)

    perf = _load_performance_profile()

    results = []
    for i, rel_path in enumerate(paths):
        if not rel_path:
            continue
        entry = tag_db.get(rel_path, {})
        if is_excluded_rel_path(rel_path):
            continue

        full_path = os.path.join(LIBRARY, rel_path)
        if full_path in used_files:
            continue

        # Hard filter: type_code (skip completely wrong types before scoring)
        if parsed["type_code"]:
            entry_tc = entry.get("type_code", "")
            if entry_tc != parsed["type_code"]:
                related = _RELATED_TYPE_CODES.get(parsed["type_code"], set())
                if entry_tc not in related:
                    continue

        # Unified scoring — CLAP similarity as primary signal
        final_score, breakdown = _unified_score(
            entry, parsed, bank_config,
            clap_similarity=float(scores[i]),
            performance_profile=perf,
            discogs_tokens_fn=discogs_keyword_tokens,
        )

        if final_score >= min_score:
            results.append({
                "path": full_path,
                "rel_path": rel_path,
                "score": final_score,
                "clap_sim": round(float(scores[i]), 4),
                "type_code": entry.get("type_code"),
                "playability": entry.get("playability", ""),
                "bpm": entry.get("bpm"),
                "key": entry.get("key"),
                "duration": entry.get("duration", 0) or 0,
            })

    results.sort(key=lambda x: x["score"], reverse=True)
    return results[:limit]


def search_local(query, bank_config, tag_db, used_files, min_score=8, cache_entries=None):
    """Search the local library using CLAP embeddings (primary) or tag DB (fallback).

    Returns (filepath, score) or (None, 0).
    """
    _ensure_settings()
    if _clap_available():
        matches = rank_library_clap(
            query,
            bank_config=bank_config,
            tag_db=tag_db,
            used_files=used_files,
            limit=max(2, FETCH_TOP_N),
            min_score=0.05,
        )
    else:
        matches = rank_library_matches_legacy(
            query,
            bank_config=bank_config,
            tag_db=tag_db,
            used_files=used_files,
            limit=max(2, FETCH_TOP_N),
            min_score=min_score,
            cache_entries=cache_entries,
        )
    if matches:
        picked = choose_diverse_match(matches, deterministic=FETCH_DETERMINISTIC)
        return picked["path"], picked["score"], [picked] + [m for m in matches if m is not picked]
    return None, 0, []


def rank_library_matches(query, bank_config=None, tag_db=None, used_files=None, limit=12, min_score=0, cache_entries=None):
    """Public interface — routes to CLAP or legacy scoring."""
    _ensure_settings()
    if _clap_available():
        clap_min = min_score / 30.0 if min_score > 1 else min_score
        return rank_library_clap(
            query, bank_config=bank_config, tag_db=tag_db,
            used_files=used_files, limit=limit, min_score=clap_min,
        )
    return rank_library_matches_legacy(
        query, bank_config=bank_config, tag_db=tag_db,
        used_files=used_files, limit=limit, min_score=min_score,
        cache_entries=cache_entries,
    )


def rank_library_matches_legacy(query, bank_config=None, tag_db=None, used_files=None, limit=12, min_score=0, cache_entries=None):
    """Legacy tag-based ranking (fallback when no CLAP embeddings exist)."""
    _ensure_settings()
    parsed = parse_pad_query(query)
    bank_config = bank_config or {}
    # The persistent score cache is keyed to the library's tag DB, so only
    # results ranked against that DB may be saved; a caller-supplied dict
    # (eval fixtures, retrieval subsets) gets a throwaway in-memory cache.
    uses_library_db = tag_db is None
    tag_db = tag_db if tag_db is not None else load_tag_db()
    tag_db = tag_db if isinstance(tag_db, dict) else {}
    used_files = used_files or set()

    owns_cache = cache_entries is None
    if owns_cache:
        cache_entries = load_score_cache(LIBRARY) if uses_library_db else {}

    cache_key = score_cache_key(
        parsed,
        bank_config,
        score_version=SCORING_VERSION,
        tags_marker=tags_freshness_marker(TAGS_FILE),
        weights_hash=_WEIGHTS_HASH,
    )
    cached_results = cache_entries.get(cache_key)

    if not isinstance(cached_results, list):
        cached_results = []
        for rel_path, entry in tag_db.items():
            if is_excluded_rel_path(rel_path):
                continue
            full_path = os.path.join(LIBRARY, rel_path)
            score = score_from_tags(entry, parsed, bank_config)
            cached_results.append({
                "path": full_path,
                "rel_path": rel_path,
                "score": score,
                "type_code": entry.get("type_code"),
                "playability": entry.get("playability"),
                "bpm": entry.get("bpm"),
                "key": entry.get("key"),
                "tags": entry.get("tags", []),
                "vibe": entry.get("vibe", []),
                "genre": entry.get("genre", []),
                "texture": entry.get("texture", []),
                "duration": entry.get("duration"),
            })
        cached_results.sort(key=lambda item: item["score"], reverse=True)
        cached_results = cached_results[:200]
        cache_entries[cache_key] = cached_results
        if owns_cache and uses_library_db:
            save_score_cache(LIBRARY, cache_entries)

    filtered = [
        item for item in cached_results
        if item["path"] not in used_files and item["score"] >= min_score
    ]
    return filtered[:limit]


def _load_fetch_history():
    try:
        with open(FETCH_HISTORY_FILE, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError, json.JSONDecodeError):
        return {"last_used": {}}
    if not isinstance(data, dict):
        return {"last_used": {}}
    last_used = data.get("last_used")
    if not isinstance(last_used, dict):
        last_used = {}
    return {"last_used": last_used}


def _save_fetch_history(history):
    try:
        os.makedirs(os.path.dirname(FETCH_HISTORY_FILE), exist_ok=True)
        with open(FETCH_HISTORY_FILE, "w", encoding="utf-8") as handle:
            json.dump(history, handle, indent=2, sort_keys=True)
    except OSError:
        pass


def choose_diverse_match(matches, deterministic=False):
    """Pick from top-N with recency penalties to reduce repetition."""
    _ensure_settings()
    if not matches:
        return None
    top = matches[:max(1, FETCH_TOP_N)]
    if deterministic:
        return top[0]

    now = int(time.time())
    history = _load_fetch_history()
    last_used = history.get("last_used", {})
    weighted = []
    for item in top:
        base = max(float(item.get("score", 0)), 0.1)
        path = item.get("path")
        last_ts = int(last_used.get(path, 0) or 0)
        age = now - last_ts
        cooldown_factor = 1.0 if age >= FETCH_COOLDOWN_SECONDS else max(0.1, age / max(FETCH_COOLDOWN_SECONDS, 1))
        weight = max(0.001, base * cooldown_factor)
        weighted.append((item, weight))

    total_weight = sum(weight for _, weight in weighted)
    if total_weight <= 0:
        return top[0]
    roll = random.uniform(0, total_weight)
    cursor = 0.0
    chosen = top[0]
    for item, weight in weighted:
        cursor += weight
        if roll <= cursor:
            chosen = item
            break

    chosen_path = chosen.get("path")
    if chosen_path:
        last_used[chosen_path] = now
        history["last_used"] = last_used
        _save_fetch_history(history)
    return chosen


def load_config():
    _ensure_settings()
    return load_bank_config(CONFIG_PATH, strict=True)


_PAD_WAV_RE = re.compile(r"([A-J])(\d{7})\.WAV")


def _pad_wav_in_scope(name, bank=None, pad=None):
    """True for a pad WAV name ('B0000003.WAV') inside the bank/pad scope."""
    m = _PAD_WAV_RE.fullmatch(name.upper())
    if not m:
        return False
    if bank and m.group(1) != str(bank).upper():
        return False
    return pad is None or int(m.group(2)) == int(pad)


def clear_staging_wavs(bank=None, pad=None):
    """Remove staged pad WAVs for the targeted scope.

    bank=None, pad=None → every pad WAV (full fetch).
    bank='b'            → Bank B's pad WAVs.
    bank='b', pad=3     → B0000003.WAV.
    """
    _ensure_settings()
    if not os.path.isdir(STAGING):
        return
    for name in os.listdir(STAGING):
        if _pad_wav_in_scope(name, bank, pad):
            os.remove(os.path.join(STAGING, name))


def publish_staging(bank=None, pad=None, keep=()):
    """Make the card template's SMPL folder match staging for the fetched scope.

    Template WAVs for every pad in scope are removed first, so a pad that
    found no match this run ends up empty instead of keeping an old sample.
    Pads in ``keep`` ((BANK, pad): karaoke song pads) are left as they are.
    Returns the number of WAVs published.
    """
    _ensure_settings()
    kept = {f"{letter}{num:07d}.WAV" for letter, num in keep}
    os.makedirs(SMPL_DIR, exist_ok=True)
    for name in os.listdir(SMPL_DIR):
        if _pad_wav_in_scope(name, bank, pad) and name.upper() not in kept:
            os.remove(os.path.join(SMPL_DIR, name))
    published = 0
    if os.path.isdir(STAGING):
        for name in os.listdir(STAGING):
            if _pad_wav_in_scope(name, bank, pad) and name.upper() not in kept:
                shutil.copy2(os.path.join(STAGING, name), os.path.join(SMPL_DIR, name))
                published += 1
    return published


FETCH_CONVERT_ATTEMPTS = 3


def fetch_pad(bank_letter, pad_number, pad_query, bank_config, tag_db, used_files, cache_entries=None):
    """Fetch a sample for one pad. Returns the path to the staged file or None."""
    _ensure_settings()
    sp404_name = f"{bank_letter.upper()}{pad_number:07d}.WAV"
    staged_path = os.path.join(STAGING, sp404_name)

    _path, _score, candidates = search_local(pad_query, bank_config, tag_db, used_files, cache_entries=cache_entries)
    # A file that won't convert (moved, corrupt, ffmpeg hiccup) falls through
    # to the next-ranked candidate instead of leaving the pad empty.
    for candidate in candidates[:FETCH_CONVERT_ATTEMPTS]:
        local_path, score = candidate["path"], candidate["score"]
        print(f"    LOCAL (score={score}): {os.path.relpath(local_path, LIBRARY)}")
        if convert_and_tag(local_path, staged_path, bank_letter.upper(), pad_number):
            used_files.add(local_path)  # mark as used
            rel = _library_rel_path(local_path)
            if rel:
                if _persist_sp404_wav_identity(tag_db, rel, staged_path) and cache_entries is not None:
                    cache_entries.clear()
            return staged_path
        print(f"    Conversion failed")

    if not candidates:
        print(f"    NO MATCH found in local library")
    return None


def require_ffmpeg():
    """Raise before a fetch clears anything when ffmpeg can't be found.

    Every pad conversion needs it. Without it each match failed to convert
    ("Conversion failed"), and publishing the empty staging area then cleared
    the bank's WAVs from the card template.
    """
    _ensure_settings()
    if not resolve_command(SETTINGS["FFMPEG_BIN"]):
        raise RuntimeError("ffmpeg not found (%s): install it or set SP404_FFMPEG" % SETTINGS["FFMPEG_BIN"])


def main():
    _ensure_settings()
    parser = argparse.ArgumentParser(description='Fetch samples for SP-404 banks')
    parser.add_argument('--bank', '-b', help='Single bank letter to fetch (e.g., b)')
    parser.add_argument('--pad', '-p', type=int, help='Single pad number (use with --bank)')
    args = parser.parse_args()
    if args.pad is not None and not args.bank:
        parser.error('--pad requires --bank')
    if args.pad is not None and not 1 <= args.pad <= 12:
        parser.error('--pad must be between 1 and 12')

    try:
        require_ffmpeg()
    except RuntimeError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        sys.exit(1)

    config = load_config()
    kept_songs = song_pads.find(config, bank=args.bank, pad=args.pad)
    os.makedirs(STAGING, exist_ok=True)
    clear_staging_wavs(bank=args.bank, pad=args.pad)

    # Load tag database once
    tag_db = load_tag_db()
    if not tag_db:
        print("WARNING: Tag database is empty. Local matching will be limited.")
        print("Run: python scripts/tag_library.py")

    used_files = set()
    score_cache = load_score_cache(LIBRARY)

    total_fetched = 0
    total_pads = 0
    generated_files = []

    for key, bank_config in config.items():
        if not key.startswith('bank_') or not bank_config:
            continue
        bank_letter = key.split('_')[1]

        if args.bank and bank_letter.lower() != args.bank.lower():
            continue

        pads = bank_config.get('pads', {})
        if not pads:
            continue

        if args.pad:
            pad_query = pads.get(args.pad) or pads.get(str(args.pad))
            if (bank_letter.upper(), args.pad) in kept_songs:
                print(f"  Kept: {pad_query}")
            elif pad_query:
                print(f"\n=== Bank {bank_letter.upper()} Pad {args.pad} ===")
                print(f"  {pad_query}")
                result = fetch_pad(bank_letter, args.pad, pad_query, bank_config, tag_db, used_files, cache_entries=score_cache)
                if result:
                    total_fetched += 1
                    generated_files.append(result)
                total_pads += 1
        else:
            print(f"\n=== Bank {bank_letter.upper()}: {bank_config.get('name', bank_letter)} ===")
            bank_bpm = bank_config.get('bpm', '')
            bank_key = bank_config.get('key', '')
            if bank_bpm or bank_key:
                print(f"    Target: {bank_bpm} BPM, Key: {bank_key}")

            fetched = 0
            valid_pads = 0
            for pad_num, pad_query in pads.items():
                try:
                    pad_num = int(pad_num)
                except (TypeError, ValueError):
                    continue
                if (bank_letter.upper(), pad_num) in kept_songs:
                    print(f"  Pad {pad_num}: kept, {pad_query}")
                    continue
                valid_pads += 1
                print(f"  Pad {pad_num}: {pad_query}")
                result = fetch_pad(bank_letter, pad_num, pad_query, bank_config, tag_db, used_files, cache_entries=score_cache)
                if result:
                    fetched += 1
                    generated_files.append(result)
            print(f"  → {fetched}/{valid_pads} pads filled")
            total_fetched += fetched
            total_pads += valid_pads

    save_score_cache(LIBRARY, score_cache)

    print(f"\n{'='*50}")
    print(f"Total: {total_fetched}/{total_pads} pads filled")
    print(f"Staged in: {STAGING}")

    published = publish_staging(bank=args.bank, pad=args.pad, keep=kept_songs)
    print(f"Published {published} pads to: {SMPL_DIR}")
    if kept_songs:
        print(f"Kept {len(kept_songs)} karaoke song pads")


if __name__ == '__main__':
    main()
