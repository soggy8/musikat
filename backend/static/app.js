const METADATA_PROVIDER_STORAGE = 'musikat_metadata_provider';
// Settings tab choices, remembered between visits
const SETTINGS_STORAGE = {
    location: 'musikat_download_location',
    format: 'musikat_audio_format',
    quality: 'musikat_audio_quality',
    retry: 'musikat_auto_retry',
};

function loadSetting(key) {
    try {
        return localStorage.getItem(key);
    } catch {
        return null;  // storage blocked (private mode, policies)
    }
}

function saveSetting(key, value) {
    try {
        localStorage.setItem(key, value);
    } catch {
        // not fatal: the choice just won't be remembered
    }
}

// Select `wanted` if the <select> has it, else `fallback`; returns the chosen value.
function selectIfPresent(sel, wanted, fallback) {
    const has = (v) => v != null && [...sel.options].some((o) => o.value === v && !o.disabled);
    sel.value = has(wanted) ? wanted : fallback;
    return sel.value;
}

// Safe for element text and for quoted attribute values.
function escapeHtml(text) {
    return String(text == null ? '' : text)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

// FastAPI errors: detail is a string, or a list of {msg} for invalid input (422).
function errorDetail(body, fallback) {
    const d = body && body.detail;
    if (typeof d === 'string' && d) return d;
    if (Array.isArray(d) && d.length) return d.map((e) => (e && e.msg) || String(e)).join('; ');
    return fallback;
}

// Only http(s) URLs may go into src/href (blocks javascript: and similar).
function safeUrl(url, fallback = '') {
    const u = String(url || '');
    return /^https?:\/\//i.test(u) ? escapeHtml(u) : fallback;
}

// Grey square shown when a cover is missing (via.placeholder.com no longer exists).
const PLACEHOLDER_ART = 'data:image/svg+xml,' + encodeURIComponent(
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1 1"><rect width="1" height="1" fill="#2a2a2a"/></svg>');

function artUrl(url) {
    return safeUrl(url, PLACEHOLDER_ART);
}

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

// DOM elements
const searchInput = document.getElementById('searchInput');
const searchBtn = document.getElementById('searchBtn');
const loading = document.getElementById('loading');
const error = document.getElementById('error');
const results = document.getElementById('results');
const tracksList = document.getElementById('tracksList');
const albumsList = document.getElementById('albumsList');
const downloadStatus = document.getElementById('downloadStatus');
const statusContent = document.getElementById('statusContent');

// Track download status tracking
const activeDownloads = new Map();
/** Last track + optional YouTube video id for the Retry button after a failed job */
const pendingRetryByTrackId = new Map();

function getDownloadMaxRetries() {
    const el = document.getElementById('autoRetryDownload');
    return el && el.checked ? 2 : 0;
}

function initRetrySetting() {
    const el = document.getElementById('autoRetryDownload');
    if (!el) return;
    el.checked = loadSetting(SETTINGS_STORAGE.retry) === '1';
    el.addEventListener('change', () => saveSetting(SETTINGS_STORAGE.retry, el.checked ? '1' : '0'));
}

/**
 * When nginx strips the path and does not send X-Forwarded-Prefix, __MUSIKAT_ROOT_PATH__ is empty
 * but the browser URL is still https://host/musikat/ — infer /musikat from pathname.
 */
function inferPathPrefixFromLocation() {
    let path = typeof window !== 'undefined' ? window.location.pathname || '' : '';
    if (!path || path === '/') return '';
    const trimmed = path.replace(/\/$/, '');
    const segments = trimmed.split('/').filter(Boolean);
    if (segments.length === 0) return '';
    const last = segments[segments.length - 1];
    if (last.includes('.') && !last.startsWith('.')) {
        segments.pop();
    }
    if (segments.length === 0) return '';
    return `/${segments[0]}`;
}

function getEffectiveRootPrefix() {
    const raw = typeof window !== 'undefined' ? window.__MUSIKAT_ROOT_PATH__ : undefined;
    if (raw != null && String(raw).trim() !== '') {
        return String(raw).replace(/\/$/, '');
    }
    return inferPathPrefixFromLocation();
}

/**
 * Resolve relative API paths to absolute URLs (localhost + reverse-proxy subpaths).
 */
function resolveAppUrl(relativeOrAbsolute) {
    if (!relativeOrAbsolute) return relativeOrAbsolute;
    if (/^https?:\/\//i.test(relativeOrAbsolute)) return relativeOrAbsolute;
    const root = getEffectiveRootPrefix();
    const path = relativeOrAbsolute.startsWith('/') ? relativeOrAbsolute : `/${relativeOrAbsolute}`;
    const fromPrefix = `${window.location.origin}${root}${path}`;
    if (root) return fromPrefix;
    try {
        const base =
            document.querySelector('base')?.href ||
            document.baseURI ||
            `${window.location.origin}${window.location.pathname.replace(/[^/]*$/, '')}`;
        return new URL(relativeOrAbsolute, base).href;
    } catch {
        return fromPrefix;
    }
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

function buildTrackExistsUrl(trackId) {
    const place = getDownloadLocationPlace();
    const formatSelect = document.getElementById('audioFormat');
    const format = (formatSelect && formatSelect.value) || defaultFormat;
    let url = `api/track/${encodeURIComponent(trackId)}/exists?provider=${encodeURIComponent(getMetadataProvider())}&location=${encodeURIComponent(place.location)}&format=${encodeURIComponent(format)}`;
    if (place.location === 'navidrome' && place.navidromeLibrary) {
        url += `&navidrome_library=${encodeURIComponent(place.navidromeLibrary)}`;
    }
    return resolveAppUrl(url);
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

    if (!sel.dataset.persist) {
        sel.dataset.persist = '1';
        sel.addEventListener('change', () => saveSetting(SETTINGS_STORAGE.location, sel.value));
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
                libraries = data.libraries || [];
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

// Search type: 'tracks' or 'albums'
let searchType = 'tracks';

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

initializeFormatOptions();

function setupMainTabs() {
    const tabSearch = document.getElementById('tabSearch');
    const tabSettings = document.getElementById('tabSettings');
    const panelSearch = document.getElementById('panelSearch');
    const panelSettings = document.getElementById('panelSettings');
    if (!tabSearch || !tabSettings || !panelSearch || !panelSettings) return;

    function showSearch() {
        panelSearch.classList.remove('hidden');
        panelSettings.classList.add('hidden');
        tabSearch.classList.add('active');
        tabSettings.classList.remove('active');
        tabSearch.setAttribute('aria-selected', 'true');
        tabSettings.setAttribute('aria-selected', 'false');
    }

    function showSettings() {
        panelSearch.classList.add('hidden');
        panelSettings.classList.remove('hidden');
        tabSearch.classList.remove('active');
        tabSettings.classList.add('active');
        tabSearch.setAttribute('aria-selected', 'false');
        tabSettings.setAttribute('aria-selected', 'true');
        loadDownloadLocations();
    }

    tabSearch.addEventListener('click', showSearch);
    tabSettings.addEventListener('click', showSettings);
}

setupMainTabs();

// Event listeners
searchBtn.addEventListener('click', handleSearch);
searchInput.addEventListener('keypress', (e) => {
    if (e.key === 'Enter') {
        handleSearch();
    }
});

// Search type toggle
document.getElementById('searchTracks')?.addEventListener('click', () => {
    searchType = 'tracks';
    document.getElementById('searchTracks').classList.add('active');
    document.getElementById('searchAlbums').classList.remove('active');
    // Re-search if there's a query
    if (searchInput.value.trim()) handleSearch();
});

document.getElementById('searchAlbums')?.addEventListener('click', () => {
    searchType = 'albums';
    document.getElementById('searchAlbums').classList.add('active');
    document.getElementById('searchTracks').classList.remove('active');
    // Re-search if there's a query
    if (searchInput.value.trim()) handleSearch();
});

// Each search gets a number; a slower, older response must not replace newer results.
let searchSeq = 0;

async function handleSearch() {
    const query = searchInput.value.trim();
    const seq = ++searchSeq;
    const isCurrent = () => seq === searchSeq;
    
    if (!query) {
        showError('Please enter a search query');
        return;
    }

    // Deezer / Spotify playlist or album link: show it with a "Download All" button
    if (isCatalogLink(query)) {
        hideError();
        showLoading();
        hideResults();
        hideReverseResults();
        try {
            const response = await fetch(resolveAppUrl('api/link/resolve'), {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ url: query }),
            });
            const data = await response.json().catch(() => ({}));
            if (!response.ok) throw new Error(errorDetail(data, 'Could not open this link'));
            if (!isCurrent()) return;
            hideLoading();
            renderCollectionModal(data);
        } catch (err) {
            if (!isCurrent()) return;
            hideLoading();
            showError(err.message);
        }
        return;
    }

    // Reverse flow: YouTube / YouTube Music URL pasted into search box
    if (isYouTubeUrl(query)) {
        hideError();
        showLoading();
        hideResults();
        hideReverseResults();

        try {
            const data = await reverseLookupYouTube(query);
            if (!isCurrent()) return;
            hideLoading();
            showReverseResults(data);
            return;
        } catch (err) {
            if (!isCurrent()) return;
            hideLoading();
            showError(`Reverse lookup failed: ${err.message}`);
            return;
        }
    }
    
    hideError();
    showLoading();
    hideResults();
    hideReverseResults();
    
    try {
        if (searchType === 'albums') {
            const albums = await searchAlbums(query);
            if (!isCurrent()) return;
            displayAlbums(albums);
        } else {
            const tracks = await searchTracks(query);
            if (!isCurrent()) return;
            await displayTracks(tracks);
        }
        if (!isCurrent()) return;
        hideLoading();
        showResults();
    } catch (err) {
        if (!isCurrent()) return;
        hideLoading();
        showError(`Search failed: ${err.message}`);
    }
}

async function searchTracks(query) {
    const response = await fetch(resolveAppUrl('api/search'), {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
        },
        body: JSON.stringify({ query, limit: 20, provider: getMetadataProvider() }),
    });
    
    if (!response.ok) {
        const error = await response.json().catch(() => ({}));
        throw new Error(errorDetail(error, 'Search failed'));
    }
    
    return await response.json();
}

// ============ REVERSE (YouTube -> Spotify) ============

let reverseState = {
    youtubeUrl: null,
    youtubeInfo: null,
    selectedSpotifyTrackId: null,
    manualMetadata: null,
};

function isCatalogLink(input) {
    if (/^spotify:(album|playlist):/i.test(input)) return true;
    try {
        const host = new URL(input).hostname.toLowerCase();
        return ['open.spotify.com', 'spotify.link', 'spotify.app.link', 'deezer.com', 'www.deezer.com',
            'link.deezer.com', 'deezer.page.link'].includes(host);
    } catch {
        return false;
    }
}

function isYouTubeUrl(input) {
    try {
        const u = new URL(input);
        const host = u.hostname.toLowerCase();
        return host === 'www.youtube.com' || host === 'youtube.com' || host === 'music.youtube.com' || host.endsWith('.youtube.com') || host === 'youtu.be';
    } catch {
        return false;
    }
}

async function reverseLookupYouTube(url) {
    const response = await fetch(resolveAppUrl('api/reverse/youtube'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url, provider: getMetadataProvider() })
    });

    if (!response.ok) {
        const err = await response.json().catch(() => ({}));
        throw new Error(errorDetail(err, 'Reverse lookup failed'));
    }

    return await response.json();
}

function hideReverseResults() {
    document.getElementById('reverseResults')?.classList.add('hidden');
}

function showReverseResults(data) {
    const reverseResults = document.getElementById('reverseResults');
    const ytInfoDiv = document.getElementById('reverseYouTubeInfo');
    const spList = document.getElementById('reverseSpotifyList');
    const manualBtn = document.getElementById('reverseManualBtn');
    const manualForm = document.getElementById('reverseManualForm');
    const finalize = document.getElementById('reverseFinalize');
    const selectedLabel = document.getElementById('reverseSelectedLabel');

    if (!reverseResults || !ytInfoDiv || !spList) return;

    reverseState = {
        youtubeUrl: data?.youtube?.webpage_url || null,
        youtubeInfo: data?.youtube || null,
        selectedSpotifyTrackId: null,
        manualMetadata: null,
    };

    // Normalize youtube url
    reverseState.youtubeUrl = data?.youtube?.webpage_url || null;
    if (!reverseState.youtubeUrl && reverseState.youtubeInfo?.video_id) {
        reverseState.youtubeUrl = `https://www.youtube.com/watch?v=${encodeURIComponent(reverseState.youtubeInfo.video_id)}`;
    }

    const ytTitle = escapeHtml(data?.youtube?.title || '');
    const ytUploader = escapeHtml(data?.youtube?.uploader || '');
    const ytUrl = data?.youtube?.webpage_url || reverseState.youtubeUrl;
    const ytThumb = data?.youtube?.thumbnail || '';

    ytInfoDiv.innerHTML = `
        <div><strong>YouTube title:</strong> ${ytTitle}</div>
        <div><strong>Channel:</strong> ${ytUploader}</div>
        <div><strong>URL:</strong> <a href="${safeUrl(ytUrl, '#')}" target="_blank" rel="noopener noreferrer">${escapeHtml(ytUrl)}</a></div>
        <div><strong>Search query:</strong> ${escapeHtml(data?.query || '')}</div>
        ${ytThumb ? `<div style="margin-top:10px;"><img src="${safeUrl(ytThumb)}" alt="thumbnail" style="max-width:180px;border-radius:10px;border:1px solid var(--border-color);"/></div>` : ''}
    `;

    const candidates = data?.spotify_candidates || [];
    if (!candidates.length) {
        spList.innerHTML = '<p style="text-align: center; color: var(--text-secondary);">No matches found. Use manual metadata.</p>';
    } else {
        spList.innerHTML = candidates.map(track => `
            <div class="track-card">
                <img src="${artUrl(track.album_art)}" alt="${escapeHtml(track.album)}" class="track-art" />
                <div class="track-info">
                    <div class="track-name">${escapeHtml(track.name)}</div>
                    <div class="track-artist">${escapeHtml(track.artist)}</div>
                    <div class="track-album">${escapeHtml(track.album)} • ${formatDuration(track.duration_ms)}</div>
                </div>
                <div class="track-actions">
                    <button class="btn btn-download" data-spotify-track-id="${escapeHtml(track.id)}">Select</button>
                </div>
            </div>
        `).join('');

        spList.querySelectorAll('button[data-spotify-track-id]').forEach(btn => {
            btn.addEventListener('click', () => {
                const trackId = btn.dataset.spotifyTrackId;
                reverseState.selectedSpotifyTrackId = trackId;
                reverseState.manualMetadata = null;
                manualForm?.classList.add('hidden');
                finalize?.classList.remove('hidden');
                if (selectedLabel) selectedLabel.textContent = `Selected track: ${trackId}`;
            });
        });
    }

    manualBtn?.addEventListener('click', () => {
        manualForm?.classList.toggle('hidden');
    });

    document.getElementById('reverseUseManual')?.addEventListener('click', () => {
        const artist = document.getElementById('manualArtist')?.value?.trim() || '';
        const name = document.getElementById('manualName')?.value?.trim() || '';
        const albumArtist = document.getElementById('manualAlbumArtist')?.value?.trim() || '';
        const album = document.getElementById('manualAlbum')?.value?.trim() || '';
        const trackNumber = document.getElementById('manualTrackNumber')?.value?.trim() || '';
        const releaseDate = document.getElementById('manualReleaseDate')?.value?.trim() || '';

        if (!artist || !name) {
            showError('Manual metadata requires Artist and Song title');
            return;
        }

        reverseState.manualMetadata = {
            artist,
            name,
            album_artist: albumArtist,
            album,
            track_number: trackNumber ? Number(trackNumber) : 1,
            release_date: releaseDate,
        };
        reverseState.selectedSpotifyTrackId = null;
        finalize?.classList.remove('hidden');
        if (selectedLabel) selectedLabel.textContent = `Using manual metadata: ${artist} - ${name}`;
    });

    document.getElementById('reverseDownloadBtn')?.addEventListener('click', () => {
        startReverseDownload();
    });

    reverseResults.classList.remove('hidden');
}

async function startReverseDownload() {
    const youtubeUrl = reverseState.youtubeUrl || reverseState.youtubeInfo?.webpage_url;
    if (!youtubeUrl) {
        showError('Missing YouTube URL');
        return;
    }

    const place = getDownloadLocationPlace();

    // Ensure one source of metadata
    if (!reverseState.selectedSpotifyTrackId && !reverseState.manualMetadata) {
        showError('Select a track or use manual metadata first');
        return;
    }

    const payload = {
        youtube_url: youtubeUrl,
        location: place.location,
        spotify_track_id: reverseState.selectedSpotifyTrackId,
        metadata: reverseState.manualMetadata,
        provider: getMetadataProvider(),
        ...navidromeLibraryField(place),
    };

    // Mark as downloading using synthetic id returned by API
    try {
        showDownloadStatus();
        const response = await fetch(resolveAppUrl('api/reverse/download'), {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });

        if (!response.ok) {
            const err = await response.json().catch(() => ({}));
            throw new Error(errorDetail(err, 'Reverse download failed'));
        }

        const result = await response.json();
        const jobId = result.job_id;

        const trackLike = {
            id: jobId,
            name: reverseState.manualMetadata?.name || reverseState.youtubeInfo?.title || 'YouTube download',
            artist: reverseState.manualMetadata?.artist || reverseState.youtubeInfo?.uploader || '',
            album: reverseState.manualMetadata?.album || '',
            album_art: null,
        };

        activeDownloads.set(jobId, { status: 'queued', progress: 0, track: trackLike });
        addStatusItem(jobId, trackLike, 'queued', 'Reverse download queued...', 0);
        pollDownloadStatus(jobId, trackLike);

    } catch (err) {
        showError(err.message || String(err));
    }
}

async function searchAlbums(query) {
    const response = await fetch(resolveAppUrl('api/search/albums'), {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
        },
        body: JSON.stringify({ query, limit: 20, provider: getMetadataProvider() }),
    });
    
    if (!response.ok) {
        const error = await response.json().catch(() => ({}));
        throw new Error(errorDetail(error, 'Album search failed'));
    }
    
    return await response.json();
}

