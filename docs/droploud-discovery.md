# Droploud discovery (read-only, 2026-12-18)

Scope: public, unauthenticated GETs only (homepage, one track page, 30 unique JS chunks from `/_next/static/immutable/chunks/`). No `/api/` calls were made, no login, no POSTs, no account. Analysis is from static bundle reading; anything marked **unknown** needs a logged-in test.

Raw material (outside the repo): `/tmp/claude-1000/droploud/` (home.html, track.html, chunks/), decoded track payload at `/tmp/claude-1000/droploud-tools/track_rsc.txt`.

## Architecture in one paragraph

Next.js app. Track pages are server-rendered and include the full gate definition (steps, track, artist) in the RSC payload, visible to anonymous visitors. Everything else talks to a separate API: `https://api.droploud.com/api` (axios instance `baseURL`, `withCredentials: true`, timeout 15 s). Browser code never calls SoundCloud's API; the SoundCloud Widget API is used only for playback events. All SoundCloud/Spotify verification runs through Droploud's API.

## Endpoint table

Base: `https://api.droploud.com/api`. "Login?" = whether the client sends it without a session (client code does not show a token header; auth is the cookie).

| Method | Path | Body / params | Login? | Returns (as used by client JS) |
|---|---|---|---|---|
| GET | `/search?q=<text>&limit=10` | q: trimmed, client requires >= 2 chars | no (unconditional call) | `{ tracks: [...], artists: [...] }` |
| GET | `/tracks/<id>` | none | not checked | 404/410 treated as "gone" |
| GET | `/tracks/radio?exclude=&limit=20` | exclude = up to 50 ids | not checked | list of tracks |
| GET | `/charts/tracks?genre=all&limit=10` | genre, limit | not checked | list of tracks |
| GET | `/charts/platform-stats` | none | not checked | stats |
| GET | `/discover/suggested-artists?seed=` | seed | not checked | `{ artists: [...] }` |
| GET | `/users/me` | none | yes (cookie) | current user; 401 with `reason: "session_invalid"` fires `dw:session-expired` |
| GET | `/users/me/terms-status` | none | yes | terms state |
| POST | `/auth/login` | `{ email, password }` | sets session | `{ user }` |
| POST | `/auth/logout` | none | yes | - |
| POST | `/auth/register` | `{ email, password, role, terms_accepted }` | no | pending verification |
| POST | `/auth/verify-email` | `{ email, code }` | no | `{ user }` |
| POST | `/auth/resend-verification` | `{ email }` | no | - |
| POST | `/soundcloud/gate-status` | `{ track_id, session_id }` | not checked | gate state: steps, `like_mode` (api/manual), `repost_mode`, `like_attested`, `repost_enforce`, `repost_manual_engaged`, `steps.sc_repost` |
| POST | `/soundcloud/verify-repost` | `{ track_id, session_id, fresh?, give_up? }` | not checked | `found`, `retry_after_sec` (repost check result) |
| GET | `/soundcloud/connect?track_id&session_id&disclose_droploud=0\|1` | popup window | yes (SC OAuth) | popup; posts `sc_connected` message, then page reloads with `?sc_connected=true&sid=` |
| POST | `/spotify/gate-status` | `{ track_id, session_id }` | not checked | Spotify step state (feature flag `NEXT_PUBLIC_SPOTIFY_OAUTH_ENABLED`) |
| GET | `/spotify/connect?track_id&session_id` | popup window | yes | posts `spotify_connected` |
| POST | `/gate/<track_id>/step` | `{ session_id, step, value? }` | not checked | step accepted; `sc_comment` takes `value` = comment text (>= 2 chars) |
| POST | `/gate/<track_id>/download` | `{ session_id }` | not checked | `{ download_url, type }`; a 403 with error "SoundCloud comment step not completed" means the comment step is missing |
| POST | `/users/<username>/follow`, DELETE same | none | yes | follow toggle (used by follow buttons; whether the gate's `droploud_follow` step uses this is **unknown**) |
| GET | `/users/follows/check?usernames=`, `/users/follows/status` | usernames | yes | follow state |
| POST | `/tracks/<id>/play` | none | - | play counter. **Do not call** (state-changing, not needed) |
| POST | `/track/pv` (on droploud.com, not the API) | analytics payload | - | page-view analytics. Do not call |

Other write endpoints exist in the bundles (`/me/likes/<id>`, `/shop/wishlist/<id>`, `/notifications/*`, `/banner-events`, `/promos/*`). They are out of scope.

## Answers

**(a) Search.** `GET /search?q=<text>&limit=10` returns `{ tracks, artists }`. Track fields the UI uses: `id`, `title`, `display_name` (artist), `cover_url`. Track payload also has `genre`, `soundcloud_url`, `collab_artists`, `free_download`, `trackType`. **Duration: not seen** in client code or payload. **Remix/edit flag: no `is_remix` field seen.** The only type field is `trackType` (this track is `"edit"`); the full set of values is **unknown**. Titles carry the info as text (e.g. "[CHRISTMAS EDIT]", "(RICHIE Transition)"), so text parsing is the fallback.

**(b) Track details and gate.** Server-rendered, no API call needed. The track page RSC payload (`gateData`) has `track`, `artist`, `steps`, `sc_optional`, `advertise_droploud_follow`, `fan_prefill`, and `trackType`. Step types seen in the page and the gate bundle:
- `soundcloud_follow` (url = artist profile)
- `soundcloud_like`
- `soundcloud_repost`
- `soundcloud_comment`
- `droploud_follow` (url `/u/<username>`)
- Also referenced in the bundle (not seen on this track): `instagram_follow`, `twitter_follow`, `spotify_follow`, `spotify_save`, `tiktok_follow`, `youtube_follow`, `facebook_follow`, `beatport_follow`, `mixcloud_follow`, and a `droploud_sc` id.
- Modes: `like_mode` and `repost_mode` can be `"manual"` (user engages on SoundCloud, then attests) or `"api"` (default).

**(c) How steps are completed.**
- The browser opens SoundCloud pages and the SC OAuth popup (`/soundcloud/connect`). It records each step with `POST /gate/<id>/step`. For the comment step it sends the typed text as `value`.
- Verification is server-side. The client polls `/soundcloud/gate-status` every 1.5 s, with a 90 s timeout, and calls `/soundcloud/verify-repost` for repost. The UI text "Repost and like verified" and the `found` flag show the server checks the SoundCloud state.
- The browser makes no direct SoundCloud like/repost/follow calls. The SC Widget API is used only for play events. Grep for `api.soundcloud.com`, `api-v2`, `/favorites`, `/reposts` returned nothing.
- **Inference (not proven):** the `"api"` like mode and the OAuth popup suggest Droploud's server stores the user's SoundCloud OAuth token after "connect SoundCloud" and performs or checks the actions with it. The exact storage and what it can do are **unknown**; a logged-in test is needed.
- `"manual"` mode: the user does the action on SoundCloud and the app records `like_attested`. Nothing in the client shows automated completion for this mode.

**(d) Download.** After all steps, the client calls `POST /gate/<id>/download` with `session_id`. The response is `{ download_url, type }`. If `type === "r2"`, the URL is loaded in a hidden iframe (only `https://` URLs). Otherwise the client makes an `<a download>` and clicks it. The file format (mp3/wav) does not appear in the client code or payload, so it is server-side and **unknown**. The `download_url` expiry is **unknown**. The 5-minute iframe removal in the client is cleanup, not link expiry.

**(e) Login and session.** Email and password: `POST /auth/login` (body `{ email, password }`, email lowercased). The session is a cookie set by the server, sent via `withCredentials`. The cookie name is not visible (httpOnly, set by server). The JS has no refresh endpoint and no `/auth/refresh` path. Session expiry shows as HTTP 401 with `reason: "session_invalid"`, which dispatches `dw:session-expired`. A 403 with `code: "USERNAME_REQUIRED"` redirects to `/onboarding`. `dw_sid` in browser storage is the gate session id, not an auth token. Cookie name, lifetime and renewal are **unknown**. A script would keep the cookie jar from `/auth/login`, not a refresh token (none found).

**(f) Rate limits and bot checks.**
- Rate limits: `429` on gate status/verify carries `retry_after_sec`; the client retries up to 4 times. Auth returns `429` ("Too many attempts") or `423` ("Too many failed attempts on this account", i.e. lockout), with `retry_after_seconds`. Thresholds are **unknown**.
- Captchas: none. Searches for turnstile, hcaptcha, recaptcha, grecaptcha and captcha returned 0 hits in all 30 chunks.
- Other: a `canary` preload (`/api/canary?...&p=gate`) on the track page. Sentry and Vercel feedback scripts are present. Neither is a bot check.

**(g) What would block an automated client.**
1. Gate completion is tied to a real, logged-in SoundCloud account (OAuth popup). A script cannot complete SC steps without the user connecting their own account.
2. The gate verifies real SoundCloud state (follow/like/repost/comment). An automated client that performs those actions would be acting as the user on SoundCloud, so it cannot be "honest" unless the user really does them. The download is meant to be earned that way.
3. Account login has lockout (423) and per-track rate limits (429 with retry hints).
4. Cookie-based session with no refresh path: a script must keep the cookie and re-login when it expires.
5. Spotify steps depend on a feature flag (`NEXT_PUBLIC_SPOTIFY_OAUTH_ENABLED`).
6. No captcha found, but any server-side bot detection is invisible from the client and can't be ruled out.

## Unknowns that need a logged-in account to confirm

- Session cookie name, lifetime, and what invalidates it.
- Whether the SoundCloud OAuth token is stored and how Droploud uses it for like/repost/comment checks.
- Exact search result fields (duration, remix/edit flag) and whether search needs login.
- Full set of `trackType` values, and whether a remix/edit flag exists elsewhere.
- Download file format and `download_url` expiry, and whether `type` ever is not `"r2"`.
- 429 and 423 thresholds.
- Whether `droploud_follow` and `sc_optional` steps can be skipped, and what `/gate/<id>/step` accepts without a SC connection.
