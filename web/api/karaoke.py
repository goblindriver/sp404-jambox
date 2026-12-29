"""Karaoke mode API: prep songs, edit drop sheets, preview, load the karaoke set.

Song packages live in ``KARAOKE_DIR`` (see scripts/karaoke_prep.py). The
Windows deck (deck/karaoke_deck.py) plays the same files at party time; this
blueprint is the kitchen: prep, review, tweak.
"""
import functools
import hashlib
import os
import sys
import tempfile
import threading

from flask import Blueprint, current_app, jsonify, render_template, request, send_file

from api._helpers import JobTracker, json_object_body, normalize_bank

_scripts_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', 'scripts'))
if _scripts_dir not in sys.path:
    sys.path.insert(0, _scripts_dir)

import karaoke_drops  # noqa: E402
import karaoke_lyrics  # noqa: E402
import karaoke_capabilities  # noqa: E402
import song_pads  # noqa: E402

karaoke_bp = Blueprint('karaoke', __name__)

_prep_tracker = JobTracker(max_age=3600)
_prep_lock = threading.Lock()   # one Demucs batch at a time; it saturates the CPU
_card_tracker = JobTracker(max_age=3600)

# Bank layout for karaoke night (A-B internal memory, C onward on the card).
KARAOKE_SET_FIXED = [
    ('a', 'utility/karaoke-drops'),
    ('b', 'genre/weapons-cache'),
    ('c', 'genre/karaoke-metal'),
]
KARAOKE_SET_FILL = ['genre/synth-punk-pogo', 'genre/riot-mode', 'genre/disco-inferno',
                    'genre/funk-muscle', 'genre/electro-sweat', 'genre/neon-rave', 'genre/peak-hour']

AUDIO_FILES = {'backing': 'backing.flac', 'backing_bv': 'backing_bv.flac', 'guide': 'guide.flac'}
UPLOAD_EXTS = {'.flac', '.wav', '.aiff', '.aif', '.mp3', '.m4a', '.ogg'}


def _prep_module():
    import karaoke_prep
    return karaoke_prep


def _root():
    return current_app.config['KARAOKE_DIR']


def _source_roots():
    """Directories a ``file_path`` prep is allowed to read."""
    cfg = current_app.config
    roots = []
    for key in ('KARAOKE_DIR', 'SAMPLE_LIBRARY', 'DOWNLOADS_PATH'):
        value = cfg.get(key)
        if value:
            roots.append(os.path.expanduser(str(value)))
    extra = cfg.get('KARAOKE_SOURCES')
    if extra is None:
        extra = os.environ.get('SP404_KARAOKE_SOURCES', '')
    for part in str(extra).split(os.pathsep):
        part = part.strip()
        if part:
            roots.append(os.path.expanduser(part))
    return roots


def _under_root(path, root):
    real_root = os.path.realpath(root)
    real_path = os.path.realpath(path)
    if real_path == real_root:
        return True
    prefix = real_root if real_root.endswith(os.sep) else real_root + os.sep
    return real_path.startswith(prefix)


def resolve_source_file(file_path):
    """Real path of an audio file under a configured root.

    Raises ValueError, PermissionError (outside every root), or FileNotFoundError.
    A path that realpaths back inside a root is allowed. A symlink that
    realpaths out is not.
    """
    if not isinstance(file_path, str) or not file_path.strip():
        raise ValueError('file_path required')
    expanded = os.path.expanduser(file_path.strip())
    if not any(_under_root(expanded, root) for root in _source_roots()):
        raise PermissionError('file_path is outside the karaoke source roots')
    real = os.path.realpath(expanded)
    if not os.path.isfile(real):
        raise FileNotFoundError(file_path)
    return real


