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
