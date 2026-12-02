"""Catalog and smoke checks for brief 18. They fail until upload is published."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

REPO = Path(__file__).resolve().parents[1]
CATALOG = REPO / "catalog" / "browser"
TOOLS = REPO / "runtimes" / "browser" / "tools.json"
SMOKE = REPO / "runtimes" / "browser" / "contrib" / "smoke_container.py"
SCHEMA = REPO / "schema" / "manifest.schema.json"
COMBINATORS = {"oneOf", "anyOf", "allOf"}
TOOL_ORDER = (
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
LOCATOR_KEYS = ("placeholder", "label", "role", "name", "text", "exact", "css", "nth")


def _walk(node: object, path: str = ""):
    if isinstance(node, dict):
        for key, value in node.items():
            here = f"{path}.{key}" if path else key
            if key in COMBINATORS:
                yield here
            yield from _walk(value, here)
    elif isinstance(node, list):
        for index, item in enumerate(node):
            yield from _walk(item, f"{path}[{index}]")


def test_upload_manifest_is_one_flat_object() -> None:
    manifest = yaml.safe_load((CATALOG / "upload.yaml").read_text(encoding="utf-8"))
    assert manifest["name"] == "browser.upload"
    assert manifest["version"] == "1.1.0"
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(manifest)
    inputs = manifest["inputs"]
    assert inputs["type"] == "object"
    assert inputs["additionalProperties"] is False
    assert list(_walk(inputs)) == []
    assert "oneOf" not in inputs and "anyOf" not in inputs
    props = inputs["properties"]
    assert set(props) == {"target", "files", "inline", "clear"}
    assert "required" not in inputs or inputs["required"] == []
    target = props["target"]
    assert target["type"] == "object"
    assert target["additionalProperties"] is False
    assert set(target["properties"]) == set(LOCATOR_KEYS)
    assert "x" not in target["properties"] and "y" not in target["properties"]
    assert props["files"]["type"] == "array"
    assert props["files"]["items"]["type"] == "string"
    inline = props["inline"]["items"]
    assert inline["type"] == "object"
    assert set(inline["properties"]) == {"name", "content_base64"}
    assert inline["additionalProperties"] is False
    assert props["clear"]["type"] == "boolean"
    assert props["clear"]["default"] is False
    when = manifest["when_to_use"]
    assert '{"target":{"label":"Resume"},"files":["report.pdf"]}' in when
    assert "should" not in when
    assert "model" not in when.lower()
    assert "inline" in when
    assert "read-only" in when or "read only" in when
    assert "Submit" in when or "click" in when
    outputs = manifest["outputs"]
    assert outputs["required"] == ["url", "title", "scroll_y", "viewport", "image", "uploaded"]
    uploaded = outputs["properties"]["uploaded"]
    assert set(uploaded["properties"]["method"]["enum"]) == {"input", "chooser", "clear"}
    file_item = uploaded["properties"]["files"]["items"]["properties"]
    assert set(file_item["source"]["enum"]) == {"path", "inline"}
    assert [item["code"] for item in manifest["errors"]] == list(UPLOAD_ERRORS)
    for item in manifest["errors"]:
        assert item["when"].strip()
    assert manifest["auth_needed"] == ["browser_session"]
    assert manifest["side_effects"].strip()


def test_published_tools_include_upload() -> None:
    files = sorted(path.stem for path in CATALOG.glob("*.yaml"))
    assert files == sorted(TOOL_ORDER)
    tools = json.loads(TOOLS.read_text(encoding="utf-8"))
    assert [tool["name"] for tool in tools] == list(TOOL_ORDER)
    upload = next(tool for tool in tools if tool["name"] == "upload")
    assert list(_walk(upload["inputSchema"])) == []


def test_smoke_script_lists_upload_and_compiles() -> None:
    compiled = subprocess.run(
        [sys.executable, "-m", "py_compile", str(SMOKE)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert compiled.returncode == 0, compiled.stderr
    text = SMOKE.read_text(encoding="utf-8")
    assert '"upload"' in text
    assert "hello.txt" in text
    assert "AGENT_TOOLS_UPLOAD_DIR" in text


def test_file_not_readable_is_declared_and_published() -> None:
    manifest = yaml.safe_load((CATALOG / "upload.yaml").read_text(encoding="utf-8"))
    codes = [item["code"] for item in manifest["errors"]]
    assert "file_not_readable" in codes
    assert codes.index("file_not_readable") == codes.index("file_not_found") + 1
    assert "file_not_readable" in TOOLS.read_text(encoding="utf-8")


def test_smoke_chmods_upload_dir_before_launcher() -> None:
    text = SMOKE.read_text(encoding="utf-8")
    create = text.index('tempfile.mkdtemp(prefix="agent-tools-smoke-upload-")')
    hello = text.index("hello.txt", create)
    start = text.index("asyncio.run(_exercise", hello)
    window = text[hello:start]
    assert "os.chmod" in window
    assert "0o755" in window
    assert "0o644" in window
