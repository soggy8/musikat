// Search box: track/album/artist search, live search, pasted links, results lists.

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

function buildAlbumExistsUrl(albumId) {
    const place = getDownloadLocationPlace();
    let url = `api/album/${encodeURIComponent(albumId)}/exists?provider=${encodeURIComponent(getMetadataProvider())}&location=${encodeURIComponent(place.location)}`;
    if (place.location === 'navidrome' && place.navidromeLibrary) {
        url += `&navidrome_library=${encodeURIComponent(place.navidromeLibrary)}`;
    }
    return resolveAppUrl(url);
}

// Browser downloads go to the user's computer, which the server can't see
function libraryChecksApply() {
    return getDownloadLocationPlace().location === 'navidrome';
}

// Search type: 'tracks', 'albums' or 'artists'
let searchType = 'tracks';

// Results currently shown, so their "in library" marks can be refreshed
let lastSearchTracks = [];
let lastSearchAlbums = [];

// ============ RECENT SEARCHES ============

const RECENT_SEARCHES_STORAGE = 'musikat_recent_searches';
const MAX_RECENT_SEARCHES = 8;

function getRecentSearches() {
    try {
        const list = JSON.parse(loadSetting(RECENT_SEARCHES_STORAGE) || '[]');
        return Array.isArray(list) ? list.filter((s) => typeof s === 'string' && s.trim()) : [];
    } catch {
        return [];
    }
}

function addRecentSearch(query) {
    const q = query.trim();
    if (!q || isYouTubeUrl(q) || isCatalogLink(q)) return;
    const list = getRecentSearches().filter((s) => s.toLowerCase() !== q.toLowerCase());
    list.unshift(q);
    saveSetting(RECENT_SEARCHES_STORAGE, JSON.stringify(list.slice(0, MAX_RECENT_SEARCHES)));
}

function clearRecentSearches() {
    saveSetting(RECENT_SEARCHES_STORAGE, '[]');
    renderRecentSearches();
}

function renderRecentSearches() {
    const box = document.getElementById('recentSearches');
    if (!box) return;
    const list = getRecentSearches();
    if (!list.length || searchInput.value.trim()) {
        box.classList.add('hidden');
        box.innerHTML = '';
        return;
    }
    box.innerHTML =
        '<span class="recent-label">Recent:</span>' +
        list.map((q) => `<button type="button" class="recent-chip" data-recent="${escapeHtml(q)}">${escapeHtml(q)}</button>`).join('') +
        '<button type="button" class="recent-clear" title="Clear recent searches">Clear</button>';
    box.classList.remove('hidden');
}

// ============ LIVE SEARCH + KEYBOARD NAVIGATION ============

const SEARCH_DEBOUNCE_MS = 350;
const LIVE_SEARCH_MIN_CHARS = 2;
let searchDebounceTimer = null;
let searchAbortController = null;

// Each search gets a number; a slower, older response must not replace newer results.
let searchSeq = 0;

function cancelPendingSearch() {
    if (searchDebounceTimer) {
        clearTimeout(searchDebounceTimer);
        searchDebounceTimer = null;
    }
    if (searchAbortController) {
        searchAbortController.abort();
        searchAbortController = null;
    }
}

function scheduleLiveSearch() {
    resetKbdNav();
    cancelPendingSearch();
    const query = searchInput.value.trim();
    if (!query) {
        hideError();
        hideLoading();
        renderRecentSearches();
        return;
    }
    document.getElementById('recentSearches')?.classList.add('hidden');
    if (query.length < LIVE_SEARCH_MIN_CHARS) return;
    searchDebounceTimer = setTimeout(() => {
        searchDebounceTimer = null;
        handleSearch();
    }, SEARCH_DEBOUNCE_MS);
}

let kbdIndex = -1;

function getVisibleResultCards() {
    for (const list of [tracksList, albumsList, artistsList]) {
        if (list && !list.classList.contains('hidden')) {
            return Array.from(list.querySelectorAll('.track-card, .album-card'));
        }
    }
    return [];
}

function resetKbdNav() {
    kbdIndex = -1;
    document.querySelectorAll('.kbd-active').forEach((el) => el.classList.remove('kbd-active'));
}

function moveKbdSelection(delta) {
    const cards = getVisibleResultCards();
    if (!cards.length) return;
    kbdIndex = (kbdIndex + delta + cards.length) % cards.length;
    cards.forEach((c, i) => c.classList.toggle('kbd-active', i === kbdIndex));
    cards[kbdIndex].scrollIntoView({ block: 'nearest', behavior: 'smooth' });
}

