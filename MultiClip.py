"""
MultiClip — a 10-slot clipboard manager for Windows.

Hotkeys (default):
    Ctrl+Shift+1..9, Ctrl+Shift+0 -> copy the current selection into slot 1..9 / 0
    Alt+Shift+1..9, Alt+Shift+0   -> paste the contents of slot 1..9 / 0
    Ctrl+Alt+M                    -> open the MultiClip window

Runs as a system tray icon. Clips persist to disk between restarts.
"""

__version__ = "1.2.0"

import os
import sys
import json
import time
import ctypes
import threading
import tkinter as tk
from tkinter import ttk
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import keyboard
import pyperclip
import pystray
from pystray import MenuItem as item
from PIL import Image, ImageDraw, ImageTk

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
APP_NAME = "MultiClip"
NUM_SLOTS = 10  # slots 0-9
DATA_DIR = os.path.join(os.getenv("APPDATA", os.path.expanduser("~")), APP_NAME)
DATA_FILE = os.path.join(DATA_DIR, "clips.json")
COMBINE_SEPARATOR = "\n"          # how combined slots are joined

# Increase KEYPRESS_SETTLE_DELAY if paste/save misses in slow apps (e.g. heavy IDEs).
# The simulated Ctrl+V must finish before we restore the previous clipboard;
# if the target app is slow, it may read the restored (old) content instead.
KEYPRESS_SETTLE_DELAY = 0.15      # seconds to wait for the OS clipboard to update
COPY_TIMEOUT = 0.50               # max seconds to poll for Ctrl+C clipboard update
CLIPBOARD_POLL_INTERVAL = 0.01    # seconds between poll checks
CLIPBOARD_RETRIES = 5             # retry attempts for transient OpenClipboard locks
CLIPBOARD_RETRY_DELAY = 0.01      # seconds between clipboard retry attempts

OPEN_POPUP_HOTKEY = "ctrl+alt+m"
HTTP_HOST = "127.0.0.1"
HTTP_PORT = 17325

# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------
class ClipStore:
    def __init__(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        self.slots = {str(i): "" for i in range(NUM_SLOTS)}
        self._lock = threading.Lock()
        self.load()

    def load(self):
        if os.path.exists(DATA_FILE):
            try:
                with open(DATA_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                for i in range(NUM_SLOTS):
                    self.slots[str(i)] = data.get(str(i), "")
            except Exception as e:
                print(f"[MultiClip] failed to load clips: {e}")

    def save(self):
        with self._lock:
            try:
                tmp = DATA_FILE + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self.slots, f, ensure_ascii=False, indent=2)
                os.replace(tmp, DATA_FILE)
            except Exception as e:
                print(f"[MultiClip] failed to save clips: {e}")

    def set_slot(self, n, text):
        self.slots[str(n)] = text
        self.save()

    def get_slot(self, n):
        return self.slots.get(str(n), "")

    def delete_slot(self, n):
        self.slots[str(n)] = ""
        self.save()


store = ClipStore()
action_lock = threading.Lock()  # serializes hotkey actions so they don't race each other

# ---------------------------------------------------------------------------
# Clipboard helpers
# ---------------------------------------------------------------------------
def _get_clipboard_seq():
    """Return the Windows clipboard sequence number, or None if unavailable."""
    if sys.platform != "win32":
        return None
    try:
        seq = ctypes.windll.user32.GetClipboardSequenceNumber()
        return seq if seq != 0 else None
    except Exception:
        return None


def get_clipboard(strict=False):
    """Read clipboard text with retries for transient OS clipboard locks.
    If strict=True, re-raises the last exception instead of returning ''.
    """
    last_err = None
    for attempt in range(CLIPBOARD_RETRIES):
        try:
            return pyperclip.paste()
        except Exception as e:
            last_err = e
            if attempt + 1 < CLIPBOARD_RETRIES:
                time.sleep(CLIPBOARD_RETRY_DELAY)
    if strict and last_err is not None:
        raise last_err
    return ""


def set_clipboard(text, strict=False):
    """Write clipboard text with retries for transient OS clipboard locks.
    Returns True on success, False on failure (or raises if strict=True).
    """
    last_err = None
    for attempt in range(CLIPBOARD_RETRIES):
        try:
            pyperclip.copy(text)
            return True
        except Exception as e:
            last_err = e
            if attempt + 1 < CLIPBOARD_RETRIES:
                time.sleep(CLIPBOARD_RETRY_DELAY)
    print(f"[MultiClip] clipboard write failed: {last_err}", file=sys.stderr)
    if strict and last_err is not None:
        raise last_err
    return False


def _wait_for_copy(seq_before, timeout=COPY_TIMEOUT, poll_interval=CLIPBOARD_POLL_INTERVAL):
    """Poll until the pre-cleared clipboard receives non-empty text after Ctrl+C."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        seq_now = _get_clipboard_seq()
        if seq_before is None or seq_now is None or seq_now != seq_before:
            current = get_clipboard(strict=False)
            if current:
                return current
        time.sleep(poll_interval)
    seq_now = _get_clipboard_seq()
    if seq_before is None or seq_now is None or seq_now != seq_before:
        return get_clipboard(strict=False)
    return ""


def preview(text, length=50):
    t = text.replace("\n", " ").strip()
    return t[:length] + ("..." if len(t) > length else "")


# ---------------------------------------------------------------------------
# Tray notifications
# ---------------------------------------------------------------------------
tray_icon = None


def notify(title, message):
    if tray_icon:
        try:
            tray_icon.notify(message, title)
        except Exception:
            pass  # notifications are best-effort; never crash the app over one


# ---------------------------------------------------------------------------
# Hotkey actions
# ---------------------------------------------------------------------------
def save_to_slot(n):
    """Copy the current selection (via a synthetic Ctrl+C) into slot n,
    then restore whatever was in the clipboard before, so the user's
    normal clipboard is left untouched when Windows permits clipboard access.

    Returns True if the copy flow completed and the clipboard was cleanly
    restored (for direct/test callers; ignored by keyboard.add_hotkey),
    or False if aborted or if clipboard restoration failed.
    """
    if not action_lock.acquire(blocking=False):
        return False
    try:
        try:
            prev = get_clipboard(strict=True)
        except Exception:
            notify(f"Slot {n}", "Clipboard busy; could not back up clipboard")
            return False

        main_exc = None
        prep_failed = False
        saved_text = None
        restored = False
        try:
            if not set_clipboard("", strict=False):
                prep_failed = True
            else:
                seq_before = _get_clipboard_seq()

                # Release all hotkey modifiers (Ctrl+Shift+N) so they don't turn Ctrl+C into Ctrl+Shift+C
                keyboard.release("ctrl")
                keyboard.release("shift")
                keyboard.release(str(n))

                keyboard.send("ctrl+c")
                new = _wait_for_copy(seq_before)
                if new:
                    store.set_slot(n, new)
                    saved_text = new
                    refresh_popup_if_open()
        except BaseException as exc:
            main_exc = exc
            raise
        finally:
            restored = set_clipboard(prev, strict=False)
            if not restored:
                msg = "Clipboard restoration failed after exhausting retries."
                print(f"[MultiClip] {msg}", file=sys.stderr)
                if main_exc is not None and hasattr(main_exc, "add_note"):
                    main_exc.add_note(msg)
                try:
                    if saved_text is not None:
                        notify(
                            f"Saved to slot {n} (clipboard restore failed)",
                            "Slot was saved, but your previous clipboard could not be restored",
                        )
                    else:
                        notify(
                            "Clipboard restore failed",
                            "Could not restore your previous clipboard contents",
                        )
                except Exception:
                    pass
            elif main_exc is None:
                try:
                    if prep_failed:
                        notify(f"Slot {n}", "Clipboard busy; could not prepare copy")
                    elif saved_text is not None:
                        notify(f"Saved to slot {n}", preview(saved_text))
                    else:
                        notify(f"Slot {n}", "Nothing was selected")
                except Exception:
                    pass
        return bool(restored and not prep_failed)
    finally:
        action_lock.release()


def paste_from_slot(n):
    """Put slot n's content on the clipboard, send Ctrl+V, then restore
    the previous clipboard content afterward when Windows permits access.

    Note: sending synthetic Ctrl+V does not guarantee the target application
    processed the paste before restoration; if the target app is slow,
    increase KEYPRESS_SETTLE_DELAY at the top of this file.

    Returns True if the paste keystroke was sent and the clipboard was
    cleanly restored (for direct/test callers; ignored by keyboard.add_hotkey),
    or False if aborted or if clipboard restoration failed.
    """
    if not action_lock.acquire(blocking=False):
        return False
    try:
        text = store.get_slot(n)
        if not text:
            notify(f"Slot {n} is empty", "Nothing to paste")
            return False

        try:
            prev = get_clipboard(strict=True)
        except Exception:
            notify(f"Slot {n}", "Clipboard busy; could not back up clipboard")
            return False

        main_exc = None
        prep_failed = False
        paste_sent = False
        restored = False
        try:
            if not set_clipboard(text, strict=False):
                prep_failed = True
            else:
                time.sleep(0.05)

                # Release the keys you're holding so they don't interfere with Ctrl+V
                keyboard.release("alt")
                keyboard.release("shift")
                keyboard.release(str(n))

                keyboard.send("ctrl+v")
                paste_sent = True
                time.sleep(KEYPRESS_SETTLE_DELAY)
        except BaseException as exc:
            main_exc = exc
            raise
        finally:
            restored = set_clipboard(prev, strict=False)
            if not restored:
                msg = "Clipboard restoration failed after exhausting retries."
                print(f"[MultiClip] {msg}", file=sys.stderr)
                if main_exc is not None and hasattr(main_exc, "add_note"):
                    main_exc.add_note(msg)
                try:
                    if paste_sent:
                        notify(
                            f"Pasted slot {n} (clipboard restore failed)",
                            "Paste keystroke was sent, but your previous clipboard could not be restored",
                        )
                    else:
                        notify(
                            "Clipboard restore failed",
                            "Could not restore your previous clipboard contents",
                        )
                except Exception:
                    pass
            elif main_exc is None:
                try:
                    if prep_failed:
                        notify(f"Slot {n}", "Clipboard busy; could not stage slot for paste")
                    elif paste_sent:
                        notify(f"Pasted slot {n}", preview(text))
                except Exception:
                    pass
        return bool(restored and not prep_failed and paste_sent)
    finally:
        action_lock.release()


# ---------------------------------------------------------------------------
# GUI popup
# ---------------------------------------------------------------------------
popup_window = None
_popup_opening = False           # FIX: guard against double-spawn during close
_popup_refresh_fns = []


def refresh_popup_if_open():
    win = popup_window
    if win is None:
        return
    for fn in list(_popup_refresh_fns):
        try:
            win.after(0, fn)
        except Exception:
            pass


def _slot_meta(text):
    if not text:
        return "Empty"
    lines = text.count("\n") + 1
    return f"{len(text)} chars · {lines} line{'s' if lines != 1 else ''}"


def open_popup():
    """Run the Tk mainloop for the MultiClip window.
    Must only ever be called from a single dedicated thread.
    """
    global popup_window, _popup_opening

    root = tk.Tk()
    popup_window = root
    _popup_opening = False       # window is now open; clear the spawn guard

    root.title(f"MultiClip v{__version__}")
    root.geometry("680x560")
    root.minsize(640, 420)
    root.attributes("-topmost", True)
    try:
        root._icon_photo = ImageTk.PhotoImage(make_icon_image(64))
        root.iconphoto(True, root._icon_photo)
    except Exception:
        pass

    outer = ttk.Frame(root, padding=10)
    outer.pack(fill="both", expand=True)

    ttk.Label(outer, text="MultiClip — Slots 0-9", font=("Segoe UI", 12, "bold")).pack(
        anchor="w", pady=(0, 4)
    )
    ttk.Label(
        outer,
        text="Ctrl+Shift+1-9/0 save · Alt+Shift+1-9/0 paste · edits auto-save · Esc closes",
        foreground="#666666",
    ).pack(anchor="w", pady=(0, 8))

    list_container = ttk.Frame(outer)
    list_container.pack(fill="both", expand=True)

    canvas = tk.Canvas(list_container, highlightthickness=0)
    scrollbar = ttk.Scrollbar(list_container, orient="vertical", command=canvas.yview)
    scroll_frame = ttk.Frame(canvas)
    scroll_window = canvas.create_window((0, 0), window=scroll_frame, anchor="nw")

    scroll_frame.bind(
        "<Configure>",
        lambda e: canvas.configure(scrollregion=canvas.bbox("all"))
    )
    canvas.bind(
        "<Configure>",
        lambda e: canvas.itemconfigure(scroll_window, width=e.width)
    )
    canvas.configure(yscrollcommand=scrollbar.set)
    canvas.pack(side="left", fill="both", expand=True)
    scrollbar.pack(side="right", fill="y")

    def _on_mousewheel(event):
        canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    root.bind("<MouseWheel>", _on_mousewheel)

    check_vars = {}
    text_widgets = {}
    meta_labels = {}
    status_var = tk.StringVar(value=f"API listening on http://{HTTP_HOST}:{HTTP_PORT}")

    def set_status(msg):
        status_var.set(msg)

    def refresh_row(n):
        current = store.get_slot(n)
        text_widgets[n].delete("1.0", tk.END)
        text_widgets[n].insert(tk.END, current)
        meta_labels[n].configure(text=_slot_meta(current))

    def refresh_all():
        for i in range(NUM_SLOTS):
            refresh_row(i)

    _popup_refresh_fns.append(refresh_all)

    def do_save_edit(n, show_status=True):
        # tk.Text.get("1.0", tk.END) always appends a trailing newline — strip it.
        content = text_widgets[n].get("1.0", tk.END).rstrip("\n")
        if content != store.get_slot(n):
            store.set_slot(n, content)
            meta_labels[n].configure(text=_slot_meta(content))
            if show_status:
                set_status(f"Saved Slot {n}")

    def do_copy(n):
        do_save_edit(n, show_status=False)
        content = store.get_slot(n)
        if not content:
            set_status(f"Slot {n} is empty")
            return
        if set_clipboard(content):
            set_status(f"Copied Slot {n} to clipboard")
        else:
            set_status(f"Clipboard busy; could not copy Slot {n}")

    def do_delete(n):
        store.delete_slot(n)
        refresh_row(n)
        set_status(f"Cleared Slot {n}")

    def do_paste(n):
        do_save_edit(n, show_status=False)
        if not store.get_slot(n):
            set_status(f"Slot {n} is empty")
            return
        # Hide popup so the previously focused app regains focus before Ctrl+V
        root.withdraw()
        def _run_paste():
            paste_from_slot(n)
        root.after(120, lambda: threading.Thread(target=_run_paste, daemon=True).start())

    for i in range(NUM_SLOTS):
        row = ttk.Frame(scroll_frame, padding=6, relief="groove")
        row.pack(fill="x", pady=3, padx=2)
        row.columnconfigure(2, weight=1)

        var = tk.BooleanVar()
        check_vars[i] = var
        ttk.Checkbutton(row, variable=var).grid(row=0, column=0, rowspan=2, padx=(0, 6))

        label_col = ttk.Frame(row)
        label_col.grid(row=0, column=1, rowspan=2, sticky="nw", padx=(0, 6))
        ttk.Label(label_col, text=f"Slot {i}", width=7, font=("Segoe UI", 9, "bold")).pack(
            anchor="w"
        )
        meta = ttk.Label(
            label_col,
            text=_slot_meta(store.get_slot(i)),
            foreground="#666666",
            font=("Segoe UI", 7),
        )
        meta.pack(anchor="w")
        meta_labels[i] = meta

        txt = tk.Text(row, height=2, wrap="word")
        txt.insert(tk.END, store.get_slot(i))
        txt.grid(row=0, column=2, rowspan=2, sticky="ew", padx=6)
        txt.bind("<FocusOut>", lambda e, n=i: do_save_edit(n))
        txt.bind("<KeyRelease>", lambda e, n=i: meta_labels[n].configure(
            text=_slot_meta(text_widgets[n].get("1.0", tk.END).rstrip("\n"))
        ))
        text_widgets[i] = txt

        btns = ttk.Frame(row)
        btns.grid(row=0, column=3, rowspan=2, padx=(6, 0))
        top_btns = ttk.Frame(btns)
        top_btns.pack(fill="x", pady=(0, 2))
        ttk.Button(top_btns, text="Paste", width=7, command=lambda n=i: do_paste(n)).pack(side="left", padx=(0, 2))
        ttk.Button(top_btns, text="Copy", width=7, command=lambda n=i: do_copy(n)).pack(side="left")
        ttk.Button(btns, text="Clear", width=15, command=lambda n=i: do_delete(n)).pack(fill="x")

    def combine_selected():
        for i in range(NUM_SLOTS):
            do_save_edit(i, show_status=False)
        selected = [i for i in range(NUM_SLOTS) if check_vars[i].get()]
        if not selected:
            set_status("Select at least one slot checkbox to combine")
            return
        parts = [store.get_slot(i) for i in selected if store.get_slot(i)]
        if not parts:
            set_status("Selected slots are empty")
            return
        combined = COMBINE_SEPARATOR.join(parts)
        if set_clipboard(combined):
            set_status(f"Combined {len(parts)} slot(s) → clipboard")
        else:
            set_status("Clipboard busy; combine failed")

    def uncheck_all():
        for var in check_vars.values():
            var.set(False)
        set_status("Unchecked all slots")

    bottom = ttk.Frame(outer, padding=(0, 8, 0, 0))
    bottom.pack(fill="x")
    ttk.Button(bottom, text="Combine Selected → Clipboard", command=combine_selected).pack(
        side="left"
    )
    ttk.Button(bottom, text="Uncheck All", command=uncheck_all).pack(side="left", padx=(6, 0))
    ttk.Button(bottom, text="Close", command=lambda: on_close()).pack(side="right")

    ttk.Label(outer, textvariable=status_var, foreground="#444444", font=("Segoe UI", 8)).pack(
        anchor="w", pady=(6, 0)
    )

    def on_close():
        """Tear down the window cleanly.
        FIX: deregister the refresh callback BEFORE nulling popup_window,
        so that show_popup_threadsafe cannot spawn a second thread in the
        narrow window between popup_window = None and root.destroy().
        """
        global popup_window
        if refresh_all in _popup_refresh_fns:
            _popup_refresh_fns.remove(refresh_all)
        popup_window = None      # clear before destroy so tray double-click works immediately
        root.destroy()

    root.bind("<Escape>", lambda e: on_close())
    root.protocol("WM_DELETE_WINDOW", on_close)
    root.mainloop()

    # Mainloop has exited (destroy was called); ensure state is fully cleared.
    popup_window = None
    _popup_opening = False


def show_popup_threadsafe():
    """Open the MultiClip window, or bring it to the front if already open.

    FIX: uses _popup_opening flag to prevent a second thread being spawned
    in the gap between on_close() setting popup_window=None and
    root.destroy() completing.
    """
    global _popup_opening

    win = popup_window
    if win is not None:
        # Window already exists — schedule raise on Tk's own thread.
        def _bring_to_front():
            try:
                win.deiconify()
                win.lift()
                win.focus_force()
            except Exception:
                pass
        try:
            win.after(0, _bring_to_front)
        except Exception:
            pass
        return

    if _popup_opening:
        # A thread has been spawned but Tk hasn't finished initialising yet.
        return

    _popup_opening = True
    threading.Thread(target=open_popup, daemon=True).start()


# ---------------------------------------------------------------------------
# Hotkey registration
# ---------------------------------------------------------------------------
def register_hotkeys():
    for i in range(1, 10):
        keyboard.add_hotkey(f"ctrl+shift+{i}", lambda n=i: save_to_slot(n), suppress=True)
        keyboard.add_hotkey(f"alt+shift+{i}", lambda n=i: paste_from_slot(n), suppress=True)
        keyboard.add_hotkey(f"ctrl+alt+{i}", lambda n=i: paste_from_slot(n), suppress=True)
    keyboard.add_hotkey("ctrl+shift+0", lambda: save_to_slot(0), suppress=True)
    keyboard.add_hotkey("alt+shift+0", lambda: paste_from_slot(0), suppress=True)
    keyboard.add_hotkey("ctrl+alt+0", lambda: paste_from_slot(0), suppress=True)
    keyboard.add_hotkey(OPEN_POPUP_HOTKEY, show_popup_threadsafe, suppress=True)


# ---------------------------------------------------------------------------
# Tray icon
# ---------------------------------------------------------------------------
def _resource_path(filename):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, filename)


def make_icon_image(size=64):
    favicon_path = _resource_path("favicon.png")
    if os.path.exists(favicon_path):
        try:
            return Image.open(favicon_path).convert("RGBA").resize(
                (size, size), Image.Resampling.LANCZOS
            )
        except Exception:
            pass
    img = Image.new("RGB", (64, 64), "#2b2b2b")
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([6, 6, 58, 58], radius=12, fill="#4a90d9")
    d.text((16, 22), "MC", fill="white")
    return img


def on_quit(icon, _item):
    icon.stop()
    os._exit(0)


def run_tray():
    global tray_icon
    menu = pystray.Menu(
        item("Open MultiClip", lambda: show_popup_threadsafe(), default=True),
        item("Quit", on_quit),
    )
    tray_icon = pystray.Icon(APP_NAME, make_icon_image(), APP_NAME, menu)
    
    # Run the tray icon in a daemon thread so the main thread can catch KeyboardInterrupt
    threading.Thread(target=tray_icon.run, daemon=True).start()


# ---------------------------------------------------------------------------
# Local HTTP bridge (for browser extension sync)
# ---------------------------------------------------------------------------
class MultiClipHTTPHandler(BaseHTTPRequestHandler):
    def _send_json(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, PUT, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def log_message(self, format, *args):
        # Suppress noisy per-request stdout logging
        pass

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, PUT, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        if self.path == "/health":
            self._send_json(200, {"ok": True, "version": __version__})
        elif self.path == "/slots":
            slots = {str(i): store.get_slot(i) for i in range(NUM_SLOTS)}
            self._send_json(200, {"slots": slots})
        else:
            self._send_json(404, {"error": "Not found"})

    def do_PUT(self):
        if self.path.startswith("/slots/"):
            slot_str = self.path[len("/slots/"):].strip("/")
            if not slot_str.isdigit() or not (0 <= int(slot_str) < NUM_SLOTS):
                self._send_json(400, {"error": "Invalid slot"})
                return
            try:
                data = self._read_json()
            except Exception:
                self._send_json(400, {"error": "Invalid JSON"})
                return
            text = str(data.get("text", ""))
            n = int(slot_str)
            store.set_slot(n, text)
            refresh_popup_if_open()
            self._send_json(200, {"ok": True, "slot": n, "text": text})
        else:
            self._send_json(404, {"error": "Not found"})

    def do_DELETE(self):
        if self.path.startswith("/slots/"):
            slot_str = self.path[len("/slots/"):].strip("/")
            if not slot_str.isdigit() or not (0 <= int(slot_str) < NUM_SLOTS):
                self._send_json(400, {"error": "Invalid slot"})
                return
            n = int(slot_str)
            store.delete_slot(n)
            refresh_popup_if_open()
            self._send_json(200, {"ok": True, "slot": n})
        else:
            self._send_json(404, {"error": "Not found"})

    def do_POST(self):
        if self.path == "/combine":
            try:
                data = self._read_json()
            except Exception:
                self._send_json(400, {"error": "Invalid JSON"})
                return
            indices = data.get("slots", [])
            parts = [
                store.get_slot(int(i))
                for i in indices
                if str(i).isdigit() and 0 <= int(i) < NUM_SLOTS and store.get_slot(int(i))
            ]
            combined = COMBINE_SEPARATOR.join(parts)
            ok = set_clipboard(combined)
            self._send_json(200, {"ok": ok, "count": len(parts), "text": combined})
        else:
            self._send_json(404, {"error": "Not found"})


def start_http_server(host=HTTP_HOST, port=HTTP_PORT):
    try:
        server = ThreadingHTTPServer((host, port), MultiClipHTTPHandler)
    except OSError as e:
        print(f"[MultiClip] HTTP bridge unavailable on {host}:{port}: {e}", file=sys.stderr)
        return None
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main():
    if sys.platform != "win32":
        print("MultiClip is built for Windows (uses ctrl+v auto-paste and tray icon).")
    register_hotkeys()
    start_http_server()
    run_tray()
    
    print("MultiClip is running. Press Ctrl+C to exit.")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("Caught Ctrl+C. Exiting...")
        if tray_icon:
            tray_icon.stop()
        os._exit(0)


if __name__ == "__main__":
    main()