# Checkpoint

Objective:
Brief 18b: Linux Docker CI smoke (run 46984829254, job smoke) reports `file_not_found` for `hello.txt` because `tempfile.mkdtemp` is mode 0700 and the container user (uid 1000) cannot traverse the bind mount. `os.path.lexists` / `isfile` swallow EACCES. Report `file_not_readable` with a chmod fix that names the host path the agent sent, and chmod the smoke upload dir to 0o755 and the file to 0o644 before the launcher starts. Two local commits on main. Do not push. Do not touch NABU. Do not stop containers. Never commit *.txt.

Current state:
- Commit 1 is c7cebf7e36f14c33a85756f201e836865f920629 "Add failing tests for brief 18b". Parent is aadc6c3d68762c06812ed54f6b42e4d583094622 (already pushed). Do not amend either.
- Commit 2 is the implementation commit that contains this file. Upload manifest is 1.1.0. `file_not_readable` sits after `file_not_found`. Tests below pass on this tree.

Decisions:
- Version is 1.1.0. A new error code is additive. Inputs and outputs stay the same.
- `_map_upload_path` keeps containment first. `os.stat` maps EACCES and EPERM to `file_not_readable` and ENOENT to `file_not_found`. A dangling symlink (ENOENT, name still exists) stays `invalid_target`. A regular file that fails `os.access(real, os.R_OK)` is `file_not_readable`.
- The tool detail uses the path string the agent sent, `os.getuid()`, `chmod o+r`, `chmod o+x` on each folder up to the mounted folder, and inline. The container path stays out of the detail.
- `when_to_use` names `file_not_readable`, so the string is in tools.json. tools.json has no separate error-code field. The degraded launcher has no catalog error list.
- The error-detail snippet contains `chmod`. Shared needles are unchanged.
- Smoke script chmods the upload directory to 0o755 and `hello.txt` to 0o644 after creating them and before `_exercise` starts the launcher.
- Playwright Chromium and system Chrome were already installed. No browser install in this session.

Files changed:
- catalog/browser/upload.yaml (1.1.0, `file_not_readable`)
- runtimes/browser/tools.json
- runtimes/browser/agent_tools_browser/interact.py
- runtimes/browser/agent_tools_browser/validate.py
- runtimes/browser/contrib/smoke_container.py
- runtimes/browser/README.md
- runtimes/browser/tests/test_brief17.py
- runtimes/browser/tests/test_brief18.py
- tests/test_brief18.py
- research-progress.md (this file)

Commands that worked / failed:
- CI run 46984829254 job smoke: `upload failed: {"code": "file_not_found", "detail": "hello.txt was not found. Allowed host roots: /tmp/agent-tools-smoke-upload-1ao7008w. Relative paths resolve against the host root."}`
- Commit 1 tests failed on aadc6c3. Repo (2): `test_file_not_readable_is_declared_and_published`, `test_smoke_chmods_upload_dir_before_launcher`. Runtime (3): `test_unreadable_upload_file_is_file_not_readable` (map returned the path and an empty code), `test_unreadable_upload_directory_is_file_not_readable` (code was `file_not_found`), `test_file_not_readable_detail_names_chmod`. `test_missing_upload_file_stays_file_not_found` already passed on aadc6c3.
- `uv run scripts/check.py` passed (no output, exit 0).
- Repo pytest: 81 passed.
- Runtime pytest: 97 passed, 3 warnings (existing pydantic serializer notes on bare scroll/click arguments).

Next action:
None. Both brief 18b commits are local. Do not push.

Unresolved (non-blocking):
- A real container smoke is unverified on this box (no container engine). CI runs `runtimes/browser/contrib/smoke_container.py --engine docker`.
- Do not push. Outer agent deploys to NABU.
