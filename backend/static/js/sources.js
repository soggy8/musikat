// Source picker: every file found for a song on Soulseek, YouTube and SoundCloud,
// so the user can choose exactly which one to download.

// Also used by settings.js and downloads.js (at run time, after this file loads)
const SOURCE_LABELS = { soulseek: 'Soulseek', youtube: 'YouTube', soundcloud: 'SoundCloud', droploud: 'Droploud' };

const ICON_SOURCES = '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M15 6H3v2h12V6zm0 4H3v2h12v-2zM3 16h8v-2H3v2zM17 6v8.18c-.31-.11-.65-.18-1-.18-1.66 0-3 1.34-3 3s1.34 3 3 3 3-1.34 3-3V8h3V6h-5z"/></svg>';

const ICON_EXTERNAL = '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M14 3h7v7h-2V6.41l-9.29 9.3-1.42-1.42 9.3-9.29H14V3zM5 5h6v2H7v10h10v-4h2v6H5V5z"/></svg>';

const ICON_UPLOAD = '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M5 20h14v-2H5v2zM19 9h-4V3H9v6H5l7 7 7-7z"/></svg>';

const sourcePicker = {
    track: null,
    tab: null,
    results: {},  // source -> {state: 'loading'|'done'|'error', items, error}
    token: 0,     // ignores answers for a song the picker no longer shows
};

function pickerSources() {
    // Droploud is search only, so it is always last and always listed
    return [...['soulseek', 'youtube', 'soundcloud'].filter((s) =>
        s === 'youtube' || serverSources[s]), 'droploud'];
}

function pickSourceButtonHtml(track) {
    const id = escapeHtml(String(track.id));
    return `<button type="button" class="icon-src" data-pick-source="${id}"
        aria-label="Choose where to download ${escapeHtml(track.name)} from" title="Choose source">${ICON_SOURCES}</button>`;
}

function formatBytes(bytes) {
    if (!bytes) return '';
    return bytes >= 1e9 ? `${(bytes / 1e9).toFixed(1)} GB` : `${(bytes / 1e6).toFixed(1)} MB`;
}

function remoteName(path) {
    const parts = String(path || '').split(/[\\/]/).filter(Boolean);
    return { name: parts[parts.length - 1] || path, folder: parts.slice(-3, -1).join(' / ') };
}

function audioDetails(c) {
    const ext = (c.extension || '').toUpperCase();
    if (c.bit_depth && c.sample_rate) return `${ext} ${c.bit_depth}-bit/${+(c.sample_rate / 1000).toFixed(1)} kHz`;
    if (c.bit_rate) return `${ext} ${c.bit_rate} kbps`;
    return ext;
}

function scoreChip(score) {
    if (score == null) return '';
    const pct = Math.round(score * 100);
    const cls = score >= 0.8 ? 'score-high' : score >= 0.5 ? 'score-medium' : 'score-low';
    return `<span class="candidate-score ${cls}">${pct}% match</span>`;
}

function lengthChip(seconds, wantMs) {
    if (!seconds) return '';
    const diff = wantMs ? Math.round(seconds - wantMs / 1000) : 0;
    const off = Math.abs(diff) > 3 ? ` <span class="source-off">(${diff > 0 ? '+' : ''}${diff}s)</span>` : '';
    return `<span>${formatDuration(seconds * 1000)}${off}</span>`;
}

function droploudRow(c, index) {
    const info = [c.artist, c.genre, c.downloads != null ? `${c.downloads} downloads` : '']
        .filter(Boolean).map(String).join(' · ');
    const cover = c.cover_url
        ? `<img class="candidate-cover" src="${escapeHtml(c.cover_url)}" alt="" loading="lazy">` : '';
    return `
        <div class="candidate-card">
            ${cover}
            <div class="candidate-info">
                <div class="candidate-title-row">
                    <div class="candidate-title" title="${escapeHtml(c.title)}">${escapeHtml(c.title)}</div>
                </div>
                ${info ? `<div class="candidate-channel">${escapeHtml(info)}</div>` : ''}
            </div>
            <a class="btn btn-download candidate-select" href="${escapeHtml(c.url)}" target="_blank" rel="noopener noreferrer"
                title="Open on Droploud">${ICON_EXTERNAL}Open on Droploud</a>
            <button type="button" class="btn btn-secondary candidate-select candidate-upload admin-only" data-add-file-index="${index}"
                title="Add the file you downloaded from Droploud to the library">${ICON_UPLOAD}Add downloaded file</button>
        </div>`;
}

