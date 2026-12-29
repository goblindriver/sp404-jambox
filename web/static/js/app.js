/* SP-404 JAMBOX — Main Application */

const state = {
    banks: [],
    currentBank: null,
    selectedPad: null,
    playingPad: null,
    fetchJobId: null,
    sidebarOpen: false,
    libraryPath: '',
    sdMounted: false,
    vibeJobRunning: false,
    pipelineJobRunning: false,
};

const audio = document.getElementById('audio-player');

// ── HTML escaping ──
// Every value interpolated into an html`` template is escaped unless it is
// itself an html`` result (or wrapped with raw()). Assign the result straight
// to innerHTML; never build markup with plain template strings.
class SafeHtml {
    constructor(value) {
        this.value = value;
    }
    toString() {
        return this.value;
    }
}

function escapeHtml(value) {
    return String(value ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

/** Mark a trusted, already-built HTML fragment so html`` does not escape it. */
function raw(str) {
    return str instanceof SafeHtml ? str : new SafeHtml(String(str ?? ''));
}

function htmlValue(value) {
    if (value === null || value === undefined) return '';
    if (value instanceof SafeHtml) return value.value;
    if (Array.isArray(value)) return value.map(htmlValue).join('');
    return escapeHtml(value);
}

/** Tagged template: escapes every interpolated value; nests without double-escaping. */
function html(strings, ...values) {
    let out = strings[0];
    for (let i = 0; i < values.length; i++) {
        out += htmlValue(values[i]) + strings[i + 1];
    }
    return new SafeHtml(out);
}

/** Join fragments with a separator; plain strings among them are escaped. */
function joinHtml(items, separator = '') {
    return raw(items.map(htmlValue).join(htmlValue(separator)));
}

/** Only allow same-origin paths and http(s) URLs in src attributes. */
function safeUrl(url) {
    const s = String(url ?? '').trim();
    if (s.startsWith('/') && !s.startsWith('//')) return s;
    if (/^https?:\/\//i.test(s)) return s;
    return '';
}

// ── Delegated click / drag handlers for rendered markup ──
// Rendered elements carry data-action plus escaped data-* arguments instead of
// inline on* attributes; one document-level listener dispatches them.
function trackIdFromData(value) {
    return /^\d+$/.test(value || '') ? Number(value) : value;
}

const CLICK_ACTIONS = {
    'browse-library': (el) => browseLibrary(el.dataset.path || ''),
    'preview-library': (el) => previewLibraryFile(el.dataset.path),
    'assign-library': (el) => assignFromLibrary(el.dataset.path),
    'toggle-tag': (el) => toggleTag(el.dataset.dim, el.dataset.tag),
    'filter-preset-category': (el) =>
        filterPresetCategory(el.hasAttribute('data-category') ? el.dataset.category : null),
    'preview-preset': (el) => previewPreset(el.dataset.presetRef),
    'load-artist': (el) => loadArtist(el.dataset.artist),
    'load-mood': (el) => loadMoodResults(el.dataset.mood),
    'load-style': (el) => loadStyleResults(el.dataset.style),
    'split-track': (el) => splitTrack(trackIdFromData(el.dataset.trackId), el),
};

function eventElement(e) {
    const t = e.target;
    if (t instanceof Element) return t;
    return t && t.parentElement ? t.parentElement : null;
}

function installDelegatedHandlers() {
    document.addEventListener('click', (e) => {
        const target = eventElement(e);
        const el = target ? target.closest('[data-action]') : null;
        if (!el) return;
        const handler = CLICK_ACTIONS[el.dataset.action];
        if (handler) handler(el, e);
    });

    // Preset cards → drag onto a bank tab
    document.addEventListener('dragstart', (e) => {
        const target = eventElement(e);
        const card = target ? target.closest('.preset-card[data-preset-ref]') : null;
        if (card) dragPreset(e, card.dataset.presetRef);
    });

    // Album art that fails to load is hidden (error events don't bubble — capture)
    document.addEventListener('error', (e) => {
        const img = e.target;
        if (img instanceof HTMLImageElement && img.hasAttribute('data-hide-on-error')) {
            img.style.display = 'none';
        }
    }, true);
}

// ── Init ──
async function init() {
    installDelegatedHandlers();
    installPadGridDnD();
    installBankTabDnD();
    try {
        const data = await api('/api/banks');
        if (!Array.isArray(data)) {
            throw new Error(data.error || 'Failed to load banks');
        }
        state.banks = data;

        renderBankTabs();
        switchBank(state.banks.find(b => b.letter === 'b') || state.banks[0]);

        checkSDCard();
        setInterval(checkSDCard, 10000);

        // Header — app controls
        document.getElementById('btn-help').onclick = showTutorial;
        document.getElementById('btn-settings').onclick = toggleSettingsMenu;
        document.getElementById('btn-watcher').onclick = toggleWatcher;
        document.getElementById('btn-power').onclick = togglePowerMenu;

        // Header — hardware cluster
        document.getElementById('btn-eject').onclick = showEjectModal;
        document.getElementById('btn-card-intel').onclick = pullCardIntelligence;

        // Footer
        document.getElementById('btn-browse').onclick = toggleBrowseSidebar;
        document.getElementById('btn-export').onclick = exportToSD;

        // Bank toolbar — stepped workflow
        document.getElementById('btn-edit-bank').onclick = openBankEdit;
        document.getElementById('btn-inspire').onclick = toggleInspirePopover;
        document.getElementById('btn-draft-pads').onclick = draftCurrentBankPads;
        document.getElementById('btn-fetch-current').onclick = fetchCurrentBankPipeline;

        // Inspire popover
        document.getElementById('inspire-go').onclick = () => runInspire(document.getElementById('inspire-genre-seed').value.trim());
        document.getElementById('inspire-surprise').onclick = () => runInspire('');
        document.getElementById('inspire-genre-seed').addEventListener('keydown', (e) => {
            if (e.key === 'Enter') runInspire(e.target.value.trim());
        });

        // Eject modal
        document.getElementById('eject-confirm').onclick = doEject;
        document.getElementById('eject-cancel').onclick = hideEjectModal;

        // Bank edit modal
        document.getElementById('bank-edit-close').onclick = closeBankEdit;
        document.getElementById('btn-save-bank').onclick = saveBankEdit;

        checkWatcherStatus();

        // Tutorial
        document.getElementById('tutorial-close').onclick = hideTutorial;
        document.getElementById('tutorial-go').onclick = hideTutorial;
        if (!localStorage.getItem('jambox-tutorial-seen')) {
            showTutorial();
        }

        // Sidebar close
        document.getElementById('sidebar-close').onclick = () => toggleLibrary(false);

        // Library search (CLAP semantic + type filter)
        let searchTimer;
        const libSearchInput = document.getElementById('library-search');
        const libSearchTypeFilter = document.getElementById('library-search-type-filter');
        const libSearchGenreFilter = document.getElementById('library-search-genre-filter');
        const libSearchDanceable = document.getElementById('library-search-danceable');
        const triggerLibSearch = () => {
            clearTimeout(searchTimer);
            searchTimer = setTimeout(() => {
                searchLibrary(libSearchInput ? libSearchInput.value : '');
            }, 400);
        };
        libSearchInput.oninput = triggerLibSearch;
        if (libSearchTypeFilter) libSearchTypeFilter.onchange = triggerLibSearch;
        if (libSearchGenreFilter) libSearchGenreFilter.onchange = triggerLibSearch;
        if (libSearchDanceable) libSearchDanceable.onchange = triggerLibSearch;

        // Close inspire popover on outside click
        document.addEventListener('click', (e) => {
            const popover = document.getElementById('inspire-popover');
            const btn = document.getElementById('btn-inspire');
            if (!popover.classList.contains('hidden') && !popover.contains(e.target) && e.target !== btn && !btn.contains(e.target)) {
                popover.classList.add('hidden');
            }
        });

        // Audio ended
        audio.onended = () => {
            if (state.playingPad !== null) {
                const el = document.querySelector(`.pad[data-num="${state.playingPad}"]`);
                if (el) el.classList.remove('playing');
                state.playingPad = null;
            }
        };
    } catch (e) {
        toast(`Failed to initialize UI: ${e.message}`, 'error');
        console.error(e);
    }
}

// ── API Helper ──
// The server's CSRF guard rejects state-changing /api requests without this header.
const CLIENT_HEADER = 'X-Jambox-Client';

function withClientHeader(opts) {
    const merged = Object.assign({}, opts || {});
    const headers = new Headers(merged.headers || {});
    headers.set(CLIENT_HEADER, '1');
    merged.headers = headers;
    return merged;
}

/** fetch + JSON decode; returns {resp, data}. Use api() unless you need the status code. */
async function apiRequest(url, opts) {
    const resp = await fetch(url, withClientHeader(opts));
    const text = await resp.text();
    let data = {};

    if (text) {
        try {
            data = JSON.parse(text);
        } catch (e) {
            throw new Error(`Request failed (${resp.status}): non-JSON response`);
        }
    }

    if (data === null || typeof data !== 'object') {
        throw new Error('Request returned an invalid response');
    }

    if (!resp.ok && !data.error) {
        data.error = `Request failed (${resp.status})`;
    }

    return {resp, data};
}

async function api(url, opts) {
    const {data} = await apiRequest(url, opts);
    return data;
}

// ── Job polling ──
const JOB_TERMINAL_STATUSES = new Set(['done', 'complete', 'error', 'partial']);

function jobError(message, code) {
    const err = new Error(message);
    err.code = code;
    return err;
}

/**
 * Poll a job-status URL until it reaches done/complete/error.
 * Resolves with the final job (including status 'error' — callers decide).
 * Rejects on timeout (err.code 'timeout'), on a 404 / "Job not found"
 * (err.code 'lost'), on HTTP errors, and on network failures.
 * onUpdate(job, pollCount) is called with every status response.
 */
function pollJob(url, {interval = 2000, maxMs = 5 * 60 * 1000, onUpdate} = {}) {
    const startedAt = Date.now();
    let polls = 0;
    return new Promise((resolve, reject) => {
        const tick = async () => {
            polls++;
            let resp;
            let data;
            try {
                const result = await apiRequest(url);
                resp = result.resp;
                data = result.data;
            } catch (e) {
                reject(e);
                return;
            }
            if (resp.status === 404 || data.error === 'Job not found') {
                reject(jobError('Job lost — server restarted?', 'lost'));
                return;
            }
            if (!resp.ok || (!data.status && data.error)) {
                reject(jobError(data.error || `Request failed (${resp.status})`, 'http'));
                return;
            }
            if (typeof onUpdate === 'function') {
                try {
                    onUpdate(data, polls);
                } catch (e) {
                    console.error(e);
                }
            }
            if (JOB_TERMINAL_STATUSES.has(data.status)) {
                resolve(data);
                return;
            }
            if (Date.now() - startedAt >= maxMs) {
                reject(jobError(`Job timed out after ${Math.round(maxMs / 1000)}s`, 'timeout'));
                return;
            }
            setTimeout(tick, interval);
        };
        tick();
    });
}

/** What a pad shows: "Wild World: last chorus" for a karaoke song pad (see scripts/song_pads.py). */
function padLabel(description) {
    const song = /^SONG (.+) \| ([^|]+) \| [\d.]+ bpm$/.exec(description || '');
    return song ? `${song[1].split(' - ').slice(1).join(' - ') || song[1]}: ${song[2]}` : description;
}

// ── Bank Tabs ──
function renderBankTabs() {
    const nav = document.getElementById('bank-tabs');
    nav.innerHTML = '';
    for (const bank of state.banks) {
        const tab = document.createElement('button');
        tab.className = 'bank-tab';
        tab.dataset.letter = bank.letter;
        tab.style.setProperty('--bank-color', bank.color);

        // Show card fill count badge if SD data available
        const cardBank = state.sdCardData?.banks?.[bank.letter.toUpperCase()];
        const badge = cardBank && cardBank.filled_count > 0
            ? html`<span class="tab-card-badge">${cardBank.filled_count}</span>`
            : '';
        tab.innerHTML = html`<span class="tab-dot"></span>${bank.letter.toUpperCase()}${badge}`;
        tab.querySelector('.tab-dot').style.background = bank.color;

        if (state.currentBank && state.currentBank.letter === bank.letter) {
            tab.classList.add('active');
        }
        tab.onclick = () => switchBank(bank);
        nav.appendChild(tab);
    }
}

function switchBank(bank) {
    state.currentBank = bank;
    state.selectedPad = null;

    // Update tab highlight
    document.querySelectorAll('.bank-tab').forEach(t => {
        t.classList.toggle('active', t.dataset.letter === bank.letter);
    });

    // Update bank info
    document.getElementById('bank-name').textContent = bank.name;
    document.getElementById('bank-name').style.color = bank.color;
    const meta = [];
    if (bank.bpm) meta.push(`${bank.bpm} BPM`);
    if (bank.key) meta.push(`Key: ${bank.key}`);
    if (bank.notes) meta.push(bank.notes);
    document.getElementById('bank-meta').textContent = meta.join(' · ');

    // Set CSS custom properties for pad colors
    const grid = document.getElementById('pad-grid');
    grid.style.setProperty('--bank-color', bank.color);
    grid.style.setProperty('--bank-color-dim', bank.color + '44');
    grid.style.setProperty('--bank-color-glow', bank.color + '55');

    renderPadGrid(bank);
    document.getElementById('pad-detail').classList.add('hidden');
    updateBankToolbarState();
}

// ── Pad Grid ──
function renderPadGrid(bank) {
    const grid = document.getElementById('pad-grid');
    grid.innerHTML = '';

    // Get card data for this bank if available
    const cardBank = state.sdCardData?.banks?.[bank.letter.toUpperCase()];

    for (const pad of bank.pads) {
        const el = document.createElement('button');
        el.className = `pad ${pad.status}`;
        el.dataset.num = pad.num;
        el.style.setProperty('--bank-color', bank.color);
        el.style.setProperty('--bank-color-dim', bank.color + '44');
        el.style.setProperty('--bank-color-glow', bank.color + '55');

        const statusIcon = pad.status === 'filled' ? '●' : pad.status === 'staged' ? '◐' : '○';

        // Card indicator — show what's physically on the SD card with intelligence
        let cardIndicator = '';
        if (cardBank) {
            const cardPad = cardBank.pads.find(p => p.num === pad.num);
            if (cardPad && cardPad.on_card) {
                const kb = Math.round(cardPad.size / 1024);
                const mode = cardPad.loop ? 'LP' : cardPad.gate ? 'GT' : '';
                const bpmStr = cardPad.bpm ? `${cardPad.bpm}` : '';
                const parts = [mode, bpmStr].filter(Boolean).join(' ');

                // Provenance badge
                const provIcons = {'device-created': '★', 'jambox': '⚙', 'user-loaded': '👤'};
                const provIcon = provIcons[cardPad.provenance] || '●';
                const provLabel = cardPad.provenance || 'unknown';

                // Adjustment indicator
                const adjusted = cardPad.bpm_adjusted ? ' ⚡' : '';

                // Pattern heat — warm color if pad appears in patterns
                const ptnStats = cardPad.pattern_stats;
                let heatClass = '';
                if (ptnStats && ptnStats.hit_count > 20) heatClass = ' pad-hot';
                else if (ptnStats && ptnStats.hit_count > 5) heatClass = ' pad-warm';

                const title = `${provLabel} · ${kb}KB ${parts}${adjusted ? ' · BPM adjusted' : ''}${ptnStats ? ` · ${ptnStats.hit_count} pattern hits` : ''}`;
                cardIndicator = html`<span class="pad-card-badge${heatClass}" title="${title}">${provIcon}${adjusted}</span>`;
                el.classList.add('on-card');
                // On-card pads can be dragged onto other pads to reorganize the card
                // (handled by the delegated listeners in installPadGridDnD).
                if (state.sdMounted) el.draggable = true;
                if (cardPad.bpm_adjusted) el.classList.add('user-adjusted');
                if (ptnStats && ptnStats.hit_count > 0) el.classList.add('pattern-used');
            }
        }

        el.innerHTML = html`
            <span class="pad-num">${pad.num}</span>
            ${cardIndicator}
            <span class="pad-status-icon">${statusIcon}</span>
            <div class="pad-waveform" id="waveform-${pad.num}"></div>
            <span class="pad-label">${padLabel(pad.description) || 'empty'}</span>
        `;

        el.onclick = () => selectPad(pad);

        // Double click to preview
        el.ondblclick = (e) => {
            e.preventDefault();
            if (pad.status === 'filled') previewPad(bank.letter, pad.num);
        };

        grid.appendChild(el);

        // Load waveform for filled pads
        if (pad.status === 'filled') {
            loadWaveform(bank.letter, pad.num);
        }
    }
}


async function loadWaveform(bankLetter, padNum) {
    try {
        const resp = await fetch(`/api/audio/waveform/${bankLetter}/${padNum}`);
        if (!resp.ok) return;
        const data = await resp.json();
        if (!data.peaks || !data.peaks.length) return;

        const container = document.getElementById(`waveform-${padNum}`);
        if (!container) return;

        container.innerHTML = '';
        for (const peak of data.peaks) {
            const bar = document.createElement('div');
            bar.className = 'bar';
            bar.style.height = `${Math.max(2, peak * 100)}%`;
            container.appendChild(bar);
        }
    } catch (e) {
        // silently fail — waveform is non-critical
    }
}

// ── Pad Selection & Detail ──
function selectPad(pad) {
    state.selectedPad = pad;
    const bank = state.currentBank;
    const detail = document.getElementById('pad-detail');
    detail.classList.remove('hidden');

    // Highlight selected pad
    document.querySelectorAll('.pad').forEach(p => p.classList.remove('selected'));
    document.querySelector(`.pad[data-num="${pad.num}"]`)?.classList.add('selected');

    document.getElementById('detail-pad-num').textContent =
        `${bank.letter.toUpperCase()} · Pad ${pad.num}`;

    const statusEl = document.getElementById('detail-status');
    if (pad.status === 'filled') {
        const kb = Math.round(pad.size / 1024);
        statusEl.textContent = `● Filled (${kb}KB)`;
        statusEl.className = 'detail-status filled';
    } else {
        statusEl.textContent = '○ Empty';
        statusEl.className = 'detail-status empty';
    }

    // Show SD card pad info with intelligence data
    const cardInfoEl = document.getElementById('detail-card-info');
    if (cardInfoEl) {
        const cardBank = state.sdCardData?.banks?.[bank.letter.toUpperCase()];
        const cardPad = cardBank?.pads?.find(p => p.num === pad.num);
        if (cardPad && cardPad.on_card) {
            const kb = Math.round(cardPad.size / 1024);
            const mode = cardPad.loop ? 'Loop' : cardPad.gate ? 'Gate' : 'Off';
            const rev = cardPad.reverse ? ' · Reverse' : '';
            const lofi = cardPad.lofi ? ' · Lo-Fi' : '';
            const tier = cardBank.tier === 'bed' ? '🎵 Bed' : cardBank.tier === 'toolkit' ? '🔧 Toolkit' : '🎛 Session';

            // BPM with adjustment indicator
            let bpmInfo = '';
            if (cardPad.bpm_adjusted) {
                bpmInfo = ` · ⚡ BPM: ${cardPad.bpm_original} → ${cardPad.bpm_user}`;
            } else if (cardPad.bpm) {
                bpmInfo = ` · ${cardPad.bpm} BPM`;
            }

            // Provenance
            const provLabels = {'device-created': '★ Device capture', 'jambox': '⚙ Jambox', 'user-loaded': '👤 User loaded'};
            const prov = provLabels[cardPad.provenance] || cardPad.provenance || '';

            // Pattern stats
            let ptnInfo = '';
            const ptn = cardPad.pattern_stats;
            if (ptn) {
                ptnInfo = ` · Patterns: ${ptn.hit_count} hits (vel ${ptn.avg_velocity}, ${ptn.patterns_appeared_in} ptns)`;
            }

            // PAD_INFO reliability note for Bank A
            const reliabilityNote = !cardPad.padinfo_reliable ? ' · ⚠ Settings may not reflect hardware state' : '';

            cardInfoEl.innerHTML = html`<strong>${tier}</strong> · ${prov} · ${kb}KB · ${mode}${bpmInfo}${rev}${lofi}${ptnInfo}${reliabilityNote}`;
            cardInfoEl.classList.remove('hidden');
        } else if (cardBank) {
            cardInfoEl.textContent = 'SD: not on card';
            cardInfoEl.classList.remove('hidden');
        } else {
            cardInfoEl.classList.add('hidden');
        }
    }

    document.getElementById('detail-desc').value = pad.description;

    const previewBtn = document.getElementById('btn-preview');
    previewBtn.disabled = pad.status !== 'filled';
    previewBtn.onclick = () => previewPad(bank.letter, pad.num);

    document.getElementById('btn-save-desc').onclick = () => saveDescription(bank.letter, pad.num);
    document.getElementById('btn-fetch-pad').onclick = () => fetchSamples(bank.letter, pad.num);
    document.getElementById('detail-close').onclick = () => {
        detail.classList.add('hidden');
        document.querySelectorAll('.pad').forEach(p => p.classList.remove('selected'));
        state.selectedPad = null;
    };
}

async function saveDescription(bankLetter, padNum) {
    const desc = document.getElementById('detail-desc').value.trim();
    try {
        const result = await api(`/api/banks/${bankLetter}/pads/${padNum}`, {
            method: 'PUT',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({description: desc}),
        });
        if (!result.ok) {
            toast(result.error || 'Failed to save description', 'error');
            return;
        }

        // Refresh bank data
        const updated = await api(`/api/banks/${bankLetter}`);
        if (updated.error) {
            toast(updated.error, 'error');
            return;
        }
        const bankIdx = state.banks.findIndex(b => b.letter === bankLetter);
        if (bankIdx >= 0) state.banks[bankIdx] = updated;
        if (state.currentBank.letter === bankLetter) {
            state.currentBank = updated;
            renderPadGrid(updated);
        }
        toast('Description saved', 'success');
    } catch (e) {
        toast(`Save failed: ${e.message}`, 'error');
    }
}

// ── Audio Preview ──
function previewPad(bankLetter, padNum) {
    // Stop current
    if (state.playingPad !== null) {
        const prev = document.querySelector(`.pad[data-num="${state.playingPad}"]`);
        if (prev) prev.classList.remove('playing');
        if (state.playingPad === padNum && state.currentBank.letter === bankLetter) {
            audio.pause();
            audio.currentTime = 0;
            state.playingPad = null;
            return;
        }
    }

    audio.src = `/api/audio/preview/${bankLetter}/${padNum}`;
    audio.play().catch(() => {});
    state.playingPad = padNum;
    const el = document.querySelector(`.pad[data-num="${padNum}"]`);
    if (el) el.classList.add('playing');
}

function previewLibraryFile(path) {
    audio.src = `/api/audio/library/${encodeURIComponent(path)}`;
    audio.play().catch(() => {});
}

// ── SD Card Status ──
async function checkSDCard() {
    try {
        const data = await api('/api/sdcard/status');
        const dot = document.querySelector('.sd-dot');
        const text = document.querySelector('.sd-text');
        const deployBtn = document.getElementById('btn-export');

        const ejectBtn = document.getElementById('btn-eject');
        if (data.mounted) {
            dot.className = 'sd-dot mounted';
            text.textContent = `SD: ${data.sample_count || 0} samples · ${data.free_mb || '?'}MB free`;
            deployBtn.disabled = false;
            if (ejectBtn) ejectBtn.disabled = false;

            if (!state.sdMounted) {
                state.sdMounted = true;
                scanSDCard();
            }
        } else {
            dot.className = 'sd-dot unmounted';
            text.textContent = 'SD: not connected';
            deployBtn.disabled = true;
            if (ejectBtn) ejectBtn.disabled = true;

            if (state.sdMounted) {
                state.sdMounted = false;
                state.sdCardData = null;
                if (state.currentBank) renderPadGrid(state.currentBank);
            }
        }
    } catch (e) {
        // Server not running or error
    }
}

async function scanSDCard() {
    try {
        const data = await api('/api/sdcard/scan');
        if (!data.ok) return;

        state.sdCardData = data;

        const text = document.querySelector('.sd-text');
        const adjCount = (data.adjustments || []).length;
        const adjNote = adjCount > 0 ? ` · ${adjCount} user adjustments` : '';
        text.textContent = `SD: ${data.total_samples} samples · ${data.pattern_count} patterns · ${data.free_mb}MB free${adjNote}`;

        const activeBanks = Object.values(data.banks).filter(b => b.filled_count > 0).length;
        toast(`SD card scanned: ${data.total_samples} samples across ${activeBanks} banks${adjNote}`, 'success');

        // Re-render to show card indicators
        if (state.currentBank) renderPadGrid(state.currentBank);
        renderBankTabs();
    } catch (e) {
        // Scan failed silently
    }
}

async function pullCardIntelligence() {
    toast('Pulling card intelligence...');
    try {
        const result = await api('/api/sdcard/pull-intelligence', {method: 'POST'});
        if (!result.ok) {
            toast(result.error || 'Intelligence pull failed', 'error');
            return;
        }

        state.sdCardIntelligence = result.session;

        const changes = result.changes || [];
        const adjCount = (result.session?.session_banks?.adjustments || []).length;
        const ptnFavs = (result.session?.session_banks?.pattern_usage?.most_used || []).length;
        const bedCount = (result.session?.bed_context?.files || []).length;

        let msg = `Intelligence captured: ${bedCount} beds, ${adjCount} adjustments, ${ptnFavs} pattern favorites`;
        if (changes.length > 0 && changes[0].type !== 'first_session') {
            msg += ` · ${changes.length} changes since last pull`;
        }
        const gs = result.gold_saved;
        if (typeof gs === 'number' && gs > 0) {
            msg += ` · ${gs} Bank A sample(s) archived to gold`;
        }
        toast(msg, 'success');

        // Re-scan to refresh UI with latest data
        await scanSDCard();
    } catch (e) {
        toast(`Intelligence pull failed: ${e.message}`, 'error');
    }
}

async function reorganizeCard(moves) {
    if (!moves || moves.length === 0) return;
    toast(`Moving ${moves.length} pad(s)...`);
    try {
        const result = await api('/api/sdcard/reorganize', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({moves}),
        });
        if (result.ok) {
            toast(`Moved ${result.moved} pad(s)`, 'success');
            await scanSDCard();
        } else {
            toast((result.errors || []).join(', ') || 'Reorganize failed', 'error');
        }
    } catch (e) {
        toast(`Reorganize failed: ${e.message}`, 'error');
    }
}

// ── Pipeline Actions ──
async function fetchSamples(bank, pad) {
    if (state.vibeJobRunning) {
        toast('Wait for the draft job to finish first', 'error');
        return;
    }
    if (state.fetchJobId) {
        toast('A fetch is already in progress', 'error');
        return;
    }

    const body = {};
    if (bank) body.bank = bank;
    if (pad) body.pad = pad;

    const label = bank ? (pad ? `Bank ${bank.toUpperCase()} Pad ${pad}` : `Bank ${bank.toUpperCase()}`) : 'all banks';
    toast(`Fetching ${label}...`);

    try {
        const result = await api('/api/pipeline/fetch', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(body),
        });

        if (result.error) {
            toast(result.error, 'error');
            return;
        }

        state.fetchJobId = result.job_id;
        state.pipelineJobRunning = true;
        updateBankToolbarState();
        showProgress(`Fetching ${label}...`, 5);
        pollFetchStatus(result.job_id, label);
    } catch (e) {
        state.pipelineJobRunning = false;
        updateBankToolbarState();
        toast(`Fetch failed: ${e.message}`, 'error');
    }
}

function fetchCurrentBankPipeline() {
    if (!state.currentBank) return;
    if (state.vibeJobRunning) {
        toast('Wait for the draft job to finish first', 'error');
        return;
    }
    fetchSamples(state.currentBank.letter);
}

function fetchAllBanks() {
    fetchSamples();
}

// ── Stepped Vibe Workflow ──

// ── Inspire seed history (localStorage, max 3) ──

const INSPIRE_HISTORY_KEY = 'jambox-inspire-seeds';
const INSPIRE_HISTORY_MAX = 3;

function loadInspireHistory() {
    try {
        const raw = localStorage.getItem(INSPIRE_HISTORY_KEY);
        const arr = raw ? JSON.parse(raw) : [];
        return Array.isArray(arr) ? arr.slice(0, INSPIRE_HISTORY_MAX) : [];
    } catch { return []; }
}

function saveInspireSeed(seed) {
    if (!seed) return;
    const history = loadInspireHistory().filter(s => s !== seed);
    history.unshift(seed);
    localStorage.setItem(INSPIRE_HISTORY_KEY, JSON.stringify(history.slice(0, INSPIRE_HISTORY_MAX)));
}

function renderInspireHistory() {
    let container = document.getElementById('inspire-history');
    if (!container) return;
    const seeds = loadInspireHistory();
    if (seeds.length === 0) { container.innerHTML = ''; return; }
    container.innerHTML = html`${seeds.map(s =>
        html`<button class="inspire-seed-chip" title="Re-use: ${s}">${s}</button>`
    )}`;
    container.querySelectorAll('.inspire-seed-chip').forEach(btn => {
        btn.onclick = (e) => {
            e.stopPropagation();
            runInspire(btn.textContent.trim());
        };
    });
}

function toggleInspirePopover(e) {
    e && e.stopPropagation();
    const popover = document.getElementById('inspire-popover');
    const btn = document.getElementById('btn-inspire');
    if (popover.classList.contains('hidden')) {
        const rect = btn.getBoundingClientRect();
        popover.style.top = `${rect.bottom + 6}px`;
        popover.style.left = `${rect.left}px`;
        popover.classList.remove('hidden');
        renderInspireHistory();
        document.getElementById('inspire-genre-seed').focus();
    } else {
        popover.classList.add('hidden');
    }
}

async function runInspire(seedGenre) {
    document.getElementById('inspire-popover').classList.add('hidden');
    if (!state.currentBank) return;

    const btn = document.getElementById('btn-inspire');
    btn.classList.add('working');
    btn.disabled = true;
    toast('Inspiring bank...');

    try {
        const result = await api('/api/vibe/inspire-bank', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({ genre: seedGenre || undefined }),
        });
        if (!result.ok) {
            toast(result.error || 'Inspire failed', 'error');
            return;
        }
        const meta = result.metadata;
        const letter = state.currentBank.letter;
        const putResult = await api(`/api/banks/${letter}`, {
            method: 'PUT',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({
                name: meta.name,
                notes: meta.notes,
                bpm: meta.bpm,
                key: meta.key,
            }),
        });
        if (!putResult.ok) {
            toast(putResult.error || 'Failed to update bank', 'error');
            return;
        }
        const updated = await api(`/api/banks/${letter}`);
        if (updated.error) {
            toast(updated.error, 'error');
            return;
        }
        const idx = state.banks.findIndex(b => b.letter === letter);
        if (idx >= 0) state.banks[idx] = updated;
        switchBank(updated);
        if (seedGenre) saveInspireSeed(seedGenre);
        toast(`Inspired: ${meta.name}`, 'success');
    } catch (e) {
        toast(`Inspire failed: ${e.message}`, 'error');
    } finally {
        btn.classList.remove('working');
        btn.disabled = false;
        reconcileActionState();
    }
}

