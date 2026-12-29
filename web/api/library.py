"""Library browser API."""
import os
import re
import subprocess
import sys
import threading

from flask import Blueprint, jsonify, request, current_app

from jambox_cache import tags_freshness_marker
from jambox_config import LIBRARY_SKIP_DIRS, build_subprocess_env, is_excluded_rel_path, load_tag_db as _config_load_tag_db

library_bp = Blueprint('library', __name__)
AUDIO_EXTS = {'.wav', '.aif', '.aiff', '.mp3', '.flac'}

# Cache the tag database in memory (loaded on first request)
_tag_db_cache = None
_tag_db_marker = None
_tag_db_lock = threading.Lock()


def _library_root():
    return current_app.config['SAMPLE_LIBRARY']


def _walk_library(library_root):
    """``(root, audio file names)`` per folder, without quarantine, trash, long-hold and the rest."""
    for root, dirs, files in os.walk(library_root):
        if root == library_root:
            dirs[:] = [d for d in dirs if d not in LIBRARY_SKIP_DIRS]
        yield root, [f for f in files if os.path.splitext(f)[1].lower() in AUDIO_EXTS]


def _tags_file():
    return current_app.config['TAGS_FILE']


def _parse_limit_arg(name, default, maximum):
    raw_value = request.args.get(name, default)
    try:
        value = int(raw_value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f'{name} must be an integer') from exc
    if value < 1:
        raise ValueError(f'{name} must be >= 1')
    return min(value, maximum)


def _load_tag_db():
    """The live library's tag rows (no quarantine), cached; reloads after any tag DB write."""
    global _tag_db_cache, _tag_db_marker
    tags_file = _tags_file()
    marker = (tags_file, tags_freshness_marker(tags_file))
    with _tag_db_lock:
        if _tag_db_cache is not None and marker == _tag_db_marker:
            return _tag_db_cache
        try:
            payload = _config_load_tag_db(tags_file)
            _tag_db_cache = {path: row for path, row in payload.items() if not is_excluded_rel_path(path)} \
                if isinstance(payload, dict) else {}
            _tag_db_marker = marker
            return _tag_db_cache
        except Exception:
            return {}


def _invalidate_tag_db_cache():
    """Thread-safe cache invalidation (called after smart-retag completes)."""
    global _tag_db_cache, _tag_db_marker
    with _tag_db_lock:
        _tag_db_cache = None
        _tag_db_marker = None


@library_bp.route('/library/browse')
def browse_root():
    return _browse('')


@library_bp.route('/library/browse/<path:subdir>')
def browse_subdir(subdir):
    return _browse(subdir)


def _browse(subdir):
    library_root = _library_root()
    full = os.path.join(library_root, subdir)
    full = os.path.realpath(full)
    if not full.startswith(os.path.realpath(library_root) + os.sep) and full != os.path.realpath(library_root):
        return jsonify({'error': 'Access denied'}), 403
    if not os.path.isdir(full):
        return jsonify({'error': 'Directory not found'}), 404

    dirs = []
    files = []
    try:
        entries = sorted(os.listdir(full))
    except PermissionError:
        return jsonify({'dirs': [], 'files': [], 'path': subdir})

    for name in entries:
        if name.startswith('.') or name.startswith('_'):
            continue
        path = os.path.join(full, name)
        rel = os.path.relpath(path, library_root)
        if os.path.isdir(path):
            # Count audio files inside
            count = sum(1 for _, _, fs in os.walk(path) for f in fs if os.path.splitext(f)[1].lower() in AUDIO_EXTS)
            dirs.append({'name': name, 'path': rel, 'count': count})
        elif os.path.splitext(name)[1].lower() in AUDIO_EXTS:
            files.append({
                'name': name,
                'path': rel,
                'size': os.path.getsize(path),
            })

    # Limit files to 200 to avoid huge responses
    return jsonify({'dirs': dirs, 'files': files[:200], 'path': subdir, 'total_files': len(files)})


