# Offline setup and airplane-mode check

Do this once, with internet, before a review. Nothing downloads at demo time.

## Setup (6 steps)
1. Install Ollama from ollama.com (about 1 GB installed).
2. Set `OLLAMA_MODELS` to a folder on a drive with space (for example `D:\ollama-models`), then restart Ollama.
   Models are never written inside the project; `ADHYAKSH_MODELS_DIR` does the same for the other models.
3. Run `setup_offline.bat`: starts Ollama and pulls `llama3.2:1b` (about 1.3 GB), then asks it a test question.
4. Run `python -m adhyaksh.prefetch` to download the optional models: YOLOv8 nano and classifier (about 11 MB),
   faster-whisper base (about 145 MB), multilingual embeddings (about 240 MB). RapidOCR (about 24 MB) comes with pip.
5. Run `python -m adhyaksh.doctor`. Every required line must say PASS; each FAIL prints its fix command.
6. Airplane-mode test: the checklist below.

Total extra disk: about 1.7 GB (1.3 GB language model plus about 0.4 GB optional models).

## Airplane-mode checklist
Turn Wi-Fi off (or enable airplane mode), then start `.\run.bat`.
- [ ] Sidebar says `Language model: ollama (on this PC)`.
- [ ] "what time is it" and "open notepad" work at once (no model is called).
- [ ] "remember that my car is Audi", then "what is my car" answers Audi.
- [ ] "remind me in 20 minutes to stretch" is set; "list my reminders" shows it.
- [ ] A notebook question answers with a [1] citation.
- [ ] "explain how vaccines work" shows Thinking, then streams an answer.
- [ ] "what can you do" answers from the built-in FAQ even if Ollama is stopped.
- [ ] A photo: text is read (OCR) and objects are detected.
- [ ] Stop Ollama and ask an open question: one line says to start Ollama or add a key (never "cloud use is off").
- [ ] Wi-Fi on again: questions still work (cloud is used only with a key and consent).