def _store_upload(stream, ext):
    """Stream an upload to ``KARAOKE_DIR/_sources/<sha256[:16]><ext>``.

    The hash is computed while writing, so the bytes are not held twice.
    """
    sources = os.path.join(_root(), '_sources')
    os.makedirs(sources, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.', suffix='.partial', dir=sources)
    hasher = hashlib.sha256()
    replaced = False
    try:
        with os.fdopen(fd, 'wb') as out:
            while True:
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                hasher.update(chunk)
                out.write(chunk)
        dest = os.path.join(sources, hasher.hexdigest()[:16] + ext)
        os.replace(tmp, dest)
        replaced = True
        return dest
    finally:
        if not replaced:
            try:
                os.remove(tmp)
            except OSError:
                pass


def _song_dir(name):
    """Resolve a song folder name inside KARAOKE_DIR, refusing traversal."""
    if not name or name.startswith('.') or name.startswith('_') or '/' in name or '\\' in name:
        raise ValueError('invalid song')
    root = os.path.realpath(_root())
    path = os.path.realpath(os.path.join(root, name))
    if os.path.dirname(path) != root or not os.path.isfile(os.path.join(path, 'song.json')):
        raise FileNotFoundError(name)
    return path


def _read_song(name):
    path = _song_dir(name)
    data = _prep_module().load_song_json(path) or {}
    return path, data


def _get_plex():
    from api.music import _get_plex as music_plex
    return music_plex()


def _tool_status(cap):
    kp = _prep_module()
    return {
        'demucs': cap['separate']['demucs'],
        'librosa': cap['extras']['librosa'],
        'plex': cap['sources']['plex'],
        # Config floor (SP404_KARAOKE_BACKEND), not the probe's UI default.
        'karaoke_gen': cap['separate']['karaoke_gen'],
        'backend': kp.KARAOKE_BACKEND,
        # Configured, not checked: lane.free() goes over ssh, too slow for a status poll.
        'remote_lane': cap['separate']['remote_lane'],
        'ytdlp': cap['extras']['ytdlp'],
    }


# ── Read ─────────────────────────────────────────────────────────────

@karaoke_bp.route('/karaoke/status')
def status():
    cap = karaoke_capabilities.capabilities(plex=_get_plex() is not None)
    songs = _prep_module().rebuild_index(_root()) if os.path.isdir(_root()) else []
    return jsonify({
        'ok': True,
        'karaoke_dir': _root(),
        'songs': len(songs),
        'tools': _tool_status(cap),
        'capabilities': cap,
        'drop_pads': karaoke_drops.DROP_PADS,
        'drop_bank': karaoke_drops.DROP_BANK,
    })


@karaoke_bp.route('/karaoke/songs')
def songs():
    return jsonify({'ok': True, 'songs': _prep_module().rebuild_index(_root())})


@karaoke_bp.route('/karaoke/song/<name>')
def song(name):
    try:
        path, data = _read_song(name)
    except (ValueError, FileNotFoundError):
        return jsonify({'ok': False, 'error': 'Song not found'}), 404
    lines = []
    lrc = os.path.join(path, 'lyrics.lrc')
    if os.path.isfile(lrc):
        with open(lrc, encoding='utf-8', errors='replace') as fh:
            lines = [{'t': ln.t, 'text': ln.text} for ln in karaoke_lyrics.parse_lrc(fh.read())]
    plain = None
    txt = os.path.join(path, 'lyrics.txt')
    if not lines and os.path.isfile(txt):
        with open(txt, encoding='utf-8', errors='replace') as fh:
            plain = fh.read()
    return jsonify({
        'ok': True,
        'dir': name,
        'song': data,
        'lyrics': lines,
        'plain_lyrics': plain,
        'has_guide': os.path.isfile(os.path.join(path, 'guide.flac')),
        'has_backing_bv': os.path.isfile(os.path.join(path, 'backing_bv.flac')),
        'has_cover': os.path.isfile(os.path.join(path, 'cover.jpg')),
        'has_video': bool(data.get('video')) and os.path.isfile(os.path.join(path, data['video'].get('file') or '')),
    })


@karaoke_bp.route('/karaoke/audio/<name>/<kind>')
def audio(name, kind):
    if kind not in AUDIO_FILES:
        return jsonify({'ok': False, 'error': 'unknown stem'}), 404
    try:
        path = _song_dir(name)
    except (ValueError, FileNotFoundError):
        return jsonify({'ok': False, 'error': 'Song not found'}), 404
    f = os.path.join(path, AUDIO_FILES[kind])
    if not os.path.isfile(f):
        return jsonify({'ok': False, 'error': 'Audio not found'}), 404
    return send_file(f, mimetype='audio/flac', conditional=True)


@karaoke_bp.route('/karaoke/cover/<name>')
def cover(name):
    try:
        path = _song_dir(name)
    except (ValueError, FileNotFoundError):
        return jsonify({'ok': False, 'error': 'Song not found'}), 404
    f = os.path.join(path, 'cover.jpg')
    if not os.path.isfile(f):
        return jsonify({'ok': False, 'error': 'No cover'}), 404
    return send_file(f, mimetype='image/jpeg', max_age=3600)


@karaoke_bp.route('/karaoke/playlists')
def playlists():
    plex = _get_plex()
    if plex is None:
        return jsonify({'ok': False, 'error': 'Plex not available', 'playlists': []}), 503
    return jsonify({'ok': True, 'playlists': plex.playlists()})


# ── Drop sheets ──────────────────────────────────────────────────────

@karaoke_bp.route('/karaoke/song/<name>/drops', methods=['PUT'])
def save_drops(name):
    """Save a hand-edited drop sheet. Locks it so re-prep won't overwrite."""
    try:
        path, data = _read_song(name)
    except (ValueError, FileNotFoundError):
        return jsonify({'ok': False, 'error': 'Song not found'}), 404
    try:
        body = json_object_body()
        drops = karaoke_drops.validate_drops(body.get('drops'))
    except ValueError as exc:
        return jsonify({'ok': False, 'error': str(exc)}), 400
    data['drops'] = drops
    data['drops_locked'] = bool(body.get('locked', True))
    if body.get('preset') is not None:
        data['preset'] = body.get('preset') or None
    _prep_module().write_json(os.path.join(path, 'song.json'), data)
    return jsonify({'ok': True, 'drops': drops, 'drops_locked': data['drops_locked']})


@karaoke_bp.route('/karaoke/song/<name>/mix', methods=['PUT'])
def save_mix(name):
    """Remember which mix to sing to. Does not touch the drop sheet."""
    try:
        path, data = _read_song(name)
    except (ValueError, FileNotFoundError):
        return jsonify({'ok': False, 'error': 'Song not found'}), 404
    try:
        body = json_object_body()
    except ValueError as exc:
        return jsonify({'ok': False, 'error': str(exc)}), 400
    mix = body.get('mix')
    if mix not in ('bv', 'dry'):
        return jsonify({'ok': False, 'error': 'mix must be bv or dry'}), 400
    if mix == 'bv' and not os.path.isfile(os.path.join(path, 'backing_bv.flac')):
        return jsonify({'ok': False, 'error': 'No backing-vocal mix for this song'}), 400
    data['mix'] = mix
    _prep_module().write_json(os.path.join(path, 'song.json'), data)
    return jsonify({'ok': True, 'mix': mix, 'drops_locked': data.get('drops_locked', False)})


@karaoke_bp.route('/karaoke/song/<name>/redraft', methods=['POST'])
def redraft(name):
    """Throw away edits and re-draft the drop sheet from the song's structure."""
    try:
        path, data = _read_song(name)
    except (ValueError, FileNotFoundError):
        return jsonify({'ok': False, 'error': 'Song not found'}), 404
    lines = []
    lrc = os.path.join(path, 'lyrics.lrc')
    if os.path.isfile(lrc):
        with open(lrc, encoding='utf-8', errors='replace') as fh:
            lines = karaoke_lyrics.parse_lrc(fh.read())
    sung = [ln.t for ln in lines if ln.text.strip()]
    data['drops'] = karaoke_drops.draft_drop_sheet(
        duration_s=data.get('duration_s'), bpm=data.get('bpm'),
        first_beat_s=data.get('beat_offset_s'),
        choruses=[tuple(c) for c in data.get('choruses') or []],
        first_vocal_s=sung[0] if sung else None, last_vocal_s=sung[-1] if sung else None,
        energy=data.get('energy'))
    data['drops_locked'] = False
    _prep_module().write_json(os.path.join(path, 'song.json'), data)
    return jsonify({'ok': True, 'drops': data['drops'], 'drops_locked': False})


# ── Prep jobs ────────────────────────────────────────────────────────

def prep_job_status(done, failed):
    """What a finished batch is. An empty batch is ``done``; the route already
    refuses that before the thread starts. A raised exception from ``prep_batch``
    itself stays ``error`` and does not come through here."""
    if failed and done:
        return "partial"
    if failed:
        return "error"
    return "done"


def _run_prep(app, job_id, tracks, opts):
    with app.app_context():
        kp = _prep_module()
        root = _root()
        if not _prep_lock.acquire(blocking=False):
            _prep_tracker.update(job_id, status='error', error='Another karaoke prep is running')
            return
        try:
            log, counts, counts_lock = [], {'started': 0, 'done': 0, 'failed': 0, 'videos': 0}, threading.Lock()
            lane = (kp.RemoteLane(kp.KARAOKE_REMOTE_HOST)
                    if kp.KARAOKE_REMOTE_HOST and opts['backend'] == 'karaoke-gen'
                    and not opts['video_only'] else None)

            # Both lanes call these from their own threads.
            def on_start(meta, where):
                label = f"{meta.get('artist') or '?'} - {meta.get('title') or '?'}"
                with counts_lock:
                    index = counts['started']
                    counts['started'] += 1
                _prep_tracker.update(job_id, status='running', current=f"{label} ({where})", index=index)

            def on_done(meta, error):
                with counts_lock:
                    counts['failed' if error else 'done'] += 1
                    done, failed = counts['done'], counts['failed']
                _prep_tracker.update(job_id, done=done, failed=failed, log=log[-40:])

            def on_video(meta, video, error):
                with counts_lock:
                    counts['videos'] += 1 if video else 0
                    videos = counts['videos']
                _prep_tracker.update(job_id, videos=videos, log=log[-40:])

            # Songs run on the remote GPU lane and this machine at once; a song the
            # lane yields to a game is re-queued (see karaoke_prep.prep_batch).
            done, failed = kp.prep_batch(
                tracks, lane=lane, on_start=on_start, on_done=on_done, log=log.append,
                videos=opts['videos'], revideo=opts['revideo'], video_only=opts['video_only'],
                on_video=on_video,
                out_root=root, model=opts['model'], refresh=opts['refresh'],
                force=opts['force'], online=True, backend=opts['backend'])
            kp.rebuild_index(root)
            status = prep_job_status(done, failed)
            fields = {'status': status, 'current': None, 'done': done, 'failed': failed}
            if failed:
                fields['error'] = '%d %s failed' % (failed, 'song' if failed == 1 else 'songs')
            _prep_tracker.update(job_id, **fields)
        except Exception as exc:
            _prep_tracker.update(job_id, status='error', error=str(exc))
        finally:
            _prep_lock.release()


def _checked_opts(model, videos, revideo, refresh, force):
    """``(opts, error_response)``. ``error_response`` is ``(body, status)`` or None."""
    cap = karaoke_capabilities.capabilities()
    chosen = model or cap['separate']['default']
    refusal = karaoke_capabilities.reject_prep(cap, chosen, videos)
    if refusal:
        return None, (jsonify({'ok': False, 'error': refusal}), 400)
    return {
        'backend': 'karaoke-gen' if chosen == 'karaoke-gen' else 'demucs',
        'model': 'htdemucs' if chosen == 'karaoke-gen' else chosen,
        'refresh': bool(refresh),
        'force': bool(force),
        'videos': bool(videos),
        'revideo': bool(revideo),
        'video_only': False,
    }, None


def _queue_prep(tracks, opts):
    if not tracks:
        return jsonify({'ok': False, 'error': 'No tracks to prep'}), 400
    job_id = _prep_tracker.create(status='queued', total=len(tracks), done=0, failed=0, log=[])
    app = current_app._get_current_object()
    threading.Thread(target=_run_prep, args=(app, job_id, tracks, opts), daemon=True).start()
    return jsonify({'ok': True, 'job_id': job_id, 'total': len(tracks)})


def _form_flag(name):
    return request.form.get(name, '').strip().lower() in ('1', 'true', 'on', 'yes')


def _clean(value):
    if not isinstance(value, str):
        return None
    return value.strip() or None


@karaoke_bp.route('/karaoke/upload', methods=['POST'])
def upload():
    """Multipart ``file`` plus optional artist, title, album, model, videos.

    The file is stored under ``KARAOKE_DIR/_sources`` and prepped like a local file.
    """
    if _prep_lock.locked():
        return jsonify({'ok': False, 'error': 'A karaoke prep job is already running'}), 409
    opts, err = _checked_opts(
        (request.form.get('model') or '').strip() or None,
        _form_flag('videos') or _form_flag('revideo'),
        _form_flag('revideo'),
        _form_flag('refresh'),
        _form_flag('force'),
    )
    if err:
        return err
    upload_file = request.files.get('file')
    if upload_file is None or not upload_file.filename:
        return jsonify({'ok': False, 'error': 'file required'}), 400
    ext = os.path.splitext(upload_file.filename)[1].lower()
    if ext not in UPLOAD_EXTS:
        return jsonify({'ok': False, 'error': 'file must be flac, wav, aiff, mp3, m4a, or ogg'}), 400
    path = _store_upload(upload_file.stream, ext)
    artist = _clean(request.form.get('artist'))
    title = _clean(request.form.get('title'))
    album = _clean(request.form.get('album'))
    track = {'file_path': path, 'artist': artist, 'title': title, 'album': album, 'source_kind': 'upload'}
    return _queue_prep([track], opts)


@karaoke_bp.route('/karaoke/prep', methods=['POST'])
def prep():
    """Start a prep job. Body: one of {playlist}, {track_id}, {track_ids: []},
    {file_path} (under KARAOKE_DIR, the sample library, downloads, or
    SP404_KARAOKE_SOURCES), or {dir} (re-prep). Optional model
    ('karaoke-gen'|'htdemucs'|'htdemucs_ft'), refresh, force, videos, revideo,
    and artist/title/album for a file_path."""
    try:
        body = json_object_body()
    except ValueError as exc:
        return jsonify({'ok': False, 'error': str(exc)}), 400
    if _prep_lock.locked():
        return jsonify({'ok': False, 'error': 'A karaoke prep job is already running'}), 409
    videos = bool(body.get('videos') or body.get('revideo'))
    opts, err = _checked_opts(body.get('model') or None, videos, bool(body.get('revideo')),
                              bool(body.get('refresh')), bool(body.get('force')))
    if err:
        return err

    tracks = []
    if body.get('dir'):
        try:
            _, data = _read_song(str(body['dir']))
        except (ValueError, FileNotFoundError):
            return jsonify({'ok': False, 'error': 'Song not found'}), 404
        kind = data.get('source_kind')
        if kind not in ('file', 'upload', 'plex'):
            kind = 'plex' if data.get('plex_id') else 'file'
        tracks = [{'file_path': data.get('source_path'), 'artist': data.get('artist'),
                   'title': data.get('title'), 'album': data.get('album'), 'id': data.get('plex_id'),
                   'moods': data.get('moods'), 'styles': data.get('styles'),
                   'duration_s': data.get('duration_s'), 'source_kind': kind}]
        # Video button: the song is prepped, so skip prep and the lanes (its source may be offline).
        opts['video_only'] = opts['revideo'] and not opts['force'] and not opts['refresh']
        if not opts['force'] and not opts['revideo']:
            opts['refresh'] = True
    elif body.get('file_path'):
        try:
            path = resolve_source_file(body.get('file_path'))
        except PermissionError as exc:
            return jsonify({'ok': False, 'error': str(exc)}), 403
        except FileNotFoundError:
            return jsonify({'ok': False, 'error': 'Audio not found'}), 404
        except ValueError as exc:
            return jsonify({'ok': False, 'error': str(exc)}), 400
        tracks = [{'file_path': path,
                   'artist': _clean(body.get('artist')),
                   'title': _clean(body.get('title')),
                   'album': _clean(body.get('album')),
                   'source_kind': 'file'}]
    else:
        plex = _get_plex()
        if plex is None:
            return jsonify({'ok': False, 'error': 'Plex not available'}), 503
        if body.get('playlist'):
            items = plex.playlist_tracks(body['playlist'])
            if items is None:
                return jsonify({'ok': False, 'error': f"No playlist {body['playlist']!r}"}), 404
            ids = [it['id'] for it in items]
        else:
            ids = body.get('track_ids') or ([body['track_id']] if body.get('track_id') else [])
        for tid in ids[:200]:
            try:
                t = plex.track(int(tid))
            except (TypeError, ValueError):
                t = None
            if t:
                tracks.append(dict(t, source_kind='plex'))
    return _queue_prep(tracks, opts)


@karaoke_bp.route('/karaoke/prep-status/<job_id>')
def prep_status(job_id):
    job = _prep_tracker.get(job_id)
    if not job:
        return jsonify({'ok': False, 'error': 'Job not found'}), 404
    return jsonify({'ok': True, **job})


# ── Songs on the 404 ─────────────────────────────────────────────────

CARD_LAYOUTS = ('strips', 'pads')   # a row of 4 pads per song, or one pad per song


def _card_module():
    import karaoke_card
    return karaoke_card


def _config_path():
    import preset_utils
    return current_app.config.get('CONFIG_PATH') or preset_utils.CONFIG_PATH


def _smpl_dir():
    return current_app.config.get('SMPL_DIR') or _card_module().SETTINGS['SMPL_DIR']


def pad_range(pads):
    """``C1-4, D1`` for ``[('C', 1), ('C', 2), ('C', 3), ('C', 4), ('D', 1)]``."""
    runs = []
    for bank, num in sorted(pads):
        if runs and runs[-1][0] == bank and runs[-1][2] == num - 1:
            runs[-1][2] = num
        else:
            runs.append([bank, num, num])
    return ', '.join(f'{b}{a}' if a == z else f'{b}{a}-{z}' for b, a, z in runs)


def songs_on_card():
    """The songs bank_config.yaml puts on pads, in pad order.

    ``built`` is False when a pad's WAV is missing from the card template.
    """
    pads = song_pads.find(_card_module().read_config(_config_path()))
    by_song = {}
    for at in sorted(pads):
        by_song.setdefault(pads[at].dir, []).append(at)
    songs = []
    for name, places in by_song.items():
        try:
            _path, data = _read_song(name)
        except (ValueError, FileNotFoundError):
            data = {}
        artist, _sep, title = name.partition(' - ')
        songs.append({
            'dir': name,
            'artist': data.get('artist') or artist,
            'title': data.get('title') or title or name,
            # audio_analysis writes sharps as "Gs"
            'key': (data.get('key') or '').replace('s', '#'),
            'bpm': pads[places[0]].bpm,
            'duration_s': data.get('duration_s'),
            'bank': places[0][0],
            'pads': pad_range(places),
            'parts': [{'pad': f'{b}{n}', 'part': pads[(b, n)].part} for b, n in places],
            'built': all(os.path.isfile(os.path.join(_smpl_dir(), f'{b}{n:07d}.WAV')) for b, n in places),
        })
    return songs


def _card_request():
    """``(song folder names, BANK, layout)`` from the request body."""
    body = json_object_body()
    names = body.get('songs')
    if not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names):
        raise ValueError('Pick at least one song')
    layout = body.get('layout') or 'strips'
    if layout not in CARD_LAYOUTS:
        raise ValueError(f'layout must be one of {CARD_LAYOUTS}')
    bank = normalize_bank(body.get('bank') or 'c').upper()
    if bank in 'AB':
        raise ValueError("Banks A and B are the 404's internal memory; songs go on C to J")
    names = list(dict.fromkeys(names))
    for name in names:
        _song_dir(name)
    return names, bank, layout


