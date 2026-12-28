"""iPhone Importer backend (see DESIGN.md). COPY ONLY: nothing here may delete, move or write on the phone.

Used by desktop.py, which shows it in the app window.
"""
import atexit, hashlib, json, os, queue, re, shutil, socket, subprocess, sys, tempfile, threading
import time, uuid
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

import classify

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
APP_NAME = "iphone-importer"
GB = 1024 ** 3
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
STILLS = {".heic", ".jpg", ".jpeg", ".png", ".dng"}
SIDECARS = {".aae", ".dat"}
SUBDIRS = {"camera": "", "please_check": "Please check", "screenshots": "Screenshots",
           "outside_range": "Outside date range"}
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon",
         ".json": "application/json"}
LOCKED_MSG = "Unlock your iPhone, tap Trust if asked, then try again."
MISSING_MSG = "No iPhone found. Connect it with the cable and unlock it."


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class Cancelled(Exception):
    pass


class PhoneError(Exception):
    def __init__(self, state, message):
        super().__init__(message)
        self.state = state


class Phone:
    """Runs one worker process at a time and streams its JSON-lines events."""

    def __init__(self, demo=False, demo_state="ready", demo_delay=0.15):
        self.demo, self.demo_state, self.demo_delay = demo, demo_state, demo_delay
        self.demo_catalog = None
        self.connect_timeout = 25   # until storage is listed: a locked phone hangs here
        self.idle_timeout = 300     # silence allowed after that
        self.proc = None
        atexit.register(self.kill)

    def kill(self):
        proc = self.proc  # only ever the worker this object started
        if proc and proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)

    def command(self, mode, jobfile):
        if self.demo:
            if getattr(sys, "frozen", False):
                return [sys.executable, "--demo-worker", mode, jobfile]
            return [sys.executable, "-I", str(ROOT / "phone" / "demo.py"), mode, jobfile]
        return ["pwsh", "-NoProfile", "-NonInteractive", "-STA", "-File", str(ROOT / "phone" / f"{mode}.ps1"),
                "-JobFile", jobfile]

    def events(self, mode, data, cancel=None):
        """Yield worker events until it exits. The worker is killed on cancel, timeout or an early stop."""
        if self.demo:
            data = dict(data, state=self.demo_state, delay=self.demo_delay, catalog=self.demo_catalog)
        with tempfile.TemporaryDirectory(prefix=APP_NAME) as tmp:
            jobfile = os.path.join(tmp, "job.json")
            with open(jobfile, "w", encoding="utf-8") as f:
                json.dump(data, f)
            with open(os.path.join(tmp, "stderr.txt"), "w+b") as errfile:
                try:
                    proc = subprocess.Popen(self.command(mode, jobfile), stdin=subprocess.DEVNULL,
                                            stdout=subprocess.PIPE, stderr=errfile,
                                            creationflags=NO_WINDOW)
                except OSError as e:
                    raise PhoneError("failed", f"Could not start PowerShell 7 (pwsh): {e}")
                self.proc = proc
                lines = queue.Queue()

                def read():
                    for line in proc.stdout:
                        lines.put(line)
                    lines.put(None)

                reader = threading.Thread(target=read, daemon=True)
                reader.start()
                try:
                    yield from self.watch(proc, lines, errfile, cancel)
                finally:
                    self.kill()
                    reader.join(timeout=5)
                    proc.stdout.close()
                    self.proc = None

    def watch(self, proc, lines, errfile, cancel):
        last, limit, connected, finished = time.monotonic(), self.connect_timeout, False, False
        while True:
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            try:
                line = lines.get(timeout=0.1)
            except queue.Empty:
                if time.monotonic() - last > limit:
                    if connected:
                        raise PhoneError("failed", "The iPhone stopped responding. " + LOCKED_MSG)
                    raise PhoneError("locked", LOCKED_MSG)
                continue
            if line is None:
                break
            last = time.monotonic()
            try:
                ev = json.loads(line.decode("utf-8", "replace"))
                kind = ev["event"]
            except (ValueError, KeyError, TypeError):
                continue
            if kind == "not_connected":
                raise PhoneError("not_connected", MISSING_MSG)
            if kind == "locked":
                raise PhoneError("locked", LOCKED_MSG)
            if kind == "lost":
                raise PhoneError("failed", "Several files in a row failed, so copying stopped. " + LOCKED_MSG)
            if kind == "error":
                raise PhoneError("failed", "Phone error: " + str(ev.get("message")))
            if kind in ("ready", "storage"):
                connected, limit = True, self.idle_timeout
            elif kind == "start":
                limit = max(self.idle_timeout, 90 + ev.get("size", 0) / (2 * 1024 ** 2))
            finished = finished or kind in ("ready", "done")
            yield ev
        proc.wait(timeout=10)
        if not finished:
            errfile.seek(0)
            detail = errfile.read().decode("utf-8", "replace").strip()[-300:]
            raise PhoneError("failed", "The phone worker stopped unexpectedly. " + detail)


