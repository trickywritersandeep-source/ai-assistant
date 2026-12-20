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


def test_asyncio_loop_shutdown() -> None:
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    async def sleeper() -> None:
        await asyncio.sleep(60)

    loop.create_task(sleeper())
    main._shutdown_asyncio_loop(loop)
    assert loop.is_closed()


def test_nvidia_nim_primary_and_gemini_fallback(tmp_path: Path) -> None:
    cfg = config.CherryConfig(
        data_dir=tmp_path,
        primary_provider="nvidia_nim",
        gemini_api_key="test-gemini-key",
        nvidia_nim_api_key="test-nim-key",
        nvidia_nim_model="minimaxai/minimax-m3.1-flash",
    )
    runtime = main.CherryRuntime(cfg, use_hud=False)

    fake_body = json.dumps(
        {"choices": [{"message": {"content": "<think>plan</think>Hello from minimaxai/minimax-m3.1-flash"}}]}
    ).encode("utf-8")

    class FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self) -> bytes:
            return fake_body

    # Primary NIM is tried FIRST even when gemini_api_key is configured
    with (
        mock.patch.object(main.urllib.request, "urlopen", return_value=FakeResp()) as mock_open,
        mock.patch.object(runtime, "_query_gemini_reasoning", return_value="Gemini fallback reply") as mock_gem,
    ):
        reply = runtime.reasoning_fallback("Say hi")

    assert reply == "Hello from minimaxai/minimax-m3.1-flash"
    mock_gem.assert_not_called()
    req_sent = mock_open.call_args[0][0]
    sent_payload = json.loads(req_sent.data.decode("utf-8"))
    assert sent_payload["model"] == "minimaxai/minimax-m3.1-flash"
    assert req_sent.headers["Authorization"] == "Bearer test-nim-key"

    # When primary NIM fails/times out, Gemini fallback is invoked
    with (
        mock.patch.object(main.urllib.request, "urlopen", side_effect=TimeoutError("NIM timed out")),
        mock.patch.object(runtime, "_query_gemini_reasoning", return_value="Gemini fallback reply") as mock_gem,
    ):
        fallback_reply = runtime.reasoning_fallback("Say hi")

    assert fallback_reply == "Gemini fallback reply"
    mock_gem.assert_called_once_with("Say hi")


def test_nvidia_nim_tool_calling_and_schema_conversion(tmp_path: Path) -> None:
    openai_tools = main.convert_tools_to_openai(tools.TOOL_DECLARATIONS)
    assert any(t["function"]["name"] == "open_app" for t in openai_tools)
    open_app_schema = next(t["function"]["parameters"] for t in openai_tools if t["function"]["name"] == "open_app")
    assert open_app_schema["type"] == "object"
    assert open_app_schema["properties"]["name"]["type"] == "string"

    cfg = config.CherryConfig(
        data_dir=tmp_path,
        primary_provider="nvidia_nim",
        nvidia_nim_api_key="test-nim-key",
        nvidia_nim_model="minimaxai/minimax-m3.1-flash",
    )
    runtime = main.CherryRuntime(cfg, use_hud=False)

    hop1 = {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "get_current_time", "arguments": "{}"},
                        }
                    ],
                }
            }
        ]
    }
    hop2 = {"choices": [{"message": {"role": "assistant", "content": "Checked the clock for you."}}]}

    with mock.patch.object(runtime, "_post_nvidia_nim_payload", side_effect=[hop1, hop2]) as mock_post:
        reply = runtime._query_nvidia_nim_chat([{"role": "user", "content": "What time is it?"}], use_tools=True)

    assert reply == "Checked the clock for you."
    assert mock_post.call_count == 2


