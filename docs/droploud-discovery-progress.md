# Droploud discovery: progress

Job: read-only map of droploud.com for a future Musikat source. Report: `docs/droploud-discovery.md`. Not committed.

## Done
- Downloaded homepage, track page `9f98821e-d6c2-4888-87be-efac1c1ffcbc`, and 30 unique JS chunks (51 references, duplicates removed). Stored in `/tmp/claude-1000/droploud/`.
- Searched bundles for `/api/`, `fetch(`, gate/oauth/follow/repost/comment/download/token/supabase/captcha terms. Decoded the track RSC payload (`gateData`).
- Mapped the API client (base `https://api.droploud.com/api`, cookie session), gate endpoints, login endpoints, download flow, and rate-limit handling.
- Wrote the report.

## Decisions
- Only public GETs were fetched. No `/api/` calls. No POSTs. No login.
- Used a Python snippet helper for bundle search, because `grep` (ugrep) fails on the long regex.
- Did not spawn helper agents.

## Open items (need a logged-in account, see report)
- Cookie name and lifetime; SoundCloud token storage and use; download format and link expiry; search fields (duration, remix flag); 429/423 thresholds.

## Note for the next person
- Gate steps are real SoundCloud actions on the user's account. An automated client has to be honest about that: it can only do what the user would do.
