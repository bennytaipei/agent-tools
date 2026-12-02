# Checkpoint

Objective:
Brief 18: add `browser.upload` so an agent can put a host file into a page `<input type=file>` on the first call, plus fix `_edge_note` wording for vertical-only point scrolls. Two local commits on main (failing tests, then implementation). Do not push. Do not touch NABU. Do not stop containers. Never commit *.txt.

Current state:
- Pre-change tip is 3377d2ccfe5a4ce8f4fd5b9e7c97d71a455522a4 "Record brief 17b checkpoint." Commit 1 tests fail on that code.
- Commit 1 is tests and fixtures only. They fail. Implementation is not started.

Data shape (decided):
- Host files live on the host (NABU macOS). Chromium runs in Podman/Docker and sees only launcher mounts.
- Launcher bind-mounts ONE host directory READ-ONLY at container path `/uploads`.
  - Host dir = `$AGENT_TOOLS_UPLOAD_DIR` if set, else the launcher's physical working directory (`pwd -P`).
  - Podman and Docker: `-v "<dir>:/uploads:ro"`. No `:U`. Never chown host files.
  - Skip the mount and set no upload env when the dir is `/`, or is `$HOME` itself and `AGENT_TOOLS_UPLOAD_DIR` is unset, or does not exist. Log one launcher line saying why. Upload still works with inline content in that case.
  - Pass `-e AGENT_TOOLS_UPLOAD_ROOT=/uploads` and `-e AGENT_TOOLS_UPLOAD_HOST_ROOTS=<dir>[:<logical $PWD if different from pwd -P>]` (colon-separated host aliases so macOS `/tmp` and `/private/tmp` both map).
- Tool maps a host path to a container path: absolute path under any host root -> `/uploads/<rel>`; relative path -> relative to the host root; a path already under `/uploads` is accepted. Then `os.path.realpath`, and require the result stays inside `/uploads` (no `..`, no symlink escape). Must be a regular file.
- Inline fallback: `inline` = list of `{name, content_base64}`. Server writes each to a fresh temp dir inside the container (cleaned up after) and uploads it. Needs no mount.
- Caps: `AGENT_TOOLS_UPLOAD_MAX_BYTES` default 52428800 (50 MB) total across `files`+`inline`. Inline decoded total cap 5 MB. Max 20 files. Over cap -> `file_too_large`.
- Tool never writes under `/uploads`. Never logs file contents; log only names and sizes.
- Tool never picks a model.

Decisions:
- Two commits, messages fixed by the brief. Tests-only commit first; they must fail on current code.
- Published input schema is one flat object. No oneOf/anyOf at any depth. additionalProperties false.
- `clear: true` allows empty files/inline. Otherwise at least one of files/inline is required, enforced in code with `invalid_target` plus detail.
- Bare string `files` is wrapped. Bare string target reuses `_resolve_bare`.
- Hidden file inputs use `set_input_files` with no click. Other targets use `expect_file_chooser` (~3000ms) around a click.
- More than one file on an input without `multiple` -> `invalid_target` (do not drop files).
- Result includes uploaded object plus the usual screenshot fields. Short wait <=500ms for change handlers before the screenshot.
- Tool count becomes ten. Update every place that says nine.
- Scroll nit: `_edge_note` picks the axis from what the element can scroll when the request has no axis preference. A requested axis the element cannot scroll at all says `cannot scroll horizontally (scroll_width == client_width)` (or the vertical twin) and suggests the other axis / a different target. Real edge messages stay.
- Smoke container path cannot run here (no container engine). Unit-level `python -m py_compile` only. Unverified until CI/NABU.
- Assumption: "3377d2c" in the Done line is the pre-brief tip the author expected; if HEAD differs, record the actual SHA the failing tests were written against.

Files changed:
- research-progress.md (this rewrite)

Commands that worked / failed:
- Repo pytest tests/test_brief18.py and launcher -k upload: 9 failed on 3377d2c. Names:
  - test_upload_manifest_is_one_flat_object (missing catalog/browser/upload.yaml)
  - test_published_tools_include_upload
  - test_smoke_script_lists_upload_and_compiles
  - test_upload_mounts_cwd_read_only
  - test_upload_dir_overrides_cwd
  - test_upload_dir_set_to_home_still_mounts
  - test_upload_skips_home_root_and_missing
  - test_podman_upload_mount_has_no_chown
  - test_upload_host_roots_include_logical_alias
- Runtime pytest runtimes/browser/tests/test_brief18.py: 20 failed in 12.32s. The horizontal point scroll note is "already at its right edge (scroll_left 0 of 0)". The to-less vertical point scroll has no note. upload is missing. Names:
  - test_point_scroll_vertical_only_does_not_say_right_edge
  - test_horizontal_request_on_vertical_only_element
  - test_upload_plain_by_label_and_alias
  - test_upload_hidden_button_label_and_iframe
  - test_upload_omitted_target_one_and_many
  - test_upload_rejects_multiple_on_single_input
  - test_upload_clear_empties_the_input
  - test_upload_inline_file_reaches_the_dom
  - test_upload_path_not_allowed
  - test_upload_file_not_found_names_the_root
  - test_upload_file_too_large
  - test_upload_no_upload_mount
  - test_upload_no_file_input
  - test_upload_not_found_reports_frames
  - test_upload_no_session
  - test_upload_timeout
  - test_upload_does_not_write_the_mount
  - test_upload_log_records_names_not_contents
  - test_upload_needs_files_unless_clear
  - test_upload_every_declared_error_has_a_detail

Next action:
Commit the failing tests, then implement upload, the read-only mount, and the edge-note fix.

Unresolved (non-blocking):
- Smoke in a real container is unverified on this box.
- Do not push. Outer agent deploys to NABU.