// Enter on a highlighted result: download a track, open an album or artist
function activateKbdSelection() {
    const cards = getVisibleResultCards();
    if (kbdIndex < 0 || kbdIndex >= cards.length) return false;
    const card = cards[kbdIndex];
    const dlTrack = card.querySelector('[data-download-track]');
    if (dlTrack && !dlTrack.disabled) {
        dlTrack.click();
        return true;
    }
    if (card.dataset.albumId) {
        showAlbumDetails(card.dataset.albumId);
        return true;
    }
    if (card.dataset.artistId) {
        showArtistAlbums(card.dataset.artistId);
        return true;
    }
    return false;
}

function setSearchType(type) {
    searchType = type;
    document.getElementById('searchTracks')?.classList.toggle('active', type === 'tracks');
    document.getElementById('searchAlbums')?.classList.toggle('active', type === 'albums');
    document.getElementById('searchArtists')?.classList.toggle('active', type === 'artists');
    if (searchInput.value.trim()) handleSearch();
}

// ============ SEARCH ============

async function handleSearch() {
    const query = searchInput.value.trim();

    if (!query) {
        showError('Please enter a search query');
        return;
    }

    cancelPendingSearch();
    const controller = new AbortController();
    searchAbortController = controller;
    const signal = controller.signal;
    const seq = ++searchSeq;
    const isCurrent = () => seq === searchSeq && !signal.aborted;

    hideError();
    showLoading();
    hideResults();
    hideReverseResults();
    clearArtistHeader();

    // Deezer / Spotify playlist or album link: show it with a "Download All" button
    if (isCatalogLink(query)) {
        try {
            const response = await fetch(resolveAppUrl('api/link/resolve'), {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ url: query }),
                signal,
            });
            const data = await response.json().catch(() => ({}));
            if (!response.ok) throw new Error(errorDetail(data, 'Could not open this link'));
            if (!isCurrent()) return;
            hideLoading();
            if (data.type === 'search') {
                // Spotify link on a server without Spotify: search for what it names
                searchInput.value = data.query;
                setSearchType(data.search_type || 'tracks'); // runs the search
            } else if (data.type === 'artist') {
                showArtistAlbums(data.id, data.provider);
            } else if (data.type === 'track') {
                showResults();
                displayTracks([{ ...data.track, provider: data.provider }]);
            } else {
                renderCollectionModal(data);
            }
        } catch (err) {
            if (!isCurrent()) return;
            hideLoading();
            showError(err.message);
        }
        return;
    }

    // Reverse flow: YouTube / YouTube Music URL pasted into search box
    if (isYouTubeUrl(query)) {
        try {
            const data = await reverseLookupYouTube(query, signal);
            if (!isCurrent()) return;
            hideLoading();
            showReverseResults(data);
        } catch (err) {
            if (!isCurrent()) return;
            hideLoading();
            showError(`Reverse lookup failed: ${err.message}`);
        }
        return;
    }

    try {
        if (searchType === 'albums') {
            const albums = await searchCatalog('api/search/albums', query, signal, 'Album search failed');
            if (!isCurrent()) return;
            displayAlbums(albums);
        } else if (searchType === 'artists') {
            const artists = await searchCatalog('api/search/artists', query, signal, 'Artist search failed');
            if (!isCurrent()) return;
            displayArtists(artists);
        } else {
            const tracks = await searchCatalog('api/search', query, signal, 'Search failed');
            if (!isCurrent()) return;
            displayTracks(tracks);
        }
        addRecentSearch(query);
        hideLoading();
        showResults();
    } catch (err) {
        if (!isCurrent()) return;
        hideLoading();
        showError(`Search failed: ${err.message}`);
    }
}

async function searchCatalog(path, query, signal, failMessage) {
    const response = await fetch(resolveAppUrl(path), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ query, limit: 20, provider: getMetadataProvider() }),
        signal,
    });
    if (!response.ok) {
        const error = await response.json().catch(() => ({}));
        throw new Error(errorDetail(error, failMessage));
    }
    return await response.json();
}

/** What to search for when something is shared to Musikat: the first link in the
 * shared url, text or title (apps put it in different fields), else the text itself. */
function sharedSearchQuery(url, text, title) {
    for (const field of [url, text, title]) {
        const m = String(field || '').match(/(https?:\/\/\S+|spotify:[a-z]+:[A-Za-z0-9]+)/);
        if (m) return m[1].replace(/[),.]+$/, '');
    }
    return String(text || title || '').trim().slice(0, 200);
}

