"""Run from the project folder:  python -m unittest discover -s tests -v
Uses the demo phone only; never touches a real one."""
import http.client, json, re, shutil, sys, tempfile, threading, time, unittest
from datetime import date
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server


def spec(name, kind="photo", time_utc="2026-12-20T06:00:00", folder="202612_a", pad=100, listed=None):
    return {"folder": folder, "name": name, "kind": kind, "time": time_utc, "pad": pad, "listed": listed}


class Base(unittest.TestCase):
    catalog = [spec("IMG_1.HEIC")]

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.phone = server.Phone(demo=True, demo_delay=0)
        self.phone.demo_catalog = list(self.catalog)
        self.app = server.App(self.phone, default_dest=self.tmp / "default")
        self.app.margin = 0
        self.dest = self.tmp / "Mumbai & Goa [test] é"
        self.http = server.make_server(self.app, 0)
        self.port = self.http.server_address[1]
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        self.addCleanup(self.stop_jobs)

    def stop_jobs(self):
        for job in list(self.app.jobs.values()):
            job.cancel.set()
            self.finish(job.data["id"])

    def request(self, method, path, body=None, headers=None, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        self.addCleanup(conn.close)
        head = {"Host": host or f"127.0.0.1:{self.port}"}
        if method == "POST":
            head.update({"Content-Type": "application/json", "X-Importer": "1"})
        head.update(headers or {})
        conn.request(method, path, None if body is None else json.dumps(body), head)
        response = conn.getresponse()
        raw = response.read()
        self.content_type = response.headers.get("Content-Type", "")
        return response.status, json.loads(raw) if self.content_type == "application/json" else raw

    def finish(self, job_id, timeout=30):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            data = self.app.job(job_id).snapshot()
            if data["state"] != "running":
                return data
            time.sleep(0.02)
        self.fail("job did not finish")

    def scan(self, start="2026-12-18", end="2026-12-28"):
        status, data = self.request("POST", "/api/scan", {"start": start, "end": end})
        self.assertEqual(status, 200, data)
        return self.finish(data["job_id"])

    def start_copy(self, scan):
        status, data = self.request("POST", "/api/copy", {"scan_id": scan["id"], "dest": str(self.dest)})
        self.assertEqual(status, 200, data)
        return data["job_id"]

    def copy(self, scan):
        return self.finish(self.start_copy(scan))

    def tree(self):
        return sorted(p.relative_to(self.dest).as_posix() for p in self.dest.rglob("*")
                      if p.is_file() and ".importer" not in p.parts)


class DateEdges(Base):
    # listing and metadata times are UTC; IST = UTC + 5:30
    catalog = [
        spec("IMG_1.HEIC", time_utc="2026-12-16T18:29:59"),  # 16th IST: out
        spec("IMG_2.HEIC", time_utc="2026-12-16T18:30:00"),  # 17th 00:00: out
        spec("IMG_3.HEIC", time_utc="2026-12-17T18:29:59"),  # 17th 23:59: last instant before
        spec("IMG_4.HEIC", time_utc="2026-12-17T18:30:00"),  # 18th 00:00: first instant in
        spec("IMG_5.HEIC", time_utc="2026-12-28T18:29:59"),  # 28th 23:59: last instant in
        spec("IMG_6.HEIC", time_utc="2026-12-28T18:30:00"),  # 29th 00:00: first instant after
        spec("IMG_7.HEIC", time_utc="2026-12-29T18:30:00"),  # 30th: out
        spec("IMG_8.HEIC", time_utc="2026-10-05T06:00:00", folder="202610_a"),
    ]

    def test_edges(self):
        scan = self.scan()
        self.assertEqual(scan["result"]["files"], 2)
        self.assertEqual([r["day"] for r in scan["result"]["by_day"]], ["2026-12-18", "2026-12-28"])
        done = self.copy(scan)
        self.assertEqual(done["state"], "done", done)
        self.assertEqual(self.tree(), ["IMG_4.HEIC", "IMG_5.HEIC"])

    def test_stem_key(self):
        self.assertEqual({server.stem_key(n) for n in ("IMG_2086.HEIC", "IMG_E2086.HEIC", "IMG_A2086.DAT", "IMG_2086.AAE")},
                         {"IMG_2086"})

    def test_ist_day(self):
        self.assertEqual(server.ist_day("2026-12-31T18:30:00"), date(2027, 1, 1))
        self.assertIsNone(server.ist_day(""))

    def test_bad_dates(self):
        for body in ({"start": "2026-12-28", "end": "2026-12-18"}, {"start": "x", "end": "2026-12-18"},
                     {"start": "2026-02-30", "end": "2026-12-18"}, {"start": "0001-01-01", "end": "2026-12-18"}, {}):
            status, data = self.request("POST", "/api/scan", body)
            self.assertEqual(status, 400, body)
            self.assertIn("error", data)


class Security(Base):
    def test_host(self):
        for host in ("evil.example", "127.0.0.1", "127.0.0.1:8765", f"127.0.0.1.evil.example:{self.port}"):
            self.assertEqual(self.request("GET", "/api/ping", host=host)[0], 403, host)
        self.assertEqual(self.request("GET", "/api/ping", host=f"localhost:{self.port}")[0], 200)
        self.assertEqual(self.request("POST", "/api/scan", {}, host="evil.example")[0], 403)

    def test_post_headers(self):
        body = {"start": "2026-12-18", "end": "2026-12-28"}
        self.assertEqual(self.request("POST", "/api/scan", body, {"X-Importer": "0"})[0], 403)
        self.assertEqual(self.request("POST", "/api/scan", body, {"Content-Type": "text/plain"})[0], 403)
        self.assertEqual(self.app.jobs, {})

    def test_no_cors(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(conn.close)
        conn.request("OPTIONS", "/api/scan", headers={"Origin": "http://evil.example"})
        response = conn.getresponse()
        self.assertGreaterEqual(response.status, 400)
        self.assertIsNone(response.headers.get("Access-Control-Allow-Origin"))

    def test_traversal(self):
        web = self.tmp / "web"
        web.mkdir()
        (web / "index.html").write_text("hello")
        (self.tmp / "secret.txt").write_text("secret")
        with mock.patch.object(server, "WEB", web):
            self.assertEqual(self.request("GET", "/"), (200, b"hello"))
            for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/..%2fsecret.txt", "/..%5csecret.txt",
                         "/C:/Windows/win.ini", "//server/share/x", "/index.html::$DATA", "/%00"):
                self.assertEqual(self.request("GET", path)[0], 404, path)

    def test_dest_and_unknown_job(self):
        scan = self.scan()
        for dest in ("relative\\folder", "", "\\no-drive", 5):
            self.assertEqual(self.request("POST", "/api/copy", {"scan_id": scan["id"], "dest": dest})[0], 400, dest)
        self.assertEqual(self.request("POST", "/api/copy", {"scan_id": "nope", "dest": str(self.dest)})[0], 400)
        self.assertEqual(self.request("GET", "/api/jobs/abc123")[0], 404)
        self.assertEqual(self.request("POST", "/api/jobs/abc123/cancel", {})[0], 404)

    def test_onedrive_warning(self):
        scan = self.scan()
        _, data = self.request("POST", "/api/copy", {"scan_id": scan["id"], "dest": str(self.tmp / "OneDrive" / "x")})
        self.assertIn("OneDrive", data["warning"])
        self.assertIn("OneDrive", self.finish(data["job_id"])["message"])


class Sorting(Base):
    catalog = [
        spec("IMG_10.HEIC"), spec("IMG_10.MOV", "video"), spec("IMG_E10.JPG"), spec("IMG_10.AAE", "raw"),
        spec("IMG_11.MOV", "video"),
        spec("IMG_12.PNG", "png"),
        spec("IMG_13.MP4", "plainvideo"),
        spec("notes.xyz", "raw"),
        spec("IMG_99.AAE", "raw"),
    ]

    def test_folders(self):
        done = self.copy(self.scan())
        self.assertEqual(done["state"], "done", done)
        self.assertEqual(done["failures"], [])
        self.assertEqual(self.tree(), [
            "IMG_10.AAE", "IMG_10.HEIC", "IMG_10.MOV", "IMG_11.MOV", "IMG_E10.JPG",
            "Please check/IMG_13.MP4", "Please check/IMG_99.AAE", "Please check/notes.xyz",
            "Screenshots/IMG_12.PNG"])
        r = done["result"]
        self.assertEqual((r["camera"], r["please_check"], r["screenshots"], r["outside_range"]), (5, 3, 1, 0))
        self.assertFalse((self.dest / ".importer" / "staging").exists())


class SameName(Base):
    catalog = [spec("IMG_1.HEIC", folder="202612_a", pad=10), spec("IMG_1.MOV", "video", folder="202612_a"),
               spec("IMG_1.HEIC", folder="202612_b", pad=20), spec("IMG_1.MOV", "video", folder="202612_b", pad=300)]

    def test_suffix_keeps_pairs(self):
        done = self.copy(self.scan())
        self.assertEqual(done["state"], "done", done)
        self.assertEqual(self.tree(), ["IMG_1 (2).HEIC", "IMG_1 (2).MOV", "IMG_1.HEIC", "IMG_1.MOV"])
        first = (self.dest / "IMG_1.HEIC").read_bytes()
        self.assertEqual(self.copy(self.scan())["state"], "done")
        self.assertEqual(len(self.tree()), 4)
        self.assertEqual((self.dest / "IMG_1.HEIC").read_bytes(), first)

    def test_existing_different_file_is_kept_and_identical_is_reused(self):
        self.dest.mkdir()
        (self.dest / "IMG_1.HEIC").write_bytes(b"mine")
        self.copy(self.scan())
        self.assertEqual((self.dest / "IMG_1.HEIC").read_bytes(), b"mine")
        self.assertEqual(len(self.tree()), 5)
        shutil.rmtree(self.dest / ".importer")  # lost manifest: nothing gets duplicated
        self.copy(self.scan())
        self.assertEqual(len(self.tree()), 5)


class Resume(Base):
    catalog = [spec(f"IMG_{n}.HEIC", pad=1000 + n) for n in range(6)]

    def test_skip_finished(self):
        self.copy(self.scan())
        with mock.patch.object(self.phone, "events", wraps=self.phone.events) as events:
            done = self.copy(self.scan())
            self.assertEqual([c.args[0] for c in events.call_args_list], ["list"])
        self.assertEqual((done["state"], done["files_done"], done["result"]["camera"]), ("done", 6, 6))
        (self.dest / "IMG_3.HEIC").unlink()
        self.copy(self.scan())
        self.assertEqual(len(self.tree()), 6)

    def test_wider_range_moves_files_back(self):
        self.phone.demo_catalog = [{**s, "listed": "2026-12-22T06:00:00"} for s in self.catalog]  # captured on the 20th
        self.copy(self.scan("2026-12-21", "2026-12-28"))
        self.assertEqual(len(self.tree()), 6)
        self.assertTrue(all(p.startswith("Outside date range/") for p in self.tree()))
        self.copy(self.scan())
        self.assertEqual(self.tree(), [f"IMG_{n}.HEIC" for n in range(6)])

    def test_cancel_open_folder_then_retry_same_scan(self):
        scan = self.scan()
        self.phone.demo_delay = 0.4
        job = self.start_copy(scan)
        while self.app.job(job).data["files_done"] < 2:
            time.sleep(0.02)
        with mock.patch.object(self.phone, "events") as events:
            self.assertEqual(self.request("GET", "/api/status")[1]["phone"], "busy")
            events.assert_not_called()
        self.assertEqual(self.request("POST", "/api/scan", {"start": "2026-12-18", "end": "2026-12-28"})[0], 409)
        worker = self.phone.proc
        self.assertEqual(self.request("POST", f"/api/jobs/{job}/cancel", {})[1], {"ok": True})
        self.assertEqual(self.finish(job)["state"], "cancelled")
        self.assertIsNotNone(worker.poll())
        with mock.patch.object(server.os, "startfile", create=True) as opened:
            self.assertEqual(self.request("POST", "/api/open-folder", {"job_id": job})[0], 200)
            self.assertEqual(self.request("POST", "/api/open-folder", {"job_id": scan["id"]})[0], 400)
        opened.assert_called_once_with(str(self.dest))
        self.assertEqual(self.request("GET", f"/api/jobs/{job}")[1]["state"], "cancelled")
        self.phone.demo_delay = 0
        done = self.copy(scan)
        self.assertEqual((done["state"], len(self.tree()), done["failures"]), ("done", 6, []))

    def test_low_space(self):
        scan = self.scan()
        self.app.margin = 2 * server.GB
        with mock.patch.object(server.shutil, "disk_usage", return_value=mock.Mock(free=2 * server.GB)):
            status, data = self.request("POST", "/api/copy", {"scan_id": scan["id"], "dest": str(self.dest)})
        self.assertEqual(status, 400)
        self.assertIn("free space", data["error"])
        self.assertFalse(self.dest.exists())


class PhoneStates(Base):
    def test_status(self):
        self.assertEqual(self.request("GET", "/api/status")[1]["phone"], "ready")
        for state, timeout in (("not_connected", 25), ("locked", 1)):
            self.app.cached = None
            self.phone.demo_state, self.phone.connect_timeout = state, timeout
            data = self.request("GET", "/api/status")[1]
            self.assertEqual((data["phone"], data["demo"]), (state, True))
            self.assertIsNone(self.phone.proc)

    def test_scan_waits_for_status_probe(self):
        self.app.phone_lock.acquire()  # stands for a probe still running
        _, data = self.request("POST", "/api/scan", {"start": "2026-12-18", "end": "2026-12-28"})
        time.sleep(0.3)
        self.assertEqual(self.app.job(data["job_id"]).data["state"], "running")
        self.app.phone_lock.release()
        self.assertEqual(self.finish(data["job_id"])["state"], "done")

    def test_locked_scan_times_out(self):
        self.phone.demo_state, self.phone.connect_timeout = "locked", 1
        started = time.monotonic()
        job = self.scan()
        self.assertEqual(job["state"], "failed")
        self.assertIn("Unlock", job["message"])
        self.assertLess(time.monotonic() - started, 10)

    def test_disconnect_during_copy(self):
        scan = self.scan()
        self.phone.demo_state = "not_connected"
        job = self.copy(scan)
        self.assertEqual(job["state"], "failed")
        self.assertEqual(len(job["failures"]), 1)


class EndToEnd(Base):
    """The real page files plus the calls app.js makes, on the built-in demo catalogue."""

    def test_page_to_result(self):
        self.phone.demo_catalog = None
        status, page = self.request("GET", "/")
        self.assertEqual((status, self.content_type), (200, "text/html; charset=utf-8"))
        self.assertEqual(page, (server.WEB / "index.html").read_bytes())
        for name, ctype in (("app.js", "text/javascript"), ("style.css", "text/css")):
            self.assertRegex(page.decode(), rf'(src|href)="{re.escape(name)}"')
            status, body = self.request("GET", "/" + name)
            self.assertEqual((status, self.content_type), (200, ctype + "; charset=utf-8"))
            self.assertEqual(body, (server.WEB / name).read_bytes())

        status, data = self.request("GET", "/api/status")
        self.assertEqual((status, data["phone"], data["demo"]), (200, "ready", True))
        self.assertEqual(data["default_dest"], str(self.tmp / "default"))

        _, reply = self.request("POST", "/api/scan", {"start": "2026-12-18", "end": "2026-12-28"})
        self.finish(reply["job_id"])
        _, scan = self.request("GET", "/api/jobs/" + reply["job_id"])
        self.assertEqual((scan["state"], scan["kind"]), ("done", "scan"))
        self.assertLessEqual({"files", "bytes", "free_bytes", "by_day", "by_type"}, scan["result"].keys())

        _, reply = self.request("POST", "/api/copy", {"scan_id": scan["id"], "dest": data["default_dest"]})
        self.finish(reply["job_id"])
        _, copy = self.request("GET", "/api/jobs/" + reply["job_id"])
        self.assertEqual((copy["state"], copy["phase"], copy["failures"]), ("done", "done", []), copy)
        r = copy["result"]
        self.assertEqual((r["please_check"], r["screenshots"], r["outside_range"]), (1, 1, 1), r)
        self.assertEqual(r["camera"], scan["result"]["files"] - 3)
        self.assertEqual((r["bytes"], copy["files_done"]), (scan["result"]["bytes"], copy["files_total"]))
        with mock.patch.object(server.os, "startfile", create=True):
            self.assertEqual(self.request("POST", "/api/open-folder", {"job_id": copy["id"]})[0], 200)


if __name__ == "__main__":
    unittest.main()
