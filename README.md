# Cherry — Windows Voice & Vision AI Assistant

Cherry is a lightweight, voice-first Windows 10/11 desktop assistant powered by the **Gemini Live API** (`gemini-4-live` with `gemini-3.8-live` fallback and `gemini-3.8-flash` reasoning fallback). It understands **English** and **Tenglish (Telugu + English code-switching)** directly from raw microphone audio, operates Windows cleanly through structured JSON-schema tools, and stores all state in atomic local JSON files (**no SQL**).

## Features
- **Real-Time Voice & Echo Guard (`audio_io.py`):** 16 kHz mono mic streaming (auto-selects physical mic, skipping virtual loopback devices) and 24 kHz speaker playback with automatic Echo Guard ducking and live mic RMS metering.
- **Floating HUD (`hud.py`):** Compact, draggable, always-on-top dark/cherry-red window with status badge, mic meter, live transcript, quick toggles (**Mute Mic**, **Echo Guard**, **Screen Vision**, **Sleep/Wake**), passcode unlock, and **Allow / Cancel** confirmation prompts.
- **Smart App Indexer (`app_indexer.py`):** Caches Start Menu shortcuts, Registry `App Paths`, common installs, and UWP/Store apps in `data/app_index.json` with fuzzy matching (`vs code`, `spotyfi`, `croome`) and user path learning (`memory.json`).
- **Safe Windows Tools (`tools.py`, `safety.py`):**
  - Open/close/minimize apps and run custom multi-step macros (`coding mode`, `study mode`).
  - Open URLs, YouTube, Spotify, media playback keys, system volume (`pycaw`), display brightness (`screen-brightness-control`), CPU/RAM/battery stats (`psutil`).
  - Clipboard-safe `Ctrl+V` typing that snapshots and restores your previous clipboard.
  - DPI-aware vision clicking (`click_ui_element`) and webpage link activation (`click_website_text`).
  - Confirmation gate before closing editors with unsaved work, deleting files, or running power commands.
- **JSON-Only Persistence (`storage.py`):** Atomic writes via `.tmp` + `os.replace()` into `data/chat_logs/YYYY-MM-DD.json`, `data/memory.json`, and `data/app_index.json`.

---

## Setup (Windows PowerShell)

1. **Create and activate a Python 3.11+ virtual environment:**
   ```powershell
   cd C:\cherry
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```

2. **Install dependencies:**
   ```powershell
   python -m pip install --upgrade pip
   python -m pip install -r requirements.txt
   ```

3. **Configure `.env`:**
   ```powershell
   Copy-Item .env.example .env
   notepad .env
   ```
   Set `GEMINI_API_KEY` to your Google Gemini API key.
   If you enable `CHERRY_REQUIRE_PASSCODE=true`, change `CHERRY_PASSCODE` from the default `0000`.

---

## Running Cherry

- **With Floating HUD (default):**
  ```powershell
  python main.py
  ```

- **Terminal-only mode (no HUD):**
  ```powershell
  python main.py --no-hud
  ```

- **One-click background Start/Stop toggle:**
  Double-click `Start_Stop_Cherry.bat` (or run `python toggle_cherry.py`).
  Uses `data/cherry.pid` so toggling stops only Cherry's process and never touches unrelated Python processes.

- **Global Keyboard Shortcut (`Ctrl+Alt+S`):**
  - While Cherry is running, press **`Ctrl+Alt+S`** anywhere on Windows to toggle **Sleep / Wake** (configurable via `CHERRY_HOTKEY` and `CHERRY_HOTKEY_ACTION=sleep|mute|stop` in `.env`).
  - Optional: to launch or stop Cherry from anywhere via a Windows Start Menu shortcut, run:
    ```powershell
    python toggle_cherry.py --install-shortcut "Ctrl+Alt+C"
    ```
    (Or pass `"Ctrl+Alt+S"` if you prefer `Ctrl+Alt+S` to start/stop Cherry instead—set `CHERRY_HOTKEY=` empty in `.env` if using the Start Menu shortcut with the same combo.)

- **Run smoke tests:**
  ```powershell
  python -m pytest -v
  ```

---

## Example Voice Commands (English & Tenglish)

| Category | English Example | Tenglish Example |
| :--- | :--- | :--- |
| **Launch Apps** | *"Open VS Code"* | *"Cherry, VS Code open chey"* |
| **Web & Media** | *"Play lo-fi beats on YouTube"* | *"YouTube lo lo-fi beats play chey"* |
| **Spotify & Playback** | *"Play A.R. Rahman on Spotify"* / *"Next track"* | *"Spotify lo Ilaiyaraaja songs pettu"* / *"Next song pettu"* |
| **Volume & Brightness** | *"Set volume to 40%"* / *"Lower brightness to 60"* | *"Volume koncham tagginchu"* / *"Brightness 60 ki pettu"* |
| **Macros** | *"Run coding mode"* | *"Coding mode start chey"* |
| **Typing & Web Click** | *"Type 'git status' here"* / *"Click Sign In"* | *"Ee text type chey"* |
| **System & Refresh** | *"How is my CPU and battery?"* / *"Refresh apps"* | *"Battery entha undi?"* / *"Apps refresh chey"* |
| **Sleep / Wake** | *"Sleep now"* ... *"Cherry"* | *"Koncham sepu sleep avvu"* / *"Sleep now"* |
