"""AI Control Overlay — Moldura 3 (Windows click-through perimeter glow).

Zero-dependency Python (stdlib + tkinter + ctypes) overlay that shows a
pulsing colored border around every monitor, a top-center status chip, and
a cursor-following 'IA' tag whenever an AI/MCP tool is controlling the PC.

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
EDGE_PX = 1
# Width and opacity, from the luminous rim towards the desktop.
GLOW = ((1, .50), (1, .34), (1, .23), (2, .16), (2, .105), (3, .06), (4, .03), (5, .012))

HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

# Win32 window style constants
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
LWA_ALPHA = 0x00000002
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
HWND_TOPMOST = -1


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

    def automation(self, seconds=5):
        with self._lock:
            if not self.automation_until:
                self._bump()
            self.automation_until = max(self.automation_until, time.monotonic() + seconds)
            return self._snapshot_locked()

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
        with self._lock:
            self.active = True
            if label is not None and str(label).strip():
                self.label = str(label).strip()[:48]
            if color is not None:
                self.color = validate_hex_color(color)
            if show_cursor_tag is not None:
                self.show_cursor_tag = bool(show_cursor_tag)
            eff_timeout = self.default_timeout if timeout is None else float(timeout)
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
            "color": self.color,
            "label": "Controle automático" if self.automation_until else self.label,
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
                    self._send_json(200, state.automation(20))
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


def start_control_server(
    state: OverlayState, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT
) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), make_handler(state))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


# ---------------------------------------------------------------------------
# Win32 helpers (monitors, click-through styles, opacity, cursor position)
# ---------------------------------------------------------------------------

def enable_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # Per-monitor DPI aware
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class _POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


def get_monitors() -> list[tuple[int, int, int, int]]:
    """Return list of (x, y, width, height) for all connected monitors."""
    if sys.platform != "win32":
        return [(0, 0, 1920, 1080)]
    monitors: list[tuple[int, int, int, int]] = []
    MONITORENUMPROC = ctypes.WINFUNCTYPE(
        wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(_RECT), wintypes.LPARAM
    )

    def _cb(_hmon, _hdc, lprect, _lparam):
        r = lprect.contents
        monitors.append((r.left, r.top, r.right - r.left, r.bottom - r.top))
        return True

    ctypes.windll.user32.EnumDisplayMonitors(0, 0, MONITORENUMPROC(_cb), 0)
    if not monitors:
        w = ctypes.windll.user32.GetSystemMetrics(0)
        h = ctypes.windll.user32.GetSystemMetrics(1)
        monitors.append((0, 0, w, h))
    return monitors


def get_cursor_pos() -> tuple[int, int]:
    pt = _POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def get_hwnd(tk_win) -> int:
    tk_win.update_idletasks()
    user32 = ctypes.windll.user32
    hwnd = tk_win.winfo_id()
    # For tkinter Toplevel, the outer Win32 window is the parent HWND.
    parent = user32.GetParent(hwnd)
    return parent if parent else hwnd


def apply_clickthrough(hwnd: int) -> None:
    user32 = ctypes.windll.user32
    ex = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    ex |= WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
    user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex)
    user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)


def set_hwnd_alpha(hwnd: int, alpha_0_to_1: float) -> None:
    alpha = max(0, min(255, int(round(alpha_0_to_1 * 255))))
    ctypes.windll.user32.SetLayeredWindowAttributes(hwnd, 0, alpha, LWA_ALPHA)


# ---------------------------------------------------------------------------
# Overlay UI (tkinter Toplevel strips — zero transparentcolor halos)
# ---------------------------------------------------------------------------

class AutomationSignal:
    """Observe only Windows' injected flag. Never read keys, text or coordinates."""
    def __init__(self):
        self.pending = False
        self.handles = []
        self.callbacks = []
        user = ctypes.windll.user32
        result = ctypes.c_ssize_t
        callback = ctypes.WINFUNCTYPE(result, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        user.SetWindowsHookExW.restype = wintypes.HANDLE
        user.SetWindowsHookExW.argtypes = [ctypes.c_int, callback, wintypes.HINSTANCE, wintypes.DWORD]
        user.CallNextHookEx.restype = result
        user.CallNextHookEx.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        # flags field offsets in MSLLHOOKSTRUCT and KBDLLHOOKSTRUCT respectively.
        for hook, offset, mask in ((14, 12, 1), (13, 8, 0x10)):
            @callback
            def observe(code, msg, ptr, offset=offset, mask=mask):
                if code == 0 and ptr and wintypes.DWORD.from_address(ptr + offset).value & mask:
                    self.pending = True
                return user.CallNextHookEx(None, code, msg, ptr)

            self.callbacks.append(observe)
            handle = user.SetWindowsHookExW(hook, observe, None, 0)
            if handle:
                self.handles.append(handle)

    def close(self):
        for handle in self.handles:
            ctypes.windll.user32.UnhookWindowsHookEx(wintypes.HANDLE(handle))


class PerimeterOverlayApp:
    def __init__(self, state: OverlayState, server: ThreadingHTTPServer) -> None:
        import tkinter as tk

        self.tk = tk
        self.state = state
        self.server = server
        self.last_version = -1
        self.visible = False
        self.current_color = state.color
        self.current_label = state.label
        self.edge_windows: list[tuple[Any, int]] = []
        self.glow_windows: list[tuple[Any, int]] = []

        self.root = tk.Tk()
        self.root.withdraw()

        self._build_perimeter_windows()
        self._build_chip_window()
        self._build_cursor_tag()
        self._sync_visibility(self.state.snapshot())
        self.root.after(20, self._tick)

    def _make_strip(self, x: int, y: int, w: int, h: int, color: str) -> tuple[Any, int]:
        win = self.tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg=color)
        win.geometry(f"{w}x{h}+{x}+{y}")
        win.withdraw()
        hwnd = get_hwnd(win)
        apply_clickthrough(hwnd)
        return win, hwnd

    def _build_perimeter_windows(self) -> None:
        for mx, my, mw, mh in get_monitors():
            inset = 0
            for width, opacity in ((EDGE_PX, 1), *GLOW):
                x, y = mx + inset, my + inset
                w, h = mw - 2 * inset, mh - 2 * inset
                # Disjoint strips keep each corner as bright as the adjacent edge.
                for rect in ((x, y, w, width), (x, y+h-width, w, width),
                             (x, y+width, width, h-2*width),
                             (x+w-width, y+width, width, h-2*width)):
                    win, hwnd = self._make_strip(*rect, self.current_color)
                    if inset:
                        set_hwnd_alpha(hwnd, opacity)
                        self.glow_windows.append((win, hwnd))
                    else:
                        self.edge_windows.append((win, hwnd))
                inset += width

    @staticmethod
    def _round(win, hwnd, diameter):
        win.update_idletasks()
        gdi = ctypes.windll.gdi32
        gdi.CreateRoundRectRgn.restype = wintypes.HANDLE
        region = gdi.CreateRoundRectRgn(0, 0, win.winfo_reqwidth() + 1,
                                        win.winfo_reqheight() + 1, diameter, diameter)
        if region:
            # Windows owns the region after a successful SetWindowRgn.
            handle = wintypes.HANDLE(region)
            if not ctypes.windll.user32.SetWindowRgn(hwnd, handle, True):
                gdi.DeleteObject(handle)

    def _position_chip(self):
        self.chip_win.update_idletasks()
        cw = self.chip_win.winfo_reqwidth()
        self.chip_win.geometry(f"+{(self.root.winfo_screenwidth() - cw) // 2}+6")
        self._round(self.chip_win, self.chip_hwnd, 24)

    @staticmethod
    def _caption(label):
        return {"IA NO PREMIERE": "IA no Premiere", "MODO IA ATIVO": "IA ativa"}.get(label, label)

    def _build_chip_window(self) -> None:
        self.chip_win = self.tk.Toplevel(self.root)
        self.chip_win.overrideredirect(True)
        self.chip_win.attributes("-topmost", True)
        self.chip_win.configure(bg="#15362f")

        self.chip_frame = self.tk.Frame(
            self.chip_win,
            bg="#15362f",
            highlightthickness=0,
            padx=10,
            pady=3,
        )
        self.chip_frame.pack()

        self.chip_dot = self.tk.Label(
            self.chip_frame,
            text="●",
            fg=self.current_color,
            bg="#15362f",
            font=("Segoe UI Semibold", -12),
        )
        self.chip_dot.pack(side="left", padx=(0, 5))

        self.chip_text = self.tk.Label(
            self.chip_frame,
            text=self._caption(self.current_label),
            fg="#f8fafc",
            bg="#15362f",
            font=("Segoe UI Semibold", -12),
        )
        self.chip_text.pack(side="left")

        self.chip_win.update_idletasks()
        self.chip_win.withdraw()
        self.chip_hwnd = get_hwnd(self.chip_win)
        apply_clickthrough(self.chip_hwnd)
        set_hwnd_alpha(self.chip_hwnd, 0.97)
        self._position_chip()

    def _build_cursor_tag(self) -> None:
        self.tag_win = self.tk.Toplevel(self.root)
        self.tag_win.overrideredirect(True)
        self.tag_win.attributes("-topmost", True)
        self.tag_win.configure(bg=self.current_color)
        self.tag_label = self.tk.Label(
            self.tag_win,
            text="IA",
            fg=contrast_text(self.current_color),
            bg=self.current_color,
            font=("Segoe UI", -10, "bold"),
            padx=6,
            pady=1,
        )
        self.tag_label.pack()
        self.tag_win.withdraw()
        self.tag_hwnd = get_hwnd(self.tag_win)
        apply_clickthrough(self.tag_hwnd)
        set_hwnd_alpha(self.tag_hwnd, 0.94)
        self._round(self.tag_win, self.tag_hwnd, 14)

    def _apply_style(self, color: str, label: str) -> None:
        self.current_color = color
        self.current_label = label
        for win, _ in self.edge_windows + self.glow_windows:
            win.configure(bg=color)
        self.chip_dot.configure(fg=color)
        self.chip_text.configure(text=self._caption(label))
        self._position_chip()

        self.tag_win.configure(bg=color)
        self.tag_label.configure(bg=color, fg=contrast_text(color))

    def _sync_visibility(self, snap: dict[str, Any]) -> None:
        if snap["color"] != self.current_color or snap["label"] != self.current_label:
            self._apply_style(snap["color"], snap["label"])

        want_visible = bool(snap["active"])
        if want_visible and not self.visible:
            for win, hwnd in self.glow_windows + self.edge_windows:
                win.deiconify()
                apply_clickthrough(hwnd)
            self.chip_win.deiconify()
            apply_clickthrough(self.chip_hwnd)
            if snap["show_cursor_tag"]:
                self.tag_win.deiconify()
                apply_clickthrough(self.tag_hwnd)
            self.visible = True
        elif not want_visible and self.visible:
            for win, _ in self.edge_windows + self.glow_windows:
                win.withdraw()
            self.chip_win.withdraw()
            self.tag_win.withdraw()
            self.visible = False
        elif want_visible:
            if snap["show_cursor_tag"]:
                self.tag_win.deiconify()
            else:
                self.tag_win.withdraw()

    def _tick(self) -> None:
        if self.signal.pending:
            self.signal.pending = False
            self.state.automation()
        snap = self.state.snapshot()
        if self.state.should_quit:
            self.server.shutdown()
            self.root.destroy()
            return

        if snap["version"] != self.last_version:
            self.last_version = snap["version"]
            self._sync_visibility(snap)

        if self.visible:
            # Smooth breathing glow via DWM layered alpha
            wave = 0.5 + 0.5 * math.sin(time.monotonic() * 1.4)
            edge_alpha = 0.78 + 0.19 * wave
            for _, hwnd in self.edge_windows:
                set_hwnd_alpha(hwnd, edge_alpha)

            if snap["show_cursor_tag"]:
                cx, cy = get_cursor_pos()
                self.tag_win.geometry(f"+{cx + 18}+{cy + 16}")

        self.root.after(33 if self.visible else 120, self._tick)

    def run(self) -> None:
        self.signal = AutomationSignal()
        try:
            self.root.mainloop()
        finally:
            self.signal.close()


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
    parser = argparse.ArgumentParser(description="AI Control Overlay (Moldura 3)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_daemon = sub.add_parser("daemon", help="Inicia o servico de overlay em segundo plano")
    p_daemon.add_argument("--color", default=DEFAULT_COLOR)
    p_daemon.add_argument("--label", default=DEFAULT_LABEL)
    p_daemon.add_argument("--port", type=int, default=DEFAULT_PORT)
    p_daemon.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    p_daemon.add_argument("--active", action="store_true")
    p_daemon.add_argument("--no-cursor-tag", action="store_true")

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
        server = start_control_server(state, DEFAULT_HOST, args.port)
        app = PerimeterOverlayApp(state, server)
        app.run()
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