async function draftCurrentBankPads() {
    if (!state.currentBank) return;
    const notes = (state.currentBank.notes || '').trim();
    if (!notes) {
        toast('Add bank notes first (or use Inspire)', 'error');
        return;
    }
    if (state.vibeJobRunning) {
        toast('A draft job is already running', 'error');
        return;
    }
    if (state.pipelineJobRunning) {
        toast('Wait for the fetch job to finish first', 'error');
        return;
    }

    const bankLetter = state.currentBank.letter;
    const btn = document.getElementById('btn-draft-pads');
    btn.classList.add('working');
    toast(`Drafting pads for Bank ${bankLetter.toUpperCase()}...`);
    showProgress(`Building intent for Bank ${bankLetter.toUpperCase()}...`, 10);

    try {
        const payload = {
            bank: bankLetter,
            bpm: state.currentBank.bpm,
            key: state.currentBank.key,
            fetch: false,
        };
        const response = await api('/api/vibe/generate-fetch-bank', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(payload),
        });
        if (!response.ok) {
            hideProgress();
            btn.classList.remove('working');
            toast(response.error || 'Draft failed', 'error');
            return;
        }
        pollPopulateJob(response.job_id, bankLetter, 'Draft pads', () => btn.classList.remove('working'));
    } catch (e) {
        hideProgress();
        btn.classList.remove('working');
        toast(`Draft failed: ${e.message}`, 'error');
    }
}

