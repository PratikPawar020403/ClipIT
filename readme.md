i have build a tool see if its right :- # MultiClip

A 10-slot clipboard manager for Windows. Save up to 10 pieces of text
(slots 0-9), paste any of them back, combine several at once, and keep
everything after a reboot — without disturbing your normal Ctrl+C/Ctrl+V
clipboard.

## Setup

Install Python 3.9+ from python.org (check "Add to PATH" during install).
Open a terminal in this folder and install dependencies: 
pip install -r requirements.txt
Run it: 
python multiclip.py
A "MC" icon appears in your system tray (you may need to click the little ^ arrow to see hidden tray icons).
## How to use

| Action | Hotkey |
|---|---|
| Save current selection to slot N | Ctrl+Shift+N (N = 1-9, and Ctrl+Shift+0 for slot 0) |
| Paste slot N | Alt+Shift+N (and Alt+Shift+0 for slot 0) |
| Open the MultiClip window | Ctrl+Alt+M, or click the tray icon |

In the window you can view every slot, edit its text directly, delete a
slot, paste a single slot, or check several boxes and hit **"Combine
Selected → Clipboard"** to join them (one per line) onto your clipboard
so you can paste them together anywhere.

Clips are stored at %APPDATA%\MultiClip\clips.json, so they survive a
restart of the app or your PC.

To quit, right-click the tray icon and choose **Quit**.

## Running it quietly at startup (optional)

**Option A — plain Python, auto-start:**
1. Press Win+R, type shell:startup, hit Enter.
2. Create a shortcut in that folder pointing to:
   
   pythonw.exe "C:\path\to\multiclip.py"
   
   Using pythonw.exe (not python.exe) avoids a console window popping up.

**Option B — standalone .exe (no Python needed on the target machine):**
1. pip install pyinstaller
2. pyinstaller --onefile --noconsole --name MultiClip multiclip.py
3. The executable lands in dist\MultiClip.exe. Put a shortcut to it in
   the Startup folder (Win+R → shell:startup) so it launches on login.

## Notes on how "save" and "paste" work

**Save** simulates a Ctrl+C on your current selection, reads the clipboard into the chosen slot, then restores whatever was on your clipboard beforehand — so your regular copy/paste isn't disturbed.
**Paste** temporarily places the slot's text on the clipboard, sends Ctrl+V to the focused app, then restores your previous clipboard content right after.
**Combine** just copies the joined text to your clipboard — you paste it yourself with a normal Ctrl+V afterward (this keeps the app from guessing which window should receive it).
## Chrome / Edge Extension

The `chrome-extension/` folder provides a Manifest V3 browser extension that syncs with `MultiClip.py` over `http://127.0.0.1:17325` (and automatically falls back to `chrome.storage.local` when the desktop app is not running).

1. Open `chrome://extensions` (or `edge://extensions`).
2. Enable **Developer mode** (top right).
3. Click **Load unpacked** and select the `chrome-extension` folder.
4. Default extension shortcuts: `Alt+Shift+M` (open popup), `Ctrl+Shift+1` (copy selection to slot 1), `Alt+Shift+1` (paste slot 1). Chrome caps default shortcuts at 4, so bind slots `0` and `2–9` at `chrome://extensions/shortcuts` (or run `MultiClip.py` for all `0–9` system-wide).

## Known limitations

Windows only (uses global hotkeys + simulated Ctrl+C/V; tray icon behavior is Windows-specific).
Plain text only — rich formatting/images aren't captured.
Some games and elevated (Run as Administrator) apps may not respond to the simulated keystrokes unless MultiClip is also run as administrator.