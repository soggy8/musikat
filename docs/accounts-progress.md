# Accounts job: progress

Branch `feature/accounts` (from `feature/droploud-remixes`).

## Done
- `backend/accounts.py`: users/sessions tables in jobs.db, scrypt passwords, hashed session tokens, admin seeding from env, rate limits, `require_admin` / `require_admin_for_library`.
- `config.py`: `MUSIKAT_ADMIN_USERNAME`, `MUSIKAT_ADMIN_PASSWORD`, `MUSIKAT_ALLOW_SIGNUP`.
- `app.py`: `/api/auth/{register,login,logout,me}`; admin checks on every library-writing or state-changing endpoint (list in README "Accounts and the admin"); the AUTH_PASSWORD middleware sets `request.state.site_login`, which counts as admin.
- Frontend: `static/js/accounts.js`, header button + modal in `index.html`, `.admin-only` class hides Following tab, Add file, Follow buttons, "Download all albums", download-source and upgrade/rescan settings; "Download to" lists only local for non-admins.
- `tests/test_accounts.py` (31 tests). `tests/conftest.py` runs every other test module as admin (autouse fixture patches `accounts.is_admin`).

## Decisions
- Admin rights come only from the env: at every start all other users are demoted; with no env nobody is admin. A changed admin password ends that admin's old sessions.
- `/api/auth/me` also returns top-level `is_admin`, `site_login`, `signup_allowed` (extra to `{user}`); the account button is hidden in AUTH_PASSWORD mode.
- Rate limit keys on `request.client.host` (not X-Forwarded-For, which a client can fake). Behind a proxy without uvicorn `--forwarded-allow-ips` all users share one address, so the limit is per username only.
- Extra: registrations limited to 10/hour per address.
- Left open on purpose (read-only or no library write): search, source picker, `GET /api/upgrade/files`, `GET /api/subscriptions`, `GET /api/wanted`, `POST /api/import` (only matches songs), local downloads.

## Open items
- Deploying: set `MUSIKAT_ADMIN_USERNAME`/`PASSWORD` (or `AUTH_PASSWORD`) first. With neither, Navidrome writes are refused, including for setups that were open before.
- Frontend only syntax-checked (node --check); not clicked through in a browser.
