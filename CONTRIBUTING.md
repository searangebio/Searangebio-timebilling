# Contributing

Thanks for helping! This is a small project, so keep changes small and focused.

1. Fork and branch from `main`.
2. Set up: `python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt`
3. Run the tests: `.venv/bin/pytest -q` (the browser test is skipped if Playwright/Chrome is not installed).
4. The UI lives in `frontend/source-v3.html`. After editing it, run `python tools/build_frontend.py` to regenerate `timebilling/static/index.html` and commit both.
5. Use only fake data in tests, screenshots and issues. Never commit real backups, `.env` files, tokens or client information.
6. Open a pull request describing what and why. By contributing you agree your work is released under the MIT License.

Please be kind and constructive.
