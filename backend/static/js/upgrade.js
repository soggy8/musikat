// ============ UPGRADE TO FLAC ============

const UPGRADE_PAGE = 100;
let upgradeFiles = [];
let upgradeTotal = 0;
let upgradeQuery = '';
let upgradeSearchTimer = null;
let upgradeRequest = 0;

function upgradeLibraryParam() {
    const place = getDownloadLocationPlace();
    return place.location === 'navidrome' && place.navidromeLibrary
        ? `&navidrome_library=${encodeURIComponent(place.navidromeLibrary)}` : '';
}

function formatSize(bytes) {
    return bytes ? `${(bytes / 1048576).toFixed(1)} MB` : '';
}

async function loadUpgradeFiles(append = false) {
    const request = ++upgradeRequest;
    const offset = append ? upgradeFiles.length : 0;
    const url = `api/upgrade/files?limit=${UPGRADE_PAGE}&offset=${offset}&q=${encodeURIComponent(upgradeQuery)}${upgradeLibraryParam()}`;
    try {
        const response = await fetch(resolveAppUrl(url));
        const data = await response.json().catch(() => ({}));
        if (request !== upgradeRequest) return; // a newer filter is loading
        if (!response.ok) throw new Error(errorDetail(data, 'Could not list the files'));
        upgradeFiles = append ? upgradeFiles.concat(data.files) : data.files;
        upgradeTotal = data.total;
        renderUpgradeFiles();
    } catch (e) {
        document.getElementById('upgradeCount').textContent = e.message;
    }
}

function renderUpgradeFiles() {
    const list = document.getElementById('upgradeList');
    document.getElementById('upgradeCount').textContent = upgradeTotal
        ? `${upgradeTotal} lossy file${upgradeTotal === 1 ? '' : 's'}${upgradeQuery ? ' match' : ' in this library'}`
        : (upgradeQuery ? 'No lossy files match.' : 'No lossy files in this library. Everything is FLAC already, or the library index is still being built.');
    list.innerHTML = upgradeFiles.map((f, i) => {
        const busy = f.job_status === 'queued' || f.job_status === 'processing';
        const note = busy ? ' · upgrading…' : f.job_status === 'error' ? ' · last try failed' : '';
        return `<li class="import-item">
            <input type="checkbox" id="upg-${i}" value="${escapeHtml(f.path)}" ${busy ? 'disabled' : ''}>
            <label for="upg-${i}" class="import-item-label">
                <span class="import-item-text">
                    <span class="import-item-title">${escapeHtml(f.title || f.path.split('/').pop())}</span>
                    <span class="import-item-sub">${escapeHtml(f.artist || '')}${f.album ? ` · ${escapeHtml(f.album)}` : ''} · ${escapeHtml(f.ext.toUpperCase())} ${formatSize(f.size)}${note}</span>
                </span>
            </label></li>`;
    }).join('');
    document.getElementById('upgradeMoreBtn').classList.toggle('hidden', upgradeFiles.length >= upgradeTotal);
    document.getElementById('upgradeSelectAll').checked = false;
    updateUpgradeButton();
}

function selectedUpgradePaths() {
    return [...document.querySelectorAll('#upgradeList input:checked:not(:disabled)')].map((b) => b.value);
}

function updateUpgradeButton() {
    const n = selectedUpgradePaths().length;
    const btn = document.getElementById('upgradeStartBtn');
    btn.disabled = n === 0;
    btn.textContent = n ? `Upgrade ${n} file${n === 1 ? '' : 's'}` : 'Upgrade';
}

function openUpgradeModal() {
    document.getElementById('upgradeModal').classList.remove('hidden');
    upgradeQuery = document.getElementById('upgradeSearch').value.trim();
    loadUpgradeFiles();
}

function closeUpgradeModal() {
    document.getElementById('upgradeModal').classList.add('hidden');
}

async function startUpgrade() {
    const paths = selectedUpgradePaths();
    if (!paths.length) return;
    const btn = document.getElementById('upgradeStartBtn');
    btn.disabled = true;
    const place = getDownloadLocationPlace();
    try {
        const response = await fetch(resolveAppUrl('api/upgrade'), {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ paths, ...(place.location === 'navidrome' ? navidromeLibraryField(place) : {}) }),
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(errorDetail(data, 'Could not start'));
        showToast(data.message, 'info', 5000);
        showDownloadStatus();
        const byPath = new Map(upgradeFiles.map((f) => [f.path, f]));
        data.queued.forEach((q) => {
            const f = byPath.get(q.path) || {};
            const track = { id: q.job_id, name: f.title || q.name, artist: `${f.artist || ''} → FLAC`, album: f.album || '' };
            activeDownloads.set(q.job_id, { status: 'queued', progress: 0, track });
            addStatusItem(q.job_id, track, 'queued', 'Waiting to look for a FLAC…', 0);
            pollDownloadStatus(q.job_id, track);
        });
        loadUpgradeFiles();
    } catch (e) {
        showToast(e.message, 'error', 6000);
        btn.disabled = false;
    }
}

(function initUpgrade() {
    const open = document.getElementById('openUpgradeBtn');
    if (!open) return;
    open.addEventListener('click', openUpgradeModal);
    document.getElementById('upgradeModalClose').addEventListener('click', closeUpgradeModal);
    document.getElementById('upgradeCloseBtn').addEventListener('click', closeUpgradeModal);
    document.getElementById('upgradeModal').addEventListener('click', (e) => {
        if (e.target.id === 'upgradeModal') closeUpgradeModal();
    });
    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape' && !document.getElementById('upgradeModal').classList.contains('hidden')) closeUpgradeModal();
    });
    document.getElementById('upgradeSearch').addEventListener('input', (e) => {
        clearTimeout(upgradeSearchTimer);
        upgradeSearchTimer = setTimeout(() => {
            upgradeQuery = e.target.value.trim();
            loadUpgradeFiles();
        }, 300);
    });
    document.getElementById('upgradeSelectAll').addEventListener('change', (e) => {
        document.querySelectorAll('#upgradeList input:not(:disabled)').forEach((b) => { b.checked = e.target.checked; });
        updateUpgradeButton();
    });
    document.getElementById('upgradeList').addEventListener('change', updateUpgradeButton);
    document.getElementById('upgradeMoreBtn').addEventListener('click', () => loadUpgradeFiles(true));
    document.getElementById('upgradeStartBtn').addEventListener('click', startUpgrade);
})();