async function displayTracks(tracks) {
    // Show tracks list, hide albums list
    tracksList.classList.remove('hidden');
    albumsList.classList.add('hidden');
    
    if (tracks.length === 0) {
        tracksList.innerHTML = '<p style="text-align: center; color: var(--text-secondary);">No tracks found</p>';
        return;
    }
    
    // Check which tracks are already in the Navidrome library. Browser downloads are
    // on the user's computer, which the server can't see, so skip the requests.
    const downloadedTracks = new Set();
    const checkTargets = getDownloadLocationPlace().location === 'navidrome' ? tracks : [];
    const checkPromises = checkTargets.map(async (track) => {
        try {
            const response = await fetch(buildTrackExistsUrl(track.id));
            if (response.ok) {
                const data = await response.json();
                if (data.exists) {
                    downloadedTracks.add(track.id);
                }
            }
        } catch (err) {
            // Silently fail - just won't show as downloaded
        }
    });
    
    await Promise.all(checkPromises);
    
    tracksList.innerHTML = tracks.map(track => createTrackCard(track, downloadedTracks.has(track.id))).join('');
    
    // Add event listeners to download buttons
    tracks.forEach(track => {
        const downloadBtn = document.getElementById(`download-${track.id}`);
        if (downloadBtn && !downloadedTracks.has(track.id)) {
            downloadBtn.addEventListener('click', () => downloadTrack(track));
        }
    });
}