function reconcileActionState() {
    const anyJob = state.vibeJobRunning || state.pipelineJobRunning;
    const vibe = state.vibeJobRunning;
    const pipeline = state.pipelineJobRunning;

    // Bank toolbar
    const draftBtn = document.getElementById('btn-draft-pads');
    if (draftBtn && state.currentBank) {
        const hasNotes = !!(state.currentBank.notes || '').trim();
        draftBtn.disabled = !hasNotes || vibe || pipeline;
    }
    const fetchBtn = document.getElementById('btn-fetch-current');
    if (fetchBtn) fetchBtn.disabled = vibe || pipeline;

    const inspireBtn = document.getElementById('btn-inspire');
    if (inspireBtn) inspireBtn.disabled = vibe || pipeline;

    // Settings menu actions
    const settingsMenu = document.getElementById('settings-menu');
    if (settingsMenu) {
        settingsMenu.querySelectorAll('button').forEach(btn => {
            const text = btn.textContent.trim();
            if (text === 'Fetch All Banks') btn.disabled = anyJob;
            if (text.startsWith('Run All')) btn.disabled = anyJob;
        });
    }

    // Header lock chip
    const chip = document.getElementById('job-lock-chip');
    if (chip) {
        if (vibe) {
            chip.textContent = 'Drafting...';
            chip.title = 'Draft job running';
            chip.classList.remove('hidden');
        } else if (pipeline) {
            chip.textContent = 'Fetching...';
            chip.title = 'Fetch job running';
            chip.classList.remove('hidden');
        } else {
            chip.classList.add('hidden');
            chip.textContent = '';
            chip.title = '';
        }
    }
}

function updateBankToolbarState() {
    reconcileActionState();
}

// Eject SD Card
function showEjectModal() {
    document.getElementById('eject-modal').classList.remove('hidden');
}

function hideEjectModal() {
    document.getElementById('eject-modal').classList.add('hidden');
}

async function doEject() {
    hideEjectModal();
    toast('Ejecting SD card...');
    try {
        const result = await api('/api/sdcard/eject', { method: 'POST' });
        if (result.ok) {
            toast(result.message || 'SD card ejected', 'success');
            checkSDCard();
        } else {
            toast(result.error || 'Eject failed', 'error');
        }
    } catch (e) {
        toast(`Eject failed: ${e.message}`, 'error');
    }
}

// ── Run All: Inspire -> Draft -> Fetch (sequential) ──

function showRunAllModal() {
    if (state.vibeJobRunning || state.pipelineJobRunning) {
        toast('A job is already running', 'error');
        return;
    }
    document.getElementById('run-all-modal').classList.remove('hidden');
}

function hideRunAllModal() {
    document.getElementById('run-all-modal').classList.add('hidden');
}

async function executeRunAll() {
    hideRunAllModal();
    if (!state.currentBank) return;
    if (state.vibeJobRunning || state.pipelineJobRunning) {
        toast('A job is already running', 'error');
        return;
    }

    const bankLetter = state.currentBank.letter;
    const seedInput = document.getElementById('run-all-seed');
    const seed = seedInput ? seedInput.value.trim() : '';

    toast(`Run All: Inspire -> Draft -> Fetch for Bank ${bankLetter.toUpperCase()}...`);
    showProgress('Step 1/3: Inspiring...', 5);

    try {
        // Step 1: Inspire
        const inspireResult = await api('/api/vibe/inspire-bank', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({ genre: seed || undefined }),
        });
        if (!inspireResult.ok) {
            throw new Error(inspireResult.error || 'Inspire failed');
        }
        const meta = inspireResult.metadata;
        if (seed) saveInspireSeed(seed);

        const putResult = await api(`/api/banks/${bankLetter}`, {
            method: 'PUT',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({ name: meta.name, notes: meta.notes, bpm: meta.bpm, key: meta.key }),
        });
        if (!putResult.ok) throw new Error(putResult.error || 'Bank update failed');

        const updated = await api(`/api/banks/${bankLetter}`);
        if (updated.error) throw new Error(updated.error);
        const idx = state.banks.findIndex(b => b.letter === bankLetter);
        if (idx >= 0) state.banks[idx] = updated;
        switchBank(updated);
        showProgress('Step 2/3: Drafting pads...', 20);

        // Step 2: Draft pads (fetch:false)
        const draftResponse = await api('/api/vibe/generate-fetch-bank', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({ bank: bankLetter, bpm: meta.bpm, key: meta.key, fetch: false }),
        });
        if (!draftResponse.ok) throw new Error(draftResponse.error || 'Draft failed');

        await waitForVibeJob(draftResponse.job_id);
        await refreshBanks();
        const afterDraft = state.banks.find(b => b.letter === bankLetter);
        if (afterDraft) switchBank(afterDraft);
        showProgress('Step 3/3: Fetching samples...', 60);

        // Step 3: Fetch
        const fetchResponse = await api('/api/pipeline/fetch', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({ bank: bankLetter }),
        });
        if (fetchResponse.error) throw new Error(fetchResponse.error);

        state.fetchJobId = fetchResponse.job_id;
        state.pipelineJobRunning = true;
        reconcileActionState();
        pollFetchStatus(fetchResponse.job_id, `Bank ${bankLetter.toUpperCase()}`);
        toast(`Run All: Fetch started for Bank ${bankLetter.toUpperCase()}`, 'success');

    } catch (e) {
        hideProgress();
        state.vibeJobRunning = false;
        state.pipelineJobRunning = false;
        reconcileActionState();
        toast(`Run All failed: ${e.message}`, 'error');
    }
}

const VIBE_JOB_MAX_MS = 5 * 60 * 1000;
const FETCH_JOB_MAX_MS = 5 * 60 * 1000;
const SPLIT_JOB_MAX_MS = 30 * 60 * 1000;

async function waitForVibeJob(jobId) {
    state.vibeJobRunning = true;
    reconcileActionState();
    try {
        let status;
        try {
            status = await pollJob(`/api/vibe/populate-status/${jobId}`, {
                interval: 2000,
                maxMs: VIBE_JOB_MAX_MS,
                onUpdate: (job, polls) => showProgress(job.progress || 'Drafting...', 20 + Math.min(polls, 40)),
            });
        } catch (e) {
            if (e.code === 'timeout') throw new Error('Draft timed out');
            throw e;
        }
        if (status.status === 'error') {
            throw new Error(status.progress || 'Draft failed');
        }
        return status;
    } finally {
        state.vibeJobRunning = false;
        reconcileActionState();
    }
}

async function pollFetchStatus(jobId, label) {
    const finish = () => {
        state.fetchJobId = null;
        state.pipelineJobRunning = false;
        updateBankToolbarState();
    };

    let data;
    try {
        data = await pollJob(`/api/pipeline/status/${jobId}`, {
            interval: 1500,
            maxMs: FETCH_JOB_MAX_MS,
            onUpdate: (job) => {
                if (job.status === 'running' || job.status === 'starting') {
                    showProgress(job.progress || 'Starting...', job.percent || 10);
                }
            },
        });
    } catch (e) {
        finish();
        hideProgress();
        if (e.code === 'timeout') {
            toast('Fetch timed out — check server logs', 'error');
        } else {
            toast(`Fetch status failed: ${e.message}`, 'error');
        }
        return;
    }

    finish();
    showProgress(data.progress || 'Finishing...', 100);
    setTimeout(hideProgress, 800);
    if (data.status === 'done' || data.status === 'complete') {
        toast(`Fetch complete: ${data.result}`, 'success');
    } else {
        toast(`Fetch error: ${data.result || data.error || 'Unknown fetch failure'}`, 'error');
    }
    await refreshBanks();
}

async function buildAll() {
    toast('Building PAD_INFO.BIN + patterns...');
    try {
        const [padinfo, patterns] = await Promise.all([
            api('/api/pipeline/padinfo', {method: 'POST'}),
            api('/api/pipeline/patterns', {method: 'POST'}),
        ]);
        if (padinfo.ok && patterns.ok) {
            toast('Build complete', 'success');
        } else {
            const message = padinfo.error || patterns.error || 'Build had errors';
            toast(message, 'error');
        }
    } catch (e) {
        toast(`Build failed: ${e.message}`, 'error');
    }
}

async function generatePattern() {
    if (!state.currentBank) return;

    // Check if current bank has a preset with scale patterns
    const presetRef = state.currentBank.preset;
    if (presetRef) {
        const presetData = await api(`/api/presets/${presetRef}`);
        if (presetData && presetData.patterns && presetData.patterns.length > 0) {
            return generateScalePatterns(presetRef);
        }
    }

    // Fallback: Magenta-based generation
    const variant = prompt('Pattern variant (drum, melody, trio):', 'drum');
    if (!variant) return;
    const bars = parseInt(prompt('Bars:', '2') || '2', 10);
    toast(`Generating ${variant} pattern...`);
    showProgress(`Generating ${variant} pattern...`, 25);
    try {
        const result = await api('/api/pattern/generate', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({
                variant,
                bars: Number.isFinite(bars) ? bars : 2,
                bpm: state.currentBank.bpm || 120,
                key: state.currentBank.key || '',
                bank: state.currentBank.letter,
                pad: 1,
            }),
        });
        if (result.ok) {
            const message = result.fallback_used
                ? `Starter fallback pattern generated: ${result.path}`
                : `Pattern generated: ${result.path}`;
            toast(message, result.fallback_used ? 'error' : 'success');
        } else {
            toast(result.error || 'Pattern generation failed', 'error');
        }
    } finally {
        hideProgress();
    }
}