@library_bp.route('/library/search')
def search():
    """Semantic search (CLAP) with filename fallback.

    Query params:
        q: search text (min 2 chars), unless type_code / genre / danceable alone
        type_code: optional hard filter (e.g. KIK, BAS, SYN)
        limit: max results (default 30, max 100)
    """
    q = request.args.get('q', '').strip()
    try:
        limit = _parse_limit_arg('limit', 30, 100)
    except ValueError as exc:
        return jsonify({'ok': False, 'error': str(exc)}), 400
    type_code = request.args.get('type_code', '').strip().upper() or None
    genre_filter = request.args.get('genre', '').strip() or None
    danceable_flag = request.args.get('danceable', '').strip()
    want_danceable = danceable_flag in ('1', 'true', 'yes')
    has_facets = bool(type_code or genre_filter or want_danceable)

    if len(q) < 2 and not has_facets:
        return jsonify({'results': [], 'mode': 'none'})

    # Facet-only browse (no CLAP query text)
    if len(q) < 2 and has_facets:
        db = _load_tag_db() or {}
        results = []
        for rel_path, entry in db.items():
            if type_code and entry.get('type_code') != type_code:
                continue
            if genre_filter and entry.get('parent_genre') != genre_filter:
                continue
            if want_danceable and (entry.get('danceability') or 0) < 0.6:
                continue
            d = entry.get('danceability') or 0.0
            results.append({
                'name': os.path.basename(rel_path),
                'path': rel_path,
                'score': round(float(d), 4),
                'type_code': entry.get('type_code', ''),
                'bpm': entry.get('bpm'),
                'key': entry.get('key'),
                'duration': entry.get('duration'),
                'playability': entry.get('playability', ''),
                'parent_genre': entry.get('parent_genre', ''),
                'danceability': entry.get('danceability'),
            })
        results.sort(key=lambda x: (-x['score'], x['path']))
        return jsonify({
            'results': results[:limit],
            'query': q,
            'mode': 'facet',
            'total_matched': len(results),
        })

    # Try CLAP semantic search first
    library_root = _library_root()
    try:
        from clap_engine import EmbeddingStore, embed_text, cosine_similarity
        import numpy as np

        store = EmbeddingStore(library_root)
        if store.count > 0:
            text_emb = embed_text(q)[0]
            matrix = store.load_matrix()
            paths = store.paths_array()
            scores = cosine_similarity(text_emb, matrix)

            db = _load_tag_db() or {}
            results = []
            for i, rel_path in enumerate(paths):
                if not rel_path:
                    continue
                if db and rel_path not in db:
                    continue  # embedded once, but since deleted, moved or quarantined
                entry = db.get(rel_path, {})
                if type_code and entry.get('type_code') != type_code:
                    continue
                if genre_filter and entry.get('parent_genre') != genre_filter:
                    continue
                if want_danceable and (entry.get('danceability') or 0) < 0.6:
                    continue
                results.append({
                    'name': os.path.basename(rel_path),
                    'path': rel_path,
                    'score': round(float(scores[i]), 4),
                    'type_code': entry.get('type_code', ''),
                    'bpm': entry.get('bpm'),
                    'key': entry.get('key'),
                    'duration': entry.get('duration'),
                    'playability': entry.get('playability', ''),
                    'parent_genre': entry.get('parent_genre', ''),
                    'danceability': entry.get('danceability'),
                })

            results.sort(key=lambda x: -x['score'])
            return jsonify({
                'results': results[:limit],
                'query': q,
                'mode': 'clap',
                'total_embedded': store.count,
            })
    except ImportError:
        pass

    # Fallback: filename keyword matching
    words = set(re.findall(r'[a-z]+', q.lower()))
    results = []
    for root, files in _walk_library(library_root):
        for f in files:
            fname_lower = f.lower()
            score = sum(2 for w in words if w in fname_lower)
            dir_lower = root.lower()
            score += sum(1 for w in words if w in dir_lower)
            if score >= 2:
                rel = os.path.relpath(os.path.join(root, f), library_root)
                results.append({'name': f, 'path': rel, 'score': score})
        if len(results) > 500:
            break

    results.sort(key=lambda x: -x['score'])
    return jsonify({'results': results[:limit], 'query': q, 'mode': 'filename'})


