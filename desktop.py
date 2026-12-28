"""iPhone Importer as a Windows app: the server.py engine on a private local port, shown in its own window."""
import ctypes, os, sys, threading
from pathlib import Path

if len(sys.argv) > 2 and sys.argv[1] == "--demo-worker":  # the packaged app re-runs itself as the fake phone
    import runpy
    script = str(Path(__file__).resolve().parent / "phone" / "demo.py")
    sys.argv = [script] + sys.argv[2:]
    runpy.run_path(script, run_name="__main__")
    sys.exit(0)

import webview
import server

TITLE = "iPhone Importer"
MB_YESNO, MB_WARNING, MB_ERROR, MB_DEFAULT_NO, MB_FOREGROUND, YES = 0x4, 0x30, 0x10, 0x100, 0x10000, 6
user32 = ctypes.WinDLL("user32")
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


def message(text, flags):
    return user32.MessageBoxW(None, text, TITLE, flags | MB_FOREGROUND)


class Bridge:
    """The only functions the page can call."""

    def pick_folder(self, current=""):
        start = current if isinstance(current, str) and os.path.isdir(current) else str(Path.home())
        picked = webview.windows[0].create_file_dialog(webview.FileDialog.FOLDER, directory=start)
        return picked[0] if picked else None


def main():
    demo = "--demo" in sys.argv
    kernel32.CreateMutexW(None, False, "Local\\iPhoneImporterApp" + ("Demo" if demo else ""))
    if ctypes.get_last_error() == 183:  # already open: bring it to the front
        hwnd = user32.FindWindowW(None, TITLE)
        if hwnd:
            user32.ShowWindow(hwnd, 9)
            user32.SetForegroundWindow(hwnd)
        return 0
    ctypes.WinDLL("shell32").SetCurrentProcessExplicitAppUserModelID("iPhoneImporter.App")
    app = server.App(server.Phone(demo))
    http = server.make_server(app, 0)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    window = webview.create_window(TITLE + (" (demo)" if demo else ""), f"http://127.0.0.1:{http.server_address[1]}/",
                                   js_api=Bridge(), width=780, height=880, min_size=(420, 560), background_color="#16171b")

    def closing():
        busy = [j for j in list(app.jobs.values()) if j.data["state"] == "running" and j.data["kind"] == "copy"]
        return not busy or message("A copy is still running. Stop it and close?\n\nFiles already copied are kept, and "
                                   "running it again carries on where it stopped.",
                                   MB_YESNO | MB_WARNING | MB_DEFAULT_NO) == YES

    window.events.closing += closing
    try:
        webview.start(icon=str(server.ROOT / "app.ico"))
    finally:
        for job in list(app.jobs.values()):
            job.cancel.set()
        app.phone.kill()
        http.shutdown()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        message(f"iPhone Importer could not start.\n\n{type(e).__name__}: {e}", MB_ERROR)
        raise
