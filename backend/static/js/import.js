// ============ IMPORT (CSV, M3U, ListenBrainz, Last.fm) ============

const IMPORT_KINDS = {
    file: {
        hint: 'CSV exports from Exportify, TuneMyMusic or a spreadsheet (columns like Track Name and Artist), or playlist files from a music player.',
    },
    listenbrainz_playlist: {
        label: 'Playlist link',
        placeholder: 'https://listenbrainz.org/playlist/…',
        hint: 'Any public ListenBrainz playlist, including the weekly ones it makes for you.',
    },
    listenbrainz_loved: { label: 'ListenBrainz user name', placeholder: 'your user name', hint: 'Songs you marked as loved.' },
    listenbrainz_top: { label: 'ListenBrainz user name', placeholder: 'your user name', hint: 'Your 100 most played songs.' },
    lastfm_loved: { label: 'Last.fm user name', placeholder: 'your user name', hint: 'Songs you marked as loved.', lastfm: true },
    lastfm_top: { label: 'Last.fm user name', placeholder: 'your user name', hint: 'Your 100 most played songs.', lastfm: true },
};

let importPanelReady = false;
let currentImport = null;
let lastfmAvailable = true;

function initImportPanel() {
    if (importPanelReady) return;
    importPanelReady = true;
    const kind = document.getElementById('importKind');
    const form = document.getElementById('importForm');
    if (!kind || !form) return;
    kind.addEventListener('change', updateImportForm);
    form.addEventListener('submit', (e) => {
        e.preventDefault();
        startImport();
    });
    document.getElementById('importSelectAll').addEventListener('change', (e) => {
        document.querySelectorAll('#importList input[type="checkbox"]:not(:disabled)').forEach((box) => {
            box.checked = e.target.checked;
        });
        updateImportDownloadButton();
    });
    document.getElementById('importList').addEventListener('change', updateImportDownloadButton);
    document.getElementById('importDownloadBtn').addEventListener('click', downloadImport);

    fetch(resolveAppUrl('api/import-sources'))
        .then((r) => (r.ok ? r.json() : null))
        .then((data) => {
            if (!data) return;
            lastfmAvailable = !!data.lastfm;
            updateImportForm();
        })
        .catch(() => {});
    updateImportForm();
}

function updateImportForm() {
    const kind = document.getElementById('importKind').value;
    const info = IMPORT_KINDS[kind] || IMPORT_KINDS.file;
    const isFile = kind === 'file';
    document.getElementById('importFileRow').classList.toggle('hidden', !isFile);
    document.getElementById('importValueRow').classList.toggle('hidden', isFile);
    document.getElementById('importValueLabel').textContent = info.label || '';
    document.getElementById('importValue').placeholder = info.placeholder || '';
    const unavailable = info.lastfm && !lastfmAvailable;
    document.getElementById('importHint').textContent = unavailable
        ? 'Last.fm import needs LASTFM_API_KEY on the server (a free key from last.fm/api).'
        : info.hint;
    document.getElementById('importBtn').disabled = unavailable;
}

function setImportStatus(text, isError = false) {
    const el = document.getElementById('importStatus');
    el.textContent = text || '';
    el.classList.toggle('hidden', !text);
    el.classList.toggle('is-error', !!isError);
}

async function readImportFile() {
    const file = document.getElementById('importFile').files[0];
    if (!file) throw new Error('Choose a file first.');
    if (file.size > 2_000_000) throw new Error('That file is too big (2 MB at most).');
    const text = await file.text();
    const isM3u = /\.m3u8?$/i.test(file.name) || text.trimStart().startsWith('#EXTM3U');
    return { kind: isM3u ? 'm3u' : 'csv', text, name: file.name.replace(/\.[^.]+$/, '') };
}