@library_bp.route('/library/stats')
def stats():
    """Return library statistics for the dashboard."""
    categories = {}
    total = 0
    library_root = _library_root()
    downloads = current_app.config['DOWNLOADS_PATH']
    for root, files in _walk_library(library_root):
        if files:
            rel = os.path.relpath(root, library_root)
            cat = rel.split(os.sep)[0] if rel != '.' else 'Other'  # top-level folder
            categories[cat] = categories.get(cat, 0) + len(files)
            total += len(files)

    # Check Downloads for pending packs
    pending_packs = 0
    try:
        for item in os.listdir(downloads):
            if any(s in item for s in ['WAV-MASCHiNE', 'WAV-EXPANSION', 'WAV-SONiTUS', 'MULTiFORMAT', 'Prime Loops']):
                marker = os.path.join(downloads, item, '.sp404-ingested')
                if not os.path.exists(marker):
                    pending_packs += 1
    except OSError:
        pending_packs = 0

    # CLAP embedding coverage (the store keeps rows for files that have since left the library)
    db = _load_tag_db()
    clap_embedded = 0
    try:
        from clap_engine import EmbeddingStore
        store = EmbeddingStore(library_root)
        clap_embedded = sum(path in db for path in store.paths_array()) if db else store.count
    except ImportError:
        pass

    # Discogs classification coverage
    discogs_classified = 0
    discogs_danceable = 0
    if db:
        discogs_classified = sum(1 for e in db.values() if e.get('discogs_styles'))
        discogs_danceable = sum(1 for e in db.values() if (e.get('danceability') or 0) > 0.6)

    return jsonify({
        'total': total,
        'categories': categories,
        'pending_packs': pending_packs,
        'clap_embedded': clap_embedded,
        'clap_coverage': round(clap_embedded / max(total, 1) * 100, 1),
        'discogs_classified': discogs_classified,
        'discogs_coverage': round(discogs_classified / max(total, 1) * 100, 1),
        'discogs_danceable': discogs_danceable,
    })


@library_bp.route('/library/tags')
def tag_cloud():
    """Return tag frequency data by spec dimensions."""
    db = _load_tag_db()
    if not db:
        return jsonify({'error': 'No tag database found. Run: python scripts/tag_library.py', 'tags': {}, 'total': 0}), 503

    from collections import Counter
    tag_counts = Counter()
    type_code_counts = Counter()
    vibe_counts = Counter()
    texture_counts = Counter()
    genre_counts = Counter()
    source_counts = Counter()
    energy_counts = Counter()
    playability_counts = Counter()
    bpm_counts = Counter()

    for entry in db.values():
        for t in entry.get('tags', []):
            tag_counts[t] += 1
        tc = entry.get('type_code')
        if tc:
            type_code_counts[tc] += 1
        for v in entry.get('vibe', []):
            vibe_counts[v] += 1
        for t in entry.get('texture', []):
            texture_counts[t] += 1
        for g in entry.get('genre', []):
            genre_counts[g] += 1
        s = entry.get('source')
        if s:
            source_counts[s] += 1
        e = entry.get('energy')
        if e:
            energy_counts[e] += 1
        p = entry.get('playability')
        if p:
            playability_counts[p] += 1
        bpm = entry.get('bpm')
        if bpm:
            bpm_counts[bpm] += 1

    return jsonify({
        'total': len(db),
        'tags': dict(tag_counts.most_common(100)),
        'type_codes': dict(type_code_counts.most_common()),
        'vibes': dict(vibe_counts.most_common()),
        'textures': dict(texture_counts.most_common()),
        'genres': dict(genre_counts.most_common()),
        'sources': dict(source_counts.most_common()),
        'energies': dict(energy_counts.most_common()),
        'playabilities': dict(playability_counts.most_common()),
        'bpms': dict(bpm_counts.most_common(30)),
    })


