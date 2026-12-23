"""AI Control Overlay (Windows click-through perimeter glow).

Zero-dependency Python (stdlib + ctypes) overlay that shows a glowing border
and a status chip on every monitor, plus a cursor-following 'IA' tag, whenever
an AI/MCP tool is controlling the PC. Turns amber if the user moves the mouse
while the AI is using it.

Usage:
  python ai_overlay.py daemon [--color #34d399] [--port 17429] [--active]
  python ai_overlay.py on [--label "Premiere MCP"] [--timeout 120] [--color #34d399]
  python ai_overlay.py off
  python ai_overlay.py toggle
  python ai_overlay.py color #34d399
  python ai_overlay.py status
  python ai_overlay.py quit
"""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

DEFAULT_COLOR = "#34d399"  # Esmeralda
DEFAULT_LABEL = "MODO IA ATIVO"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 17429
DEFAULT_TIMEOUT = 120.0  # Auto-off safety timeout in seconds (0 disables)
CONFLICT_COLOR = "#fbbf24"
BUSY_SECONDS = 2.0  # The AI counts as using the mouse for this long after each simulated event
HOLD_SECONDS = 8.0  # Dimmed frame while the AI thinks between two actions
CAPTIONS = {"IA NO PREMIERE": "IA no Premiere", "MODO IA ATIVO": "IA ativa"}

# Sizes in pixels at 100% display scale
RIM_PX = 2
GLOW_PX = 40
GLOW_ALPHA = 0.7
GLOW_SHADE = 0.75  # Darker than the rim, so the glow also shows on white windows
SHADOW_PX = 10
CHIP_TOP_PX = 10

HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def validate_hex_color(value: str | None) -> str:
    if not value or not isinstance(value, str):
        raise ValueError("Cor invalida: informe um codigo hex #RRGGBB.")
    color = value.strip()
    if not HEX_RE.match(color):
        raise ValueError(f"Cor invalida '{value}': use o formato #RRGGBB.")
    return color.lower()


def contrast_text(hex_color: str) -> str:
    c = hex_color.lstrip("#")
    r = int(c[0:2], 16)
    g = int(c[2:4], 16)
    b = int(c[4:6], 16)
    lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255.0
    return "#0b0f19" if lum > 0.56 else "#ffffff"


