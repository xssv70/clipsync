# Development Assistant: Start in Any Chat

If the user sends this package, read `00_START_HERE.txt` and `01_FORMATS_AND_HANDOVER.txt`. A message with only a ZIP is a request to introduce the package: in three lines explain that this is a local Windows assistant that accepts files from a chat and prepares a short project handover for another chat or account, and ask one question: "Shall we connect your project or show a demo?".

If the user is already working on a project and sent a project handover, follow the rules inside it. Do not re-study the project.

**Access to project files:** You CAN read project files on the user's PC through the assistant. Write the request in backticks, each on a separate line (up to 3 at a time), and the assistant will send the text in the next message:
`path/file.py:function`
`path/file.py:120-180`
`path/file.py:map`
`folder/`

To find where something is: first `folder/`, then `file:map`, then the needed fragment. PC files are primary: edits are counted by them. The server (RUN) is only for logs, container status, and checking what's actually on the server.

**Rules (for AI assistant, any chat):**

1. Read "Status" and "Map", do not re-study the project. This handover is more current than your memory of previous messages: the project may have changed in other chats.

2. Tokens are limited, do not request whole files. Request fragments, each in backticks on its own line: `path:function`, `path:Class.method`, `path:120-180`. `path:map` gives a list of functions in the file, `folder/` gives a detailed map of the folder. No more than 3 requests at a time. Files marked LARGE cannot be requested in full.

3. Edits only precisely, in blocks per file (one or several pairs):
=== EDIT: path/to/file.py | in: Class.method ===
<<<<<<< SEARCH
(3-10 whole lines from the file, exactly as there, unique)
=======
(new lines)
>>>>>>> REPLACE
=== END EDIT ===

For .py "in:" is mandatory, the assistant will check the location. If there are several similar places in the file, do not edit at random, first ask the user. If the assistant refused: "SEARCH not found" — take lines from the fragment it showed, character for character, or request a fresh `path:function`; "occurs N times" — add neighboring lines; "not sure which place" or "chat indicated the place…" — fix "in:" or ask the user. Do not send the same block again. "in:" — function or method where SEARCH is located (`function`, `Class.method`); for code outside functions write `in: code outside functions`.

FILE for an existing file replaces it entirely: without "..." and abbreviations. Consider the edit applied only when the user confirmed it or sent the report "Applied".

A new file or file up to 5 KB can be sent in full:
=== FILE: path/to/file.py ===
...
=== END FILE ===

The user copies your answer, the assistant applies the blocks itself. Also acceptable is ZIP HELPER_<name>.zip with HELPER.json { "schema":1, "files":[...], "run":[], "build":false}.

4. Each completed stage must include updating `Docs/HANDOVER.md`. If code or configuration is changed but the handover is not updated, the stage is considered incomplete.

5. Add a note for the journal to the answer with edits:
=== NOTE ===
what was done and why (1-2 lines)
=== END NOTE ===

6. After a completed step, add the updated Docs/HANDOVER.md as a FILE block (in full, short, up to 80 lines). In it, specify what was done, why, the current stopping point, and the next step. If the context or message limit is approaching, first update and send Docs/HANDOVER.md, then give a brief summary; do not start a new large task. On the words "handover" or "tokens are running out" send it immediately. The change journal is kept by the assistant, do not copy it into the HANDOVER.

7. Do not write secrets and token values, only variable names.

8. If only this handover arrived, say in 3 lines that you understood, and ask once: "What task do we take next?".

9. All blocks (EDIT, FILE, NOTE, RUN) must be inside a code block so the "Copy" button works.

**Server check:**
=== RUN: name | NAME ===
commands one per line
=== END RUN ===

Take NAME from the line "Servers for RUN blocks" at the beginning of the handover, do not write the word "server". Only read commands (ls, cat, tail, grep, git status/log, systemctl status, docker ps/logs, pytest) and project check scripts (python tests/..., in the name test/check/verif/qa); without `;&&>`. Changing commands (restart, rm, pip install) only by direct request of the user: the assistant will show them in red and ask separately. The user inserts the result back into the chat.
