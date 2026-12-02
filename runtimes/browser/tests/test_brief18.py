"""Brief 18: file upload, and the vertical-only scroll note.

These fail on the brief 17 runtime. upload is not a tool yet, and a horizontal
request on a vertical-only scroller says it is already at its right edge.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import os
from pathlib import Path

import pytest
import yaml
from playwright.async_api import async_playwright

from agent_tools_browser import interact
from agent_tools_browser.session import BrowserSession
from agent_tools_browser.validate import ToolFailure, validator_for

REPO = Path(__file__).resolve().parents[3]
FIXTURE_DIR = REPO / "tests" / "fixtures" / "browser_interact"
CATALOG = REPO / "catalog" / "browser"
MAIN = (FIXTURE_DIR / "upload.html").read_text(encoding="utf-8")
FRAME = (FIXTURE_DIR / "upload_frame.html").read_text(encoding="utf-8")
ONE = (FIXTURE_DIR / "upload_one.html").read_text(encoding="utf-8")
NONE = (FIXTURE_DIR / "upload_none.html").read_text(encoding="utf-8")
BRIEF17 = (FIXTURE_DIR / "brief17.html").read_text(encoding="utf-8")
HOST_ALIAS = "/virtual/agent/work"
UPLOAD_ERRORS = (
    "not_found",
    "ambiguous",
    "invalid_target",
    "no_file_input",
    "file_not_found",
    "file_not_readable",
    "path_not_allowed",
    "file_too_large",
    "no_upload_mount",
    "timeout",
    "no_session",
)


def _detail(result: object) -> tuple[str, str]:
    if isinstance(result, ToolFailure):
        return result.code, result.detail
    if isinstance(result, str):
        return result, ""
    raise AssertionError(f"expected an error, got {type(result).__name__}: {result!r}")


def _mount(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, enabled: bool = True, cap: str | None = None) -> Path:
    host = tmp_path / "host"
    host.mkdir()
    root = tmp_path / "uploads"
    root.symlink_to(host, target_is_directory=True)
    (host / "report.pdf").write_text("alpha", encoding="utf-8")
    (host / "a.txt").write_text("aaa", encoding="utf-8")
    (host / "b.txt").write_text("bbb", encoding="utf-8")
    (host / "hello.txt").write_text("hello-upload", encoding="utf-8")
    if enabled:
        monkeypatch.setenv("AGENT_TOOLS_UPLOAD_ROOT", str(root))
        monkeypatch.setenv("AGENT_TOOLS_UPLOAD_HOST_ROOTS", f"{HOST_ALIAS}:{host}")
    else:
        monkeypatch.delenv("AGENT_TOOLS_UPLOAD_ROOT", raising=False)
        monkeypatch.delenv("AGENT_TOOLS_UPLOAD_HOST_ROOTS", raising=False)
    if cap is None:
        monkeypatch.delenv("AGENT_TOOLS_UPLOAD_MAX_BYTES", raising=False)
    else:
        monkeypatch.setenv("AGENT_TOOLS_UPLOAD_MAX_BYTES", cap)
    return host


def _snapshot(host: Path) -> dict[str, bytes]:
    found = {}
    for path in host.iterdir():
        if path.is_symlink() or path.is_file():
            found[path.name] = path.read_bytes() if path.is_file() and not path.is_symlink() else b""
            if path.is_symlink():
                found[path.name] = b"symlink:" + str(os.readlink(path)).encode()
    return found


async def _route(route) -> None:
    url = route.request.url
    if url.endswith("/frame.html"):
        body = FRAME
    elif url.endswith("/one"):
        body = ONE
    elif url.endswith("/none"):
        body = NONE
    else:
        body = MAIN
    await route.fulfill(body=body, content_type="text/html")


async def _open(fn, *, url: str = "http://fixture.test/") -> None:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(args=["--no-sandbox"])
        page = await browser.new_page(viewport={"width": 1280, "height": 800})
        await page.route("http://fixture.test/**", _route)
        await page.goto(url)
        try:
            await fn(page)
        finally:
            await browser.close()


def _run(fn, *, url: str = "http://fixture.test/") -> None:
    asyncio.run(_open(fn, url=url))


async def _box_point(page, selector: str) -> dict[str, float]:
    box = await page.locator(selector).bounding_box()
    assert box is not None
    return {"x": box["x"] + 8, "y": box["y"] + 8}


def test_point_scroll_vertical_only_does_not_say_right_edge() -> None:
    """A point scroll with dy only, or with no axis, on a vertical-only scroller.

    The old note said the element was already at its right edge.
    """

    async def check(page) -> None:
        await page.route(
            "http://fixture.test/**",
            lambda route: route.fulfill(body=BRIEF17, content_type="text/html"),
        )
        await page.goto("http://fixture.test/")
        point = await _box_point(page, "#vscroll")
        first = await interact.scroll(page, {"dy": 4000, "target": point})
        assert isinstance(first, dict), first
        note_dy = (first.get("scrolled") or {}).get("note") or ""
        if first["scrolled"]["moved"]:
            again = await interact.scroll(page, {"dy": 200, "target": point})
            assert isinstance(again, dict), again
            note_dy = (again.get("scrolled") or {}).get("note") or ""
        assert "already at its right edge" not in note_dy
        assert "scroll_top" in note_dy or "bottom" in note_dy

        await page.evaluate("document.querySelector('#vscroll').scrollTop = 0")
        bare = await interact.scroll(page, {"target": point})
        assert isinstance(bare, dict), bare
        note_bare = (bare.get("scrolled") or {}).get("note") or ""
        assert "already at its right edge" not in note_bare
        assert "scroll_top" in note_bare or "vertically" in note_bare.lower()

    asyncio.run(_open_brief17(check))


async def _open_brief17(fn) -> None:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(args=["--no-sandbox"])
        page = await browser.new_page(viewport={"width": 1280, "height": 800})
        await page.route(
            "http://fixture.test/**",
            lambda route: route.fulfill(body=BRIEF17, content_type="text/html"),
        )
        await page.goto("http://fixture.test/")
        try:
            await fn(page)
        finally:
            await browser.close()


def test_horizontal_request_on_vertical_only_element() -> None:
    async def check(page) -> None:
        point = await _box_point(page, "#vscroll")
        result = await interact.scroll(page, {"dx": 80, "target": point})
        assert isinstance(result, dict), result
        note = (result.get("scrolled") or {}).get("note") or ""
        assert "cannot scroll horizontally (scroll_width == client_width)" in note
        assert "right edge" not in note
        assert "dy" in note or "bottom" in note or "different target" in note
        asked = await interact.scroll(page, {"to": "right", "target": point})
        assert isinstance(asked, dict), asked
        asked_note = (asked.get("scrolled") or {}).get("note") or ""
        assert "cannot scroll horizontally (scroll_width == client_width)" in asked_note

    asyncio.run(_open_brief17(check))


def test_upload_plain_by_label_and_alias(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    host = _mount(tmp_path, monkeypatch)

    async def check(page) -> None:
        relative = await interact.upload(page, {"target": {"label": "Resume"}, "files": ["report.pdf"]})
        assert isinstance(relative, dict), relative
        uploaded = relative["uploaded"]
        assert uploaded["method"] == "input"
        assert uploaded["input_files_length"] == 1
        assert uploaded["files"] == [{"name": "report.pdf", "size": 5, "source": "path"}]
        assert uploaded["multiple"] is False
        assert uploaded["accept"] == ".pdf,.txt"
        for key in ("url", "title", "scroll_y", "viewport", "image"):
            assert key in relative
        assert relative["viewport"]["width"] >= 1
        assert relative["image"].startswith("iVBOR")
        text = await page.locator("#plain-out").inner_text()
        assert "report.pdf" in text
        assert "alpha" in text
        manifest = yaml.safe_load((CATALOG / "upload.yaml").read_text(encoding="utf-8"))
        validator_for(manifest["outputs"]).validate(relative)

        cleared = await interact.upload(page, {"target": {"css": "#plain"}, "clear": True})
        assert isinstance(cleared, dict), cleared
        absolute = await interact.upload(
            page,
            {"target": {"css": "#plain"}, "files": [f"{HOST_ALIAS}/hello.txt"]},
        )
        assert isinstance(absolute, dict), absolute
        assert absolute["uploaded"]["files"][0]["name"] == "hello.txt"
        echoed = await page.locator("#plain-out").inner_text()
        assert "hello-upload" in echoed
        assert _snapshot(host)  # mount still readable

    _run(check)


def test_upload_hidden_button_label_and_iframe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _mount(tmp_path, monkeypatch)

    async def check(page) -> None:
        hidden = await interact.upload(page, {"target": {"css": "#hidden"}, "files": ["a.txt", "b.txt"]})
        assert isinstance(hidden, dict), hidden
        assert hidden["uploaded"]["method"] == "input"
        assert hidden["uploaded"]["multiple"] is True
        assert hidden["uploaded"]["input_files_length"] == 2
        hidden_text = await page.locator("#hidden-out").inner_text()
        assert "aaa" in hidden_text and "bbb" in hidden_text

        await interact.upload(page, {"target": {"css": "#hidden"}, "clear": True})
        button = await interact.upload(page, {"target": {"text": "Upload"}, "files": ["a.txt"]})
        assert isinstance(button, dict), button
        assert button["uploaded"]["method"] == "chooser"
        assert button["uploaded"]["input_files_length"] == 1
        assert "aaa" in await page.locator("#hidden-out").inner_text()

        await interact.upload(page, {"target": {"css": "#hidden"}, "clear": True})
        label = await interact.upload(page, {"target": {"css": "label[for=hidden]"}, "files": ["b.txt"]})
        assert isinstance(label, dict), label
        assert label["uploaded"]["method"] == "chooser"
        assert "bbb" in await page.locator("#hidden-out").inner_text()

        frame_input = await interact.upload(page, {"target": {"css": "#frame-file"}, "files": ["a.txt"]})
        assert isinstance(frame_input, dict), frame_input
        assert frame_input["uploaded"]["method"] == "input"
        assert "frame" in frame_input["uploaded"]["frame"]
        frame = next(item for item in page.frames if "frame.html" in (item.url or ""))
        assert "aaa" in await frame.locator("#frame-out").inner_text()

        frame_button = await interact.upload(page, {"target": {"text": "Frame upload"}, "files": ["b.txt"]})
        assert isinstance(frame_button, dict), frame_button
        assert frame_button["uploaded"]["method"] == "chooser"
        assert "bbb" in await frame.locator("#frame-out").inner_text()

    _run(check)


def test_upload_omitted_target_one_and_many(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _mount(tmp_path, monkeypatch)

    async def one(page) -> None:
        result = await interact.upload(page, {"files": ["hello.txt"]})
        assert isinstance(result, dict), result
        assert result["uploaded"]["method"] == "input"
        assert result["uploaded"]["input_files_length"] == 1
        assert "hello-upload" in await page.locator("#out").inner_text()

    _run(one, url="http://fixture.test/one")

    async def many(page) -> None:
        result = await interact.upload(page, {"files": ["a.txt"]})
        code, detail = _detail(result)
        assert code == "ambiguous"
        assert "nth" in detail
        assert '{"css":"input[type=file]","nth":0}' in detail
        assert "plain" in detail or "resume" in detail
        assert "accept" in detail

    _run(many)


def test_upload_rejects_multiple_on_single_input(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _mount(tmp_path, monkeypatch)

    async def check(page) -> None:
        result = await interact.upload(page, {"target": {"css": "#plain"}, "files": ["a.txt", "b.txt"]})
        code, detail = _detail(result)
        assert code == "invalid_target"
        assert "multiple" in detail.lower()
        assert detail.strip()

    _run(check)


def test_upload_clear_empties_the_input(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _mount(tmp_path, monkeypatch)

    async def check(page) -> None:
        placed = await interact.upload(page, {"target": {"css": "#plain"}, "files": ["a.txt"]})
        assert isinstance(placed, dict), placed
        assert placed["uploaded"]["input_files_length"] == 1
        cleared = await interact.upload(page, {"target": {"css": "#plain"}, "clear": True})
        assert isinstance(cleared, dict), cleared
        assert cleared["uploaded"]["method"] == "clear"
        assert cleared["uploaded"]["input_files_length"] == 0
        assert cleared["uploaded"]["files"] == []

    _run(check)


def test_upload_inline_file_reaches_the_dom(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _mount(tmp_path, monkeypatch)
    payload = base64.b64encode(b"hello-inline").decode("ascii")

    async def check(page) -> None:
        result = await interact.upload(
            page,
            {"target": {"css": "#plain"}, "inline": [{"name": "note.txt", "content_base64": payload}]},
        )
        assert isinstance(result, dict), result
        assert result["uploaded"]["files"] == [{"name": "note.txt", "size": 12, "source": "inline"}]
        assert result["uploaded"]["input_files_length"] == 1
        text = await page.locator("#plain-out").inner_text()
        assert "note.txt" in text
        assert "hello-inline" in text

    _run(check)


def test_upload_path_not_allowed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    host = _mount(tmp_path, monkeypatch)
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    leak = host / "leak"
    leak.symlink_to(outside)

    async def check(page) -> None:
        for raw in ("../etc/passwd", "/etc/passwd", "leak"):
            result = await interact.upload(page, {"target": {"css": "#plain"}, "files": [raw]})
            code, detail = _detail(result)
            assert code == "path_not_allowed", (raw, code, detail)
            assert "inline" in detail.lower()
            assert HOST_ALIAS in detail or "under" in detail.lower()
            assert detail.strip()

    _run(check)


def test_upload_file_not_found_names_the_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _mount(tmp_path, monkeypatch)

    async def check(page) -> None:
        result = await interact.upload(page, {"target": {"css": "#plain"}, "files": ["missing.txt"]})
        code, detail = _detail(result)
        assert code == "file_not_found"
        assert HOST_ALIAS in detail
        assert "relative" in detail.lower()
        assert detail.strip()

    _run(check)


def test_upload_file_too_large(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _mount(tmp_path, monkeypatch, cap="4")

    async def check(page) -> None:
        result = await interact.upload(page, {"target": {"css": "#plain"}, "files": ["report.pdf"]})
        code, detail = _detail(result)
        assert code == "file_too_large"
        assert "4" in detail
        assert detail.strip()

    _run(check)


def test_upload_no_upload_mount(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _mount(tmp_path, monkeypatch, enabled=False)

    async def check(page) -> None:
        result = await interact.upload(page, {"target": {"css": "#plain"}, "files": ["a.txt"]})
        code, detail = _detail(result)
        assert code == "no_upload_mount"
        assert "inline" in detail.lower()
        assert "AGENT_TOOLS_UPLOAD_DIR" in detail

    _run(check)


def test_upload_no_file_input(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _mount(tmp_path, monkeypatch)

    async def check(page) -> None:
        result = await interact.upload(page, {"target": {"css": "#dead"}, "files": ["a.txt"]})
        code, detail = _detail(result)
        assert code == "no_file_input"
        assert "file chooser" in detail.lower()
        assert 'input[type=file]' in detail or "input[type=file]" in detail

    _run(check)


def test_upload_not_found_reports_frames(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _mount(tmp_path, monkeypatch)

    async def check(page) -> None:
        missing = await interact.upload(page, {"target": {"css": "#no-such-input"}, "files": ["a.txt"]})
        code, detail = _detail(missing)
        assert code == "not_found"
        assert "frame" in detail.lower()
        omitted = await interact.upload(page, {"files": ["a.txt"]})
        code, detail = _detail(omitted)
        assert code == "not_found"
        assert "frame" in detail.lower()
        assert detail.strip()

    _run(check, url="http://fixture.test/none")


def test_upload_no_session() -> None:
    result = asyncio.run(BrowserSession().upload({"files": ["a.txt"]}))
    code, detail = _detail(result)
    assert code == "no_session"
    assert "navigate" in detail.lower()
    assert detail.strip()


def test_upload_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _mount(tmp_path, monkeypatch)
    monkeypatch.setattr(interact, "ACTION_TIMEOUT_MS", 1)

    async def check(page) -> None:
        result = await interact.upload(page, {"target": {"css": "#stall"}, "files": ["a.txt"]})
        code, detail = _detail(result)
        assert code == "timeout"
        assert detail.strip()

    _run(check)


def test_upload_does_not_write_the_mount(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    host = _mount(tmp_path, monkeypatch)
    before = _snapshot(host)

    async def check(page) -> None:
        result = await interact.upload(page, {"target": {"css": "#plain"}, "files": "report.pdf"})
        assert isinstance(result, dict), result
        assert result["uploaded"]["files"][0]["source"] == "path"
        assert _snapshot(host) == before

    _run(check)


def test_upload_log_records_names_not_contents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _mount(tmp_path, monkeypatch)

    async def check(page) -> None:
        with caplog.at_level(logging.INFO, logger="agent_tools_browser"):
            result = await interact.upload(page, {"target": {"css": "#plain"}, "files": ["report.pdf"]})
        assert isinstance(result, dict), result
        assert "report.pdf" in caplog.text
        assert "alpha" not in caplog.text

    _run(check)


def test_upload_needs_files_unless_clear(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _mount(tmp_path, monkeypatch)

    async def check(page) -> None:
        result = await interact.upload(page, {"target": {"css": "#plain"}})
        code, detail = _detail(result)
        assert code == "invalid_target"
        assert detail.strip()

    _run(check)


def test_upload_every_declared_error_has_a_detail() -> None:
    from agent_tools_browser.validate import error_detail

    manifest = yaml.safe_load((CATALOG / "upload.yaml").read_text(encoding="utf-8"))
    codes = [item["code"] for item in manifest["errors"]]
    assert codes == list(UPLOAD_ERRORS)
    for code in codes:
        detail = error_detail("browser.upload", code)
        assert isinstance(detail, str) and detail.strip()


def _assert_unreadable_detail(detail: str, raw: str, *forbidden: str) -> None:
    assert "exists" in detail
    assert str(os.getuid()) in detail
    assert f"chmod o+r {raw}" in detail
    assert "chmod o+x" in detail
    assert "mounted" in detail
    assert "inline" in detail
    for path in forbidden:
        assert path not in detail


def test_unreadable_upload_file_is_file_not_readable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if os.geteuid() == 0:
        pytest.skip("mode 0o000 is still readable as root")
    host = _mount(tmp_path, monkeypatch)
    secret = host / "secret.txt"
    secret.write_text("hidden", encoding="utf-8")
    container = os.path.normpath(os.path.join(os.environ["AGENT_TOOLS_UPLOAD_ROOT"], "secret.txt"))
    host_real = os.path.realpath(secret)
    os.chmod(secret, 0o000)
    root = os.environ["AGENT_TOOLS_UPLOAD_ROOT"]
    try:
        mapped, code = interact._map_upload_path("secret.txt", root)
        assert code == "file_not_readable", (mapped, code)
        prepared, failure = interact._prepare_upload({"files": ["secret.txt"]})
        assert prepared is None
        assert failure is not None
        assert failure.code == "file_not_readable"
        _assert_unreadable_detail(failure.detail, "secret.txt", container, host_real)
        raw = f"{HOST_ALIAS}/secret.txt"
        mapped, code = interact._map_upload_path(raw, root)
        assert code == "file_not_readable", (mapped, code)
        _, failure = interact._prepare_upload({"files": [raw]})
        assert failure is not None
        assert failure.code == "file_not_readable"
        _assert_unreadable_detail(failure.detail, raw, container, host_real)
    finally:
        os.chmod(secret, 0o644)


def test_unreadable_upload_directory_is_file_not_readable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if os.geteuid() == 0:
        pytest.skip("mode 0o000 is still traversable as root")
    host = _mount(tmp_path, monkeypatch)
    locked = host / "locked"
    locked.mkdir()
    note = locked / "note.txt"
    note.write_text("hidden", encoding="utf-8")
    root = os.environ["AGENT_TOOLS_UPLOAD_ROOT"]
    raw = "locked/note.txt"
    container = os.path.normpath(os.path.join(root, raw))
    host_real = os.path.realpath(note)
    os.chmod(locked, 0o000)
    try:
        mapped, code = interact._map_upload_path(raw, root)
        assert code == "file_not_readable", (mapped, code)
        assert code != "file_not_found"
        prepared, failure = interact._prepare_upload({"files": [raw]})
        assert prepared is None
        assert failure is not None
        assert failure.code == "file_not_readable"
        _assert_unreadable_detail(failure.detail, raw, container, host_real)
    finally:
        os.chmod(locked, 0o755)


def test_missing_upload_file_stays_file_not_found(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _mount(tmp_path, monkeypatch)
    root = os.environ["AGENT_TOOLS_UPLOAD_ROOT"]
    mapped, code = interact._map_upload_path("missing.txt", root)
    assert mapped is None
    assert code == "file_not_found"
    prepared, failure = interact._prepare_upload({"files": ["missing.txt"]})
    assert prepared is None
    assert failure is not None
    assert failure.code == "file_not_found"


def test_file_not_readable_detail_names_chmod() -> None:
    from agent_tools_browser.validate import error_detail

    manifest = yaml.safe_load((CATALOG / "upload.yaml").read_text(encoding="utf-8"))
    codes = [item["code"] for item in manifest["errors"]]
    assert "file_not_readable" in codes
    detail = error_detail("browser.upload", "file_not_readable")
    assert "chmod" in detail.lower()
