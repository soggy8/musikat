// ============ FOLLOWED ARTISTS AND SYNCED PLAYLISTS ============

const SUBSCRIPTION_LABELS = {
    artist: 'Artist · new releases',
    playlist: 'Playlist · new songs',
    listenbrainz_playlist: 'ListenBrainz playlist',
    listenbrainz_series: 'ListenBrainz',
    listenbrainz_loved: 'ListenBrainz loved songs',
    lastfm_loved: 'Last.fm loved songs',
};

// What the Following tab's form can add (artists come from artist pages)
const SYNC_KINDS = {
    'listenbrainz_series|Weekly Jams': { label: 'ListenBrainz user name', hint: 'A new playlist of songs you like, every Monday.' },
    'listenbrainz_series|Weekly Exploration': { label: 'ListenBrainz user name', hint: 'New-to-you songs picked by ListenBrainz, every Monday.' },
    'listenbrainz_series|Daily Jams': { label: 'ListenBrainz user name', hint: 'A fresh mix every day.' },
    listenbrainz_loved: { label: 'ListenBrainz user name', hint: 'Songs you mark as loved.' },
    listenbrainz_playlist: { label: 'Playlist link', hint: 'A public ListenBrainz playlist.' },
    lastfm_loved: { label: 'Last.fm user name', hint: 'Songs you mark as loved (needs LASTFM_API_KEY on the server).' },
    playlist: { label: 'Deezer or Spotify playlist link', hint: 'Songs added to the playlist are downloaded.' },
};

let subscriptionsCache = [];
let subscriptionsPoll = null;
let followingPanelReady = false;

async function loadSubscriptions() {
    try {
        const response = await fetch(resolveAppUrl('api/subscriptions'));
        if (!response.ok) return subscriptionsCache;
        const data = await response.json();
        subscriptionsCache = data.subscriptions || [];
        const hours = data.check_hours;
        const lead = document.getElementById('followingCheckInfo');
        if (lead) {
            lead.textContent = hours > 0
                ? `Checked every ${hours} hour${hours === 1 ? '' : 's'}. New music goes into your Navidrome library.`
                : 'Automatic checks are off (SUBSCRIPTION_CHECK_HOURS=0); use Check now.';
        }
    } catch {
        // keep the last list
    }
    renderSubscriptions();
    refreshFollowButtons();
    // Keep refreshing while a check runs
    clearTimeout(subscriptionsPoll);
    if (subscriptionsCache.some((s) => s.status === 'checking')) {
        subscriptionsPoll = setTimeout(loadSubscriptions, 2000);
    }
    return subscriptionsCache;
}

function findSubscription(kind, provider, ref) {
    return subscriptionsCache.find((s) => s.kind === kind && s.provider === provider && s.ref === String(ref));
}

function timeAgo(ms) {
    if (!ms) return 'not checked yet';
    const min = Math.round((Date.now() - ms) / 60000);
    if (min < 1) return 'checked just now';
    if (min < 60) return `checked ${min} min ago`;
    const h = Math.round(min / 60);
    if (h < 48) return `checked ${h} h ago`;
    return `checked ${Math.round(h / 24)} days ago`;
}

function renderSubscriptions() {
    const list = document.getElementById('followingList');
    if (!list) return;
    if (!subscriptionsCache.length) {
        list.innerHTML = '<li class="following-empty">Nothing yet. Follow an artist from their page, keep a playlist in sync from its window, or add a list below.</li>';
        return;
    }
    list.innerHTML = subscriptionsCache.map((s) => {
        const label = s.kind === 'listenbrainz_series' ? `ListenBrainz ${s.ref.split('|')[1] || ''}` : SUBSCRIPTION_LABELS[s.kind] || s.kind;
        const checking = s.status === 'checking';
        const art = s.art ? `<img src="${escapeHtml(s.art)}" alt="" loading="lazy" class="${s.kind === 'artist' ? 'is-round' : ''}">` : '<span class="import-item-art"></span>';
        const failed = (s.last_result || '').startsWith('Check failed');
        return `<li class="following-item" data-sub-id="${escapeHtml(s.id)}">
            ${art}
            <div class="import-item-text">
                <span class="import-item-title">${escapeHtml(s.name)}</span>
                <span class="import-item-sub">${escapeHtml(label)} · ${checking ? 'checking…' : escapeHtml(timeAgo(s.last_checked_ms))}</span>
                ${s.last_result && !checking ? `<span class="following-result${failed ? ' is-error' : ''}">${escapeHtml(s.last_result)}</span>` : ''}
            </div>
            <div class="following-actions">
                <button type="button" class="btn btn-secondary btn-small" data-sub-check ${checking ? 'disabled' : ''}>Check now</button>
                <button type="button" class="btn btn-secondary btn-small" data-sub-remove aria-label="Stop following ${escapeHtml(s.name)}">Remove</button>
            </div>
        </li>`;
    }).join('');
}

