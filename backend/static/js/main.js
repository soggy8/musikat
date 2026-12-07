// Wires up event listeners once every other file has loaded. Must be the last script.

initializeFormatOptions();

// A cover that fails to load (removed from the CDN, blocked) shows the placeholder
// instead of a broken image. Capture phase: image errors don't bubble.
document.addEventListener('error', (e) => {
    const img = e.target;
    if (img instanceof HTMLImageElement && img.src !== PLACEHOLDER_ART) img.src = PLACEHOLDER_ART;
}, true);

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

// Modal event listeners
document.getElementById('modalClose')?.addEventListener('click', hideCandidateModal);

document.getElementById('cancelSelection')?.addEventListener('click', hideCandidateModal);

document.getElementById('candidateModal')?.addEventListener('click', (e) => {
    if (e.target.id === 'candidateModal') hideCandidateModal();
});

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
