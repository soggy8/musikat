// Settings tab: catalog, download location, format/quality, auto-retry; main tabs.

function getMetadataProvider() {
    const el = document.getElementById('metadataProvider');
    return el && el.value ? el.value : 'deezer';
}

async function initMetadataProvider() {
    const el = document.getElementById('metadataProvider');
    if (!el) {
        setTimeout(initMetadataProvider, 100);
        return;
    }
    try {
        const r = await fetch(resolveAppUrl('api/metadata/providers'));
        if (!r.ok) return;
        const data = await r.json();
        const saved = localStorage.getItem(METADATA_PROVIDER_STORAGE);
        const def = data.default || 'deezer';
        el.innerHTML = (data.providers || []).map((p) => {
            const disabled = p.id === 'spotify' && !p.configured;
            const label = p.label || p.id;
            return `<option value="${escapeHtml(p.id)}" ${disabled ? 'disabled' : ''}>${escapeHtml(label)}${disabled ? ' (not configured)' : ''}</option>`;
        }).join('');
        const pick = saved && [...el.options].some((o) => o.value === saved && !o.disabled) ? saved : def;
        el.value = [...el.options].some((o) => o.value === pick && !o.disabled) ? pick : 'deezer';
        el.addEventListener('change', () => {
            localStorage.setItem(METADATA_PROVIDER_STORAGE, el.value);
        });
    } catch (e) {
        console.warn('metadata providers:', e);
    }
}

function getDownloadMaxRetries() {
    const el = document.getElementById('autoRetryDownload');
    return el && el.checked ? 2 : 0;
}

// The source tried first, saved on the server (api/settings): it applies to every
// download, followed artists and retries included, until it is changed here.
let savedDownloadSource = 'youtube';

function getDownloadSource() {
    return savedDownloadSource;
}

/** "Song: not on Soulseek, downloaded from YouTube" for a job's fallback record */
function fallbackText(f) {
    return `${f.song}: not on ${SOURCE_LABELS[f.wanted] || f.wanted}, downloaded from ${SOURCE_LABELS[f.used] || f.used}`;
}

/** Download sources this server has besides YouTube (from api/formats) */
const serverSources = { soulseek: false, soundcloud: false, formats: [] };

function initDownloadSource(soulseek, formats, soundcloud) {
    serverSources.soulseek = !!soulseek;
    serverSources.soundcloud = !!soundcloud;
    serverSources.formats = formats || [];
    loadDownloadSourceSetting();
}

async function loadDownloadSourceSetting() {
    const row = document.getElementById('downloadSourceRow');
    const el = document.getElementById('downloadSource');
    let data;
    try {
        const response = await fetch(resolveAppUrl('api/settings'));
        if (!response.ok) return;
        data = await response.json();
    } catch {
        return;
    }
    savedDownloadSource = data.download_source;
    const sources = data.sources || [];
    if (!row || !el || sources.length < 2) return;  // only YouTube here: nothing to choose
    const kinds = serverSources.formats.map((f) => f.toUpperCase()).join('/');
    el.innerHTML = sources.map((s) => `<option value="${escapeHtml(s.id)}">${escapeHtml(s.label)}${
        s.id === 'soulseek' && kinds ? ` (${escapeHtml(kinds)})` : ''}</option>`).join('');
    el.value = savedDownloadSource;
    row.classList.remove('hidden');
    if (el.dataset.ready) return;
    el.dataset.ready = '1';
    el.addEventListener('change', async () => {
        const previous = savedDownloadSource;
        try {
            const response = await fetch(resolveAppUrl('api/settings'), {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ download_source: el.value }),
            });
            const answer = await response.json().catch(() => ({}));
            if (!response.ok) throw new Error(errorDetail(answer, 'Could not save the setting'));
            savedDownloadSource = answer.download_source;
            showToast(`Downloads now come from ${SOURCE_LABELS[savedDownloadSource]} first`, 'success');
        } catch (err) {
            el.value = previous;
            showToast(err.message, 'error', 6000);
        }
    });
}