function subscriptionOptions() {
    const place = getDownloadLocationPlace();
    const formatSelect = document.getElementById('audioFormat');
    const qualitySelect = document.getElementById('audioQuality');
    return {
        // Follows always download into Navidrome; the chosen library, or the first one
        navidrome_library: place.location === 'navidrome' ? place.navidromeLibrary : null,
        format: (formatSelect && formatSelect.value) || defaultFormat,
        quality: (qualitySelect && qualitySelect.value) || defaultQuality,
        max_retries: getDownloadMaxRetries(),
        source: getDownloadSource(),
        playlist_file: makePlaylists(),
    };
}

async function createSubscription(kind, ref, provider) {
    const response = await fetch(resolveAppUrl('api/subscriptions'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ kind, ref, provider, ...subscriptionOptions() }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(errorDetail(data, 'Could not follow this'));
    await loadSubscriptions();
    return data;
}

async function removeSubscription(id) {
    const response = await fetch(resolveAppUrl(`api/subscriptions/${encodeURIComponent(id)}`), { method: 'DELETE' });
    if (!response.ok && response.status !== 404) throw new Error('Could not remove it');
    await loadSubscriptions();
}

// Follow / Following toggle used on artist pages and in the playlist window
async function toggleFollow(kind, ref, provider, name) {
    const existing = findSubscription(kind, provider, ref);
    try {
        if (existing) {
            await removeSubscription(existing.id);
            showToast(kind === 'artist' ? `Stopped following ${name}` : `Stopped syncing ${name}`, 'info');
            return;
        }
        const data = await createSubscription(kind, ref, provider);
        if (data.already) return;
        showToast(kind === 'artist'
            ? `Following ${name}: new releases will be downloaded into Navidrome`
            : `Syncing ${name}: downloading it now, then new songs as they're added`, 'success', 6000);
        if (kind !== 'artist') showDownloadStatus();
    } catch (e) {
        showToast(e.message, 'error', 6000);
    } finally {
        refreshFollowButtons();
    }
}

function refreshFollowButtons() {
    document.querySelectorAll('[data-follow-kind]').forEach((btn) => {
        const kind = btn.dataset.followKind;
        const on = !!findSubscription(kind, btn.dataset.followProvider, btn.dataset.followRef);
        btn.classList.toggle('is-following', on);
        btn.setAttribute('aria-pressed', on ? 'true' : 'false');
        btn.textContent = kind === 'artist' ? (on ? 'Following' : 'Follow') : (on ? 'Syncing' : 'Keep in sync');
        btn.title = on
            ? 'Click to stop'
            : kind === 'artist'
                ? 'Download new releases by this artist into Navidrome automatically'
                : 'Download this playlist into Navidrome, then the songs added to it';
    });
}

function followButtonHtml(kind, ref, provider, name) {
    return `<button type="button" class="btn btn-secondary follow-btn" data-follow-kind="${escapeHtml(kind)}"
        data-follow-ref="${escapeHtml(String(ref))}" data-follow-provider="${escapeHtml(provider)}"
        data-follow-name="${escapeHtml(name || '')}" aria-pressed="false">Follow</button>`;
}

// ============ FAILED DOWNLOADS, TRIED AGAIN LATER ============

let wantedPoll = null;

function whenNext(item) {
    if (item.running) return 'downloading now…';
    if (!item.next_try_ms) return `gave up after ${item.attempts} tries`;
    const min = Math.max(1, Math.round((item.next_try_ms - Date.now()) / 60000));
    return `next try in ${min < 90 ? `${min} min` : `${Math.round(min / 60)} h`} (failed ${item.attempts}×)`;
}

async function loadWanted() {
    let data;
    try {
        const response = await fetch(resolveAppUrl('api/wanted'));
        if (!response.ok) return;
        data = await response.json();
    } catch {
        return;
    }
    const items = data.items || [];
    const section = document.getElementById('wantedSection');
    section.classList.toggle('hidden', !items.length);
    document.getElementById('wantedInfo').textContent = data.retry_times > 0
        ? `Songs that failed to download into your library are tried again on their own: after ${data.retry_hours} h, then less often, ${data.retry_times} times.`
        : 'Failed downloads are not tried again on their own (RETRY_FAILED_TIMES=0).';
    document.getElementById('wantedList').innerHTML = items.map((w) => `
        <li class="following-item" data-wanted-id="${escapeHtml(w.track_id)}" data-wanted-provider="${escapeHtml(w.provider)}">
            <div class="import-item-text">
                <span class="import-item-title">${escapeHtml(w.name)}</span>
                <span class="import-item-sub">${escapeHtml(whenNext(w))}</span>
                ${w.last_error ? `<span class="following-result is-error">${escapeHtml(w.last_error)}</span>` : ''}
            </div>
            <div class="following-actions">
                <button type="button" class="btn btn-secondary btn-small" data-wanted-retry ${w.running ? 'disabled' : ''}>Try now</button>
                <button type="button" class="btn btn-secondary btn-small" data-wanted-remove aria-label="Forget ${escapeHtml(w.name)}">Remove</button>
            </div>
        </li>`).join('');
    clearTimeout(wantedPoll);
    if (items.some((w) => w.running) && !document.getElementById('panelFollowing').classList.contains('hidden')) {
        wantedPoll = setTimeout(loadWanted, 3000);
    }
}

async function retryWanted(items) {
    const response = await fetch(resolveAppUrl('api/wanted/retry'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ items }),
    });
    const data = await response.json().catch(() => ({}));
    if (response.ok) showToast(data.started ? `Trying ${data.started} song(s) again` : 'Already downloading', 'info');
    loadWanted();
}

