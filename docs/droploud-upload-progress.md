# Add file upload: progress

Branch: `feature/droploud-remixes`. Job: let a track downloaded by hand (mainly from Droploud, after its gate in the browser) go through Musikat's normal finish.

## Done
- `python-multipart==0.0.36` added to `backend/requirements.txt` and installed into `backend/venv`.
- `backend/uploads.py`: `accept_upload` (validation, streaming to the job's staging folder, track info), `_finish_upload` (background: ffmpeg conversion, naming, `apply_metadata(replace=True)`, then `downloads._deliver`).
- `POST /api/upload` in `backend/app.py` (multipart: `file`, optional `meta` JSON, optional `location`, `navidrome_library`). Returns `{job_id}`.
- Frontend: "Add downloaded file" button on each Droploud row in the source picker (`sources.js`), and a general "Add file" button in the Download Queue header (`templates/index.html`, `main.js`). Upload progress and errors use the queue and `showError`. The job is then polled by the existing `pollDownloadStatus`.
- `backend/static/js/downloads.js`: `uploadTrackFile`, `startUpload`; Retry is not offered for `upload-` jobs.
- `backend/static/styles.css`: one small rule so the new icons are sized.
- Tests: `backend/tests/test_upload.py` (8 tests). Full suite: 330 passed (322 before). Ruff clean.
- Committed as 67747b5 on `feature/droploud-remixes` (not pushed, not deployed).

## Decisions
- `replace=True` when tagging: files from other people carry their own tags (as Soulseek files do).
- WAV and AIFF become FLAC; AAC becomes M4A by stream copy (no tag container; without this the tags would not be written). Other formats are kept as they are.
- Background step: the request only stages the file and returns the job id, so a 500 MB upload does not block on tagging. `submit_download` is used, so the job shares the download worker pool.
- Track info: name, artist, album, genre from the browser's details. Each missing name/artist comes from the file's tags, then from the file name ("Artist - Title.ext"), then "Unknown Artist" / "Unknown Title". Album defaults to "Droploud" or "Uploads". `comment` and `external_url` are set to `source_url`.
- No duplicate check against the library (the user is adding a file on purpose).
- Limits: 500 MB, bad input is a 400 with a message. An ffmpeg failure (or any error in the background step) becomes a failed job with `Upload failed: ...`.

## Open items
- The metadata writers do not write a `comment` tag yet, so `source_url` is only in `track_info`, not in the file.
- The general "Add file" button sits in the Download Queue panel, which is hidden until something is queued. Decide whether it should also be on the Search tab.
- Not checked in a real browser: the picker button and the progress display were checked only by `node --check` and by reading the code. The HTTP route is covered by the tests.
- Nothing pushed, nothing deployed.