def _plan_card(names, bank, layout):
    """Where each song goes, and what that takes off the card. Writes nothing."""
    kc = _card_module()
    if layout == 'strips':
        places = [[(b, first + i) for i in range(4)] for b, first in kc.strip_rows(len(names), bank)]
    elif len(names) > 12:
        raise ValueError(f"{len(names)} songs won't fit in one bank (12)")
    else:
        places = [[(bank, i + 1)] for i in range(len(names))]
    config = kc.read_config(_config_path())
    old_songs = song_pads.find(config)
    taken = {at for pads in places for at in pads}
    replaces = {}
    for b, num in sorted(taken):
        entry = config.get(f'bank_{b.lower()}') or {}
        pads = entry.get('pads') or {}
        if (pads.get(num) or pads.get(str(num))) and (b, num) not in old_songs:
            replaces.setdefault(b, {'bank': b, 'name': entry.get('name') or '', 'pads': 0})['pads'] += 1
    return {
        'songs': [{'dir': name, 'pads': pad_range(pads)} for name, pads in zip(names, places)],
        'replaces': list(replaces.values()),
        'cleared': pad_range(set(old_songs) - taken),
    }


@karaoke_bp.route('/karaoke/card')
def card():
    try:
        return jsonify({'ok': True, 'songs': songs_on_card()})
    except ValueError as exc:
        return jsonify({'ok': False, 'error': str(exc)}), 500


