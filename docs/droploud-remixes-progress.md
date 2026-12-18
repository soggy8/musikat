# Droploud remixes in the source picker: progress

Branch: `feature/droploud-remixes` (from `main`). Search only; no downloads from Droploud.

## Done
- `backend/services/droploud.py`: `DroploudService.search()` (public GET, browser User-Agent, `Origin` header, 10 s timeout, raises on error) and `find()` (two queries: "<artist> <title>" and "<title>", merged by id, main title words must all appear in the track title, remix-like titles first, then downloads desc).
- `backend/services/clients.py`: `droploud_service = DroploudService()`, always on.
- `backend/app.py` `source_candidates`: accepts `droploud`, skips `resolve_source` for it, same 502 handling and response shape.
- `backend/static/js/sources.js`: label, last tab always shown, `droploud` row (cover, title, artist · genre · downloads, "Open on Droploud" link), empty text "No remixes or edits of this song on Droploud."
- `backend/static/styles.css`: `.candidate-cover` only.
- `backend/tests/test_droploud.py`: 10 tests, no network.
- `cd backend && venv/bin/python -m pytest -q`: 322 passed, 0 skipped. `ruff check` on the changed Python: clean.

## Decisions
- Title matching reuses `_words` and `clean_title` from `services/soulseek.py` (accent-insensitive, same as SoundCloud) instead of `YouTubeService.normalize_text`, which is an instance method and heavier.
- Matching requires every main title word (subset), the same rule SoundCloud uses. No artist filter, because remixes are credited to the remixer.
- Ranking: remix-like titles first, then `download_count` desc (so a 50-download "Club Edit" ranks above a 5-download remix).
- `preferences.SOURCES` is untouched (Droploud cannot download yet).
- Real Droploud calls used: 1 (of 5 allowed), to confirm the response shape. It matched the facts in the job.

## Open items
- Downloading from Droploud (needs accounts) is not built.
- `docs/droploud-discovery.md` is still untracked, as asked.
- Not checked in a browser: the picker row layout with a real cover image.