function createTrackCard(track, isDownloaded = false) {
    const albumArt = artUrl(track.album_art);
    const duration = formatDuration(track.duration_ms);
    const isDownloading = activeDownloads.has(track.id);
    
    return `
        <div class="track-card">
            <img src="${albumArt}" alt="${escapeHtml(track.album)}" class="track-art" />
            <div class="track-info">
                <div class="track-name">${escapeHtml(track.name)}</div>
                <div class="track-artist">${escapeHtml(track.artist)}</div>
                <div class="track-album">${escapeHtml(track.album)} • ${duration}</div>
            </div>
            <div class="track-actions">
                ${isDownloaded ? `
                    <span class="downloaded-badge">✓ Downloaded</span>
                ` : `
                    <button 
                        id="download-${escapeHtml(track.id)}" 
                        class="btn btn-download"
                        ${isDownloading ? 'disabled' : ''}
                    >
                        ${isDownloading ? 'Downloading...' : 'Download'}
                    </button>
                `}
            </div>
        </div>
    `;
}

async function downloadTrack(track, selectedVideoId = null) {
    const trackId = track.id;
    // Tracks from a pasted link carry their own catalog, which may differ from the setting
    const provider = track.provider || getMetadataProvider();

    const place = getDownloadLocationPlace();

    // If no video selected, first check if we need user confirmation
    if (!selectedVideoId) {
        try {
            updateDownloadButton(trackId, true);
            console.log('Fetching YouTube candidates for:', trackId);
            const candidatesResponse = await fetch(
                resolveAppUrl(`api/youtube/candidates/${encodeURIComponent(trackId)}?provider=${encodeURIComponent(provider)}`),
            );
            
            if (candidatesResponse.ok) {
                const data = await candidatesResponse.json();
                console.log('Candidates response:', data);
                
                // If confidence is low, show candidate selection modal
                if (data.needs_confirmation && data.candidates && data.candidates.length > 0) {
                    console.log('Low confidence, showing modal. Best score:', data.best_score);
                    updateDownloadButton(trackId, false);
                    showCandidateModal(track, data.candidates, document.getElementById('downloadLocation').value);
                    return;
                }
                
                // High confidence - use best match's video ID
                if (data.candidates && data.candidates.length > 0) {
                    console.log('High confidence, auto-selecting:', data.candidates[0].title);
                    selectedVideoId = data.candidates[0].video_id;
                }
            } else {
                // If candidates endpoint failed, try to get error message
                let errorMsg = 'Failed to search YouTube';
                try {
                    const errorData = await candidatesResponse.json();
                    errorMsg = errorDetail(errorData, errorMsg);
                } catch (e) {
                    // If we can't parse error, use default message
                }
                
                console.error('Candidates fetch failed:', candidatesResponse.status, errorMsg);
                
                // Show error to user and don't proceed with download
                showError(`Cannot search YouTube: ${errorMsg}. This may be due to YouTube blocking requests (403). Please configure YouTube cookies (see documentation) or try again later.`);
                updateDownloadButton(trackId, false);
                return;
            }
        } catch (err) {
            console.error('Candidate check failed:', err);
            showError(`Failed to check YouTube candidates: ${err.message}. Please try again or configure YouTube cookies.`);
            updateDownloadButton(trackId, false);
            return;
        }
    }
    
    // Mark as downloading
    activeDownloads.set(trackId, { status: 'queued', progress: 0, track: track });
    updateDownloadButton(trackId, true);
    
    try {
        // Show download status section
        showDownloadStatus();
        addStatusItem(trackId, track, 'queued', 'Download queued...', 0);
        
        // Get format and quality preferences
        const formatSelect = document.getElementById('audioFormat');
        const qualitySelect = document.getElementById('audioQuality');
        const format = (formatSelect && formatSelect.value) ? formatSelect.value : defaultFormat;
        const quality = (qualitySelect && qualitySelect.value) ? qualitySelect.value : defaultQuality;
        
        // Start download
        pendingRetryByTrackId.set(trackId, { track, videoId: selectedVideoId || null });
        const response = await fetch(resolveAppUrl('api/download'), {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
            },
            body: JSON.stringify({ 
                track_id: trackId,
                location: place.location,
                video_id: selectedVideoId,
                format: format,
                quality: quality,
                provider: provider,
                max_retries: getDownloadMaxRetries(),
                ...navidromeLibraryField(place),
            }),
        });
        
        if (!response.ok) {
            pendingRetryByTrackId.delete(trackId);
            const error = await response.json().catch(() => ({}));
            const msg = errorDetail(error, 'Download failed');
            throw new Error(msg);
        }
        
        // Poll for status updates
        pollDownloadStatus(trackId, track);
        
    } catch (err) {
        pendingRetryByTrackId.delete(trackId);
        updateDownloadButton(trackId, false);
        activeDownloads.delete(trackId);
        removeStatusItem(trackId);  // never started, so it must not sit in the queue as "queued"
        showError(err.message || String(err));
    }
}