async function generateScalePatterns(presetRef) {
    if (!state.currentBank) return;
    const bank = state.currentBank.letter;
    toast(`Generating scale patterns for Bank ${bank.toUpperCase()}...`);

    try {
        const result = await api('/api/pattern/scale-generate', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({
                preset_ref: presetRef,
                bank: bank,
                bars: 2,
            }),
        });

        if (result.ok && result.patterns) {
            const names = result.patterns.map(p => p.name).join(', ');
            toast(`Generated ${result.patterns.length} patterns: ${names}`, 'success');
        } else {
            toast(result.error || 'Scale pattern generation failed', 'error');
        }
    } catch (e) {
        toast(`Pattern generation failed: ${e.message}`, 'error');
    }
}

async function deploy() {
    toast('Deploying to SD card...');
    try {
        const result = await api('/api/pipeline/deploy', {method: 'POST'});
        if (result.ok) {
            toast('Deployed to SD card', 'success');
            checkSDCard();
            scanSDCard();
        } else {
            toast(result.error || 'Deploy failed', 'error');
        }
    } catch (e) {
        toast(`Deploy failed: ${e.message}`, 'error');
    }
}

// ── Streamlined UI: unified Browse, Export, Settings ──

let _browseSidebarState = 'library'; // tracks which tab: library, presets, music

function toggleBrowseSidebar() {
    // Unified Browse button — cycles through: Library → Presets → My Music → close
    const libSidebar = document.getElementById('sidebar');
    const presetSidebar = document.getElementById('preset-sidebar');
    const musicSidebar = document.getElementById('music-sidebar');

    const libOpen = !libSidebar.classList.contains('hidden');
    const presetOpen = !presetSidebar.classList.contains('hidden');
    const musicOpen = !musicSidebar.classList.contains('hidden');

    if (!libOpen && !presetOpen && !musicOpen) {
        // Nothing open — show library
        toggleLibrary(true);
        _browseSidebarState = 'library';
    } else if (libOpen) {
        // Library open → switch to presets
        libSidebar.classList.add('hidden');
        togglePresetSidebar();
        _browseSidebarState = 'presets';
    } else if (presetOpen) {
        // Presets open → switch to my music
        closePresetSidebar();
        toggleMusicSidebar();
        _browseSidebarState = 'music';
    } else {
        // Music open → close all
        closeMusicSidebar();
        _browseSidebarState = 'library';
    }
}

async function exportToSD() {
    const btn = document.getElementById('btn-export');
    const origText = btn.textContent;

    btn.textContent = 'Building...';
    btn.disabled = true;
    try {
        const [padinfo, patterns] = await Promise.all([
            api('/api/pipeline/padinfo', {method: 'POST'}),
            api('/api/pipeline/patterns', {method: 'POST'}),
        ]);

        if (!padinfo.ok || !patterns.ok) {
            toast(padinfo.error || patterns.error || 'Build failed', 'error');
            btn.textContent = origText;
            btn.disabled = false;
            return;
        }

        btn.textContent = 'Deploying...';
        const result = await api('/api/pipeline/deploy', {method: 'POST'});
        if (result.ok) {
            btn.textContent = 'Done!';
            toast('Exported to SD card', 'success');
            checkSDCard();
            scanSDCard();
            setTimeout(() => { btn.textContent = origText; btn.disabled = false; }, 2000);
        } else {
            toast(result.error || 'Deploy failed', 'error');
            btn.textContent = origText;
            btn.disabled = false;
        }
    } catch (e) {
        toast(`Export failed: ${e.message}`, 'error');
        btn.textContent = origText;
        btn.disabled = false;
    }
}

let _settingsMenuHandler = null;
function toggleSettingsMenu() {
    const menu = document.getElementById('settings-menu');
    const wasHidden = menu.classList.contains('hidden');
    menu.classList.toggle('hidden');

    if (_settingsMenuHandler) {
        document.removeEventListener('click', _settingsMenuHandler);
        _settingsMenuHandler = null;
    }

    if (wasHidden) {
        closePowerMenu();
        reconcileActionState();
        setTimeout(() => {
            _settingsMenuHandler = (e) => {
                if (menu.contains(e.target) || e.target.closest('#btn-settings')) return;
                menu.classList.add('hidden');
                document.removeEventListener('click', _settingsMenuHandler);
                _settingsMenuHandler = null;
            };
            document.addEventListener('click', _settingsMenuHandler);
        }, 0);
    }
}

// toggleMusicSidebar and closeMusicSidebar defined in My Music section below

/* generateVibeSuggestions and generateFetchBank removed — superseded by stepped workflow */

async function pollPopulateJob(jobId, bankLetter, doneLabel, onDone) {
    state.vibeJobRunning = true;
    updateBankToolbarState();

    let finished = false;
    function finish() {
        if (finished) return;
        finished = true;
        state.vibeJobRunning = false;
        updateBankToolbarState();
        hideProgress();
        if (typeof onDone === 'function') onDone();
    }

    let status;
    try {
        status = await pollJob(`/api/vibe/populate-status/${jobId}`, {
            interval: 2000,
            maxMs: VIBE_JOB_MAX_MS,
            onUpdate: (job) => showProgress(job.progress || 'Generating bank draft...', vibeProgressPercent(job.status)),
        });
    } catch (e) {
        finish();
        if (e.code === 'timeout') {
            toast(`${doneLabel} timed out — check server logs`, 'error');
        } else {
            toast(`${doneLabel} status failed: ${e.message}`, 'error');
        }
        return;
    }

    finish();
    if (status.status === 'error') {
        toast(`${doneLabel} error: ${status.progress}`, 'error');
        return;
    }
    const doneMessage = status.fallback_used
        ? `${doneLabel} completed with fallback parsing. ${status.fetched || ''}`
        : `${doneLabel} completed. ${status.fetched || ''}`;
    toast(doneMessage.trim(), status.fallback_used ? 'error' : 'success');
    await refreshBanks();
    const updated = state.banks.find((item) => item.letter === bankLetter);
    if (updated) switchBank(updated);
}

/* renderVibeResults and populateBankFromVibe removed — superseded by stepped workflow */

async function generateDailyBank() {
    if (!state.currentBank) return;
    toast('Generating daily bank...');
    try {
        const result = await api('/api/presets/daily', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({bank: state.currentBank.letter}),
        });
        if (result.ok) {
            await refreshBanks();
            toast(`Daily bank loaded from ${result.ref}`, 'success');
        } else {
            toast(result.error || 'Daily bank generation failed', 'error');
        }
    } catch (e) {
        toast(`Daily bank failed: ${e.message}`, 'error');
    }
}

function showProgress(text = 'Working...', percent = 18) {
    document.getElementById('progress-bar').classList.remove('hidden');
    document.getElementById('progress-text').textContent = text;
    document.getElementById('progress-fill').style.width = `${Math.max(0, Math.min(100, percent))}%`;
}

function hideProgress() {
    document.getElementById('progress-bar').classList.add('hidden');
    document.getElementById('progress-fill').style.width = '0%';
}

// ── Library Sidebar ──
state.activeTags = [];
state.tagData = null;
state.sidebarTab = 'browse';

function toggleLibrary(forceState) {
    const sidebar = document.getElementById('sidebar');
    const open = typeof forceState === 'boolean' ? forceState : sidebar.classList.contains('hidden');
    sidebar.classList.toggle('hidden', !open);
    state.sidebarOpen = open;
    if (open) {
        document.getElementById('preset-sidebar')?.classList.add('hidden');
        document.getElementById('music-sidebar')?.classList.add('hidden');
        if (state.sidebarTab === 'browse' && state.libraryPath === '') {
            browseLibrary('');
        } else if (state.sidebarTab === 'tags' && !state.tagData) {
            loadTagCloud();
        }
    }
}

function switchSidebarTab(tab) {
    state.sidebarTab = tab;
    document.querySelectorAll('.sidebar-tab').forEach(t =>
        t.classList.toggle('active', t.dataset.tab === tab));
    document.getElementById('tab-browse').classList.toggle('hidden', tab !== 'browse');
    document.getElementById('tab-tags').classList.toggle('hidden', tab !== 'tags');
    if (tab === 'tags' && !state.tagData) loadTagCloud();
}

async function browseLibrary(path) {
    state.libraryPath = path;
    const url = path ? `/api/library/browse/${encodeURIComponent(path)}` : '/api/library/browse';
    try {
        const data = await api(url);
        if (data.error) {
            toast(data.error, 'error');
            return;
        }
        renderLibraryBrowser(data, path);
    } catch (e) {
        toast(`Browse failed: ${e.message}`, 'error');
    }
}

function _librarySearchFacetActive() {
    const typeFilter = document.getElementById('library-search-type-filter');
    const genreFilter = document.getElementById('library-search-genre-filter');
    const danceCheck = document.getElementById('library-search-danceable');
    const tc = typeFilter ? typeFilter.value : '';
    const genre = genreFilter ? genreFilter.value : '';
    const danceable = danceCheck && danceCheck.checked;
    return !!(tc || genre || danceable);
}

async function searchLibrary(query) {
    const q = (query || '').trim();
    const facets = _librarySearchFacetActive();
    if (q.length < 2 && !facets) {
        browseLibrary(state.libraryPath || '');
        const badge = document.getElementById('library-search-mode');
        if (badge) {
            badge.textContent = '';
            badge.className = 'search-mode-badge';
        }
        return;
    }
    try {
        const typeFilter = document.getElementById('library-search-type-filter');
        const tc = typeFilter ? typeFilter.value : '';
        const genreFilter = document.getElementById('library-search-genre-filter');
        const genre = genreFilter ? genreFilter.value : '';
        const danceCheck = document.getElementById('library-search-danceable');
        const danceable = danceCheck && danceCheck.checked ? '1' : '';
        let url = `/api/library/search?q=${encodeURIComponent(q.length >= 2 ? q : '')}`;
        if (tc) url += `&type_code=${tc}`;
        if (genre) url += `&genre=${encodeURIComponent(genre)}`;
        if (danceable) url += `&danceable=1`;
        const data = await api(url);
        renderSearchResults(data.results || [], data.mode);
    } catch (e) {
        toast(`Search failed: ${e.message}`, 'error');
    }
}

function renderLibraryBrowser(data, path) {
    const container = document.getElementById('library-browser');
    const out = [];

    // Breadcrumb
    const parts = path ? path.split('/') : [];
    const crumbs = [html`<a data-action="browse-library" data-path="">Library</a>`];
    let cumPath = '';
    for (const part of parts) {
        cumPath += (cumPath ? '/' : '') + part;
        crumbs.push(html` / <a data-action="browse-library" data-path="${cumPath}">${part}</a>`);
    }
    out.push(html`<div class="lib-breadcrumb">${crumbs}</div>`);

    // Directories
    for (const dir of (data.dirs || [])) {
        out.push(html`<div class="lib-item lib-dir" data-action="browse-library" data-path="${dir.path}">
            <span>📁 ${dir.name}</span>
            <span class="lib-count">${dir.count}</span>
        </div>`);
    }

    // Files
    for (const file of (data.files || [])) {
        const kb = Math.round(file.size / 1024);
        out.push(html`<div class="lib-item lib-file" data-library-path="${file.path}">
            <span class="lib-drag-handle" title="Drag to a pad">⠿</span>
            <button class="lib-play" data-action="preview-library" data-path="${file.path}" title="Preview">▶</button>
            <span class="lib-name" title="${file.name}">${truncate(file.name, 28)}</span>
            <span class="lib-size">${kb}KB</span>
            <button class="lib-assign" data-action="assign-library" data-path="${file.path}" title="Assign to selected pad">Assign</button>
        </div>`);
    }

    if (data.total_files > 200) {
        out.push(html`<div class="lib-item" style="color:var(--text-muted)">Showing 200 of ${data.total_files} files — use search to narrow down</div>`);
    }

    container.innerHTML = html`${out}`;
    setupLibraryDrag(container);
}

function renderSearchResults(results, mode) {
    const container = document.getElementById('library-browser');
    const badge = document.getElementById('library-search-mode');
    if (badge) {
        const labels = { clap: 'CLAP semantic', filename: 'filename', facet: 'filters only' };
        badge.textContent = labels[mode] || '';
        badge.className = 'search-mode-badge' + (mode === 'clap' || mode === 'facet' ? ' clap-active' : '');
    }
    if (!results.length) {
        container.innerHTML = '<div class="lib-item" style="color:var(--text-muted)">No results</div>';
        return;
    }
    const isClap = mode === 'clap' || mode === 'facet';
    const out = [html`<div class="lib-breadcrumb">Search results (${results.length})</div>`];
    for (const r of results) {
        const name = r.path.split('/').pop();
        const scoreLabel = isClap ? (r.score > 0 ? r.score.toFixed(2) : '') : `${r.score}pts`;
        const tc = r.type_code ? html`<span class="search-type-badge">${r.type_code}</span>` : '';
        const genreBadge = r.parent_genre ? html`<span class="search-genre-badge">${r.parent_genre}</span>` : '';
        const danceBadge = r.danceability != null && r.danceability >= 0.6 ? html`<span class="search-dance-badge" title="Danceable">💃</span>` : '';
        out.push(html`<div class="lib-item lib-file" data-library-path="${r.path}">
            <span class="lib-drag-handle" title="Drag to a pad">⠿</span>
            <button class="lib-play" data-action="preview-library" data-path="${r.path}" title="Preview">▶</button>
            ${tc}${genreBadge}${danceBadge}
            <span class="lib-name" title="${r.path}">${truncate(name, 18)}</span>
            <span class="lib-size" style="color:var(--accent)">${scoreLabel}</span>
            <button class="lib-assign" data-action="assign-library" data-path="${r.path}" title="Assign">Assign</button>
        </div>`);
    }
    container.innerHTML = html`${out}`;
    setupLibraryDrag(container);
}

async function assignFromLibrary(filepath) {
    if (!state.currentBank || !state.selectedPad) {
        toast('Select a pad first', 'error');
        return;
    }
    assignToPad(state.currentBank.letter, state.selectedPad.num, filepath);
}

function setupLibraryDrag(container) {
    container.querySelectorAll('.lib-file[data-library-path]').forEach(el => {
        makeDraggable(el, el.dataset.libraryPath);
    });
}

