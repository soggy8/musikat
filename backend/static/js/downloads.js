// Single-track downloads, YouTube match picker, download queue and status polling.

// Track download status tracking
const activeDownloads = new Map();

/** Last track + optional YouTube video id for the Retry button after a failed job */
const pendingRetryByTrackId = new Map();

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
                source: getDownloadSource(),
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
    document.querySelectorAll(`[data-download-track="${CSS.escape(String(trackId))}"]`).forEach((button) => {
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
