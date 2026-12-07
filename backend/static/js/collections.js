// Album / playlist window and "Download All".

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