// Candidate selection modal
let pendingTrack = null;
let pendingLocation = null;

function getYouTubeUrl(videoId, source = 'yt-dlp') {
    const baseUrl = source === 'ytmusic' ? 'https://music.youtube.com' : 'https://www.youtube.com';
    return `${baseUrl}/watch?v=${encodeURIComponent(videoId)}`;
}

const EXTERNAL_LINK_SVG = `
<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
  <path d="M14 3h7v7h-2V6.41l-9.29 9.3-1.42-1.42 9.3-9.29H14V3z"></path>
  <path d="M5 5h6v2H7v10h10v-4h2v6H5V5z"></path>
</svg>`;

function showCandidateModal(track, candidates, location) {
    pendingTrack = track;
    pendingLocation = location;
    
    const modal = document.getElementById('candidateModal');
    const trackInfoDisplay = document.getElementById('trackInfoDisplay');
    const candidatesList = document.getElementById('candidatesList');
    
    // Show track info
    trackInfoDisplay.innerHTML = `
        <div class="looking-for">
            <strong>Looking for:</strong> ${escapeHtml(track.name)} by ${escapeHtml(track.artist)}
        </div>
    `;
    
    // Show candidates
    candidatesList.innerHTML = candidates.map((candidate) => `
        <div class="candidate-card" data-video-id="${escapeHtml(candidate.video_id)}">
            <div class="candidate-info">
                <div class="candidate-title-row">
                    <div class="candidate-title">${escapeHtml(candidate.title)}</div>
                    <a
                        class="candidate-external"
                        href="${escapeHtml(getYouTubeUrl(candidate.video_id, candidate.source))}"
                        target="_blank"
                        rel="noopener noreferrer"
                        title="Open on YouTube"
                        aria-label="Open on YouTube"
                    >${EXTERNAL_LINK_SVG}</a>
                </div>
                <div class="candidate-channel">${escapeHtml(candidate.channel)}</div>
                <div class="candidate-meta">
                    <span class="candidate-duration">${formatDuration(candidate.duration * 1000)}</span>
                    <span class="candidate-score ${getScoreClass(candidate.score)}">${Math.round(candidate.score * 100)}% match</span>
                </div>
            </div>
            <button class="btn btn-download candidate-select" data-video-id="${escapeHtml(candidate.video_id)}">
                Select
            </button>
        </div>
    `).join('');
    
    // Add click handlers
    candidatesList.querySelectorAll('.candidate-select').forEach(btn => {
        btn.addEventListener('click', () => {
            const videoId = btn.dataset.videoId;
            const trackToDownload = pendingTrack;
            const locationToUse = pendingLocation;
            hideCandidateModal();
            // Preserve the user's chosen location from when they clicked Download
            if (locationToUse) {
                const locationSelect = document.getElementById('downloadLocation');
                if (locationSelect) locationSelect.value = locationToUse;
            }
            downloadTrack(trackToDownload, videoId);
        });
    });
    
    modal.classList.remove('hidden');
}

