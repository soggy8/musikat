// Wires up event listeners once every other file has loaded. Must be the last script.

initializeFormatOptions();

// A cover that fails to load (removed from the CDN, blocked) shows the placeholder
// instead of a broken image. Capture phase: image errors don't bubble.
document.addEventListener('error', (e) => {
    const img = e.target;
    if (img instanceof HTMLImageElement && img.src !== PLACEHOLDER_ART) img.src = PLACEHOLDER_ART;
}, true);

setupMainTabs();

// Search box: live search while typing, arrow keys move through the results
searchBtn.addEventListener('click', () => {
    resetKbdNav();
    handleSearch();
});

searchInput.addEventListener('input', scheduleLiveSearch);

searchInput.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown') {
        e.preventDefault();
        moveKbdSelection(1);
    } else if (e.key === 'ArrowUp') {
        e.preventDefault();
        moveKbdSelection(-1);
    } else if (e.key === 'Enter') {
        e.preventDefault();
        if (!activateKbdSelection()) handleSearch();
    } else if (e.key === 'Escape') {
        resetKbdNav();
    }
});

searchInput.addEventListener('focus', renderRecentSearches);

searchInput.addEventListener('blur', () => {
    // Delay so a click on a recent search still lands before the row hides
    setTimeout(() => document.getElementById('recentSearches')?.classList.add('hidden'), 150);
});

document.getElementById('recentSearches')?.addEventListener('click', (e) => {
    const chip = e.target.closest('[data-recent]');
    if (chip) {
        searchInput.value = chip.getAttribute('data-recent');
        document.getElementById('recentSearches').classList.add('hidden');
        handleSearch();
    } else if (e.target.closest('.recent-clear')) {
        clearRecentSearches();
    }
});

document.getElementById('searchTypeToggle')?.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-search-type]');
    if (btn) setSearchType(btn.getAttribute('data-search-type'));
});

// Result lists (cards are re-rendered, so listen on the lists)
tracksList.addEventListener('click', (e) => {
    const pick = e.target.closest('[data-pick-source]');
    if (pick) {
        const track = lastSearchTracks.find((t) => String(t.id) === pick.getAttribute('data-pick-source'));
        if (track && !pick.disabled) openSourcePicker(track);
        return;
    }
    const btn = e.target.closest('[data-download-track]');
    if (!btn || btn.disabled) return;
    const id = btn.getAttribute('data-download-track');
    const track = lastSearchTracks.find((t) => String(t.id) === id);
    if (track) downloadTrack(track);
});

albumsList.addEventListener('click', (e) => {
    const dl = e.target.closest('[data-download-album]');
    if (dl) {
        e.stopPropagation();
        if (!dl.disabled) {
            const id = dl.getAttribute('data-download-album');
            const album = lastSearchAlbums.find((a) => String(a.id) === id) || { id };
            startAlbumDownload({ ...album, type: 'album' });
        }
        return;
    }
    const card = e.target.closest('[data-album-id]');
    if (card) showAlbumDetails(card.getAttribute('data-album-id'));
});

artistsList?.addEventListener('click', (e) => {
    const card = e.target.closest('[data-artist-id]');
    if (card) showArtistAlbums(card.getAttribute('data-artist-id'));
});

// Enter/Space on a focused album or artist card opens it
for (const list of [albumsList, artistsList]) {
    list?.addEventListener('keydown', (e) => {
        if ((e.key !== 'Enter' && e.key !== ' ') || e.target.closest('button')) return;
        const card = e.target.closest('[data-album-id], [data-artist-id]');
        if (!card) return;
        e.preventDefault();
        if (card.dataset.albumId) showAlbumDetails(card.dataset.albumId);
        else showArtistAlbums(card.dataset.artistId);
    });
}

document.getElementById('albumTracksList')?.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-download-track], [data-pick-source]');
    if (!btn || btn.disabled || !currentAlbum) return;
    const id = btn.getAttribute('data-download-track') || btn.getAttribute('data-pick-source');
    const track = (currentAlbum.tracks || []).find((t) => String(t.id) === id);
    if (!track) return;
    track.provider = currentAlbum.provider;
    if (currentAlbum.type === 'album' && !track.album_id) track.album_id = currentAlbum.id;
    if (btn.hasAttribute('data-pick-source')) openSourcePicker(track);
    else downloadTrack(track);
});

// Download queue: fold into a round button, clear finished items
document.getElementById('queueFab')?.addEventListener('click', () => setQueueMinimized(false));

document.getElementById('queueMinimize')?.addEventListener('click', () => setQueueMinimized(true));

document.getElementById('queueClearDone')?.addEventListener('click', clearFinishedQueueItems);
document.getElementById('queueAddFile')?.addEventListener('click', () => uploadTrackFile({}));

document.getElementById('rescanLibraryBtn')?.addEventListener('click', rescanLibrary);

initSourcePicker();

// Album modal event listeners
document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    if (!document.getElementById('sourceModal').classList.contains('hidden')) {
        hideSourcePicker();
        return;  // an album open underneath stays open
    }
    if (!document.getElementById('albumModal').classList.contains('hidden')) hideAlbumModal();
});

document.getElementById('albumModalClose')?.addEventListener('click', hideAlbumModal);

document.getElementById('closeAlbumModal')?.addEventListener('click', hideAlbumModal);

document.getElementById('downloadAlbumBtn')?.addEventListener('click', downloadAlbum);

document.getElementById('albumModal')?.addEventListener('click', (e) => {
    if (e.target.id === 'albumModal') hideAlbumModal();
});

// Opened from the phone's share menu (installed app on Android): /?url=…&text=…&title=…
(function openSharedItem() {
    const params = new URLSearchParams(window.location.search);
    if (!['url', 'text', 'title'].some((k) => params.has(k))) return;
    const query = sharedSearchQuery(params.get('url'), params.get('text'), params.get('title'));
    history.replaceState(null, '', window.location.pathname);
    if (!query) return;
    searchInput.value = query;
    handleSearch();
})();
