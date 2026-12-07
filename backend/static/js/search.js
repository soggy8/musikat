// Search box: track/album search, pasted links, results lists.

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

// Search type: 'tracks' or 'albums'
let searchType = 'tracks';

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