def test_global_hotkey_parsing_and_actions(tmp_path: Path) -> None:
    parsed_plus = main.parse_hotkey("ctrl+alt+s")
    parsed_comma = main.parse_hotkey("ctrl,alt,s")
    expected_mods = main.MOD_NOREPEAT | main.MOD_CONTROL | main.MOD_ALT
    assert parsed_plus == (expected_mods, ord("S"))
    assert parsed_comma == (expected_mods, ord("S"))
    assert main.parse_hotkey("ctrl + alt + shift + q") == (expected_mods | main.MOD_SHIFT, ord("Q"))
    assert main.parse_hotkey("invalid") is None

    cfg = config.CherryConfig(
        data_dir=tmp_path,
        hotkey="ctrl+alt+s",
        hotkey_action="sleep",
        wake_hotkey="ctrl+alt+shift+q",
    )
    runtime = main.CherryRuntime(cfg, use_hud=False)
    assert not runtime.sleeping
    runtime._on_hotkey_triggered()
    assert runtime.sleeping
    runtime.wake_up()
    assert not runtime.sleeping
    runtime._on_hotkey_triggered()
    assert runtime.sleeping
    runtime._on_hotkey_triggered()
    assert not runtime.sleeping


def test_youtube_direct_playback_and_webapp_fallback(tmp_path: Path) -> None:
    store = storage.CherryStorage(tmp_path)
    store.save_app_index({"Notepad": r"C:\Windows\System32\notepad.exe"})
    dispatcher = tools.ToolDispatcher(store)

    # 1. open_app("YouTube") falls back to opening https://www.youtube.com
    with mock.patch.object(tools.webbrowser, "open", return_value=True) as mock_browser:
        res_app = dispatcher.execute("open_app", {"name": "YouTube"})
    assert res_app["status"] == "ok"
    assert res_app["url"] == "https://www.youtube.com"
    mock_browser.assert_called_once_with("https://www.youtube.com", new=2)

    # 2. play_youtube resolves top videoRenderer videoId and opens watch?v=...&autoplay=1
    fake_yt_html = b'<html>"videoRenderer":{"videoId":"dQw4w9WgXcQ"}</html>'

    class FakeYTResp:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self) -> bytes:
            return fake_yt_html

    with (
        mock.patch.object(tools.urllib.request, "urlopen", return_value=FakeYTResp()),
        mock.patch.object(tools.webbrowser, "open", return_value=True) as mock_browser,
    ):
        res_yt = dispatcher.execute("play_youtube", {"query": "Hoyna Hoyna song"})

    assert res_yt["status"] == "ok"
    assert res_yt["url"] == "https://www.youtube.com/watch?v=dQw4w9WgXcQ&autoplay=1"
    mock_browser.assert_called_once_with("https://www.youtube.com/watch?v=dQw4w9WgXcQ&autoplay=1", new=2)

    # 3. Fallback to search results URL if videoId lookup fails
    with (
        mock.patch.object(tools.urllib.request, "urlopen", side_effect=OSError("offline")),
        mock.patch.object(tools.webbrowser, "open", return_value=True) as mock_browser,
    ):
        res_fb = dispatcher.execute("play_youtube", {"query": "lofi beats"})

    assert res_fb["status"] == "ok"
    assert res_fb["url"] == "https://www.youtube.com/results?search_query=lofi+beats"


