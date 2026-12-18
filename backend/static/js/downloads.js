// Single-track downloads, YouTube match picker, download queue and status polling.

// Track download status tracking
const activeDownloads = new Map();

/** Last track + optional YouTube video id for the Retry button after a failed job */
const pendingRetryByTrackId = new Map();

/** Whether a download in the current Source setting starts with YouTube (then the
 * match is checked here first, and an uncertain one opens the source picker). */
function youtubeComesFirst() {
    return getDownloadSource() === 'youtube';
}

/**
 * Download a song. selectedVideoId: a YouTube video picked by the user.
 * pick: a Soulseek file ({source: 'soulseek', username, filename, size}) or SoundCloud
 * track ({source: 'soundcloud', url, title, uploader}) chosen in the source picker.
 */
async function downloadTrack(track, selectedVideoId = null, pick = null) {
    const trackId = track.id;
    // Tracks from a pasted link carry their own catalog, which may differ from the setting
    const provider = track.provider || getMetadataProvider();

    const place = getDownloadLocationPlace();

    if (!selectedVideoId && !pick && youtubeComesFirst()) {
        try {
            updateDownloadButton(trackId, true);
            const candidatesResponse = await fetch(
                resolveAppUrl(`api/youtube/candidates/${encodeURIComponent(trackId)}?provider=${encodeURIComponent(provider)}`),
            );
            if (candidatesResponse.ok) {
                const data = await candidatesResponse.json();
                if (data.needs_confirmation && data.candidates && data.candidates.length > 0) {
                    // Not sure which video is the song: let the user choose, from any source
                    updateDownloadButton(trackId, false);
                    openSourcePicker(track, { uncertain: true, youtube: data.candidates });
                    return;
                }
                if (data.candidates && data.candidates.length > 0) {
                    selectedVideoId = data.candidates[0].video_id;
                }
            } else {
                let errorMsg = 'Failed to search YouTube';
                try {
                    errorMsg = errorDetail(await candidatesResponse.json(), errorMsg);
                } catch (e) {
                    // keep the default message
                }
                showError(`Cannot search YouTube: ${errorMsg}. This may be due to YouTube blocking requests (403). Please configure YouTube cookies (see documentation) or try again later.`);
                updateDownloadButton(trackId, false);
                return;
            }
        } catch (err) {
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
        pendingRetryByTrackId.set(trackId, { track, videoId: selectedVideoId || null, pick });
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
                ...(pick && pick.source === 'soulseek'
                    ? { soulseek_file: { username: pick.username, filename: pick.filename, size: pick.size } } : {}),
                ...(pick && pick.source === 'soundcloud'
                    ? { soundcloud_track: { url: pick.url, title: pick.title, uploader: pick.uploader } } : {}),
                ...navidromeLibraryField(place),
            }),
        });
        
        if (!response.ok) {
            pendingRetryByTrackId.delete(trackId);
            const error = await response.json().catch(() => ({}));
            const e = new Error(errorDetail(error, 'Download failed'));
            // 409 is also "already downloading"; only the library case marks the track
            e.alreadyInLibrary = response.status === 409 && /in your library/i.test(e.message);
            throw e;
        }
        
        // Poll for status updates
        pollDownloadStatus(trackId, track);
        
    } catch (err) {
        pendingRetryByTrackId.delete(trackId);
        updateDownloadButton(trackId, false);
        activeDownloads.delete(trackId);
        removeStatusItem(trackId);  // never started, so it must not sit in the queue as "queued"
        if (err.alreadyInLibrary) {
            updateTrackToDownloaded(trackId);
            showToast(err.message, 'info');
        } else {
            showError(err.message || String(err));
        }
    }
}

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
    // FLAC upgrades are retried from Settings → Upgrade to FLAC, not as a song download
    if (String(trackId).startsWith('upgrade:')) return;
    // A file added by hand has no catalog track to download again; add it again instead
    if (String(trackId).startsWith('upload-')) return;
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
            downloadTrack(d.track, d.videoId, d.pick);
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
        showToast(`${track.name || 'Track'}: ${msg}`, 'error', 6000);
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
                    // ...and a song that came from another source than the chosen one
                    const moved = status.fallback;
                    if (moved) showToast(fallbackText(moved), 'info', 8000);
                    if (!status.download_url) {
                        // Keep the album's "x/y in library" marks in step
                        if (track.album_id) refreshAlbumLibraryStatus(track.album_id);
                        if (currentAlbum && currentAlbum.type === 'album' && String(currentAlbum.id) === String(track.album_id)) {
                            refreshAlbumModalLibrary(currentAlbum);
                        }
                    }
                    showToast(status.stage === 'skipped' ? `Already in library: ${track.name || 'track'}`
                        : String(trackId).startsWith('upgrade:') ? `Upgraded to FLAC: ${track.name || 'file'}`
                            : `Downloaded: ${track.name || 'track'}`, 'success');
                    if (status.download_url) {
                        const ok = await fetchLocalTrackFileOnce(trackId, status.download_url, status.file_path);
                        if (ok) {
                            updateStatusItem(trackId, 'completed',
                                uncertain ? status.message : 'Download started - check your Downloads folder'
                                    + (moved ? ` (from ${SOURCE_LABELS[moved.used]}, not on ${SOURCE_LABELS[moved.wanted]})` : ''), 100);
                        } else {
                            updateStatusItem(trackId, 'error', 'Could not fetch the file from the server');
                            attachRetryButton(trackId, track);
                        }
                    } else {
                        updateTrackToDownloaded(trackId);
                    }

                    setTimeout(() => {
                        if (!uncertain && !moved) removeStatusItem(trackId);
                        activeDownloads.delete(trackId);
                        finishPoll();
                    }, 5000);
                } else {
                    attachRetryButton(trackId, track);
                    activeDownloads.delete(trackId);
                    finishPoll();
                    showToast(`Failed: ${track.name || 'track'} — ${status.message || 'error'}`, 'error', 6000);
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

// Download buttons for a track (search results and the album window)
function updateDownloadButton(trackId, downloading) {
    const id = CSS.escape(String(trackId));
    document.querySelectorAll(`[data-download-track="${id}"], [data-pick-source="${id}"]`).forEach((button) => {
        button.disabled = downloading;
        button.setAttribute('aria-busy', downloading ? 'true' : 'false');
    });
}

function updateTrackToDownloaded(trackId) {
    const id = CSS.escape(String(trackId));
    const card = document.querySelector(`.track-card[data-track-id="${id}"]`);
    if (card) {
        card.classList.add('is-owned');
        const art = card.querySelector('.media-art');
        if (art && !art.querySelector('.art-check')) {
            art.insertAdjacentHTML('beforeend', `<span class="art-check">${ICON_CHECK}</span>`);
        }
        const actions = card.querySelector('.track-actions');
        if (actions) actions.innerHTML = IN_LIBRARY_MARK;
    }
    const row = document.querySelector(`.album-track[data-track-id="${id}"]`);
    if (row) {
        row.classList.add('is-owned');
        const actions = row.querySelector('.album-track-actions');
        if (actions) actions.innerHTML = `<span class="in-library-mark" title="In library">${ICON_CHECK}</span>`;
    }
}

// Files downloaded by hand, added with POST /api/upload (limits match uploads.py)
const UPLOAD_ACCEPT = '.mp3,.m4a,.aac,.flac,.wav,.aiff,.ogg,.opus';
const UPLOAD_MAX_BYTES = 500 * 1024 * 1024;
let uploadCounter = 0;

/**
 * Pick a file from this computer and add it to the library. meta (optional) fills in
 * the tags: name, artist, album, genre, cover_url, source ('droploud' | 'upload'), source_url.
 */
function uploadTrackFile(meta = {}) {
    const input = document.createElement('input');
    input.type = 'file';
    input.accept = UPLOAD_ACCEPT;
    input.addEventListener('change', () => {
        const file = input.files && input.files[0];
        if (file) startUpload(file, meta);
    });
    input.click();
}

function startUpload(file, meta) {
    if (file.size > UPLOAD_MAX_BYTES) {
        showError(`${file.name} is larger than 500 MB`);
        return;
    }
    const tempId = `upload-pending-${++uploadCounter}`;
    // What the queue shows for this file: the details given, else the file name
    const shown = {
        name: meta.name || file.name,
        artist: meta.artist || '',
        album: meta.source === 'droploud' ? 'Droploud' : (meta.album || ''),
        album_art: meta.cover_url || null,
    };

    showDownloadStatus();
    addStatusItem(tempId, shown, 'processing', `Uploading ${file.name}...`, 0);

    const place = getDownloadLocationPlace();
    const form = new FormData();
    form.append('file', file, file.name);
    form.append('meta', JSON.stringify(meta));
    form.append('location', place.location);
    const library = navidromeLibraryField(place).navidrome_library;
    if (library) form.append('navidrome_library', library);

    const xhr = new XMLHttpRequest();  // fetch cannot report upload progress
    xhr.open('POST', resolveAppUrl('api/upload'));
    xhr.upload.addEventListener('progress', (e) => {
        if (e.lengthComputable) {
            updateStatusItem(tempId, 'processing', `Uploading ${file.name}...`, Math.round((e.loaded / e.total) * 90));
        }
    });
    xhr.addEventListener('load', () => {
        let body = {};
        try {
            body = JSON.parse(xhr.responseText || '{}');
        } catch (err) {
            // not JSON: the server's error page is not useful to show
        }
        removeStatusItem(tempId);
        if (xhr.status >= 200 && xhr.status < 300 && body.job_id) {
            // From here on the server job is tracked like any other download
            activeDownloads.set(body.job_id, { status: 'processing', progress: 50, track: shown });
            addStatusItem(body.job_id, shown, 'processing', 'File received, tagging next...', 50);
            showDownloadStatus();
            pollDownloadStatus(body.job_id, shown);
        } else {
            showError(errorDetail(body, `Could not add ${file.name}`));
            updateQueueCount();
        }
    });
    xhr.addEventListener('error', () => {
        removeStatusItem(tempId);
        showError(`Could not add ${file.name}: the connection to the server failed`);
    });
    xhr.send(form);
}

// The queue can be folded into a round button in the corner
const QUEUE_MINIMIZED_STORAGE = 'musikat_queue_minimized';

let queueMinimized = loadSetting(QUEUE_MINIMIZED_STORAGE) === '1';

function showDownloadStatus() {
    const fab = document.getElementById('queueFab');
    downloadStatus.classList.toggle('hidden', queueMinimized);
    fab?.classList.toggle('hidden', !queueMinimized);
    updateQueueCount();
}

function hideDownloadStatus() {
    downloadStatus.classList.add('hidden');
    document.getElementById('queueFab')?.classList.add('hidden');
}

function setQueueMinimized(minimized) {
    queueMinimized = minimized;
    saveSetting(QUEUE_MINIMIZED_STORAGE, minimized ? '1' : '0');
    showDownloadStatus();
}

function clearFinishedQueueItems() {
    statusContent.querySelectorAll('.status-completed, .status-error').forEach((item) => {
        const id = item.id.replace(/^status-/, '');
        pendingRetryByTrackId.delete(id);
        activeDownloads.delete(id);
        item.remove();
    });
    if (statusContent.children.length === 0) hideDownloadStatus();
    updateQueueCount();
}

function updateQueueCount() {
    const activeTracks = Array.from(activeDownloads.values()).filter(s => s.status !== 'completed' && s.status !== 'error').length;
    const activeCount = activeTracks + albumPollActive.size;
    const queueCount = document.getElementById('queueCount');
    if (queueCount) {
        queueCount.textContent = activeCount > 0 ? `(${activeCount} active)` : '';
    }

    // Round button badge: active count, or the number of failures once nothing is running
    const badge = document.getElementById('queueFabBadge');
    if (badge) {
        const errorCount = statusContent.querySelectorAll('.status-error').length;
        badge.classList.toggle('hidden', activeCount === 0 && errorCount === 0);
        badge.textContent = String(activeCount || errorCount);
        badge.classList.toggle('queue-fab-badge--error', errorCount > 0 && activeCount === 0);
    }
}
