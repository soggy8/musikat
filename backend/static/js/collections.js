// Album / playlist window, "Download All", artist pages and album-level queue items.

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
    const downloadAllBtn = document.getElementById('downloadAlbumBtn');

    title.textContent = data.name;
    const followSlot = document.getElementById('albumModalFollow');
    if (followSlot) {
        followSlot.innerHTML = isPlaylist && data.id
            ? followButtonHtml('playlist', data.id, data.provider || getMetadataProvider(), data.name)
            : '';
        refreshFollowButtons();
    }
    if (downloadAllBtn) {
        downloadAllBtn.textContent = 'Download All';
        downloadAllBtn.disabled = false;
    }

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
        <div class="album-track" data-track-id="${escapeHtml(String(track.id))}">
            <span class="track-number">${isPlaylist ? index + 1 : (track.track_number || index + 1)}</span>
            <div class="track-details">
                <span class="track-title">${escapeHtml(track.name)}${isPlaylist ? ` <span class="track-duration">${escapeHtml(track.artist)}</span>` : ''}</span>
                <span class="track-duration">${formatDuration(track.duration_ms)}</span>
            </div>
            <div class="album-track-actions">
                ${pickSourceButtonHtml(track)}
                <button type="button" class="icon-dl" data-download-track="${escapeHtml(String(track.id))}"
                    aria-label="Download ${escapeHtml(track.name)}" title="Download">${ICON_DL}</button>
            </div>
        </div>
    `).join('');

    modal.classList.remove('hidden');
    if (!isPlaylist) refreshAlbumModalLibrary(data);
}

// Mark the album's tracks that are already in the library; offer "Download missing"
async function refreshAlbumModalLibrary(album) {
    if (!libraryChecksApply()) return;
    try {
        const response = await fetch(buildAlbumExistsUrl(album.id));
        if (!response.ok) return;
        const data = await response.json();
        if (currentAlbum !== album) return;  // the window shows something else now
        const have = new Set(data.track_ids || []);
        (album.tracks || []).forEach((track) => {
            if (have.has(String(track.id))) updateTrackToDownloaded(track.id);
        });
        applyAlbumLibraryStatus(album.id, data.have || 0, data.total || 0);

        const btn = document.getElementById('downloadAlbumBtn');
        if (btn) {
            if (data.exists) {
                btn.textContent = 'In library';
                btn.disabled = true;
            } else {
                btn.textContent = data.have > 0 ? `Download missing (${(data.total || 0) - data.have})` : 'Download All';
                btn.disabled = false;
            }
        }
        const meta = document.querySelector('.album-header-meta');
        if (meta && data.total) {
            const year = album.release_date ? album.release_date.split('-')[0] : '';
            const lib = data.exists ? 'In library' : (data.have ? `${data.have}/${data.total} in library` : `${data.total} tracks`);
            meta.textContent = year ? `${lib} • ${year}` : lib;
        }
    } catch {
        // keep the window as it is
    }
}

function hideAlbumModal() {
    document.getElementById('albumModal').classList.add('hidden');
    currentAlbum = null;
}

async function downloadAlbum() {
    if (!currentAlbum) return;
    await startAlbumDownload(currentAlbum, { closeModal: true });
}

// Queue an album or playlist. `collection` needs at least id; type defaults to 'album'.
async function startAlbumDownload(collection, options = {}) {
    if (!collection || !collection.id) return;
    const isPlaylist = collection.type === 'playlist';
    const kind = isPlaylist ? 'Playlist' : 'Album';
    const provider = collection.provider || getMetadataProvider();

    const place = getDownloadLocationPlace();
    const formatSelect = document.getElementById('audioFormat');
    const qualitySelect = document.getElementById('audioQuality');
    const format = (formatSelect && formatSelect.value) ? formatSelect.value : defaultFormat;
    const quality = (qualitySelect && qualitySelect.value) ? qualitySelect.value : defaultQuality;
    const cardBtn = isPlaylist ? null : document.querySelector(`[data-download-album="${CSS.escape(String(collection.id))}"]`);
    if (cardBtn) cardBtn.disabled = true;

    try {
        const response = await fetch(resolveAppUrl(isPlaylist ? 'api/download/playlist' : 'api/download/album'), {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                ...(isPlaylist ? { playlist_id: collection.id, make_playlist: makePlaylists() } : { album_id: collection.id }),
                location: place.location,
                format: format,
                quality: quality,
                provider: provider,
                max_retries: getDownloadMaxRetries(),
                ...navidromeLibraryField(place),
            })
        });

        if (!response.ok) {
            const err = await response.json().catch(() => ({}));
            const msg = errorDetail(err, 'Failed to start download');
            if (response.status === 400) {
                // Nothing left to queue (already in the library or still downloading)
                showToast(msg, 'info', 6000);
                if (cardBtn) cardBtn.disabled = false;
                return;
            }
            throw new Error(msg);
        }

        const result = await response.json();
        showDownloadStatus();
        if (result.message) showToast(result.message, 'info', 5000);
        announcePlaylistFile(result);

        if (result.already_running) {
            // Started earlier (another tab, a page reload): follow the running jobs
            const batchId = isPlaylist ? `${provider}-${collection.id}` : collection.id;
            const item = {
                album_id: batchId,
                name: collection.name || kind,
                artist: collection.artist || '',
                album_art: collection.album_art || null,
                total_tracks: result.total_tracks,
            };
            addAlbumStatusItem(item);
            pollAlbumStatus(item);
        } else {
            const knownTracks = collection.tracks || [];
            (result.queued_track_ids || []).forEach((id) => {
                const track = knownTracks.find((t) => String(t.id) === String(id)) || {
                    id,
                    name: `${kind} track`,
                    artist: collection.artist || '',
                    album: collection.name || '',
                    album_art: collection.album_art || null,
                };
                track.provider = provider;
                if (!isPlaylist && !track.album_id) track.album_id = collection.id;
                pendingRetryByTrackId.set(id, { track, videoId: null });
                activeDownloads.set(id, { status: 'queued', progress: 0, track });
                updateDownloadButton(id, true);
                addStatusItem(id, track, 'queued', `Queued (${kind}: ${collection.name || collection.id})`, 0);
                pollDownloadStatus(id, track);
            });
        }

        if (options.closeModal) hideAlbumModal();
    } catch (err) {
        showError(`Download failed: ${err.message}`);
        if (cardBtn) cardBtn.disabled = false;
    }
}

// ============ ARTIST PAGE ============

let currentArtist = null;

function clearArtistHeader() {
    currentArtist = null;
    const header = document.getElementById('artistHeader');
    if (header) {
        header.classList.add('hidden');
        header.innerHTML = '';
    }
}

function renderArtistHeader(artist) {
    const header = document.getElementById('artistHeader');
    if (!header) return;
    currentArtist = artist;
    const albums = artist.albums || [];
    const local = !libraryChecksApply();
    header.innerHTML = `
        <img src="${artUrl(artist.artist_art)}" alt="${escapeHtml(artist.name || '')}" class="artist-header-art" />
        <div class="artist-header-info">
            <div class="artist-header-name">${escapeHtml(artist.name || 'Artist')}</div>
            <div class="artist-header-meta">${albums.length} album${albums.length === 1 ? '' : 's'}</div>
        </div>
        <div class="artist-header-actions">
            ${followButtonHtml('artist', artist.id, artist.provider || getMetadataProvider(), artist.name)}
            <button type="button" id="downloadArtistBtn" class="btn btn-primary artist-download-all admin-only"
                ${local ? 'disabled title="Choose a Navidrome library under Settings → Download to"' : ''}>
                Download all albums
            </button>
        </div>
    `;
    header.classList.remove('hidden');
    refreshFollowButtons();
    document.getElementById('downloadArtistBtn')?.addEventListener('click', () => startArtistDownload(artist));
}

async function showArtistAlbums(artistId, provider = null) {
    provider = provider || getMetadataProvider();
    try {
        showLoading();
        resetKbdNav();
        const response = await fetch(
            resolveAppUrl(`api/artist/${encodeURIComponent(artistId)}?provider=${encodeURIComponent(provider)}`),
        );
        if (!response.ok) {
            const err = await response.json().catch(() => ({}));
            throw new Error(errorDetail(err, 'Failed to fetch artist'));
        }
        const artist = await response.json();
        if (!artist.id) artist.id = artistId;
        artist.provider = provider;
        hideLoading();
        showResults();
        displayAlbums(artist.albums || []);
        renderArtistHeader(artist);
    } catch (err) {
        hideLoading();
        showError(`Failed to load artist: ${err.message}`);
    }
}

async function startArtistDownload(artist) {
    if (!artist || !artist.id) return;
    const btn = document.getElementById('downloadArtistBtn');
    if (btn) btn.disabled = true;

    const place = getDownloadLocationPlace();
    const formatSelect = document.getElementById('audioFormat');
    const qualitySelect = document.getElementById('audioQuality');
    const format = (formatSelect && formatSelect.value) ? formatSelect.value : defaultFormat;
    const quality = (qualitySelect && qualitySelect.value) ? qualitySelect.value : defaultQuality;

    try {
        showToast(`Queuing all albums by ${artist.name || 'artist'}…`, 'info');
        const response = await fetch(resolveAppUrl('api/download/artist'), {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                artist_id: String(artist.id),
                location: place.location,
                format: format,
                quality: quality,
                provider: getMetadataProvider(),
                max_retries: getDownloadMaxRetries(),
                ...navidromeLibraryField(place),
            })
        });

        if (!response.ok) {
            const err = await response.json().catch(() => ({}));
            const msg = errorDetail(err, 'Failed to start artist download');
            if (response.status === 400) {
                showToast(msg, 'info', 6000);
                if (btn) btn.textContent = 'Nothing to download';
                return;
            }
            throw new Error(msg);
        }

        const result = await response.json();
        showDownloadStatus();
        (result.albums || []).forEach((alb) => {
            addAlbumStatusItem(alb);
            pollAlbumStatus(alb);
        });
        showToast(result.message || `Queued ${result.total_queued} track(s)`,
            result.status === 'already_running' ? 'info' : 'success', 6000);
        if (btn) btn.textContent = result.status === 'already_running' ? 'Downloading…' : 'Queued';
    } catch (err) {
        showError(`Artist download failed: ${err.message}`);
        if (btn) btn.disabled = false;
    }
}

// ============ ALBUM-LEVEL QUEUE ITEMS ============

const albumPollActive = new Set();

function albumStatusElementId(albumId) {
    return `status-album-${albumId}`;
}

function addAlbumStatusItem(album) {
    const itemId = albumStatusElementId(album.album_id);
    document.getElementById(itemId)?.remove();

    const item = document.createElement('div');
    item.id = itemId;
    item.className = 'status-item status-processing';
    item.innerHTML = `
        <div class="status-item-header">
            <img src="${artUrl(album.album_art)}" alt="${escapeHtml(album.name || '')}" class="status-art" />
            <div class="status-item-info">
                <h3>${escapeHtml(album.name || 'Album')}</h3>
                <p class="status-artist">${escapeHtml(album.artist || '')}</p>
            </div>
            <div class="status-badge status-badge-processing">Processing</div>
        </div>
        <p class="status-message">0/${album.total_tracks || 0} tracks</p>
        <div class="progress-bar-container">
            <div class="progress-bar" style="width: 0%"></div>
        </div>
    `;
    statusContent.appendChild(item);
    updateQueueCount();
}

function updateAlbumStatusItem(albumId, status, message, progress) {
    const item = document.getElementById(albumStatusElementId(albumId));
    if (!item) return;
    item.className = `status-item status-${status}`;
    const msg = item.querySelector('.status-message');
    if (msg) msg.textContent = message;
    const badge = item.querySelector('.status-badge');
    if (badge) {
        badge.className = `status-badge status-badge-${status}`;
        badge.textContent = getStatusLabel(status);
    }
    const bar = item.querySelector('.progress-bar');
    if (bar) bar.style.width = `${progress}%`;
}

function removeAlbumStatusItem(albumId) {
    const item = document.getElementById(albumStatusElementId(albumId));
    if (item) {
        item.remove();
        if (statusContent.children.length === 0) hideDownloadStatus();
    }
}

function pollAlbumStatus(album) {
    const albumId = String(album.album_id);
    if (albumPollActive.has(albumId)) return;
    albumPollActive.add(albumId);

    const POLL_MS = 2000;
    const MAX_CONSECUTIVE_FAILURES = 5;
    let failures = 0;

    const finishError = (msg) => {
        albumPollActive.delete(albumId);
        updateAlbumStatusItem(albumId, 'error', msg, 0);
        showToast(`${album.name || 'Album'}: ${msg}`, 'error', 6000);
        updateQueueCount();
    };

    const tick = async () => {
        try {
            const response = await fetch(resolveAppUrl(`api/download/album/status/${encodeURIComponent(albumId)}`));
            if (!response.ok) {
                if (response.status === 404 || ++failures >= MAX_CONSECUTIVE_FAILURES) {
                    finishError('Failed to check album status');
                } else {
                    setTimeout(tick, POLL_MS * failures);
                }
                return;
            }
            failures = 0;
            const s = await response.json();
            const total = s.total_tracks || album.total_tracks || 0;
            const completed = s.completed_tracks || 0;
            const failed = s.failed_tracks || 0;
            const pct = total ? Math.round(((completed + failed) / total) * 100) : 0;
            const msg = failed ? `${completed}/${total} tracks • ${failed} failed` : `${completed}/${total} tracks`;
            const name = s.album_name || album.name;

            if (s.status === 'completed') {
                albumPollActive.delete(albumId);
                if (failed === total && total > 0) {
                    updateAlbumStatusItem(albumId, 'error', `All ${total} tracks failed`, 100);
                    showToast(`Failed: ${name}`, 'error', 6000);
                } else {
                    const moved = s.fallbacks || [];
                    const movedNote = moved.length ? ` • ${moved.length} from another source` : '';
                    updateAlbumStatusItem(albumId, 'completed', (failed ? `${msg} — done` : 'Completed') + movedNote, 100);
                    showToast(failed ? `${name}: ${completed}/${total} downloaded, ${failed} failed` : `Downloaded: ${name}`,
                        failed ? 'error' : 'success', 6000);
                    if (moved.length) {
                        // Which songs weren't found on the chosen source, and where they came from
                        showToast(moved.slice(0, 3).map(fallbackText).join('\n')
                            + (moved.length > 3 ? `\n…and ${moved.length - 3} more` : ''), 'info', 10000);
                    }
                    // Leave failures and fallbacks on screen so they can be read
                    if (!failed && !moved.length) setTimeout(() => removeAlbumStatusItem(albumId), 6000);
                }
                refreshAlbumLibraryStatus(albumId);
                updateQueueCount();
                return;
            }

            updateAlbumStatusItem(albumId, 'processing', msg, pct);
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