function candidateRow(source, c, index) {
    if (source === 'droploud') return droploudRow(c, index);
    const want = sourcePicker.track?.duration_ms;
    let title;
    let sub;
    let chips;
    let link = '';
    if (source === 'soulseek') {
        const { name, folder } = remoteName(c.filename);
        title = name;
        sub = folder;
        chips = [
            `<span class="source-format">${escapeHtml(audioDetails(c))}</span>`,
            `<span>${formatBytes(c.size)}</span>`,
            lengthChip(c.length, want),
            c.free_slot ? '<span class="score-high">free slot</span>'
                : `<span class="score-medium">queue ${escapeHtml(String(c.queue || 0))}</span>`,
            `<span>${escapeHtml(c.username)}</span>`,
        ];
    } else {
        title = c.title;
        sub = source === 'youtube' ? c.channel : c.uploader;
        chips = [lengthChip(c.duration, want), scoreChip(c.score)];
        const url = source === 'youtube' ? c.url : (c.page_url || c.url);
        if (url) {
            link = `<a class="candidate-external" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer"
                title="Listen on ${SOURCE_LABELS[source]}" aria-label="Listen on ${SOURCE_LABELS[source]}">${ICON_EXTERNAL}</a>`;
        }
    }
    return `
        <div class="candidate-card">
            <div class="candidate-info">
                <div class="candidate-title-row">
                    <div class="candidate-title" title="${escapeHtml(title)}">${escapeHtml(title)}</div>${link}
                </div>
                ${sub ? `<div class="candidate-channel">${escapeHtml(sub)}</div>` : ''}
                <div class="candidate-meta">${chips.filter(Boolean).join('')}</div>
            </div>
            <button type="button" class="btn btn-download candidate-select" data-pick-index="${index}">Download</button>
        </div>`;
}

function renderSourceTabs() {
    const tabs = document.getElementById('sourceTabs');
    tabs.innerHTML = pickerSources().map((s) => {
        const r = sourcePicker.results[s] || {};
        const count = r.state === 'done' ? ` (${r.items.length})` : r.state === 'loading' ? ' …' : '';
        const selected = s === sourcePicker.tab;
        return `<button type="button" role="tab" class="source-tab${selected ? ' active' : ''}" data-source-tab="${s}"
            aria-selected="${selected}">${SOURCE_LABELS[s]}${count}</button>`;
    }).join('');
}

function renderSourceResults() {
    const box = document.getElementById('sourceResults');
    const s = sourcePicker.tab;
    const r = sourcePicker.results[s] || { state: 'loading' };
    if (r.state === 'loading') {
        const slow = s === 'soulseek' ? ' Soulseek collects answers from other users for about 15 seconds.' : '';
        box.innerHTML = `<p class="source-status"><span class="spinner-inline" aria-hidden="true"></span>Searching ${SOURCE_LABELS[s]}…${slow}</p>`;
    } else if (r.state === 'error') {
        box.innerHTML = `<p class="source-status source-error">${escapeHtml(r.error)}</p>`;
    } else if (!r.items.length) {
        const why = s === 'soulseek'
            ? `No ${serverSources.formats.map((f) => f.toUpperCase()).join(' or ') || 'FLAC'} file of this song with the right title, artist and length.`
            : s === 'droploud'
                ? 'No remixes or edits of this song on Droploud.'
                : 'Nothing with the right title, artist and length.';
        box.innerHTML = `<p class="source-status">${why}</p>`;
    } else {
        box.innerHTML = r.items.map((c, i) => candidateRow(s, c, i)).join('');
    }
}

