# Checkpoint

Objective:
Brief 18b: Linux Docker CI smoke (run 46984829254, job smoke) reports `file_not_found` for `hello.txt` because `tempfile.mkdtemp` is mode 0700 and the container user (uid 1000) cannot traverse the bind mount. `os.path.lexists` / `isfile` swallow EACCES. Report `file_not_readable` with a chmod fix that names the host path the agent sent, and chmod the smoke upload dir to 0o755 and the file to 0o644 before the launcher starts. Two local commits on main. Do not push. Do not touch NABU. Do not stop containers. Never commit *.txt.

Current state:
- Tip before commit 1 is aadc6c3d68762c06812ed54f6b42e4d583094622 "Add upload tool and mount host working directory read-only into the container" (already pushed). Do not amend aadc6c3 or 3ab902a.
- This process is uid 1000, not root. A mode 0o000 file is stat-able and `os.access(R_OK)` is false. Current `_map_upload_path` returns that path with an empty error. A mode 0o000 directory makes `os.stat` of a child raise EACCES, and the current code returns `file_not_found`.
- Commit 1 is tests only. They fail on aadc6c3. Implementation is the next commit.

Decisions:
- Version bump is 1.1.0. A new error code is additive. Inputs and outputs stay the same.
- Tests use mode 0o000 on a file and on a parent directory, and skip when `os.geteuid()==0`.
- Detail uses the path string the agent sent, `os.getuid()`, `chmod o+r`, `chmod o+x` on each folder up to the mounted folder, and inline. The container realpath stays out of the detail.
- `path_not_allowed` and the containment check stay first. ENOENT stays `file_not_found`. EACCES and EPERM become `file_not_readable`. A successful stat of a regular file still checks `os.access(real, os.R_OK)`.
- `file_not_readable` appears in tools.json because `when_to_use` names it. tools.json has no error-code field. The degraded launcher has no catalog error list.
- `file_not_readable` is inserted after `file_not_found`. The exact `UPLOAD_ERRORS` tuple and the version `1.0.0` assert change in commit 2, with the manifest.
- Smoke proof on this box is a source assertion. No container engine is installed here.

Files changed:
- tests/test_brief18.py
- runtimes/browser/tests/test_brief18.py
- research-progress.md (this file)

Commands that worked / failed:
- CI run 46984829254 job smoke: `upload failed: {"code": "file_not_found", "detail": "hello.txt was not found. Allowed host roots: /tmp/agent-tools-smoke-upload-1ao7008w. Relative paths resolve against the host root."}`
- Repo `pytest tests/test_brief18.py`: 2 failed, 3 passed. Failed: `test_file_not_readable_is_declared_and_published`, `test_smoke_chmods_upload_dir_before_launcher`.
- Runtime `pytest runtimes/browser/tests/test_brief18.py -k "unreadable or file_not_readable or missing_upload"`: 3 failed, 1 passed, 20 deselected. Failed: `test_unreadable_upload_file_is_file_not_readable` (map returned the path and an empty code), `test_unreadable_upload_directory_is_file_not_readable` (code was `file_not_found`), `test_file_not_readable_detail_names_chmod`. Passed on aadc6c3: `test_missing_upload_file_stays_file_not_found`.

Next action:
Implement `file_not_readable` in interact.py, declare it on upload 1.1.0, name it in when_to_use and tools.json, add the error-detail snippet, chmod the smoke upload dir, add the README sentences, then run check.py, repo pytest, and runtime pytest.

Unresolved (non-blocking):
- A real container smoke is unverified on this box (no container engine). CI runs `runtimes/browser/contrib/smoke_container.py --engine docker`.
- Do not push. Outer agent deploys to NABU.