function initWanted() {
    document.getElementById('wantedRetryAll').addEventListener('click', () => retryWanted([]));
    document.getElementById('wantedList').addEventListener('click', async (e) => {
        const item = e.target.closest('[data-wanted-id]');
        if (!item) return;
        const ref = { track_id: item.dataset.wantedId, provider: item.dataset.wantedProvider };
        if (e.target.closest('[data-wanted-retry]')) {
            retryWanted([ref]);
        } else if (e.target.closest('[data-wanted-remove]')) {
            await fetch(resolveAppUrl(`api/wanted/${encodeURIComponent(ref.provider)}/${encodeURIComponent(ref.track_id)}`),
                { method: 'DELETE' });
            loadWanted();
        }
    });
}

function initFollowingPanel() {
    loadSubscriptions();
    loadWanted();
    if (followingPanelReady) return;
    followingPanelReady = true;
    const kind = document.getElementById('syncKind');
    const update = () => {
        const info = SYNC_KINDS[kind.value];
        document.getElementById('syncValueLabel').textContent = info.label;
        document.getElementById('syncHint').textContent = info.hint;
    };
    kind.addEventListener('change', update);
    update();
    initWanted();

    document.getElementById('syncForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const value = document.getElementById('syncValue').value.trim();
        if (!value) return;
        let [subKind, series] = kind.value.split('|');
        let ref = series ? `${value}|${series}` : value;
        let provider = getMetadataProvider();
        if (subKind === 'playlist') {
            // Catalog playlist link -> its id and catalog
            const response = await fetch(resolveAppUrl('api/link/resolve'), {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ url: value }),
            });
            const data = await response.json().catch(() => ({}));
            if (!response.ok || data.type !== 'playlist') {
                showToast(response.ok ? 'That link is an album, not a playlist.' : errorDetail(data, 'Not a playlist link'), 'error', 6000);
                return;
            }
            ref = data.id;
            provider = data.provider;
        }
        const btn = document.getElementById('syncBtn');
        btn.disabled = true;
        try {
            const data = await createSubscription(subKind, ref, provider);
            showToast(data.already ? 'Already in your list' : `Syncing ${data.subscription.name}`, data.already ? 'info' : 'success');
            document.getElementById('syncValue').value = '';
        } catch (err) {
            showToast(err.message, 'error', 6000);
        } finally {
            btn.disabled = false;
        }
    });

    document.getElementById('followingList').addEventListener('click', async (e) => {
        const item = e.target.closest('[data-sub-id]');
        if (!item) return;
        const id = item.dataset.subId;
        if (e.target.closest('[data-sub-check]')) {
            await fetch(resolveAppUrl(`api/subscriptions/${encodeURIComponent(id)}/check`), { method: 'POST' });
            loadSubscriptions();
        } else if (e.target.closest('[data-sub-remove]')) {
            removeSubscription(id).catch((err) => showToast(err.message, 'error'));
        }
    });
}

document.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-follow-kind]');
    if (!btn) return;
    toggleFollow(btn.dataset.followKind, btn.dataset.followRef, btn.dataset.followProvider, btn.dataset.followName);
});

loadSubscriptions();