@library_bp.route('/library/by-tag')
def by_tag():
    """Return files matching filters.

    Supports both flat tags and dimension-specific filters:
      GET /api/library/by-tag?tag=KIK&tag=funk           (flat AND)
      GET /api/library/by-tag?type_code=KIK&vibe=dark    (dimension filters)
    """
    tags = request.args.getlist('tag')
    # Dimension-specific filters
    dim_filters = {}
    for dim in ('type_code', 'vibe', 'texture', 'genre', 'source', 'energy', 'playability'):
        vals = request.args.getlist(dim)
        if vals:
            dim_filters[dim] = set(v.lower() for v in vals)

    # BPM filter (numeric, parsed from "120bpm" or raw "120")
    bpm_filter = None
    bpm_vals = request.args.getlist('bpm')
    if bpm_vals:
        import re
        bpm_nums = []
        for v in bpm_vals:
            m = re.match(r'(\d+)', v)
            if m:
                bpm_nums.append(int(m.group(1)))
        if bpm_nums:
            bpm_filter = bpm_nums

    if not tags and not dim_filters and not bpm_filter:
        return jsonify({'error': 'Provide at least one filter', 'results': []}), 400

    tags_set = set(t.lower() for t in tags) if tags else set()
    try:
        limit = _parse_limit_arg('limit', 100, 500)
    except ValueError as e:
        return jsonify({'error': str(e), 'results': []}), 400

    db = _load_tag_db()
    if not db:
        return jsonify({'error': 'No tag database found', 'results': []}), 503

    results = []
    for rel_path, entry in db.items():
        # Check flat tags (AND)
        if tags_set:
            entry_tags = set(t.lower() for t in entry.get('tags', []))
            if not tags_set.issubset(entry_tags):
                continue

        if bpm_filter:
            try:
                entry_bpm = float(entry.get('bpm', 0))
            except (TypeError, ValueError):
                entry_bpm = 0
            if not entry_bpm or not any(abs(entry_bpm - b) <= 5 for b in bpm_filter):
                continue

        # Check dimension filters (AND across dimensions, OR within)
        match = True
        for dim, vals in dim_filters.items():
            entry_val = entry.get(dim)
            if isinstance(entry_val, list):
                if not vals.intersection(v.lower() for v in entry_val):
                    match = False
                    break
            elif entry_val:
                if entry_val.lower() not in vals:
                    match = False
                    break
            else:
                match = False
                break
        if not match:
            continue

        results.append({
            'name': os.path.basename(rel_path),
            'path': rel_path,
            'tags': entry.get('tags', []),
            'type_code': entry.get('type_code'),
            'vibe': entry.get('vibe', []),
            'texture': entry.get('texture', []),
            'genre': entry.get('genre', []),
            'source': entry.get('source'),
            'energy': entry.get('energy'),
            'playability': entry.get('playability'),
            'bpm': entry.get('bpm'),
            'key': entry.get('key'),
            'duration': entry.get('duration'),
        })
        if len(results) >= limit:
            break

    return jsonify({
        'query_tags': tags,
        'filters': {k: list(v) for k, v in dim_filters.items()},
        'total': len(results),
        'results': results,
    })


# ═══════════════════════════════════════════════════════════
# Smart Retag (LLM-powered tag enrichment)
# ═══════════════════════════════════════════════════════════

from api._helpers import JobTracker, kill_process_tree, new_process_group_kwargs
_retag_tracker = JobTracker(max_age=600)
# Held while starting the subprocess so Stop can't slip between the status
# check and Popen (which would leave an untracked retag running).
_retag_start_lock = threading.Lock()


def _update_retag_job(job_id, **fields):
    _retag_tracker.update(job_id, **fields)


def _get_retag_job(job_id):
    return _retag_tracker.get(job_id)


def _terminate_retag_pid(pid, *, graceful_timeout=5):
    """Terminate a smart-retag process and its children; True once gone."""
    return kill_process_tree(pid, timeout=graceful_timeout)


