// Optional accounts: who is logged in, the header button and the log in / register modal.
// Only the admin may add music to the Navidrome library; the server enforces it, and this
// file only hides the controls that would be refused. Loaded after core.js, before settings.js.

const accountState = { isAdmin: false, user: null, siteLogin: false, signupAllowed: true, loaded: false };

async function authRequest(path, body) {
    const response = await fetch(resolveAppUrl(path), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body || {}),
    });
    const answer = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(errorDetail(answer, 'Something went wrong'));
    return answer;
}

// Reads /api/auth/me and updates the page. Safe to call again after login or logout.
async function refreshAccount() {
    const wasAdmin = accountState.isAdmin;
    try {
        const response = await fetch(resolveAppUrl('api/auth/me'), { cache: 'no-store' });
        if (response.ok) {
            const me = await response.json();
            accountState.user = me.user || null;
            accountState.isAdmin = !!me.is_admin;
            accountState.siteLogin = !!me.site_login;
            accountState.signupAllowed = me.signup_allowed !== false;
        }
    } catch {
        // offline or server down: keep the safe default (not admin)
    }
    accountState.loaded = true;
    renderAccountBar();
    document.body.classList.toggle('is-admin', accountState.isAdmin);
    if (wasAdmin !== accountState.isAdmin) onAdminChanged();
}

function onAdminChanged() {
    // The Navidrome choices come and go with the admin rights
    if (typeof loadDownloadLocations === 'function') loadDownloadLocations();
    // Leave a tab that just became hidden
    const active = document.querySelector('.main-tabs .tab-btn.active');
    if (active && active.offsetParent === null) document.getElementById('tabSearch')?.click();
    if (typeof refreshLibraryIndicatorsForCurrentView === 'function') refreshLibraryIndicatorsForCurrentView();
}

function renderAccountBar() {
    const bar = document.getElementById('accountBar');
    if (!bar) return;
    if (accountState.siteLogin && !accountState.user) {
        bar.classList.add('hidden');  // the whole site is behind one login; accounts are not needed
        return;
    }
    bar.classList.remove('hidden');
    if (accountState.user) {
        bar.innerHTML = `<span class="account-name" title="${accountState.isAdmin ? 'Admin account' : 'Signed in'}">${
            escapeHtml(accountState.user.username)}${accountState.isAdmin ? ' <span class="account-badge">admin</span>' : ''}</span>
            <button type="button" class="account-btn" id="accountLogoutBtn">Log out</button>`;
        document.getElementById('accountLogoutBtn').addEventListener('click', logOut);
    } else {
        bar.innerHTML = `<button type="button" class="account-btn" id="accountOpenBtn">${
            accountState.signupAllowed ? 'Log in / Register' : 'Log in'}</button>`;
        document.getElementById('accountOpenBtn').addEventListener('click', () => openAccountModal('login'));
    }
}

async function logOut() {
    try {
        await authRequest('api/auth/logout');
    } catch (err) {
        showToast(err.message, 'error');
    }
    await refreshAccount();
}

let accountMode = 'login';

function openAccountModal(mode) {
    accountMode = mode === 'register' && accountState.signupAllowed ? 'register' : 'login';
    renderAccountModal();
    document.getElementById('accountModal').classList.remove('hidden');
    document.getElementById('accountUsername').focus();
}

function closeAccountModal() {
    document.getElementById('accountModal').classList.add('hidden');
    document.getElementById('accountPassword').value = '';
}

function renderAccountModal() {
    const register = accountMode === 'register';
    document.getElementById('accountModalTitle').textContent = register ? 'Create an account' : 'Log in';
    document.getElementById('accountSubmit').textContent = register ? 'Register' : 'Log in';
    document.getElementById('accountPassword').autocomplete = register ? 'new-password' : 'current-password';
    document.getElementById('accountHint').textContent = register
        ? 'Username: 3-32 letters, digits, _ . -  Password: at least 10 characters.'
        : '';
    const toggle = document.getElementById('accountSwitch');
    toggle.textContent = register ? 'I already have an account' : 'Create an account';
    toggle.classList.toggle('hidden', !accountState.signupAllowed);
    const error = document.getElementById('accountError');
    error.textContent = '';
    error.classList.add('hidden');
}

async function submitAccountForm(e) {
    e.preventDefault();
    const error = document.getElementById('accountError');
    const submit = document.getElementById('accountSubmit');
    submit.disabled = true;
    try {
        await authRequest(accountMode === 'register' ? 'api/auth/register' : 'api/auth/login', {
            username: document.getElementById('accountUsername').value,
            password: document.getElementById('accountPassword').value,
        });
        closeAccountModal();
        await refreshAccount();
        showToast(accountMode === 'register' ? 'Account created' : 'Logged in', 'success');
    } catch (err) {
        error.textContent = err.message;  // textContent: never HTML
        error.classList.remove('hidden');
    } finally {
        submit.disabled = false;
    }
}

function initAccounts() {
    document.getElementById('accountForm')?.addEventListener('submit', submitAccountForm);
    document.getElementById('accountModalClose')?.addEventListener('click', closeAccountModal);
    document.getElementById('accountSwitch')?.addEventListener('click', () => {
        accountMode = accountMode === 'login' ? 'register' : 'login';
        renderAccountModal();
    });
    document.getElementById('accountModal')?.addEventListener('click', (e) => {
        if (e.target.id === 'accountModal') closeAccountModal();
    });
    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape' && !document.getElementById('accountModal').classList.contains('hidden')) closeAccountModal();
    });
    return refreshAccount();
}

// Settings needs to know the rights before it builds the "Download to" list
const accountReady = new Promise((resolve) => {
    const run = () => initAccounts().then(resolve);
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', run);
    else run();
});
