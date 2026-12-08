# ADHYAKSH

A private, local-first desktop assistant for Windows that understands English, Hindi, Gujarati and code-mixed
Hinglish and Gujlish. It works with files, applications, system information, memory, documents (notebooks with
cited answers), reminders, the clipboard, voice and images. It runs fully offline. A cloud language model (Groq or Gemini)
is used only if you add a key and allow cloud use. A local model through Ollama needs neither.

Built with Streamlit, scikit-learn intent models, SQLite and a safety gateway that checks and logs every action.

## Features

| Area | What it does |
|---|---|
| Chat | Commands and questions in five language styles; rules first, then a trained intent model, then an optional language model with tool calling |
| Files and apps | Create, read, write, list, rename and delete files inside allowed folders; open and close allow-listed applications |
| Memory | "Remember that my car is an Audi", then "what is my car" |
| Notebooks | Attach PDF, DOCX or text files; answers cite their sources; per-source summaries and removal |
| Cowork | Running programs and their memory use, ending a program (with confirmation), reminders, clipboard, multi-step requests |
| Voice | Browser or fully local speech-to-text (faster-whisper), wake word, barge-in, spoken confirmations |
| Vision | Object detection with positions, sizes and colours; reading text in photos and on the screen (offline OCR) |
| PC Performance | CPU, RAM and disk use; cleaning old temp files (with confirmation) |
| Health | Every dependency, model file, setting and service with its state |

## Requirements

- Windows 10 or 11 (primary target; most features also run on macOS and Linux)
- Python 3.11 or 3.12
- About 1.5 GB of free disk for the required packages; optional models need more (see below)

## Install

The versions in `requirements-core.txt` are pinned and were tested with Python 3.12.4 on Windows. On a laptop the
install takes about 5 to 8 minutes and training the intent models about 30 seconds.

### Windows: the short way

Clone the repository and double-click `run.bat`. On the first start it creates a virtual environment, installs
`requirements-core.txt`, trains the intent models once (when none exist yet) and starts the app. Later starts skip
the install and the training.

### Windows: step by step (Command Prompt or PowerShell)

```powershell
git clone https://github.com/ChintanHirpara2707/adhyaksh_claude.git
cd adhyaksh_claude
py -3.12 -m venv venv
venv\Scripts\activate
python -m pip install --upgrade pip
pip install -r requirements-core.txt
python -m adhyaksh.nlu.train --all
streamlit run app.py
```

### macOS or Linux

```bash
git clone https://github.com/ChintanHirpara2707/adhyaksh_claude.git
cd adhyaksh_claude
python3.12 -m venv venv
source venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements-core.txt
python -m adhyaksh.nlu.train --all
streamlit run app.py
```

`python -m adhyaksh.nlu.train --all` trains the intent models once. It needs no PyTorch: that model is skipped with
"No module named 'torch'" and the other two (logistic regression and SVM) are trained; the better one on the
validation split becomes active. It also rewrites `docs/RESULTS.md`.

## Run

Inside the virtual environment run `streamlit run app.py` (or double-click `run.bat` on Windows), then open
http://localhost:8501 in your browser. On the first visit, enter your name and choose the folder ADHYAKSH may work
in.

### Keys for a cloud language model (optional)

The app works fully offline without any key. To use Groq or Gemini, copy the example file and fill in your own key:

```powershell
copy .env.example .env
```

(`cp .env.example .env` on macOS or Linux.) Then turn on cloud use in Settings. `.env` is ignored by git; never
commit it. Ollama runs on your own computer and needs no key.

### Troubleshooting

- `py` or `python3.12` is not found: install Python 3.12 from python.org (on Windows tick "Add python.exe to PATH"),
  then open a new terminal.
- PowerShell refuses `venv\Scripts\activate`: run `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` in
  that window first, or use Command Prompt.
- `pip install` fails to build a package: check that the virtual environment uses Python 3.12
  (`python --version`); the pins were tested with 3.12.4.
- The chat answers "No trained model is active": run `python -m adhyaksh.nlu.train --all` inside the virtual
  environment, then restart the app.
- Port 8501 is already in use (another copy is running): Streamlit moves to the next free port such as 8502 and
  prints the address, or choose one with `streamlit run app.py --server.port 8502`.
- `git status` shows `docs/RESULTS.md` changed after training: that is the new training report. Keep it, or
  discard it with `git checkout docs/RESULTS.md`.

### Optional parts

Each is listed with its size in `requirements-optional.txt`; install only what you need:

| Package | Enables | Packages | Model download |
|---|---|---|---|
| torch (CPU build) | the MLP intent model | about 550 MB | none |
| ultralytics | object detection | about 10 MB, plus OpenCV and other dependencies | 6 to 50 MB per detector, on first use |
| fastembed | multilingual document search | about 28 MB | about 240 MB, from Settings |
| faster-whisper | local speech-to-text | about 140 MB | 75 to 480 MB, from Settings |
| rapidocr_onnxruntime | reading text in images | about 24 MB | none (models included) |

