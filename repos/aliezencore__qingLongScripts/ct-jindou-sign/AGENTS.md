# Repository Guidelines

## Project Structure & Module Organization

Python scripts automate China Telecom check-in and reward tasks locally or through QingLong.

- `main.py`: environment configuration, account parsing, authentication, API clients, and task orchestration.
- `get_deviceid.py`: one-time device authorization server; its HTML, CSS, and JavaScript are embedded in the Python file.
- `purecrypto.py`: dependency-free cryptographic fallback compatible with the subset of PyCryptodome used here.
- `requirements.txt`: required Python dependencies; PyCryptodome remains optional.
- `.env.example` and `README.md`: configuration examples and deployment instructions.

Keep all three Python modules together when deploying.

## Build, Test, and Development Commands

Run commands from `ct-jindou-sign/` with Python 3:

- `python -m pip install -r requirements.txt`: install required dependencies.
- `python -m py_compile main.py get_deviceid.py purecrypto.py`: check Python syntax without executing tasks.
- `python purecrypto.py`: run offline cryptographic assertions; expect `purecrypto self-test OK`.
- `python get_deviceid.py --no-browser`: serve the authorization page at `http://127.0.0.1:8765/`.
- `python main.py`: execute configured tasks using real accounts and service APIs.

No build step is required. Set `CT_PHONE` and `CT_PASSWORD` in the shell or QingLong; `.env.example` is documentation, and `.env` files are not automatically loaded.

## Coding Style & Naming Conventions

Use four-space indentation, `snake_case` functions and variables, `PascalCase` classes, and uppercase constants. Follow surrounding single-quoted strings and Chinese comments and user-facing messages. Preserve external API field names exactly. Keep configuration under the `CT_` prefix and update both configuration documentation files when adding options. No formatter or linter is configured; avoid unrelated reformatting.

## Testing Guidelines

Run `python -m unittest discover -s tests -v`, syntax checks, and the crypto self-test before submitting changes. Tests use standard-library unittest; no coverage threshold is configured. Name tests `tests/test_<feature>.py` and mock HTTP responses. Cover account parsing, task decisions, and failure handling. Crypto changes should preserve both optional-library and fallback behavior. Live runs can send SMS or spend reward beans; use controlled accounts and restrict `CT_TASKS` to the affected task.

## Commit & Pull Request Guidelines

Use short imperative subjects, such as `Fix token cache refresh`. Keep changes focused on one script project. PRs should describe behavior changes, validation commands and results, relevant issues, and configuration impacts. Include screenshots for authorization-page changes.

## Security & Configuration Tips

Never commit credentials, SMS codes, tokens, or `.ct_cache.json`. Mask phone numbers in logs and review attachments for secrets. Keep the authorization server bound to localhost unless LAN access is explicitly needed.
