"""Non-destructive smoke tests for Cherry modules, safety rules, clipboard restore, and loop shutdown."""

from __future__ import annotations

import ast
import asyncio
import json
import sys
from pathlib import Path
from unittest import mock

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app_indexer
import audio_io
import config
import main
import safety
import storage
import tools


FORBIDDEN_SQL_MODULES = {
    "sqlite3",
    "sqlalchemy",
    "sqlmodel",
    "duckdb",
    "psycopg",
    "psycopg2",
    "pymysql",
    "mysql",
    "pyodbc",
    "aiosqlite",
}


def test_no_sql_imports_in_codebase() -> None:
    """Verify no SQL database imports exist anywhere in Cherry's Python files."""
    py_files = [
        p
        for p in ROOT.rglob("*.py")
        if ".venv" not in p.parts and "__pycache__" not in p.parts
    ]
    assert py_files
    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0].lower()
                    assert top not in FORBIDDEN_SQL_MODULES, f"Forbidden SQL import {alias.name} in {py_file}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".")[0].lower()
                assert top not in FORBIDDEN_SQL_MODULES, f"Forbidden SQL import {node.module} in {py_file}"


def test_storage_atomic_chat_logs_and_memory(tmp_path: Path) -> None:
    store = storage.CherryStorage(tmp_path)
    store.append_chat_turn("user", "VS Code open chey", {"lang": "tenglish"})
    store.append_chat_turn("cherry", "Opening Visual Studio Code.")
    turns = store.get_recent_turns(n=5)
    assert len(turns) == 2
    assert turns[0]["role"] == "user"
    assert turns[1]["role"] == "cherry"

    # Verify JSON file on disk in data/chat_logs/YYYY-MM-DD.json is valid JSON
    log_files = list((tmp_path / "chat_logs").glob("*.json"))
    assert len(log_files) == 1
    parsed = json.loads(log_files[0].read_text(encoding="utf-8"))
    assert isinstance(parsed, list) and len(parsed) == 2
    assert not list(tmp_path.rglob("*.tmp"))


def test_app_indexer_fuzzy_and_learned_paths(tmp_path: Path) -> None:
    store = storage.CherryStorage(tmp_path)
    store.save_app_index(
        {
            "Visual Studio Code": r"C:\Apps\Code.exe",
            "Google Chrome": r"C:\Apps\chrome.exe",
            "Spotify": r"C:\Apps\Spotify.exe",
        }
    )
    indexer = app_indexer.AppIndexer(store)
    assert indexer.match_app("vs code")[0] == "Visual Studio Code"
    assert indexer.match_app("croome")[0] == "Google Chrome"
    assert indexer.match_app("spotyfi")[0] == "Spotify"

    indexer.learn_path("my browser", r"C:\Apps\custom.exe")
    matched = indexer.match_app("my browser")
    assert matched is not None and matched[1] == r"C:\Apps\custom.exe"


def test_safety_confirmation_gate() -> None:
    assert not safety.requires_confirmation("open_app", {"name": "Calculator"})
    assert not safety.requires_confirmation("get_current_time", {})
    assert not safety.requires_confirmation("close_app", {"name": "Calculator", "window_titles": ["Calculator"]})

    assert safety.requires_confirmation("close_app", {"name": "Notepad"})
    assert safety.requires_confirmation("close_app", {"name": "Browser", "window_titles": ["*Draft - Browser"]})
    assert safety.requires_confirmation("delete_file", {"path": "C:/temp/x.txt"})
    assert safety.requires_confirmation("shutdown", {})
    assert safety.requires_confirmation("raw_shell_exec", {"cmd": "rm -rf"})


def test_tools_clipboard_restore_and_confirmation_flow(tmp_path: Path) -> None:
    store = storage.CherryStorage(tmp_path)
    dispatcher = tools.ToolDispatcher(store)

    time_res = dispatcher.execute("get_current_time", {})
    assert time_res["status"] == "ok"

    # Safety gate triggers confirm_required before closing an editor
    gate_res = dispatcher.execute("close_app", {"name": "Notepad"})
    assert gate_res["status"] == "confirm_required"
    cid = gate_res["confirmation_id"]
    cancel_res = dispatcher.execute("confirm_pending_action", {"allow": False, "confirmation_id": cid})
    assert cancel_res["status"] == "ok"
    assert "Cancelled" in cancel_res["message"]

    # Clipboard save/paste/restore verification (real Win32 clipboard if permitted, else deterministic stub)
    sentinel = "CHERRY_CLIPBOARD_ORIGINAL_12345"
    if sys.platform == "win32" and tools.set_clipboard_text(sentinel):
        original = tools.get_clipboard_text()
        try:
            with mock.patch.object(tools, "_press_combo") as mock_combo:
                res = dispatcher.execute("type_text", {"text": "Hello from Cherry"})
            assert res["status"] == "ok"
            mock_combo.assert_called_once()
            assert tools.get_clipboard_text() == sentinel
        finally:
            tools.set_clipboard_text(original)
    else:
        fake_clipboard: dict[str, str | None] = {"value": sentinel}

        def fake_get() -> str | None:
            return fake_clipboard["value"]

        def fake_set(val: str | None) -> bool:
            fake_clipboard["value"] = val
            return True

        with (
            mock.patch.object(tools, "get_clipboard_text", side_effect=fake_get),
            mock.patch.object(tools, "set_clipboard_text", side_effect=fake_set),
            mock.patch.object(tools, "_press_combo") as mock_combo,
        ):
            res = dispatcher.execute("type_text", {"text": "Hello from Cherry"})
            assert res["status"] == "ok"
            mock_combo.assert_called_once()
            assert fake_clipboard["value"] == sentinel

            # Also verify clipboard is restored even if Ctrl+V fails
            mock_combo.side_effect = RuntimeError("Simulated SendInput error")
            err_res = dispatcher.execute("type_text", {"text": "Should restore"})
            assert err_res["status"] == "error"
            assert fake_clipboard["value"] == sentinel