function hideCandidateModal() {
    const modal = document.getElementById('candidateModal');
    modal.classList.add('hidden');
    pendingTrack = null;
    pendingLocation = null;
}

function getScoreClass(score) {
    if (score >= 0.8) return 'score-high';
    if (score >= 0.5) return 'score-medium';
    return 'score-low';
}

// Modal event listeners
document.getElementById('modalClose')?.addEventListener('click', hideCandidateModal);
document.getElementById('cancelSelection')?.addEventListener('click', hideCandidateModal);
document.getElementById('candidateModal')?.addEventListener('click', (e) => {
    if (e.target.id === 'candidateModal') hideCandidateModal();
});

/** Only one status poller per track id (avoids parallel loops each firing a file download). */
const pollDownloadActiveForTrack = new Set();

/**
 * Single GET for temp file, then save via blob URL — avoids extra browser navigation/prefetch
 * hits to the same URL after the server deletes the temp file (which caused 404 spam).
 */
const localFileFetchInFlight = new Set();

async function fetchLocalTrackFileOnce(trackId, downloadUrl, filePath) {
    if (localFileFetchInFlight.has(trackId)) return false;
    localFileFetchInFlight.add(trackId);
    const release = () => {
        setTimeout(() => localFileFetchInFlight.delete(trackId), 3000);
    };
    try {
        const url = resolveAppUrl(downloadUrl);
        const r = await fetch(url, { credentials: 'same-origin' });
        if (!r.ok) {
            release();
            const msg = `File download failed (${r.status})`;
            showError(msg);
            return false;
        }
        const blob = await r.blob();
        const fname = (filePath && filePath.split('/').pop()) || 'download.mp3';
        const objUrl = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = objUrl;
        link.download = fname;
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
        setTimeout(() => URL.revokeObjectURL(objUrl), 120000);
        release();
        return true;
    } catch (err) {
        localFileFetchInFlight.delete(trackId);
        showError(err.message || String(err));
        return false;
    }
}