// ── Tag Cloud (dimension-aware) ──

// Full type code names for tooltips
const TYPE_CODE_NAMES = {
    KIK:'Kick', SNR:'Snare', CLP:'Clap', HAT:'Hi-Hat', PRC:'Percussion',
    CYM:'Cymbal', RIM:'Rimshot', BRK:'Break/Loop', DRM:'Drum',
    BAS:'Bass', GTR:'Guitar', KEY:'Keys/Piano', SYN:'Synth', PAD:'Pad',
    STR:'Strings', BRS:'Brass', PLK:'Pluck', WND:'Woodwind', VOX:'Vocal',
    FX:'FX', AMB:'Ambient', FLY:'Foley', TPE:'Tape/Vinyl',
    RSR:'Riser', SFX:'Stinger',
};

// Dimension-aware active filters: {dimension: [values]}
state.activeFilters = {};

async function loadTagCloud() {
    try {
        const data = await api('/api/library/tags');
        if (data.error && !data.tags) {
            document.getElementById('tag-sections').innerHTML =
                `<div style="color:var(--text-muted);padding:20px;text-align:center">
                    Run <code>python scripts/tag_library.py</code> to build the tag database
                </div>`;
            return;
        }
        state.tagData = data;
        renderTagCloud();
    } catch (e) {
        document.getElementById('tag-sections').innerHTML =
            `<div style="color:var(--text-muted);padding:20px;text-align:center">Failed to load tags</div>`;
    }
}

function renderTagCloud() {
    const data = state.tagData;
    const sections = document.getElementById('tag-sections');
    const out = [];

    out.push(renderTagSection('Type', data.type_codes, 'type_code'));
    out.push(renderTagSection('Vibe', data.vibes, 'vibe'));
    out.push(renderTagSection('Texture', data.textures, 'texture'));
    out.push(renderTagSection('Genre', data.genres, 'genre'));
    out.push(renderTagSection('Energy', data.energies, 'energy'));
    out.push(renderTagSection('Source', data.sources, 'source'));
    out.push(renderTagSection('Playability', data.playabilities, 'playability'));

    const bpmTags = {};
    for (const [bpm, count] of Object.entries(data.bpms || {})) {
        bpmTags[bpm + 'bpm'] = count;
    }
    out.push(renderTagSection('BPM', bpmTags, 'bpm'));

    sections.innerHTML = html`${out}`;
    renderActiveTags();
}

function renderTagSection(title, tagMap, dimension) {
    if (!tagMap || Object.keys(tagMap).length === 0) return '';

    const entries = Object.entries(tagMap).sort((a, b) => b[1] - a[1]);
    const maxCount = entries[0]?.[1] || 1;
    const active = state.activeFilters[dimension] || [];

    const chips = entries.map(([tag, count]) => {
        const ratio = count / maxCount;
        const size = ratio > 0.7 ? 5 : ratio > 0.4 ? 4 : ratio > 0.2 ? 3 : ratio > 0.1 ? 2 : 1;
        const isActive = active.includes(tag);
        const tooltip = TYPE_CODE_NAMES[tag] ? `${TYPE_CODE_NAMES[tag]} (${count})` : `${count} samples`;
        return html`<span class="tag tag-size-${size} tag-dim-${dimension} ${isActive ? 'active' : ''}"
                       data-action="toggle-tag" data-dim="${dimension}" data-tag="${tag}"
                       title="${tooltip}">${tag}<span class="tag-count">${count}</span></span>`;
    });

    return html`<div class="tag-section">
        <div class="tag-section-title">${title}</div>
        <div class="tag-cloud">${chips}</div></div>`;
}

function toggleTag(dimension, tag) {
    if (!state.activeFilters[dimension]) {
        state.activeFilters[dimension] = [];
    }
    const arr = state.activeFilters[dimension];
    const idx = arr.indexOf(tag);
    if (idx >= 0) {
        arr.splice(idx, 1);
        if (arr.length === 0) delete state.activeFilters[dimension];
    } else {
        arr.push(tag);
    }
    renderTagCloud();
    if (Object.keys(state.activeFilters).length > 0) {
        fetchByTags();
    } else {
        document.getElementById('tag-results').innerHTML = '';
    }
}

function renderActiveTags() {
    const container = document.getElementById('active-tags');
    const allFilters = [];
    for (const [dim, vals] of Object.entries(state.activeFilters)) {
        for (const v of vals) {
            allFilters.push({dim, val: v});
        }
    }
    if (allFilters.length === 0) {
        container.innerHTML = '';
        return;
    }
    container.innerHTML = html`${allFilters.map(f =>
        html`<span class="active-tag tag-dim-${f.dim}" data-action="toggle-tag" data-dim="${f.dim}" data-tag="${f.val}">${f.val}<span class="remove">&times;</span></span>`
    )}`;
}

async function fetchByTags() {
    const params = [];
    for (const [dim, vals] of Object.entries(state.activeFilters)) {
        for (const v of vals) params.push(`${dim}=${encodeURIComponent(v)}`);
    }
    try {
        const data = await api(`/api/library/by-tag?${params.join('&')}&limit=50`);
        renderTagResults(data);
    } catch (e) {
        toast(`Tag filter failed: ${e.message}`, 'error');
    }
}

function renderTagResults(data) {
    const container = document.getElementById('tag-results');
    if (!data.results || data.results.length === 0) {
        container.innerHTML = '<div class="tag-results-header">No matches</div>';
        return;
    }

    const out = [html`<div class="tag-results-header">${data.total} matches</div>`];
    for (const r of data.results) {
        const dur = r.duration ? `${r.duration.toFixed(1)}s` : '';
        const code = r.type_code || '';
        const meta = [code, r.bpm ? r.bpm + 'bpm' : '', r.key || '', dur].filter(Boolean).join(' · ');
        out.push(html`<div class="lib-item lib-file" data-library-path="${r.path}">
            <span class="lib-drag-handle" title="Drag to a pad">⠿</span>
            <button class="lib-play" data-action="preview-library" data-path="${r.path}" title="Preview">▶</button>
            <span class="lib-name" title="${r.path}">${truncate(r.name, 26)}</span>
            <span class="lib-size">${meta}</span>
        </div>`);
    }
    container.innerHTML = html`${out}`;
    setupLibraryDrag(container);
}

// ── Toast ──
function toast(msg, type = '') {
    const el = document.getElementById('toast');
    el.textContent = msg;
    el.className = `toast show ${type}`;
    clearTimeout(el._timer);
    el._timer = setTimeout(() => el.className = 'toast hidden', 3000);
}

// ── Utils ──
// escapeHtml / html`` / raw() live at the top of the file.

function truncate(str, len) {
    const s = String(str ?? '');
    return s.length > len ? s.slice(0, len) + '...' : s;
}

/* Old vibe draft helpers removed — superseded by stepped workflow */

function vibeProgressPercent(status) {
    return {
        starting: 8,
        generating: 18,
        reviewed: 25,
        saving: 45,
        loading: 65,
        fetching: 82,
        done: 100,
        error: 100,
    }[status] || 20;
}

// ── Tutorial ──
async function showTutorial() {
    document.getElementById('tutorial-overlay').classList.remove('hidden');

    // Load stats
    try {
        const stats = await api('/api/library/stats');
        const filledPads = state.banks.reduce((sum, b) =>
            sum + b.pads.filter(p => p.status === 'filled').length, 0);

        document.getElementById('tutorial-stats').innerHTML = html`
            <div class="stat-item">
                <span class="stat-value">${stats.total.toLocaleString()}</span>
                <span class="stat-label">samples in library</span>
            </div>
            <div class="stat-item">
                <span class="stat-value">${filledPads}/120</span>
                <span class="stat-label">pads filled</span>
            </div>
            <div class="stat-item">
                <span class="stat-value">${stats.pending_packs}</span>
                <span class="stat-label">packs to ingest</span>
            </div>
        `;
    } catch (e) {
        document.getElementById('tutorial-stats').innerHTML = '';
    }
}

function hideTutorial() {
    document.getElementById('tutorial-overlay').classList.add('hidden');
    localStorage.setItem('jambox-tutorial-seen', '1');
}

// ── Ingest Downloads ──
async function ingestDownloads() {
    toast('Ingesting sample packs from Downloads...');
    document.getElementById('settings-menu').classList.add('hidden');
    closePowerMenu();

    try {
        const result = await api('/api/pipeline/ingest', { method: 'POST' });
        if (result.ok) {
            toast(result.summary || 'Ingest complete', 'success');
        } else {
            toast(result.error || 'Ingest failed', 'error');
        }
    } catch (e) {
        toast('Ingest error: ' + e.message, 'error');
    }
}

// ── File Watcher ──
let watcherPolling = null;

async function checkWatcherStatus() {
    try {
        const result = await api('/api/pipeline/watcher/status');
        updateWatcherUI(result.running, result.recent || []);
    } catch (e) {
        // Watcher API not available
    }
}

function updateWatcherUI(running, recent) {
    const btn = document.getElementById('btn-watcher');
    const dot = document.getElementById('watcher-dot');

    if (running) {
        btn.classList.add('watching');
        dot.classList.add('active');
    } else {
        btn.classList.remove('watching');
        dot.classList.remove('active');
    }

    // Update feed if visible
    const feed = document.getElementById('watcher-feed');
    if (!feed.classList.contains('hidden') && recent.length > 0) {
        renderWatcherFeed(recent);
    }
}

async function toggleWatcher() {
    const btn = document.getElementById('btn-watcher');
    const isRunning = btn.classList.contains('watching');

    try {
        if (isRunning) {
            await api('/api/pipeline/watcher/stop', { method: 'POST' });
            toast('Watcher stopped', 'success');
            btn.classList.remove('watching');
            document.getElementById('watcher-dot').classList.remove('active');
            stopWatcherPolling();
        } else {
            toast('Starting file watcher...');
            const result = await api('/api/pipeline/watcher/start', { method: 'POST' });
            if (result.ok) {
                toast('Watcher active — monitoring ~/Downloads', 'success');
                btn.classList.add('watching');
                document.getElementById('watcher-dot').classList.add('active');
                startWatcherPolling();
            } else {
                toast(result.error || 'Failed to start watcher', 'error');
            }
        }
    } catch (e) {
        toast('Watcher error: ' + e.message, 'error');
    }
}

function watcherFeedVisible() {
    const feed = document.getElementById('watcher-feed');
    return !!feed && !feed.classList.contains('hidden');
}

// The status poll only runs while the activity feed is open.
function startWatcherPolling() {
    if (watcherPolling || !watcherFeedVisible()) return;
    watcherPolling = setInterval(async () => {
        if (!watcherFeedVisible()) {
            stopWatcherPolling();
            return;
        }
        try {
            const result = await api('/api/pipeline/watcher/status');
            updateWatcherUI(result.running, result.recent || []);
        } catch (e) {}
    }, 5000);
}

function stopWatcherPolling() {
    if (watcherPolling) {
        clearInterval(watcherPolling);
        watcherPolling = null;
    }
}

function toggleWatcherFeed() {
    const feed = document.getElementById('watcher-feed');
    if (feed.classList.contains('hidden')) {
        feed.classList.remove('hidden');
        checkWatcherStatus();
        startWatcherPolling();
    } else {
        feed.classList.add('hidden');
        stopWatcherPolling();
    }
}

function renderWatcherFeed(entries) {
    const list = document.getElementById('watcher-feed-list');
    if (!entries.length) {
        list.innerHTML = '<div class="watcher-empty">No recent activity</div>';
        return;
    }
    list.innerHTML = html`${entries.slice().reverse().map(e => {
        const time = new Date(e.timestamp).toLocaleTimeString();
        const cats = e.categories ? Object.entries(e.categories).map(
            ([cat, n]) => `${cat.split('/').pop()}: ${n}`
        ).join(', ') : '';
        return html`<div class="watcher-entry">
            <div class="watcher-entry-time">${time}</div>
            <div class="watcher-entry-name">${e.source}</div>
            <div class="watcher-entry-detail">${e.samples} sample${e.samples !== 1 ? 's' : ''} ${cats ? '— ' + cats : ''}</div>
        </div>`;
    })}`;
}

// ── Disk Panel ──

async function toggleDiskPanel() {
    const panel = document.getElementById('disk-panel');
    if (panel.classList.contains('hidden')) {
        panel.classList.remove('hidden');
        loadDiskReport();
    } else {
        panel.classList.add('hidden');
    }
}

function closeDiskPanel() {
    document.getElementById('disk-panel').classList.add('hidden');
}

async function loadDiskReport() {
    const el = document.getElementById('disk-report');
    try {
        const d = await api('/api/pipeline/disk-report');
        const freeClass = d.disk_free < 500 * 1024 * 1024 ? 'disk-warn' : 'disk-ok';
        el.innerHTML = html`
            <div>Disk free: <span class="${freeClass}">${d.disk_free_str}</span></div>
            <div>Downloads: ${d.downloads_str}</div>
            <div>Cleanable: <strong>${d.cleanable_str}</strong> (${d.cleanable_count} ingested items)</div>
            <div>Archive (_RAW-DOWNLOADS): ${d.archive_str}</div>
            <div>Sample library: ${d.library_str}</div>
        `;
        document.getElementById('downloads-path-input').value = d.downloads_path;
    } catch (e) {
        el.innerHTML = '<div style="color:var(--text-dim)">Could not load disk report</div>';
    }
}

async function runCleanup(purgeArchive) {
    const action = purgeArchive ? 'Clean Downloads + purge archive' : 'Clean Downloads';
    if (!confirm(`${action}? This permanently deletes already-ingested files.`)) return;

    toast('Cleaning up...');
    try {
        const result = await api('/api/pipeline/cleanup', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({purge_archive: purgeArchive}),
        });
        if (result.ok) {
            toast(`Freed ${result.freed_str} (${result.count} items removed)`, 'success');
            loadDiskReport();
        } else {
            toast(result.error || 'Cleanup failed', 'error');
        }
    } catch (e) {
        toast('Cleanup failed: ' + e.message, 'error');
    }
}

