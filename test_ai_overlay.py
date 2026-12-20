"""Self-check tests for ai_overlay state machine and local HTTP control API."""

import json
import time
import urllib.error
import urllib.request

from ai_overlay import (
    DEFAULT_COLOR,
    OverlayState,
    contrast_text,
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

        code, body = _req(base_url, "POST", "/on", {"label": "Premiere MCP"})
        assert code == 200 and body["active"] is True and body["label"] == "Premiere MCP"

        code, body = _req(base_url, "POST", "/color", {"color": "#22d3ee"})
        assert code == 200 and body["color"] == "#22d3ee"

        try:
            _req(base_url, "POST", "/color", {"color": "nao-e-hex"})
            raise AssertionError("Expected HTTP 400 for invalid color")
        except urllib.error.HTTPError as err:
            assert err.code == 400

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
    assert state.automation(0.1)["label"] == "Controle automático"
    assert state.automation(0.01)["remaining_seconds"] > 0
    time.sleep(0.15)
    assert state.snapshot()["label"] == "IA NO PREMIERE"
    assert state.snapshot()["active"]
    state.automation(0.05)
    assert state.turn_off()["active"]
    time.sleep(0.1)
    assert not state.snapshot()["active"]


if __name__ == "__main__":
    test_automation()
    test_color_helpers()
    test_http_control_api()
    print("ALL TESTS PASSED")
