# AGENTS.md — Cherry Engineering Rules & Architecture

## Overview
**Cherry** is a voice-first Windows 10/11 desktop AI assistant written in Python 3.11+ using the Gemini Live API (`google-genai`).

## Core Rules (Non-Negotiable)
1. **NO SQL / NO SQLite:**
   - Never import `sqlite3`, `sqlalchemy`, `duckdb`, or any SQL database driver.
   - All persistence MUST use lightweight local JSON files in `data/` via `storage.py`:
     - `data/chat_logs/YYYY-MM-DD.json` — daily session transcripts
     - `data/memory.json` — user preferences, learned app paths, and custom macros
     - `data/app_index.json` — cached Windows Start Menu, UWP, Registry, and executable paths
   - All JSON writes MUST be atomic (write to a `.tmp` file, flush/fsync, then `os.replace()`).

2. **Secrets & Privacy:**
   - Never commit `.env`, API keys, passcodes, `data/`, `*.log`, or `.venv/`.
   - Always keep `.env.example` free of real credentials.
   - Warn loudly on startup if `CHERRY_PASSCODE` is left at an insecure default value when passcode lock is enabled.

3. **Safe Automation & Confirmation Gate:**
   - Never execute raw LLM-generated shell commands or arbitrary `eval`/`exec`.
   - All OS actions MUST go through structured JSON-schema tools in `tools.py`.
   - Sensitive or destructive actions (closing apps with unsaved work, power commands like shutdown/restart/sleep/lock, deleting files, or unrecognized system commands) MUST pass through `safety.py` (`requires_confirmation`) and await explicit user confirmation via voice or the HUD `Allow`/`Cancel` controls.

4. **Clipboard Integrity:**
   - `type_text()` in `tools.py` MUST snapshot the user's existing clipboard before placing text on the clipboard for `Ctrl+V` pasting, and MUST always restore the previous clipboard content (in a `try...finally` block).

5. **Process & Launcher Hygiene:**
   - `toggle_cherry.py` and `Start_Stop_Cherry.bat` MUST use `data/cherry.pid` to manage Cherry's single instance.
   - Never kill unrelated `python.exe` or `pythonw.exe` processes.

6. **Windows DPI & Asyncio Cleanliness:**
   - Enable Per-Monitor DPI awareness early on Windows before querying screen geometry or clicking UI coordinates.
   - Shut down `asyncio` event loops, audio streams, and worker threads cleanly without pending-task or unclosed-transport warnings.

## Module Layout
- `main.py` — Entry point, Gemini Live WebSocket loop, Screen Vision diffing, sleep/wake & passcode state machine.
- `config.py` — `.env` configuration loader, model names, paths, and defaults.
- `audio_io.py` — 16 kHz mono mic capture, 24 kHz speaker playback, physical mic auto-selection, Echo Guard, RMS meter.
- `storage.py` — Thread-safe, atomic JSON storage (`stdlib` only).
- `app_indexer.py` — Windows Start Menu `.lnk`, Registry `App Paths`, common install folders, and UWP `Get-StartApps` indexer + fuzzy matcher.
- `tools.py` — Structured Gemini tool schemas and safe Windows automation dispatcher.
- `safety.py` — Confirmation gate for destructive or high-impact actions.
- `hud.py` — Compact, always-on-top, draggable dark/cherry-red floating HUD.
- `toggle_cherry.py` / `Start_Stop_Cherry.bat` — Single-instance PID-locked launcher/stopper.
