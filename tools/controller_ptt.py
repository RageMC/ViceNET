"""Lightweight Windows XInput -> ViceNet Controller Bridge (0% VRAM, <0.1% CPU).

Best-ergonomics zero-conflict Xbox/XInput layout for GTA VI (Default & Classic):
  - DOUBLE-TAP D-Pad Left -> Toggle Talk ON / OFF hands-free (direct HTTP API + audio chirp +
                             native in-game GTA VI NOTIFY banners showing MIC LIVE, MIC OFF,
                             and the EXACT words Whisper captured!)
                             (Tap RS + D-Pad Left also works in cars without touching radio;
                              auto-stops after 15s max.)
  - TAP RS + D-Pad Up     -> Press F3 (ViceNet native controller menu, 160ms hold)
  - TAP RS + D-Pad Down   -> Press F2 (ViceNet Phone Messages, 160ms hold)

Active ONLY while GTA VI (vodka.exe) is foreground. Single-instance guarded.
"""
import ctypes
import ctypes.wintypes as wt
import json
import os
import sys
import threading
import time
import urllib.request
import winsound
from datetime import datetime
from pathlib import Path

XINPUT_GAMEPAD_DPAD_UP = 0x0001
XINPUT_GAMEPAD_DPAD_DOWN = 0x0002
XINPUT_GAMEPAD_DPAD_LEFT = 0x0004
XINPUT_GAMEPAD_RIGHT_THUMB = 0x0080

VK_F2 = 0x71
VK_F3 = 0x72

VICENET_API = "http://127.0.0.1:8080"
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
ERROR_ALREADY_EXISTS = 183
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32
MAX_MIC_OPEN_SEC = 15.0
DOUBLE_TAP_WINDOW_SEC = 0.36

LOG_PATH = Path(os.environ.get("LOCALAPPDATA", "")) / "VODKA" / "plugins" / "ViceNet" / "controller_ptt.log"


class XINPUT_GAMEPAD(ctypes.Structure):
    _fields_ = [
        ("wButtons", wt.WORD),
        ("bLeftTrigger", wt.BYTE),
        ("bRightTrigger", wt.BYTE),
        ("sThumbLX", wt.SHORT),
        ("sThumbLY", wt.SHORT),
        ("sThumbRX", wt.SHORT),
        ("sThumbRY", wt.SHORT),
    ]


class XINPUT_STATE(ctypes.Structure):
    _fields_ = [("dwPacketNumber", wt.DWORD), ("Gamepad", XINPUT_GAMEPAD)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wt.LONG),
        ("dy", wt.LONG),
        ("mouseData", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wt.WORD),
        ("wScan", wt.WORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wt.DWORD), ("u", _INPUT_UNION)]


user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32


def _log(msg: str) -> None:
    try:
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}\n")
    except Exception:
        pass


def _beep_async(freq: int, dur_ms: int = 75) -> None:
    threading.Thread(target=lambda: winsound.Beep(freq, dur_ms), daemon=True).start()


def _notify_async(text: str) -> None:
    def _send():
        try:
            body = json.dumps({"text": text}).encode("utf-8")
            req = urllib.request.Request(
                f"{VICENET_API}/api/v1/notify",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=2.0):
                pass
        except Exception:
            pass
    threading.Thread(target=_send, daemon=True).start()


def _latest_player_feed_id() -> int:
    try:
        with urllib.request.urlopen(f"{VICENET_API}/api/feed", timeout=2.0) as r:
            feed = json.loads(r.read().decode("utf-8"))
        if isinstance(feed, list):
            for item in reversed(feed):
                if isinstance(item, dict) and item.get("kind") == "player":
                    return int(item.get("id") or 0)
    except Exception:
        pass
    return 0


def _watch_whisper_transcript(prev_id: int) -> None:
    """Poll /api/feed rapidly (50ms) after mic release and display the exact words Whisper heard."""
    def _run():
        deadline = time.time() + 4.5
        while time.time() < deadline:
            time.sleep(0.05)
            try:
                with urllib.request.urlopen(f"{VICENET_API}/api/feed", timeout=2.0) as r:
                    feed = json.loads(r.read().decode("utf-8"))
                if isinstance(feed, list):
                    for item in reversed(feed):
                        if isinstance(item, dict) and item.get("kind") == "player":
                            fid = int(item.get("id") or 0)
                            if fid > prev_id:
                                txt = (item.get("text") or "").strip()
                                if txt:
                                    shown = txt if len(txt) <= 110 else txt[:107] + "..."
                                    _notify_async(f'"{shown}"')
                                    _log(f'WHISPER CAPTURED: "{shown}"')
                                    return
            except Exception:
                pass
        _notify_async("Mic: nothing heard")
        _log("WHISPER CAPTURED: <none>")
    threading.Thread(target=_run, daemon=True).start()