async function startImport() {
    const btn = document.getElementById('importBtn');
    const kind = document.getElementById('importKind').value;
    document.getElementById('importResults').classList.add('hidden');
    currentImport = null;
    let body;
    try {
        if (kind === 'file') {
            body = await readImportFile();
        } else {
            const value = document.getElementById('importValue').value.trim();
            if (!value) throw new Error(`Enter a ${(IMPORT_KINDS[kind].label || 'value').toLowerCase()}.`);
            body = { kind, value };
        }
    } catch (e) {
        setImportStatus(e.message, true);
        return;
    }
    body.provider = getMetadataProvider();

    btn.disabled = true;
    setImportStatus('Reading the list…');
    try {
        const response = await fetch(resolveAppUrl('api/import'), {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(errorDetail(data, 'Could not read the list'));
        await followImport(data.import_id);
    } catch (e) {
        setImportStatus(e.message, true);
    } finally {
        btn.disabled = false;
    }
}

async function followImport(importId) {
    for (;;) {
        const response = await fetch(resolveAppUrl(`api/import/${encodeURIComponent(importId)}`));
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(errorDetail(data, 'Import failed'));
        if (data.status === 'error') throw new Error(data.error || 'Import failed');
        if (data.status === 'done') {
            showImportResults(data);
            return;
        }
        setImportStatus(`Matching songs to the catalog… ${data.done} of ${data.total}`);
        await new Promise((resolve) => setTimeout(resolve, 700));
    }
}

function showImportResults(data) {
    currentImport = data;
    const found = data.matches.filter((m) => m.track).length;
    const missing = data.matches.length - found;
    setImportStatus(missing
        ? `Found ${found} of ${data.matches.length} songs. ${missing === 1 ? "The one not found is" : `The ${missing} not found are`} listed last.`
        : `Found all ${found} songs.`);
    document.getElementById('importName').textContent = data.name;
    document.getElementById('importSelectAll').checked = true;

    const ordered = [...data.matches.filter((m) => m.track), ...data.matches.filter((m) => !m.track)];
    document.getElementById('importList').innerHTML = ordered.map((m) => {
        const asked = `${m.song.artist ? `${escapeHtml(m.song.artist)} – ` : ''}${escapeHtml(m.song.title)}`;
        if (!m.track) {
            return `<li class="import-item is-missing">
                <input type="checkbox" disabled aria-label="Not found">
                <div class="import-item-text"><span class="import-item-title">${asked}</span>
                <span class="import-item-sub">Not found in the catalog</span></div></li>`;
        }
        const t = m.track;
        const id = escapeHtml(String(t.id));
        const art = t.album_art ? `<img src="${escapeHtml(t.album_art)}" alt="" loading="lazy">` : '<span class="import-item-art"></span>';
        return `<li class="import-item">
            <input type="checkbox" id="imp-${id}" value="${id}" checked>
            <label for="imp-${id}" class="import-item-label">${art}
                <span class="import-item-text"><span class="import-item-title">${escapeHtml(t.name)}</span>
                <span class="import-item-sub">${escapeHtml(t.artist)}${t.album ? ` · ${escapeHtml(t.album)}` : ''}</span></span>
            </label></li>`;
    }).join('');
    document.getElementById('importResults').classList.remove('hidden');
    updateImportDownloadButton();
}

function selectedImportIds() {
    return [...document.querySelectorAll('#importList input[type="checkbox"]:checked:not(:disabled)')].map((b) => b.value);
}

function updateImportDownloadButton() {
    const n = selectedImportIds().length;
    const btn = document.getElementById('importDownloadBtn');
    btn.textContent = n === 1 ? 'Download 1 song' : `Download ${n} songs`;
    btn.disabled = n === 0;
}

async function downloadImport() {
    if (!currentImport) return;
    const ids = selectedImportIds();
    if (!ids.length) return;
    const btn = document.getElementById('importDownloadBtn');
    const place = getDownloadLocationPlace();
    const formatSelect = document.getElementById('audioFormat');
    const qualitySelect = document.getElementById('audioQuality');
    btn.disabled = true;
    try {
        const response = await fetch(resolveAppUrl(`api/import/${encodeURIComponent(currentImport.id)}/download`), {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                track_ids: ids,
                location: place.location,
                format: (formatSelect && formatSelect.value) || defaultFormat,
                quality: (qualitySelect && qualitySelect.value) || defaultQuality,
                max_retries: getDownloadMaxRetries(),
                source: getDownloadSource(),
                make_playlist: makePlaylists(),
                ...navidromeLibraryField(place),
            }),
        });
        const result = await response.json().catch(() => ({}));
        if (!response.ok) {
            showToast(errorDetail(result, 'Could not start the download'), response.status === 400 ? 'info' : 'error', 6000);
            return;
        }
        showDownloadStatus();
        if (result.message) showToast(result.message, 'info', 5000);
        announcePlaylistFile(result);
        if (result.already_running) {
            const item = { album_id: result.batch_id, name: currentImport.name, artist: '', album_art: null,
                total_tracks: result.total_tracks };
            addAlbumStatusItem(item);
            pollAlbumStatus(item);
            return;
        }
        const byId = new Map(currentImport.matches.filter((m) => m.track).map((m) => [String(m.track.id), m.track]));
        (result.queued_track_ids || []).forEach((id) => {
            const track = { ...(byId.get(String(id)) || { id, name: 'Imported song', artist: '' }) };
            track.provider = currentImport.provider;
            pendingRetryByTrackId.set(id, { track, videoId: null });
            activeDownloads.set(id, { status: 'queued', progress: 0, track });
            updateDownloadButton(id, true);
            addStatusItem(id, track, 'queued', `Queued (${currentImport.name})`, 0);
            pollDownloadStatus(id, track);
        });
    } catch (e) {
        showToast(e.message || 'Could not start the download', 'error', 6000);
    } finally {
        updateImportDownloadButton();
    }
}
