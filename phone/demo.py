"""Fake phone for --demo: speaks the same JSON-lines protocol as the .ps1 workers.
Usage: python -I demo.py status|list|copy JOBFILE"""
import json, os, struct, sys, time, zlib
from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))


def send(event, **kw):
    print(json.dumps({"event": event, **kw}), flush=True)


def jpeg(when):
    """Smallest JPEG that ExifTool reads as an iPhone camera shot; `when` is an aware datetime."""
    stamp = when.astimezone(IST).strftime("%Y:%m:%d %H:%M:%S").encode() + b"\0"

    def ifd(entries, at):
        data_at = at + 2 + 12 * len(entries) + 4
        head, data = struct.pack("<H", len(entries)), b""
        for tag, kind, count, value in entries:
            if len(value) > 4:
                head += struct.pack("<HHII", tag, kind, count, data_at + len(data))
                data += value
            else:
                head += struct.pack("<HHI", tag, kind, count) + value.ljust(4, b"\0")
        return head + b"\0\0\0\0" + data

    def text(tag, value):
        return tag, 2, len(value), value

    def ifd0(exif_at):
        return ifd([text(0x10F, b"Apple\0"), text(0x110, b"iPhone 15\0"),
                    (0x8769, 4, 1, struct.pack("<I", exif_at))], 8)

    exif_at = 8 + len(ifd0(0))
    exif = ifd([(0x829A, 5, 1, struct.pack("<II", 1, 100)), text(0x9003, stamp), text(0x9011, b"+05:30\0")], exif_at)
    body = b"Exif\0\0II*\0" + struct.pack("<I", 8) + ifd0(exif_at) + exif
    return b"\xff\xd8\xff\xe1" + struct.pack(">H", len(body) + 2) + body + b"\xff\xd9"


def atom(kind, payload):
    return struct.pack(">I", len(payload) + 8) + kind + payload


def mov(when):
    """QuickTime file with iPhone Keys metadata, or with none at all when `when` is None."""
    head = atom(b"ftyp", b"qt  \0\0\0\0qt  ")
    secs = int((when - datetime(1904, 1, 1, tzinfo=timezone.utc)).total_seconds()) if when else 0
    mvhd = atom(b"mvhd", struct.pack(">IIIII", 0, secs, secs, 600, 600) + struct.pack(">IH", 0x10000, 0x100)
                + b"\0" * 70 + struct.pack(">I", 2))
    meta = b""
    if when:
        values = [("com.apple.quicktime.make", "Apple"), ("com.apple.quicktime.model", "iPhone 15"),
                  ("com.apple.quicktime.creationdate", when.astimezone(IST).strftime("%Y-%m-%dT%H:%M:%S+0530"))]
        keys = b"".join(atom(b"mdta", k.encode()) for k, _ in values)
        ilst = b"".join(atom(struct.pack(">I", n), atom(b"data", struct.pack(">II", 1, 0) + v.encode()))
                        for n, (_, v) in enumerate(values, 1))
        hdlr = atom(b"hdlr", b"\0" * 8 + b"mdta" + b"\0" * 13)
        meta = atom(b"meta", hdlr + atom(b"keys", struct.pack(">II", 0, len(values)) + keys) + atom(b"ilst", ilst))
    return head + atom(b"moov", mvhd + meta)


def png():
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\0\0\0\0")) + chunk(b"IEND", b""))


def content(spec):
    """spec: {folder, name, kind: photo|video|plainvideo|png|raw, time: UTC 'YYYY-MM-DDTHH:MM:SS', pad,
    listed: listing date if it differs from the capture time}"""
    when = datetime.fromisoformat(spec["time"]).replace(tzinfo=timezone.utc)
    kind = spec["kind"]
    if kind == "photo":
        data = jpeg(when)
    elif kind in ("video", "plainvideo"):
        data = mov(when if kind == "video" else None)
    elif kind == "png":
        data = png()
    else:
        data = f"{spec['folder']}/{spec['name']}".encode()
    pad = spec.get("pad", 0)
    if pad and kind in ("video", "plainvideo"):
        return data + atom(b"free", b"\0" * pad)
    return data + b"\0" * pad


def default_catalog(start, end):
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    span = (last - first).days + 1
    out, number = [], [1000]

    def add(day, names_kinds, hour=6):
        number[0] += 1
        for pattern, kind, pad in names_kinds:
            out.append({"folder": f"{day:%Y%m}_a", "name": pattern.format(number[0]), "kind": kind,
                        "time": f"{day:%Y-%m-%d}T{hour:02}:{number[0] % 60:02}:00", "pad": pad})

    for n in range(16):
        day = first + timedelta(days=n % span)
        add(day, [("IMG_{}.HEIC", "photo", 200_000 + n * 9000)] + ([("IMG_{}.MOV", "video", 400_000)] if n % 3 == 0 else []))
    add(first, [("IMG_{}.HEIC", "photo", 150_000), ("IMG_E{}.JPG", "photo", 140_000), ("IMG_{}.AAE", "raw", 500)])
    add(first, [("IMG_{}.MOV", "video", 2_000_000)])
    add(last, [("IMG_{}.PNG", "png", 60_000)])
    add(last, [("IMG_{}.MP4", "plainvideo", 900_000)])
    # taken the day before the range but listed inside it, like a photo saved later
    add(first - timedelta(days=1), [("IMG_{}.HEIC", "photo", 100_000)], hour=4)
    out[-1]["listed"] = f"{first:%Y-%m-%d}T06:00:00"
    return out


def main():
    mode = sys.argv[1]
    with open(sys.argv[2], encoding="utf-8") as f:
        job = json.load(f)
    state = job.get("state", "ready")
    delay = job.get("delay", 0.0)
    if state == "not_connected":
        send("not_connected")
        return
    send("device")
    if state == "locked":
        time.sleep(3600)  # like the real phone: hangs until killed
    if mode == "status":
        send("ready")
        return
    catalog = job.get("catalog") or default_catalog(job["start"], job["end"])
    if mode == "list":
        folders = sorted({s["folder"] for s in catalog})
        folders = [f for f in folders if not f[:6].isdigit() or job["first_month"] <= f[:6] <= job["last_month"]]
        send("storage", folders=len(folders))
        for s in catalog:
            if s["folder"] in folders:
                time.sleep(delay / 5)
                send("file", folder=s["folder"], name=s["name"], size=len(content(s)),
                     modified=s.get("listed") or s["time"], created=s.get("listed") or s["time"])
        send("done")
        return
    send("storage")
    by_key = {(s["folder"], s["name"]): s for s in catalog}
    for want in job["files"]:
        spec = by_key.get((want["folder"], want["name"]))
        if not spec:
            send("fail", folder=want["folder"], name=want["name"], reason="not found on the phone")
            continue
        out = os.path.join(job["staging"], want["folder"])
        os.makedirs(out, exist_ok=True)
        data = content(spec)
        send("start", folder=want["folder"], name=want["name"], size=len(data))
        with open(os.path.join(out, want["name"]), "wb") as f:
            f.write(data[:len(data) // 2])
            f.flush()
            send("progress", bytes=len(data) // 2)
            time.sleep(delay)
            f.write(data[len(data) // 2:])
        send("ok", folder=want["folder"], name=want["name"])
    send("done")


if __name__ == "__main__":
    main()