def test_admin_memory_screen_access_and_tab_minimize(tmp_path: Path) -> None:
    store = storage.CherryStorage(tmp_path)
    store.update_memory(user_name="Sandeep", admin_name="Sandeep")
    cfg = config.CherryConfig(data_dir=tmp_path, screen_vision=True)

    prompt = main.build_system_instruction(cfg, store)
    assert "Sandeep" in prompt

    runtime = main.CherryRuntime(cfg, use_hud=False)
    assert runtime.vision_enabled is True

    # toggle_screen_vision updates runtime state cleanly
    res_off = runtime.dispatcher.execute("toggle_screen_vision", {"enabled": False})
    assert res_off["status"] == "ok"
    assert runtime.vision_enabled is False

    res_on = runtime.dispatcher.execute("toggle_screen_vision", {"enabled": True})
    assert res_on["status"] == "ok"
    assert runtime.vision_enabled is True

    # inspect_screen captures current screen frame
    with mock.patch.object(runtime.vision, "capture_now", return_value=b"fakejpeg"):
        with mock.patch.object(runtime, "inspect_screen_now", wraps=runtime.inspect_screen_now):
            # Disable Gemini network call inside test
            runtime.cfg.gemini_api_key = ""
            res_scr = runtime.dispatcher.execute("inspect_screen", {"question": "What is open?"})
    assert res_scr["status"] == "ok"
    assert res_scr["bytes"] == len(b"fakejpeg")

    # minimize/maximize active window, app, and browser tab delegation
    assert not safety.requires_confirmation("maximize_app", {"name": "Chrome"})
    assert not safety.requires_confirmation("maximize_active_window", {})

    with mock.patch.object(
        runtime.dispatcher,
        "_set_active_window_state",
        side_effect=lambda sw_cmd, verb: {"status": "ok", "message": f"{verb} active window.", "cmd": sw_cmd},
    ) as mock_active_state:
        r1 = runtime.dispatcher.execute("minimize_app", {"name": "this tab"})
        r2 = runtime.dispatcher.execute("control_browser_tab", {"action": "minimize"})
        r3 = runtime.dispatcher.execute("maximize_app", {"name": "this window"})
        r4 = runtime.dispatcher.execute("control_browser_tab", {"action": "maximize"})
        r5 = runtime.dispatcher.execute("maximize_active_window", {})
    assert r1["cmd"] == tools.SW_MINIMIZE and r2["cmd"] == tools.SW_MINIMIZE
    assert r3["cmd"] == tools.SW_MAXIMIZE and r4["cmd"] == tools.SW_MAXIMIZE and r5["cmd"] == tools.SW_MAXIMIZE
    assert mock_active_state.call_count == 5

    # maximize_app("Chrome") matches visible window and sends SW_MAXIMIZE
    with (
        mock.patch.object(tools, "_enumerate_windows", return_value=[(101, "Google Chrome", 999)]),
        mock.patch.object(tools._user32, "ShowWindow") as mock_show,
    ):
        r_max = runtime.dispatcher.execute("maximize_app", {"name": "Chrome"})
    assert r_max["status"] == "ok"
    mock_show.assert_called_once_with(101, tools.SW_MAXIMIZE)

    # control_browser_tab sends expected keyboard shortcuts
    with mock.patch.object(tools, "_press_combo") as mock_combo:
        assert runtime.dispatcher.execute("control_browser_tab", {"action": "new_tab"})["status"] == "ok"
        assert runtime.dispatcher.execute("control_browser_tab", {"action": "next_tab"})["status"] == "ok"
        assert runtime.dispatcher.execute("control_browser_tab", {"action": "prev_tab"})["status"] == "ok"
        assert runtime.dispatcher.execute("control_browser_tab", {"action": "close_tab"})["status"] == "ok"
    assert mock_combo.call_count == 4


def test_self_shutdown_feature(tmp_path: Path) -> None:
    # Self-shutdown is safe (no confirmation), whereas OS shutdown still requires confirmation
    assert not safety.requires_confirmation("shutdown_cherry", {})
    assert safety.requires_confirmation("shutdown", {})

    assert main.CherryRuntime.is_self_shutdown_phrase("Hey Cherry, shutdown yourself")
    assert main.CherryRuntime.is_self_shutdown_phrase("close yourself now")
    assert main.CherryRuntime.is_self_shutdown_phrase("exit cherry")
    assert not main.CherryRuntime.is_self_shutdown_phrase("open youtube")

    cfg = config.CherryConfig(data_dir=tmp_path)
    with mock.patch.object(main.CherryRuntime, "request_self_shutdown") as mock_self_shutdown:
        runtime = main.CherryRuntime(cfg, use_hud=False)
        res = runtime.dispatcher.execute("shutdown_cherry", {})
    assert res["status"] == "ok"
    assert "Shutting down Cherry" in res["message"]
    mock_self_shutdown.assert_called_once()

    # Verify request_self_shutdown(delay_sec=0) triggers request_shutdown cleanly
    runtime2 = main.CherryRuntime(cfg, use_hud=False)
    assert not runtime2._stop_event.is_set()
    runtime2.request_self_shutdown(delay_sec=0)
    assert runtime2._stop_event.is_set()


def test_wake_or_start_behavior(tmp_path: Path) -> None:
    import toggle_cherry

    with (
        mock.patch.object(toggle_cherry, "DATA_DIR", tmp_path),
        mock.patch.object(toggle_cherry, "_read_pid", return_value=12345),
        mock.patch.object(toggle_cherry, "_is_cherry_pid_running", return_value=True),
    ):
        rc = toggle_cherry.wake_or_start()
        assert rc == 0
        assert (tmp_path / "wake.flag").exists()

    with (
        mock.patch.object(toggle_cherry, "_read_pid", return_value=None),
        mock.patch.object(toggle_cherry, "_start_cherry_process", return_value=0) as mock_start,
    ):
        rc2 = toggle_cherry.wake_or_start()
        assert rc2 == 0
        mock_start.assert_called_once()