/**
 * Poll download job status. Chained timeouts + one poller per track + single file fetch.
 */
function attachRetryButton(trackId, track) {
    const statusItem = document.getElementById(`status-${trackId}`);
    if (!statusItem) return;
    const existing = statusItem.querySelector('.status-actions');
    if (existing) existing.remove();
    const row = document.createElement('div');
    row.className = 'status-actions';
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'btn btn-secondary btn-retry';
    btn.textContent = 'Retry';
    btn.addEventListener('click', () => {
        const d = pendingRetryByTrackId.get(trackId);
        if (d && d.track) {
            downloadTrack(d.track, d.videoId);
        } else if (track) {
            downloadTrack(track, null);
        }
    });
    row.appendChild(btn);
    statusItem.appendChild(row);
}

function pollDownloadStatus(trackId, track) {
    if (pollDownloadActiveForTrack.has(trackId)) {
        return;
    }
    pollDownloadActiveForTrack.add(trackId);

    const POLL_MS = 2000;
    // A server restart or a dropped connection should not abandon a running download
    const MAX_CONSECUTIVE_FAILURES = 5;
    let failures = 0;
    let stopped = false;

    const finishPoll = () => {
        pollDownloadActiveForTrack.delete(trackId);
    };

    const finishError = (msg) => {
        stopped = true;
        finishPoll();
        updateStatusItem(trackId, 'error', msg);
        attachRetryButton(trackId, track);
        updateDownloadButton(trackId, false);
        activeDownloads.delete(trackId);
    };

    const tick = async () => {
        if (stopped) return;
        try {
            const response = await fetch(resolveAppUrl(`api/download/status/${encodeURIComponent(trackId)}`));

            if (!response.ok) {
                // 404: the job is gone (e.g. cleared by a server restart); retrying won't help
                if (response.status === 404 || ++failures >= MAX_CONSECUTIVE_FAILURES) {
                    finishError('Failed to check status');
                } else {
                    setTimeout(tick, POLL_MS * failures);
                }
                return;
            }
            failures = 0;

            const status = await response.json();
            status.track = track;
            activeDownloads.set(trackId, status);

            const progress = status.progress != null ? status.progress : getProgressFromStatus(status.status, status.message || '');
            updateStatusItem(trackId, status.status, status.message, progress);

                if (status.status === 'completed' || status.status === 'error') {
                stopped = true;
                updateDownloadButton(trackId, false);
                updateQueueCount();

                if (status.status === 'completed') {
                    pendingRetryByTrackId.delete(trackId);
                    // The server flags a match it is unsure about; keep that visible
                    const uncertain = /uncertain match/i.test(status.message || '');
                    if (status.download_url) {
                        const ok = await fetchLocalTrackFileOnce(trackId, status.download_url, status.file_path);
                        if (ok) {
                            updateStatusItem(trackId, 'completed',
                                uncertain ? status.message : 'Download started - check your Downloads folder', 100);
                        } else {
                            updateStatusItem(trackId, 'error', 'Could not fetch the file from the server');
                            attachRetryButton(trackId, track);
                        }
                    } else {
                        updateTrackToDownloaded(trackId);
                    }

                    setTimeout(() => {
                        if (!uncertain) removeStatusItem(trackId);
                        activeDownloads.delete(trackId);
                        finishPoll();
                    }, 5000);
                } else {
                    attachRetryButton(trackId, track);
                    activeDownloads.delete(trackId);
                    finishPoll();
                }
                return;
            }

            updateQueueCount();
            setTimeout(tick, POLL_MS);
        } catch (err) {
            if (++failures >= MAX_CONSECUTIVE_FAILURES) {
                finishError(`Error: ${err.message}`);
            } else {
                setTimeout(tick, POLL_MS * failures);
            }
        }
    };

    setTimeout(tick, POLL_MS);
}