No model is ever downloaded unless you press the download button or use the feature that needs it.

## Retrain the intent models

After changing `data/intents.csv`, check it and train again (inside the virtual environment):

```bash
python -m adhyaksh.nlu.dataset validate
python -m adhyaksh.nlu.train --all
```

Without PyTorch this took 30 seconds on a laptop CPU (measured on a fresh clone); with PyTorch installed the MLP is
trained as well and it takes longer. It rewrites `docs/RESULTS.md`. The Model Lab page can also retrain and switch
models.

## Tests

```bash
python -m pytest tests -q --ignore=tests/test_tools.py
```

```bash
python tests/eval/run_eval.py
```

```bash
python tests/eval/run_real_eval.py --label "my run"
```

```bash
python tests/eval/run_nlu_eval.py
```

The first command runs the unit tests (no network or API key needed). The second is the 399-case regression suite,
the third is the 238 held-out real commands (results in `docs/REAL_EVAL.md`), and the fourth checks that commands
in all five language styles keep their action, polarity and negation (it must stay at 100 percent). GitHub Actions
(`.github/workflows/ci.yml`) runs all four on Windows with Python 3.11 and 3.12.

## Offline use, prefetch and doctor

Run `setup_offline.bat` once (installs the small Ollama model `llama3.2:1b`, about 1.3 GB), then
`python -m adhyaksh.prefetch` (optional vision, speech and embedding models, about 0.4 GB) and
`python -m adhyaksh.doctor` (PASS or FAIL per item with the fix command; exit code 1 if a required item fails; the same
list is on the Health page). The provider is `auto`: your chosen provider, other cloud providers with a key, Ollama,
then saved answers and a built-in FAQ. Steps and an airplane-mode checklist: `docs/OFFLINE.md`.

## Health

The Health page lists every required and optional package with its version, every model file, the database,
free disk space, the language model provider (a key is shown only as present or absent), and any invalid setting.
It also shows recent warnings and errors from the log.

Logs are JSON lines in `data/logs/adhyaksh.jsonl`, one event per line (tool actions, chat messages without their
text, network retries, errors with details). Anything that looks like an API key is removed before it is written.

## Packaging (Windows)

```bash
pip install pyinstaller
pyinstaller packaging/adhyaksh.spec --noconfirm
```

This builds `dist/ADHYAKSH/ADHYAKSH.exe`. Starting it opens the app in the browser. The database, logs and
downloaded models are kept in `data` and `models` next to the program. The `.env` file is never included.

## Privacy and safety

- Everything runs on this computer by default. Cloud use is off until you allow it in Settings.
- API keys go in `.env` (copy `.env.example`) or in Settings, and are never stored in the database or written to logs.
- Actions have four levels: L0 read-only, L1 reversible, L2 destructive (needs your confirmation), L3 blocked. File
  actions are limited to the allowed folders, and system folders are never allowed. Every attempt is written to the
  audit log (Activity page).
- Only allow-listed applications can be opened. No user text is ever run as code.

## Brand font

The sidebar name uses the AGALE font (Agale Regular 1.000 by Pandeka Studio, `static/fonts/`, loaded locally); its files state "Copyright 2025 by Pandeka Studio. All rights reserved." and carry no licence text, so check your licence from Pandeka Studio before sharing or packaging it.

## Project layout

| Folder | Contents |
|---|---|
| `app.py`, `app_pages/` | Streamlit entry point and pages (pages call only `adhyaksh.services` and `adhyaksh.ui`) |
| `adhyaksh/services/` | One service module per page: the functions that page may use |
| `adhyaksh/chat/`, `adhyaksh/agent/` | Message handling, rules, the tool-calling agent |
| `adhyaksh/nlu/` | Training data generator, intent models, evaluation |
| `adhyaksh/tools/`, `adhyaksh/safety/` | Tool actions and the safety gateway with audit log |
| `adhyaksh/rag/`, `adhyaksh/memory/` | Notebooks and document search; personal memory |
| `adhyaksh/voice/`, `adhyaksh/vision/` | Speech and the browser voice control; detection, scene description, OCR |
| `adhyaksh/llm/`, `adhyaksh/net.py` | Language model providers; HTTP with timeouts and retries |
| `tests/` | Unit tests, regression and real-command evals |
| `docs/` | Notes, results, the upgrade log (`docs/UPGRADE_LOG.md`) and design documents |
| `packaging/` | PyInstaller spec and launcher |

## Known limitations

See `docs/PROGRESS.md` and the "Must be tested by hand on Windows" list in `docs/UPGRADE_LOG.md`.