def test_audio_echo_guard_and_virtual_filter() -> None:
    assert audio_io._is_virtual_device("Stereo Mix (Realtek Audio)")
    assert audio_io._is_virtual_device("CABLE Output (VB-Audio Virtual Cable)")
    assert audio_io._is_virtual_device("Primary Sound Capture Driver")
    assert audio_io._is_virtual_device("PC Speaker (Realtek HD Audio output with HAP)")
    assert audio_io._is_virtual_device("Microphone (NVIDIA Broadcast)")
    assert not audio_io._is_virtual_device("Microphone (Realtek(R) Audio)")
    assert not audio_io._is_virtual_device("Microphone Array (Realtek(R) Audio)")

    aio = audio_io.AudioIO(echo_guard=True, echo_duck_factor=0.1)
    loud_samples = np.full(640, 8000, dtype=np.int16)

    pcm_normal, rms_normal = aio.process_mic_frame(loud_samples)
    assert len(pcm_normal) == loud_samples.nbytes
    assert rms_normal > 0.5

    aio.muted = True
    pcm_muted, rms_muted = aio.process_mic_frame(loud_samples)
    assert pcm_muted == b"" and rms_muted == 0.0

    aio.muted = False
    aio._last_playback_ts = 1e12  # Simulate active speaker playback
    pcm_ducked, rms_ducked = aio.process_mic_frame(loud_samples)
    assert rms_ducked < rms_normal * 0.25
    assert len(pcm_ducked) == loud_samples.nbytes


def test_config_passcode_warning_and_asyncio_shutdown(tmp_path: Path) -> None:
    cfg = config.CherryConfig(data_dir=tmp_path, require_passcode=True, passcode="0000")
    assert cfg.is_passcode_insecure()

    cfg_strong = config.CherryConfig(data_dir=tmp_path, require_passcode=True, passcode="948271")
    assert not cfg_strong.is_passcode_insecure()

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    async def sleeper() -> None:
        await asyncio.sleep(60)

    loop.create_task(sleeper())
    main._shutdown_asyncio_loop(loop)
    assert loop.is_closed()


def test_nvidia_nim_reasoning_fallback(tmp_path: Path) -> None:
    cfg = config.CherryConfig(
        data_dir=tmp_path,
        gemini_api_key="",
        nvidia_nim_api_key="test-nim-key",
        nvidia_nim_model="minimax-m3.1-flash",
    )
    runtime = main.CherryRuntime(cfg, use_hud=False)

    fake_body = json.dumps(
        {"choices": [{"message": {"content": "Hello from minimax-m3.1-flash"}}]}
    ).encode("utf-8")

    class FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self) -> bytes:
            return fake_body

    with mock.patch.object(main.urllib.request, "urlopen", return_value=FakeResp()) as mock_open:
        reply = runtime.reasoning_fallback("Say hi")

    assert reply == "Hello from minimax-m3.1-flash"
    req_sent = mock_open.call_args[0][0]
    sent_payload = json.loads(req_sent.data.decode("utf-8"))
    assert sent_payload["model"] == "minimax-m3.1-flash"
    assert req_sent.headers["Authorization"] == "Bearer test-nim-key"


def test_global_hotkey_parsing_and_actions(tmp_path: Path) -> None:
    parsed_plus = main.parse_hotkey("ctrl+alt+s")
    parsed_comma = main.parse_hotkey("ctrl,alt,s")
    expected_mods = main.MOD_NOREPEAT | main.MOD_CONTROL | main.MOD_ALT
    assert parsed_plus == (expected_mods, ord("S"))
    assert parsed_comma == (expected_mods, ord("S"))
    assert main.parse_hotkey("invalid") is None

    cfg = config.CherryConfig(data_dir=tmp_path, hotkey="ctrl+alt+s", hotkey_action="sleep")
    runtime = main.CherryRuntime(cfg, use_hud=False)
    assert not runtime.sleeping
    runtime._on_hotkey_triggered()
    assert runtime.sleeping
    runtime._on_hotkey_triggered()
    assert not runtime.sleeping