function addStatusItem(trackId, track, status, message, progress = 0) {
    // Remove existing item if present
    const existing = document.getElementById(`status-${trackId}`);
    if (existing) {
        existing.remove();
    }
    
    const statusItem = document.createElement('div');
    statusItem.id = `status-${trackId}`;
    statusItem.className = `status-item status-${status}`;
    
    const progressBar = status === 'completed' || status === 'error' ? '' : `
        <div class="progress-bar-container">
            <div class="progress-bar" style="width: ${progress}%"></div>
        </div>
    `;
    
    const albumArt = artUrl(track.album_art);
    
    statusItem.innerHTML = `
        <div class="status-item-header">
            <img src="${albumArt}" alt="${escapeHtml(track.album)}" class="status-art" />
            <div class="status-item-info">
                <h3>${escapeHtml(track.name)}</h3>
                <p class="status-artist">${escapeHtml(track.artist)}</p>
            </div>
            <div class="status-badge status-badge-${status}">${getStatusLabel(status)}</div>
        </div>
        <p class="status-message">${escapeHtml(message)}</p>
        ${progressBar}
    `;
    statusContent.appendChild(statusItem);
}

function updateStatusItem(trackId, status, message, progress = 0) {
    const statusItem = document.getElementById(`status-${trackId}`);
    if (statusItem) {
        statusItem.className = `status-item status-${status}`;
        
        // Update message
        const messageP = statusItem.querySelector('.status-message');
        if (messageP) {
            messageP.textContent = message;
        }
        
        // Update status badge
        const badge = statusItem.querySelector('.status-badge');
        if (badge) {
            badge.className = `status-badge status-badge-${status}`;
            badge.textContent = getStatusLabel(status);
        }
        
        // Update progress bar
        const progressBar = statusItem.querySelector('.progress-bar');
        if (progressBar) {
            progressBar.style.width = `${progress}%`;
        } else if (status !== 'completed' && status !== 'error') {
            // Add progress bar if it doesn't exist
            const progressContainer = document.createElement('div');
            progressContainer.className = 'progress-bar-container';
            progressContainer.innerHTML = `<div class="progress-bar" style="width: ${progress}%"></div>`;
            statusItem.appendChild(progressContainer);
        }
    }
}

function getStatusLabel(status) {
    const labels = {
        'queued': 'Queued',
        'processing': 'Processing',
        'completed': 'Completed',
        'error': 'Error'
    };
    return labels[status] || status;
}

function getProgressFromStatus(status, message) {
    if (status === 'completed') return 100;
    if (status === 'error') return 0;
    if (status === 'queued') return 0;
    
    // Estimate progress based on message
    const lowerMessage = message.toLowerCase();
    if (lowerMessage.includes('fetching') || lowerMessage.includes('fetch')) return 10;
    if (lowerMessage.includes('preparing')) return 15;
    if (lowerMessage.includes('searching') || lowerMessage.includes('downloading') || lowerMessage.includes('download')) return 50;
    if (lowerMessage.includes('metadata') || lowerMessage.includes('applying') || lowerMessage.includes('tagging')) return 85;
    if (lowerMessage.includes('copying') || lowerMessage.includes('navidrome')) return 90;
    
    return 30; // Default progress for processing
}

function removeStatusItem(trackId) {
    pendingRetryByTrackId.delete(trackId);
    const statusItem = document.getElementById(`status-${trackId}`);
    if (statusItem) {
        statusItem.remove();
        
        // Hide status section if no items left
        if (statusContent.children.length === 0) {
            hideDownloadStatus();
        }
    }
}

function updateDownloadButton(trackId, downloading) {
    const button = document.getElementById(`download-${trackId}`);
    if (button) {
        button.disabled = downloading;
        button.textContent = downloading ? 'Downloading...' : 'Download';
    }
}

function updateTrackToDownloaded(trackId) {
    const button = document.getElementById(`download-${trackId}`);
    if (button) {
        const trackCard = button.closest('.track-card');
        if (trackCard) {
            const actionsDiv = trackCard.querySelector('.track-actions');
            if (actionsDiv) {
                actionsDiv.innerHTML = '<span class="downloaded-badge">✓ Downloaded</span>';
            }
        }
    }
}

function formatDuration(ms) {
    if (!Number.isFinite(ms) || ms <= 0) return '–:––';
    const seconds = Math.floor(ms / 1000);
    const minutes = Math.floor(seconds / 60);
    const remainingSeconds = seconds % 60;
    return `${minutes}:${remainingSeconds.toString().padStart(2, '0')}`;
}

function showLoading() {
    loading.classList.remove('hidden');
}

function hideLoading() {
    loading.classList.add('hidden');
}

function showError(message) {
    error.textContent = message;
    error.classList.remove('hidden');
}

function hideError() {
    error.classList.add('hidden');
}

function showResults() {
    results.classList.remove('hidden');
}

function hideResults() {
    results.classList.add('hidden');
}

function showDownloadStatus() {
    downloadStatus.classList.remove('hidden');
    updateQueueCount();
}

function hideDownloadStatus() {
    downloadStatus.classList.add('hidden');
}

function updateQueueCount() {
    const queueCount = document.getElementById('queueCount');
    if (queueCount) {
        const activeCount = Array.from(activeDownloads.values()).filter(s => s.status !== 'completed' && s.status !== 'error').length;
        queueCount.textContent = activeCount > 0 ? `(${activeCount} active)` : '';
    }
}

// ============ ALBUM FUNCTIONS ============

function displayAlbums(albums) {
    // Show albums list, hide tracks list
    albumsList.classList.remove('hidden');
    tracksList.classList.add('hidden');
    
    if (albums.length === 0) {
        albumsList.innerHTML = '<p style="text-align: center; color: var(--text-secondary);">No albums found</p>';
        return;
    }
    
    albumsList.innerHTML = albums.map(album => createAlbumCard(album)).join('');
    
    // Add click handlers
    albums.forEach(album => {
        const card = document.getElementById(`album-${album.id}`);
        if (card) {
            card.addEventListener('click', () => showAlbumDetails(album.id));
        }
    });
}