// "Make playlists in the library": on unless turned off; shown when the server writes playlist files
function initPlaylistSetting(enabled) {
    const row = document.getElementById('makePlaylistsRow');
    const el = document.getElementById('makePlaylists');
    if (!row || !el) return;
    row.classList.toggle('hidden', !enabled);
    el.checked = loadSetting(SETTINGS_STORAGE.playlists) !== '0';
    el.addEventListener('change', () => saveSetting(SETTINGS_STORAGE.playlists, el.checked ? '1' : '0'));
}

function makePlaylists() {
    const row = document.getElementById('makePlaylistsRow');
    const el = document.getElementById('makePlaylists');
    return !!(row && el && !row.classList.contains('hidden') && el.checked);
}

/** Toast for a playlist file written into the library (download responses carry playlist_file) */
function announcePlaylistFile(result) {
    if (result && result.playlist_file) {
        showToast(`Playlist saved in your library as ${result.playlist_file}; songs are added as they download.`,
            'info', 7000);
    }
}

function initRetrySetting() {
    const el = document.getElementById('autoRetryDownload');
    if (!el) return;
    el.checked = loadSetting(SETTINGS_STORAGE.retry) === '1';
    el.addEventListener('change', () => saveSetting(SETTINGS_STORAGE.retry, el.checked ? '1' : '0'));
}

/** @returns {{ location: string, navidromeLibrary: string|null }} */
function parseDownloadLocationValue(raw) {
    if (!raw || raw === 'local') return { location: 'local', navidromeLibrary: null };
    const s = String(raw);
    if (s.startsWith('navidrome:')) {
        const rest = s.slice('navidrome:'.length);
        try {
            const path = decodeURIComponent(rest);
            return { location: 'navidrome', navidromeLibrary: path || null };
        } catch {
            return { location: 'navidrome', navidromeLibrary: null };
        }
    }
    return { location: 'local', navidromeLibrary: null };
}

function getDownloadLocationPlace() {
    const el = document.getElementById('downloadLocation');
    return parseDownloadLocationValue(el && el.value);
}

function navidromeLibraryField(place) {
    const p = place || getDownloadLocationPlace();
    if (p.location === 'navidrome' && p.navidromeLibrary) {
        return { navidrome_library: p.navidromeLibrary };
    }
    return {};
}

let _downloadLocationRetryCount = 0;

async function loadDownloadLocations() {
    const sel = document.getElementById('downloadLocation');
    if (!sel) {
        _downloadLocationRetryCount += 1;
        if (_downloadLocationRetryCount < 80) {
            setTimeout(loadDownloadLocations, 100);
        } else {
            console.error('downloadLocation select not found after retries');
        }
        return;
    }
    _downloadLocationRetryCount = 0;
    // Only the admin account may add music to a Navidrome library; everyone else downloads to the browser
    await accountReady;

    if (!sel.dataset.persist) {
        sel.dataset.persist = '1';
        sel.addEventListener('change', () => {
            saveSetting(SETTINGS_STORAGE.location, sel.value);
            refreshLibraryIndicatorsForCurrentView();
        });
    }

    const applyLocalFallback = () => {
        sel.innerHTML =
            '<option value="local">My Downloads Folder (System)</option>';
        sel.value = 'local';
    };

    try {
        const url = resolveAppUrl('api/navidrome/libraries');
        const ac = new AbortController();
        const timeoutMs = 12000;
        const t = setTimeout(() => ac.abort(), timeoutMs);
        let r;
        try {
            r = await fetch(url, { signal: ac.signal, cache: 'no-store' });
        } finally {
            clearTimeout(t);
        }
        const opts = ['<option value="local">My Downloads Folder (System)</option>'];
        let libraries = [];
        if (r.ok) {
            try {
                const data = await r.json();
                libraries = accountState.isAdmin ? data.libraries || [] : [];
                libraries.forEach((lib) => {
                    const p = lib && lib.path != null ? String(lib.path) : '';
                    const v = `navidrome:${encodeURIComponent(p)}`;
                    const label = (lib && lib.label) || p || 'Library';
                    opts.push(
                        `<option value="${escapeHtml(v)}">${escapeHtml(label)} — ${escapeHtml(p)}</option>`,
                    );
                });
            } catch (parseErr) {
                console.warn('navidrome libraries JSON:', parseErr);
            }
        } else {
            const errText = await r.text().catch(() => '');
            console.warn(
                'navidrome libraries request failed:',
                r.status,
                r.statusText,
                errText ? errText.slice(0, 200) : '',
            );
        }
        const previous = sel.value;
        sel.innerHTML = opts.join('');
        // Keep what the user picked (this runs again whenever Settings opens);
        // first visit: the first Navidrome library, or browser downloads.
        const firstLibrary = libraries.length ? `navidrome:${encodeURIComponent(libraries[0].path)}` : 'local';
        // Before the first load the only option is the "Loading…" placeholder
        const wanted = sel.dataset.loaded ? previous : loadSetting(SETTINGS_STORAGE.location);
        selectIfPresent(sel, wanted, firstLibrary);
        sel.dataset.loaded = '1';
    } catch (e) {
        console.warn('navidrome libraries:', e);
        applyLocalFallback();
    }
}