async function loadSourceCandidates(source, token) {
    const track = sourcePicker.track;
    const provider = track.provider || getMetadataProvider();
    try {
        const res = await fetch(resolveAppUrl(
            `api/sources/${source}/${encodeURIComponent(track.id)}?provider=${encodeURIComponent(provider)}`));
        const data = await res.json().catch(() => ({}));
        if (token !== sourcePicker.token) return;
        sourcePicker.results[source] = res.ok
            ? { state: 'done', items: data.candidates || [] }
            : { state: 'error', error: errorDetail(data, `Could not search ${SOURCE_LABELS[source]}`) };
    } catch (err) {
        if (token !== sourcePicker.token) return;
        sourcePicker.results[source] = { state: 'error', error: `Could not search ${SOURCE_LABELS[source]}: ${err.message}` };
    }
    renderSourceTabs();
    if (sourcePicker.tab === source) renderSourceResults();
}

/**
 * Open the picker for a song. options.uncertain: opened because the YouTube match
 * was unsure (options.youtube holds the candidates already found).
 */
function openSourcePicker(track, options = {}) {
    const token = ++sourcePicker.token;
    sourcePicker.track = track;
    sourcePicker.results = {};
    const sources = pickerSources();
    sourcePicker.tab = options.uncertain ? 'youtube' : sources[0];

    document.getElementById('sourceModalNote').textContent = options.uncertain
        ? "The YouTube match isn't certain. Pick the right version, or a file from another source."
        : 'Pick the exact file to download.';
    document.getElementById('sourceModalTrack').innerHTML = `
        <div class="looking-for"><strong>${escapeHtml(track.name)}</strong> · ${escapeHtml(track.artist || '')}
        ${track.duration_ms ? ` · ${formatDuration(track.duration_ms)}` : ''}</div>`;

    for (const s of sources) {
        if (s === 'youtube' && options.youtube) {
            sourcePicker.results.youtube = { state: 'done', items: options.youtube };
        } else {
            sourcePicker.results[s] = { state: 'loading' };
            loadSourceCandidates(s, token);
        }
    }
    renderSourceTabs();
    renderSourceResults();
    const modal = document.getElementById('sourceModal');
    modal.classList.remove('hidden');
    modal.querySelector('.source-tab.active')?.focus();
}

function hideSourcePicker() {
    sourcePicker.token++;
    sourcePicker.track = null;
    document.getElementById('sourceModal').classList.add('hidden');
}

function initSourcePicker() {
    const modal = document.getElementById('sourceModal');
    if (!modal) return;
    document.getElementById('sourceModalClose').addEventListener('click', hideSourcePicker);
    modal.addEventListener('click', (e) => {
        if (e.target === modal) hideSourcePicker();
    });
    document.getElementById('sourceTabs').addEventListener('click', (e) => {
        const tab = e.target.closest('[data-source-tab]');
        if (!tab) return;
        sourcePicker.tab = tab.dataset.sourceTab;
        renderSourceTabs();
        renderSourceResults();
    });
    document.getElementById('sourceResults').addEventListener('click', (e) => {
        const addBtn = e.target.closest('[data-add-file-index]');
        if (addBtn && sourcePicker.track) {
            // A file the user downloaded from Droploud by hand: pick it and it is tagged like a download
            const c = (sourcePicker.results.droploud?.items || [])[Number(addBtn.dataset.addFileIndex)];
            if (!c) return;
            hideSourcePicker();
            uploadTrackFile({
                name: c.title, artist: c.artist, genre: c.genre, cover_url: c.cover_url,
                source: 'droploud', source_url: c.url,
            });
            return;
        }
        const btn = e.target.closest('[data-pick-index]');
        if (!btn || !sourcePicker.track) return;
        const source = sourcePicker.tab;
        const c = (sourcePicker.results[source]?.items || [])[Number(btn.dataset.pickIndex)];
        if (!c) return;
        const track = sourcePicker.track;
        hideSourcePicker();
        if (source === 'youtube') downloadTrack(track, c.video_id);
        else if (source === 'soulseek') {
            downloadTrack(track, null, { source, username: c.username, filename: c.filename, size: c.size });
        } else downloadTrack(track, null, { source, url: c.url, title: c.title, uploader: c.uploader });
    });
}