class OverlayState:
    """Thread-safe shared state between the HTTP server and tkinter UI loop."""

    def __init__(
        self,
        *,
        active: bool = False,
        color: str = DEFAULT_COLOR,
        label: str = DEFAULT_LABEL,
        show_cursor_tag: bool = True,
        default_timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self._lock = threading.Lock()
        self.active = active
        self.color = validate_hex_color(color)
        self.label = label
        self.show_cursor_tag = show_cursor_tag
        self.default_timeout = default_timeout
        self.expires_at: float | None = (
            time.monotonic() + default_timeout
            if active and default_timeout > 0
            else None
        )
        self.should_quit = False
        self.version = 0
        self.automation_until = 0.0
        self.busy_until = 0.0
        self.conflict_until = 0.0
        self.touch_start = self.last_touch = 0.0

    def automation(self, busy: float = BUSY_SECONDS, hold: float = HOLD_SECONDS) -> dict[str, Any]:
        """A simulated mouse event happened."""
        with self._lock:
            if not self.automation_until:
                self._bump()
            now = time.monotonic()
            self.busy_until = max(self.busy_until, now + busy)
            self.automation_until = max(self.automation_until, now + hold)
            return self._snapshot_locked()

    def physical(self) -> None:
        """The user moved the real mouse. Warn only if the AI is using it right now."""
        with self._lock:
            now = time.monotonic()
            if now - self.last_touch > 0.3:
                self.touch_start = now
            self.last_touch = now
            # A bump on the desk is shorter than this.
            if now < self.busy_until and now - self.touch_start >= 0.15:
                self.conflict_until = now + 1.5

    def _mode_locked(self) -> str:
        now = time.monotonic()
        if self.should_quit or not (self.active or self.automation_until):
            return "idle"
        if self.automation_until and now < self.conflict_until:
            return "conflict"
        if self.active or now < self.busy_until:
            return "active"
        return "waiting"

    def _bump(self) -> None:
        self.version += 1

    def turn_on(
        self,
        *,
        label: str | None = None,
        color: str | None = None,
        timeout: float | None = None,
        show_cursor_tag: bool | None = None,
    ) -> dict[str, Any]:
        # Validate everything first: a rejected request must not light the frame.
        if color is not None:
            color = validate_hex_color(color)
        try:
            eff_timeout = self.default_timeout if timeout is None else float(timeout)
        except (TypeError, OverflowError) as exc:
            raise ValueError("Timeout invalido: informe os segundos.") from exc
        if not 0 <= eff_timeout < math.inf:
            raise ValueError("Timeout invalido: use zero ou mais segundos.")
        with self._lock:
            self.active = True
            if label is not None and str(label).strip():
                self.label = str(label).strip()[:48]
            if color is not None:
                self.color = color
            if show_cursor_tag is not None:
                self.show_cursor_tag = bool(show_cursor_tag)
            self.expires_at = time.monotonic() + eff_timeout if eff_timeout > 0 else None
            self._bump()
            return self._snapshot_locked()

    def turn_off(self) -> dict[str, Any]:
        with self._lock:
            self.active = False
            self.expires_at = None
            self._bump()
            return self._snapshot_locked()

    def toggle(self) -> dict[str, Any]:
        with self._lock:
            if self.active:
                self.active = False
                self.expires_at = None
            else:
                self.active = True
                self.expires_at = (
                    time.monotonic() + self.default_timeout
                    if self.default_timeout > 0
                    else None
                )
            self._bump()
            return self._snapshot_locked()

    def set_color(self, color: str) -> dict[str, Any]:
        validated = validate_hex_color(color)
        with self._lock:
            self.color = validated
            self._bump()
            return self._snapshot_locked()

    def request_quit(self) -> dict[str, Any]:
        with self._lock:
            self.active = False
            self.should_quit = True
            self._bump()
            return self._snapshot_locked()

    def check_expiry(self) -> bool:
        """Auto-disables overlay when the safety timeout elapses."""
        with self._lock:
            if self.automation_until and time.monotonic() >= self.automation_until:
                self.automation_until = 0.0
                self._bump()
            if self.active and self.expires_at is not None and time.monotonic() >= self.expires_at:
                self.active = False
                self.expires_at = None
                self._bump()
                return True
            return False

    def _snapshot_locked(self) -> dict[str, Any]:
        remaining = None
        if self.active and self.expires_at is not None:
            remaining = max(0.0, round(self.expires_at - time.monotonic(), 1))
        return {
            "active": (self.active or bool(self.automation_until)) and not self.should_quit,
            "mode": self._mode_locked(),
            "color": self.color,
            "label": "IA usando o mouse" if self.automation_until else self.label,
            "show_cursor_tag": self.show_cursor_tag,
            "remaining_seconds": round(max(0, self.automation_until - time.monotonic()), 1) if self.automation_until else remaining,
            "version": self.version,
        }

    def snapshot(self) -> dict[str, Any]:
        self.check_expiry()
        with self._lock:
            return self._snapshot_locked()


def make_handler(state: OverlayState):
    class ControlHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return  # Keep background daemon silent

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length <= 0:
                return {}
            raw = self.rfile.read(min(length, 16384))
            try:
                data = json.loads(raw.decode("utf-8"))
                return data if isinstance(data, dict) else {}
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError(f"JSON invalido: {exc}") from exc

        def do_GET(self) -> None:
            if self.path in ("/", "/status"):
                self._send_json(200, state.snapshot())
                return
            self._send_json(404, {"error": "Endpoint nao encontrado"})

        def do_POST(self) -> None:
            if self.headers.get("Origin"):  # só programas locais; páginas web não
                self._send_json(403, {"error": "Origem nao permitida"})
                return
            try:
                data = self._read_json()
                if self.path == "/control":
                    # A pre-action notification alone is not evidence of mouse use.
                    self._send_json(200, state.snapshot())
                    return
                if self.path in ("/on", "/pulse"):
                    res = state.turn_on(
                        label=data.get("label"),
                        color=data.get("color"),
                        timeout=data.get("timeout"),
                        show_cursor_tag=data.get("show_cursor_tag"),
                    )
                    self._send_json(200, res)
                    return
                if self.path == "/off":
                    self._send_json(200, state.turn_off())
                    return
                if self.path == "/toggle":
                    self._send_json(200, state.toggle())
                    return
                if self.path == "/color":
                    self._send_json(200, state.set_color(data.get("color", "")))
                    return
                if self.path == "/quit":
                    self._send_json(200, state.request_quit())
                    return
                self._send_json(404, {"error": "Endpoint nao encontrado"})
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})

    return ControlHandler