function isCatalogLink(input) {
    if (/^spotify:(album|playlist|track|artist):/i.test(input)) return true;
    try {
        const host = new URL(input).hostname.toLowerCase();
        return ['open.spotify.com', 'spotify.link', 'spotify.app.link', 'deezer.com', 'www.deezer.com',
            'link.deezer.com', 'deezer.page.link', 'music.apple.com', 'itunes.apple.com'].includes(host);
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

// ============ TRACK RESULTS ============

function showOnlyList(list) {
    for (const l of [tracksList, albumsList, artistsList]) {
        if (l) l.classList.toggle('hidden', l !== list);
    }
    resetKbdNav();
}

function displayTracks(tracks) {
    showOnlyList(tracksList);
    lastSearchTracks = tracks;

    if (tracks.length === 0) {
        tracksList.innerHTML = '<p class="empty-results">No tracks found. Try artist + title, or the other catalog.</p>';
        return;
    }

    // Show the results right away, then mark the ones already in the library
    tracksList.innerHTML = tracks.map(track => createTrackCard(track)).join('');
    refreshTrackLibraryMarks(tracks);
}

async function refreshTrackLibraryMarks(tracks) {
    if (!libraryChecksApply() || !tracks.length) return;
    const place = getDownloadLocationPlace();
    try {
        const response = await fetch(resolveAppUrl('api/tracks/exists'), {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                tracks: tracks.slice(0, 100).map((t) => ({ id: String(t.id), name: t.name, artist: t.artist, album: t.album })),
                location: place.location,
                provider: getMetadataProvider(),
                ...navidromeLibraryField(place),
            }),
        });
        if (!response.ok) return;
        const results = (await response.json()).results || {};
        Object.keys(results).filter((id) => results[id]).forEach((id) => updateTrackToDownloaded(id));
    } catch {
        // Not fatal: the tracks just aren't marked
    }
}

// Re-mark what is on screen, e.g. after "Download to" changed
function refreshLibraryIndicatorsForCurrentView() {
    if (!tracksList.classList.contains('hidden') && lastSearchTracks.length) {
        displayTracks(lastSearchTracks);
    } else if (!albumsList.classList.contains('hidden') && lastSearchAlbums.length) {
        const header = currentArtist;
        displayAlbums(lastSearchAlbums);
        if (header) renderArtistHeader(header);
    }
    const albumModalEl = document.getElementById('albumModal');
    if (albumModalEl && !albumModalEl.classList.contains('hidden') && currentAlbum && currentAlbum.type === 'album') {
        refreshAlbumModalLibrary(currentAlbum);
    }
}

const ICON_DL = '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M5 20h14v-2H5v2zm7-3 7-7h-4V3H9v7H5l7 7z"/></svg>';

const ICON_CHECK = '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M9 16.17 4.83 12l-1.42 1.41L9 19 21 7l-1.41-1.41z"/></svg>';

const IN_LIBRARY_MARK = `<span class="in-library-mark" title="In library">${ICON_CHECK}<span>In library</span></span>`;

function createTrackCard(track) {
    const albumArt = artUrl(track.album_art);
    const duration = formatDuration(track.duration_ms);
    const isDownloading = activeDownloads.has(track.id);
    const id = escapeHtml(String(track.id));

    return `
        <div class="track-card" data-track-id="${id}">
            <div class="media-art">
                <img src="${albumArt}" alt="${escapeHtml(track.album)}" class="track-art" />
            </div>
            <div class="track-info">
                <div class="track-name">${escapeHtml(track.name)}</div>
                <div class="track-artist">${escapeHtml(track.artist)}</div>
                <div class="track-album">${escapeHtml(track.album)} • ${duration}</div>
            </div>
            <div class="track-actions">
                ${pickSourceButtonHtml(track)}
                <button type="button" class="icon-dl" data-download-track="${id}" ${isDownloading ? 'disabled aria-busy="true"' : ''}
                    aria-label="Download ${escapeHtml(track.name)}" title="Download">${ICON_DL}</button>
            </div>
        </div>
    `;
}

// ============ ALBUM RESULTS ============

