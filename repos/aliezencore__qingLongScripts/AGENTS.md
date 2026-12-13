# Repository Guidelines

## Project Structure & Module Organization

This repository groups independent Python scripts for QingLong:

- `ct-jindou-sign/`: Telecom task runner, device authorization helper, cryptographic fallback, and `tests/`.
- `china-unicom/`: Unicom task runner and its dependency and configuration examples.
- `tyqh/`: Unified Tomato (Tongyi Qiehuang) mini-program runner with RSA/AES request encryption.
- `wps-daily-tasks/`: WPS daily task runner using cookie authentication, optional concurrency and proxy.
- Root `README.md`: project index and deployment paths. Each project maintains its own README and requirements.

Keep Telecom's three Python modules together. Unicom currently uses one script with configuration in `globalConfig`; `tyqh` and `wps-daily-tasks` each use one script with switches near the top of the file (`TYQH_INVITE_OPT_IN`, `CFG_MODULES`). There is no shared application package or asset build pipeline. Follow the additional Telecom contributor guide when editing that directory.

## Build, Test, and Development Commands

No build step is required. From the repository root, install the relevant dependencies with `python -m pip install -r ct-jindou-sign/requirements.txt`, `python -m pip install -r china-unicom/requirements.txt`, `python -m pip install -r tyqh/requirements.txt`, or `python -m pip install -r wps-daily-tasks/requirements.txt`.

For Telecom validation, enter `ct-jindou-sign/` and run:

```sh
python -m unittest discover -s tests -v
python -m py_compile main.py get_deviceid.py purecrypto.py
python purecrypto.py
```

For the other projects, run `python -m py_compile china-unicom/chinaUnicom.py`, `python -m py_compile tyqh/tyqh.py`, or `python -m py_compile wps-daily-tasks/WPS.py` from the root. Actual runner commands contact live services; Unicom's `UNICOM_TEST_MODE=query` still logs in and may send notifications.


## Coding Style & Naming Conventions

Use four-space indentation, `snake_case` functions, `PascalCase` classes, and uppercase constants. Preserve external API field names and existing Chinese messages. Follow neighboring code and avoid unrelated formatting. No formatter or linter is configured. Update the relevant README and `.env.example` whenever configuration changes.

## Testing Guidelines

Telecom uses standard-library `unittest`; name tests `test_<behavior>.py` and mock network responses. Unicom, `tyqh`, and `wps-daily-tasks` have no automated regression suite yet. No coverage threshold is configured. Use offline checks for routine changes and obtain explicit authorization before live account operations.

## Commit & Pull Request Guidelines

Use concise imperative commit subjects, such as `Fix Telecom token refresh`. Keep changes focused on one project. PRs should include the behavior change, affected configuration, linked issues where relevant, and validation results. Include screenshots for authorization-page changes.

## Configuration Hygiene

Keep credentials in environment variables. Never commit real `.env` files, cookies, login caches, notification credentials, or account logs. Review staged files before publishing. Every script requires single-instance execution to avoid concurrent account and cache operations.
