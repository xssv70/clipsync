"""GUI scenario test. Needs a display (on Linux: xvfb-run -a python3 test_gui.py).
WARNING: it replaces your clipboard content, so run it only on purpose: set HELPER_GUI_TEST=1."""
from pathlib import Path
import os
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'App'))
import app
import core

try:
    import tkinter
    from tkinter import messagebox, ttk
except ImportError:
    tkinter = None


def widgets(parent):
    for child in parent.winfo_children():
        yield child
        yield from widgets(child)


@unittest.skipUnless(tkinter and os.environ.get('HELPER_GUI_TEST') == '1', 'set HELPER_GUI_TEST=1 on a machine with a display')
class GuiTests(unittest.TestCase):
    def test_work_tab_scenario(self):
        temp = tempfile.TemporaryDirectory(prefix='Помощник-gui-')
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        project, downloads, install = base / 'проект', base / 'Загрузки', base / 'Установка'
        project.mkdir()
        downloads.mkdir()
        core.atomic(project / 'bot/main.py', b'print(1)\n')
        core.atomic(project / 'requirements_worker.txt', b'aiogram\n')
        settings = app.Settings.create(project, downloads)
        app.setup(settings, install, auto_start=None)
        worker = app.start_worker(install)
        opened, results = [], {}

        def press(window, label):
            button = next(w for w in widgets(window) if isinstance(w, ttk.Button) and w.cget('text') == label)
            button.invoke()

        def pump(seconds, until=None):
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                tkinter.Tk.update(results['root'])
                if until and until():
                    return True
                time.sleep(0.1)
            return until() if until else True

        def scenario(root):
            results['root'] = root
            pump(1.2)
            root.task_entry = None
            press(root, 'Скопировать передачу для нового чата')
            results['start'] = root.clipboard_get()
            pump(2.5)
            self.assertTrue(core.clipboard_bundle(root.clipboard_get()) is None, 'own copy must not be treated as an answer')
            self.assertFalse((downloads / 'x').exists())
            self.assertEqual(list(downloads.glob('HELPER_buffer_*')), [])
            root.clipboard_clear()
            root.clipboard_append('Пришлите `bot/main.py` и `requirements_worker.txt`, а также `нет.py`')
            press(root, 'Собрать файлы, которые просит чат')
            results['files'] = root.clipboard_get()
            pump(2.5)
            self.assertEqual(list(downloads.glob('HELPER_buffer_*')), [], 'own bundle must not be re-applied')
            root.clipboard_clear()
            root.clipboard_append('Готово.\n=== FILE: Docs/ПЕРЕДАЧА.md ===\n# Передача\nсделано A\n=== END FILE ===\n')
            results['docs'] = pump(15, lambda: (project / 'Docs/ПЕРЕДАЧА.md').exists())
            root.clipboard_clear()
            root.clipboard_append('=== FILE: bot/main.py ===\nprint(2)\n=== END FILE ===\n')
            pump(2.5)
            tops = [w for w in widgets(root) if isinstance(w, tkinter.Toplevel)]
            results['dialog'] = len(tops)
            if tops:
                with patch.object(messagebox, 'askyesno', return_value=True):
                    press(tops[0], 'Подтвердить применение')
            results['code'] = pump(15, lambda: (project / 'bot/main.py').read_bytes() == b'print(2)\n')
            root.clipboard_clear()
            root.clipboard_append('=== EDIT: bot/main.py ===\n<<<<<<< SEARCH\nprint(2)\n=======\nprint(3)\n>>>>>>> REPLACE\n=== END EDIT ===\n=== NOTE ===\nсменил вывод на тройку\n=== END NOTE ===\n')
            pump(2.5)
            tops = [w for w in widgets(root) if isinstance(w, tkinter.Toplevel)]
            results['edit_dialog'] = len(tops)
            if tops:
                with patch.object(messagebox, 'askyesno', return_value=True):
                    press(tops[0], 'Подтвердить применение')
            results['edit'] = pump(15, lambda: (project / 'bot/main.py').read_bytes() == b'print(3)\n')
            meta = core.metadata(project)

            def noted():
                parts = [(meta / name).read_text(encoding='utf-8') for name in (core.NOTES_PENDING, core.JOURNAL) if (meta / name).is_file()]
                return 'сменил вывод на тройку' in ''.join(parts)

            results['note'] = pump(20, noted)
            root.clipboard_clear()
            root.clipboard_append('=== EDIT: bot/main.py ===\n<<<<<<< SEARCH\nnothing like this\n=======\nx\n>>>>>>> REPLACE\n=== END EDIT ===\n')
            pump(2.5)
            results['bad_edit_clipboard'] = root.clipboard_get()
            core.atomic(project / 'bot/huge.py', b'def f():\n    pass\n' * 4000)
            root.clipboard_clear()
            root.clipboard_append('Пришли `bot/huge.py:f` и `bot/huge.py:1-2`')
            with patch.object(messagebox, 'askyesno', return_value=False) as ask:
                press(root, 'Собрать файлы, которые просит чат')
            results['fragments'] = root.clipboard_get()
            results['asked_about_large'] = ask.called
            root.clipboard_clear()
            root.clipboard_append('Пришли `bot/huge.py` и `bot/main.py`')
            with patch.object(messagebox, 'askyesno', return_value=False) as ask:
                press(root, 'Собрать файлы, которые просит чат')
            results['whole'] = root.clipboard_get()
            results['asked_whole'] = ask.called
            root.destroy()

        def fake_mainloop(self, n=0):
            scenario(self)

        try:
            with patch.object(tkinter.Tk, 'mainloop', fake_mainloop), \
                    patch('webbrowser.open', side_effect=lambda url: opened.append(url) or True):
                app.launch_gui(install)
        finally:
            app.stop_worker(install)
            deadline = time.monotonic() + 10
            while app.worker_running(install) and time.monotonic() < deadline:
                time.sleep(0.2)
        self.assertTrue(results['start'].startswith(core.FIRST_TIME))
        self.assertIn('print(1)' not in results['start'] and 'bot/main.py', results['start'])
        self.assertEqual(opened, ['https://claude.ai/new'])
        self.assertIn('=== FILE: bot/main.py ===', results['files'])
        self.assertIn('=== FILE: requirements_worker.txt ===', results['files'])
        self.assertNotIn('нет.py', results['files'])
        self.assertTrue(results['docs'], 'documents from a chat answer were not applied')
        self.assertEqual(results['dialog'], 1)
        self.assertTrue(results['code'], 'approved code answer was not applied')
        self.assertEqual((project / 'Docs/ПЕРЕДАЧА.md').read_text(encoding='utf-8'), '# Передача\nсделано A\n')
        self.assertEqual(results['edit_dialog'], 1)
        self.assertTrue(results['edit'], 'approved EDIT answer was not applied')
        self.assertTrue(results['note'], 'the chat note was not recorded')
        self.assertIn('Помощник не смог применить', results['bad_edit_clipboard'])
        self.assertEqual((project / 'bot/main.py').read_bytes(), b'print(3)\n')
        self.assertIn('=== PART: bot/huge.py строки 1-2 ===', results['fragments'])
        self.assertFalse(results['asked_about_large'], 'fragments of a big file must not trigger the big-file question')
        self.assertTrue(results['asked_whole'], 'a whole big file must trigger the question')
        self.assertIn('=== FILE: bot/main.py ===', results['whole'])
        self.assertNotIn('def f():', results['whole'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
