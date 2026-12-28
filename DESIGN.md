# iPhone Importer: design contract

Local Windows app. Copies media from a USB-connected iPhone by date range, then sorts it. COPY ONLY: no code path may delete, move or write on the phone.

- Backend: `server.py`, Python 3.12 standard library only, binds 127.0.0.1 on a random port, serves `web/` and the API.
- Phone access: PowerShell 7 workers (`pwsh -NoProfile -STA -File`) using Shell.Application, run as child processes with a timeout. See `reference/` for scripts proven on a real phone.
- Sorting: `classify.py` with ExifTool in `tool/`.
- Frontend: `web/index.html`, `web/app.js`, `web/style.css`. Plain HTML/CSS/JS, no build step, no CDN.
- `desktop.py` is the app: it runs the backend on a random local port and shows the page in its own window. There is no browser version.
- `desktop.py --demo` uses a fake phone with generated files, for development and tests.

## Security
Reject requests whose Host is not 127.0.0.1 or localhost with the app's own port. POSTs need `Content-Type: application/json` and header `X-Importer: 1`. No CORS headers. Static serving must not escape `web/`.

## Facts learned from the real phone
- Path: This PC > Apple iPhone > Internal Storage > folders `YYYYMM_a`, `YYYYMM_b`... (no DCIM level).
- Phone listing dates are UTC although marked Unspecified. Capture dates from metadata are authoritative.
- If the phone is locked or not trusted, listing storage HANGS instead of failing. Use a timeout and tell the user to unlock it and tap Trust.
- One USB connection: only one phone job at a time.
- About 20 to 30 files/s listing, about 30 MB/s copying. Order within a folder is only roughly newest first.
- Files include .HEIC .JPG .JPEG .PNG .MOV .MP4 .DNG, plus sidecars .AAE and .DAT. IMG_E1234 is the edited version of IMG_1234. A Live Photo is a HEIC and MOV with the same stem.
- The same filename can occur in different folders. Never overwrite a different file: add a suffix.
- WhatsApp-camera photos may have iPhone metadata; WhatsApp videos usually have none and cannot be told from received ones.

## API (JSON). Errors: HTTP 4xx/5xx with {"error": "plain message"}
- GET /api/status -> {"phone":"ready|locked|not_connected|busy","message":str,"demo":bool,"default_dest":str}
- POST /api/scan {"start":"YYYY-MM-DD","end":"YYYY-MM-DD"} -> {"job_id":str}. Dates are inclusive, IST. Selects by listing date converted to IST, no margin; month folders one day either side are also read.
- POST /api/copy {"scan_id":str,"dest":str} -> {"job_id":str}. scan_id is the scan's job_id. Copies, verifies sizes, then sorts.
- POST /api/jobs/{id}/cancel -> {"ok":true}
- GET /api/jobs/{id} -> {"id","kind":"scan|copy","state":"running|done|failed|cancelled","phase":"listing|copying|verifying|sorting|done","message",
  "files_done","files_total","bytes_done","bytes_total","bytes_per_s","eta_s","failures":[{"name","reason"}],
  "result": null | scan: {"files","bytes","free_bytes","by_day":[{"day","files","bytes"}],"by_type":[{"type","files","bytes"}]}
                   | copy: {"dest","camera","please_check","screenshots","outside_range","bytes"}}
- POST /api/open-folder {"job_id":str} -> opens that copy job's destination in Explorer.
- scan by_day is approximate (listing dates converted UTC to IST); the page must say so.

## Output layout
`<dest>/` camera shots with their Live Photo and edit sidecars; `<dest>/Please check/` unknown; `<dest>/Screenshots/`; `<dest>/Outside date range/`. Nothing is deleted. Re-running resumes and skips files already copied. Refuse if free space is below the scan size plus 2 GB. Warn if dest is inside OneDrive.

## Build
`build.ps1` makes one file, `dist\iPhone Importer.exe`; `install.ps1` copies it to `%LOCALAPPDATA%\Programs\iPhone Importer` with shortcuts. PowerShell 7 must be installed.