class ControlServer(ThreadingHTTPServer):
    # On Windows, SO_REUSEADDR would let a second daemon share the port and draw a second frame.
    allow_reuse_address = False


def start_control_server(
    state: OverlayState, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT
) -> ThreadingHTTPServer:
    server = ControlServer((host, port), make_handler(state))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


# ---------------------------------------------------------------------------
# Win32 (monitors, click-through layered windows, mouse hook)
# ---------------------------------------------------------------------------

def enable_dpi_awareness() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # Per-monitor DPI aware
    except (AttributeError, OSError):
        ctypes.windll.user32.SetProcessDPIAware()


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD), ("width", wintypes.LONG), ("height", wintypes.LONG),
        ("planes", wintypes.WORD), ("bits", wintypes.WORD), ("compression", wintypes.DWORD),
        ("image_size", wintypes.DWORD), ("xppm", wintypes.LONG), ("yppm", wintypes.LONG),
        ("used", wintypes.DWORD), ("important", wintypes.DWORD),
    ]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("op", ctypes.c_ubyte), ("flags", ctypes.c_ubyte),
                ("alpha", ctypes.c_ubyte), ("format", ctypes.c_ubyte)]


def _api(dll, name, result, *args):
    fn = getattr(dll, name)
    fn.restype, fn.argtypes = result, args
    return fn