// Format and quality options (loaded on page init)
let availableFormats = [];

let availableQualities = [];

let defaultFormat = 'm4a';

let defaultQuality = '192';

// DOM elements for format/quality (will be set when DOM is ready)
let audioFormatSelect;

let audioQualitySelect;

// Load available formats and qualities on page load
async function loadFormatOptions() {
    // Get elements fresh each time in case DOM wasn't ready
    audioFormatSelect = document.getElementById('audioFormat');
    audioQualitySelect = document.getElementById('audioQuality');
    
    if (!audioFormatSelect || !audioQualitySelect) {
        console.error('Format/Quality select elements not found. Retrying in 100ms...');
        setTimeout(loadFormatOptions, 100);
        return;
    }
    
    try {
        const response = await fetch(resolveAppUrl('api/formats'));
        if (response.ok) {
            const data = await response.json();
            availableFormats = data.formats || [];
            availableQualities = data.qualities || [];
            defaultFormat = data.default_format || 'm4a';
            defaultQuality = data.default_quality || '192';
            initDownloadSource(data.soulseek_enabled, data.soulseek_formats, data.soundcloud_enabled);
            initPlaylistSetting(!!data.playlist_files_enabled);
            document.getElementById('upgradeRow')?.classList.toggle('hidden', !data.soulseek_enabled);
            
            audioFormatSelect.innerHTML = availableFormats.map(fmt =>
                `<option value="${escapeHtml(fmt.value)}">${escapeHtml(fmt.label)} - ${escapeHtml(fmt.description)}</option>`
            ).join('');
            const format = selectIfPresent(audioFormatSelect, loadSetting(SETTINGS_STORAGE.format), defaultFormat);
            updateQualityOptions(format);
            selectIfPresent(audioQualitySelect, loadSetting(SETTINGS_STORAGE.quality), audioQualitySelect.value);

            audioFormatSelect.addEventListener('change', (e) => {
                updateQualityOptions(e.target.value);
                saveSetting(SETTINGS_STORAGE.format, e.target.value);
                saveSetting(SETTINGS_STORAGE.quality, audioQualitySelect.value);
            });
            audioQualitySelect.addEventListener('change', (e) => saveSetting(SETTINGS_STORAGE.quality, e.target.value));
        } else {
            const errorText = await response.text();
            console.error('Failed to load format options:', response.status, errorText);
            // Fallback to basic options
            audioFormatSelect.innerHTML = '<option value="m4a">M4A</option>';
            audioQualitySelect.innerHTML = '<option value="original">Original</option>';
        }
    } catch (err) {
        console.error('Error loading format options:', err);
        // Fallback to basic options
        if (audioFormatSelect) audioFormatSelect.innerHTML = '<option value="m4a">M4A</option>';
        if (audioQualitySelect) audioQualitySelect.innerHTML = '<option value="original">Original</option>';
    }
}

