// Shared helpers: escaping, URLs behind reverse proxies, settings storage, page-level show/hide.

const METADATA_PROVIDER_STORAGE = 'musikat_metadata_provider';

// Settings tab choices, remembered between visits
const SETTINGS_STORAGE = {
    location: 'musikat_download_location',
    format: 'musikat_audio_format',
    quality: 'musikat_audio_quality',
    retry: 'musikat_auto_retry',
    source: 'musikat_download_source',
    playlists: 'musikat_make_playlists',
};

function loadSetting(key) {
    try {
        return localStorage.getItem(key);
    } catch {
        return null;  // storage blocked (private mode, policies)
    }
}

function saveSetting(key, value) {
    try {
        localStorage.setItem(key, value);
    } catch {
        // not fatal: the choice just won't be remembered
    }
}

// Select `wanted` if the <select> has it, else `fallback`; returns the chosen value.
function selectIfPresent(sel, wanted, fallback) {
    const has = (v) => v != null && [...sel.options].some((o) => o.value === v && !o.disabled);
    sel.value = has(wanted) ? wanted : fallback;
    return sel.value;
}

// Safe for element text and for quoted attribute values.
function escapeHtml(text) {
    return String(text == null ? '' : text)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

// FastAPI errors: detail is a string, or a list of {msg} for invalid input (422).
function errorDetail(body, fallback) {
    const d = body && body.detail;
    if (typeof d === 'string' && d) return d;
    if (Array.isArray(d) && d.length) return d.map((e) => (e && e.msg) || String(e)).join('; ');
    return fallback;
}

// Short notices in a corner (queued, downloaded, failed) that disappear on their own.
// type: 'info' | 'success' | 'error'. Returns a function that dismisses it.
function showToast(message, type = 'info', durationMs = 4500) {
    let container = document.getElementById('toastContainer');
    if (!container) {
        container = document.createElement('div');
        container.id = 'toastContainer';
        container.className = 'toast-container';
        container.setAttribute('aria-live', 'polite');
        document.body.appendChild(container);
    }
    const toast = document.createElement('div');
    toast.className = `toast toast-${type}`;
    toast.innerHTML = `<span class="toast-message">${escapeHtml(message)}</span>`;
    const close = document.createElement('button');
    close.type = 'button';
    close.className = 'toast-close';
    close.setAttribute('aria-label', 'Dismiss');
    close.textContent = '×';
    toast.appendChild(close);
    container.appendChild(toast);

    let removed = false;
    const dismiss = () => {
        if (removed) return;
        removed = true;
        toast.classList.add('toast-out');
        setTimeout(() => toast.remove(), 200);
    };
    close.addEventListener('click', dismiss);
    if (durationMs > 0) setTimeout(dismiss, durationMs);
    return dismiss;
}

// Only http(s) URLs may go into src/href (blocks javascript: and similar).
function safeUrl(url, fallback = '') {
    const u = String(url || '');
    return /^https?:\/\//i.test(u) ? escapeHtml(u) : fallback;
}

// Grey square shown when a cover is missing (via.placeholder.com no longer exists).
const PLACEHOLDER_ART = 'data:image/svg+xml,' + encodeURIComponent(
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1 1"><rect width="1" height="1" fill="#2a2a2a"/></svg>');

function artUrl(url) {
    return safeUrl(url, PLACEHOLDER_ART);
}

// DOM elements
const searchInput = document.getElementById('searchInput');

const searchBtn = document.getElementById('searchBtn');

const loading = document.getElementById('loading');

const error = document.getElementById('error');

const results = document.getElementById('results');

const tracksList = document.getElementById('tracksList');

const albumsList = document.getElementById('albumsList');

const artistsList = document.getElementById('artistsList');

const downloadStatus = document.getElementById('downloadStatus');

const statusContent = document.getElementById('statusContent');

/**
 * When nginx strips the path and does not send X-Forwarded-Prefix, __MUSIKAT_ROOT_PATH__ is empty
 * but the browser URL is still https://host/musikat/ — infer /musikat from pathname.
 */
function inferPathPrefixFromLocation() {
    let path = typeof window !== 'undefined' ? window.location.pathname || '' : '';
    if (!path || path === '/') return '';
    const trimmed = path.replace(/\/$/, '');
    const segments = trimmed.split('/').filter(Boolean);
    if (segments.length === 0) return '';
    const last = segments[segments.length - 1];
    if (last.includes('.') && !last.startsWith('.')) {
        segments.pop();
    }
    if (segments.length === 0) return '';
    return `/${segments[0]}`;
}

function getEffectiveRootPrefix() {
    const raw = typeof window !== 'undefined' ? window.__MUSIKAT_ROOT_PATH__ : undefined;
    if (raw != null && String(raw).trim() !== '') {
        return String(raw).replace(/\/$/, '');
    }
    return inferPathPrefixFromLocation();
}

/**
 * Resolve relative API paths to absolute URLs (localhost + reverse-proxy subpaths).
 */
function resolveAppUrl(relativeOrAbsolute) {
    if (!relativeOrAbsolute) return relativeOrAbsolute;
    if (/^https?:\/\//i.test(relativeOrAbsolute)) return relativeOrAbsolute;
    const root = getEffectiveRootPrefix();
    const path = relativeOrAbsolute.startsWith('/') ? relativeOrAbsolute : `/${relativeOrAbsolute}`;
    const fromPrefix = `${window.location.origin}${root}${path}`;
    if (root) return fromPrefix;
    try {
        const base =
            document.querySelector('base')?.href ||
            document.baseURI ||
            `${window.location.origin}${window.location.pathname.replace(/[^/]*$/, '')}`;
        return new URL(relativeOrAbsolute, base).href;
    } catch {
        return fromPrefix;
    }
}

function formatDuration(ms) {
    if (!Number.isFinite(ms) || ms <= 0) return '–:––';
    const seconds = Math.floor(ms / 1000);
    const minutes = Math.floor(seconds / 60);
    const remainingSeconds = seconds % 60;
    return `${minutes}:${remainingSeconds.toString().padStart(2, '0')}`;
}

function showLoading() {
    loading.classList.remove('hidden');
}

function hideLoading() {
    loading.classList.add('hidden');
}

function showError(message) {
    error.textContent = message;
    error.classList.remove('hidden');
}

function hideError() {
    error.classList.add('hidden');
}

function showResults() {
    results.classList.remove('hidden');
}

function hideResults() {
    results.classList.add('hidden');
}