@karaoke_bp.route('/karaoke/card/plan', methods=['POST'])
def card_plan():
    """Preview a card build. Body: {songs: [folder names], bank: C-J, layout: 'strips'|'pads'}."""
    try:
        return jsonify({'ok': True, **_plan_card(*_card_request())})
    except FileNotFoundError as exc:
        return jsonify({'ok': False, 'error': f'Song not found: {exc}'}), 404
    except ValueError as exc:
        return jsonify({'ok': False, 'error': str(exc)}), 400


def _run_card(app, job_id, names, bank, layout):
    from api import pipeline
    with app.app_context():
        # Fetch writes the same card template and reads the same bank config.
        if not pipeline._FETCH_LOCK.acquire(blocking=False):
            _card_tracker.finish(job_id, 'error', error='A fetch is running; try again when it finishes')
            return
        try:
            _card_tracker.update(job_id, status='running')
            kc = _card_module()
            log = []

            def note(line):
                log.append(line)
                _card_tracker.update(job_id, log=log[-40:])

            def on_song(index, song):
                _card_tracker.update(job_id, index=index,
                                     current=f"{song.get('artist') or '?'} - {song.get('title') or '?'}")

            build = kc.build_strips if layout == 'strips' else kc.build
            build(_root(), bank, names=names, smpl_dir=_smpl_dir(), config_path=_config_path(), replace=True,
                  convert=functools.partial(kc.pcm_s16, ffmpeg=current_app.config.get('FFMPEG_BIN')),
                  on_song=on_song, log=note)
            _card_tracker.finish(job_id, 'done', current=None, index=len(names))
        finally:
            pipeline._FETCH_LOCK.release()