def _run_smart_retag(job_id, repo_dir, settings, args_list):
    """Background worker for smart retagging."""
    proc = None
    try:
        _update_retag_job(job_id, status="running")
        script = os.path.join(repo_dir, "scripts", "smart_retag.py")
        cmd = [sys.executable, script] + args_list

        with _retag_start_lock:
            if (_get_retag_job(job_id) or {}).get("status") != "running":
                return  # stopped before the process started
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=repo_dir,
                env=build_subprocess_env(settings),
                **new_process_group_kwargs(),
            )
            _update_retag_job(job_id, pid=proc.pid)

        # No timeout: a full retag runs for hours; the Stop route ends it.
        stdout, stderr = proc.communicate()
        return_code = proc.returncode
        import time as _time
        if (_get_retag_job(job_id) or {}).get("status") == "running":
            _update_retag_job(
                job_id,
                stdout=stdout,
                stderr=stderr,
                status="done" if return_code == 0 else "error",
                pid=None,
                finished_at=_time.time(),
            )

        _invalidate_tag_db_cache()

    except Exception as e:
        if proc is not None and proc.pid:
            _terminate_retag_pid(proc.pid)
        import time as _time
        _update_retag_job(job_id, status="error", stderr=str(e), pid=None, finished_at=_time.time())


@library_bp.route('/library/smart-retag', methods=['POST'])
def smart_retag():
    """Trigger LLM-powered smart retagging.

    POST body:
        type_code: filter by type code (e.g., "FX")
        path: filter by path prefix (e.g., "SFX/")
        file: retag a single file
        limit: max samples (default 50)
        force: re-process already enriched (default false)
        dry_run: preview only (default false)
        workers: concurrent smart_retag workers (default from SP404_SMART_RETAG_WORKERS / app config)
    """
    payload = request.get_json(silent=True) or {}

    args_list = []
    if payload.get("type_code"):
        args_list += ["--type", payload["type_code"]]
    if payload.get("path"):
        args_list += ["--path", payload["path"]]
    if payload.get("file"):
        args_list += ["--file", payload["file"]]
    if payload.get("force"):
        args_list.append("--force")
    if payload.get("dry_run"):
        args_list.append("--dry-run")
    limit = payload.get("limit", 50)
    args_list += ["--limit", str(limit)]

    cap = int(current_app.config.get("SMART_RETAG_WORKERS_MAX", 16))
    w = payload.get("workers")
    if w is not None:
        try:
            wn = max(1, min(int(w), cap))
            args_list += ["--workers", str(wn)]
        except (TypeError, ValueError):
            pass
    else:
        cfg_w = current_app.config.get("SMART_RETAG_WORKERS", 3)
        try:
            wn = max(1, min(int(cfg_w), cap))
            args_list += ["--workers", str(wn)]
        except (TypeError, ValueError):
            args_list += ["--workers", str(max(1, min(3, cap)))]

    job_id = _retag_tracker.start_exclusive(
        ("starting", "running"), status="starting", stdout="", stderr="", pid=None)
    if not job_id:
        return jsonify({"ok": False, "error": "A smart retag is already running"}), 409

    repo_dir = current_app.config["REPO_DIR"]
    settings = dict(current_app.config)
    _retag_tracker.start_thread(job_id, _run_smart_retag, job_id, repo_dir, settings, args_list,
                                error_field="stderr")

    return jsonify({"ok": True, "job_id": job_id})


@library_bp.route('/library/smart-retag/<job_id>')
def smart_retag_status(job_id):
    """Poll smart retag job progress."""
    job = _get_retag_job(job_id)
    if not job:
        return jsonify({"ok": False, "error": "Job not found"}), 404
    return jsonify(job)


@library_bp.route('/library/smart-retag/<job_id>/stop', methods=['POST'])
def smart_retag_stop(job_id):
    """Stop a running smart-retag job and verify process termination."""
    job = _retag_tracker.get(job_id)
    if not job:
        return jsonify({"ok": False, "error": "Job not found"}), 404
    status = job.get("status")
    if status not in ("starting", "running"):
        return jsonify({"ok": True, "already_stopped": True, "status": status})

    import time as _time
    with _retag_start_lock:
        # Marking it stopped first makes the worker skip Popen if it hasn't run yet.
        pid = (_retag_tracker.get(job_id) or {}).get("pid")
        _update_retag_job(
            job_id,
            status="error",
            stderr="Stopped by user request",
            pid=None,
            finished_at=_time.time(),
        )
    stopped = _terminate_retag_pid(pid) if pid else True
    return jsonify({"ok": True, "stopped": stopped, "job_id": job_id})