class Job:
    def __init__(self, kind):
        self.cancel = threading.Event()
        self.private = {}
        self.data = {"id": uuid.uuid4().hex, "kind": kind, "state": "running",
                     "phase": "listing" if kind == "scan" else "copying", "message": "Starting",
                     "files_done": 0, "files_total": 0, "bytes_done": 0, "bytes_total": 0,
                     "bytes_per_s": 0, "eta_s": None, "failures": [], "result": None}

    def snapshot(self):
        return dict(self.data, failures=list(self.data["failures"]))


def parse_day(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d\d-\d\d", value):
        raise ApiError(400, "Dates must look like YYYY-MM-DD.")
    try:
        day = date.fromisoformat(value)
    except ValueError:
        raise ApiError(400, f"{value} is not a real date.")
    if not 1971 <= day.year <= 9998:
        raise ApiError(400, f"{value} is out of range.")
    return day


def ist_day(utc_text):
    """'YYYY-MM-DDTHH:MM:SS' in UTC (phone listing) -> IST date, or None."""
    try:
        return (datetime.fromisoformat(utc_text) + timedelta(hours=5, minutes=30)).date()
    except (ValueError, TypeError, OverflowError):
        return None


def stem_key(name):
    """IMG_E1234.JPG, IMG_O1234.AAE, IMG_A1234.DAT and IMG_1234.HEIC belong together."""
    return re.sub(r"^IMG_[AEO](?=\d)", "IMG_", os.path.splitext(name)[0].upper())


def select_files(files, start, end):
    """Files whose listing date (IST) is in the range, and everything sharing their stem.

    No margin: on a real iPhone, listing dates equalled capture times for all 1389 camera files checked.
    """
    picked, groups = {}, set()
    for f in files:
        days = [d for d in (ist_day(f.get("created")), ist_day(f.get("modified"))) if d]
        inside = [d for d in days if start <= d <= end]
        f["day"] = (inside or days or [None])[0]
        f["day"] = f["day"].isoformat() if f["day"] else ""
        if inside or not days:
            groups.add((f["folder"], stem_key(f["name"])))
    for f in files:
        if (f["folder"], stem_key(f["name"])) in groups:
            picked[(f["folder"], f["name"])] = f
    return list(picked.values())


def safe_part(name):
    return bool(name) and name not in (".", "..") and not re.search(r'[\\/:*?"<>|\x00-\x1f]', name)


def file_key(f):
    return f"{f['folder']}/{f['name']}/{f['size']}"


def has_size(path, size):
    try:
        return os.path.isfile(path) and os.path.getsize(path) == size
    except OSError:
        return False


def load_manifest(dest):
    path = dest / ".importer" / "manifest.json"
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        raise ApiError(500, f"Cannot read {path}. Rename it and try again.")


def save_manifest(dest, manifest):
    path = dest / ".importer" / "manifest.json"
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(manifest, f)
    os.replace(tmp, path)


def is_done(dest, manifest, f):
    entry = manifest.get(file_key(f))
    return bool(entry) and has_size(dest / entry["path"], f["size"])


def free_bytes(path):
    path = Path(path)
    while not path.exists() and path != path.parent:
        path = path.parent
    return shutil.disk_usage(path).free


def in_onedrive(path):
    roots = [os.environ.get(v) for v in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")]
    low = os.path.normcase(os.path.abspath(path))
    return any(low == os.path.normcase(r) or low.startswith(os.path.normcase(r) + os.sep) for r in roots if r) \
        or any(part.lower().startswith("onedrive") for part in Path(path).parts)


def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.digest()


def same_file(a, b):
    return os.path.getsize(a) == os.path.getsize(b) and digest(a) == digest(b)


def categorise(members, start, end):
    """members of one (folder, stem) group -> category for its media and sidecars."""
    media = [m for m in members if m["ext"] in classify.EXTS]
    if not media:
        return "please_check"
    primary = min(media, key=lambda m: (m["ext"] not in STILLS, bool(re.match(r"IMG_[EO]\d", m["name"], re.I)),
                                        m["name"]))
    day = primary["day"] or next((m["day"] for m in media if m["day"]), "")
    if day and not start <= day <= end:
        return "outside_range"
    if primary["cls"] == "screenshot":
        return "screenshots"
    return "camera" if primary["cls"] == "camera" and day else "please_check"


class Placer:
    """Moves local files into the output folders without ever overwriting a different file."""

    def __init__(self, dest):
        self.dest, self.index = dest, {}

    def names(self, folder):
        if folder not in self.index:
            found = {}
            if folder.is_dir():
                for entry in os.scandir(folder):
                    found.setdefault(stem_key(entry.name), set()).add(entry.name.lower())
            self.index[folder] = found
        return self.index[folder]

    def place(self, members, category):
        folder = self.dest / SUBDIRS[category]
        folder.mkdir(parents=True, exist_ok=True)
        ours = {os.path.normcase(m["path"]) for m in members}
        # Join siblings already there first, so a late Live Photo video gets the same suffix.
        tried = list(dict.fromkeys(m["suffix"] for m in members if m["placed"] and Path(m["path"]).parent == folder))
        n = 0
        while True:
            if tried:
                suffix = tried.pop(0)
            else:
                n += 1
                suffix = n
            targets = []
            for m in members:
                stem, ext = os.path.splitext(m["name"])
                targets.append(folder / (m["name"] if suffix == 1 else f"{stem} ({suffix}){ext}"))
            if self.fits(folder, members, targets, ours):
                break
        for m, target in zip(members, targets):
            source = Path(m["path"])
            if os.path.normcase(source) != os.path.normcase(target):
                if target.exists():
                    source.unlink()  # byte-identical local duplicate
                else:
                    os.rename(source, target)  # on Windows this fails rather than overwrite
                self.names(source.parent).get(stem_key(source.name), set()).discard(source.name.lower())
            self.names(folder).setdefault(stem_key(target.name), set()).add(target.name.lower())
            m.update(path=str(target), placed=True, suffix=suffix)

    def fits(self, folder, members, targets, ours):
        by_name = {t.name.lower(): (m, t) for m, t in zip(members, targets)}
        for target in targets:
            for name in self.names(folder).get(stem_key(target.name), ()):
                if os.path.normcase(folder / name) in ours:
                    continue
                if name not in by_name or not same_file(by_name[name][0]["path"], by_name[name][1]):
                    return False  # that stem belongs to a different shot
        return True


class App:
    def __init__(self, phone, default_dest=None):
        self.phone = phone
        self.default_dest = str(default_dest or (
            Path(tempfile.gettempdir()) / "iphone-importer-demo" if phone.demo else Path.home() / "iPhone Import"))
        self.jobs = {}
        self.lock = threading.Lock()        # job table
        self.phone_lock = threading.Lock()  # one phone process at a time
        self.current = None
        self.cached = None  # (time, phone, message)
        self.margin = 2 * GB

    def status(self):
        def reply(state, message):
            return {"phone": state, "message": message, "demo": self.phone.demo, "default_dest": self.default_dest}

        if self.current and self.current.data["state"] == "running":
            return reply("busy", "A scan or copy is running.")
        if self.cached and time.monotonic() - self.cached[0] < 4:
            return reply(*self.cached[1:])
        if not self.phone_lock.acquire(blocking=False):
            return reply(*(self.cached[1:] if self.cached else ("busy", "Checking the iPhone.")))
        try:
            state, message = "ready", "iPhone is ready."
            try:
                for _ in self.phone.events("status", {}):
                    pass
            except PhoneError as e:
                state, message = ("locked" if e.state == "failed" else e.state), str(e)
            self.cached = (time.monotonic(), state, message)
            return reply(state, message)
        finally:
            self.phone_lock.release()

    def start_job(self, job, target):
        with self.lock:
            if self.current and self.current.data["state"] == "running":
                raise ApiError(409, "Another scan or copy is already running.")
            self.current = self.jobs[job.data["id"]] = job
        threading.Thread(target=self.run_job, args=(job, target), daemon=True).start()
        return {"job_id": job.data["id"]}

    def run_job(self, job, target):
        state = "failed"
        try:
            target(job)
            state = "done"
        except Cancelled:
            state, job.data["message"] = "cancelled", "Cancelled. Run it again to carry on where it stopped."
        except (PhoneError, ApiError) as e:
            job.data["message"] = str(e)
        except Exception as e:
            job.data["message"] = f"Unexpected error: {e}"
            sys.excepthook(*sys.exc_info())
        finally:
            self.cached = None
            job.data.update(bytes_per_s=0, eta_s=None)
            job.data["state"] = state  # last, so a finished job is complete

    # ---- scan

    def scan(self, body):
        start, end = parse_day(body.get("start")), parse_day(body.get("end"))
        if start > end:
            raise ApiError(400, "The start date is after the end date.")
        job = Job("scan")
        job.private.update(start=start.isoformat(), end=end.isoformat())
        return self.start_job(job, lambda j: self.run_scan(j, start, end))

    def run_scan(self, job, start, end):
        d, files = job.data, []
        d["message"] = "Connecting to the iPhone"
        with self.phone_lock:  # waits for a status check that is still running
            data = {"start": start.isoformat(), "end": end.isoformat(),
                    "first_month": f"{start - timedelta(days=1):%Y%m}", "last_month": f"{end + timedelta(days=1):%Y%m}"}
            for ev in self.phone.events("list", data, job.cancel):
                if ev["event"] == "folder":
                    d["message"] = f"Listing {ev['name']}"
                elif ev["event"] == "file":
                    files.append({k: ev.get(k, "") for k in ("folder", "name", "size", "modified", "created")})
                    d["files_done"] = len(files)
        picked = select_files(files, start, end)
        by_day, by_type = {}, {}
        for f in picked:
            for table, key in ((by_day, f["day"]), (by_type, os.path.splitext(f["name"])[1][1:].upper() or "OTHER")):
                if key:
                    row = table.setdefault(key, [0, 0])
                    row[0] += 1
                    row[1] += f["size"]
        total = sum(f["size"] for f in picked)
        job.private["files"] = picked
        d.update(phase="done", files_total=len(picked), files_done=len(picked), bytes_total=total, bytes_done=total,
                 message=f"Found {len(picked)} files.",
                 result={"files": len(picked), "bytes": total, "free_bytes": free_bytes(self.default_dest),
                         "by_day": [{"day": k, "files": v[0], "bytes": v[1]} for k, v in sorted(by_day.items())],
                         "by_type": [{"type": k, "files": v[0], "bytes": v[1]} for k, v in sorted(by_type.items())]})

    # ---- copy

    def copy(self, body):
        scan = self.jobs.get(body.get("scan_id")) if isinstance(body.get("scan_id"), str) else None
        if not scan or scan.data["kind"] != "scan" or scan.data["state"] != "done":
            raise ApiError(400, "Scan first, then copy.")
        raw = body.get("dest")
        raw = raw.strip() if isinstance(raw, str) else ""
        if not raw or "\0" in raw or not os.path.isabs(raw) or not os.path.splitdrive(raw)[0]:
            raise ApiError(400, "Choose a full folder path, such as C:\\Users\\you\\Photos.")
        dest = Path(os.path.abspath(raw))
        if dest.exists() and not dest.is_dir():
            raise ApiError(400, "That path is a file, not a folder.")
        files = scan.private["files"]
        total = sum(f["size"] for f in files)
        try:
            free = free_bytes(dest)
        except OSError:
            raise ApiError(400, "That drive is not available.")
        if free < total + self.margin:
            raise ApiError(400, f"Not enough free space: this needs {(total + self.margin) / GB:.1f} GB "
                                f"(the files plus 2 GB spare) and {free / GB:.1f} GB is free.")
        try:
            (dest / ".importer" / "staging").mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise ApiError(400, f"Cannot create that folder: {e.strerror}")
        job = Job("copy")
        job.private.update(dest=str(dest), start=scan.private["start"], end=scan.private["end"])
        warning = "This folder is inside OneDrive, so the files will also be uploaded." if in_onedrive(dest) else ""
        reply = self.start_job(job, lambda j: self.run_copy(j, dest, files, warning))
        return dict(reply, warning=warning) if warning else reply

    def run_copy(self, job, dest, files, warning):
        d = job.data
        staging = dest / ".importer" / "staging"
        manifest = load_manifest(dest)
        note = f" {warning}" if warning else ""
        d.update(files_total=len(files), bytes_total=sum(f["size"] for f in files))
        usable, todo, finished = [], [], 0
        for f in files:
            if not (safe_part(f["folder"]) and safe_part(f["name"])):
                d["failures"].append({"name": f["name"], "reason": "unusable file name"})
                continue
            usable.append(f)
            if is_done(dest, manifest, f) or has_size(staging / f["folder"] / f["name"], f["size"]):
                d["files_done"] += 1
                finished += f["size"]
            else:
                todo.append(f)
        d["bytes_done"] = finished

        lost = None
        if todo:
            d["message"] = "Copying from the iPhone." + note
            sizes = {(f["folder"], f["name"]): f["size"] for f in todo}
            data = {"staging": str(staging), "start": job.private["start"], "end": job.private["end"],
                    "files": [{k: f[k] for k in ("folder", "name", "size")} for f in todo]}
            began, moved = time.monotonic(), 0
            try:
                with self.phone_lock:
                    for ev in self.phone.events("copy", data, job.cancel):
                        kind, partial = ev["event"], 0
                        if kind == "start":
                            d["message"] = f"Copying {ev['name']}.{note}"
                        elif kind == "progress":
                            partial = ev.get("bytes", 0)
                        elif kind in ("ok", "fail"):
                            size = sizes.pop((ev["folder"], ev["name"]), 0)
                            d["files_done"] += 1
                            if kind == "ok":
                                moved += size
                            else:
                                d["failures"].append({"name": f"{ev['folder']}/{ev['name']}", "reason": ev["reason"]})
                        else:
                            continue
                        d["bytes_done"] = finished + moved + partial
                        rate = (moved + partial) / max(time.monotonic() - began, 0.001)
                        d["bytes_per_s"] = int(rate)
                        d["eta_s"] = int((d["bytes_total"] - d["bytes_done"]) / rate) if rate > 0 else None
            except PhoneError as e:
                lost = e  # still sort what arrived
        if job.cancel.is_set():
            raise Cancelled()

        d.update(phase="verifying", message="Checking file sizes", bytes_per_s=0, eta_s=None,
                 files_done=0, files_total=len(usable))
        listed = {x["name"] for x in d["failures"]}
        arrived = []
        for f in usable:
            path = staging / f["folder"] / f["name"]
            if is_done(dest, manifest, f):
                entry = manifest[file_key(f)]
                arrived.append(dict(f, path=str(dest / entry["path"]), placed=True, cls=entry["cls"],
                                    day=entry["day"], suffix=entry.get("suffix", 1)))
            elif has_size(path, f["size"]):
                arrived.append(dict(f, path=str(path), placed=False, cls="", day="", suffix=1))
            elif f"{f['folder']}/{f['name']}" not in listed:
                d["failures"].append({"name": f"{f['folder']}/{f['name']}",
                                      "reason": "size does not match" if path.exists() else "not copied"})
            d["files_done"] += 1
        result = self.sort(job, dest, manifest, arrived)
        d["result"] = result
        if lost:
            raise lost
        d.update(phase="done", bytes_done=result["bytes"], bytes_total=sum(f["size"] for f in files),
                 message=(f"Finished with {len(d['failures'])} failed files. Run again to retry."
                          if d["failures"] else "Finished.") + note)

    def sort(self, job, dest, manifest, arrived):
        d = job.data
        for m in arrived:
            m["ext"] = os.path.splitext(m["name"])[1].lower()
        new = [m for m in arrived if not m["placed"] and m["ext"] in classify.EXTS]
        # progress counts reading each new file's date, then placing every file
        d.update(phase="sorting", message="Reading photo dates", files_done=0, files_total=len(new) + len(arrived))
        if new:
            try:
                exe = classify.find_exiftool()
            except SystemExit:
                raise ApiError(500, "ExifTool is missing from the tool folder.")
            for i in range(0, len(new), 50):
                if job.cancel.is_set():
                    raise Cancelled()
                batch = new[i:i + 50]
                meta = classify.read_metadata(exe, [m["path"] for m in batch])
                for m in batch:
                    row = classify.classify(m["path"], meta.get(os.path.normcase(os.path.normpath(m["path"])), {}))
                    m.update(cls=row["class"], day=row["capture_time_ist"][:10])
                d["files_done"] += len(batch)

        groups = {}
        for m in arrived:
            groups.setdefault((m["folder"], stem_key(m["name"])), []).append(m)
        result = {"dest": str(dest), "camera": 0, "please_check": 0, "screenshots": 0, "outside_range": 0, "bytes": 0}
        placer = Placer(dest)
        d["message"] = "Sorting into folders"
        try:
            for count, members in enumerate(groups.values(), 1):
                if job.cancel.is_set():
                    raise Cancelled()
                category = categorise(members, job.private["start"], job.private["end"])
                split = {}
                for m in members:
                    known = m["ext"] in classify.EXTS or m["ext"] in SIDECARS
                    split.setdefault(category if known else "please_check", []).append(m)
                for name, batch in split.items():
                    try:
                        placer.place(batch, name)
                    except OSError as e:
                        d["failures"] += [{"name": f"{m['folder']}/{m['name']}",
                                           "reason": f"could not sort: {e.strerror}"} for m in batch]
                        continue
                    for m in batch:
                        manifest[file_key(m)] = {"path": os.path.relpath(m["path"], dest), "cls": m["cls"],
                                                 "day": m["day"], "suffix": m["suffix"]}
                        result[name] += 1
                        result["bytes"] += m["size"]
                d["files_done"] += len(members)
                if count % 25 == 0:
                    save_manifest(dest, manifest)
        finally:
            save_manifest(dest, manifest)
            staging = dest / ".importer" / "staging"
            for folder in [p for p in staging.iterdir() if p.is_dir()] + [staging]:
                try:
                    folder.rmdir()  # only succeeds when empty
                except OSError:
                    pass
        return result

    # ---- other

    def job(self, job_id):
        job = self.jobs.get(job_id) if isinstance(job_id, str) else None
        if not job:
            raise ApiError(404, "No such job.")
        return job

    def cancel(self, job_id):
        self.job(job_id).cancel.set()
        return {"ok": True}

    def open_folder(self, body):
        job = self.job(body.get("job_id"))
        dest = job.private.get("dest")
        if job.data["kind"] != "copy" or not dest or not os.path.isdir(dest):
            raise ApiError(400, "There is no folder to open for that job.")
        os.startfile(dest)
        return {"ok": True}


class Handler(BaseHTTPRequestHandler):
    server_version = APP_NAME
    timeout = 30

    def log_message(self, *args):
        pass

    def send_body(self, status, body, ctype):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def reply(self, data, status=200):
        self.send_body(status, json.dumps(data).encode(), "application/json")

    def handle_api(self, post):
        try:
            body = b""
            if post:
                length = self.headers.get("Content-Length", "0")
                if not re.fullmatch(r"\d{1,6}", length) or int(length) > 65536:
                    raise ApiError(413, "Request too large.")
                body = self.rfile.read(int(length))
            port = self.server.server_address[1]
            hosts = self.headers.get_all("Host") or []
            if len(hosts) != 1 or hosts[0].lower() not in (f"127.0.0.1:{port}", f"localhost:{port}"):
                raise ApiError(403, "Request refused: wrong host.")
            app, path = self.server.app, urlsplit(self.path).path
            if post:
                ctype = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
                if ctype != "application/json" or self.headers.get("X-Importer") != "1":
                    raise ApiError(403, "Request refused: missing headers.")
                try:
                    data = json.loads(body or b"{}")
                except (ValueError, RecursionError):
                    data = None
                if not isinstance(data, dict):
                    raise ApiError(400, "The request body must be a JSON object.")
                cancel = re.fullmatch(r"/api/jobs/([0-9a-f]+)/cancel", path)
                if path == "/api/scan":
                    return self.reply(app.scan(data))
                if path == "/api/copy":
                    return self.reply(app.copy(data))
                if path == "/api/open-folder":
                    return self.reply(app.open_folder(data))
                if cancel:
                    return self.reply(app.cancel(cancel[1]))
                raise ApiError(404, "Not found.")
            if path == "/api/ping":
                return self.reply({"app": APP_NAME, "demo": app.phone.demo})
            if path == "/api/status":
                return self.reply(app.status())
            job = re.fullmatch(r"/api/jobs/([0-9a-f]+)", path)
            if job:
                return self.reply(app.job(job[1]).snapshot())
            if path.startswith("/api/"):
                raise ApiError(404, "Not found.")
            self.static(path)
        except ApiError as e:
            self.reply({"error": str(e)}, e.status)
        except (ConnectionError, TimeoutError):
            pass
        except Exception as e:
            sys.excepthook(*sys.exc_info())
            self.reply({"error": f"Unexpected error: {e}"}, 500)

    def static(self, path):
        name = unquote(path).lstrip("/") or "index.html"
        if "\\" in name or ":" in name or "\0" in name:
            raise ApiError(404, "Not found.")
        target = (WEB / name).resolve()
        if not target.is_relative_to(WEB.resolve()) or not target.is_file():
            raise ApiError(404, "Not found.")
        self.send_body(200, target.read_bytes(), TYPES.get(target.suffix.lower(), "application/octet-stream"))

    def do_GET(self):
        self.handle_api(False)

    do_HEAD = do_GET

    def do_POST(self):
        self.handle_api(True)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False  # on Windows, reuse would let a second server share the port

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def make_server(app, port):
    server = Server(("127.0.0.1", port), Handler)
    server.app = app
    return server