@karaoke_bp.route('/karaoke/card', methods=['POST'])
def build_card():
    """Put songs on card-template pads (same body as /karaoke/card/plan). Replaces the
    songs already there; the rest of the card stays. Then Export copies it to the 404."""
    from api import pipeline
    from jambox_config import resolve_command
    try:
        names, bank, layout = _card_request()
        _plan_card(names, bank, layout)
    except FileNotFoundError as exc:
        return jsonify({'ok': False, 'error': f'Song not found: {exc}'}), 404
    except ValueError as exc:
        return jsonify({'ok': False, 'error': str(exc)}), 400
    ffmpeg = current_app.config.get('FFMPEG_BIN') or _card_module().SETTINGS['FFMPEG_BIN']
    if not resolve_command(ffmpeg):
        return jsonify({'ok': False, 'error': f'ffmpeg not found ({ffmpeg}): install it or set SP404_FFMPEG'}), 503
    job_id = None if pipeline.fetch_running() else _card_tracker.start_exclusive(
        ('queued', 'running'), status='queued', total=len(names), index=0, current=None, log=[])
    if not job_id:
        return jsonify({'ok': False, 'error': 'A fetch or card build is already running'}), 409
    _card_tracker.start_thread(job_id, _run_card, current_app._get_current_object(), job_id, names, bank, layout)
    return jsonify({'ok': True, 'job_id': job_id, 'total': len(names)})


