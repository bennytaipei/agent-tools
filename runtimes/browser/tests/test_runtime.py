"""Behavior tests for the browser MCP runtime.

They drive the real server over stdio against a local site and a local webhook.
No internet.
"""

from __future__ import annotations

import asyncio
import base64
import html
import json
import math
import re
import socket
import struct
import threading
import time
import urllib.request
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Empty, Queue
from urllib.parse import urlsplit

import pytest
import yaml
from mcp import Client
from mcp.client.stdio import StdioServerParameters

from agent_tools_browser.catalog import TOOL_NAMES as CATALOG_NAMES
from agent_tools_browser.catalog import mcp_tool_name
from agent_tools_browser.handoff import (
    BIND_ENV,
    HANDOFF_PORT_ENV,
    NOVNC_PORT_ENV,
    PUBLIC_HANDOFF_PORT_ENV,
    PUBLIC_HOST_ENV,
    PUBLIC_NOVNC_PORT_ENV,
    ShareError,
    listen_settings,
    prepare_done_when,
    render_handoff_page,
)
from agent_tools_browser.processes import ProcessError, cmdline, pids_matching, port_is_open, reap
from agent_tools_browser.session import (
    CHANNEL_ENV,
    READ_MAX_VIEWPORTS_DEFAULT,
    BrowserSession,
    browser_channel,
    normalize_max_viewports,
    viewport_offsets,
)
from agent_tools_browser.validate import validator_for

REPO = Path(__file__).resolve().parents[3]
CATALOG = REPO / "catalog" / "browser"
MARKER = "AGENT_TOOLS_MARKER"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_MCP_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
EXPOSED_NAMES = (
    "navigate",
    "read",
    "screenshot",
    "handoff",
    "click",
    "type",
    "scroll",
    "select",
    "wait_for",
    "upload",
)
_BY_EXPOSED = {mcp_tool_name(name): name for name in CATALOG_NAMES}