// Function to update quality options based on selected format
function updateQualityOptions(selectedFormat) {
    if (!audioQualitySelect) {
        audioQualitySelect = document.getElementById('audioQuality');
        if (!audioQualitySelect) return;
    }
    
    if (selectedFormat === 'flac') {
        // FLAC is lossless, only show lossless option
        audioQualitySelect.innerHTML = '<option value="lossless" selected>Lossless - No quality loss</option>';
    } else if (selectedFormat === 'm4a') {
        // M4A keeps the original stream, so there is no bitrate to pick
        audioQualitySelect.innerHTML = '<option value="original" selected>Original - No re-encoding</option>';
    } else {
        // For lossy formats, show all quality options
        const prev = audioQualitySelect.value;
        const currentQuality = (prev && prev !== 'original' && prev !== 'lossless') ? prev : defaultQuality;
        audioQualitySelect.innerHTML = availableQualities
            .filter(qual => qual.value !== 'lossless') // Hide lossless for non-FLAC formats
            .map(qual => 
                `<option value="${escapeHtml(qual.value)}" ${qual.value === currentQuality ? 'selected' : ''}>${escapeHtml(qual.label)} - ${escapeHtml(qual.description)}</option>`
            ).join('');
    }
}

// Initialize on page load (wait for DOM to be ready)
function initializeFormatOptions() {
    const run = () => {
        loadFormatOptions();
        initMetadataProvider();
        loadDownloadLocations();
        initRetrySetting();
    };
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', run);
    } else {
        setTimeout(run, 50);
    }
}

// Tabs: each .tab-btn shows the panel named in its aria-controls
function setupMainTabs() {
    const tabs = [...document.querySelectorAll('.main-tabs .tab-btn')];
    const onShow = {
        panelSettings: () => {
            loadDownloadLocations();
            refreshLibraryIndexStats();
        },
        panelImport: () => typeof initImportPanel === 'function' && initImportPanel(),
        panelFollowing: () => typeof initFollowingPanel === 'function' && initFollowingPanel(),
    };
    tabs.forEach((tab) => {
        tab.addEventListener('click', () => {
            tabs.forEach((t) => {
                const selected = t === tab;
                t.classList.toggle('active', selected);
                t.setAttribute('aria-selected', selected ? 'true' : 'false');
                const panel = document.getElementById(t.getAttribute('aria-controls'));
                if (panel) panel.classList.toggle('hidden', !selected);
            });
            const show = onShow[tab.getAttribute('aria-controls')];
            if (show) show();
        });
    });
}

// ============ LIBRARY INDEX ============

async function refreshLibraryIndexStats() {
    const el = document.getElementById('libraryIndexStats');
    if (!el) return;
    try {
        const r = await fetch(resolveAppUrl('api/library/index-stats'));
        if (!r.ok) return;
        const s = await r.json();
        const when = s.last_scan_ms ? new Date(s.last_scan_ms).toLocaleString() : 'not yet';
        el.textContent = `${s.total} files indexed • last scan ${when}`;
    } catch {
        // keep the hint text
    }
}

async function rescanLibrary() {
    const btn = document.getElementById('rescanLibraryBtn');
    if (btn) btn.disabled = true;
    try {
        const r = await fetch(resolveAppUrl('api/library/reindex'), { method: 'POST' });
        if (!r.ok) throw new Error('Rescan failed to start');
        showToast('Library rescan started…', 'info');
        setTimeout(async () => {
            await refreshLibraryIndexStats();
            refreshLibraryIndicatorsForCurrentView();
            if (btn) btn.disabled = false;
        }, 4000);
    } catch (err) {
        showToast(err.message || 'Rescan failed', 'error');
        if (btn) btn.disabled = false;
    }
}
