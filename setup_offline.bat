@echo off
rem One-step offline AI: checks Ollama is installed, starts it, downloads the small model (size shown first)
rem and asks it a test question. Prints PASS or FAIL. Models go to OLLAMA_MODELS (or Ollama's own folder),
rem never into this project folder.
cd /d "%~dp0"
if exist venv\Scripts\python.exe (
  venv\Scripts\python.exe -m adhyaksh.llm.setup
) else if exist .venv\Scripts\python.exe (
  .venv\Scripts\python.exe -m adhyaksh.llm.setup
) else (
  python -m adhyaksh.llm.setup
)
pause