def _post_hotkey(name: str) -> str:
    try:
        req = urllib.request.Request(
            f"{VICENET_API}/api/v1/hotkeys/{name}",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=2.5) as r:
            return f"HTTP {r.status}"
    except Exception as ex:
        return f"ERR {ex}"


def _load_xinput():
    for dll in ("xinput1_4.dll", "xinput1_3.dll", "xinput9_1_0.dll"):
        try:
            return ctypes.windll.LoadLibrary(dll)
        except OSError:
            continue
    raise RuntimeError("No XInput DLL available")


def _single_instance() -> bool:
    kernel32.CreateMutexW(None, False, "Local\\ViceNetControllerPTT")
    return kernel32.GetLastError() != ERROR_ALREADY_EXISTS


def _is_gta_foreground() -> bool:
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return False
    pid = wt.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return False
    hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not hproc:
        return False
    try:
        buf = ctypes.create_unicode_buffer(260)
        size = wt.DWORD(260)
        if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value).lower() == "vodka.exe"
        return False
    finally:
        kernel32.CloseHandle(hproc)


def _send_key(vk: int, key_up: bool = False) -> int:
    scan = user32.MapVirtualKeyW(vk, 0)
    flags = KEYEVENTF_KEYUP if key_up else 0
    inp = INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0))
    return int(user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT)))


def _key_tap(vk: int, hold_sec: float = 0.16) -> int:
    r1 = _send_key(vk, False)
    time.sleep(hold_sec)
    r2 = _send_key(vk, True)
    return r1 + r2


def main() -> None:
    if not _single_instance():
        return
    xinput = _load_xinput()
    state = XINPUT_STATE()
    mic_open = False
    mic_opened_at = 0.0
    prev_feed_id = 0
    last_left_tap = 0.0
    last_down_tap = 0.0
    prev_left_raw = False
    prev_down_raw = False
    prev_rs_left = False
    prev_down = False
    _log("controller_ptt v18 started (2x Left=Talk, 2x Down=F3 Menu, RS+Down=F2 Phone; zero D-Pad Up phone popup)")

    def toggle_mic(now_t: float, src: str) -> None:
        nonlocal mic_open, mic_opened_at, prev_feed_id
        if not mic_open:
            mic_open = True
            mic_opened_at = now_t
            _beep_async(980, 50)
            res = _post_hotkey("record-speech-pressed")
            prev_feed_id = _latest_player_feed_id()
            _log(f"PTT TOGGLE ON ({src}) -> record-speech-pressed ({res})")
        else:
            mic_open = False
            _beep_async(560, 55)
            res = _post_hotkey("record-speech-released")
            _watch_whisper_transcript(prev_feed_id)
            _log(f"PTT TOGGLE OFF ({src}) -> record-speech-released ({res})")

    while True:
        now = time.time()
        if not _is_gta_foreground():
            if mic_open:
                _post_hotkey("record-speech-released")
                mic_open = False
            prev_left_raw = prev_down_raw = prev_rs_left = prev_down = False
            time.sleep(0.20)
            continue

        if mic_open and (now - mic_opened_at) >= MAX_MIC_OPEN_SEC:
            res = _post_hotkey("record-speech-released")
            mic_open = False
            _beep_async(560, 55)
            _watch_whisper_transcript(prev_feed_id)
            _log(f"PTT AUTO-STOP (15s) -> record-speech-released ({res})")

        buttons = 0
        for idx in range(4):
            if xinput.XInputGetState(idx, ctypes.byref(state)) == 0:
                buttons |= state.Gamepad.wButtons

        rs = bool(buttons & XINPUT_GAMEPAD_RIGHT_THUMB)
        d_left = bool(buttons & XINPUT_GAMEPAD_DPAD_LEFT)
        d_down = bool(buttons & XINPUT_GAMEPAD_DPAD_DOWN)
        want_rs_left = rs and d_left
        want_down = rs and d_down

        if d_left and not prev_left_raw and not rs:
            if (now - last_left_tap) <= DOUBLE_TAP_WINDOW_SEC:
                last_left_tap = 0.0
                toggle_mic(now, "2x D-Pad Left")
            else:
                last_left_tap = now

        if d_down and not prev_down_raw and not rs:
            if (now - last_down_tap) <= DOUBLE_TAP_WINDOW_SEC:
                last_down_tap = 0.0
                rc = _key_tap(VK_F3, 0.16)
                _log(f"2x D-Pad Down -> TAP F3 160ms (rc={rc})")
            else:
                last_down_tap = now

        if want_rs_left and not prev_rs_left:
            last_left_tap = 0.0
            toggle_mic(now, "RS+Left")

        if want_down and not prev_down:
            last_down_tap = 0.0
            rc = _key_tap(VK_F2, 0.16)
            _log(f"RS+Down -> TAP F2 160ms (rc={rc})")

        prev_left_raw = d_left
        prev_down_raw = d_down
        prev_rs_left = want_rs_left
        prev_down = want_down
        time.sleep(0.016)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