async function setDownloadsPath() {
    const path = document.getElementById('downloads-path-input').value.trim();
    if (!path) return;
    try {
        const result = await api('/api/pipeline/downloads-path', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({path}),
        });
        if (result.ok) {
            toast(`Downloads path set to: ${result.path}`, 'success');
        } else {
            toast(result.error || 'Invalid path', 'error');
        }
    } catch (e) {
        toast('Failed: ' + e.message, 'error');
    }
}

// Also make the watcher button show the feed on right-click
document.addEventListener('DOMContentLoaded', () => {
    const btn = document.getElementById('btn-watcher');
    if (btn) {
        btn.addEventListener('contextmenu', (e) => {
            e.preventDefault();
            toggleWatcherFeed();
        });
    }
});

// ── Bank Edit ──
function openBankEdit() {
    if (!state.currentBank) return;
    const b = state.currentBank;
    document.getElementById('edit-bank-letter').textContent = b.letter.toUpperCase();
    document.getElementById('edit-bank-name').value = b.name || '';
    document.getElementById('edit-bank-bpm').value = b.bpm || '';
    document.getElementById('edit-bank-key').value = b.key || '';
    document.getElementById('edit-bank-notes').value = b.notes || '';
    document.getElementById('bank-edit-modal').classList.remove('hidden');
}

function closeBankEdit() {
    document.getElementById('bank-edit-modal').classList.add('hidden');
}

async function saveBankEdit() {
    const letter = state.currentBank.letter;
    const data = {
        name: document.getElementById('edit-bank-name').value.trim(),
        bpm: document.getElementById('edit-bank-bpm').value || null,
        key: document.getElementById('edit-bank-key').value.trim() || null,
        notes: document.getElementById('edit-bank-notes').value.trim(),
    };

    try {
        const result = await api(`/api/banks/${letter}`, {
            method: 'PUT',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(data),
        });
        if (!result.ok) {
            toast(result.error || 'Failed to save bank settings', 'error');
            return;
        }

        closeBankEdit();
        const updated = await api(`/api/banks/${letter}`);
        if (updated.error) {
            toast(updated.error, 'error');
            return;
        }
        const idx = state.banks.findIndex(b => b.letter === letter);
        if (idx >= 0) state.banks[idx] = updated;
        switchBank(updated);
        toast('Bank settings saved', 'success');
    } catch (e) {
        toast(`Bank save failed: ${e.message}`, 'error');
    }
}

// ── Drag & Drop ──
// Pads are re-rendered often (bank switch, SD scan, saves), so drag/drop is
// handled by listeners on the #pad-grid container, installed once at init.
// renderPadGrid sets `draggable` on on-card pads while the SD card is mounted.
function installPadGridDnD() {
    const grid = document.getElementById('pad-grid');
    if (!grid) return;

    const padFromEvent = (e) => {
        const target = eventElement(e);
        const el = target ? target.closest('.pad') : null;
        return el && grid.contains(el) ? el : null;
    };

    // Card pad drag start (reorganize pads on the SD card)
    grid.addEventListener('dragstart', (e) => {
        const el = padFromEvent(e);
        if (!el || !state.currentBank) return;
        if (!el.classList.contains('on-card') || !state.sdMounted) return;
        const bank = state.currentBank.letter.toUpperCase();
        const padNum = parseInt(el.dataset.num, 10);
        e.dataTransfer.setData('application/x-card-pad', JSON.stringify({bank, pad: padNum}));
        e.dataTransfer.effectAllowed = 'move';
        el.classList.add('dragging');
    });

    grid.addEventListener('dragend', (e) => {
        const el = padFromEvent(e);
        if (el) el.classList.remove('dragging');
    });

    grid.addEventListener('dragover', (e) => {
        const el = padFromEvent(e);
        if (!el) return;
        e.preventDefault();
        const hasCardPad = e.dataTransfer.types.includes('application/x-card-pad');
        e.dataTransfer.dropEffect = hasCardPad ? 'move' : 'copy';
        el.classList.add('drag-over');
    });

    grid.addEventListener('dragleave', (e) => {
        const el = padFromEvent(e);
        if (!el) return;
        // Moving between a pad's own children is not leaving the pad
        if (e.relatedTarget instanceof Node && el.contains(e.relatedTarget)) return;
        el.classList.remove('drag-over');
    });

    grid.addEventListener('drop', (e) => {
        const el = padFromEvent(e);
        if (!el) return;
        e.preventDefault();
        el.classList.remove('drag-over');
        if (!state.currentBank) return;
        const targetPadNum = parseInt(el.dataset.num, 10);

        // Card pad-to-pad reorganization
        const cardPadData = e.dataTransfer.getData('application/x-card-pad');
        if (cardPadData) {
            try {
                const src = JSON.parse(cardPadData);
                const dstBank = state.currentBank.letter.toUpperCase();
                if (src.bank === dstBank && src.pad === targetPadNum) return;
                reorganizeCard([{
                    from: {bank: src.bank, pad: src.pad},
                    to: {bank: dstBank, pad: targetPadNum},
                }]);
            } catch (err) {
                toast('Drag error: ' + err.message, 'error');
            }
            return;
        }

        // Check for library drag
        const libraryPath = e.dataTransfer.getData('application/x-library-path');
        if (libraryPath) {
            assignToPad(state.currentBank.letter, targetPadNum, libraryPath);
            return;
        }

        // OS file drop
        if (e.dataTransfer.files && e.dataTransfer.files.length > 0) {
            uploadToPad(state.currentBank.letter, targetPadNum, e.dataTransfer.files[0]);
        }
    });
}

async function assignToPad(bankLetter, padNum, libraryPath) {
    toast(`Assigning to ${bankLetter.toUpperCase()} Pad ${padNum}...`);
    try {
        const result = await api('/api/audio/assign', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({bank: bankLetter, pad: padNum, library_path: libraryPath}),
        });
        if (result.ok) {
            toast(result.message, 'success');
            // Refresh bank
            const updated = await api(`/api/banks/${bankLetter}`);
            const idx = state.banks.findIndex(b => b.letter === bankLetter);
            if (idx >= 0) state.banks[idx] = updated;
            if (state.currentBank.letter === bankLetter) {
                state.currentBank = updated;
                renderPadGrid(updated);
                if (state.selectedPad && state.selectedPad.num === padNum) {
                    const pad = updated.pads.find(p => p.num === padNum);
                    if (pad) selectPad(pad);
                }
            }
        } else {
            toast(result.error || 'Assign failed', 'error');
        }
    } catch (e) {
        toast('Assign error: ' + e.message, 'error');
    }
}

async function uploadToPad(bankLetter, padNum, file) {
    const audioExts = ['.wav', '.aif', '.aiff', '.mp3', '.flac', '.ogg', '.m4a'];
    const ext = file.name.substring(file.name.lastIndexOf('.')).toLowerCase();
    if (!audioExts.includes(ext)) {
        toast(`Unsupported format: ${ext}`, 'error');
        return;
    }

    toast(`Uploading ${file.name}...`);
    const formData = new FormData();
    formData.append('bank', bankLetter);
    formData.append('pad', padNum);
    formData.append('file', file);

    try {
        // No Content-Type header: the browser sets the multipart boundary itself.
        const result = await api('/api/audio/upload', { method: 'POST', body: formData });
        if (result.ok) {
            toast(result.message, 'success');
            const updated = await api(`/api/banks/${bankLetter}`);
            const idx = state.banks.findIndex(b => b.letter === bankLetter);
            if (idx >= 0) state.banks[idx] = updated;
            if (state.currentBank.letter === bankLetter) {
                state.currentBank = updated;
                renderPadGrid(updated);
                if (state.selectedPad && state.selectedPad.num === padNum) {
                    const pad = updated.pads.find(p => p.num === padNum);
                    if (pad) selectPad(pad);
                }
            }
        } else {
            toast(result.error || 'Upload failed', 'error');
        }
    } catch (e) {
        toast('Upload error: ' + e.message, 'error');
    }
}

function makeDraggable(el, libraryPath) {
    el.draggable = true;
    el.addEventListener('dragstart', (e) => {
        e.dataTransfer.setData('application/x-library-path', libraryPath);
        e.dataTransfer.effectAllowed = 'copy';
        el.classList.add('dragging');
    });
    el.addEventListener('dragend', () => {
        el.classList.remove('dragging');
        document.querySelectorAll('.pad.drag-over').forEach(p => p.classList.remove('drag-over'));
    });
}

// ═══════════════════════════════════════════════════════
// ── Presets & Sets ──
// ═══════════════════════════════════════════════════════

let presetData = null;
let presetCategory = null;
let presetPreviewRef = null;

function togglePresetSidebar() {
    const sidebar = document.getElementById('preset-sidebar');
    const isOpen = !sidebar.classList.contains('hidden');
    if (isOpen) {
        closePresetSidebar();
    } else {
        document.getElementById('sidebar')?.classList.add('hidden');
        document.getElementById('music-sidebar')?.classList.add('hidden');
        sidebar.classList.remove('hidden');
        if (!presetData) loadPresets();
    }
}

function closePresetSidebar() {
    document.getElementById('preset-sidebar').classList.add('hidden');
}

function switchPresetTab(tab) {
    document.querySelectorAll('#preset-sidebar .sidebar-tab').forEach(t =>
        t.classList.toggle('active', t.dataset.tab === tab));
    document.getElementById('preset-tab-browse')?.classList.toggle('hidden', tab !== 'browse');
    document.getElementById('preset-tab-search')?.classList.toggle('hidden', tab !== 'search');
    document.getElementById('preset-preview')?.classList.add('hidden');
}

async function loadPresets(category) {
    try {
        // Load categories
        const cats = await api('/api/presets/categories');
        renderPresetCategories(cats.categories);

        // Load presets
        let url = '/api/presets';
        if (category) url += `?category=${category}`;
        const data = await api(url);
        presetData = data.presets;
        renderPresetCards(data.presets, 'preset-list');
    } catch (e) {
        document.getElementById('preset-list').innerHTML =
            '<div style="padding:16px;color:var(--text-dim)">Error loading presets</div>';
    }
}

function renderPresetCategories(categories) {
    const el = document.getElementById('preset-categories');
    const out = [html`<button class="preset-cat-pill ${!presetCategory ? 'active' : ''}" data-action="filter-preset-category">All</button>`];
    for (const cat of (categories || [])) {
        if (cat.count === 0) continue;
        const active = presetCategory === cat.name ? 'active' : '';
        out.push(html`<button class="preset-cat-pill ${active}" data-action="filter-preset-category" data-category="${cat.name}">${cat.name} (${cat.count})</button>`);
    }
    el.innerHTML = html`${out}`;
}

function filterPresetCategory(cat) {
    presetCategory = cat;
    loadPresets(cat);
}

function renderPresetCards(presets, elId) {
    const el = document.getElementById(elId);
    if (!presets || !presets.length) {
        el.innerHTML = '<div style="padding:16px;color:var(--text-dim)">No presets found</div>';
        return;
    }
    // Drag start is handled by the delegated listener in installDelegatedHandlers.
    el.innerHTML = html`${presets.map(p => html`
        <div class="preset-card" draggable="true"
             data-preset-ref="${p.ref}" data-action="preview-preset">
            <div class="preset-card-name">${p.name}</div>
            <div class="preset-card-meta">${p.bpm || '—'} BPM · ${p.key || '—'} · ${p.category}</div>
            ${p.vibe ? html`<div class="preset-card-vibe">${String(p.vibe).substring(0, 60)}</div>` : ''}
            ${p.tags?.length ? html`<div class="preset-card-tags">${p.tags.slice(0, 6).map(t => html`<span class="preset-tag">${t}</span>`)}</div>` : ''}
        </div>
    `)}`;
}

async function previewPreset(ref) {
    let data;
    try {
        data = await api(`/api/presets/${ref}`);
    } catch (e) {
        toast(`Failed to load preset: ${e.message}`, 'error');
        return;
    }
    if (!data || data.error) {
        toast(data?.error || 'Preset not found', 'error');
        return;
    }

    presetPreviewRef = ref;

    // Hide browse/search, show preview
    document.getElementById('preset-tab-browse')?.classList.add('hidden');
    document.getElementById('preset-tab-search')?.classList.add('hidden');
    const preview = document.getElementById('preset-preview');
    preview.classList.remove('hidden');

    // Header
    document.getElementById('preset-preview-header').innerHTML = html`
        <h4>${data.name}</h4>
        <div style="font-size:11px;color:var(--text-dim)">${data.bpm || '—'} BPM · ${data.key || '—'} · ${data.category || ''}</div>
        ${data.vibe ? html`<div style="font-size:11px;color:var(--text-muted);font-style:italic;margin-top:4px">${data.vibe}</div>` : ''}
        ${data.tags?.length ? html`<div style="margin-top:6px">${joinHtml(data.tags.map(t => html`<span class="preset-tag">${t}</span>`), ' ')}</div>` : ''}
    `;

    // Pad grid — show scale mapping note if available
    const padsEl = document.getElementById('preset-preview-pads');
    const scaleMap = data.scale_mapping?.pads || {};
    const out = [];
    for (let i = 1; i <= 12; i++) {
        const desc = data.pads?.[i] || data.pads?.[String(i)] || '';
        const note = scaleMap[i] || scaleMap[String(i)] || '';
        out.push(html`<div class="preset-preview-pad">
            <div class="preset-preview-pad-num">${i}${note ? html` <span style="color:var(--accent);font-size:10px">${note}</span>` : ''}</div>
            <div class="preset-preview-pad-desc">${desc || '—'}</div>
        </div>`);
    }

    // Show patterns info if available
    if (data.patterns?.length) {
        out.push(html`<div style="margin-top:12px;padding-top:8px;border-top:1px solid var(--border)">
            <div style="font-size:11px;color:var(--text-dim);margin-bottom:6px">Patterns:</div>
            ${joinHtml(data.patterns.map(p => html`<span class="preset-tag">${p.name} (${p.type})</span>`), ' ')}
        </div>`);
    }
    padsEl.innerHTML = html`${out}`;

    // Show/update generate patterns button
    const loadBtn = document.getElementById('btn-load-preset');
    if (data.patterns?.length && loadBtn) {
        // Add generate patterns button after load button if not already there
        let genBtn = document.getElementById('btn-gen-preset-patterns');
        if (!genBtn) {
            genBtn = document.createElement('button');
            genBtn.id = 'btn-gen-preset-patterns';
            genBtn.className = 'btn';
            genBtn.textContent = 'Generate Patterns';
            loadBtn.parentNode.appendChild(genBtn);
        }
        // Re-bind every time so the button targets the preset being shown
        genBtn.onclick = () => generateScalePatterns(ref);
    } else {
        document.getElementById('btn-gen-preset-patterns')?.remove();
    }
}

