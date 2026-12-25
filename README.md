# 🧰 ClipSync — Your Copilot for AI Chats & Code

**Stop copy-pasting between AI chats and your project.**
ClipSync watches what you do, collects files an AI asks for,
applies proposed edits safely, and pushes them to your VPS —
all from one dashboard.

## Features

- **Handover Cards** — one-click context for new AI chats: Architect / Executor / Auditor / General
- **File Collector** — auto-gather files from buffer when AI asks
- **Safe Apply** — watches clipboard, applies AI's code edits to the right file, with one-click revert
- **VPS Deploy** — SSH-key based, per-server profiles, timeouts, PROD guard with confirmation
- **Project Map** — fast access to structure, change journal, handover folder
- **Bilingual** — RU / EN, dark / light themes, always-on-top, autostart

## Install

**From source (Python 3.10+):**

    git clone https://github.com/YOUR_USERNAME/clipsync.git
    cd clipsync
    pip install customtkinter
    python ClipSync.pyw

**Windows launcher:** double-click ClipSync.pyw — opens without console window.

## Quick Start

1. **Settings → Project folder** — point to your project
2. Open AI chat, click **Pult → Handover → Architect**
3. When AI asks for files: **Collect files** → paste
4. When AI proposes code: click Copy in chat → ClipSync applies it
5. Happy? **Send to VPS**. Broke something? **Revert**

## Privacy

Runs 100% locally. Never sends your code anywhere. Clipboard watcher and server list stored only on your machine.

## License

MIT — free forever.

## A note from the author

I built this assistant myself, learning as I went — mostly from my own mistakes. I am not a professional developer. I started from zero and figured things out step by step, often the hard way.

Because of that, some parts are still rough: a few status messages are in Russian even when you switch to English, and some features could be nicer. The project name you see in the header is just the folder name of whoever is using it — not a bug.

I am sharing it anyway, because it genuinely helps me every day, and maybe it will help you too. Try it, break it, tell me what is missing. If something does not translate or work right — open an issue, or just fix it yourself. That is the whole point of open source.

Be kind — I am learning too.
