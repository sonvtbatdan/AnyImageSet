# AnyImageSet: rules for Claude

- Reply in Vietnamese. Driven headless by AnyVideo (`main.py --batch <spec>`), so changes to the batch spec, `_lanes/`, `inbox/` or output naming must be checked against `AnyVideo/CONTRACT.md`.
- Run: `run.bat` (`.venv\Scripts\python.exe main.py`). UI = pywebview + `ui/index.html`. Build: `build.bat` (PyInstaller, `AnyImageSet.spec`).

## Map

- `main.py` (API/window/CLI), `engine.py` (generation flow), `gemini_driver.py` + `core_gemini.py` (drive gemini.google.com via CDP, WebView2), `batch.py` (batch runner), `multi.py` + `workqueue.py` + `accounts.py` (multi-account lanes, shared work queue), `store.py` (sets/objects/prompt import), `winwatch.py`, `wmremove.py` (still-image watermark; GIF uses the exe).
- Account tiers free/plus/pro: `accounts.required_tier` / `eligible`.

- Cổng web: `portal/` (Cloudflare Worker + D1 + KV, API ở `portal/API.md`), `portal_agent.py` (nhận đơn → batch → đẩy ảnh), `magenta_cut.py` (cắt nền FF00FF, unmix mép), `postproc.py` (asset: tách nền dự phòng bằng AnyPNG + cắt viền trống, không resize); Hook.MD mẫu ở `portal/public/hook.template.md`. Batch có chế độ `split`.

## Verify (from this folder, `.venv`)

- `tests/test_multi.py`, `test_batch.py`, `test_batch_ask.py` (text-ask mode, `spec.asks`), `test_subject_refs.py`, `test_gif.py` (set format "gif"): fake AnyImageSet processes, no Gemini needed.
- `tests/test_multi_gui.py`, `ui_accounts.py`: real window; run hidden, never focused, kill only your PID.
- Anything that really calls Gemini uses the user's quota/login: only when asked.

## Traps

- Gemini is slow to become ready; sending too early made the app hang ("Not Responding"). Keep the wait-for-ready logic.
- Edit with the Edit tool or Python (UTF-8), not PowerShell Get/Set-Content.
