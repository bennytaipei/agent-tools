# Checkpoint

Objective:
Brief 18: add `browser.upload` so an agent can put a host file into a page `<input type=file>` on the first call, plus fix `_edge_note` wording for vertical-only point scrolls. Two local commits on main. Do not push. Do not touch NABU. Do not stop containers. Never commit *.txt.

Current state:
- Pre-change tip is 3377d2ccfe5a4ce8f4fd5b9e7c97d71a455522a4 "Record brief 17b checkpoint."
- Commit 1 is 3ab902a "Add failing tests for brief 18". Those tests failed on 3377d2c. Names are listed below.
- Commit 2 is the implementation commit that contains this file: upload manifest, read-only `/uploads` mount, and the edge-note fix. Tests below pass on this tree.

Data shape (decided):
- Host files live on the host (NABU macOS). Chromium runs in Podman/Docker and sees only launcher mounts.
- Launcher bind-mounts ONE host directory READ-ONLY at container path `/uploads`.
  - Host dir = `$AGENT_TOOLS_UPLOAD_DIR` if set, else the launcher's physical working directory (`pwd -P`).
  - Podman and Docker: `-v "<dir>:/uploads:ro"`. No `:U`. Never chown host files.
  - Skip the mount and set no upload env when the dir is `/`, or is `$HOME` itself and `AGENT_TOOLS_UPLOAD_DIR` is unset, or does not exist. Log one launcher line saying why. Upload still works with inline content in that case.
  - Pass `-e AGENT_TOOLS_UPLOAD_ROOT=/uploads` and `-e AGENT_TOOLS_UPLOAD_HOST_ROOTS=<dir>[:<logical path if different from pwd -P>]`.
- Tool maps a host path to a container path: absolute path under any host root -> upload root + relative; relative path -> relative to the upload root; a path already under `AGENT_TOOLS_UPLOAD_ROOT` is accepted. Then `os.path.realpath`, and require the result stays inside the root (`==` or startswith `root + sep`, not commonpath). Must be a regular file.
- Inline fallback: `inline` = list of `{name, content_base64}`. Server writes each to a fresh temp dir inside the container (cleaned up after `set_input_files`) and uploads it. Needs no mount.
- Caps: `AGENT_TOOLS_UPLOAD_MAX_BYTES` default 52428800 (50 MB) total across `files`+`inline`, read at call time. Inline decoded total cap `UPLOAD_INLINE_MAX_BYTES` (5 MB). Max 20 files (`UPLOAD_MAX_FILES`). Over cap -> `file_too_large`.
- Tool never writes under `/uploads`. Never logs file contents; log only names and sizes.
- Tool never picks a model.

Decisions:
- Two commits, messages fixed by the brief.
- Published input schema is one flat object. No oneOf/anyOf at any depth. additionalProperties false.
- `clear: true` ignores files/inline and empties the file input. Otherwise at least one of files/inline is required, enforced in code with `invalid_target` plus detail.
- Bare string `files` is wrapped in the server before schema validation and again in `interact.upload`.
- A text target that is ambiguous as a substring is retried with `exact` when that match is unique, so "Upload" does not also hit "Frame upload".
- Hidden file inputs use `set_input_files` with no click. Other targets use `expect_file_chooser` (3000ms) around a click.
- More than one file on an input without `multiple` -> `invalid_target`.
- Result includes `uploaded` plus the usual screenshot fields.
- Tool count is ten. Lists updated in the repo README, runtime README, docs, the auth-handoff skill, tools.json, catalog.py, and the test tuples.
- Scroll nit: `_edge_note` picks the axis the element can scroll when the request has no axis preference. A requested axis the element cannot scroll at all says `cannot scroll horizontally (scroll_width == client_width)` (or the vertical twin). Real edge messages stay. A point scroll with no delta reports `scrolled`.
- Playwright Chromium and system Chrome were already installed. No browser install in this session.
- Smoke container path cannot run here (no container engine). `python -m py_compile` of the smoke script is what the repo test runs. Unverified until CI/NABU.

Files changed:
- catalog/browser/upload.yaml, runtimes/browser/tools.json
- runtimes/browser/agent_tools_browser/{catalog,interact,server,session,validate}.py
- runtimes/browser/bin/agent-tools-browser
- runtimes/browser/contrib/smoke_container.py
- runtimes/browser/README.md, README.md, docs/agent-instructions/browser.md, skills/browser-auth-handoff/SKILL.md
- tests/test_check.py, tests/test_browser_launcher.py (stub dir can be rebuilt; stub log starts fresh per launch)
- runtimes/browser/tests/test_brief17.py (error-detail needles), runtimes/browser/tests/test_runtime.py
- research-progress.md (this file)

Commands that worked / failed:
- Commit 1 tests failed on 3377d2c, as required. Repo (9): test_upload_manifest_is_one_flat_object, test_published_tools_include_upload, test_smoke_script_lists_upload_and_compiles, test_upload_mounts_cwd_read_only, test_upload_dir_overrides_cwd, test_upload_dir_set_to_home_still_mounts, test_upload_skips_home_root_and_missing, test_podman_upload_mount_has_no_chown, test_upload_host_roots_include_logical_alias.
- Runtime (20): test_point_scroll_vertical_only_does_not_say_right_edge, test_horizontal_request_on_vertical_only_element, test_upload_plain_by_label_and_alias, test_upload_hidden_button_label_and_iframe, test_upload_omitted_target_one_and_many, test_upload_rejects_multiple_on_single_input, test_upload_clear_empties_the_input, test_upload_inline_file_reaches_the_dom, test_upload_path_not_allowed, test_upload_file_not_found_names_the_root, test_upload_file_too_large, test_upload_no_upload_mount, test_upload_no_file_input, test_upload_not_found_reports_frames, test_upload_no_session, test_upload_timeout, test_upload_does_not_write_the_mount, test_upload_log_records_names_not_contents, test_upload_needs_files_unless_clear, test_upload_every_declared_error_has_a_detail.
- `uv run scripts/check.py` passed (no output, exit 0).
- Repo pytest: 79 passed.
- Runtime pytest: 93 passed, 3 warnings (existing pydantic serializer notes on bare scroll/click arguments).

Next action:
None. Both brief 18 commits are local. Do not push.

Unresolved (non-blocking):
- Smoke in a real container is unverified on this box (no container engine). CI/NABU runs `runtimes/browser/contrib/smoke_container.py`.
- Do not push. Outer agent deploys to NABU.