function closePresetPreview() {
    document.getElementById('preset-preview').classList.add('hidden');
    const tab = document.querySelector('#preset-sidebar .sidebar-tab.active');
    const tabName = tab?.dataset.tab || 'browse';
    document.getElementById(`preset-tab-${tabName}`)?.classList.remove('hidden');
    presetPreviewRef = null;
}

async function loadPreviewedPreset() {
    if (!presetPreviewRef || !state.currentBank) return;
    const bank = state.currentBank.letter;

    try {
        const result = await api('/api/presets/load', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({ref: presetPreviewRef, bank}),
        });
        if (result.ok) {
            toast(`Loaded "${result.name}" to Bank ${bank.toUpperCase()}`, 'success');
            closePresetPreview();
            closePresetSidebar();
            await refreshBanks();
        } else {
            toast(result.error || 'Load failed', 'error');
        }
    } catch (e) {
        toast('Load failed: ' + e.message, 'error');
    }
}

// Drag preset to bank tab
function dragPreset(event, ref) {
    event.dataTransfer.setData('application/x-preset-ref', ref);
    event.dataTransfer.effectAllowed = 'copy';
}

// Bank tabs are re-rendered by renderBankTabs, so preset drops are handled by
// listeners on the #bank-tabs container, installed once at init.
function installBankTabDnD() {
    const nav = document.getElementById('bank-tabs');
    if (!nav) return;

    const tabFromEvent = (e) => {
        const target = eventElement(e);
        const tab = target ? target.closest('.bank-tab') : null;
        return tab && nav.contains(tab) ? tab : null;
    };

    nav.addEventListener('dragover', (e) => {
        const tab = tabFromEvent(e);
        if (!tab) return;
        if (e.dataTransfer.types.includes('application/x-preset-ref')) {
            e.preventDefault();
            e.dataTransfer.dropEffect = 'copy';
            tab.classList.add('preset-drop-target');
        }
    });

    nav.addEventListener('dragleave', (e) => {
        const tab = tabFromEvent(e);
        if (!tab) return;
        if (e.relatedTarget instanceof Node && tab.contains(e.relatedTarget)) return;
        tab.classList.remove('preset-drop-target');
    });

    nav.addEventListener('drop', async (e) => {
        const tab = tabFromEvent(e);
        if (!tab) return;
        e.preventDefault();
        tab.classList.remove('preset-drop-target');
        const ref = e.dataTransfer.getData('application/x-preset-ref');
        if (!ref) return;
        const letter = tab.dataset.letter;
        try {
            const result = await api('/api/presets/load', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({ref, bank: letter}),
            });
            if (result.ok) {
                toast(`Loaded preset to Bank ${letter.toUpperCase()}`, 'success');
                await refreshBanks();
            } else {
                toast(result.error || 'Preset load failed', 'error');
            }
        } catch (err) {
            toast('Drop failed: ' + err.message, 'error');
        }
    });
}

async function searchPresets(query) {
    if (!query || query.length < 2) return;
    switchPresetTab('search');
    const data = await api(`/api/presets?q=${encodeURIComponent(query)}`);
    renderPresetCards(data.presets || [], 'preset-search-results');
}

// Save current bank as preset
async function saveAsPreset() {
    if (!state.currentBank) return;
    const name = prompt('Preset name:', state.currentBank.name || '');
    if (!name) return;
    const category = prompt('Category (genre, utility, song-kits, palette, community):', 'community');
    if (!category) return;
    const vibe = prompt('Vibe description (one line):', '');

    try {
        const result = await api(`/api/presets/from-bank/${state.currentBank.letter}`, {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({name, category, vibe}),
        });
        if (result.ok) {
            toast(`Saved as preset: ${result.ref}`, 'success');
            presetData = null; // force reload
            closeBankEdit();
        } else {
            toast(result.error || 'Save failed', 'error');
        }
    } catch (e) {
        toast('Save failed: ' + e.message, 'error');
    }
}

async function refreshBanks() {
    try {
        const data = await api('/api/banks');
        if (!Array.isArray(data)) {
            toast(data.error || 'Failed to refresh banks', 'error');
            return;
        }
        state.banks = data;
        renderBankTabs();
        if (state.currentBank) {
            const updated = data.find(b => b.letter === state.currentBank.letter);
            if (updated) switchBank(updated);
        }
    } catch (e) {
        toast(`Failed to refresh banks: ${e.message}`, 'error');
    }
}

// My Music — Plex-Powered Personal Music Library Browser
// ═══════════════════════════════════════════════════════

let musicBrowseData = null;
let musicCurrentTab = 'artists';

// btn-my-music removed — now accessed via unified Browse button

function toggleMusicSidebar() {
    const sidebar = document.getElementById('music-sidebar');
    const isOpen = !sidebar.classList.contains('hidden');
    if (isOpen) {
        closeMusicSidebar();
    } else {
        document.getElementById('sidebar')?.classList.add('hidden');
        document.getElementById('preset-sidebar')?.classList.add('hidden');
        sidebar.classList.remove('hidden');
        if (!musicBrowseData) loadMusicBrowse();
    }
}

function closeMusicSidebar() {
    document.getElementById('music-sidebar').classList.add('hidden');
}

async function loadMusicBrowse() {
    try {
        const status = await api('/api/music/status');
        const bar = document.getElementById('music-status-bar');
        if (status.source === 'plex') {
            bar.innerHTML = html`<span class="plex-badge">PLEX</span> ${status.track_count.toLocaleString()} tracks · ${status.mood_count} moods · ${status.style_count} styles`;
        } else {
            bar.textContent = `${status.track_count?.toLocaleString() || 0} tracks (ID3)`;
        }

        const data = await api('/api/music/browse');
        musicBrowseData = data;
        renderMusicArtists(data.artists || []);
        renderMusicMoods(data.moods || {});
        renderMusicStyles(data.styles || {});
    } catch (e) {
        document.getElementById('music-artists-list').innerHTML =
            '<div style="padding:16px;color:var(--text-dim)">Plex not available.<br>Check database path.</div>';
    }
}

function switchMusicTab(tab) {
    musicCurrentTab = tab;
    document.querySelectorAll('#music-sidebar .sidebar-tab').forEach(t =>
        t.classList.toggle('active', t.dataset.tab === tab));
    ['artists', 'moods', 'styles', 'search'].forEach(id =>
        document.getElementById(`music-tab-${id}`)?.classList.toggle('hidden', tab !== id));
    document.getElementById('music-detail').classList.add('hidden');
    document.getElementById('music-tag-results').classList.add('hidden');
}

function renderMusicArtists(artists) {
    const el = document.getElementById('music-artists-list');
    el.innerHTML = html`${artists.filter(a => a.name).map(a => html`
        <div class="music-item" data-action="load-artist" data-artist="${a.name}">
            <span class="music-item-name">${a.name}</span>
            <span class="music-item-meta">${a.album_count} albums · ${a.track_count} tracks</span>
        </div>
    `)}`;
}

function renderMusicMoods(moods) {
    const el = document.getElementById('music-moods-list');
    const max = Math.max(...Object.values(moods), 1);
    el.innerHTML = joinHtml(Object.entries(moods).map(([mood, count]) => {
        const size = 0.7 + (count / max) * 0.6;
        const opacity = 0.5 + (count / max) * 0.5;
        return html`<span class="mood-tag" style="font-size:${size}em;opacity:${opacity}"
                      data-action="load-mood" data-mood="${mood}" title="${count} tracks">${mood}</span>`;
    }), ' ');
}

function renderMusicStyles(styles) {
    const el = document.getElementById('music-styles-list');
    const max = Math.max(...Object.values(styles), 1);
    el.innerHTML = joinHtml(Object.entries(styles).map(([style, count]) => {
        const size = 0.7 + (count / max) * 0.5;
        const opacity = 0.5 + (count / max) * 0.5;
        return html`<span class="style-tag" style="font-size:${size}em;opacity:${opacity}"
                      data-action="load-style" data-style="${style}" title="${count} tracks">${style}</span>`;
    }), ' ');
}

async function loadMoodResults(mood) {
    document.querySelectorAll('#music-sidebar .sidebar-tab-content').forEach(t => t.classList.add('hidden'));
    const container = document.getElementById('music-tag-results');
    container.classList.remove('hidden');
    document.getElementById('music-tag-results-title').textContent = `Mood: ${mood}`;
    document.getElementById('music-tag-results-list').innerHTML = '<div style="padding:16px;color:var(--text-dim)">Loading...</div>';

    const data = await api(`/api/music/mood/${encodeURIComponent(mood)}`);
    renderTrackResults(data.results || [], 'music-tag-results-list');
}

async function loadStyleResults(style) {
    document.querySelectorAll('#music-sidebar .sidebar-tab-content').forEach(t => t.classList.add('hidden'));
    const container = document.getElementById('music-tag-results');
    container.classList.remove('hidden');
    document.getElementById('music-tag-results-title').textContent = `Style: ${style}`;
    document.getElementById('music-tag-results-list').innerHTML = '<div style="padding:16px;color:var(--text-dim)">Loading...</div>';

    const data = await api(`/api/music/style/${encodeURIComponent(style)}`);
    renderTrackResults(data.results || [], 'music-tag-results-list');
}

function renderTrackResults(tracks, elId) {
    const el = document.getElementById(elId);
    if (!tracks.length) {
        el.innerHTML = '<div style="padding:16px;color:var(--text-dim)">No tracks found</div>';
        return;
    }
    el.innerHTML = html`${tracks.map(r => {
        const thumb = safeUrl(r.thumb_url);
        return html`
        <div class="music-track">
            ${thumb ? html`<img class="music-track-art" src="${thumb}" data-hide-on-error />` : ''}
            <div class="music-track-info">
                <span class="music-track-title">${r.title || 'Unknown'}</span>
                <span class="music-item-meta">${r.artist || ''} · ${r.album || ''}</span>
            </div>
            <span class="music-track-dur">${r.duration_str || ''}</span>
            <button class="btn btn-sm btn-accent music-split-btn"
                    data-action="split-track" data-track-id="${r.id}" title="Split into stems">Split</button>
        </div>
    `;
    })}`;
}

async function loadArtist(name) {
    let data;
    try {
        data = await api(`/api/music/artist/${encodeURIComponent(name)}`);
    } catch (e) {
        toast(`Failed to load artist: ${e.message}`, 'error');
        return;
    }
    if (!data || data.error) return;

    document.querySelectorAll('#music-sidebar .sidebar-tab-content').forEach(t => t.classList.add('hidden'));
    const detail = document.getElementById('music-detail');
    detail.classList.remove('hidden');

    // Artist header with bio + vibes
    const header = document.getElementById('music-detail-header');
    const headerParts = [html`<h4 style="color:var(--accent);margin-bottom:4px">${data.name}</h4>`];
    if (data.vibes && data.vibes.length) {
        headerParts.push(html`<div class="music-vibes">${data.vibes.map(v => html`<span class="vibe-chip">${v}</span>`)}</div>`);
    }
    if (data.styles && data.styles.length) {
        headerParts.push(html`<div class="music-styles-line">${data.styles.slice(0, 5).join(' · ')}</div>`);
    }
    if (data.country && data.country.length) {
        headerParts.push(html`<div class="music-meta-line">${data.country.join(', ')}</div>`);
    }
    if (data.summary) {
        const bio = data.summary.length > 200 ? data.summary.substring(0, 200) + '...' : data.summary;
        headerParts.push(html`<div class="music-bio">${bio}</div>`);
    }
    header.innerHTML = html`${headerParts}`;

    // Albums and tracks
    const tracksEl = document.getElementById('music-detail-tracks');
    const out = [];
    for (const album of (data.albums || [])) {
        const artUrl = safeUrl(album.thumb_url);
        out.push(html`<div class="music-album-header">
            ${artUrl ? html`<img class="music-album-art" src="${artUrl}" data-hide-on-error />` : ''}
            <div>
                <span class="music-album-title">${album.title}</span>
                ${album.year ? html`<span class="music-album-year">${album.year}</span>` : ''}
                ${album.studio ? html`<span class="music-album-label">${album.studio}</span>` : ''}
            </div>
        </div>`);

        for (const t of (album.tracks || [])) {
            const vibeChips = (t.vibes || []).map(v => html`<span class="vibe-chip vibe-sm">${v}</span>`);
            out.push(html`
                <div class="music-track">
                    <span class="music-track-num">${t.track_num || ''}</span>
                    <div class="music-track-info">
                        <span class="music-track-title">${t.title}</span>
                        ${vibeChips.length ? html`<div class="music-track-vibes">${vibeChips}</div>` : ''}
                    </div>
                    <span class="music-track-dur">${t.duration_str || ''}</span>
                    <button class="btn btn-sm btn-accent music-split-btn"
                            data-action="split-track" data-track-id="${t.id}" title="Split into stems">Split</button>
                </div>
            `);
        }
    }
    tracksEl.innerHTML = html`${out}`;
}

function backToMusicBrowse() {
    document.getElementById('music-detail').classList.add('hidden');
    document.getElementById('music-tag-results').classList.add('hidden');
    const tabEl = document.getElementById(`music-tab-${musicCurrentTab}`);
    if (tabEl) tabEl.classList.remove('hidden');
}

let searchTimeout = null;
async function searchMyMusic(query) {
    if (searchTimeout) clearTimeout(searchTimeout);
    if (!query || query.length < 2) return;

    switchMusicTab('search');
    document.getElementById('music-search').value = query;

    searchTimeout = setTimeout(async () => {
        const data = await api(`/api/music/search?q=${encodeURIComponent(query)}`);
        renderTrackResults(data.results || [], 'music-search-results');
    }, 300);
}