function displayAlbums(albums) {
    showOnlyList(albumsList);
    clearArtistHeader();
    lastSearchAlbums = albums;

    if (albums.length === 0) {
        albumsList.innerHTML = '<p class="empty-results">No albums found</p>';
        return;
    }

    albumsList.innerHTML = albums.map(album => createAlbumCard(album)).join('');
    albumCheckGeneration += 1;  // drop the checks still waiting for the previous list
    if (libraryChecksApply()) albums.forEach((album) => refreshAlbumLibraryStatus(album.id));
}

// Each album check costs the server a catalog request (Deezer allows ~50 per 5 s),
// so only a few run at once and checks for a list no longer shown are skipped.
const ALBUM_CHECKS_AT_ONCE = 3;
let albumCheckGeneration = 0;
let albumChecksRunning = 0;
const albumCheckQueue = [];

function runAlbumCheck(task) {
    albumCheckQueue.push({ generation: albumCheckGeneration, task });
    pumpAlbumChecks();
}

function pumpAlbumChecks() {
    while (albumChecksRunning < ALBUM_CHECKS_AT_ONCE && albumCheckQueue.length) {
        const { generation, task } = albumCheckQueue.shift();
        if (generation !== albumCheckGeneration) continue;
        albumChecksRunning += 1;
        task().finally(() => {
            albumChecksRunning -= 1;
            pumpAlbumChecks();
        });
    }
}

function createAlbumCard(album) {
    const albumArt = artUrl(album.album_art);
    const year = album.release_date ? album.release_date.split('-')[0] : '';
    const meta = [album.total_tracks ? `${album.total_tracks} tracks` : '', year].filter(Boolean).join(' • ');
    const id = escapeHtml(String(album.id));

    return `
        <div class="album-card" id="album-${id}" data-album-id="${id}" tabindex="0">
            <div class="media-art">
                <img src="${albumArt}" alt="${escapeHtml(album.name)}" class="album-art" />
                <button type="button" class="icon-dl album-dl" data-download-album="${id}"
                    aria-label="Download ${escapeHtml(album.name)}" title="Download album">${ICON_DL}</button>
                <span class="art-check hidden">${ICON_CHECK}</span>
            </div>
            <div class="album-info">
                <div class="album-name">${escapeHtml(album.name)}</div>
                <div class="album-artist">${escapeHtml(album.artist)}</div>
                <div class="album-meta">${meta}</div>
                <div class="album-library-meta" hidden></div>
            </div>
        </div>
    `;
}

function refreshAlbumLibraryStatus(albumId) {
    if (!libraryChecksApply() || !document.getElementById(`album-${albumId}`)) return;
    runAlbumCheck(async () => {
        try {
            const response = await fetch(buildAlbumExistsUrl(albumId));
            if (!response.ok) return;
            const data = await response.json();
            applyAlbumLibraryStatus(albumId, data.have || 0, data.total || 0);
        } catch {
            // leave the card as it is
        }
    });
}

function applyAlbumLibraryStatus(albumId, have, total) {
    const card = document.getElementById(`album-${albumId}`);
    if (!card) return;
    const complete = total > 0 && have === total;
    const partial = have > 0 && have < total;
    card.classList.toggle('is-owned', complete);
    card.classList.toggle('is-partial', partial);
    const meta = card.querySelector('.album-library-meta');
    const dl = card.querySelector('[data-download-album]');
    const check = card.querySelector('.art-check');
    if (meta) {
        meta.hidden = !(complete || partial);
        meta.textContent = complete ? 'In library' : (partial ? `${have}/${total} in library` : '');
    }
    if (dl) dl.hidden = complete;
    if (check) check.classList.toggle('hidden', !complete);
}

// ============ ARTIST RESULTS ============

function displayArtists(artists) {
    showOnlyList(artistsList);
    clearArtistHeader();

    if (!artists || artists.length === 0) {
        artistsList.innerHTML = '<p class="empty-results">No artists found</p>';
        return;
    }
    artistsList.innerHTML = artists.map(artist => createArtistCard(artist)).join('');
}

function createArtistCard(artist) {
    const albumCount = artist.total_albums ? `${artist.total_albums} albums` : '';
    return `
        <div class="album-card artist-card" data-artist-id="${escapeHtml(String(artist.id))}" tabindex="0" role="button">
            <div class="media-art">
                <img src="${artUrl(artist.artist_art)}" alt="${escapeHtml(artist.name)}" class="album-art" />
            </div>
            <div class="album-info">
                <div class="album-name">${escapeHtml(artist.name)}</div>
                <div class="album-meta">${albumCount}</div>
            </div>
        </div>
    `;
}