@karaoke_bp.route('/karaoke/card-status/<job_id>')
def card_status(job_id):
    job = _card_tracker.get(job_id)
    if not job:
        return jsonify({'ok': False, 'error': 'Job not found'}), 404
    return jsonify({'ok': True, **job})


@karaoke_bp.route('/karaoke/songbook')
def songbook():
    """A page to print: every song on the card by artist, with its pads."""
    songs = songs_on_card()
    return render_template('songbook.html',
                           songs=sorted(songs, key=lambda s: (s['artist'].lower(), s['title'].lower())),
                           strips=any(len(s['parts']) > 1 for s in songs))


# ── Karaoke set ──────────────────────────────────────────────────────

def plan_karaoke_set(song_presets, song_banks=()):
    """Banks for karaoke night: A drops, B weapons, C metal, then D-J from the
    presets the prepped songs suggest (most common first), topped up with
    dance-floor defaults. Banks in ``song_banks`` hold karaoke songs and are
    left out. Returns [(bank_letter, preset_ref), ...]."""
    from collections import Counter
    plan = [(bank, ref) for bank, ref in KARAOKE_SET_FIXED if bank not in song_banks]
    displaced = [ref for bank, ref in KARAOKE_SET_FIXED if bank in song_banks]
    used = {ref for _, ref in plan}
    taken = {bank for bank, _ in KARAOKE_SET_FIXED} | set(song_banks)
    free = [bank for bank in 'abcdefghij' if bank not in taken]
    ranked = [ref for ref, _ in Counter(p for p in song_presets if p).most_common()]
    for ref in displaced + ranked + KARAOKE_SET_FILL:
        if not free:
            break
        if ref not in used:
            plan.append((free.pop(0), ref))
            used.add(ref)
    return plan


