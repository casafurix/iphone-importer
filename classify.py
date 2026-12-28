"""Read-only media metadata classifier.  Usage: python -I classify.py INPUT_FOLDER OUTPUT.csv"""
import csv, json, os, re, shutil, subprocess, sys, tempfile
from collections import Counter
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
VIDEO = {".mov", ".mp4"}
EXTS = VIDEO | {".heic", ".jpg", ".jpeg", ".png", ".dng"}
COLUMNS = ["path", "size", "capture_time_ist", "time_source", "make", "model", "lens_exposure",
           "software", "width", "height", "duration_s", "class", "notes"]
DATE_RE = re.compile(r"(\d{4})[:\-](\d\d)[:\-](\d\d)[ T](\d\d):(\d\d)(?::(\d\d))?(?:\.\d+)?\s*(Z|[+\-]\d\d:?\d\d)?")


def find_exiftool():
    here = os.path.dirname(os.path.abspath(__file__))
    local = os.path.join(here, "tool", "exiftool-13.71_64", "exiftool.exe")
    exe = local if os.path.isfile(local) else shutil.which("exiftool")
    if not exe:
        sys.exit("exiftool not found")
    return exe


def read_metadata(exe, files):
    out = {}
    with tempfile.TemporaryDirectory() as tmp:
        for i in range(0, len(files), 200):
            argfile = os.path.join(tmp, "args.txt")
            args = ["-charset", "filename=utf8", "-api", "LargeFileSupport=1", "-j", "-G1", "-n", "-fast"]
            with open(argfile, "w", encoding="utf-8") as f:
                f.write("\n".join(args + files[i:i + 200]) + "\n")
            run = subprocess.run([exe, "-@", argfile], capture_output=True,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            text = run.stdout.decode("utf-8", "replace")
            if text.strip():
                for rec in json.loads(text):
                    out[os.path.normcase(os.path.normpath(rec["SourceFile"]))] = rec
            print(f"read {min(i + 200, len(files))}/{len(files)}", file=sys.stderr)
    return out


def get(md, *keys):
    for k in keys:
        v = md.get(k)
        if v not in (None, ""):
            return v
    return ""


def by_name(md, name):
    """First non-empty value of a tag in any group."""
    for k, v in md.items():
        if k.split(":")[-1] == name and v not in (None, ""):
            return v
    return ""


def parse_time(value, offset="", default_tz=None):
    """Return (aware datetime, assumed_ist) or None."""
    m = DATE_RE.match(str(value).strip())
    if not m:
        return None
    y, mo, d, h, mi, s, zone = m.groups()
    zone = zone or str(offset).strip()
    assumed = False
    if zone == "Z":
        tz = timezone.utc
    elif re.fullmatch(r"[+\-]\d\d:?\d\d", zone):
        z = zone.replace(":", "")
        tz = timezone((-1 if z[0] == "-" else 1) * timedelta(hours=int(z[1:3]), minutes=int(z[3:])))
    elif default_tz:
        tz = default_tz
    else:
        tz, assumed = IST, True
    try:
        return datetime(int(y), int(mo), int(d), int(h), int(mi), int(s or 0), tzinfo=tz), assumed
    except (ValueError, OverflowError):
        return None


def capture_time(md, is_video, notes):
    if is_video:
        candidates = [  # (label, value, offset, zone to use when none is written)
            ("Keys:CreationDate", get(md, "Keys:CreationDate"), "", None),
            ("UserData:DateTimeOriginal", get(md, "UserData:DateTimeOriginal"), "", None),
            ("QuickTime:CreateDate (UTC)", get(md, "QuickTime:CreateDate"), "", timezone.utc),
        ]
    else:
        candidates = [
            ("EXIF:DateTimeOriginal", get(md, "ExifIFD:DateTimeOriginal", "IFD0:DateTimeOriginal"),
             get(md, "ExifIFD:OffsetTimeOriginal"), None),
            ("EXIF:CreateDate", get(md, "ExifIFD:CreateDate"), get(md, "ExifIFD:OffsetTimeDigitized"), None),
            ("XMP:DateTimeOriginal", get(md, "XMP-exif:DateTimeOriginal"), "", None),
            ("XMP:DateCreated", get(md, "XMP-photoshop:DateCreated"), "", None),
            ("XMP:CreateDate", get(md, "XMP-xmp:CreateDate"), "", None),
            ("PNG:CreationTime", get(md, "PNG:CreationTime"), "", None),
        ]
    for label, value, offset, default_tz in candidates:
        parsed = parse_time(value, offset, default_tz) if value else None
        if parsed:
            dt, assumed = parsed
            if assumed:
                notes.append("time has no zone; assumed IST")
            if label.startswith("QuickTime"):
                notes.append("time from container CreateDate; may be export/re-encode time, not capture")
            return dt.astimezone(IST).strftime("%Y-%m-%d %H:%M:%S+05:30"), label
    return "", ""


def classify(path, md):
    ext = os.path.splitext(path)[1].lower()
    name = os.path.basename(path)
    is_video = ext in VIDEO
    notes = []
    if not md or md.get("ExifTool:Error"):
        notes.append("metadata read error: " + str(md.get("ExifTool:Error", "no output") if md else "no output"))
    elif md.get("File:FileType") not in ("JPEG", "PNG", "HEIC", "HEIF", "MOV", "MP4", "DNG", "TIFF", "M4V"):
        notes.append(f"content does not look like the extension (detected {md.get('File:FileType')})")
    if md.get("ExifTool:Warning"):
        notes.append("exiftool warning: " + str(md["ExifTool:Warning"]))
    if is_video:
        make = get(md, "Keys:Make", "UserData:Make") or by_name(md, "Make")
        model = get(md, "Keys:Model", "UserData:Model") or by_name(md, "Model")
        software = get(md, "Keys:Software", "UserData:Software") or by_name(md, "Software")
    else:
        make = get(md, "IFD0:Make") or by_name(md, "Make")
        model = get(md, "IFD0:Model") or by_name(md, "Model")
        software = get(md, "IFD0:Software", "XMP-xmp:CreatorTool", "PNG:Software")
    make, model, software = (str(x).strip() for x in (make, model, software))
    lens = any(by_name(md, t) != "" for t in
               ("LensModel", "CameraLensModel", "ExposureTime", "FNumber", "ISO", "FocalLength",
                "CameraFocalLength35mmEquivalent"))
    when, source = capture_time(md, is_video, notes)

    size = str(get(md, "Composite:ImageSize")).replace("x", " ").split()
    width, height = size if len(size) == 2 else ("", "")
    duration = get(md, "QuickTime:Duration") if is_video else ""
    if isinstance(duration, (int, float)):
        duration = round(duration, 2)

    comment = " ".join(str(by_name(md, t)) for t in ("UserComment", "Description", "Comment"))
    recording = None
    if is_video:
        if "replaykit" in str(by_name(md, "Author")).lower():
            recording = "screen recording: author=ReplayKitRecording"
        elif re.match(r"(RPReplay_|ScreenRecording_|Screen Recording )", name, re.I):
            recording = "screen recording: identified by filename only"
    iphone = make.lower() == "apple" and model.lower().startswith("iphone")

    if recording:
        cls = "screenshot"
        notes.append(recording)
    elif not is_video and re.search(r"\bscreen ?shot\b", comment, re.I):
        cls = "screenshot"
        notes.append("screenshot tag in metadata")
    elif iphone:
        cls = "camera"
        if not lens and not is_video:
            notes.append("iPhone make/model but no lens/exposure data; check (edited or saved by an app?)")
    elif ext == ".png" and not (make or model or lens):
        cls = "screenshot"
        notes.append("PNG without camera data (rule only; could also be a download or received image)")
    else:
        cls = "unknown"
        if make or model:
            notes.append("camera data is not from an iPhone")
        else:
            notes.append("no camera make/model")

    if re.search(r"-WA\d{3,}", name, re.I):
        notes.append("WhatsApp-style filename (does not show who shot it)")
    if "whatsapp" in (software + " " + path).lower():
        notes.append("'WhatsApp' in path or software")
    if cls == "unknown":
        if lens:
            notes.append("has lens/exposure data")
        if by_name(md, "GPSLatitude") != "":
            notes.append("has GPS")
        if not when:
            notes.append("no capture time in metadata")
        mtime = datetime.fromtimestamp(os.path.getmtime(path), IST)
        notes.append(f"file modified {mtime:%Y-%m-%d %H:%M} IST (not capture time)")
    return dict(zip(COLUMNS, [path, os.path.getsize(path), when, source, make, model,
                              "yes" if lens else "no", software, width, height, duration,
                              cls, "; ".join(notes)]))


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    root, out = os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2])
    if not os.path.isdir(root):
        sys.exit("input folder not found: " + root)
    if not out.lower().endswith(".csv"):
        sys.exit("output must end in .csv")
    if os.path.normcase(out).startswith(os.path.normcase(os.path.join(root, ""))):
        sys.exit("output CSV must be outside the input folder")

    def fail(err):
        print("WARNING: cannot list", err.filename, file=sys.stderr)

    files, skipped = [], Counter()
    for folder, _, names in os.walk(root, onerror=fail):
        for n in names:
            ext = os.path.splitext(n)[1].lower()
            if ext in EXTS:
                files.append(os.path.join(folder, n))
            else:
                skipped[ext or "(none)"] += 1
    files.sort()
    meta = read_metadata(find_exiftool(), files)
    rows = [classify(p, meta.get(os.path.normcase(os.path.normpath(p)), {})) for p in files]

    stills = {os.path.splitext(os.path.normcase(p))[0]: r for p, r in zip(files, rows)
              if os.path.splitext(p)[1].lower() in (".heic", ".jpg", ".jpeg")}
    for p, r in zip(files, rows):
        stem, ext = os.path.splitext(os.path.normcase(p))
        if ext == ".mov" and stem in stills:
            r["notes"] = "; ".join(filter(None, [r["notes"], "same name as a photo (likely Live Photo video), photo class=" + stills[stem]["class"]]))

    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, COLUMNS)
        w.writeheader()
        w.writerows(rows)
    print(f"{len(rows)} files -> {out}")
    print("classes:", dict(Counter(r["class"] for r in rows)))
    if skipped:
        print("skipped (other extensions):", dict(skipped))


if __name__ == "__main__":
    main()
