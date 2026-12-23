"""Self-check tests for ai_overlay state machine and local HTTP control API."""

import json
import time
import urllib.error
import urllib.request

from ai_overlay import (
    DEFAULT_COLOR,
    OverlayState,
    contrast_text,
    edge_images,
    pill_image,
    start_control_server,
    validate_hex_color,
)


def _req(base_url: str, method: str, path: str, payload=None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=2.0) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def test_color_helpers() -> None:
    assert validate_hex_color("#34D399") == "#34d399"
    assert contrast_text("#34d399") == "#0b0f19"
    assert contrast_text("#ef4444") == "#ffffff"
    try:
        validate_hex_color("emerald")
        raise AssertionError("Expected ValueError for invalid hex color")
    except ValueError:
        pass


def test_http_control_api() -> None:
    state = OverlayState(active=False, color=DEFAULT_COLOR, default_timeout=0.35)
    server = start_control_server(state, "127.0.0.1", 0)
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    try:
        code, body = _req(base_url, "GET", "/status")
        assert code == 200 and body["active"] is False and body["color"] == "#34d399"

        code, body = _req(base_url, "POST", "/control", {})
        assert code == 200 and not body["active"]

        code, body = _req(base_url, "POST", "/on", {"label": "Premiere MCP"})
        assert code == 200 and body["active"] is True and body["label"] == "Premiere MCP"

        code, body = _req(base_url, "POST", "/color", {"color": "#22d3ee"})
        assert code == 200 and body["color"] == "#22d3ee"

        try:
            _req(base_url, "POST", "/color", {"color": "nao-e-hex"})
            raise AssertionError("Expected HTTP 400 for invalid color")
        except urllib.error.HTTPError as err:
            assert err.code == 400

        # A rejected request must not light the frame or cancel its timeout
        _req(base_url, "POST", "/off")
        for bad in ({"color": "x"}, {"timeout": []}, {"timeout": "x"}, {"timeout": -1}, {"timeout": float("nan")}):
            try:
                _req(base_url, "POST", "/on", bad)
                raise AssertionError(f"Expected HTTP 400 for {bad}")
            except urllib.error.HTTPError as err:
                assert err.code == 400
            assert not state.snapshot()["active"]

        # A second daemon must not share the port
        try:
            start_control_server(OverlayState(), "127.0.0.1", port)
            raise AssertionError("Expected OSError for a port in use")
        except OSError:
            pass

        _req(base_url, "POST", "/on", {})
        # Auto-expiry safety timeout turns overlay off automatically
        time.sleep(0.45)
        code, body = _req(base_url, "GET", "/status")
        assert code == 200 and body["active"] is False

        # Manual toggle off/on
        code, body = _req(base_url, "POST", "/toggle")
        assert code == 200 and body["active"] is True
        code, body = _req(base_url, "POST", "/off")
        assert code == 200 and body["active"] is False
    finally:
        server.shutdown()
        server.server_close()


def test_automation():
    state = OverlayState(active=True, label="IA NO PREMIERE")
    assert state.automation(0.1, 0.1)["label"] == "IA usando o mouse"
    assert state.automation(0.01, 0.01)["remaining_seconds"] > 0
    time.sleep(0.15)
    assert state.snapshot()["label"] == "IA NO PREMIERE"
    assert state.snapshot()["active"]
    state.automation(0.05, 0.05)
    assert state.turn_off()["active"]
    time.sleep(0.1)
    assert not state.snapshot()["active"]


def test_modes():
    state = OverlayState()
    state.physical()
    assert state.snapshot()["mode"] == "idle"
    state.automation(0.1, 0.3)
    assert state.snapshot()["mode"] == "active"
    time.sleep(0.15)
    assert state.snapshot()["mode"] == "waiting"
    time.sleep(0.2)
    assert state.snapshot()["mode"] == "idle"


def test_conflict_needs_sustained_movement():
    def move(state, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            state.physical()
            time.sleep(0.01)

    state = OverlayState()
    state.automation()
    move(state, 0.05)  # A bump on the desk
    assert state.snapshot()["mode"] == "active"
    move(state, 0.25)
    assert state.snapshot()["mode"] == "conflict"

    # The AI already stopped, or never used the mouse (Premiere)
    state = OverlayState()
    state.automation(0)
    move(state, 0.25)
    assert state.snapshot()["mode"] == "waiting"
    state = OverlayState(active=True)
    move(state, 0.25)
    assert state.snapshot()["mode"] == "active"


def test_images():
    for scale in (1, 1.25, 1.5):
        strips = edge_images(DEFAULT_COLOR, 800, 600, scale)
        assert sum(w * h for _, _, w, h, _ in strips) == 800 * 600 - (800 - 2 * strips[0][3]) * (600 - 2 * strips[0][3])
        w, h, pixels = pill_image("IA", scale, size=11, pad=(7, 2), fill=DEFAULT_COLOR, ink="#0b0f19")
        for w, h, pixels in [(w, h, pixels), *(s[2:] for s in strips)]:
            assert len(pixels) == w * h * 4
            # Premultiplied: no channel may exceed alpha
            assert all(max(pixels[i:i + 3]) <= pixels[i + 3] for i in range(0, len(pixels), 4))


if __name__ == "__main__":
    test_modes()
    test_conflict_needs_sustained_movement()
    test_images()
    test_automation()
    test_color_helpers()
    test_http_control_api()
    print("ALL TESTS PASSED")