def _manifests() -> dict[str, dict]:
    found = {}
    for path in sorted(CATALOG.glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        found[data["name"]] = data
    return found


MANIFESTS = _manifests()


class _QuietHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        return


def _start_site() -> ThreadingHTTPServer:
    class Handler(_QuietHandler):
        def do_GET(self) -> None:  # noqa: N802
            path = urlsplit(self.path).path
            port = self.server.server_address[1]
            if path == "/go":
                location = f"http://127.0.0.1:{port}/landed"
                self.send_response(302)
                self.send_header("Location", location)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if path == "/landed":
                body = (
                    "<!DOCTYPE html><html><body><p>" + MARKER + "</p></body></html>"
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/arm":
                body = (
                    "<!DOCTYPE html><html><body><div>waiting</div>"
                    "<script>setTimeout(function(){ location.replace('/landed'); }, 1200);</script>"
                    "</body></html>"
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_error(404)

    return _serve(Handler)


def _start_webhook(received: Queue[dict]) -> ThreadingHTTPServer:
    class Handler(_QuietHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0") or "0")
            payload = json.loads(self.rfile.read(length).decode())
            received.put(payload)
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()

    return _serve(Handler)


def _serve(handler: type[BaseHTTPRequestHandler]) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    httpd.daemon_threads = True
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd


def _closed_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return port


def _error_code(result) -> str:
    assert result.is_error is True
    body = json.loads(result.content[0].text)
    assert "code" in body
    assert set(body) <= {"code", "detail"}
    if "detail" in body:
        assert isinstance(body["detail"], str) and body["detail"]
    return body["code"]


def _payload(result) -> dict:
    assert result.is_error is False
    body = json.loads(result.content[0].text)
    assert body == result.structured_content
    return body


def _assert_output(name: str, payload: dict) -> None:
    validator_for(MANIFESTS[name]["outputs"]).validate(payload)


def _assert_declared(name: str, code: str) -> None:
    codes = [item["code"] for item in MANIFESTS[name]["errors"]]
    assert code in codes


async def _webhook_or_result(task: asyncio.Task, received: Queue[dict]) -> dict:
    getter = asyncio.create_task(asyncio.to_thread(received.get, True, 30))
    done, _pending = await asyncio.wait({task, getter}, return_when=asyncio.FIRST_COMPLETED)
    if getter not in done:
        getter.cancel()
        result = await task
        raise AssertionError(f"handoff finished before the webhook: {result}")
    return getter.result()


def _websocket_status(port: int, path: str) -> int:
    """Return the HTTP status from a WebSocket upgrade, or 0 if the socket dies first."""

    with socket.create_connection(("127.0.0.1", port), timeout=2) as sock:
        key = base64.b64encode(b"0123456789abcdef").decode()
        request = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "\r\n"
        )
        sock.sendall(request.encode())
        try:
            data = sock.recv(128)
        except OSError:
            return 0
    if not data.startswith(b"HTTP/"):
        return 0
    return int(data.split(b" ", 2)[1])


def _assert_closed(port: int) -> None:
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if not port_is_open(port):
            return
        time.sleep(0.05)
    raise AssertionError(f"port {port} is still open")


def _runtime_env(
    profile: Path,
    webhook: str | None,
    *,
    channel: str | None = None,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    env = {
        "AGENT_TOOLS_BROWSER_PROFILE": str(profile),
        "AGENT_TOOLS_ROOT": str(REPO),
    }
    if webhook is not None:
        env["AGENT_TOOLS_NOTIFY_WEBHOOK"] = webhook
    if channel is not None:
        env[CHANNEL_ENV] = channel
    if extra:
        env.update(extra)
    return env


def _client(
    profile: Path,
    webhook: str | None,
    *,
    channel: str | None = None,
    extra: dict[str, str] | None = None,
) -> Client:
    import sys

    return Client(
        StdioServerParameters(
            command=sys.executable,
            args=["-m", "agent_tools_browser"],
            env=_runtime_env(profile, webhook, channel=channel, extra=extra),
            cwd=str(REPO),
        ),
        read_timeout_seconds=180,
    )


async def _call(client: Client, name: str, arguments: dict | None = None):
    return await client.call_tool(name, arguments or {})


async def _call_raw(client: Client, name: str, arguments: object):
    """tools/call with a non-object arguments value, which the typed client rejects."""

    from mcp.types import CallToolRequest, CallToolRequestParams, CallToolResult

    params = CallToolRequestParams.model_construct(name=name, arguments=arguments)
    request = CallToolRequest.model_construct(method="tools/call", params=params)
    return await client.session.send_request(request, CallToolResult)


def test_exposed_mcp_tool_names() -> None:
    exposed = [mcp_tool_name(name) for name in CATALOG_NAMES]
    assert exposed == list(EXPOSED_NAMES)
    for name in exposed:
        assert _MCP_NAME.fullmatch(name)
    assert [mcp_tool_name(name) for name in _BY_EXPOSED.values()] == list(EXPOSED_NAMES)


def test_viewport_offsets() -> None:
    offsets, truncated = viewport_offsets(800, 800, 10)
    assert offsets == [0]
    assert truncated is False
    offsets, truncated = viewport_offsets(1601, 800, 10)
    assert offsets == [0, 800, 1600]
    assert truncated is False
    offsets, truncated = viewport_offsets(8800, 800, READ_MAX_VIEWPORTS_DEFAULT)
    assert offsets == [index * 800 for index in range(10)]
    assert truncated is True
    offsets, truncated = viewport_offsets(8800, 800, 30)
    assert offsets == [index * 800 for index in range(11)]
    assert truncated is False
    assert normalize_max_viewports(None) == 10
    assert normalize_max_viewports(1) == 1
    assert normalize_max_viewports(30) == 30
    assert normalize_max_viewports(0) is None
    assert normalize_max_viewports(31) is None
    assert normalize_max_viewports(True) is None


def test_handoff_page_is_one_bar_and_escapes_reason() -> None:
    page = render_handoff_page(
        "tok",
        9,
        8,
        "127.0.0.1",
        "<img src=x onerror=alert(1)>",
    )
    assert page.count('class="bar"') == 1
    assert 'class="banner"' not in page
    assert "<img" not in page
    assert "&lt;img" in page
    assert "--handoff-bar: 40px" in page
    assert "height: var(--handoff-bar)" in page
    assert "top: var(--handoff-bar)" in page
    assert ">Done<" in page and ">Cancel<" in page
    assert 'method="post"' in page
    assert 'action="/h/tok/done"' in page
    assert 'action="/h/tok/cancel"' in page
    assert "/view.html?" in page and "token%3Dtok" in page
    assert "font-size: 28px" not in page
    blank = render_handoff_page("tok", 9, 8, "127.0.0.1", "  ")
    assert "Sign in or finish the step, then click Done." in blank


def test_handoff_eval_error_does_not_arm_transition() -> None:
    asyncio.run(_handoff_eval_error_does_not_arm())


async def _handoff_eval_error_does_not_arm() -> None:
    """A poll error is unknown, not a false observation.

    The condition is true, then one evaluation raises, then it is true again.
    That must time out. It must not auto-complete.
    """

    session = BrowserSession()
    polls = {"n": 0}

    async def matches(_done_when: dict) -> bool:
        polls["n"] += 1
        if polls["n"] == 2:
            raise RuntimeError("navigation")
        return True

    session._done_when_matches = matches  # type: ignore[method-assign]

    class Share:
        def user_result(self) -> None:
            return None

        def wait_user(self, timeout: float) -> None:
            time.sleep(timeout)

    result = await session._await_handoff(Share(), 4, {"selector_present": "p"})
    assert result == {"status": "timeout", "completed_by": "timeout"}
    assert polls["n"] >= 4


def test_browser_channel_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(CHANNEL_ENV, raising=False)
    assert browser_channel() == "chrome"
    monkeypatch.setenv(CHANNEL_ENV, "chrome")
    assert browser_channel() == "chrome"
    monkeypatch.setenv(CHANNEL_ENV, "Chromium")
    assert browser_channel() == "chromium"
    monkeypatch.setenv(CHANNEL_ENV, "edge")
    with pytest.raises(ProcessError):
        browser_channel()


def test_listen_settings_unset_keeps_free_ports(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        HANDOFF_PORT_ENV,
        NOVNC_PORT_ENV,
        PUBLIC_HANDOFF_PORT_ENV,
        PUBLIC_NOVNC_PORT_ENV,
        BIND_ENV,
        PUBLIC_HOST_ENV,
    ):
        monkeypatch.delenv(name, raising=False)
    settings = listen_settings()
    assert settings.bind_host == "127.0.0.1"
    assert settings.public_host == "127.0.0.1"
    assert settings.page_port is None
    assert settings.novnc_port is None
    assert settings.public_page_port is None
    assert settings.public_novnc_port is None


def test_listen_settings_fixed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(HANDOFF_PORT_ENV, "8765")
    monkeypatch.setenv(NOVNC_PORT_ENV, "8766")
    monkeypatch.setenv(BIND_ENV, "0.0.0.0")
    monkeypatch.setenv(PUBLIC_HOST_ENV, "browser.example")
    settings = listen_settings()
    assert settings.page_port == 8765
    assert settings.novnc_port == 8766
    assert settings.bind_host == "0.0.0.0"
    assert settings.public_host == "browser.example"
    monkeypatch.setenv(HANDOFF_PORT_ENV, "0")
    with pytest.raises(ShareError):
        listen_settings()
    monkeypatch.setenv(HANDOFF_PORT_ENV, "8765")
    monkeypatch.setenv(PUBLIC_HANDOFF_PORT_ENV, "0")
    with pytest.raises(ShareError):
        listen_settings()


@pytest.mark.parametrize("channel", [None, "chromium"], ids=["chrome-default", "chromium"])
def test_browser_runtime(tmp_path: Path, channel: str | None) -> None:
    asyncio.run(_browser_runtime(tmp_path, channel))


def test_notify_failed_when_webhook_unset(tmp_path: Path) -> None:
    asyncio.run(_notify_failed(tmp_path))


def test_notify_failed_when_post_fails(tmp_path: Path) -> None:
    asyncio.run(_notify_post_fails(tmp_path))


def test_fixed_ports_and_public_host(tmp_path: Path) -> None:
    asyncio.run(_fixed_ports_and_public_host(tmp_path))


def test_handoff_auto_detects_without_a_click(tmp_path: Path) -> None:
    asyncio.run(_handoff_auto_detects(tmp_path))


def test_handoff_rejects_invalid_done_when_regex(tmp_path: Path) -> None:
    asyncio.run(_handoff_bad_regex(tmp_path))


def test_prepare_done_when_rejects_unbalanced_selector() -> None:
    with pytest.raises(ShareError):
        prepare_done_when({"selector_present": "div["})


def test_handoff_login_page_regressions(tmp_path: Path) -> None:
    asyncio.run(_handoff_login_page_regressions(tmp_path))


def test_handoff_viewer_canvas_scales_to_iframe(tmp_path: Path) -> None:
    asyncio.run(_handoff_viewer_canvas_scales_to_iframe(tmp_path))


def test_read_viewports_scroll_and_restore(tmp_path: Path) -> None:
    asyncio.run(_read_viewports_scroll_and_restore(tmp_path))


async def _browser_runtime(tmp_path: Path, channel: str | None) -> None:
    profile = tmp_path / "profile"
    profile.mkdir()
    state = profile.parent / f"{profile.name}.runtime"
    markers = [str(profile.resolve()), str(state.resolve())]
    received: Queue[dict] = Queue()
    site = _start_site()
    webhook = _start_webhook(received)
    site_port = site.server_address[1]
    hook_port = webhook.server_address[1]
    landed = f"http://127.0.0.1:{site_port}/landed"
    try:
        async with _client(profile, f"http://127.0.0.1:{hook_port}/hook", channel=channel) as client:
            await _assert_tools(client)
            await _assert_no_page(client)
            await _assert_invalid_url(client)
            await _assert_navigation_failed(client)
            await _assert_navigate_read_screenshot(client, site_port, landed)
            _assert_browser_binary(markers, channel)
            await _assert_handoff(client, received, "login wall", "done", "/done", 30)
            await _assert_handoff(client, received, "login wall", "cancelled", "/cancel", 30)
            await _assert_handoff(client, received, "login wall", "timeout", None, 1)
    finally:
        site.shutdown()
        webhook.shutdown()
        site.server_close()
        webhook.server_close()
        reap(markers)


async def _notify_failed(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    profile.mkdir()
    state = profile.parent / f"{profile.name}.runtime"
    markers = [str(profile.resolve()), str(state.resolve())]
    try:
        async with _client(profile, None) as client:
            result = await _call(
                client,
                "handoff",
                {"reason": "login wall", "timeout": 30},
            )
            code = _error_code(result)
            assert code == "notify_failed"
            _assert_declared("browser.handoff", code)
            assert pids_matching(markers) == []
    finally:
        reap(markers)


async def _notify_post_fails(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    profile.mkdir()
    state = profile.parent / f"{profile.name}.runtime"
    markers = [str(profile.resolve()), str(state.resolve())]
    closed = _closed_port()
    try:
        async with _client(profile, f"http://127.0.0.1:{closed}/hook") as client:
            result = await _call(
                client,
                "handoff",
                {"reason": "login wall", "timeout": 30},
            )
            code = _error_code(result)
            assert code == "notify_failed"
            _assert_declared("browser.handoff", code)
            commands = [cmdline(pid) for pid in pids_matching(markers)]
            assert commands
            assert all("websockify" not in command and "x11vnc" not in command for command in commands)
    finally:
        reap(markers)


async def _fixed_ports_and_public_host(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    profile.mkdir()
    state = profile.parent / f"{profile.name}.runtime"
    markers = [str(profile.resolve()), str(state.resolve())]
    page_port, novnc_port, public_page, public_novnc = _free_ports(4)
    received: Queue[dict] = Queue()
    webhook = _start_webhook(received)
    hook_port = webhook.server_address[1]
    public_host = "browser.example"
    extra = {
        HANDOFF_PORT_ENV: str(page_port),
        NOVNC_PORT_ENV: str(novnc_port),
        PUBLIC_HANDOFF_PORT_ENV: str(public_page),
        PUBLIC_NOVNC_PORT_ENV: str(public_novnc),
        BIND_ENV: "0.0.0.0",
        PUBLIC_HOST_ENV: public_host,
    }
    try:
        async with _client(profile, f"http://127.0.0.1:{hook_port}/hook", extra=extra) as client:
            task = asyncio.create_task(
                _call(client, "handoff", {"reason": "login wall", "timeout": 30})
            )
            payload = await _webhook_or_result(task, received)
            assert list(payload) == ["reason", "url", "expires_at"]
            assert payload["reason"] == "login wall"
            parsed = urlsplit(payload["url"])
            assert parsed.scheme == "http"
            assert parsed.hostname == public_host
            assert parsed.port == public_page
            assert parsed.path.startswith("/h/")
            page_url = f"http://127.0.0.1:{page_port}{parsed.path}"
            page = urllib.request.urlopen(page_url, timeout=5).read().decode()
            _assert_handoff_chrome(page, "login wall")
            assert f"http://{public_host}:{public_novnc}/view.html" in page
            assert int(page.split('data-novnc-port="', 1)[1].split('"', 1)[0]) == novnc_port
            assert port_is_open(novnc_port)
            novnc = urllib.request.urlopen(f"http://127.0.0.1:{novnc_port}/view.html", timeout=5)
            assert b"noVNC" in novnc.read()
            request = urllib.request.Request(page_url + "/done", data=b"", method="POST")
            with urllib.request.urlopen(request, timeout=5) as response:
                assert response.status == 204
            result = _payload(await task)
            assert result == {"status": "done", "completed_by": "user"}
            _assert_output("browser.handoff", result)
            _assert_closed(novnc_port)
            _assert_closed(page_port)
    finally:
        webhook.shutdown()
        webhook.server_close()
        reap(markers)


async def _handoff_viewer_canvas_scales_to_iframe(tmp_path: Path) -> None:
    """The iframe must load noVNC and show a canvas scaled to the frame.

    On 15e5f9e the viewer 404s vendor/pako, so no canvas is created.
    """

    profile = tmp_path / "profile"
    profile.mkdir()
    state = profile.parent / f"{profile.name}.runtime"
    markers = [str(profile.resolve()), str(state.resolve())]
    received: Queue[dict] = Queue()
    webhook = _start_webhook(received)
    hook_port = webhook.server_address[1]
    task: asyncio.Task | None = None
    url: str | None = None
    try:
        async with _client(profile, f"http://127.0.0.1:{hook_port}/hook") as client:
            task = asyncio.create_task(
                _call(client, "handoff", {"reason": "login wall", "timeout": 60})
            )
            try:
                payload = await _webhook_or_result(task, received)
                url = payload["url"]
                page = urllib.request.urlopen(url, timeout=5).read().decode()
                _assert_handoff_chrome(page, "login wall")
                await _assert_viewer_canvas(url)
                request = urllib.request.Request(url + "/done", data=b"", method="POST")
                with urllib.request.urlopen(request, timeout=5) as response:
                    assert response.status == 204
                result = _payload(await task)
                assert result == {"status": "done", "completed_by": "user"}
            finally:
                if task is not None and not task.done() and url is not None:
                    try:
                        request = urllib.request.Request(url + "/done", data=b"", method="POST")
                        urllib.request.urlopen(request, timeout=5).close()
                    except Exception:
                        pass
                    try:
                        await asyncio.wait_for(task, timeout=10)
                    except Exception:
                        task.cancel()
    finally:
        webhook.shutdown()
        webhook.server_close()
        reap(markers)


async def _assert_viewer_canvas(url: str) -> None:
    from playwright.async_api import async_playwright

    missing: list[str] = []

    def note(response) -> None:
        if response.status != 404:
            return
        frame = response.frame
        if frame is None or frame.parent_frame is None:
            return
        path = urlsplit(response.url).path
        if path.endswith("/favicon.ico"):
            return
        missing.append(response.url)

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        try:
            page = await browser.new_page(
                viewport={"width": 1280, "height": 720},
                device_scale_factor=1,
            )
            page.on("response", note)
            await page.goto(url, wait_until="domcontentloaded")
            handle = await page.locator("iframe").element_handle()
            assert handle is not None
            frame = await handle.content_frame()
            assert frame is not None
            try:
                await frame.wait_for_function(
                    """() => {
                      const canvas = document.querySelector('canvas');
                      if (!canvas) return false;
                      const box = canvas.getBoundingClientRect();
                      return box.width > 0 && box.height > 0;
                    }""",
                    timeout=15000,
                )
            except Exception:
                pass
            assert missing == []
            metrics = await frame.evaluate(
                """() => {
                  const canvas = document.querySelector('canvas');
                  if (!canvas) return null;
                  const box = canvas.getBoundingClientRect();
                  return {
                    w: box.width,
                    h: box.height,
                    iframeW: document.documentElement.clientWidth,
                    iframeH: document.documentElement.clientHeight
                  };
                }"""
            )
            assert metrics is not None
            assert metrics["w"] > 0 and metrics["h"] > 0
            assert metrics["w"] <= metrics["iframeW"]
            width_fits = abs(metrics["w"] - metrics["iframeW"]) <= 2
            height_fits = abs(metrics["h"] - metrics["iframeH"]) <= 2
            assert width_fits or height_fits, metrics
        finally:
            await browser.close()


async def _handoff_auto_detects(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    profile.mkdir()
    state = profile.parent / f"{profile.name}.runtime"
    markers = [str(profile.resolve()), str(state.resolve())]
    received: Queue[dict] = Queue()
    site = _start_site()
    webhook = _start_webhook(received)
    site_port = site.server_address[1]
    hook_port = webhook.server_address[1]
    try:
        async with _client(profile, f"http://127.0.0.1:{hook_port}/hook") as client:
            for done_when in (
                {"text_present": MARKER},
                {"selector_present": "p"},
                {"url_matches": "/landed$"},
            ):
                navigated = _payload(
                    await _call(client, "navigate", {"url": f"http://127.0.0.1:{site_port}/arm"})
                )
                assert navigated["url"].endswith("/arm")
                task = asyncio.create_task(
                    _call(
                        client,
                        "handoff",
                        {"reason": "login wall", "timeout": 15, "done_when": done_when},
                    )
                )
                payload = await _webhook_or_result(task, received)
                assert payload["reason"] == "login wall"
                result = _payload(await task)
                assert result == {
                    "status": "done",
                    "completed_by": "auto",
                    "reason": "auto_detected",
                }
                _assert_output("browser.handoff", result)
                with pytest.raises(Empty):
                    received.get_nowait()
            task = asyncio.create_task(
                _call(
                    client,
                    "handoff",
                    {
                        "reason": "login wall",
                        "timeout": 1,
                        "done_when": {"text_present": "NOT_ON_THE_PAGE"},
                    },
                )
            )
            payload = await _webhook_or_result(task, received)
            assert payload["reason"] == "login wall"
            result = _payload(await task)
            assert result == {"status": "timeout", "completed_by": "timeout"}
            _assert_output("browser.handoff", result)
    finally:
        site.shutdown()
        webhook.shutdown()
        site.server_close()
        webhook.server_close()
        reap(markers)


def _start_auth_site() -> ThreadingHTTPServer:
    class Handler(_QuietHandler):
        def do_GET(self) -> None:  # noqa: N802
            path = urlsplit(self.path).path
            port = self.server.server_address[1]
            origin = f"http://127.0.0.1:{port}"
            pages = {
                "/app/login": (
                    "<!DOCTYPE html><html><body><form>"
                    '<input name="email" type="email">'
                    '<button type="submit">Sign in</button>'
                    "</form></body></html>"
                ),
                "/authorize": "<!DOCTYPE html><html><body><p>SSO</p></body></html>",
                "/app/hidden": (
                    "<!DOCTYPE html><html><body><p>Sign in</p>"
                    '<span style="display:none">SIGNED_IN_SECRET</span>'
                    "</body></html>"
                ),
                "/app/to-scans": (
                    "<!DOCTYPE html><html><body><p>Sign in</p><script>"
                    "setTimeout(function(){ location.replace('/app/scans'); }, 1200);"
                    "</script></body></html>"
                ),
                "/app/scans": "<!DOCTYPE html><html><body><h1>Scans</h1></body></html>",
                "/app/popup": (
                    "<!DOCTYPE html><html><body><p>Sign in</p><script>"
                    "setTimeout(function(){ window.open('" + origin + "/app/scans'); }, 1200);"
                    "</script></body></html>"
                ),
                "/app/stable": "<!DOCTYPE html><html><body><p>Stable</p></body></html>",
            }
            body = pages.get(path)
            if body is None:
                self.send_error(404)
                return
            raw = body.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    return _serve(Handler)


async def _handoff_login_page_regressions(tmp_path: Path) -> None:
    """Login-page done_when must not auto-complete. Real local pages."""

    profile = tmp_path / "profile"
    profile.mkdir()
    state = profile.parent / f"{profile.name}.runtime"
    markers = [str(profile.resolve()), str(state.resolve())]
    received: Queue[dict] = Queue()
    site = _start_auth_site()
    webhook = _start_webhook(received)
    site_port = site.server_address[1]
    hook_port = webhook.server_address[1]
    origin = f"http://127.0.0.1:{site_port}"
    failures: list[str] = []

    async def handoff(done_when: dict, timeout: int):
        task = asyncio.create_task(
            _call(
                client,
                "handoff",
                {"reason": "login wall", "timeout": timeout, "done_when": done_when},
            )
        )
        payload = await _webhook_or_result(task, received)
        assert payload["reason"] == "login wall"
        result = await task
        while True:
            try:
                received.get_nowait()
            except Empty:
                break
        return result

    async def check(name: str, coro) -> None:
        try:
            await coro
        except Exception as exc:
            failures.append(f"{name}: {exc}")

    try:
        async with _client(
            profile, f"http://127.0.0.1:{hook_port}/hook", channel="chromium"
        ) as client:
            async def expect_timeout(url: str, done_when: dict, timeout: int = 3) -> None:
                navigated = _payload(await _call(client, "navigate", {"url": url}))
                assert navigated["url"].startswith(url.split("?", 1)[0].split("#", 1)[0])
                result = await handoff(done_when, timeout)
                assert result.is_error is False, result
                assert _payload(result) == {"status": "timeout", "completed_by": "timeout"}

            async def expect_auto(url: str, done_when: dict, timeout: int = 15) -> None:
                await _call(client, "navigate", {"url": url})
                result = await handoff(done_when, timeout)
                assert result.is_error is False, result
                body = _payload(result)
                assert body == {
                    "status": "done",
                    "completed_by": "auto",
                    "reason": "auto_detected",
                }
                _assert_output("browser.handoff", body)

            pattern = "app/(scans|targets|dashboard|home)"
            await check(
                "query-url",
                expect_timeout(
                    f"{origin}/app/login?returnUrl=/app/scans/42#/app/home",
                    {"url_matches": pattern},
                ),
            )
            await check(
                "sso-query",
                expect_timeout(
                    f"{origin}/authorize?redirect_uri=https://host.example/app/scans",
                    {"url_matches": pattern},
                ),
            )
            await check(
                "login-selector",
                expect_timeout(
                    f"{origin}/app/login",
                    {"selector_present": "input[name=email], button[type=submit]"},
                ),
            )
            await check(
                "hidden-text",
                expect_timeout(
                    f"{origin}/app/hidden",
                    {"text_present": "SIGNED_IN_SECRET"},
                ),
            )
            await check(
                "login-to-scans",
                expect_auto(f"{origin}/app/to-scans", {"url_matches": pattern}),
            )
            await check(
                "eval-error",
                expect_timeout(
                    f"{origin}/app/stable",
                    {"selector_present": ":::"},
                ),
            )
            await check(
                "sso-popup",
                expect_auto(f"{origin}/app/popup", {"url_matches": pattern}),
            )
    finally:
        site.shutdown()
        webhook.shutdown()
        site.server_close()
        webhook.server_close()
        reap(markers)
    assert not failures, "; ".join(failures)


async def _handoff_bad_regex(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    profile.mkdir()
    state = profile.parent / f"{profile.name}.runtime"
    markers = [str(profile.resolve()), str(state.resolve())]
    try:
        async with _client(profile, "http://127.0.0.1:9/hook") as client:
            result = await _call(
                client,
                "handoff",
                {
                    "reason": "login wall",
                    "timeout": 5,
                    "done_when": {"url_matches": "("},
                },
            )
            code = _error_code(result)
            assert code == "share_failed"
            _assert_declared("browser.handoff", code)
            assert pids_matching(markers) == []
    finally:
        reap(markers)


def _free_ports(count: int) -> list[int]:
    sockets = []
    ports: list[int] = []
    for _ in range(count):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        ports.append(sock.getsockname()[1])
        sockets.append(sock)
    for sock in sockets:
        sock.close()
    return ports


def _assert_browser_binary(markers: list[str], channel: str | None) -> None:
    commands = []
    for pid in pids_matching(markers):
        command = cmdline(pid)
        lowered = command.lower()
        if "chrome" in lowered or "chromium" in lowered:
            commands.append(command)
    assert commands, "browser process not found"
    if channel == "chromium":
        assert any(
            "chrome-linux" in command or "ms-playwright" in command for command in commands
        ), commands
        assert all(
            "google-chrome" not in command and "/opt/google/chrome/" not in command
            for command in commands
        ), commands
        return
    assert any(
        "google-chrome" in command or "/opt/google/chrome/" in command for command in commands
    ), commands


async def _assert_tools(client: Client) -> None:
    listed = await client.list_tools()
    names = [tool.name for tool in listed.tools]
    assert names == list(EXPOSED_NAMES)
    for tool in listed.tools:
        assert _MCP_NAME.fullmatch(tool.name)
        manifest = MANIFESTS[_BY_EXPOSED[tool.name]]
        assert manifest["name"].endswith("." + tool.name)
        assert tool.description == manifest["when_to_use"]
        assert tool.input_schema == manifest["inputs"]
        assert tool.output_schema == manifest["outputs"]


async def _assert_no_page(client: Client) -> None:
    for name in ("read", "screenshot"):
        result = await _call(client, name, {})
        code = _error_code(result)
        assert code == "no_page"
        _assert_declared(_BY_EXPOSED[name], code)


async def _assert_invalid_url(client: Client) -> None:
    result = await _call(client, "navigate", {"url": "not-a-url"})
    code = _error_code(result)
    assert code == "invalid_url"
    _assert_declared(_BY_EXPOSED["navigate"], code)


async def _assert_navigation_failed(client: Client) -> None:
    port = _closed_port()
    result = await _call(client, "navigate", {"url": f"http://127.0.0.1:{port}/missing"})
    code = _error_code(result)
    assert code == "navigation_failed"
    _assert_declared(_BY_EXPOSED["navigate"], code)


async def _assert_navigate_read_screenshot(client: Client, site_port: int, landed: str) -> None:
    navigated = _payload(await _call(client, "navigate", {"url": f"http://127.0.0.1:{site_port}/go"}))
    assert navigated["url"] == landed
    assert navigated.get("status") == 200
    _assert_output(_BY_EXPOSED["navigate"], navigated)

    read_result = await _call(client, "read", {})
    read = _payload(read_result)
    assert read["url"] == landed
    assert "text" not in read
    assert read["truncated"] is False
    assert read["viewport_height"] >= 1
    assert read["page_height"] >= 0
    assert read["viewports"]
    assert read["viewports"][0]["index"] == 0
    assert read["viewports"][0]["scroll_y"] == 0
    _assert_output(_BY_EXPOSED["read"], read)
    _assert_read_images(read_result, read)

    shot_result = await _call(client, "screenshot", {})
    shot = _payload(shot_result)
    raw = base64.b64decode(shot["image"], validate=True)
    assert raw.startswith(PNG_MAGIC)
    _assert_output(_BY_EXPOSED["screenshot"], shot)
    _assert_screenshot_image(shot_result, shot)


def _assert_handoff_chrome(page: str, reason: str) -> None:
    assert page.count('class="bar"') == 1
    assert 'class="banner"' not in page
    assert html.escape(reason, quote=True) in page
    assert "--handoff-bar: 40px" in page
    assert "height: var(--handoff-bar)" in page
    assert "top: var(--handoff-bar)" in page
    assert ">Done<" in page
    assert ">Cancel<" in page
    assert 'method="post"' in page
    assert "/done" in page and "/cancel" in page
    assert "position: fixed" in page
    assert "font-size: 28px" not in page


async def _assert_handoff(
    client: Client,
    received: Queue[dict],
    reason: str,
    status: str,
    action: str | None,
    timeout: int,
) -> None:
    task = asyncio.create_task(
        _call(client, "handoff", {"reason": reason, "timeout": timeout})
    )
    payload = await _webhook_or_result(task, received)
    assert list(payload) == ["reason", "url", "expires_at"]
    assert payload["reason"] == reason
    assert payload["url"].startswith("http://127.0.0.1:")
    assert "/h/" in payload["url"]
    parsed_expiry = payload["expires_at"]
    assert "T" in parsed_expiry and parsed_expiry.endswith("+00:00")

    page = urllib.request.urlopen(payload["url"], timeout=5).read().decode()
    _assert_handoff_chrome(page, reason)
    novnc_port = int(page.split('data-novnc-port="', 1)[1].split('"', 1)[0])
    assert port_is_open(novnc_port)
    novnc = urllib.request.urlopen(f"http://127.0.0.1:{novnc_port}/view.html", timeout=5)
    assert b"noVNC" in novnc.read()
    if action == "/done":
        token = page.split("token%3D", 1)[1].split('"', 1)[0]
        assert _websocket_status(novnc_port, f"/websockify?token={token}") == 101
        assert _websocket_status(novnc_port, "/websockify") != 101
    page_port = urlsplit(payload["url"]).port
    assert page_port is not None
    assert port_is_open(page_port)

    if action is not None:
        request = urllib.request.Request(payload["url"] + action, data=b"", method="POST")
        with urllib.request.urlopen(request, timeout=5) as response:
            assert response.status == 204

    result = _payload(await task)
    completed_by = {"done": "user", "cancelled": "cancelled", "timeout": "timeout"}[status]
    assert result == {"status": status, "completed_by": completed_by}
    _assert_output("browser.handoff", result)
    _assert_closed(novnc_port)
    _assert_closed(page_port)
    with pytest.raises(Empty):
        received.get_nowait()


def _assert_read_images(result, payload: dict) -> None:
    viewports = payload["viewports"]
    blocks = list(result.content)
    assert blocks[0].type == "text"
    assert json.loads(blocks[0].text) == payload
    rest = blocks[1:]
    assert len(rest) == 2 * len(viewports)
    for index, viewport in enumerate(viewports):
        label = rest[2 * index]
        image = rest[2 * index + 1]
        assert label.type == "text"
        assert label.text == (
            f"viewport {index + 1} of {len(viewports)}, scroll_y {viewport['scroll_y']}"
        )
        assert image.type == "image"
        assert image.mime_type == "image/png"
        assert image.data == viewport["image"]
        raw = base64.b64decode(image.data, validate=True)
        assert raw.startswith(PNG_MAGIC)


def _assert_screenshot_image(result, payload: dict) -> None:
    assert len(result.content) == 2
    assert result.content[0].type == "text"
    assert result.content[1].type == "image"
    assert result.content[1].mime_type == "image/png"
    assert result.content[1].data == payload["image"]
    raw = base64.b64decode(result.content[1].data, validate=True)
    assert raw.startswith(PNG_MAGIC)


def _needed_viewports(page_height: int, viewport_height: int) -> int:
    if page_height <= viewport_height:
        return 1
    return math.ceil(page_height / viewport_height)


def _paeth(left: int, up: int, up_left: int) -> int:
    estimate = left + up - up_left
    left_dist = abs(estimate - left)
    up_dist = abs(estimate - up)
    up_left_dist = abs(estimate - up_left)
    if left_dist <= up_dist and left_dist <= up_left_dist:
        return left
    if up_dist <= up_left_dist:
        return up
    return up_left


def _png_center_rgb(data: bytes) -> tuple[int, int, int]:
    """Return the center pixel of an 8-bit non-interlaced PNG."""

    assert data.startswith(PNG_MAGIC)
    pos = 8
    width = height = color_type = None
    idat = bytearray()
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        ctype = data[pos + 4 : pos + 8]
        chunk = data[pos + 8 : pos + 8 + length]
        if ctype == b"IHDR":
            width, height, bit_depth, color_type = struct.unpack(">IIBB", chunk[:10])
            assert bit_depth == 8
            assert chunk[10] == 0
        elif ctype == b"IDAT":
            idat.extend(chunk)
        elif ctype == b"IEND":
            break
        pos += 12 + length
    assert width and height and color_type in (2, 6)
    channels = 3 if color_type == 2 else 4
    raw = zlib.decompress(bytes(idat))
    stride = width * channels
    previous = bytearray(stride)
    rows: list[bytearray] = []
    cursor = 0
    for _ in range(height):
        filt = raw[cursor]
        cursor += 1
        row = bytearray(raw[cursor : cursor + stride])
        cursor += stride
        if filt == 1:
            for column in range(stride):
                left = row[column - channels] if column >= channels else 0
                row[column] = (row[column] + left) & 255
        elif filt == 2:
            for column in range(stride):
                row[column] = (row[column] + previous[column]) & 255
        elif filt == 3:
            for column in range(stride):
                left = row[column - channels] if column >= channels else 0
                row[column] = (row[column] + ((left + previous[column]) // 2)) & 255
        elif filt == 4:
            for column in range(stride):
                left = row[column - channels] if column >= channels else 0
                up = previous[column]
                up_left = previous[column - channels] if column >= channels else 0
                row[column] = (row[column] + _paeth(left, up, up_left)) & 255
        elif filt != 0:
            raise AssertionError(f"unsupported png filter {filt}")
        previous = row
        rows.append(row)
    pixel = rows[height // 2]
    start = (width // 2) * channels
    return pixel[start], pixel[start + 1], pixel[start + 2]


def _near(pixel: tuple[int, int, int], expected: tuple[int, int, int], tolerance: int = 8) -> bool:
    return all(abs(pixel[channel] - expected[channel]) <= tolerance for channel in range(3))


_RED = (255, 0, 0)
_GREEN = (0, 255, 0)
_BLUE = (0, 0, 255)


def _color_page(inner: bool) -> str:
    scroll = (
        "html, body { margin: 0; height: 100%; overflow: hidden; }"
        "#app { height: 100%; overflow: auto; }"
        if inner
        else "html, body { margin: 0; }"
    )
    open_tag = '<div id="app">' if inner else ""
    close_tag = "</div>" if inner else ""
    return f"""<!DOCTYPE html>
<html><head><style>
{scroll}
#top {{ height: 800px; background: #ff0000; }}
#mid {{ height: 1600px; background: #00ff00; }}
#bottom {{ height: 800px; background: #0000ff; }}
</style></head><body>
{open_tag}
<div id="top"></div><div id="mid"></div><div id="bottom"></div>
{close_tag}
<script>
var name = location.hash.replace("#", "");
var target = name ? document.getElementById(name) : null;
if (target) target.scrollIntoView();
</script>
</body></html>"""


def _start_pages(pages: dict[str, bytes]) -> ThreadingHTTPServer:
    class Handler(_QuietHandler):
        def do_GET(self) -> None:  # noqa: N802
            body = pages.get(urlsplit(self.path).path)
            if body is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return _serve(Handler)


def _assert_scroll_steps(payload: dict) -> None:
    viewports = payload["viewports"]
    height = payload["viewport_height"]
    ys = [item["scroll_y"] for item in viewports]
    assert ys[0] == 0
    assert [item["index"] for item in viewports] == list(range(len(viewports)))
    for prev, nxt in zip(ys, ys[1:]):
        assert 0 < nxt - prev <= height


async def _read_viewports_scroll_and_restore(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    profile.mkdir()
    state = profile.parent / f"{profile.name}.runtime"
    markers = [str(profile.resolve()), str(state.resolve())]
    tall = (
        "<!DOCTYPE html><html><head><style>html, body { margin: 0; }</style></head>"
        "<body><div style=\"height:9600px;background:#ff0000\"></div></body></html>"
    ).encode()
    pages = {
        "/tall": tall,
        "/restore": _color_page(False).encode(),
        "/inner": _color_page(True).encode(),
    }
    site = _start_pages(pages)
    port = site.server_address[1]
    try:
        async with _client(profile, None) as client:
            await _assert_tall_read(client, port)
            await _assert_scroll_restored(client, port, "/restore")
            await _assert_scroll_restored(client, port, "/inner")
    finally:
        site.shutdown()
        site.server_close()
        reap(markers)


async def _assert_tall_read(client: Client, port: int) -> None:
    navigated = _payload(await _call(client, "navigate", {"url": f"http://127.0.0.1:{port}/tall"}))
    assert navigated["url"].endswith("/tall")
    capped = _payload(await _call(client, "read", {}))
    _assert_output("browser.read", capped)
    needed = _needed_viewports(capped["page_height"], capped["viewport_height"])
    assert needed > READ_MAX_VIEWPORTS_DEFAULT
    assert len(capped["viewports"]) == READ_MAX_VIEWPORTS_DEFAULT
    assert capped["truncated"] is True
    _assert_scroll_steps(capped)
    _assert_png(capped["viewports"][0]["image"])

    one_result = await _call(client, "read", {"max_viewports": 1})
    one = _payload(one_result)
    assert len(one["viewports"]) == 1
    assert one["truncated"] is True
    assert one["viewports"][0]["scroll_y"] == 0
    _assert_read_images(one_result, one)

    full = _payload(await _call(client, "read", {"max_viewports": 30}))
    assert full["truncated"] is False
    assert len(full["viewports"]) == _needed_viewports(full["page_height"], full["viewport_height"])
    assert len(full["viewports"]) > READ_MAX_VIEWPORTS_DEFAULT
    _assert_scroll_steps(full)

    for bad in (0, 31):
        result = await _call(client, "read", {"max_viewports": bad})
        code = _error_code(result)
        assert code == "no_page"
        _assert_declared("browser.read", code)


def _assert_png(image: str) -> None:
    raw = base64.b64decode(image, validate=True)
    assert raw.startswith(PNG_MAGIC)


async def _assert_scroll_restored(client: Client, port: int, path: str) -> None:
    url = f"http://127.0.0.1:{port}{path}#mid"
    navigated = _payload(await _call(client, "navigate", {"url": url}))
    assert navigated["url"].split("#", 1)[0].endswith(path)
    before = _payload(await _call(client, "screenshot", {}))
    assert _near(_png_center_rgb(base64.b64decode(before["image"])), _GREEN), path
    read_result = await _call(client, "read", {})
    read = _payload(read_result)
    _assert_output("browser.read", read)
    assert len(read["viewports"]) >= 3
    assert read["truncated"] is False
    _assert_scroll_steps(read)
    _assert_read_images(read_result, read)
    first = _png_center_rgb(base64.b64decode(read["viewports"][0]["image"]))
    assert _near(first, _RED), (path, first)
    last = _png_center_rgb(base64.b64decode(read["viewports"][-1]["image"]))
    assert _near(last, _BLUE), (path, last)
    after = _payload(await _call(client, "screenshot", {}))
    restored = _png_center_rgb(base64.b64decode(after["image"]))
    assert _near(restored, _GREEN), (path, restored)


def _assert_action_image(result, payload: dict, action: str) -> None:
    assert len(result.content) == 3
    assert result.content[0].type == "text"
    assert json.loads(result.content[0].text) == payload
    label = result.content[1]
    image = result.content[2]
    assert label.type == "text"
    assert label.text == f"after {action}, scroll_y {payload['scroll_y']}"
    assert image.type == "image"
    assert image.mime_type == "image/png"
    assert image.data == payload["image"]
    raw = base64.b64decode(image.data, validate=True)
    assert raw.startswith(PNG_MAGIC)


def test_page_interactions(tmp_path: Path) -> None:
    asyncio.run(_page_interactions(tmp_path))


async def _page_interactions(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    profile.mkdir()
    state = profile.parent / f"{profile.name}.runtime"
    markers = [str(profile.resolve()), str(state.resolve())]
    html = (REPO / "tests" / "fixtures" / "browser_interact" / "page.html").read_bytes()
    site = _start_pages({"/interact": html})
    port = site.server_address[1]
    url = f"http://127.0.0.1:{port}/interact"
    try:
        async with _client(profile, None) as client:
            await _assert_no_session(client)
            await _call(client, "navigate", {"url": url})
            await _assert_interaction_errors(client)
            await _assert_interaction_actions(client, url)
    finally:
        site.shutdown()
        site.server_close()
        reap(markers)


async def _assert_no_session(client: Client) -> None:
    calls = (
        ("click", {"target": {"css": "#open"}}),
        ("type", {"text": "Ada"}),
        ("scroll", {"to": "top"}),
        ("select", {"target": {"css": "#color"}, "label": "Red"}),
        ("wait_for", {"load_state": "load", "timeout_ms": 500}),
    )
    for name, arguments in calls:
        result = await _call(client, name, arguments)
        code = _error_code(result)
        assert code == "no_session", name
        _assert_declared(_BY_EXPOSED[name], code)


async def _assert_interaction_errors(client: Client) -> None:
    cases = (
        ("scroll", {}, "invalid_target"),
        ("click", {"target": {"css": "#missing"}}, "not_found"),
        ("click", {"target": {"css": ".twin"}}, "ambiguous"),
        ("click", {"target": {"css": "#disabled"}}, "not_interactable"),
        ("select", {"target": {"css": "#not-select"}, "value": "red"}, "invalid_target"),
        ("click", {"target": {"x": -5, "y": 10}}, "invalid_target"),
        (
            "wait_for",
            {"target": {"css": "#no-such"}, "state": "visible", "timeout_ms": 300},
            "timeout",
        ),
    )
    for name, arguments, expected in cases:
        result = await _call(client, name, arguments)
        code = _error_code(result)
        assert code == expected, (name, arguments, code)
        _assert_declared(_BY_EXPOSED[name], code)

    chosen = await _ok(client, "click", {"target": {"css": ".twin", "nth": 1}})
    assert chosen["title"] == "twin-1"


async def _assert_interaction_actions(client: Client, url: str) -> None:
    await _call(client, "navigate", {"url": url})
    opened = await _ok(client, "click", {"target": {"role": "button", "name": "Open panel"}})
    assert opened["title"] == "panel-open"
    assert opened["url"].endswith("/interact")
    assert opened["scroll_y"] == 0
    assert opened["viewport"]["width"] == 1280
    assert opened["viewport"]["height"] == 800
    visible = await _ok(
        client,
        "wait_for",
        {"text": "PANEL_OPEN", "timeout_ms": 2000},
    )
    assert visible["title"] == "panel-open"

    await _call(client, "navigate", {"url": url})
    pointed = await _ok(client, "click", {"target": {"x": 100, "y": 40}})
    assert pointed["title"] == "panel-open"

    await _call(client, "navigate", {"url": url})
    below = await _ok(
        client,
        "click",
        {"target": {"x": 100, "y": 440, "scroll_y": 2000}},
    )
    assert below["title"] == "below-clicked"
    assert below["scroll_y"] >= 1900

    await _call(client, "navigate", {"url": url})
    await _ok(client, "click", {"target": {"role": "button", "name": "Open panel"}})
    typed = await _ok(
        client,
        "type",
        {"target": {"css": "#name"}, "text": "Ada", "clear": True, "press_enter": True},
    )
    assert typed["title"] == "typed:Ada|ENTER"
    focused = await _ok(client, "click", {"target": {"css": "#name"}})
    assert focused["title"] == "typed:Ada|ENTER"
    more = await _ok(client, "type", {"text": "Z"})
    assert more["title"] == "typed:AdaZ"

    selected = await _ok(
        client,
        "select",
        {"target": {"css": "#color"}, "label": "Green"},
    )
    assert selected["title"] == "selected:green"
    by_index = await _ok(client, "select", {"target": {"css": "#color"}, "index": 2})
    assert by_index["title"] == "selected:blue"
    by_value = await _ok(client, "select", {"target": {"css": "#color"}, "value": "red"})
    assert by_value["title"] == "selected:red"

    bottom = await _ok(client, "scroll", {"to": "bottom"})
    assert bottom["scroll_y"] > 2000
    top = await _ok(client, "scroll", {"to": "top"})
    assert top["scroll_y"] == 0
    delta = await _ok(client, "scroll", {"delta": {"dx": 0, "dy": 500}})
    assert 400 <= delta["scroll_y"] <= 700
    await _ok(client, "scroll", {"to": "top"})
    inner = await _ok(client, "scroll", {"target": {"css": "#scroller"}, "to": "bottom"})
    assert inner["scroll_y"] >= 800
    inner_top = await _ok(client, "scroll", {"target": {"css": "#scroller"}, "to": "top"})
    assert inner_top["scroll_y"] == 0

    await _call(client, "navigate", {"url": url})
    late = await _ok(
        client,
        "wait_for",
        {"target": {"css": "#late"}, "state": "visible", "timeout_ms": 4000},
    )
    assert "LATE_READY" in late["title"] or late["url"].endswith("/interact")
    text_wait = await _ok(client, "wait_for", {"text": "LATE_READY", "timeout_ms": 2000})
    assert text_wait["url"].endswith("/interact")
    url_wait = await _ok(
        client,
        "wait_for",
        {"url_matches": r"/interact$", "timeout_ms": 2000},
    )
    assert url_wait["url"].endswith("/interact")
    loaded = await _ok(client, "wait_for", {"load_state": "load", "timeout_ms": 2000})
    assert loaded["url"].endswith("/interact")
    hidden = await _ok(
        client,
        "wait_for",
        {"target": {"css": "#ghost"}, "state": "hidden", "timeout_ms": 2000},
    )
    assert hidden["url"].endswith("/interact")

    await _call(client, "navigate", {"url": url})
    right = await _ok(client, "click", {"target": {"css": "#open"}, "button": "right"})
    assert right["title"] == "right-click"

    await _call(client, "navigate", {"url": url})
    search = await _ok(client, "click", {"target": {"placeholder": "Search Admin Resources"}})
    assert search["title"] == "search-clicked"
    email = await _ok(client, "click", {"target": {"label": "Email address"}})
    assert email["title"] == "email-clicked"
    bare = await _ok(client, "click", {"target": "Search Admin Resources"})
    assert bare["title"] == "search-clicked"
    bare_args = await _call_raw(client, "click", "Search Admin Resources")
    assert bare_args.is_error is False
    assert _payload(bare_args)["title"] == "search-clicked"
    unknown = await _call(client, "click", {"target": {"widget": "nope"}})
    unknown_body = json.loads(unknown.content[0].text)
    assert unknown_body["code"] == "invalid_target"
    assert "placeholder" in unknown_body["detail"]
    assert "Search Admin Resources" in unknown_body["detail"]

    await _call(client, "navigate", {"url": url})
    numbered = await _call_raw(client, "scroll", 2200)
    assert numbered.is_error is False, numbered
    assert _payload(numbered)["scroll_y"] == 2200
    by_scroll_y = await _ok(client, "scroll", {"scroll_y": 0})
    assert by_scroll_y["scroll_y"] == 0
    by_y = await _ok(client, "scroll", {"y": 2200})
    assert by_y["scroll_y"] == 2200
    by_scroll_y = await _ok(client, "scroll", {"scroll_y": 2200})
    assert by_scroll_y["scroll_y"] == 2200
    await _ok(client, "scroll", {"to": "top"})
    nudged = await _ok(client, "scroll", {"delta": 200})
    assert 150 <= nudged["scroll_y"] <= 280
    still = await _ok(client, "scroll", {"delta": {"dx": 0, "dy": 200}})
    assert 300 <= still["scroll_y"] <= 520
    rejected = await _call_raw(client, "scroll", "nope")
    assert _error_code(rejected) == "invalid_target"
    assert "2200" in json.loads(rejected.content[0].text)["detail"]


async def _ok(client: Client, name: str, arguments: dict) -> dict:
    result = await _call(client, name, arguments)
    assert result.is_error is False, _error_code(result) if result.is_error else result
    payload = _payload(result)
    _assert_output(_BY_EXPOSED[name], payload)
    _assert_action_image(result, payload, name)
    return payload