def test_universal_screen_click_file_manager_and_navigation(tmp_path: Path) -> None:
    for tool_name in ("click_on_screen", "scroll_screen", "press_key_action", "open_folder"):
        assert not safety.requires_confirmation(tool_name, {})

    store = storage.CherryStorage(tmp_path)
    store.save_app_index({"Blip": r"C:\Apps\Blip.exe"})
    mock_locator = mock.Mock(return_value=(640, 360))
    dispatcher = tools.ToolDispatcher(store, screen_locator=mock_locator)

    # 1. open_app("Recycle Bin") resolves to shell:RecycleBinFolder instead of fuzzy-matching 'Blip'
    with mock.patch.object(tools.subprocess, "Popen") as mock_popen:
        res_rb = dispatcher.execute("open_app", {"name": "Recycle Bin"})
    assert res_rb["status"] == "ok"
    assert res_rb["target"] == "shell:RecycleBinFolder"
    mock_popen.assert_called_once()

    # 2. click_on_screen Stage 1: UIA hit performs double_click on folder/file
    with (
        mock.patch.object(tools, "_find_uia_element_center", return_value=(320, 240, "Downloads")),
        mock.patch.object(tools, "_click_at_pixel") as mock_click,
    ):
        res_uia = dispatcher.execute("click_on_screen", {"target": "Downloads", "click_type": "double_click"})
    assert res_uia["status"] == "ok"
    assert res_uia["method"] == "uia"
    mock_click.assert_called_once_with(320, 240, click_type="double_click")

    # 3. click_on_screen Stage 2: Vision fallback when UIA returns None
    with (
        mock.patch.object(tools, "_find_uia_element_center", return_value=None),
        mock.patch.object(tools, "_click_at_pixel") as mock_click,
    ):
        res_vis = dispatcher.execute("click_on_screen", {"target": "Sign in button", "click_type": "right_click"})
    assert res_vis["status"] == "ok"
    assert res_vis["method"] == "vision"
    mock_locator.assert_called_once_with("Sign in button")
    mock_click.assert_called_once_with(640, 360, click_type="right_click")

    # 4. scroll_screen and safe allowlisted press_key_action
    with mock.patch.object(tools, "_scroll_at_screen") as mock_scroll:
        res_scr = dispatcher.execute("scroll_screen", {"direction": "down", "amount": 5})
    assert res_scr["status"] == "ok"
    mock_scroll.assert_called_once_with("down", 5)

    with mock.patch.object(tools, "_press_combo") as mock_combo:
        res_key = dispatcher.execute("press_key_action", {"key": "alt+up"})
    assert res_key["status"] == "ok"
    mock_combo.assert_called_once_with(tools.VK_MENU, tools.VK_UP)

    res_bad_key = dispatcher.execute("press_key_action", {"key": "delete"})
    assert res_bad_key["status"] == "error"


def test_hud_adaptive_glass_theme() -> None:
    import hud

    # Dark screen backdrop -> dark-neutral frosted glass (not white) with light text
    dark = hud.compute_adaptive_glass_theme(28, 28, 28)
    assert dark["is_light"] is False
    assert dark["text_primary"] == "#F5F5F5"
    assert int(dark["bg_glass"][1:3], 16) < 90

    # Bright white screen backdrop -> light-neutral frosted glass with dark ink text
    light = hud.compute_adaptive_glass_theme(245, 245, 245)
    assert light["is_light"] is True
    assert light["text_primary"] == "#111111"
    assert int(light["bg_glass"][1:3], 16) > 210

    # Hysteresis keeps current polarity steady around mid-gray boundary
    assert hud.compute_adaptive_glass_theme(140, 140, 140, prev_is_light=True)["is_light"] is True
    assert hud.compute_adaptive_glass_theme(140, 140, 140, prev_is_light=False)["is_light"] is False

