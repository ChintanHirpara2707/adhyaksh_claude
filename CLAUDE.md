# CLAUDE.md

Goal: ADHYAKSH is a private, local-first, multilingual (English, Hindi, Gujarati, Hinglish, Gujlish) assistant for a Windows laptop. It understands typed or spoken commands and safely controls files, apps, processes, reminders, clipboard and system status; answers from notebook sources with citations; remembers facts; reads text and objects in images; and uses an optional language model (Ollama local, or Groq/Gemini with consent) for open questions.

Stack: Streamlit UI (app_pages/ call adhyaksh/services/, never tools directly), Python 3.11/3.12, SQLite, scikit-learn intent models (TF-IDF + LogReg, calibrated SVM; PyTorch MLP untested on target), rule layer plus native tool-calling agent, YOLOv8 vision, optional local faster-whisper, fastembed and rapidocr (see requirements-optional.txt).

## Run, test, train
- Run: `.\run.bat` (Windows) or `./run.sh`; starts `streamlit run app.py`. Background engine: `python -m adhyaksh.server` (127.0.0.1:8765, token in data/server_token); desktop HUD: `python -m hud`.
- Test (changed files only): `.venv\Scripts\python.exe -m pytest tests\test_<name>.py -q`.
- Full suite and both evals: once at the end of a phase only: `python -m pytest tests -q --ignore=tests/test_tools.py`, `python tests/eval/run_eval.py` (must stay at least 398/399), `python tests/eval/run_real_eval.py --label "<phase>"` (must not drop).
- Train: `python -m adhyaksh.nlu.dataset validate`, then `python -m adhyaksh.nlu.train --all` (rewrites docs/RESULTS.md).

## Map (one line per area)
- `app.py` entry and navigation; sidebar groups come from `adhyaksh/services/shell.py`.
- `app_pages/` chat, memory, tools, vision, performance, model_lab, activity, health, settings.
- `adhyaksh/services/` the only layer pages may call; wraps chat, memory, tools, settings, health.
- `adhyaksh/chat/` engine.handle_message (mode chat or cowork), router (rules and slot extractors), identity, context.
- `adhyaksh/agent/` native.py tool-calling loop (budgets, loop guard, ask_user), registry.py tools (schema-validated).
- `adhyaksh/llm/` toolcall.py (native or JSON tool calling, validation, self-repair); providers groq, gemini, ollama, openai_compat, wiki; consent-gated; calls go through net.py.
- `adhyaksh/nlu/` lexicon, entities, frames (action + negation + target), factorized heads, dataset, features, models, train, evaluate, registry (MIN_GAP rejection).
- `adhyaksh/tools/` files, office, apps, processes, reminders, clipboard, system, boost, features, when, audio, display, network, power, windows, screen, web.
- `adhyaksh/safety/` policy (levels L0 read, L1 reversible, L2 destructive needs confirmation, L3 blocked), verify (post-condition checks, retryable and hint), confirm, audit.
- `adhyaksh/rag/` notebook sources: loader, chunker, embedder, retriever, answerer, sources.
- `adhyaksh/server.py` local engine (FastAPI, host/origin/token checks), `events.py` state bus, `watchdog.py`, `client.py` (console uses the engine when running), `autostart.py`; `adhyaksh/voice/pipeline.py` native voice (off by default); `hud/` desktop ring (tkinter, Ctrl+Alt+A).
- `adhyaksh/memory/` (facts.py structured parser, store.py update, recall, forget), `adhyaksh/vision/`, `adhyaksh/voice/` (bridge, speech, stt, browser component); `adhyaksh/persona.py` one voice for prompts and replies.
- `tests/` pytest; `tests/eval/` regression and real-world evals; `data/test_real.csv` 238 hand-written commands.
- `packaging/` PyInstaller spec; `.github/workflows/ci.yml`; `docs/` all detail.

## Rules for agents
- Never print keys or .env values; keys live only in the git-ignored `.env`. Cloud use needs the `cloud_consent` setting.
- Every OS action goes through `safety.policy.run_guarded`; never weaken a level without being asked. Closing apps has no confirmation (requested); delete and process end keep L2.
- Never launch Chrome, WhatsApp or other apps in tests; mock OS calls. Never push to GitHub unless asked; work on a branch and commit.
- No emojis anywhere. No eval/exec on user text. Expected failures return `Result`, never raise.
- One small task at a time. After a change that lowers either eval, revert it.
- Restart Streamlit fully after changing any imported module; a new page needs an entry in `services/shell.py` and an icon in `adhyaksh/ui/icons.py`.
- Keep disk light: record the size of any new dependency; model files go in `models/` (git-ignored; override with ADHYAKSH_MODELS_DIR).

## Status
Branch history: P0 to P7 done and merged to main (agent with native tool calling, notebooks, local voice, Cowork tools, OCR and vision, service layer, Health page, CI, packaging). Real eval 237/238 offline (tuned by the same agent, so optimistic).
Untested on the Windows target: agent with a real model, local speech recognition, wake word, PDF loading, process end, reminders, PyInstaller build, CI. Hand-test list: docs/UPGRADE_LOG.md.
Branch jarvis-upgrade (not merged): Phases 1 (universal brain and NLU), 2 (structured memory, verification and recovery, OS and web tools, persona) and 3 (background engine, native voice, desktop HUD) done; see docs/JARVIS_PLAN.md Status and docs/UPGRADE_LOG.md (hand-test list). Tests are offline by construction (tests/conftest.py).
Branch phase4 merged into main (2026-11-21, not pushed): product UI 4a to 4f done, plus fixes from real use (notebook fallback, Store apps, tab close, one Reply with voice switch) (streaming, Voice page, composer, conversations sidebar, message actions, light and dark theme for native widgets from ui/theme.py TOKENS); screenshots with `python tests/screens/capture.py <label>` (installed Edge, no Playwright); hand checks in docs/UPGRADE_LOG.md.
Branch fix-audit (2026-11-28, merged into main): file questions answer from the notebook and never delete, slot answers must look like a name, create writes given text, facts update, full names and nicknames, capabilities in the model prompt.
Branch models-capabilities (merged into main, PR 3): capabilities list the models used; model questions answer from it.
Branch review-ready (2026-12-08, merged into main, PR 4): provider chain `auto` (cloud, Ollama llama3.2:1b, cache, FAQ), thinking bubble with stages and Stop, first-token deadline, `python -m adhyaksh.doctor`, `prefetch`, `setup_offline.bat`.
Offline demo steps and airplane-mode checklist: docs/OFFLINE.md; tests/test_no_network.py refuses every socket.
Evals (measured 2026-12-08 on review-ready): regression 398/399, real 237/238, NLU 38/38 polarity, 51/51 slots, 29/29 negation (must stay at 100% polarity and negation); full suite 1312 passed, 2 skipped.

Details (read only when needed): docs/PROJECT_NOTES.md, FILES.md, CONFIG.md, DATABASE.md, TESTS.md, ROADMAP.md, UPGRADE_LOG.md, JARVIS_PLAN.md.