async function splitTrack(trackId, btn) {
    const resetBtn = (label = 'Split') => {
        if (btn) {
            btn.disabled = false;
            btn.textContent = label;
        }
    };
    if (btn) {
        btn.disabled = true;
        btn.textContent = 'Splitting...';
    }

    let data;
    try {
        data = await api('/api/music/split', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({track_id: trackId}),
        });
    } catch (e) {
        toast(`Split failed: ${e.message}`, 'error');
        resetBtn();
        return;
    }

    if (data.error) {
        toast(`Split error: ${data.error}`, 'error');
        resetBtn();
        return;
    }

    toast(`Splitting: ${data.track}...`);

    try {
        const status = await pollJob(`/api/music/split/status/${data.job_id}`, {
            interval: 2000,
            maxMs: SPLIT_JOB_MAX_MS,
        });
        if (status.status === 'error') {
            toast(`Split error: ${status.result || status.error || 'unknown error'}`, 'error');
            resetBtn();
            return;
        }
        const result = status.result || {};
        const stems = result.stems || [];
        toast(`Split into ${stems.length} stems (${result.source})`, 'success');
        resetBtn('Done');
    } catch (e) {
        toast(`Split status failed: ${e.message}`, 'error');
        resetBtn();
    }
}

// ── Power Menu ──

let _blackoutPollTimer = null;

function stopBlackoutLivePoll() {
    if (_blackoutPollTimer) {
        clearInterval(_blackoutPollTimer);
        _blackoutPollTimer = null;
    }
}

function startBlackoutLivePoll() {
    stopBlackoutLivePoll();
    _blackoutPollTimer = setInterval(async () => {
        try {
            const b = await api('/api/blackout/status');
            renderBlackoutPanel(b);
        } catch (e) {
            /* keep last good render */
        }
    }, 4000);
}

let _powerMenuHandler = null;
let _powerMenuKeyHandler = null;

function closePowerMenu() {
    const menu = document.getElementById('power-menu');
    if (menu) menu.classList.add('hidden');
    stopBlackoutLivePoll();
    if (_powerMenuHandler) {
        document.removeEventListener('click', _powerMenuHandler);
        _powerMenuHandler = null;
    }
    if (_powerMenuKeyHandler) {
        document.removeEventListener('keydown', _powerMenuKeyHandler);
        _powerMenuKeyHandler = null;
    }
}

function togglePowerMenu() {
    const menu = document.getElementById('power-menu');
    if (!menu) return;
    if (!menu.classList.contains('hidden')) {
        closePowerMenu();
        return;
    }
    closePowerMenu();
    const settingsMenu = document.getElementById('settings-menu');
    if (settingsMenu) settingsMenu.classList.add('hidden');
    if (_settingsMenuHandler) {
        document.removeEventListener('click', _settingsMenuHandler);
        _settingsMenuHandler = null;
    }
    menu.classList.remove('hidden');
    fetchServerStatus();
    startBlackoutLivePoll();
    setTimeout(() => {
        _powerMenuHandler = (e) => {
            if (menu.contains(e.target) || e.target.closest('#btn-power')) return;
            closePowerMenu();
        };
        document.addEventListener('click', _powerMenuHandler);
        _powerMenuKeyHandler = (e) => {
            if (e.key === 'Escape') {
                e.preventDefault();
                closePowerMenu();
            }
        };
        document.addEventListener('keydown', _powerMenuKeyHandler);
    }, 0);
}

function renderBlackoutPanel(b) {
    const el = document.getElementById('blackout-body');
    if (!el) return;
    if (!b || !b.ok) {
        el.textContent = b && b.error ? String(b.error) : 'Blackout status unavailable';
        return;
    }
    const mode = b.vibe_parser_mode || 'base';
    const parserOk = !b.parser_needs_llm || b.parser_llm_ready;
    const parserLabel = !b.parser_needs_llm
        ? 'Parser: keyword / base (no LLM required)'
        : (b.parser_llm_ready
            ? `Parser: ${mode} (LLM reachable per config)`
            : `Parser: ${mode} \u2192 keyword fallback (no LLM)`);
    const evalOk = b.offline_eval_ready;
    const vs = b.vibe_sessions || {};
    const reviewed = vs.reviewed_count != null ? vs.reviewed_count : (vs.by_dataset_status && vs.by_dataset_status.reviewed) || 0;
    const total = vs.total != null ? vs.total : 0;
    const pat = b.pattern_training || {};
    const patternOk = !!pat.ready;
    const exp = b.training_export && b.training_export.summary;
    const exportLine = exp
        ? `Last export: ${exp.parse_examples || 0} parse / ${exp.draft_examples || 0} draft rows`
        : 'Export: run prepare_dataset.py when you have reviewed sessions';
    const lora = b.lora || {};
    const loraLine = lora.train_script
        ? `LoRA: train_lora.py + ${(lora.config_files || []).length} configs (GPU machine)`
        : 'LoRA: train script missing';

    const hm = b.host_metrics || {};
    const gpu = hm.gpu || {};
    let hostHtml = '';
    if (hm.error === 'psutil_not_installed') {
        hostHtml = html`<div class="blackout-live"><div class="blackout-live-title">Host</div><div class="blackout-live-row">${'pip install psutil (in the same venv as the web app)'}</div></div>`;
    } else if (typeof hm.cpu_percent === 'number') {
        const swapPart = (hm.swap_used_gb != null && hm.swap_used_gb > 0.05)
            ? ` \u00b7 swap ${hm.swap_used_gb} GB`
            : '';
        const loadPart = hm.load_1m != null ? ` \u00b7 load ${hm.load_1m}` : '';
        const ollPart = hm.ollama_rss_mb != null
            ? html`<div class="blackout-live-row">Ollama (all processes) RSS ~${hm.ollama_rss_mb} MB</div>`
            : '';
        const srvPart = hm.server_rss_mb != null
            ? html`<div class="blackout-live-row">Jambox Flask RSS ~${hm.server_rss_mb} MB</div>`
            : '';
        const gpuTitle = String(gpu.note || '').slice(0, 500);
        const gpuLabel = gpu.label || 'GPU';
        hostHtml = html`<div class="blackout-live">
            <div class="blackout-live-title">Host (this machine)</div>
            <div class="blackout-live-row">CPU ${hm.cpu_percent}% \u00b7 RAM ${hm.memory_percent}% (${hm.memory_used_gb} / ${hm.memory_total_gb} GB)${swapPart}${loadPart}</div>
            <div class="blackout-live-row" title="${gpuTitle}">${gpuLabel}: ${gpu.utilization_percent != null ? gpu.utilization_percent + '%' : 'utilization n/a'} \u2014 Activity Monitor \u2192 GPU History</div>
            ${ollPart}${srvPart}
        </div>`;
    }

    const live = b.live_crunch || {};
    const cp = live.retag_checkpoint;
    const proc = live.processes || {};
    const snip = live.log_snippets || {};
    let liveHtml = '';
    const retagBits = [];
    if (cp && !cp.error) {
        const tot = cp.total_files != null ? cp.total_files : '?';
        const pr = cp.processed != null ? cp.processed : '?';
        retagBits.push(`checkpoint ${pr}/${tot}`);
        if (cp.last_updated) retagBits.push(cp.last_updated.replace('T', ' ').slice(0, 19));
        if (cp.llm_stats && typeof cp.llm_stats === 'object') {
            const s = cp.llm_stats;
            const calls = s.calls != null ? s.calls : '';
            const okn = s.success != null ? s.success : '';
            if (calls !== '') retagBits.push(`LLM ${okn}/${calls} ok`);
        }
    } else if (cp && cp.error) {
        retagBits.push('checkpoint unreadable');
    } else {
        retagBits.push('no data/retag_checkpoint.json');
    }
    const runBits = [];
    if (proc.smart_retag) runBits.push('smart_retag');
    if (proc.tag_library) runBits.push('tag_library');
    const runStr = runBits.length ? runBits.join(' + ') : 'none (pgrep)';
    const tailLib = (snip.tag_library || []).join('\n');
    const tailRetag = (snip.retag || []).join('\n');
    const anyTail = tailLib || tailRetag;
    const tailBlock = anyTail
        ? [tailLib && 'tag_library.log:\n' + tailLib, tailRetag && 'crunch_retag.log:\n' + tailRetag].filter(Boolean).join('\n\n')
        : '';
    const watchSrc = live.watch_source || 'app_repo';
    const watchRoot = String(live.watch_root || '');
    const invalidCrunch = !!live.crunch_repo_invalid;
    const watchTitle = watchSrc === 'env'
        ? 'Live crunch (SP404_CRUNCH_REPO)'
        : 'Live crunch (app repo)';
    const watchTitleTip = watchRoot.slice(0, 800);
    const crunchWarn = invalidCrunch
        ? html`<div class="blackout-live-row" style="color:#e57373">SP404_CRUNCH_REPO invalid \u2014 using app repo; fix path in .env</div>`
        : '';
    liveHtml = html`<div class="blackout-live">
        <div class="blackout-live-title" title="${watchTitleTip}">${watchTitle}</div>
        ${crunchWarn}
        <div class="blackout-live-row">Processes: ${runStr}</div>
        <div class="blackout-live-row">Retag: ${retagBits.join(' \u00b7 ')}</div>
        ${anyTail ? html`<div class="blackout-live-tail">${tailBlock}</div>` : ''}
    </div>`;

    const row = (ok, warn, text) => {
        const cls = ok ? 'ok' : (warn ? 'warn' : 'bad');
        return html`<div class="blackout-row"><span class="blackout-dot ${cls}"></span><span>${text}</span></div>`;
    };

    el.innerHTML = html`${[
        row(parserOk, !parserOk, parserLabel),
        row(evalOk, false, evalOk ? 'Offline eval suite: JSONL + fixture present' : 'Eval suite: missing files under data/evals/'),
        row(true, false, `Vibe sessions: ${total} total, ${reviewed} reviewed (sqlite)`),
        row(patternOk, !patternOk, patternOk ? 'Pattern training: gates satisfied' : 'Pattern training: gated (MIDI / labels / evals)'),
        row(true, false, exportLine),
        row(!!lora.train_script, false, loraLine),
        hostHtml,
        liveHtml,
        html`<div class="blackout-cli" title="Run from repo root with .venv/bin/python">eval: training/vibe/eval_model.py \u00b7 dataset: prepare_dataset.py \u00b7 pattern: readiness.py \u00b7 quality: review_tag_outputs.py \u00b7 deep audit: scripts/audit_tag_vs_features.py</div>`,
    ]}`;
}

async function fetchServerStatus() {
    const dot = document.querySelector('#power-status .power-status-dot');
    const btn = document.getElementById('btn-power');
    const container = document.getElementById('power-features');
    if (!dot || !btn || !container) return;
    const [sRes, bRes] = await Promise.allSettled([
        api('/api/pipeline/server/status'),
        api('/api/blackout/status'),
    ]);

    if (sRes.status === 'fulfilled' && sRes.value.ok) {
        dot.classList.add('active');
        btn.classList.remove('offline');
        const features = sRes.value.features || {};
        const clap = sRes.value.clap || {};
        const discogs = sRes.value.discogs || {};
        const aiStack = sRes.value.ai_stack || {};
        const feats = [
            ['LLM', features.llm],
            ['CLAP', features.clap],
            ['Discogs', features.discogs],
            ['librosa', features.librosa],
            ['fpcalc', features.fpcalc],
            ['demucs', features.demucs],
            ['watcher', features.watcher],
        ];
        const lines = feats.map(([name, on]) =>
            html`<div class="feat ${on ? 'feat-on' : 'feat-off'}">${on ? '\u2713' : '\u2717'} ${name}</div>`
        );
        if (clap.available) {
            lines.push(
                html`<div class="power-meta-line" title="Text+audio embeddings for fetch + search">CLAP ${clap.embedded} emb · ${clap.coverage}%</div>`
            );
        }
        if (discogs.available) {
            lines.push(
                html`<div class="power-meta-line" title="Genre + danceability from Discogs-EffNet">Discogs ${discogs.classified} · ${discogs.coverage}% · dance ${discogs.danceable}</div>`
            );
        }
        // Session 8 AI stack — only render when at least one service is alive,
        // otherwise the dashboard stays uncluttered.
        if (Object.values(aiStack).some(Boolean)) {
            lines.push(html`<div class="power-meta-line">AI stack</div>`);
            for (const [name, on, port] of [
                ['Pinokio', aiStack.pinokio, ':42000'],
                ['ComfyUI', aiStack.comfyui, ':8188'],
                ['ACE-Step', aiStack.acestep, ':3001'],
                ['Open WebUI', aiStack.open_webui, ':42003'],
            ]) {
                lines.push(html`<div class="feat ${on ? 'feat-on' : 'feat-off'}" title="${port}">${on ? '✓' : '✗'} ${name}</div>`);
            }
        }
        container.innerHTML = html`${lines}`;
    } else {
        dot.classList.remove('active');
        btn.classList.add('offline');
        container.innerHTML = '';
    }

    let blackoutPayload = { ok: false, error: 'Not loaded' };
    if (bRes.status === 'fulfilled') {
        blackoutPayload = bRes.value;
    } else if (bRes.reason) {
        blackoutPayload = { ok: false, error: bRes.reason.message || String(bRes.reason) };
    }
    renderBlackoutPanel(blackoutPayload);
}

async function restartServer() {
    if (!confirm('Restart the Jambox server? The page will reload.')) return;
    closePowerMenu();
    toast('Restarting server...');
    try {
        await api('/api/pipeline/server/restart', { method: 'POST' });
    } catch (e) {
        // Expected — server dies before response completes
    }
    // Wait for server to come back, then reload
    setTimeout(() => {
        const poll = setInterval(async () => {
            try {
                const resp = await fetch('/api/pipeline/server/status');
                if (resp.ok) {
                    clearInterval(poll);
                    window.location.reload();
                }
            } catch (e) {
                // Still restarting
            }
        }, 1000);
        // Give up after 30s
        setTimeout(() => clearInterval(poll), 30000);
    }, 1500);
}

// ── Go ──
init();