def _song_banks(config_path):
    """Bank letters (lowercase, sorted) that hold karaoke songs."""
    from jambox_config import load_bank_config
    return sorted({bank.lower() for bank, _pad in song_pads.find(load_bank_config(config_path))})


@karaoke_bp.route('/karaoke/set-plan')
def set_plan():
    import preset_utils as pu
    songs = _prep_module().rebuild_index(_root())
    keep = _song_banks(pu.CONFIG_PATH)
    return jsonify({'ok': True, 'song_banks': keep,
                    'plan': [{'bank': b, 'preset': r}
                             for b, r in plan_karaoke_set([s.get('preset') for s in songs], keep)]})


@karaoke_bp.route('/karaoke/load-set', methods=['POST'])
def load_set():
    """Load the karaoke-night banks into bank_config.yaml (then Fetch All + Export).

    The current file is copied once, beside itself, before the first bank is
    written. A failed copy writes nothing. Banks with karaoke songs are kept.
    """
    import preset_utils as pu
    try:
        backup = song_pads.backup_config(pu.CONFIG_PATH)
    except OSError as exc:
        return jsonify({'ok': False, 'error': f'Could not back up bank config: {exc}',
                        'backup': None}), 500
    songs = _prep_module().rebuild_index(_root())
    loaded, errors = [], []
    keep = _song_banks(pu.CONFIG_PATH)
    for bank, ref in plan_karaoke_set([s.get('preset') for s in songs], keep):
        try:
            result = pu.load_preset_to_bank(ref, bank)
            loaded.append({'bank': bank, 'preset': ref, 'name': result.get('name')})
        except Exception as exc:
            errors.append({'bank': bank, 'preset': ref, 'error': str(exc)})
    return jsonify({'ok': not errors, 'loaded': loaded, 'errors': errors, 'backup': backup,
                    'song_banks': keep})