# Private DLL instances: these prototypes must not leak into other ctypes users.
_user, _gdi, _shcore = (ctypes.WinDLL(n) for n in ("user32", "gdi32", "shcore"))
_H, _I, _U, _B = wintypes.HANDLE, ctypes.c_int, wintypes.UINT, wintypes.BOOL
_LRESULT = ctypes.c_ssize_t
_PPOINT, _PSIZE = ctypes.POINTER(wintypes.POINT), ctypes.POINTER(wintypes.SIZE)
_MonitorProc = ctypes.WINFUNCTYPE(_B, _H, _H, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
_HookProc = ctypes.WINFUNCTYPE(_LRESULT, _I, wintypes.WPARAM, wintypes.LPARAM)

CreateWindowEx = _api(_user, "CreateWindowExW", _H, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                      wintypes.DWORD, _I, _I, _I, _I, _H, _H, _H, wintypes.LPVOID)
DestroyWindow = _api(_user, "DestroyWindow", _B, _H)
ShowWindow = _api(_user, "ShowWindow", _B, _H, _I)
SetWindowPos = _api(_user, "SetWindowPos", _B, _H, _H, _I, _I, _I, _I, _U)
SetWindowDisplayAffinity = _api(_user, "SetWindowDisplayAffinity", _B, _H, wintypes.DWORD)
UpdateLayeredWindow = _api(_user, "UpdateLayeredWindow", _B, _H, _H, _PPOINT, _PSIZE, _H, _PPOINT,
                           wintypes.DWORD, ctypes.POINTER(_BLENDFUNCTION), wintypes.DWORD)
GetCursorPos = _api(_user, "GetCursorPos", _B, _PPOINT)
EnumDisplayMonitors = _api(_user, "EnumDisplayMonitors", _B, _H, _H, _MonitorProc, wintypes.LPARAM)
GetDpiForMonitor = _api(_shcore, "GetDpiForMonitor", ctypes.c_long, _H, _I,
                        ctypes.POINTER(_U), ctypes.POINTER(_U))
SystemParametersInfo = _api(_user, "SystemParametersInfoW", _B, _U, _U, wintypes.LPVOID, _U)
MsgWait = _api(_user, "MsgWaitForMultipleObjects", wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
               _B, wintypes.DWORD, wintypes.DWORD)
PeekMessage = _api(_user, "PeekMessageW", _B, ctypes.POINTER(wintypes.MSG), _H, _U, _U, _U)
GetMessage = _api(_user, "GetMessageW", _I, ctypes.POINTER(wintypes.MSG), _H, _U, _U)
DispatchMessage = _api(_user, "DispatchMessageW", _LRESULT, ctypes.POINTER(wintypes.MSG))
SetTimer = _api(_user, "SetTimer", ctypes.c_size_t, _H, ctypes.c_size_t, _U, wintypes.LPVOID)
SetWindowsHookEx = _api(_user, "SetWindowsHookExW", _H, _I, _HookProc, _H, wintypes.DWORD)
UnhookWindowsHookEx = _api(_user, "UnhookWindowsHookEx", _B, _H)
CallNextHookEx = _api(_user, "CallNextHookEx", _LRESULT, _H, _I, wintypes.WPARAM, wintypes.LPARAM)
CreateCompatibleDC = _api(_gdi, "CreateCompatibleDC", _H, _H)
DeleteDC = _api(_gdi, "DeleteDC", _B, _H)
CreateDIBSection = _api(_gdi, "CreateDIBSection", _H, _H, ctypes.POINTER(_BITMAPINFOHEADER), _U,
                        ctypes.POINTER(ctypes.c_void_p), _H, wintypes.DWORD)
SelectObject = _api(_gdi, "SelectObject", _H, _H, _H)
DeleteObject = _api(_gdi, "DeleteObject", _B, _H)
CreateFont = _api(_gdi, "CreateFontW", _H, *[_I] * 5, *[wintypes.DWORD] * 8, wintypes.LPCWSTR)
GetTextExtent = _api(_gdi, "GetTextExtentPoint32W", _B, _H, wintypes.LPCWSTR, _I, _PSIZE)
SetTextColor = _api(_gdi, "SetTextColor", wintypes.DWORD, _H, wintypes.DWORD)
SetBkMode = _api(_gdi, "SetBkMode", _I, _H, _I)
TextOut = _api(_gdi, "TextOutW", _B, _H, _I, _I, wintypes.LPCWSTR, _I)

# LAYERED | TRANSPARENT | TOPMOST | TOOLWINDOW | NOACTIVATE: on top, never focused, clicks pass through.
OVERLAY_EXSTYLE = 0x00080000 | 0x20 | 0x8 | 0x80 | 0x08000000
WS_POPUP = 0x80000000
WDA_EXCLUDEFROMCAPTURE = 0x11
TOPMOST = _H(-1)
SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER, SWP_NOACTIVATE = 1, 2, 4, 0x10


def get_monitors() -> list[tuple[int, int, int, int, float]]:
    """Return (x, y, width, height, scale) for every connected monitor."""
    monitors: list[tuple[int, int, int, int, float]] = []

    @_MonitorProc
    def add(handle, _hdc, rect, _data):
        r, dx, dy = rect.contents, _U(96), _U(96)
        GetDpiForMonitor(handle, 0, ctypes.byref(dx), ctypes.byref(dy))
        monitors.append((r.left, r.top, r.right - r.left, r.bottom - r.top, dx.value / 96))
        return True

    EnumDisplayMonitors(None, None, add, 0)
    return monitors


def animations_enabled() -> bool:
    """Windows' own "Animation effects" accessibility setting."""
    value = _B(True)
    SystemParametersInfo(0x1042, 0, ctypes.byref(value), 0)  # SPI_GETCLIENTAREAANIMATION
    return bool(value.value)


def _bitmap(dc, w: int, h: int):
    """Select a new top-down 32-bit bitmap into dc; return (handle, previous, pixel address)."""
    info = _BITMAPINFOHEADER(ctypes.sizeof(_BITMAPINFOHEADER), w, -h, 1, 32)
    bits = ctypes.c_void_p()
    handle = CreateDIBSection(dc, ctypes.byref(info), 0, ctypes.byref(bits), None, 0)
    if not handle:
        raise OSError("CreateDIBSection falhou")
    return handle, SelectObject(dc, handle), bits.value


class Layer:
    """One click-through window with per-pixel transparency."""

    def __init__(self, capturable: bool) -> None:
        self.hwnd = CreateWindowEx(OVERLAY_EXSTYLE, "Static", None, WS_POPUP, 0, 0, 1, 1, None, None, None, None)
        if not self.hwnd:
            raise OSError("CreateWindowExW falhou")
        self.alpha = 0
        self.pos = (0, 0)
        if not capturable:
            # Keeps the frame out of the screenshots the AI reads and out of recordings.
            SetWindowDisplayAffinity(self.hwnd, WDA_EXCLUDEFROMCAPTURE)

    def _update(self, *args) -> None:
        blend = _BLENDFUNCTION(0, 0, self.alpha, 1)
        UpdateLayeredWindow(self.hwnd, None, *args, 0, ctypes.byref(blend), 2)

    def draw(self, image: tuple[int, int, bytes]) -> None:
        self.w, self.h, pixels = image
        dc = CreateCompatibleDC(None)
        handle, previous, bits = _bitmap(dc, self.w, self.h)
        ctypes.memmove(bits, pixels, len(pixels))
        self._update(ctypes.byref(wintypes.POINT(*self.pos)), ctypes.byref(wintypes.SIZE(self.w, self.h)),
                     dc, ctypes.byref(wintypes.POINT(0, 0)))
        SelectObject(dc, previous)
        DeleteObject(handle)
        DeleteDC(dc)

    def move(self, x: int, y: int) -> None:
        if (x, y) != self.pos:
            self.pos = (x, y)
            SetWindowPos(self.hwnd, None, x, y, 0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)

    def fade(self, opacity: float) -> None:
        alpha = round(255 * max(0.0, min(1.0, opacity)))
        if alpha == self.alpha:
            return
        if not self.alpha:
            ShowWindow(self.hwnd, 4)  # SW_SHOWNOACTIVATE
            self.raise_()
        self.alpha = alpha
        self._update(None, None, None, None)
        if not alpha:
            ShowWindow(self.hwnd, 0)

    def raise_(self) -> None:
        SetWindowPos(self.hwnd, TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)

    def close(self) -> None:
        DestroyWindow(self.hwnd)


class MouseWatcher(threading.Thread):
    """Notes whether mouse events are simulated or physical. Never reads keys or coordinates.

    Runs on its own thread because Windows holds every mouse event until the hook returns.
    """

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.injected = False
        self.physical = False

    def run(self) -> None:
        @_HookProc
        def observe(code, msg, ptr):
            if code == 0:
                # MSLLHOOKSTRUCT.flags at offset 12, LLMHF_INJECTED = 1.
                if wintypes.DWORD.from_address(ptr + 12).value & 1:
                    self.injected = True
                else:
                    self.physical = True
            return CallNextHookEx(None, code, msg, ptr)

        hook = SetWindowsHookEx(14, observe, None, 0)  # WH_MOUSE_LL
        # Windows drops a slow hook without telling anyone, so renew it every minute.
        SetTimer(None, 0, 60_000, None)
        msg = wintypes.MSG()
        while GetMessage(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == 0x0113:  # WM_TIMER
                if hook:
                    UnhookWindowsHookEx(hook)
                hook = SetWindowsHookEx(14, observe, None, 0)

    def take(self) -> tuple[bool, bool]:
        seen = self.injected, self.physical
        self.injected = self.physical = False
        return seen


# ---------------------------------------------------------------------------
# Drawing (premultiplied BGRA)
# ---------------------------------------------------------------------------

def _rgb(color: str) -> tuple[int, int, int]:
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)


def _pixel(rgb, alpha: float) -> bytes:
    r, g, b = rgb
    return bytes((round(b * alpha), round(g * alpha), round(r * alpha), round(255 * alpha)))


def edge_images(color: str, w: int, h: int, scale: float) -> list[tuple[int, int, int, int, bytes]]:
    """Four strips (x, y, width, height, pixels): a crisp rim that melts into a soft glow."""
    depth = round(GLOW_PX * scale)
    bright = _rgb(color)
    deep = tuple(c * GLOW_SHADE for c in bright)

    def at(distance: float) -> bytes:
        rim = max(0.0, min(1.0, RIM_PX * scale + 0.5 - distance))
        glow = GLOW_ALPHA * max(0.0, 1 - max(0.0, distance) / depth) ** 2
        return _pixel([d + (b - d) * rim for b, d in zip(bright, deep)], max(rim, glow))

    flat = [at(i + 0.5) for i in range(depth)]
    # Squircle corners: the glow turns without a crease and hides very little of the screen.
    corner = [[at(depth - ((depth - x - .5) ** 4 + (depth - y - .5) ** 4) ** .25) for x in range(depth)]
              for y in range(depth)]
    rows = [b"".join(row) + flat[y] * (w - 2 * depth) + b"".join(reversed(row)) for y, row in enumerate(corner)]
    side = h - 2 * depth
    return [
        (0, 0, w, depth, b"".join(rows)),
        (0, h - depth, w, depth, b"".join(reversed(rows))),
        (0, depth, depth, side, b"".join(flat) * side),
        (w - depth, depth, depth, side, b"".join(reversed(flat)) * side),
    ]


def _text_mask(text: str, size: int) -> tuple[int, int, bytes]:
    """Text coverage, one byte per pixel. Drawn 4x larger and averaged, which GDI hinting cannot distort."""
    dc = CreateCompatibleDC(None)
    font = CreateFont(-size * 4, 0, 0, 0, 600, 0, 0, 0, 1, 0, 0, 4, 0, "Segoe UI Semibold")
    old_font = SelectObject(dc, font)
    length = len(text.encode("utf-16-le")) // 2
    extent = wintypes.SIZE()
    GetTextExtent(dc, text, length, ctypes.byref(extent))
    w, h = max(1, -(-extent.cx // 4)), max(1, -(-extent.cy // 4))
    handle, previous, bits = _bitmap(dc, w * 4, h * 4)
    SetTextColor(dc, 0xFFFFFF)
    SetBkMode(dc, 1)  # Transparent
    TextOut(dc, 0, 0, text, length)
    _gdi.GdiFlush()
    big = ctypes.string_at(bits, w * h * 64)[1::4]
    SelectObject(dc, previous)
    SelectObject(dc, old_font)
    DeleteObject(handle)
    DeleteObject(font)
    DeleteDC(dc)
    stride = w * 4
    return w, h, bytes(
        sum(sum(big[(y * 4 + i) * stride + x * 4:(y * 4 + i) * stride + x * 4 + 4]) for i in range(4)) // 16
        for y in range(h) for x in range(w))


def pill_image(text: str, scale: float, *, size: int, pad: tuple[int, int], fill: str, ink: str,
               border: str | None = None) -> tuple[int, int, bytes]:
    """Text on a capsule with a soft shadow, inside a transparent margin of SHADOW_PX."""
    tw, th, mask = _text_mask(text, round(size * scale))
    margin = round(SHADOW_PX * scale)
    pw, ph = tw + 2 * round(pad[0] * scale), th + 2 * round(pad[1] * scale)
    w, h, radius = pw + 2 * margin, ph + 2 * margin, ph / 2
    tx, ty = (w - tw) // 2, (h - th) // 2
    fill_rgb, ink_rgb, border_rgb = _rgb(fill), _rgb(ink), _rgb(border or fill)
    out = bytearray()
    for y in range(h):
        dy = y + .5 - h / 2
        for x in range(w):
            dx = max(0.0, abs(x + .5 - w / 2) - (pw / 2 - radius))
            distance = math.hypot(dx, dy) - radius
            body = max(0.0, min(1.0, .5 - distance))
            if not body:
                out += _pixel((0, 0, 0), .32 * max(0.0, 1 - distance / margin) ** 2)
                continue
            ring = max(0.0, min(1.0, distance + scale + .5)) * .55
            inside = 0 <= x - tx < tw and 0 <= y - ty < th
            glyph = mask[(y - ty) * tw + x - tx] / 255 if inside else 0
            rgb = [f + (b - f) * ring for f, b in zip(fill_rgb, border_rgb)]
            rgb = [c + (i - c) * glyph for c, i in zip(rgb, ink_rgb)]
            # Shadow under the antialiased edge keeps it from showing a light fringe.
            shade = .32 * (1 - body)
            r, g, b = (c * body for c in rgb)
            out += bytes((round(b), round(g), round(r), round(255 * (body + shade))))
    return w, h, bytes(out)


# ---------------------------------------------------------------------------
# Overlay UI
# ---------------------------------------------------------------------------

class PerimeterOverlayApp:
    def __init__(self, state: OverlayState, server: ThreadingHTTPServer, capturable: bool = False) -> None:
        self.state = state
        self.server = server
        self.capturable = capturable
        self.level = 0.0
        self.next_refresh = 0.0
        self.look: tuple | None = None
        self.monitors: list[tuple[int, int, int, int, float]] = []
        self.edges: list[Layer] = []
        self.chips: list[Layer] = []
        self.tag = Layer(capturable)
        self.watcher = MouseWatcher()

    def _refresh(self) -> None:
        """Follow monitors that were connected, resized or woken up since the last check."""
        self.animate = animations_enabled()
        monitors = get_monitors()
        if monitors != self.monitors:
            for layer in self.edges + self.chips:
                layer.close()
            self.monitors = monitors
            self.edges = [Layer(self.capturable) for _ in monitors for _ in range(4)]
            self.chips = [Layer(self.capturable) for _ in monitors]
            self.look = None
        for layer in [*self.edges, *self.chips, self.tag]:
            layer.raise_()

    def _paint(self, color: str, label: str, conflict: bool) -> None:
        if conflict:
            color, label = CONFLICT_COLOR, "Solte o mouse, a IA está usando"
        if (color, label) == self.look:
            return
        self.look = color, label
        ink = contrast_text(color)
        chip_colors = {"fill": color, "ink": ink} if conflict else {
            "fill": "#0c1613", "ink": "#f4faf7", "border": color}
        edges = iter(self.edges)
        for (mx, my, mw, mh, scale), chip in zip(self.monitors, self.chips):
            for x, y, w, h, pixels in edge_images(color, mw, mh, scale):
                layer = next(edges)
                layer.pos = (mx + x, my + y)
                layer.draw((w, h, pixels))
            image = pill_image(CAPTIONS.get(label, label), scale, size=13, pad=(14, 6), **chip_colors)
            chip.pos = (mx + (mw - image[0]) // 2, my + round((CHIP_TOP_PX - SHADOW_PX) * scale))
            chip.draw(image)
        self.tag_images = {scale: pill_image("IA", scale, size=11, pad=(7, 2), fill=color, ink=ink)
                           for scale in {m[4] for m in self.monitors}}
        self.tag_scale = None

    def _follow_cursor(self) -> None:
        point = wintypes.POINT()
        if not GetCursorPos(ctypes.byref(point)):
            return  # Secure desktop (UAC, lock screen)
        x, y = point.x, point.y
        for mx, my, mw, mh, scale in self.monitors:
            if mx <= x < mx + mw and my <= y < my + mh:
                break
        else:
            return
        if scale != self.tag_scale:
            self.tag_scale = scale
            self.tag.draw(self.tag_images[scale])
        margin, dx, dy = round(SHADOW_PX * scale), round(16 * scale), round(18 * scale)
        w, h = self.tag.w - 2 * margin, self.tag.h - 2 * margin
        # Flip to the other side of the cursor instead of leaving the screen.
        left = x + dx if x + dx + w <= mx + mw else x - dx // 2 - w
        top = y + dy if y + dy + h <= my + mh else y - dy // 2 - h
        self.tag.move(left - margin, top - margin)

    def _frame(self, elapsed: float) -> None:
        injected, physical = self.watcher.take()
        if injected:
            self.state.automation()
        if physical:
            self.state.physical()
        snap = self.state.snapshot()
        target = {"idle": 0.0, "waiting": .5}.get(snap["mode"], 1.0)
        if not target and not self.level:
            return
        now = time.monotonic()
        if not self.level or now >= self.next_refresh:
            self._refresh()
            self.next_refresh = now + 1
        if target or self.look is None:  # While fading out, keep the last look.
            self._paint(snap["color"], snap["label"], snap["mode"] == "conflict")
        if self.animate:
            self.level += (target - self.level) * min(1.0, elapsed * 9)
            if abs(target - self.level) < .01:
                self.level = target
            pulse = .86 + .14 * math.sin(now * 2.4)
        else:
            self.level, pulse = target, 1.0
        for layer in self.edges:
            layer.fade(self.level * pulse)
        for layer in self.chips:
            layer.fade(self.level * 1.7)
        if snap["show_cursor_tag"]:
            self._follow_cursor()
        self.tag.fade(self.level * 1.7 if snap["show_cursor_tag"] else 0)

    def run(self) -> None:
        self.watcher.start()
        msg = wintypes.MSG()
        last = time.monotonic()
        while not self.state.should_quit:
            MsgWait(0, None, False, 15 if self.level else 100, 0x04FF)  # QS_ALLINPUT
            while PeekMessage(ctypes.byref(msg), None, 0, 0, 1):
                DispatchMessage(ctypes.byref(msg))
            now = time.monotonic()
            self._frame(min(.03, now - last))  # Clamped so the first frame after idling still fades in
            last = now
        self.server.shutdown()


# ---------------------------------------------------------------------------
# CLI client
# ---------------------------------------------------------------------------

def _request(port: int, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    url = f"http://{DEFAULT_HOST}:{port}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=2.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _ensure_daemon_running(port: int, color: str) -> None:
    try:
        _request(port, "GET", "/status")
        return
    except (urllib.error.URLError, OSError):
        pass

    script_path = os.path.abspath(__file__)
    py_exe = sys.executable
    pyw = os.path.join(os.path.dirname(py_exe), "pythonw.exe")
    runner = pyw if os.path.exists(pyw) else py_exe
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.Popen(
        [runner, script_path, "daemon", "--port", str(port), "--color", color],
        creationflags=flags,
        close_fds=True,
    )
    for _ in range(30):
        time.sleep(0.1)
        try:
            _request(port, "GET", "/status")
            return
        except (urllib.error.URLError, OSError):
            continue
    raise RuntimeError("Nao foi possivel iniciar o daemon do overlay.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AI Control Overlay")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_daemon = sub.add_parser("daemon", help="Inicia o servico de overlay em segundo plano")
    p_daemon.add_argument("--color", default=DEFAULT_COLOR)
    p_daemon.add_argument("--label", default=DEFAULT_LABEL)
    p_daemon.add_argument("--port", type=int, default=DEFAULT_PORT)
    p_daemon.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    p_daemon.add_argument("--active", action="store_true")
    p_daemon.add_argument("--no-cursor-tag", action="store_true")
    p_daemon.add_argument("--capturable", action="store_true",
                          help="Mostra a moldura em prints e gravacoes de tela")

    p_on = sub.add_parser("on", help="Ativa a moldura")
    p_on.add_argument("--label", default=None)
    p_on.add_argument("--color", default=None)
    p_on.add_argument("--timeout", type=float, default=None)
    p_on.add_argument("--port", type=int, default=DEFAULT_PORT)

    for name in ("off", "toggle", "status", "quit"):
        p = sub.add_parser(name)
        p.add_argument("--port", type=int, default=DEFAULT_PORT)

    p_color = sub.add_parser("color", help="Altera a cor hex (#RRGGBB)")
    p_color.add_argument("hex_color")
    p_color.add_argument("--port", type=int, default=DEFAULT_PORT)

    args = parser.parse_args(argv)

    if args.cmd == "daemon":
        enable_dpi_awareness()
        state = OverlayState(
            active=args.active,
            color=args.color,
            label=args.label,
            show_cursor_tag=not args.no_cursor_tag,
            default_timeout=args.timeout,
        )
        try:
            server = start_control_server(state, DEFAULT_HOST, args.port)
        except OSError as exc:
            print(f"Porta {args.port} ocupada, o servico ja deve estar rodando: {exc}", file=sys.stderr)
            return 1
        PerimeterOverlayApp(state, server, args.capturable).run()
        return 0

    if args.cmd == "on":
        _ensure_daemon_running(args.port, args.color or DEFAULT_COLOR)
        payload: dict[str, Any] = {}
        if args.label is not None:
            payload["label"] = args.label
        if args.color is not None:
            payload["color"] = args.color
        if args.timeout is not None:
            payload["timeout"] = args.timeout
        print(json.dumps(_request(args.port, "POST", "/on", payload), ensure_ascii=False))
        return 0

    if args.cmd == "off":
        print(json.dumps(_request(args.port, "POST", "/off"), ensure_ascii=False))
        return 0

    if args.cmd == "toggle":
        _ensure_daemon_running(args.port, DEFAULT_COLOR)
        print(json.dumps(_request(args.port, "POST", "/toggle"), ensure_ascii=False))
        return 0

    if args.cmd == "color":
        _ensure_daemon_running(args.port, args.hex_color)
        print(json.dumps(_request(args.port, "POST", "/color", {"color": args.hex_color}), ensure_ascii=False))
        return 0

    if args.cmd == "status":
        print(json.dumps(_request(args.port, "GET", "/status"), ensure_ascii=False))
        return 0

    if args.cmd == "quit":
        print(json.dumps(_request(args.port, "POST", "/quit"), ensure_ascii=False))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
