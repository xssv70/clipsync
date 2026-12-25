"""Run with Python 3.10+. The tests work only in temporary directories."""
from pathlib import Path
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'App'))
import app
import core


def make_zip(files, run=None, build=False, explicit_dirs=()):
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w') as package:
        package.writestr(core.MANIFEST, json.dumps(dict(schema=1, files=list(files), run=run or [], build=build)))
        for directory in explicit_dirs:
            package.writestr(directory + '/', b'')
        for name, value in files.items():
            package.writestr(name, value)
    return output.getvalue()


class Tests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='Помощник-тест-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.project = self.root / 'Демо проект'
        self.downloads = self.root / 'Загрузки'
        self.dropbox = self.root / 'Обмен'
        self.install = self.root / 'Установка'
        for path in (self.project, self.downloads, self.dropbox):
            path.mkdir()
        self.settings = app.Settings.create(self.project, self.downloads, self.dropbox)
        self.settings.save(self.install)

    def put(self, name, data, folder=None):
        path = (folder if folder is not None else self.downloads) / name
        path.write_bytes(data)
        return path

    def wait(self, check, note):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if check():
                return
            time.sleep(0.1)
        self.fail(note + ' | ' + app.read_status(self.install))

    def test_filters_and_two_file_names(self):
        for name in ('readme.txt', 'Видео.zip', 'помощник.txt', 'ПОМОЩНИК_1.exe', 'ПОМОЩНИК_1.zip.crdownload',
                     'ПОМОЩНИК_1.zip.exe', 'ещё ПОМОЩНИК_1.txt'):
            self.assertFalse(core.recognized(name), name)
        for name in ('ПОМОЩНИК_план.txt', 'помощник_Код (1).ZIP', 'Помощник_TEST.txt'):
            self.assertTrue(core.recognized(name), name)
        for name in ('ПОМОЩНИК_A.txt', 'ПОМОЩНИК_B.txt'):
            path = self.put(name, b'same text')
            self.assertEqual(core.process(self.project, path)[0], 'FINISHED')
            self.assertEqual((self.project / 'Docs' / name).read_bytes(), b'same text')

    def test_backup_restore_and_guard(self):
        path = self.put('ПОМОЩНИК_ДАННЫЕ.zip', make_zip({'Docs/guide.txt':b'after'}, explicit_dirs=('Docs',)))
        dst = self.project / 'Docs/guide.txt'
        dst.parent.mkdir()
        dst.write_text('before', encoding='utf-8')
        status, report = core.process(self.project, path, self.settings.outbox(), archive_download=True)
        self.assertEqual(status, 'FINISHED')
        self.assertFalse(path.exists())
        self.assertEqual(dst.read_text(), 'after')
        self.assertEqual((self.settings.outbox() / report.name).read_bytes(), report.read_bytes())
        dst.write_text('manual changes', encoding='utf-8')
        with self.assertRaises(ValueError):
            app.undo_last(self.settings)
        self.assertEqual(dst.read_text(), 'manual changes')
        dst.write_text('after', encoding='utf-8')
        job = app.undo_last(self.settings)
        self.assertEqual(dst.read_text(), 'before')
        self.assertTrue((core.metadata(self.project) / 'Резервные копии' / job / 'Входящий файл' / path.name).is_file())

    def test_reject_traversal_aliases_and_unsafe_types(self):
        for names in (('Docs/../../out.txt',), ('Docs/CON.txt',), ('C:/TEMP/file.txt',), ('Docs/one:two.txt',),
                      ('Docs/Folder /read.txt',), ('Docs/Read.txt','Docs/read.txt'),
                      ('Scripts/RUN_ME.bat',), ('Docs/RUN_ME.py',), ('Docs/../hidden.txt',)):
            with self.subTest(names=names):
                package = make_zip(dict.fromkeys(names, b'payload'))
                with self.assertRaises(ValueError):
                    core.unpack('ПОМОЩНИК_ОПАСНЫЙ.zip', package)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as package:
            name = 'Docs/redirect.txt'
            link = zipfile.ZipInfo(name)
            link.create_system = 3
            link.external_attr = (stat.S_IFLNK | 0o777) << 16
            package.writestr(core.MANIFEST, json.dumps(dict(schema=1, files=[name])))
            package.writestr(link, '../../outside')
        with self.assertRaises(ValueError):
            core.unpack('ПОМОЩНИК_ССЫЛКА.zip', buffer.getvalue())
        bad = self.put('ПОМОЩНИК_БИТЫЙ.zip', b'wrong')
        self.assertEqual(core.process(self.project, bad, archive_download=True)[0], 'FAILED')
        self.assertTrue(bad.exists())

    def test_interruption_rollback(self):
        payload = {Path('Docs/pending.txt'): b'intended write'}
        backup, _ = core.prepare(self.project, payload, core.job_id())
        core.atomic(self.project / 'Docs/pending.txt', b'intended write')
        app.recover(self.project)
        self.assertFalse((self.project / 'Docs/pending.txt').exists())
        self.assertEqual(core.read_json(backup / core.PHASE_RECORD)['phase'], 'restored')

    def test_snapshot_excludes_common_private_material(self):
        core.atomic(self.project / 'Docs/instructions.md', b'# Demo')
        core.atomic(self.project / 'Config/demo.ini', b'api_key = dont_export_this_42')
        core.atomic(self.project / 'Source/.env', b'Sensitive')
        core.atomic(self.project / 'Content/map.umap', b'Data')
        with zipfile.ZipFile(core.snapshot(self.project)) as bundle:
            self.assertEqual(set(bundle.namelist()), {'AGENTS.md', 'Docs/instructions.md', '00_ПРОВЕРЬ_ПЕРЕД_ОТПРАВКОЙ.txt'})
            self.assertIn('Какую задачу берём дальше?', bundle.read('AGENTS.md').decode('utf-8'))

    def test_snapshot_keeps_own_rules_and_unreal_descriptor(self):
        own = '# Правила моего проекта\nСохрани авторские решения.\n'.encode()
        descriptor = b'{"FileVersion":3,"EngineAssociation":"5.8"}'
        core.atomic(self.project / 'AGENTS.md', own)
        core.atomic(self.project / 'Demo.uproject', descriptor)
        with zipfile.ZipFile(core.snapshot(self.project)) as bundle:
            self.assertEqual(bundle.read('AGENTS.md'), own)
            self.assertEqual(bundle.read('Demo.uproject'), descriptor)
            intro = bundle.read('00_ПРОВЕРЬ_ПЕРЕД_ОТПРАВКОЙ.txt').decode()
            self.assertIn('прочитай AGENTS.md', intro)
        self.assertEqual((self.project / 'AGENTS.md').read_bytes(), own)

    def test_snapshot_substitutes_start_rule_for_sensitive_project_rules(self):
        private = b'password = not_for_upload_42'
        core.atomic(self.project / 'AGENTS.md', private)
        core.atomic(self.project / 'Private.uproject', b'{"api_key": "dont_export_this_42"}')
        with zipfile.ZipFile(core.snapshot(self.project)) as bundle:
            self.assertNotIn('Private.uproject', bundle.namelist())
            self.assertNotIn(private, bundle.read('AGENTS.md'))
            self.assertIn('Какую задачу берём дальше?', bundle.read('AGENTS.md').decode())
        self.assertEqual((self.project / 'AGENTS.md').read_bytes(), private)

    def test_snapshot_keeps_old_archive_when_files_change_during_export(self):
        from unittest.mock import patch
        core.atomic(self.project / 'Docs/notes.txt', b'before')
        bundle = core.snapshot(self.project)
        previous = bundle.read_bytes()
        core.atomic(self.project / 'Docs/notes.txt', b'after')
        signature = core.snapshot_signature(self.project)
        with patch.object(core, 'snapshot_signature', return_value=()):
            with self.assertRaises(core.SnapshotChanged):
                core.snapshot(self.project, signature)
        self.assertEqual(bundle.read_bytes(), previous)
        with zipfile.ZipFile(core.snapshot(self.project)) as fresh:
            self.assertEqual(fresh.read('Docs/notes.txt'), b'after')

    def test_worker_updates_same_chat_bundle_after_add_edit_and_delete(self):
        app.setup(self.settings, self.install, auto_start=None)
        archive = self.project / core.META / core.SNAPSHOT_NAME
        worker = app.start_worker(self.install)
        self.assertIsNotNone(worker)

        def matches(check):
            try:
                with zipfile.ZipFile(archive) as bundle:
                    return check(bundle)
            except (OSError, KeyError, zipfile.BadZipFile):
                return False

        try:
            self.wait(lambda: matches(lambda bundle: 'AGENTS.md' in bundle.namelist()), 'No initial background snapshot')
            rules = self.project / 'AGENTS.md'
            script = self.project / 'Source/example.py'
            config = self.project / 'Config/DefaultGame.ini'
            core.atomic(rules, b'# Project rules')
            core.atomic(script, b'print("working")')
            core.atomic(config, b'[Settings]\nMode=Test\n')
            self.wait(lambda: matches(lambda bundle: bundle.read('AGENTS.md') == b'# Project rules'
                      and bundle.read('Source/example.py') == b'print("working")'
                      and 'Config/DefaultGame.ini' in bundle.namelist()), 'Snapshot missed new files')
            core.atomic(rules, b'# New project rules')
            script.unlink()
            self.wait(lambda: matches(lambda bundle: bundle.read('AGENTS.md') == b'# New project rules'
                      and 'Source/example.py' not in bundle.namelist()), 'Snapshot missed edit or deletion')
            self.assertEqual(list(archive.parent.glob('*.zip')), [archive])
            before = archive.stat().st_mtime_ns
            core.atomic(self.project / 'Content/map.umap', b'ignored file')
            time.sleep(app.SNAPSHOT_QUIET_SECONDS + 2.5)
            self.assertEqual(archive.stat().st_mtime_ns, before)
            self.assertIn('обновлён', app.read_status(self.install, app.SNAPSHOT_STATUS))
        finally:
            app.stop_worker(self.install)
            self.wait(lambda: not app.worker_running(self.install), 'The worker did not stop')
            self.assertEqual(worker.wait(timeout=5), 0)

    def test_real_worker_and_approval(self):
        app.setup(self.settings, self.install, auto_start=None)
        self.assertTrue((self.install / 'OPEN.cmd').is_file())
        path = self.put('ПОМОЩНИК_ШАГ.txt', 'проверка со спецсимволами №'.encode())
        unrelated = self.put('Черновик.txt', b'user data')
        note = self.put('ПОМОЩНИК_ОБМЕН.txt', b'Test input', self.dropbox / 'inbox')
        upload = self.put('ПОМОЩНИК_КОД.zip', make_zip({
            'Source/hello.py': b'print("source")\n',
            'Scripts/RUN_check.py': b'from pathlib import Path\nPath("Docs/ran.txt").write_text("ran", encoding="utf-8")\n',
        }, run=['Scripts/RUN_check.py']))
        worker = app.start_worker(self.install)
        self.assertIsNotNone(worker)
        try:
            self.wait(lambda: not path.exists(), 'The Windows worker did not sort the downloaded note')
            self.wait(lambda: (self.project / 'Docs' / note.name).exists(), 'Dropbox-like folder did not transfer')
            self.assertTrue(note.exists(), 'Dropbox inbox files must be left in place.')
            self.assertTrue(unrelated.exists())
            self.assertFalse((self.project / 'Source/hello.py').exists())
            self.assertFalse((self.project / 'Docs/ran.txt').exists())
            sha, preview, baseline = app.preview(self.settings, upload.resolve())
            self.assertIn('RUN_check.py', preview)
            self.assertIn('print("source")', preview)
            with self.assertRaises(ValueError):
                app.enqueue(self.settings, self.install, upload.resolve(), 'wrong hash', baseline)
            app.enqueue(self.settings, self.install, upload.resolve(), sha, baseline)
            self.wait(lambda: not upload.exists(), 'The approved exact file did not complete')
            self.assertTrue((self.project / 'Source/hello.py').exists())
            self.assertTrue((self.project / 'Docs/ran.txt').exists())
            self.wait(lambda: len(list((self.dropbox / 'outbox').glob('*.txt'))) == 3, 'Reports not published')
            self.assertTrue(all(p.read_text(encoding='utf-8').endswith('FINISHED\n') for p in (self.dropbox / 'outbox').glob('*.txt')))
        finally:
            app.stop_worker(self.install)
            self.wait(lambda: not app.worker_running(self.install), 'The worker did not stop')
            self.assertEqual(worker.wait(timeout=5), 0)

    def test_approval_uses_reviewed_project_files(self):
        path = self.put('ПОМОЩНИК_ПРАВКА.zip', make_zip({'Source/example.py': b'new'}))
        dst = self.project / 'Source/example.py'
        core.atomic(dst, b'old')
        sha, _, baseline = app.preview(self.settings, path)
        core.atomic(dst, b'different')
        self.assertEqual(core.process(self.project, path, approved=sha, baseline=baseline)[0], 'FAILED')
        self.assertEqual(dst.read_bytes(), b'different')
        sha, _, baseline = app.preview(self.settings, path)
        self.assertEqual(core.process(self.project, path, approved=sha, baseline=baseline)[0], 'FINISHED')
        self.assertEqual(dst.read_bytes(), b'new')

    def test_both_prefixes_and_both_manifest_names(self):
        for name in ('HELPER_план.txt', 'helper_Код (1).ZIP', 'Helper_TEST.txt'):
            self.assertTrue(core.recognized(name), name)
        for name in ('HELPER.txt', 'HELPER_1.exe', 'helperX_1.txt', 'HELPER_1.zip.crdownload'):
            self.assertFalse(core.recognized(name), name)
        english = make_zip({'Docs/a.md': b'a'})
        payload, _, _ = core.unpack('HELPER_one.zip', english)
        self.assertIn(Path('Docs/a.md'), payload)
        old = io.BytesIO()
        with zipfile.ZipFile(old, 'w') as package:
            package.writestr('ПОМОЩНИК.json', json.dumps(dict(schema=1, files=['Docs/b.md'])))
            package.writestr('Docs/b.md', b'b')
        self.assertIn(Path('Docs/b.md'), core.unpack('ПОМОЩНИК_два.zip', old.getvalue())[0])
        both = io.BytesIO()
        with zipfile.ZipFile(both, 'w') as package:
            for manifest in core.MANIFESTS:
                package.writestr(manifest, json.dumps(dict(schema=1, files=['Docs/b.md'])))
            package.writestr('Docs/b.md', b'b')
        with self.assertRaises(ValueError):
            core.unpack('HELPER_three.zip', both.getvalue())

    def test_free_project_layout(self):
        for name in ('main.py', 'bot/handlers/start.py', 'requirements.txt', 'Dockerfile', '.env.example',
                     'bot/__init__.py', 'docker-compose.yml', 'Docs/Заметки.md'):
            self.assertEqual(core.relative(name).as_posix(), name, name)
        for name in ('.git/config.json', '.env', '_Помощник/x.json', 'node_modules/a.js', 'photo.png', 'Docs/x.py',
                     'bot/.secret/x.py', 'bot/data.db', 'Docs', 'venv/lib.py', 'sessions/a.json'):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    core.relative(name)
        self.assertTrue(core.auto_allowed({Path('Docs/ПЕРЕДАЧА.md'): b'x'}, [], False))
        self.assertFalse(core.auto_allowed({Path('bot/main.py'): b'x'}, [], False))
        self.assertFalse(core.auto_allowed({Path('main.py'): b'x'}, [], False))
        path = self.put('HELPER_бот.zip', make_zip({'bot/main.py': b'print(1)\n', 'requirements.txt': b'aiogram\n'}))
        self.assertEqual(core.process(self.project, path)[0], 'REVIEW')
        sha, _, baseline = app.preview(self.settings, path)
        self.assertEqual(core.process(self.project, path, approved=sha, baseline=baseline)[0], 'FINISHED')
        self.assertEqual((self.project / 'bot/main.py').read_bytes(), b'print(1)\n')

    def test_light_handoff_has_state_and_code_map_without_code_bodies(self):
        bot = (b'"""Telegram bot entry."""\nimport os\nfrom aiogram import Router\nrouter = Router()\n'
               b'token = os.getenv("BOT_TOKEN")\n\n@router.message(Command("start"))\n'
               b'async def cmd_start(message):\n    secret_body_line = 1\n    return secret_body_line\n\n'
               b'class Store:\n    def save(self): pass\n    def load(self): pass\n')
        core.atomic(self.project / 'bot/main.py', bot)
        core.atomic(self.project / 'Docs/ПЕРЕДАЧА.md', '# ПЕРЕДАЧА\nСейчас делаем оплату.\n'.encode())
        core.atomic(self.project / 'app.js', b'export async function start() {}\nclass Menu {}\nconst go = async () => 1\n')
        core.atomic(self.project / 'bad.py', b'BOT = "123456789:' + b'A' * 35 + b'"\n')
        core.atomic(self.project / 'cfg.ini', b'api_key = abcdefghijk12345\n')
        core.snapshot(self.project)
        light = (core.metadata(self.project) / core.LIGHT_NAME).read_text(encoding='utf-8')
        self.assertIn('Сейчас делаем оплату.', light)
        self.assertIn('- bot/main.py (', light)
        self.assertIn('Telegram bot entry.', light)
        self.assertIn('cmd_start«start»', light)
        self.assertIn('class Store', light)
        self.assertIn(': start, Menu, go', light)
        self.assertIn('Какую задачу берём дальше?', light)
        self.assertNotIn('secret_body_line', light)
        self.assertIn('bad.py: похоже на секрет', light)
        self.assertIn('cfg.ini: похоже на секрет', light)
        self.assertNotIn('AAAAAAAAAAAAAAAA', light)
        self.assertNotIn('bot/main.py: похоже', light)
        with zipfile.ZipFile(core.metadata(self.project) / core.SNAPSHOT_NAME) as bundle:
            self.assertIn('bot/main.py', bundle.namelist())
            self.assertNotIn('bad.py', bundle.namelist())
            self.assertIn('Не включено', bundle.read('00_ПРОВЕРЬ_ПЕРЕД_ОТПРАВКОЙ.txt').decode())

    def test_light_handoff_lists_changes_since_handoff_and_recent_packages(self):
        handoff = self.project / 'Docs/ПЕРЕДАЧА.md'
        core.atomic(self.project / 'bot/old.py', b'print(0)\n')
        core.atomic(handoff, 'Состояние.\n'.encode())
        past = time.time() - 600
        for file in (handoff, self.project / 'bot/old.py'):
            os.utime(file, (past, past))
        core.snapshot(self.project)
        light = (core.metadata(self.project) / core.LIGHT_NAME).read_text(encoding='utf-8')
        self.assertNotIn('после последнего обновления передачи', light)
        core.atomic(self.project / 'bot/new.py', b'print(1)\n')
        path = self.put('HELPER_заметка.txt', b'text')
        self.assertEqual(core.process(self.project, path)[0], 'FINISHED')
        core.snapshot(self.project)
        light = (core.metadata(self.project) / core.LIGHT_NAME).read_text(encoding='utf-8')
        section = light.split('## Изменения после последнего обновления передачи')[1].split('## Карта проекта')[0]
        self.assertIn('bot/new.py: новый файл', section)
        self.assertNotIn('bot/old.py', section)
        self.assertIn('## Последние применённые пакеты', light)
        self.assertIn('HELPER_заметка.txt: FINISHED → Docs/HELPER_заметка.txt', light)

    def test_new_chat_text_and_requested_files(self):
        core.atomic(self.project / 'bot/main.py', b'print(1)\n')
        core.atomic(self.project / 'docker/docker-compose.yml', b'services: {}\n')
        core.atomic(self.project / 'Инструкци для юзеров.txt', 'текст'.encode())
        core.atomic(self.project / 'requirements_worker.txt', b'aiogram\n')
        first = core.compose_start(self.project, '')
        self.assertTrue(first.startswith(core.FIRST_TIME))
        self.assertIn('Задачу я напишу следующим сообщением', first)
        core.atomic(self.project / 'Docs/ПЕРЕДАЧА.md', b'# state\n')
        again = core.compose_start(self.project, 'добавить оплату')
        self.assertTrue(again.startswith(core.CONTINUE))
        self.assertIn('Задача на сегодня: добавить оплату', again)
        self.assertIn('# state', again)
        reply = ('Пришлите, пожалуйста, только эти файлы:\n\n1. `Инструкци для юзеров.txt`\n2. `docker/docker-compose.yml`\n'
                 '3. `requirements_worker.txt`\n4. `requirements_vps.txt`\n5. `main.py`\n6. `00_job_runner.py`\n')
        found, missing = core.find_requested(self.project, reply)
        self.assertEqual(found, ['Инструкци для юзеров.txt', 'docker/docker-compose.yml', 'requirements_worker.txt', 'bot/main.py'])
        self.assertEqual(missing, ['requirements_vps.txt', '00_job_runner.py'])
        self.assertEqual(core.find_requested(self.project, 'bot/main.py\nrequirements_worker.txt\n')[0],
                         ['bot/main.py', 'requirements_worker.txt'])
        core.atomic(self.project / '00_job_runner.py', b'print(0)\n')
        self.assertEqual(core.find_requested(self.project, '- 00_job_runner.py\n2) bot/main.py')[0], ['00_job_runner.py', 'bot/main.py'])
        self.assertIn('=== FILE: 00_job_runner.py ===', core.bundle_text(self.project, '1. 00_job_runner.py')[0])
        self.assertEqual(core.find_requested(self.project, 'Спасибо, всё понятно.'), ([], []))
        self.assertIsNone(core.clipboard_bundle('обычный текст'))
        self.assertIsNone(core.clipboard_bundle('=== FILE: ===\n'))
        self.assertEqual(core.clipboard_bundle('=== FILE: a.py ===\n1\n=== END FILE ===')['a.py'], b'1\n')

    def test_map_has_sizes_flags_and_import_graph(self):
        core.atomic(self.project / 'config.py', b'TOKEN_NAME = "BOT_TOKEN"\n')
        core.atomic(self.project / 'bot/__init__.py', b'')
        core.atomic(self.project / 'bot/db.py', b'def save(x):\n    return x\n')
        core.atomic(self.project / 'bot/main.py',
                    b'import config\nfrom . import db\nfrom bot.db import save\nimport asyncio\n\ndef run():\n    pass\n')
        big = ''.join(f'def func_{n}(a):\n    return a + {n}\n\n' for n in range(2500)).encode()
        self.assertGreater(len(big), core.LARGE_FILE)
        core.atomic(self.project / 'bot/big.py', big)
        core.atomic(self.project / 'web/app.js', b"import {a} from './util'\nconst x = require('../bot/none')\nfunction go() {}\n")
        core.atomic(self.project / 'web/util.js', b'export function a() {}\n')
        core.snapshot(self.project)
        light = (core.metadata(self.project) / core.LIGHT_NAME).read_text(encoding='utf-8')
        self.assertRegex(light, r'- bot/big\.py \(\d+ КБ, 7500 стр\.\) БОЛЬШОЙ ≈\d+ ток\.')
        self.assertNotRegex(light, r'- bot/db\.py [^\n]*БОЛЬШОЙ')
        self.assertRegex(light, r'- bot/main\.py [^\n]*→ db\.py, config\.py')
        self.assertNotIn('__init__', next(line for line in light.splitlines() if line.startswith('Чаще всего импортируются')))
        self.assertRegex(light, r'- web/app\.js [^\n]*→ util\.js')
        self.assertRegex(light, r'Чаще всего импортируются: .*bot/db\.py \(1\)')
        self.assertRegex(light, r'Чаще всего импортируются: .*web/util\.js \(1\)')
        self.assertIn('Папки: ', light)
        self.assertIn('func_119 L358-359', light)
        self.assertNotIn('func_120 L', light)
        self.assertIn('… ещё 2380: проси `bot/big.py:карта`', light)
        self.assertIn('Весь проект: ', light)

    def test_fragment_requests_by_name_and_lines(self):
        core.atomic(self.project / 'bot/main.py', (
            'import os\n\n@router.message()\nasync def start(m):\n    return 1\n\n'
            'class Store:\n    def save(self):\n        return "s"\n    def load(self):\n        return "l"\n').encode())
        core.atomic(self.project / 'bot/key.py', b'TOKEN = "abcdefghijklmnopqrstuv"\ndef ok():\n    pass\n')
        core.atomic(self.project / 'web/app.js', b'a\nb\nc\n')
        text, problems = core.bundle_text(self.project, '\n'.join([
            'bot/main.py:start', 'bot/main.py:Store.load', 'bot/main.py:save', 'bot/main.py:L1-2', 'web/app.js:2',
            'bot/main.py:nothing', 'web/app.js:name', 'bot/main.py:900-910', 'bot/key.py:ok', 'bot/key.py:1-1']))
        self.assertIn('=== PART: bot/main.py строки 3-5 ===\n@router.message()\nasync def start(m):\n    return 1\n=== END PART ===', text)
        self.assertIn('=== PART: bot/main.py строки 10-11 ===\n    def load(self):\n        return "l"', text)
        self.assertIn('=== PART: bot/main.py строки 8-9 ===', text)
        self.assertIn('=== PART: bot/main.py строки 1-2 ===\nimport os\n', text)
        self.assertIn('=== PART: web/app.js строки 2-2 ===\nb\n', text)
        self.assertIn('=== PART: bot/key.py строки 2-3 ===', text)
        self.assertEqual(len(problems), 4)
        self.assertTrue(any('bot/main.py:nothing' in item for item in problems))
        self.assertTrue(any('только в .py' in item for item in problems))
        self.assertTrue(any('вне файла' in item for item in problems))
        self.assertTrue(any('секрет' in item for item in problems))
        self.assertIsNone(core.clipboard_bundle(text), 'fragments sent to a chat are not answers')
        found, missing = core.find_requested(self.project, 'Пришли `bot/main.py:start` и `main.py:Store.load`, `nope.py:3`')
        self.assertEqual(found, ['bot/main.py:start', 'bot/main.py:Store.load'])
        self.assertEqual(missing, ['nope.py:3'])
        core.atomic(self.project / 'bot/huge.py', b'x = 1\n' * 8000)
        self.assertEqual(core.large_files(self.project, '`bot/huge.py`\n`bot/main.py`\n`bot/huge.py:1-5`'),
                         [('bot/huge.py', 48000)])

    def test_edit_blocks(self):
        core.atomic(self.project / 'bot/main.py', b'def a():\n    return 1   \n\ndef b():\n    return 1\n')
        core.atomic(self.project / 'win.py', b'x = 1\r\ny = 2\r\n')
        reply = (
            'Правлю:\n=== EDIT: bot/main.py ===\n```\n<<<<<<< SEARCH\ndef a():\n    return 1\n=======\ndef a():\n    return 10\n'
            '>>>>>>> REPLACE\n<<<<<<< SEARCH\ndef b():\n    return 1\n=======\ndef b():\n    return 20\n>>>>>>> REPLACE\n```\n'
            '=== END EDIT ===\n=== EDIT: win.py ===\n<<<<<<< SEARCH\ny = 2\n=======\ny = 3\nz = 4\n>>>>>>> REPLACE\n=== END EDIT ===\n'
            '=== EDIT: bot/new.py ===\n<<<<<<< SEARCH\n=======\nprint("new")\n>>>>>>> REPLACE\n=== END EDIT ===\n'
            '=== FILE: Docs/ПЕРЕДАЧА.md ===\n# ok\n=== END FILE ===\n')
        files = core.clipboard_bundle(reply, self.project)
        self.assertEqual(files['bot/main.py'], b'def a():\n    return 10\n\ndef b():\n    return 20\n')
        self.assertEqual(files['win.py'], b'x = 1\r\ny = 3\r\nz = 4\r\n')
        self.assertEqual(files['bot/new.py'], b'print("new")')
        self.assertIn('Docs/ПЕРЕДАЧА.md', files)
        self.assertEqual((self.project / 'bot/main.py').read_bytes(), b'def a():\n    return 1   \n\ndef b():\n    return 1\n')
        with self.assertRaises(ValueError):
            core.clipboard_bundle(reply)
        ambiguous = '=== EDIT: bot/main.py ===\n<<<<<<< SEARCH\n    return 1\n=======\n    return 2\n>>>>>>> REPLACE\n=== END EDIT ==='
        with self.assertRaisesRegex(ValueError, 'встречается 2 раз'):
            core.clipboard_bundle(ambiguous, self.project)
        missing = '=== EDIT: bot/main.py ===\n<<<<<<< SEARCH\ndef zzz():\n=======\nx\n>>>>>>> REPLACE\n=== END EDIT ==='
        with self.assertRaisesRegex(ValueError, 'bot/main.py, правка 1: не найден'):
            core.clipboard_bundle(missing, self.project)
        empty_search = '=== EDIT: bot/main.py ===\n<<<<<<< SEARCH\n=======\nx\n>>>>>>> REPLACE\n=== END EDIT ==='
        with self.assertRaisesRegex(ValueError, 'только для нового файла'):
            core.clipboard_bundle(empty_search, self.project)
        with self.assertRaises(ValueError):
            core.clipboard_bundle('=== EDIT: bot/main.py ===\nпросто текст\n=== END EDIT ===', self.project)
        with self.assertRaises(ValueError):
            core.clipboard_bundle(missing.replace('bot/main.py', '../x.py').replace('def zzz():', ''), self.project)
        light = (core.metadata(self.project) / core.LIGHT_NAME)
        core.snapshot(self.project)
        self.assertIsNone(core.clipboard_bundle(light.read_text(encoding='utf-8'), self.project),
                          'the handoff text with format examples must not look like an answer')
        payload, scripts, build = core.unpack('HELPER_buffer_9.zip', core.bundle_zip(files))
        self.assertEqual(payload[Path('bot/main.py')], files['bot/main.py'])

    def test_automatic_change_journal_and_chat_notes(self):
        core.atomic(self.project / 'bot/main.py', b'import os\n\n\nasync def cmd_start(m):\n    return 1\n\n\nclass Store:\n    def save(self):\n        return 1\n')
        core.atomic(self.project / 'bot/gone.py', b'x = 1\n')
        core.atomic(self.project / 'Docs/ПЕРЕДАЧА.md', b'# state\n')
        past = time.time() - 600
        os.utime(self.project / 'Docs/ПЕРЕДАЧА.md', (past, past))
        core.snapshot(self.project)
        journal = core.metadata(self.project) / core.JOURNAL
        self.assertIn('начальное состояние зафиксировано', journal.read_text(encoding='utf-8'))
        self.assertTrue((core.metadata(self.project) / core.BASELINE / 'bot/main.py').is_file())
        core.snapshot(self.project)
        self.assertEqual(journal.read_text(encoding='utf-8').count('- '), 1, 'no changes, no new entries')
        core.atomic(self.project / 'bot/main.py', b'import os\nimport sys\n\n\nasync def cmd_start(m):\n    return 2\n\n\nclass Store:\n    def save(self):\n        return 3\n')
        core.atomic(self.project / 'bot/new.py', b'a = 1\nb = 2\n')
        (self.project / 'bot/gone.py').unlink()
        core.add_notes(self.project, ['Починили сохранение,\nчтобы не терялось'])
        core.snapshot(self.project)
        text = journal.read_text(encoding='utf-8')
        self.assertRegex(text, r'bot/main\.py: \+3 −2 в Store\.save, cmd_start, код вне функций')
        self.assertIn('bot/new.py: новый файл, 3 строк', text)
        self.assertIn('bot/gone.py: удалён', text)
        self.assertIn('чат сообщил: Починили сохранение, чтобы не терялось', text)
        light = (core.metadata(self.project) / core.LIGHT_NAME).read_text(encoding='utf-8')
        section = light.split('## Изменения после последнего обновления передачи')[1].split('## Карта проекта')[0]
        self.assertIn('bot/main.py: +3 −2', section)
        self.assertIn('чат сообщил', section)
        self.assertEqual(core.parse_notes('x\n=== NOTE ===\nодна\nстрока  заметки\n=== END NOTE ===\n'), ['одна строка заметки'])
        self.assertEqual(core.parse_notes('=== NOTE ===\n(что сделано и зачем)\n=== END NOTE ==='), [])
        big = ''.join(f'line {n}\n' for n in range(6000)).encode()
        core.atomic(self.project / 'big.txt', big)
        core.snapshot(self.project)
        core.atomic(self.project / 'big.txt', big.replace(b'line 3000\n', b'LINE 3000\nextra\n'))
        started = time.monotonic()
        core.snapshot(self.project)
        self.assertLess(time.monotonic() - started, 10)
        self.assertIn('big.txt: +2 −1', journal.read_text(encoding='utf-8'))
        self.assertIsNone(core.clipboard_bundle(light, self.project))

    def test_edit_of_missing_file_gives_clear_error_and_finds_unique_name(self):
        core.atomic(self.project / 'tools/shrink_log.py', b'src = 1\n')
        core.atomic(self.project / 'a/dup.py', b'v = 1\n')
        core.atomic(self.project / 'b/dup.py', b'v = 1\n')
        edit = '=== EDIT: {} ===\n<<<<<<< SEARCH\n{}\n=======\n{}\n>>>>>>> REPLACE\n=== END EDIT ==='
        files = core.clipboard_bundle(edit.format('shrink_log.py', 'src = 1', 'src = 2') + '\n' +
                                      edit.format('shrink_log.py', 'src = 2', 'src = 3'), self.project)
        self.assertEqual(files, {'tools/shrink_log.py': b'src = 3\n'})
        with self.assertRaisesRegex(ValueError, 'trim_log.py: такого файла нет в проекте'):
            core.clipboard_bundle(edit.format('trim_log.py', 'src = 1', 'x'), self.project)
        with self.assertRaisesRegex(ValueError, 'нескольких папках'):
            core.clipboard_bundle(edit.format('dup.py', 'v = 1', 'v = 2'), self.project)
        created = core.clipboard_bundle(edit.format('fresh.py', '', 'print(1)'), self.project)
        self.assertEqual(created, {'fresh.py': b'print(1)'})

    def test_edit_that_breaks_python_is_rejected_and_multi_file_is_all_or_nothing(self):
        core.atomic(self.project / 'a.py', b'def f():\n    return 1\n\ndef g():\n    return 2\n')
        core.atomic(self.project / 'broken.py', b'def f(:\n    pass\n')
        core.atomic(self.project / 'b.txt', b'one\ntwo\n')

        def edit(path, old, new):
            return f'=== EDIT: {path} ===\n<<<<<<< SEARCH\n{old}\n=======\n{new}\n>>>>>>> REPLACE\n=== END EDIT ===\n'

        with self.assertRaisesRegex(ValueError, 'a.py: после правки файл перестанет запускаться'):
            core.clipboard_bundle(edit('a.py', 'def f():\n    return 1', 'def f():\nreturn 1'), self.project)
        with self.assertRaisesRegex(ValueError, 'после правки файл перестанет запускаться'):
            core.clipboard_bundle(edit('b.txt', 'one', 'two') + edit('a.py', '    return 2', '    return (2'), self.project)
        fixed = core.clipboard_bundle(edit('broken.py', 'def f(:', 'def f():'), self.project)
        self.assertEqual(fixed['broken.py'], b'def f():\n    pass\n')
        still = core.clipboard_bundle(edit('broken.py', '    pass', '    pass  # note'), self.project)
        self.assertIn('broken.py', still, 'a file that was already broken is not blocked')
        ok = core.clipboard_bundle(edit('a.py', '    return 1', '    return 10') + edit('b.txt', 'two', 'three'), self.project)
        self.assertEqual(sorted(ok), ['a.py', 'b.txt'])
        with self.assertRaisesRegex(ValueError, 'целых строк'):
            core.clipboard_bundle(edit('a.py', 'return', 'x'), self.project)
        with self.assertRaises(ValueError):
            core.clipboard_bundle(edit('a.py', '    return 1', '    return 10') + edit('b.txt', 'absent', 'x'), self.project)
        self.assertEqual((self.project / 'a.py').read_bytes(), b'def f():\n    return 1\n\ndef g():\n    return 2\n')

    def test_refuses_when_unsure_about_the_place_and_checks_declared_function(self):
        def edit(path, old, new, where=''):
            head = f'{path} | в: {where}' if where else path
            return f'=== EDIT: {head} ===\n<<<<<<< SEARCH\n{old}\n=======\n{new}\n>>>>>>> REPLACE\n=== END EDIT ===\n'

        core.atomic(self.project / 'near.py', (
            'def a():\n    alpha = 1\n    bravo = 2\n    charlie = 3\n    delta = 4\n\n'
            'def b():\n    alpha = 1\n    bravo = 2\n    charlie = 3\n    echo = 5\n\ndelta = 4\n').encode())
        four = '    alpha = 1\n    bravo = 2\n    charlie = 3\n    delta = 4'
        with self.assertRaisesRegex(ValueError, 'не уверен, в каком месте править.*строка 7 \\(в b\\)'):
            core.clipboard_bundle(edit('near.py', four, '    pass'), self.project)
        core.atomic(self.project / 'indent.py', b'class A:\n    def f(self):\n        limit = compute_limit()\n\ndef g():\n    limit = compute_limit()\n')
        with self.assertRaisesRegex(ValueError, 'строка 6 \\(в g\\)'):
            core.clipboard_bundle(edit('indent.py', '        limit = compute_limit()', '        limit = 5'), self.project)
        core.atomic(self.project / 'clear.py', b'def a(m):\n    x = load()\n    y = x + 1\n    return y\n\ndef b(m):\n    x = load()\n    y = x + 2\n    return y\n')
        files, summary = core.resolve_answer(edit('clear.py', '    x = load()\n    y = x + 1', '    x = load()\n    y = x + 10', 'a'), self.project)
        self.assertEqual(files['clear.py'].count(b'x + 10'), 1)
        self.assertEqual(len(summary), 1)
        self.assertIn('clear.py, правка 1: строки 2-3, в a (чат указал «a», совпало), других похожих мест нет', summary[0])
        core.atomic(self.project / 'store.py', b'class Store:\n    def save(self):\n        return "save-value"\n    def load(self):\n        return "load-value"\n')
        ok = core.resolve_answer(edit('store.py', '        return "save-value"', '        return "new"', 'Store.save'), self.project)
        self.assertIn('в Store.save', ok[1][0])
        self.assertIn(b'"new"', ok[0]['store.py'])
        self.assertIn(b'"new"', core.resolve_answer(edit('store.py', '        return "save-value"', '        return "new"', 'save'), self.project)[0]['store.py'])
        with self.assertRaisesRegex(ValueError, 'указал место «Store.load», но фрагмент SEARCH найден в «Store.save»'):
            core.clipboard_bundle(edit('store.py', '        return "save-value"', '        return "new"', 'Store.load'), self.project)
        with self.assertRaisesRegex(ValueError, 'указал место «nothing».*найден в «Store.save»'):
            core.clipboard_bundle(edit('store.py', '        return "save-value"', '        return "new"', 'nothing'), self.project)
        core.atomic(self.project / 'bad.py', b'def f(:\n    return "value-one"\n')
        with self.assertRaisesRegex(ValueError, 'не разбирается как Python'):
            core.clipboard_bundle(edit('bad.py', '    return "value-one"', '    return "value-two"', 'f'), self.project)
        core.atomic(self.project / 'notes.txt', b'first line here\nsecond line here\n')
        self.assertIn(b'changed', core.clipboard_bundle(edit('notes.txt', 'second line here', 'changed', 'anything'), self.project)['notes.txt'])
        self.assertEqual(core.parse_edits(edit('x.py', 'a', 'b', 'Store.save'))[0][2], 'Store.save')
        self.assertEqual(core.parse_edits(edit('x.py', 'a', 'b'))[0][2], '')

    def test_similarity_check_is_fast_on_repetitive_files(self):
        block_b = 'alpha_line = 1\nbravo_line = 2\ncharlie_line = 3\necho_line = 5\n'
        block_a = 'alpha_line = 1\nbravo_line = 2\ncharlie_line = 3\ndelta_line = 4\n'
        core.atomic(self.project / 'rep.txt', (block_b * 1500 + block_a + 'delta_line = 4\n').encode())
        reply = ('=== EDIT: rep.txt ===\n<<<<<<< SEARCH\nalpha_line = 1\nbravo_line = 2\ncharlie_line = 3\ndelta_line = 4\n'
                 '=======\nX\n>>>>>>> REPLACE\n=== END EDIT ===')
        started = time.monotonic()
        with self.assertRaisesRegex(ValueError, 'не уверен'):
            core.clipboard_bundle(reply, self.project)
        self.assertLess(time.monotonic() - started, 5)

    def test_compact_handoff_and_on_demand_maps(self):
        for number in range(60):
            core.atomic(self.project / f'worker/step_{number:02d}.py',
                        f'"""Шаг {number}."""\nimport config\n\ndef stage_{number}(job):\n    return job\n\ndef extra_{number}(job):\n    return job\n'.encode())
        core.atomic(self.project / 'config.py', b'X = 1\n')
        core.atomic(self.project / 'bot/handlers/a.py', (
            'from aiogram import Router\nrouter = Router()\n\n@router.message(Command("start"))\nasync def cmd_start(m):\n    return 1\n\n'
            'class Menu:\n    @router.callback_query(F.data == "menu")\n    async def show(self, c):\n        return 2\n').encode())
        core.atomic(self.project / 'bot/handlers/b.py', b'def helper(x):\n    return x\n')
        core.snapshot(self.project)
        light = (core.metadata(self.project) / core.LIGHT_NAME).read_text(encoding='utf-8')
        lines = [line for line in light.splitlines() if line.startswith('- worker/step_')]
        self.assertEqual(len(lines), 60, 'each small file takes exactly one line')
        self.assertIn('— Шаг 7.; stage_7, extra_7 → config.py', light)
        self.assertLess(len(light.encode('utf-8')), 16000)
        sizes = dict(core.section_sizes(light))
        self.assertIn('Правила работы', sizes)
        self.assertLess(sizes['Правила работы'], 4900)
        folder, problems = core.bundle_text(self.project, '`bot/handlers/`')
        self.assertEqual(problems, [])
        self.assertIn('=== MAP: bot/handlers/ ===', folder)
        self.assertIn('- bot/handlers/a.py (', folder)
        self.assertIn("@router.message(Command('start')) async cmd_start(m) L4-6", folder)
        self.assertIn('Menu L8-11', folder.replace('class ', '').replace(': show', ''))
        self.assertIn('- bot/handlers/b.py (', folder)
        file_map, problems = core.bundle_text(self.project, 'bot/handlers/a.py:карта')
        self.assertEqual(problems, [])
        self.assertTrue(file_map.startswith('=== MAP: bot/handlers/a.py ==='))
        self.assertIn('cmd_start', file_map)
        self.assertNotIn('return 1', file_map)
        none, problems = core.bundle_text(self.project, 'config.py:карта\nnodir/')
        self.assertEqual(len(problems), 2)
        found, missing = core.find_requested(self.project, 'Пришли `bot/handlers/`, `bot/handlers/a.py:карта` и `nodir/`')
        self.assertEqual(found, ['bot/handlers/', 'bot/handlers/a.py:карта'])
        self.assertEqual(missing, ['nodir/'])
        self.assertIsNone(core.clipboard_bundle(folder, self.project))
        self.assertEqual(core.large_files(self.project, '`bot/handlers/`\n`bot/handlers/a.py:карта`'), [])

    def test_light_handoff_offers_template_when_no_handoff_file(self):
        core.atomic(self.project / 'main.py', b'print(1)\n')
        core.snapshot(self.project)
        light = (core.metadata(self.project) / core.LIGHT_NAME).read_text(encoding='utf-8')
        self.assertIn('Файла передачи ещё нет', light)
        self.assertIn('## Следующие шаги', light)

    def test_helperignore_and_default_skips(self):
        core.atomic(self.project / 'bot/main.py', b'print(1)\n')
        core.atomic(self.project / 'private/notes.md', b'hidden')
        core.atomic(self.project / 'bot/local_settings.py', b'X = 1\n')
        core.atomic(self.project / 'data/users.json', b'{"users": []}')
        core.atomic(self.project / 'node_modules/lib/index.js', b'x')
        core.atomic(self.project / 'package-lock.json', b'{}')
        core.atomic(self.project / core.IGNORE_FILE, b'# comment\nprivate/\n*local_settings.py\n')
        with zipfile.ZipFile(core.snapshot(self.project)) as bundle:
            names = set(bundle.namelist()) - {'AGENTS.md', '00_ПРОВЕРЬ_ПЕРЕД_ОТПРАВКОЙ.txt'}
        self.assertEqual(names, {'bot/main.py'})

    def test_clipboard_bundle_roundtrip(self):
        reply = ('Вот правки.\n\n=== FILE: bot/main.py ===\n```python\nprint("a")\n```\n=== END FILE ===\n\n'
                 'Пояснение.\n=== FILE: Docs/ПЕРЕДАЧА.md ===\n# Передача\r\nтекст\n=== END FILE ===\n')
        files = core.parse_bundle(reply)
        self.assertEqual(files['bot/main.py'], b'print("a")\n')
        self.assertEqual(files['Docs/ПЕРЕДАЧА.md'], '# Передача\nтекст\n'.encode())
        payload, scripts, build = core.unpack('HELPER_buffer_1.zip', core.bundle_zip(files))
        self.assertEqual((scripts, build), ([], False))
        self.assertEqual(payload[Path('bot/main.py')], b'print("a")\n')
        with self.assertRaises(ValueError):
            core.parse_bundle('просто текст без блоков')
        with self.assertRaises(ValueError):
            core.parse_bundle('=== FILE: a.py ===\n1\n=== END FILE ===\n=== FILE: a.py ===\n2\n=== END FILE ===')
        evil = core.parse_bundle('=== FILE: ../x.py ===\n1\n=== END FILE ===')
        with self.assertRaises(ValueError):
            core.unpack('HELPER_buffer_2.zip', core.bundle_zip(evil))
        core.atomic(self.project / 'bot/main.py', b'print(1)\n')
        core.atomic(self.project / 'bot/secrets.py', b'TOKEN = "abcdefghijklmnopqrstuv"\n')
        text, problems = core.bundle_text(self.project, '- `bot/main.py`\n2. bot/secrets.py, missing.py\n../x.py')
        self.assertIn('=== FILE: bot/main.py ===\nprint(1)\n=== END FILE ===', text)
        self.assertNotIn('abcdefghijklmnop', text)
        self.assertEqual(len(problems), 3)
        self.assertEqual(core.parse_bundle(text)['bot/main.py'], b'print(1)\n')

    @unittest.skipUnless(os.name == 'nt', 'Windows-specific entry points')
    def test_windows_dependencies_and_startup_command(self):
        from unittest.mock import patch
        import tkinter
        import winreg
        self.assertGreaterEqual(float(tkinter.TkVersion), 8.6)
        root = tkinter.Tk()
        root.withdraw()
        root.destroy()
        self.assertIsInstance(core.matches_editor(), bool)
        self.assertGreater(len(str(app.downloads_default())), 1)
        auto = app.worker_command(self.install)
        self.assertTrue(Path(auto[0]).is_file())
        self.assertIn(str(self.install), subprocess.list2cmdline(auto))
        registry = r'Software\PomoshnikTest-' + core.uuid4().hex
        with patch.object(app, 'RUN_KEY', registry):
            try:
                app.set_startup(self.install, True)
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, registry) as key:
                    value, _ = winreg.QueryValueEx(key, app.RUN_NAME)
                    self.assertEqual(value, subprocess.list2cmdline(auto))
                app.set_startup(self.install, False)
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, registry) as key:
                    with self.assertRaises(FileNotFoundError):
                        winreg.QueryValueEx(key, app.RUN_NAME)
            finally:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, registry)


    def test_parse_runs_reads_blocks_and_skips_comments(self):
        text = ('Вот проверка:\n**=== RUN: Проверка | prod ===**\n# комментарий\n```\ngit status\n\n'
                'tail -n 50 app.log\n=== END RUN ===\nи ещё\n=== RUN: Второй ===\nls\n=== END RUN ===\n')
        self.assertEqual(core.parse_runs(text), [('Проверка', 'prod', ['git status', 'tail -n 50 app.log']),
                                                 ('Второй', '', ['ls'])])
        self.assertEqual(core.parse_runs('=== EDIT: a.py ===\n=== END EDIT ==='), [])
        with self.assertRaises(ValueError):
            core.parse_runs('=== RUN: Пустой | prod ===\n# только комментарий\n=== END RUN ===')

    def test_classify_command_read_only_vs_dangerous(self):
        for good in ('ls -la /srv/bot', 'tail -n 100 /var/log/bot.log', 'git status', 'git log --oneline -5',
                     'systemctl status bot', 'docker logs --tail 50 bot', 'docker stats --no-stream',
                     'python3 -m py_compile bot/main.py', 'python3 -m pytest -q', 'cat bot/main.py | grep def',
                     'find /srv -name "*.py"', 'df -h'):
            self.assertEqual(core.classify_command(good), (True, ''), good)
        for bad in ('rm -rf x', 'sudo ls', 'systemctl restart bot', 'docker restart bot', 'docker logs -f bot',
                    'pip install requests', 'ls > out.txt', 'ls; rm x', 'ls && rm x', 'echo $(whoami)', 'echo `id`',
                    'tail -f app.log', 'cat .env', 'cat ~/.ssh/id_rsa', 'find . -delete', 'git branch -D x',
                    'git push', 'python3 -c "print(1)"', 'hostname newname', 'ls | rm x', 'ls || rm x',
                    'cat a | grep "b|c"', 'FOO=1 ls', '', 'sed -i s/a/b/ f'):
            ok, why = core.classify_command(bad)
            self.assertFalse(ok, bad)
            self.assertTrue(why, bad)


    def test_server_profiles_validate_save_and_pick(self):
        good = dict(name='prod', host='root@test.server', port='2222', path='/srv/bot', key='C:/k/id')
        self.assertEqual(core.check_profile(good)['port'], '2222')
        self.assertEqual(core.check_profile(dict(name='a', host='h.example'))['port'], '22')
        for bad in (dict(good, host='-oProxyCommand=x'), dict(good, host='a b'), dict(good, host='x@-y'),
                    dict(good, port='99999'), dict(good, name=''), dict(good, name='a|b'), dict(good, key='-F')):
            with self.assertRaises(ValueError, msg=bad):
                core.check_profile(bad)
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(core.load_servers(folder), {})
            core.save_servers(folder, {'prod': good})
            servers = core.load_servers(folder)
            self.assertEqual(servers, {'prod': core.check_profile(good)})
            self.assertEqual(core.pick_server(servers, 'PROD')['host'], 'root@test.server')
            self.assertEqual(core.pick_server(servers, '')['name'], 'prod')
            self.assertEqual(core.pick_server(servers, 'сервер')['name'], 'prod')
            with self.assertRaises(ValueError):
                core.pick_server(dict(servers, dev=dict(good, name='dev')), 'сервер')
            with self.assertRaises(ValueError):
                core.pick_server({}, 'prod')
            Path(folder, core.SERVERS_FILE).write_text('{oops', encoding='utf-8')
            with self.assertRaises(ValueError):
                core.load_servers(folder)

    def test_ssh_args_and_remote_command(self):
        profile = core.check_profile(dict(name='p', host='u@h', port='2200', path='/srv/my bot', key='/k/id'))
        args = core.ssh_args(profile, 'ls')
        self.assertEqual(args[:5], ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10'])
        self.assertIn('-i', args)
        self.assertEqual(args[-2:], ['u@h', "cd '/srv/my bot' && ls"])
        home = core.check_profile(dict(name='p', host='u@h', path='~/my bot'))
        self.assertEqual(core.remote_command(home, 'ls'), "cd ~/'my bot' && ls")
        self.assertEqual(core.remote_command(dict(home, path=''), 'ls'), 'ls')

    def test_execute_run_with_fake_ssh(self):
        from types import SimpleNamespace
        profile = core.check_profile(dict(name='p', host='u@h'))
        calls = []

        def fake(args, **options):
            calls.append((args, options))
            command = args[-1]
            if command.endswith('boom'):
                raise subprocess.TimeoutExpired(args, 1, output=b'partial')
            if command.endswith('down'):
                return SimpleNamespace(returncode=255, stdout=b'', stderr=b'Host key verification failed.')
            return SimpleNamespace(returncode=0, stdout=b'password = abcd1234efgh5678\nok\n', stderr=b'')

        results = core.execute_run(profile, ['ls', 'rm -rf x', 'git status'], runner=fake)
        self.assertEqual([call[0][-1] for call in calls], ['ls', 'git status'])
        self.assertIn('не запущено', results[1]['note'])
        self.assertIs(calls[0][1]['stdin'], subprocess.DEVNULL)
        self.assertEqual(core.execute_run(profile, ['rm x'], allow_danger=True, runner=fake)[0]['code'], 0)
        timeout = core.execute_run(profile, ['ls boom'], runner=fake)[0]
        self.assertIn('таймаут', timeout['note'])
        self.assertEqual(timeout['out'], 'partial')
        dead = core.execute_run(profile, ['ls down', 'ls'], runner=fake)
        self.assertIn('подключитесь вручную', dead[0]['note'])
        self.assertIn('нет связи', dead[1]['note'])

        def missing(args, **options):
            raise FileNotFoundError()
        self.assertIn('ssh не найден', core.execute_run(profile, ['ls'], runner=missing)[0]['note'])
        text = core.format_run_result('Проверка', 'p', results)
        self.assertIn('$ git status', text)
        self.assertIn(core.SECRET_MARK, text)
        self.assertNotIn('abcd1234efgh5678', text)
        self.assertIn('=== КОНЕЦ РЕЗУЛЬТАТА ===', text)

    def test_trim_output_keeps_start_and_end(self):
        text = '\n'.join(f'line{n}' for n in range(200))
        trimmed = core.trim_output(text)
        self.assertIn('line0', trimmed)
        self.assertIn('line199', trimmed)
        self.assertIn('пропущено 120 строк', trimmed)
        self.assertNotIn('line100', trimmed)
        self.assertEqual(core.trim_output('a\nb'), 'a\nb')

    def test_lenient_block_headers_and_hints(self):
        variants = ['**=== RUN : Проверка | DEV ===**', '==== run: Проверка | DEV ====', '\\=\\=\\= RUN: Проверка | DEV \\=\\=\\=',
                    '=== RUN Проверка | DEV', '> === RUN: Проверка | DEV ===']
        for head in variants:
            text = f'Привет\n{head}\nls\n=== end run\nпока'
            self.assertEqual(core.parse_runs(text), [('Проверка', 'DEV', ['ls'])], head)
        body = '=== FILE: a.py ===\nx = re.sub(r"\\=", "", y)\n=======\n=== END FILE ===\n'
        self.assertEqual(core.normalize_clip(body), body)
        self.assertEqual(core.normalize_clip('=== EDIT: a.py | в: f ===\n=== NOTE ===\n=== END NOTE ==='),
                         '=== EDIT: a.py | в: f ===\n=== NOTE ===\n=== END NOTE ===')
        self.assertIn('Похожая строка не распознана', core.header_hint('Привет\n<<< RUN: x >>>\n'))
        self.assertTrue(core.header_hint('просто текст').startswith('Начало:'))
        reminder = core.format_reminder('DEV')
        for needle in ('=== EDIT:', '=== FILE:', '=== NOTE ===', '=== RUN:', '=== END RUN ===', 'DEV', 'блока кода'):
            self.assertIn(needle, reminder)
        self.assertIn('внутри блока кода', core.SNAPSHOT_RULES)

    def test_cd_lines_change_directory_for_next_commands(self):
        from types import SimpleNamespace
        profile = core.check_profile(dict(name='p', host='u@h', path='/srv/bot'))
        seen = []

        def fake(args, **options):
            seen.append(args[-1])
            return SimpleNamespace(returncode=0, stdout=b'ok\n', stderr=b'')

        results = core.execute_run(profile, ['cd ~/bot/x', 'ls', 'cd sub', 'pwd'], runner=fake)
        self.assertEqual(seen, ['cd ~/bot/x && ls', 'cd ~/bot/x/sub && pwd'])
        self.assertIn('~/bot/x', results[0]['note'])
        for command in ('cd ~/bot/x', 'cd /srv/bot'):
            self.assertEqual(core.classify_command(command), (True, ''), command)
        for command in ('cd x; rm y', 'cd x && rm y', 'cd', 'cd $HOME'):
            self.assertFalse(core.classify_command(command)[0], command)
        self.assertIn('| prod ===', core.format_reminder('prod, dev'))
        self.assertIn('не слово «сервер»', core.format_reminder('prod'))
    def test_command_levels_read_run_danger(self):
        for command in ('ls', 'git status', 'python3 -m pytest -q', '.venv-tests/bin/python -m pytest'):
            self.assertEqual(core.command_level(command)[0], 'read', command)
        for command in ('.venv-tests/bin/python tests/test_billing.py', 'python3 tests/qa/billing_verification.py',
                        'python tests/test_a.py --fast', 'venv/bin/python3 check_win.py'):
            self.assertEqual(core.command_level(command)[0], 'run', command)
        for command in ('python3 00_job_runner.py', 'python3 -c "print(1)"', 'python3 ../tests/test_a.py',
                        'python3 /tmp/test_a.py', 'python3 tests/test_a.py; rm x', 'python3 tests/test_a.py > out.txt',
                        'python3 tests/test_a.py | cat', 'python3 tests/.env_test.py', 'rm -rf tests', 'bash tests/test_a.sh',
                        'systemctl restart bot', 'docker exec bot ls', 'python3 -m core.scheduler', 'pip install x'):
            level, why = core.command_level(command)
            self.assertEqual(level, 'danger', command)
            self.assertTrue(why, command)
        from types import SimpleNamespace
        profile = core.check_profile(dict(name='p', host='u@h'))
        seen = []

        def fake(args, **options):
            seen.append(args[-1])
            return SimpleNamespace(returncode=0, stdout=b'ok\n', stderr=b'')

        results = core.execute_run(profile, ['python3 tests/test_a.py', 'rm x', 'ls'], runner=fake)
        self.assertEqual(seen, ['python3 tests/test_a.py', 'ls'])
        self.assertIn('не запущено', results[1]['note'])
    def test_commands_header_is_generic_and_lists_servers(self):
        with_servers = core.commands_header('DEV, prod')
        for needle in ('EDIT:', 'FILE:', 'NOTE:', 'RUN:', 'DEV, prod', '| DEV ===', 'блока кода'):
            self.assertIn(needle, with_servers)
        without = core.commands_header('')
        self.assertIn('сервер в помощнике не настроен', without)
        self.assertNotIn('=== RUN:', without)
        self.assertTrue(with_servers.endswith('\n\n'))
        self.assertIn('в начале передачи', core.SNAPSHOT_RULES)
    def test_server_timeouts_are_configurable(self):
        from types import SimpleNamespace
        base = dict(name='p', host='u@h')
        profile = core.check_profile(base)
        self.assertEqual((profile['timeout'], profile['total']), ('60', '300'))
        custom = core.check_profile(dict(base, timeout='900', total='1800'))
        for bad in (dict(timeout='1'), dict(timeout='abc'), dict(timeout='5000'), dict(total='5'), dict(timeout='900', total='100')):
            with self.assertRaises(ValueError, msg=bad):
                core.check_profile(dict(base, **bad))
        seen = []

        def fake(args, **options):
            seen.append(options['timeout'])
            return SimpleNamespace(returncode=0, stdout=b'ok', stderr=b'')

        core.execute_run(custom, ['ls', 'pwd'], runner=fake)
        self.assertEqual(seen, [900, 900])
        seen.clear()
        core.execute_run(core.check_profile(dict(base, timeout='30', total='45')), ['ls'], runner=fake)
        self.assertEqual(seen, [30])
    def test_edit_tolerates_shifted_indent_and_shows_nearest_fragment(self):
        text = 'def f():\n    a = 1\n    if a:\n        b = 2\n    return a\n'
        notes = []
        result = core.edit_one(text, 'if a:\n    b = 2', 'if a:\n    b = 3\n    c = 4', notes)[0]
        self.assertEqual(result, 'def f():\n    a = 1\n    if a:\n        b = 3\n        c = 4\n    return a\n')
        self.assertEqual(notes, ['отступы подогнаны под файл'])
        shifted = core.edit_one(text, '        if a:\n            b = 2', '        if a:\n            b = 5')[0]
        self.assertEqual(shifted, 'def f():\n    a = 1\n    if a:\n        b = 5\n    return a\n')
        exact = []
        core.edit_one(text, '    if a:\n        b = 2', '    if a:\n        b = 9', exact)
        self.assertEqual(exact, [])
        with self.assertRaises(ValueError) as flat:
            core.edit_one(text, 'if a:\nb = 2', 'if a:\nb = 3')
        self.assertIn('не найден фрагмент SEARCH', str(flat.exception))
        self.assertIn('Сейчас в файле рядом', str(flat.exception))
        self.assertIn('    if a:\n        b = 2', str(flat.exception))
        with self.assertRaises(ValueError) as changed:
            core.edit_one(text, '    a = 100\n    if a:', '    a = 200\n    if a:')
        self.assertTrue(str(changed.exception).split('\n\n', 1)[0].startswith('не найден фрагмент SEARCH'))
        self.assertIn('    a = 1\n    if a:', str(changed.exception))
        twice = 'def a():\n    x = 1\n\ndef b():\n    x = 1\n'
        with self.assertRaises(ValueError) as again:
            core.edit_one(twice, 'x = 1', 'x = 2')
        self.assertIn('встречается 2 раз', str(again.exception))
        with self.assertRaises(ValueError) as nothing:
            core.edit_one(text, 'совсем другой код', 'x')
        self.assertNotIn('Сейчас в файле рядом', str(nothing.exception))
    def test_missing_fragment_shows_function_text_or_outline(self):
        before = ('import os\n\n\ndef prefetch(url):\n    cfg = dict(\n        timeout_sec=int(os.getenv("T", "240") or 240),\n    )\n    return cfg\n\n\n'
                  'class Job:\n    def run(self):\n        return 1\n')
        after = before.replace('timeout_sec=int(os.getenv("T", "240") or 240)', 'timeout_sec=_timeout()')
        stale = '        timeout_sec=int(os.getenv("T", "240") or 240),\n    )'
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, 'm.py').write_text(after, encoding='utf-8')
            for where, needle in (('prefetch', 'Текущий текст «prefetch»'), ('Job.run', 'Текущий текст «Job.run»'), ('', 'Функции и классы файла: prefetch')):
                with self.assertRaises(ValueError) as caught:
                    core.apply_edits(Path(folder), [('m.py', [(stale, '        x\n    )')], where)])
                message = str(caught.exception)
                self.assertIn('не найден фрагмент SEARCH', message)
                self.assertIn(needle, message, where)
            Path(folder, 'm.py').write_text(after, encoding='utf-8')
        text, short = '# нет функций\nx = 1\n', ''
        self.assertEqual(core.locate_hint('a.txt', text, 'f'), '')
        self.assertEqual(core.locate_hint('a.py', 'def broken(:\n', 'f'), short)
    def test_where_can_name_a_module_level_constant(self):
        text = 'import os\n\nSTEP_TIMEOUTS_SEC = {\n    "a": 10,\n    "b": 20,\n}\n\nOTHER = 1\n\n\ndef f():\n    return 1\n'
        self.assertEqual(core.top_assignment_spans(text, 'STEP_TIMEOUTS_SEC'), [(3, 6)])
        self.assertEqual(core.top_assignment_spans(text, 'f'), [])
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, 'm.py').write_text(text, encoding='utf-8')
            done = core.apply_edits(Path(folder), [('m.py', [('    "b": 20,', '    "b": 30,')], 'STEP_TIMEOUTS_SEC')])
            self.assertIn('"b": 30', str(done))
            with self.assertRaises(ValueError) as wrong:
                core.apply_edits(Path(folder), [('m.py', [('    "b": 20,', '    "b": 30,')], 'OTHER')])
            self.assertIn('перепутаны похожие места', str(wrong.exception))
            with self.assertRaises(ValueError) as inside:
                core.apply_edits(Path(folder), [('m.py', [('    return 1', '    return 2')], 'STEP_TIMEOUTS_SEC')])
            self.assertIn('перепутаны похожие места', str(inside.exception))
            Path(folder, 'm.py').write_text(text.replace('"b": 20', '"b": 21'), encoding='utf-8')
            with self.assertRaises(ValueError) as stale:
                core.apply_edits(Path(folder), [('m.py', [('    "x": 99,\n    "y": 98,', '    "x": 1,')], 'STEP_TIMEOUTS_SEC')])
            self.assertIn('Текущий текст «STEP_TIMEOUTS_SEC» (строки 3-6)', str(stale.exception))

if __name__ == '__main__':
    unittest.main(verbosity=2)