function createAlbumCard(album) {
    const albumArt = artUrl(album.album_art);
    const year = album.release_date ? album.release_date.split('-')[0] : '';
    
    return `
        <div class="album-card" id="album-${escapeHtml(album.id)}">
            <img src="${albumArt}" alt="${escapeHtml(album.name)}" class="album-art" />
            <div class="album-info">
                <div class="album-name">${escapeHtml(album.name)}</div>
                <div class="album-artist">${escapeHtml(album.artist)}</div>
                <div class="album-meta">${album.total_tracks} tracks${year ? ' • ' + year : ''}</div>
            </div>
        </div>
    `;
}

let currentAlbum = null;

async function showAlbumDetails(albumId) {
    try {
        const response = await fetch(
            resolveAppUrl(`api/album/${encodeURIComponent(albumId)}?provider=${encodeURIComponent(getMetadataProvider())}`),
        );
        if (!response.ok) throw new Error('Failed to fetch album');
        const album = await response.json();
        renderCollectionModal({ ...album, type: 'album', provider: getMetadataProvider() });
    } catch (err) {
        showError(`Failed to load album: ${err.message}`);
    }
}

// Album or playlist in the modal. data.type is 'album' or 'playlist'; data.provider is its catalog.
function renderCollectionModal(data) {
    currentAlbum = data;
    const isPlaylist = data.type === 'playlist';

    const modal = document.getElementById('albumModal');
    const title = document.getElementById('albumModalTitle');
    const details = document.getElementById('albumDetails');
    const tracksList = document.getElementById('albumTracksList');

    title.textContent = data.name;

    const art = artUrl(data.album_art);
    const year = data.release_date ? data.release_date.split('-')[0] : '';
    const byline = isPlaylist ? (data.artist ? `Playlist by ${data.artist}` : 'Playlist') : data.artist;

    details.innerHTML = `
        <div class="album-header">
            <img src="${art}" alt="${escapeHtml(data.name)}" class="album-detail-art" />
            <div class="album-header-info">
                <h3>${escapeHtml(data.name)}</h3>
                <p class="album-header-artist">${escapeHtml(byline)}</p>
                <p class="album-header-meta">${data.total_tracks} tracks${year ? ' • ' + year : ''}</p>
            </div>
        </div>
    `;

    tracksList.innerHTML = data.tracks.map((track, index) => `
        <div class="album-track">
            <span class="track-number">${isPlaylist ? index + 1 : (track.track_number || index + 1)}</span>
            <div class="track-details">
                <span class="track-title">${escapeHtml(track.name)}${isPlaylist ? ` <span class="track-duration">${escapeHtml(track.artist)}</span>` : ''}</span>
                <span class="track-duration">${formatDuration(track.duration_ms)}</span>
            </div>
        </div>
    `).join('');

    modal.classList.remove('hidden');
}

function hideAlbumModal() {
    document.getElementById('albumModal').classList.add('hidden');
    currentAlbum = null;
}

async function downloadAlbum() {
    if (!currentAlbum) return;

    const place = getDownloadLocationPlace();
    const formatSelect = document.getElementById('audioFormat');
    const qualitySelect = document.getElementById('audioQuality');
    const format = (formatSelect && formatSelect.value) ? formatSelect.value : defaultFormat;
    const quality = (qualitySelect && qualitySelect.value) ? qualitySelect.value : defaultQuality;
    
    try {
        const isPlaylist = currentAlbum.type === 'playlist';
        const response = await fetch(resolveAppUrl(isPlaylist ? 'api/download/playlist' : 'api/download/album'), {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                ...(isPlaylist ? { playlist_id: currentAlbum.id } : { album_id: currentAlbum.id }),
                location: place.location,
                format: format,
                quality: quality,
                provider: currentAlbum.provider || getMetadataProvider(),
                max_retries: getDownloadMaxRetries(),
                ...navidromeLibraryField(place),
            })
        });
        
        if (!response.ok) {
            const err = await response.json().catch(() => ({}));
            throw new Error(errorDetail(err, 'Failed to start download'));
        }
        
        const result = await response.json();
        
        // Show download status
        showDownloadStatus();

        const queuedIds = new Set(result.queued_track_ids || []);
        const tracksToPoll = currentAlbum.tracks.filter(t => queuedIds.has(t.id));

        tracksToPoll.forEach(track => {
            track.provider = currentAlbum.provider;
            pendingRetryByTrackId.set(track.id, { track, videoId: null });
            activeDownloads.set(track.id, { status: 'queued', progress: 0, track: track });
            addStatusItem(track.id, track, 'queued', `Queued (${isPlaylist ? 'Playlist' : 'Album'}: ${currentAlbum.name})`, 0);
            pollDownloadStatus(track.id, track);
        });
        
        hideAlbumModal();
        
    } catch (err) {
        showError(`Download failed: ${err.message}`);
    }
}

// Album modal event listeners
document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    if (!document.getElementById('albumModal').classList.contains('hidden')) hideAlbumModal();
    if (!document.getElementById('candidateModal').classList.contains('hidden')) hideCandidateModal();
});
document.getElementById('albumModalClose')?.addEventListener('click', hideAlbumModal);
document.getElementById('closeAlbumModal')?.addEventListener('click', hideAlbumModal);
document.getElementById('downloadAlbumBtn')?.addEventListener('click', downloadAlbum);
document.getElementById('albumModal')?.addEventListener('click', (e) => {
    if (e.target.id === 'albumModal') hideAlbumModal();
});

