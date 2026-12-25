"""Portable data handling for Помощник. Windows setup is in app.py."""
import ast
import contextlib
import difflib
import fnmatch
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from time import gmtime, localtime, mktime, monotonic, strftime, strptime
import unicodedata
from uuid import uuid4
import zipfile

PREFIX = 'HELPER_'
MANIFESTS = ('HELPER.json', 'ПОМОЩНИК.json')
MANIFEST = MANIFESTS[0]
META = '_Помощник'
DATA_EXTENSIONS = {'.txt', '.md'}
CODE_EXTENSIONS = {'.py', '.js', '.ts', '.tsx', '.jsx', '.c', '.cpp', '.h', '.hpp', '.inl', '.cs', '.go', '.rs',
                   '.java', '.kt', '.sql', '.html', '.css', '.sh'}
CONFIG_EXTENSIONS = {'.ini', '.json', '.toml', '.yml', '.yaml', '.cfg', '.uproject'}
TEXT_EXTENSIONS = DATA_EXTENSIONS | CODE_EXTENSIONS | CONFIG_EXTENSIONS
OK_NAMES = {'dockerfile', 'procfile', 'makefile', '.env.example', '.gitignore', '.dockerignore'}
SKIP_DIRS = {'node_modules', '__pycache__', 'venv', 'env', 'site-packages', 'dist', 'build', 'logs', 'sessions',
             'data', 'tmp', 'binaries', 'intermediate', 'saved', 'deriveddatacache'}
SKIP_FILES = {'package-lock.json', 'yarn.lock', 'pnpm-lock.yaml', 'poetry.lock', 'pipfile.lock'}
IGNORE_FILE = '.helperignore'
MAX_ARCHIVE = 16 * 1024 * 1024
MAX_EXPANDED = 32 * 1024 * 1024
MAX_FILES = 200
PHASE_RECORD = 'journal.json'
SNAPSHOT_NAME = 'ДЛЯ_НОВОГО_ЧАТА.zip'
LIGHT_NAME = 'ДЛЯ_НОВОГО_ЧАТА_ЛЕГКИЙ.md'
SNAPSHOT_FILE_LIMIT = 2 * 1024 * 1024
LIGHT_MAP_LIMIT = 14000
SMALL_FILE = 6 * 1024
LARGE_OUTLINE = 120
MEDIUM_OUTLINE = 30
LARGE_FILE = 30 * 1024
JOURNAL = 'ЖУРНАЛ_ИЗМЕНЕНИЙ.md'
BASELINE = 'Эталон'
NOTES_PENDING = 'заметки_ожидают.txt'
UNAPPLIED_FILE = 'Непринятые_правки.json'
UNAPPLIED_DAYS = 14
JOURNAL_KEEP = 400
FULL_OUTLINE = 100
NAME = re.compile(r'(?:помощник|helper)_[\w][\w .()-]{0,100}\.(txt|zip)', re.I)
RESERVED = re.compile(r'CON|PRN|AUX|NUL|COM[0-9¹²³]|LPT[0-9¹²³]', re.I)
SENSITIVE = re.compile(
    rb'BEGIN [A-Z ]*PRIVATE KEY'
    rb'|\b\d{8,10}:[A-Za-z0-9_-]{35}\b'
    rb'|\bsk-(?:ant-)?[A-Za-z0-9_-]{20,}'
    rb'|(?:password|passwd|secret|token|api[_-]?key)\w*[\x22\x27]?\s*[:=]\s*[\x22\x27][^\x22\x27\s]{12,}[\x22\x27]'
    rb'|^[ \t]*[\w.]*(?:password|passwd|secret|token|api[_-]?key)[\w.]*[ \t]*=[ \t]*'
    rb'(?=[^\s\x22\x27()$]*\d)[^\s\x22\x27()$]{12,}[ \t]*$',
    re.I | re.M)

HANDOFF_FILE = 'Docs/ПЕРЕДАЧА.md'
HANDOFF_TEMPLATE = """# ПЕРЕДАЧА ПРОЕКТА (короткий рабочий файл, не больше ~80 строк)

## Цель
Одно-два предложения: что за проект и для кого.

## Стек и запуск
Язык, библиотеки (например aiogram / python-telegram-bot), как запускать и тестировать, где хостинг.
Секреты: только ИМЕНА переменных окружения (BOT_TOKEN ...), значения не писать.

## Структура
- путь/к/файлу — одна строка о роли файла (только ключевые файлы)

## Сделано
- завершённые шаги, коротко

## Сейчас в работе
Что делаем, на каком шаге остановились, какой файл правим.

## Следующие шаги
1. ...

## Решения и причины
- что решили и почему (чтобы новый чат не предлагал отвергнутое)

## Известные проблемы
- ...
"""

SNAPSHOT_RULES = """Правила (для ИИ-ассистента, любой чат):
1. Прочитай «Состояние» и «Карту», проект заново не изучай. Эта передача актуальнее твоей памяти о прежних сообщениях: проект мог меняться в других чатах.
2. Токены ограничены, целые файлы не проси. Проси фрагменты, каждый в обратных кавычках на своей строке: `путь:функция`, `путь:Класс.метод`, `путь:120-180`. `путь:карта` даёт список функций файла, `папка/` даёт подробную карту папки. Не больше 3 запросов за раз. Файлы с пометкой БОЛЬШОЙ целиком запрашивать нельзя.
3. Правки только точечно, блоком на файл (одна или несколько пар). Все правки одного файла пиши одним блоком EDIT, а SEARCH копируй из текущего текста файла, не по памяти: пары применяются по порядку, вторая видит результат первой:
   === EDIT: путь/к/файлу.py | в: Класс.метод ===
   <<<<<<< SEARCH
   (3-10 целых строк из файла, точно как там, уникальных)
   =======
   (новые строки)
   >>>>>>> REPLACE
   === END EDIT ===
   Для .py «в:» обязательно, помощник проверит место: «в:» это функция или метод, где лежит SEARCH (`функция`, `Класс.метод`); для кода вне функций пиши `в: код вне функций`. Если в файле несколько похожих мест, не правь наугад, сначала спроси пользователя. Если помощник отказал: «не найден SEARCH» значит бери строки из фрагмента, который он показал, символ в символ, или запроси свежий `путь:функция`; «встречается N раз» значит добавь соседние строки; «не уверен, в каком месте» или «чат указал место…» значит исправь «в:» или спроси пользователя. Тот же блок повторно не отправляй. Новый файл или файл до 5 КБ можно целиком: === FILE: путь/к/файлу.py === ... === END FILE ===. FILE для существующего файла заменяет его целиком: без «...» и сокращений. Пользователь копирует твой ответ, помощник применяет блоки сам. Допустим также ZIP HELPER_<имя>.zip с HELPER.json {"schema":1,"files":[...],"run":[],"build":false}. Считай правку применённой, только когда пользователь подтвердил это или прислал отчёт «Применено».
4. Каждый завершённый этап обязан включать обновление `Docs/ПЕРЕДАЧА.md`. Если код или конфигурация изменены, но передача не обновлена, этап считается незавершённым. К ответу с правками добавляй заметку для журнала:
   === NOTE ===
   что сделано и зачем (1-2 строки)
   === END NOTE ===
   После завершённого шага добавляй обновлённый Docs/ПЕРЕДАЧА.md блоком FILE (целиком, коротко, до 80 строк). В нём укажи, что сделано, зачем, текущую точку остановки и следующий шаг. Если лимит контекста или сообщений подходит к концу, сначала обнови и отдай Docs/ПЕРЕДАЧА.md, затем дай краткий итог; не начинай новую крупную задачу. На слова «передача» или «заканчиваются токены» отдай его сразу. Журнал изменений ведёт помощник, в ПЕРЕДАЧУ его не копируй.
5. Секреты и значения токенов не пиши, только имена переменных.
6. Если пришла только эта передача, скажи в 3 строках, что понял, и спроси один раз: «Какую задачу берём дальше?».
7. Все блоки (EDIT, FILE, NOTE, RUN) отдавай внутри блока кода, чтобы работала кнопка «Копировать». Проверка на сервере: `=== RUN: название | ИМЯ ===`, команды по одной на строке, `=== END RUN ===`; ИМЯ бери из строки «Серверы для блоков RUN» в начале передачи (не пиши слово «сервер»). Только чтение (ls, cat, tail, grep, git status/log, systemctl status, docker ps/logs, pytest) и скрипты проверок проекта (python tests/..., в имени test/check/verif/qa), без `;` `&&` `>`. Меняющие команды (restart, rm, pip install) только по прямой просьбе пользователя: помощник покажет их красным и спросит отдельно. Результат пользователь вставит обратно в чат.
"""

SNAPSHOT_AGENTS = """# Старт в новом чате: снимок проекта

Если тебе отправили `ДЛЯ_НОВОГО_ЧАТА.zip`, открой архив и прочитай этот файл.
Затем прочитай `Docs/ПЕРЕДАЧА.md` (если есть) и `00_ПРОВЕРЬ_ПЕРЕД_ОТПРАВКОЙ.txt` со списком файлов.

""" + SNAPSHOT_RULES


def recognized(name):
    return name == unicodedata.normalize('NFC', name) and NAME.fullmatch(name) is not None


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temp = Path(file.name)
        try:
            file.write(data)
            file.flush()
            file.close()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def put_json(path, data):
    atomic(path, (json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def reparse(path):
    try:
        details = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(details.st_mode) or bool(getattr(details, 'st_file_attributes', 0) & 0x400)


def checked_parts(name):
    if not isinstance(name, str) or name != unicodedata.normalize('NFC', name):
        raise ValueError('Имена в ZIP должны быть строками в обычной форме Unicode.')
    parts = name.split('/')
    for part in parts:
        if (not part or part.endswith(('.', ' ')) or part in ('.', '..') or len(part) > 120
                or any(ord(c) < 32 or c in '<>:"\\|?*' for c in part)
                or RESERVED.fullmatch(part.split('.')[0])):
            raise ValueError(f'Недопустимый путь в ZIP: {name!r}')
    return parts


def type_ok(path):
    return path.suffix.lower() in TEXT_EXTENSIONS or path.name.lower() in OK_NAMES


def relative(name):
    parts = checked_parts(name)
    path = Path(*parts)
    folders = [part.lower() for part in parts[:-1]]
    hidden_folder = any(part.startswith('.') for part in parts[:-1])
    last = parts[-1]
    if (hidden_folder or parts[0] == META or any(part in SKIP_DIRS for part in folders)
            or (last.startswith('.') and last.lower() not in OK_NAMES) or not type_ok(path)
            or (parts[0] == 'Docs' and (len(parts) < 2 or path.suffix.lower() not in DATA_EXTENSIONS))):
        raise ValueError(f'Путь или тип не поддерживается: {name!r}')
    return path


def target(root, name):
    path = root
    for component in (name.parts if isinstance(name, Path) else Path(name).parts):
        path = path / component
        if reparse(path):
            raise ValueError(f'Ссылка или точка перенаправления в проекте: {path}')
    if not path.resolve().is_relative_to(root):
        raise ValueError('Выход из папки проекта.')
    return path


def read_candidate(path):
    if not recognized(path.name) or reparse(path) or not path.is_file():
        raise ValueError('Выбери обычный файл ПОМОЩНИК_*.zip или ПОМОЩНИК_*.txt.')
    before = path.stat()
    if before.st_size > MAX_ARCHIVE:
        raise ValueError('Предел входящего файла — 16 МиБ.')
    with path.open('rb') as stream:
        raw = stream.read(MAX_ARCHIVE + 1)
    after = path.stat()
    if (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size) or len(raw) != before.st_size:
        raise ValueError('Файл меняется. Дождись окончания скачивания и повтори.')
    return raw


def unpack(name, raw):
    if not recognized(name):
        raise ValueError('Ожидается имя ПОМОЩНИК_*.zip или ПОМОЩНИК_*.txt.')
    if Path(name).suffix.lower() == '.txt':
        raw.decode('utf-8-sig')
        if b'\0' in raw:
            raise ValueError('Ожидается текстовый TXT без нулевых байтов.')
        return {relative('Docs/' + name): raw}, [], False
    with zipfile.ZipFile(io.BytesIO(raw)) as package:
        entries = package.infolist()
        files = [info for info in entries if not info.is_dir()]
        if len(entries) > MAX_FILES or sum(file.file_size for file in entries) > MAX_EXPANDED:
            raise ValueError('В ZIP слишком много файлов или больше 32 МиБ после распаковки.')
        seen = set()
        for info in entries:
            if stat.S_ISLNK(info.external_attr >> 16) or info.flag_bits & 1:
                raise ValueError('Ссылки и зашифрованные элементы ZIP не поддерживаются.')
            normalized = unicodedata.normalize('NFC', info.orig_filename).casefold().rstrip('/')
            if normalized in seen or info.orig_filename != info.filename:
                raise ValueError('В ZIP неоднозначные или одинаковые имена.')
            seen.add(normalized)
            if info.is_dir():
                checked_parts(info.filename[:-1])
        present = [item for item in MANIFESTS if item in [info.filename for info in files]]
        if len(present) != 1:
            raise ValueError('В корне ZIP нужен ровно один манифест: ' + ' или '.join(MANIFESTS) + '.')
        manifest_name = present[0]
        manifest = json.loads(package.read(manifest_name).decode('utf-8-sig'))
        if (not isinstance(manifest, dict) or set(manifest) - {'schema', 'files', 'run', 'build'}
                or type(manifest.get('schema')) is not int or manifest['schema'] != 1
                or not isinstance(manifest.get('files'), list) or not manifest['files']):
            raise ValueError('Неподдерживаемый формат манифеста.')
        names = manifest['files']
        if not all(isinstance(item, str) for item in names) or len(set(names)) != len(names):
            raise ValueError('Список files должен содержать разные имена файлов.')
        if set(names) != {info.filename for info in files} - {manifest_name}:
            raise ValueError('Список files должен точно совпадать с файлами ZIP.')
        payload = {}
        for item in names:
            path = relative(item)
            data = package.read(item)
            data.decode('utf-8-sig')
            if b'\0' in data:
                raise ValueError('В пакете принимаются текстовые файлы.')
            payload[path] = data
        run = manifest.get('run', [])
        build = manifest.get('build', False)
        if not isinstance(run, list) or type(build) is not bool or len(run) > 8:
            raise ValueError('Неверные поля run или build.')
        scripts = []
        for item in run:
            path = relative(item)
            if (path not in payload or path.parts[0] != 'Scripts' or path.suffix.lower() != '.py'
                    or not path.name.startswith('RUN_') or path in scripts):
                raise ValueError('Каждый запуск — отдельный Scripts/.../RUN_*.py из этого ZIP.')
            scripts.append(path)
        return payload, scripts, build


def auto_allowed(payload, scripts, build):
    return not scripts and not build and all(path.parts[0] == 'Docs' for path in payload)


def metadata(root):
    return target(root, META)


def journal_metadata(root):
    """Метаданные журнала и заметок для конкретного проекта и Git-контекста."""
    return metadata(root) / 'Журналы по веткам' / project_branch_key(root)


def project_branch_key(root):
    """Стабильный непрозрачный ключ проекта и ветки; читает .git/HEAD, не требует Git CLI."""
    project = Path(root).resolve()
    branch = 'no-git'
    marker = project / '.git'
    try:
        git_dir = None
        if reparse(marker):
            branch = 'git-state-unavailable'
        elif marker.is_dir():
            git_dir = marker
        elif marker.is_file():
            pointer = marker.read_text(encoding='utf-8-sig').strip()
            if pointer.startswith('gitdir: '):
                git_dir = Path(pointer[7:].strip())
                if not git_dir.is_absolute():
                    git_dir = project / git_dir
            else:
                branch = 'git-state-unavailable'
        if git_dir is not None:
            head = git_dir / 'HEAD'
            if reparse(head):
                branch = 'git-state-unavailable'
            else:
                value = head.read_text(encoding='utf-8-sig').strip()
                if value.startswith('ref: ') and value[5:].strip():
                    branch = 'ref:' + value[5:].strip()
                elif re.fullmatch(r'[0-9a-fA-F]{40,64}', value):
                    branch = 'detached:' + value.casefold()
                else:
                    branch = 'git-state-unavailable'
    except (OSError, UnicodeError, ValueError):
        branch = 'git-state-unavailable'
    identity = str(project).casefold() + '\\0' + branch
    return digest(identity.encode('utf-8'))[:24]


def current(path):
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_size > MAX_EXPANDED:
        raise ValueError(f'Назначение занято или файл слишком большой: {path}')
    return path.read_bytes()


def path_hash(raw):
    return digest(raw) if raw is not None else None


def report(root, outbox, job, lines, status):
    message = '\n'.join([*lines, status]) + '\n'
    path = metadata(root) / 'Отчёты' / f'{job}.txt'
    atomic(path, message.encode('utf-8'))
    if outbox is not None:
        try:
            atomic(outbox / path.name, message.encode('utf-8'))
        except OSError as error:
            print(f'Не удалось записать отчёт в папку обмена: {error}', flush=True)
    return path


def prepare(root, payload, job):
    folder = metadata(root) / 'Резервные копии' / job
    changes = []
    for path, data in payload.items():
        previous = current(target(root, path))
        if previous == data:
            continue
        relative_name = path.as_posix()
        if previous is not None:
            atomic(folder / 'before' / path, previous)
        changes.append(dict(path=relative_name, before=path_hash(previous), after=digest(data)))
    put_json(folder / PHASE_RECORD, {'phase':'writing', 'changes':changes})
    return folder, changes


def restore(root, folder, interrupted=False):
    record_path = folder / PHASE_RECORD
    record = read_json(record_path)
    pending = []
    for item in record['changes']:
        rel = relative(item['path'])
        path = target(root, rel)
        actual_hash = path_hash(current(path))
        if interrupted and actual_hash == item['before']:
            continue
        if actual_hash != item['after']:
            raise ValueError(f'Пользовательские изменения требуют ручной сверки: {rel}')
        previous = None if item['before'] is None else (folder / 'before' / rel).read_bytes()
        if path_hash(previous) != item['before']:
            raise ValueError(f'Не совпадает резервная копия: {rel}')
        pending.append((path, previous))
    record['phase'] = 'restoring'
    put_json(record_path, record)
    for path, previous in pending:
        if previous is None:
            path.unlink(missing_ok=True)
        else:
            atomic(path, previous)
    record['phase'] = 'restored'
    put_json(record_path, record)


def install_files(root, payload, job):
    folder, changes = prepare(root, payload, job)
    try:
        for item in changes:
            rel = relative(item['path'])
            path = target(root, rel)
            if path_hash(current(path)) != item['before']:
                raise ValueError(f'Файл изменился в ходе установки: {rel}')
            atomic(path, payload[rel])
    except (OSError, ValueError):
        restore(root, folder, interrupted=True)
        raise
    for rel, body in payload.items():
        if current(target(root, rel)) != body:
            raise ValueError(f'После записи файл не совпадает с ответом чата: {target(root, rel)}')
    put_json(folder / PHASE_RECORD, {'phase':'installed', 'changes':changes})
    return folder


BACKUPS_KEEP = 10
STATS_FILE = 'Статистика.json'


def plural(number, forms):
    last, tens = number % 10, number % 100
    if last == 1 and tens != 11:
        return forms[0]
    if 2 <= last <= 4 and not 12 <= tens <= 14:
        return forms[1]
    return forms[2]


def size_text(size):
    value = float(size)
    for unit in ('Б', 'КБ', 'МБ', 'ГБ'):
        if value < 1024 or unit == 'ГБ':
            return f'{value:.0f} {unit}' if unit == 'Б' else f'{value:.1f} {unit}'
        value /= 1024


def folder_size(folder):
    total = 0
    for where, _, names in os.walk(folder):
        for name in names:
            try:
                total += os.lstat(os.path.join(where, name)).st_size
            except OSError:
                pass
    return total


def backup_jobs(root):
    """Копии по задачам: [(папка, запись журнала, время изменения)], новые первыми. Папки без читаемого журнала пропускаются."""
    jobs = []
    for record_path in (metadata(root) / 'Резервные копии').glob('*/' + PHASE_RECORD):
        try:
            record = read_json(record_path)
            stamp = record_path.stat().st_mtime_ns
        except (OSError, ValueError):
            continue
        if isinstance(record, dict) and isinstance(record.get('changes'), list):
            jobs.append((record_path.parent, record, stamp))
    jobs.sort(key=lambda item: item[2], reverse=True)
    return jobs


def backup_summary(root):
    jobs = backup_jobs(root)
    return len(jobs), sum(folder_size(folder) for folder, _, _ in jobs)


def job_time(name, fallback_ns):
    try:
        return int(mktime(strptime(name[:15], '%Y%m%d-%H%M%S')))
    except (ValueError, OverflowError):
        return int(fallback_ns // 1_000_000_000)


def collect_stats(root):
    """Дописывает в Статистика.json завершённые задачи из резервных копий. Запись остаётся после очистки копий."""
    path = metadata(root) / STATS_FILE
    try:
        store = read_json(path)
        jobs = store['jobs'] if isinstance(store, dict) and isinstance(store.get('jobs'), dict) else {}
    except (OSError, ValueError, KeyError):
        jobs = {}
    changed = False
    for folder, record, stamp in backup_jobs(root):
        phase = record.get('phase')
        if phase not in ('installed', 'restored'):
            continue
        entry = {'t': job_time(folder.name, stamp), 'files': len(record['changes']), 'restored': phase == 'restored'}
        if jobs.get(folder.name) != entry:
            jobs[folder.name] = entry
            changed = True
    if changed:
        put_json(path, {'jobs': jobs})
    return jobs


def backup_cleanup_candidates(root, keep=BACKUPS_KEEP):
    """Возвращает только целые каталоги копий, которые разрешено удалять."""
    base = metadata(root) / 'Резервные копии'
    if reparse(base):
        raise ValueError(f'Папка резервных копий является ссылкой, чистить не буду: {base}')
    collect_stats(root)
    jobs = backup_jobs(root)
    protected = {folder for folder, _, _ in jobs[:keep]}
    for folder, record, _ in jobs:
        if record.get('phase') == 'installed' and record['changes']:
            protected.add(folder)
            break
    return [
        folder for folder, record, _ in jobs
        if folder not in protected
        and record.get('phase') in ('installed', 'restored')
        and folder.parent == base
        and not reparse(folder)
    ]


def clean_backups(root, keep=BACKUPS_KEEP, selected=None):
    """Удаляет разрешённые копии; selected ограничивает удаление указанными каталогами."""
    selected_paths = None if selected is None else {Path(path).resolve() for path in selected}
    base = metadata(root) / 'Резервные копии'
    if reparse(base):
        raise ValueError(f'Папка резервных копий является ссылкой, чистить не буду: {base}')
    collect_stats(root)
    jobs = backup_jobs(root)
    protected = {folder for folder, _, _ in jobs[:keep]}
    for folder, record, _ in jobs:
        if record.get('phase') == 'installed' and record['changes']:
            protected.add(folder)
            break
    removed = freed = skipped = 0
    for folder, record, _ in jobs:
        if folder in protected:
            continue
        if record.get('phase') not in ('installed', 'restored') or folder.parent != base or reparse(folder):
            skipped += 1
            continue
        if selected_paths is not None and folder.resolve() not in selected_paths:
            continue
        size = folder_size(folder)
        try:
            shutil.rmtree(folder)
        except OSError:
            skipped += 1
            continue
        removed += 1
        freed += size
    return removed, freed, skipped


def clean_question(count, size):
    return (f'Резервных копий: {count}, они занимают {size_text(size)}.\n\n'
            f'Оставить {BACKUPS_KEEP} последних, остальные удалить?\n\n'
            'Кнопка «Откат» продолжит работать с оставшимися копиями. Статистика продуктивности сохранится.')


def clean_result(removed, freed, skipped):
    text = f'Удалено копий: {removed}, освобождено {size_text(freed)}.'
    return text + (f' Не тронуто: {skipped} (незавершённые или недоступные).' if skipped else '')


def productivity(root, now=None):
    jobs = collect_stats(root)
    now = mktime(localtime()) if now is None else now

    def day(stamp):
        moment = localtime(stamp)
        return moment.tm_year, moment.tm_mon, moment.tm_mday

    today = day(now)

    def back(shift):
        return day(mktime((today[0], today[1], today[2] - shift, 12, 0, 0, 0, 0, -1)))

    per_day, restored_total, restored_today = {}, 0, 0
    for entry in jobs.values():
        try:
            stamp, files = float(entry['t']), int(entry['files'])
        except (KeyError, TypeError, ValueError):
            continue
        if entry.get('restored'):
            restored_total += 1
            restored_today += day(stamp) == today
        if files > 0:
            slot = per_day.setdefault(day(stamp), [0, 0])
            slot[0] += 1
            slot[1] += files

    def span(days):
        slots = [per_day.get(back(shift), (0, 0)) for shift in range(days)]
        return sum(item[0] for item in slots), sum(item[1] for item in slots)

    streak, shift = 0, 0 if today in per_day else 1
    while shift < 3650 and back(shift) in per_day:
        streak += 1
        shift += 1
    best = max(per_day.items(), key=lambda item: (item[1][0], item[0])) if per_day else None
    return dict(today=span(1), week=span(7), month=span(30),
                total=(sum(v[0] for v in per_day.values()), sum(v[1] for v in per_day.values())),
                restored_total=restored_total, restored_today=restored_today, streak=streak,
                first=min(per_day) if per_day else None, best=(best[0], best[1][0]) if best else None)


def productivity_lines(stats, copies=None):
    def amount(pair):
        packs, files = pair
        return (f'{packs} {plural(packs, ("пакет", "пакета", "пакетов"))}, '
                f'{files} {plural(files, ("файл", "файла", "файлов"))}')

    def date(value):
        return f'{value[2]:02d}.{value[1]:02d}.{value[0]}'

    lines = [f'Сегодня: {amount(stats["today"])}', f'За 7 дней: {amount(stats["week"])}',
             f'За 30 дней: {amount(stats["month"])}',
             f'За всё время: {amount(stats["total"])}' + (f' (с {date(stats["first"])})' if stats['first'] else '')]
    lines.append(f'Откатов: {stats["restored_total"]}' + (f', сегодня {stats["restored_today"]}' if stats['restored_today'] else ''))
    if stats['streak']:
        lines.append(f'Дней подряд с работой: {stats["streak"]}')
    if stats['best']:
        lines.append(f'Лучший день: {date(stats["best"][0])}, {stats["best"][1]} {plural(stats["best"][1], ("пакет", "пакета", "пакетов"))}')
    if copies:
        lines.append(f'Резервных копий на диске: {copies[0]}, {size_text(copies[1])}')
    lines += ['', 'Пакет: один применённый ответ чата. История хранится в Статистика.json',
              'и не пропадает при очистке резервных копий.']
    return lines


def job_id():
    return strftime('%Y%m%d-%H%M%S') + '-' + uuid4().hex[:12]


def matches_editor():
    if os.name != 'nt':
        return False
    program = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32' / 'tasklist.exe'
    result = subprocess.run([str(program), '/FI', 'IMAGENAME eq UnrealEditor.exe', '/NH'],
                            capture_output=True, check=True, timeout=15,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    return b'unrealeditor.exe' in result.stdout.lower()


def command_build(root, engine):
    if engine is None:
        raise ValueError('Укажи папку Unreal Engine в настройках или выбери пакет без build.')
    program = engine / 'Engine/Binaries/DotNET/UnrealBuildTool/UnrealBuildTool.exe'
    projects = list(root.glob('*.uproject'))
    targets = list((root / 'Source').glob('*Editor.Target.cs'))
    if not program.is_file() or len(projects) != 1 or len(targets) != 1:
        raise ValueError('Для сборки нужны UnrealBuildTool, один .uproject и одна цель *Editor.Target.cs.')
    name = targets[0].name.removesuffix('.Target.cs')
    return [str(program), name, 'Win64', 'Development', f'-Project={projects[0]}', '-WaitMutex', '-NoHotReloadFromIDE']


def run_jobs(commands, root, job):
    details = metadata(root) / 'Логи' / f'{job}.log'
    details.parent.mkdir(parents=True, exist_ok=True)
    with details.open('wb') as log:
        for command in commands:
            result = subprocess.run(command, cwd=root, stdin=subprocess.DEVNULL, stdout=log,
                                    stderr=subprocess.STDOUT, timeout=900)
            if result.returncode:
                raise RuntimeError(f'Команда вернула код {result.returncode}. Подробности в {details.name}.')


def raise_walk_error(error):
    raise error


def ignore_patterns(root):
    path = root / IGNORE_FILE
    try:
        lines = path.read_text(encoding='utf-8-sig').splitlines() if path.is_file() and not reparse(path) else []
    except (OSError, UnicodeError):
        return []
    return [line.strip().replace('\\', '/') for line in lines if line.strip() and not line.lstrip().startswith('#')]


def ignored(patterns, rel):
    parts = rel.split('/')
    for pattern in patterns:
        clean = pattern.rstrip('/')
        if (fnmatch.fnmatch(rel, clean) or rel.startswith(clean + '/')
                or any(fnmatch.fnmatch(part, clean) for part in parts)):
            return True
    return False


def snapshot_sources(root):
    patterns = ignore_patterns(root)

    def candidate(file):
        name = file.name
        if name.startswith('.') and name.lower() not in OK_NAMES:
            return False
        if name.lower() in SKIP_FILES or not (type_ok(file) or name == 'AGENTS.md'):
            return False
        return not reparse(file) and file.is_file()

    first = root / 'AGENTS.md'
    if candidate(first):
        yield first
    for current_folder, dirs, files in os.walk(root, onerror=raise_walk_error):
        directory = Path(current_folder)
        dirs[:] = sorted(name for name in dirs
                         if not name.startswith('.') and name.lower() not in SKIP_DIRS
                         and not (directory == root and name == META) and not reparse(directory / name)
                         and not ignored(patterns, (directory / name).relative_to(root).as_posix()))
        for name in sorted(files):
            file = directory / name
            rel = file.relative_to(root).as_posix()
            if rel != 'AGENTS.md' and candidate(file) and not ignored(patterns, rel):
                yield file


def snapshot_signature(root):
    entries = []
    for file in snapshot_sources(root):
        info = file.stat()
        if info.st_size <= SNAPSHOT_FILE_LIMIT:
            entries.append((file.relative_to(root).as_posix(), info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino))
    return tuple(entries)


def section_sizes(text):
    """[(heading, bytes)] of a handoff text, to show what weighs what."""
    result = []
    for part in re.split(r'(?m)^(?=#{1,2} )', text):
        if part.strip():
            result.append((part.splitlines()[0].lstrip('# ').split(' (')[0][:40], len(part.encode('utf-8'))))
    return result


def approx_tokens(chars):
    return max(1, chars // 3)


def py_span(node):
    start = min([node.lineno] + [item.lineno for item in getattr(node, 'decorator_list', [])])
    return start, node.end_lineno


def py_outline(raw, limit=40):
    try:
        tree = ast.parse(raw.decode('utf-8-sig'))
    except (SyntaxError, ValueError, UnicodeError, RecursionError, MemoryError):
        return []

    def short(text, size=120):
        text = ' '.join(str(text).split())
        return text if len(text) <= size else text[:size - 1] + '…'

    def function(node, indent='', owner=''):
        prefix = ''.join(f'@{short(ast.unparse(item), 60)} ' for item in node.decorator_list[:2])
        kind = 'async ' if isinstance(node, ast.AsyncFunctionDef) else ''
        names = ', '.join(arg.arg for arg in node.args.args if arg.arg not in ('self', 'cls'))
        start, end = py_span(node)
        return (short(f'{indent}{prefix}{kind}{node.name}({names}) L{start}-{end}'),
                f'{owner}{node.name} L{start}-{end}')

    items = []
    doc = ast.get_docstring(tree)
    if doc:
        items.append(('«' + short(doc.splitlines()[0], 90) + '»', None))
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            items.append(function(node))
        elif isinstance(node, ast.ClassDef):
            start, end = py_span(node)
            items.append((short(f'class {node.name} L{start}-{end}'), f'class {node.name} L{start}-{end}'))
            items.extend(function(item, '  ', node.name + '.') for item in node.body
                         if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)))
    total = len(items)
    result = [full for full, compact in items[:FULL_OUTLINE]]
    chunk = ''
    for full, compact in items[FULL_OUTLINE:limit]:
        if compact is None:
            continue
        if chunk and len(chunk) + len(compact) > 110:
            result.append(chunk)
            chunk = ''
        chunk = f'{chunk}, {compact}' if chunk else compact
    if chunk:
        result.append(chunk)
    if total > limit:
        result.append(f'… ещё {total - limit} элементов: проси по строкам или по именам')
    return result


def py_ranges(raw):
    tree = ast.parse(raw.decode('utf-8-sig'))
    ranges = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            ranges[node.name] = py_span(node)
        elif isinstance(node, ast.ClassDef):
            ranges[node.name] = py_span(node)
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    ranges[f'{node.name}.{item.name}'] = py_span(item)
    return ranges


JS_OUTLINE = re.compile(r'^[ \t]*(?:export\s+(?:default\s+)?)?(?:async\s+)?(?:function\*?\s+(\w+)|class\s+(\w+)'
                        r'|(?:const|let)\s+(\w+)\s*=\s*(?:async\s*)?(?:\(|function))', re.M)
JS_IMPORT = re.compile(r"""(?:from\s+|require\(\s*|import\s+)['"](\.{1,2}/[^'"]+)['"]""")


def outline(name, raw, limit=40):
    suffix = Path(name).suffix.lower()
    if suffix == '.py':
        return py_outline(raw, limit)
    if suffix in {'.js', '.ts', '.tsx', '.jsx'}:
        text = raw.decode('utf-8-sig', errors='replace')
        found = [f'{next(group for group in match.groups() if group)} L{text.count(chr(10), 0, match.start(match.lastindex)) + 1}'
                 for match in JS_OUTLINE.finditer(text)]
        return [', '.join(found[:limit])] if found else []
    return []


def module_index(contents):
    index = {}
    for name in contents:
        if not name.endswith('.py'):
            continue
        parts = name[:-3].split('/')
        if parts[-1] == '__init__':
            parts = parts[:-1]
        for start in range(len(parts)):
            key = '.'.join(parts[start:])
            if key:
                index[key] = None if key in index and index[key] != name else name
    return index


def local_imports(name, raw, index, names):
    found = set()
    suffix = Path(name).suffix.lower()
    if suffix == '.py':
        try:
            tree = ast.parse(raw.decode('utf-8-sig'))
        except (SyntaxError, ValueError, UnicodeError, RecursionError, MemoryError):
            return []
        package = name.split('/')[:-1]
        candidates = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                candidates.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ''
                if node.level:
                    keep = package[:len(package) - (node.level - 1)] if node.level > 1 else package
                    base = '.'.join(keep + ([base] if base else []))
                candidates.extend(f'{base}.{alias.name}' if base else alias.name for alias in node.names)
        for candidate in candidates:
            parts = candidate.split('.')
            for size in range(len(parts), 0, -1):
                target_name = index.get('.'.join(parts[:size]))
                if target_name:
                    found.add(target_name)
                    break
                if '.'.join(parts[:size]) in index:
                    break
    elif suffix in {'.js', '.ts', '.tsx', '.jsx'}:
        folder = name.split('/')[:-1]
        for match in JS_IMPORT.finditer(raw.decode('utf-8-sig', errors='replace')):
            parts = list(folder)
            for part in match.group(1).split('/'):
                if part == '..':
                    parts = parts[:-1]
                elif part != '.':
                    parts.append(part)
            base = '/'.join(parts)
            for option in [base] + [base + ext for ext in ('.js', '.ts', '.tsx', '.jsx')] + \
                          [f'{base}/index{ext}' for ext in ('.js', '.ts', '.tsx', '.jsx')]:
                if option in names:
                    found.add(option)
                    break
    found.discard(name)
    return sorted(found)


def decorator_tag(node):
    values = []
    for decorator in getattr(node, 'decorator_list', []):
        for part in ast.walk(decorator):
            if isinstance(part, ast.Constant) and isinstance(part.value, str) and 0 < len(part.value) <= 24:
                values.append(part.value)
    return '«' + '|'.join(values[:2]) + '»' if values else ''


def compact_names(name, raw, with_lines, limit):
    """([`name«tag» L1-2`, ...], how many were cut). Python and JS/TS only."""
    suffix = Path(name).suffix.lower()
    items = []
    if suffix == '.py':
        try:
            tree = ast.parse(raw.decode('utf-8-sig'))
        except (SyntaxError, ValueError, UnicodeError, RecursionError, MemoryError):
            return [], 0
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                start, end = py_span(node)
                items.append(f'{node.name}{decorator_tag(node)}' + (f' L{start}-{end}' if with_lines else ''))
            elif isinstance(node, ast.ClassDef):
                start, end = py_span(node)
                items.append(f'class {node.name}' + (f' L{start}-{end}' if with_lines else ''))
                if with_lines:
                    for item in node.body:
                        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            first, last = py_span(item)
                            items.append(f'{node.name}.{item.name}{decorator_tag(item)} L{first}-{last}')
    elif suffix in {'.js', '.ts', '.tsx', '.jsx'}:
        text = raw.decode('utf-8-sig', errors='replace')
        for match in JS_OUTLINE.finditer(text):
            label = next(group for group in match.groups() if group)
            items.append(label + (f' L{text.count(chr(10), 0, match.start(match.lastindex)) + 1}' if with_lines else ''))
    return items[:limit], max(0, len(items) - limit)


def module_doc(name, raw):
    if not name.endswith('.py'):
        return ''
    try:
        doc = ast.get_docstring(ast.parse(raw.decode('utf-8-sig')))
    except (SyntaxError, ValueError, UnicodeError, RecursionError, MemoryError):
        return ''
    return ' '.join(doc.splitlines()[0].split())[:80] if doc else ''


def wrap_items(items, width=110):
    lines, chunk = [], ''
    for item in items:
        if chunk and len(chunk) + len(item) + 2 > width:
            lines.append(chunk)
            chunk = ''
        chunk = f'{chunk}, {item}' if chunk else item
    if chunk:
        lines.append(chunk)
    return lines


def directory_map(root, folder):
    """Detailed map of one folder: every function with decorators and lines."""
    base = (root / folder.strip('/')).resolve()
    names = []
    for file in snapshot_sources(root):
        rel = file.relative_to(root).as_posix()
        if rel.startswith(folder.strip('/') + '/'):
            names.append(rel)
    if not names:
        raise ValueError('в папке нет файлов для карты')
    contents = {}
    for rel in names:
        data = current(target(root, Path(rel)))
        if data is not None and len(data) <= SNAPSHOT_FILE_LIMIT and not SENSITIVE.search(data) and b'\0' not in data:
            contents[rel] = data
    index = module_index(contents)
    known = set(contents)
    lines = []
    for rel, raw in contents.items():
        count = raw.count(b'\n') + (1 if raw and not raw.endswith(b'\n') else 0)
        lines.append(f'- {rel} ({kib(len(raw))}, {count} стр.)')
        deps = local_imports(rel, raw, index, known)
        if deps:
            lines.append('    → ' + ', '.join(deps[:10]))
        lines.extend('    ' + item for item in outline(rel, raw, 200))
    return '\n'.join(lines)


def kib(size):
    return f'{size / 1024:.1f} КБ' if size < 10240 else f'{round(size / 1024)} КБ'


def git_summary(root):
    if not (root / '.git').exists():
        return ''
    lines = []
    for title, command in (('Последние коммиты', ['log', '-n', '10', '--oneline']),
                           ('Не закоммичено', ['status', '--short'])):
        try:
            result = subprocess.run(['git', '-C', str(root), *command], capture_output=True, timeout=6,
                                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except (OSError, subprocess.SubprocessError):
            return ''
        text = result.stdout.decode('utf-8', errors='replace').strip().splitlines()
        if result.returncode == 0 and text:
            lines.extend([f'{title}:', *('  ' + line for line in text[:30])])
    return '\n'.join(lines)


def find_handoff(root):
    docs = root / 'Docs'
    if not docs.is_dir() or reparse(docs):
        return None
    options = [file for file in docs.iterdir()
               if file.is_file() and not reparse(file) and file.suffix.lower() in DATA_EXTENSIONS
               and any(word in file.name.casefold() for word in ('передача', 'handoff'))]
    return max(options, key=lambda file: file.stat().st_mtime_ns, default=None)


def recent_packages(root, limit=5):
    folder = metadata(root) / 'Отчёты'
    if not folder.is_dir():
        return []
    files = sorted((file for file in folder.glob('*.txt') if file.is_file()),
                   key=lambda file: file.stat().st_mtime_ns, reverse=True)[:limit]
    result = []
    for file in files:
        try:
            lines = file.read_text(encoding='utf-8').splitlines()
        except (OSError, UnicodeError):
            continue
        if len(lines) < 2:
            continue
        body = [line for line in lines[1:-1] if not line.startswith('SHA-256')]
        when = strftime('%Y-%m-%d %H:%M', localtime(file.stat().st_mtime))
        result.append(f'- {when} {lines[0].removeprefix("Файл: ")}: {lines[-1]}'
                      + (' → ' + ', '.join(body[:8]) if body else ''))
    return result


FIRST_TIME = ('Это существующий проект, файла передачи ещё нет. Сначала попроси у меня только те файлы, которые нужны, '
              'чтобы понять назначение, запуск и структуру проекта (пути одним списком в обратных кавычках). '
              'Потом создай Docs/ПЕРЕДАЧА.md по шаблону ниже и отдай блоком === FILE: Docs/ПЕРЕДАЧА.md ===.')
CONTINUE = ('Продолжаем проект. Прочитай передачу ниже целиком и следуй её правилам. Проект заново не изучай. '
            'Если ты уже работал над этим проектом в этом чате, считай эту передачу актуальнее своей памяти: '
            'файлы могли измениться без тебя. Нужные места запрашивай фрагментами, а не целыми файлами.')


def compose_start(root, task=''):
    """One text for a brand-new chat: instruction + light handoff + today's task."""
    snapshot(root)
    light = (metadata(root) / LIGHT_NAME).read_text(encoding='utf-8')
    intro = CONTINUE if find_handoff(root) is not None else FIRST_TIME
    task = task.strip()
    ending = f'Задача на сегодня: {task}' if task else 'Задачу я напишу следующим сообщением. Пока подтверди одной строкой, что готов.'
    return f'{intro}\n\n---\n{light}\n---\n{ending}\n'


def split_selector(name):
    """`bot/main.py:cmd_start` -> ('bot/main.py', 'cmd_start')."""
    if ':' in name:
        head, tail = name.rsplit(':', 1)
        if tail.strip() and (re.search(r'\.\w{1,8}$', head.strip()) or head.strip().lower() in OK_NAMES):
            return head.strip(), tail.strip()
    return name, None


def dir_ok(root, name):
    try:
        parts = checked_parts(name.rstrip('/'))
    except ValueError:
        return False
    if any(part.startswith('.') or part.lower() in SKIP_DIRS or part == META for part in parts):
        return False
    folder = root.joinpath(*parts)
    return folder.is_dir() and not reparse(folder)


MAP_WORDS = {'карта', 'map', 'outline'}


def extract_file_requests(text):
    """Если текст состоит только из строк-запросов (путь:функция, строки, карта, папка/), возвращает список; иначе []."""
    cleaned_text = normalize_clip(text)
    if not cleaned_text or '===' in cleaned_text:
        return []
    lines = [line.strip() for line in cleaned_text.split('\n') if line.strip()]
    fence = '`' * 3
    if lines and lines[0].startswith(fence) and not lines[0].startswith(fence + fence):
        lines = lines[1:]
    if lines and lines[-1] == fence:
        lines = lines[:-1]
    if not lines or len(lines) > 40:
        return []
    requests = []
    for line in lines:
        item = LIST_MARK.sub('', line).strip().strip('`"\'').replace('\\', '/')
        if not item:
            continue
        path_name, selector = split_selector(item)
        if selector is not None:
            if ' ' in path_name:
                return []
            sel = selector.strip()
            valid_sel = (
                sel.lower() in MAP_WORDS
                or re.fullmatch(r'(?:[Ll]|строк[аи]?\s*)?\d+(?:\s*[-–]\s*\d+)?', sel) is not None
                or re.fullmatch(r'[A-Za-z_][\w.]*', sel) is not None
            )
            if not valid_sel:
                return []
        else:
            if ' ' in item:
                return []
            is_dir = item.endswith('/') and len(item) > 1
            is_file = bool(re.search(r'\.\w{1,8}$', item) or item.lower() in OK_NAMES)
            if not is_dir and not is_file:
                return []
        if item not in requests:
            requests.append(item)
    return requests


def find_requested(root, text):
    """Project files or fragments mentioned in a chat message (backticked paths or one path per line)."""
    candidates = re.findall(r'`([^`\n]+)`', text)
    ticked = bool(candidates)
    if not candidates:
        candidates = [line for line in re.split(r'[\n,;]+', text)]
    index = {}
    for file in snapshot_sources(root):
        index.setdefault(file.name.casefold(), []).append(file.relative_to(root).as_posix())
    found, missing = [], []
    for raw in candidates:
        name = LIST_MARK.sub('', raw).strip().strip('`"\'').replace('\\', '/')
        path_name, selector = split_selector(name)
        if path_name.endswith('/') and len(path_name) > 1:
            if dir_ok(root, path_name):
                if path_name not in found:
                    found.append(path_name)
            elif ticked and name not in missing:
                missing.append(name)
            continue
        if not path_name or not (re.search(r'\.\w{1,8}$', path_name) or path_name.lower() in OK_NAMES):
            continue
        try:
            safe_path = relative(path_name)
        except ValueError:
            if (ticked or ' ' not in name) and name not in missing:
                missing.append(name)
            continue
        try:
            exact = current(target(root, safe_path)) is not None
        except (ValueError, OSError):
            exact = False
        if exact:
            chosen = path_name
        else:
            matches = index.get(path_name.rsplit('/', 1)[-1].casefold(), [])
            chosen = matches[0] if len(matches) == 1 else None
        if chosen is None:
            if (ticked or ' ' not in name) and name not in missing:
                missing.append(name)
        else:
            entry = chosen + (f':{selector}' if selector else '')
            if entry not in found:
                found.append(entry)
    return found, missing


def select_fragment(path, data, selector):
    text = data.decode('utf-8-sig')
    lines = text.split('\n')
    total = len(lines) - (1 if lines and lines[-1] == '' else 0)
    match = re.fullmatch(r'(?:[Ll]|строк[аи]?\s*)?(\d+)(?:\s*[-–]\s*(\d+))?', selector.strip())
    if match:
        start = int(match.group(1))
        end = int(match.group(2) or start)
    else:
        if path.suffix.lower() != '.py':
            raise ValueError('имена функций поддерживаются только в .py, укажи строки (например 120-180)')
        try:
            ranges = py_ranges(data)
        except (SyntaxError, ValueError, UnicodeError, RecursionError, MemoryError):
            raise ValueError('файл не разобрался как Python, укажи строки')
        if selector in ranges:
            start, end = ranges[selector]
        else:
            options = [value for key, value in ranges.items() if key.endswith('.' + selector)]
            if len(options) != 1:
                raise ValueError(f'нет такой функции или класса: {selector}')
            start, end = options[0]
    if start < 1 or start > total or end < start:
        raise ValueError(f'строки {start}-{end} вне файла (в нём {total} строк)')
    end = min(end, total)
    return start, end, '\n'.join(lines[start - 1:end])


EDIT_BLOCK = re.compile(r'^[ \t]*=== EDIT: (.+?) ===[ \t]*\n(.*?)^[ \t]*=== END EDIT ===[ \t]*$', re.M | re.S)
EDIT_PART = re.compile(r'^<{7} SEARCH[ \t]*\n(.*?)^={7}[ \t]*\n(.*?)^>{7} REPLACE[ \t]*$', re.M | re.S)
PLACEHOLDER = 'путь/к/файлу'


def parse_edits(text):
    def trim(value):
        return value[:-1] if value.endswith('\n') else value

    edits = []
    for match in EDIT_BLOCK.finditer(text.replace('\r\n', '\n')):
        header, _, rest = match.group(1).partition('|')
        name = header.strip().strip('`').replace('\\', '/')
        if PLACEHOLDER in name:
            continue
        where = re.match(r'\s*(?:в|in)\s*:\s*(.+?)\s*$', rest, re.I)
        pairs = [(trim(old), trim(new)) for old, new in EDIT_PART.findall(match.group(2))]
        if not pairs:
            raise ValueError(f'В блоке EDIT для {name} нет пар SEARCH/REPLACE.')
        edits.append((name, pairs, where.group(1).strip().strip('`') if where else ''))
    return edits


RUN_BLOCK = re.compile(r'^[ \t]*=== RUN: (.+?) ===[ \t]*\n(.*?)^[ \t]*=== END RUN ===[ \t]*$', re.M | re.S)
RUN_READ = {'ls', 'cat', 'head', 'tail', 'grep', 'egrep', 'rg', 'sed', 'wc', 'df', 'du', 'ps', 'pwd',
            'whoami', 'uname', 'uptime', 'date', 'free', 'stat', 'file', 'id', 'cut', 'echo', 'journalctl',
            'which', 'nproc', 'sha256sum', 'diff'}
RUN_BAD_FLAGS = {'tail': ('-f', '-F', '--follow'), 'journalctl': ('-f', '--follow', '--vacuum-size', '--vacuum-time', '--rotate', '--flush'),
                 'date': ('-s', '--set')}
RUN_FIND_BAD = {'-exec', '-execdir', '-ok', '-okdir', '-delete', '-fprint', '-fprintf', '-fls'}
RUN_SYSTEMCTL = {'status', 'is-active', 'is-enabled', 'is-failed', 'list-units', 'list-timers', 'show'}
RUN_DOCKER = {'ps', 'images', 'inspect', 'logs', 'stats', 'version', 'info'}
RUN_GIT = {'status', 'log', 'diff', 'show', 'rev-parse', 'blame', 'ls-files', 'branch'}
RUN_SECRET_PATH = re.compile(r'\.env|id_rsa|id_ed25519|\.ssh|shadow|\.pem\b|\.key\b|\.netrc|credentials', re.I)


CD_ONLY = re.compile(r'cd[ \t]+([^\s;&|<>$`"\'\\]+)')


def _split_run_block_commands(body, title):
    """Разбирает тело блока RUN в список команд, сохраняя переносы \\, многострочные кавычки и heredoc."""
    commands, buf = [], []
    quote = None
    heredoc_end = None
    heredoc_strip_tabs = False
    expect_backslash = False
    heredoc_pattern = re.compile(r'<<(-?)\s*(?:(["\'])([A-Za-z_][A-Za-z0-9_]*)\2|([A-Za-z_][A-Za-z0-9_]*))')
    fence = '`' * 3

    for raw_line in body.split('\n'):
        if heredoc_end is not None:
            buf.append(raw_line)
            check = raw_line.lstrip('\t') if heredoc_strip_tabs else raw_line
            if check.rstrip() == heredoc_end:
                heredoc_end = None
                heredoc_strip_tabs = False
                commands.append('\n'.join(buf).strip())
                buf.clear()
            continue

        stripped = raw_line.strip()
        if not buf and (not stripped or stripped.startswith(('#', fence))):
            continue

        if expect_backslash:
            prefix = buf.pop()[:-1]
            joined = (prefix + raw_line) if quote == '"' else (prefix.rstrip() + ' ' + raw_line.lstrip()).strip()
            buf.append(joined)
            expect_backslash = False
        else:
            buf.append(raw_line if buf else raw_line.lstrip())

        escaped = False
        index = 0
        while index < len(raw_line):
            char = raw_line[index]
            if quote == "'":
                if char == "'":
                    quote = None
                index += 1
                continue
            if escaped:
                escaped = False
                index += 1
                continue
            if char == '\\':
                if index == len(raw_line) - 1:
                    expect_backslash = True
                else:
                    escaped = True
                index += 1
                continue
            if quote == '"':
                if char == '"':
                    quote = None
                index += 1
                continue
            if char in ("'", '"'):
                quote = char
                index += 1
                continue
            if char == '#' and (index == 0 or raw_line[index - 1].isspace()):
                break
            if heredoc_end is None and raw_line.startswith('<<', index) and not raw_line.startswith('<<<', index):
                found = heredoc_pattern.match(raw_line, index)
                if found:
                    heredoc_strip_tabs = bool(found.group(1))
                    heredoc_end = found.group(3) or found.group(4)
                    index = found.end()
                    continue
            index += 1

        if heredoc_end is None and quote is None and not expect_backslash:
            commands.append('\n'.join(buf).strip())
            buf.clear()

    if heredoc_end is not None:
        raise ValueError(f'В блоке RUN «{title}» не закрыт heredoc «{heredoc_end}».')
    if quote is not None:
        raise ValueError(f'В блоке RUN «{title}» не закрыта кавычка {quote}.')
    if buf:
        commands.append('\n'.join(buf).strip())
    return [cmd for cmd in commands if cmd]


def parse_runs(text):
    """Блоки RUN из ответа чата: [(название, сервер, [команды])]. Пустые строки и строки с # пропускаются."""
    normalized = normalize_clip(text)
    runs = []
    for match in RUN_BLOCK.finditer(normalized):
        title, _, server = match.group(1).partition('|')
        title_clean = title.strip().strip('`')
        server_clean = server.strip().strip('`')
        commands = _split_run_block_commands(match.group(2), title_clean)
        if (
            (title_clean.casefold() == 'название' and [c.casefold() for c in commands] == ['команда'])
            or server_clean.casefold() in ('имя', 'имя_сервера')
            or _rule_is_example(normalized, match)
        ):
            continue
        if not commands:
            raise ValueError(f'В блоке RUN «{title_clean}» нет команд.')
        runs.append((title_clean, server_clean, commands))
    return runs


def classify_simple(part):
    try:
        words = shlex.split(part)
    except ValueError:
        return False, 'не удалось разобрать кавычки'
    if not words:
        return False, 'пустая команда'
    name, args = words[0].rsplit('/', 1)[-1], words[1:]
    sub = args[0] if args else ''
    if name == 'sed':
        return (True, '') if args and args[0] == '-n' else (False, 'sed разрешён только с флагом -n')
    if name in RUN_READ:
        bad = [arg for arg in args if arg in RUN_BAD_FLAGS.get(name, ())]
        if bad:
            return False, f'{name} {bad[0]}: меняет систему или не заканчивается'
        return True, ''
    if name == 'hostname':
        return (False, 'hostname с именем меняет имя сервера') if any(not a.startswith('-') for a in args) else (True, '')
    if name == 'find':
        bad = RUN_FIND_BAD.intersection(args)
        return (False, f'find {sorted(bad)[0]} меняет файлы') if bad else (True, '')
    if name == 'systemctl':
        return (True, '') if sub in RUN_SYSTEMCTL else (False, f'systemctl {sub} меняет службы')
    if name == 'docker':
        if sub == 'compose':
            compose_args = args[1:]
            compose_sub = next((a for a in compose_args if not a.startswith('-')), '')
            if compose_sub == 'logs':
                return (False, 'docker compose logs -f не заканчивается') if any(
                    a in ('-f', '--follow') for a in compose_args) else (True, '')
            return False, f'docker compose {compose_sub} меняет состояние или не в списке читающих'
        if sub not in RUN_DOCKER:
            return False, f'docker {sub} не в списке читающих'
        if sub == 'logs' and any(a in ('-f', '--follow') for a in args):
            return False, 'docker logs -f не заканчивается'
        if sub == 'stats' and '--no-stream' not in args:
            return False, 'docker stats без --no-stream не заканчивается'
        return True, ''
    if name == 'git':
        if sub not in RUN_GIT:
            return False, f'git {sub} не в списке читающих'
        if any(a.startswith('--output') for a in args):
            return False, 'git --output пишет в файл'
        if sub == 'branch' and any(a not in ('-a', '-r', '-v', '-vv') for a in args[1:]):
            return False, 'git branch с аргументами меняет ветки'
        return True, ''
    if name in ('pip', 'pip3'):
        return (True, '') if sub in ('list', 'show', 'freeze') else (False, f'pip {sub} ставит или меняет пакеты')
    if name in ('python', 'python3'):
        if sub == '-m' and len(args) > 1 and args[1] in ('py_compile', 'pytest', 'unittest'):
            return True, ''
        return False, 'python разрешён только как -m py_compile / pytest / unittest'
    return False, f'«{name}» не в списке команд только на чтение'


RUN_TESTISH = re.compile(r'test|check|verif|smoke|qa|audit|lint', re.I)
VENV_PYTHON = re.compile(r'(?:^|/)(?:\.?venv[\w.-]*|env)/bin/python3?$')


def _run_path_outside_project(path, project_path='', allow_tmp=False):
    """Проверяет путь RUN: относительный, внутри корня профиля или в разрешённом /tmp."""
    normalized = str(path).replace('\\', '/')
    parts = [part for part in normalized.split('/') if part and part != '.']
    if '..' in parts:
        return True
    absolute = (
        normalized.startswith(('/', '~'))
        or re.match(r'^[A-Za-z]:/', normalized) is not None
    )
    if not absolute:
        return False
    if allow_tmp and parts[:1] == ['tmp'] and len(parts) > 1 and normalized.startswith('/'):
        return False

    root = str(project_path or '').strip().replace('\\', '/')
    same_anchor = (
        normalized.startswith('/') and root.startswith('/')
    ) or (
        (normalized == '~' or normalized.startswith('~/'))
        and (root == '~' or root.startswith('~/'))
    )
    if same_anchor:
        root_parts = [part for part in root.split('/') if part and part != '.']
        if root_parts and '..' not in root_parts and parts[:len(root_parts)] == root_parts:
            return False
    return True


def _python_code_level(code, full_text=''):
    """Статическая проверка встроенного Python-кода (python3 -c или python3 <<'EOF')."""
    if full_text and _run_reads_secret_path(full_text):
        return 'danger', 'может показать ключи или пароли'
    forbidden = (
        ('open(', 'запись в файл: open('),
        ('write', 'запись в файл: write'),
        ('write_text', 'запись в файл: write_text'),
        ('write_bytes', 'запись в файл: write_bytes'),
        ('remove', 'удаление файла: remove'),
        ('unlink', 'удаление файла: unlink'),
        ('rmdir', 'удаление папки: rmdir'),
        ('rmtree', 'удаление папки: rmtree'),
        ('rename', 'переименование: rename'),
        ('replace', 'замена файла: replace'),
        ('os.system', 'запуск программы: os.system'),
        ('os.popen', 'запуск программы: os.popen'),
        ('subprocess', 'запуск программы: subprocess'),
        ('shutil', 'операции с файлами: shutil'),
        ('socket', 'сетевой доступ: socket'),
        ('requests', 'сетевой доступ: requests'),
        ('urllib', 'сетевой доступ: urllib'),
        ('exec', 'динамическое выполнение: exec'),
        ('eval', 'динамическое выполнение: eval'),
        ('compile', 'динамическое выполнение: compile'),
        ('__import__', 'динамический импорт: __import__'),
        ('input', 'ввод данных: input'),
        ('pickle', 'десериализация: pickle'),
        ('ctypes', 'доступ к низкоуровневым операциям: ctypes'),
    )
    for marker, reason in forbidden:
        if marker == 'open(':
            if re.search(r'\bopen\s*\([^)]*,\s*["\'](?:[^"\']*[wax+])', code):
                return 'danger', f'в коде есть {reason}'
        elif re.search(r'\b' + re.escape(marker) + r'\b', code):
            return 'danger', f'в коде есть {reason}'
    return 'read', ''


def _classify_heredoc(text, project_path=''):
    """Классифицирует многострочный heredoc (<<EOF) до разбора однострочных цепочек."""
    first_line, rest = text.split('\n', 1)
    outside = _outside_run_quotes(first_line)
    pos = outside.find('<<')
    if pos == -1 or outside.startswith('<<<', pos):
        return None
    head_part = first_line[:pos].strip()
    hd_tail = first_line[pos + 2:].strip()
    hd_match = re.fullmatch(r'(-?)\s*([\'"]?)([A-Za-z_][A-Za-z0-9_]*)\2(?:\s+2>&1)?', hd_tail)
    if not hd_match:
        return 'danger', 'сложный или неподдержанный heredoc'
    quoted_delim = bool(hd_match.group(2))
    delim = hd_match.group(3)
    if '\n' in rest:
        body, end_line = rest.rsplit('\n', 1)
    else:
        body, end_line = '', rest
    if end_line.strip() != delim:
        return 'danger', f'не закрыт heredoc «{delim}»'
    if not quoted_delim and ('$(' in body or '`' in body or '${' in body):
        return 'danger', 'подстановка команд внутри heredoc без кавычек у маркера'
    try:
        head_words = shlex.split(head_part)
    except ValueError:
        return 'danger', 'не удалось разобрать заголовок heredoc'
    if not head_words:
        return 'danger', 'пустой заголовок heredoc'
    executable = head_words[0].rsplit('/', 1)[-1]
    if (executable in ('python', 'python3') or VENV_PYTHON.search(head_words[0])) \
            and all(arg in ('-', '-u', '-B') for arg in head_words[1:]):
        if RUN_SECRET_PATH.search(body):
            return 'danger', 'может показать ключи или пароли'
        return _python_code_level(body)
    if executable == 'cat' and len(head_words) == 3 and head_words[1] in ('>', '>>'):
        destination = head_words[2]
        if RUN_SECRET_PATH.search(destination):
            return 'danger', 'путь перенаправления может затронуть секретный файл'
        if not _run_path_outside_project(destination, project_path, allow_tmp=True):
            return 'yellow', f'запишет текст в {destination} (heredoc)'
        return 'danger', 'путь записи находится вне папки проекта и разрешённой временной папки /tmp'
    if RUN_SECRET_PATH.search(first_line) or RUN_SECRET_PATH.search(body):
        return 'danger', 'может показать ключи или пароли'
    return 'danger', 'heredoc может выполнить произвольные команды или изменить файлы'


def command_level(command, project_path=''):
    """Возвращает read, yellow или danger и объяснение классификации."""
    text = command.strip()
    background = re.fullmatch(
        r'nohup\s+(?:\S*/)?python3?\s+.+?\.py\b.*\s>\s*(\S+)\s+2>&1\s+<\s*/dev/null\s*&\s*echo\s+\$!',
        text)
    if background:
        return 'yellow', f'запустит процесс в фоне и запишет лог в {background.group(1)}'
    if '\n' in text:
        heredoc = _classify_heredoc(text, project_path)
        if heredoc is not None:
            return heredoc
    chain_parts, chain_operators, chain_error = _split_run_command(text)
    if chain_error:
        return 'danger', chain_error
    if not chain_operators:
        outside_text = _strip_safe_run_redirects(_outside_run_quotes(text))
        redir_matches = list(re.finditer(r'(?<![<>])(>>?)(?![<>])', outside_text))
        if len(redir_matches) == 1:
            redir = redir_matches[0]
            operator = redir.group(1)
            writer_text = text[:redir.start()].strip()
            tail_clean = _strip_safe_run_redirects(text[redir.end():]).strip()
            try:
                tail_words = shlex.split(tail_clean)
            except ValueError:
                tail_words = []
            if writer_text and len(tail_words) == 1:
                destination = tail_words[0]
                if RUN_SECRET_PATH.search(destination):
                    return 'danger', 'путь перенаправления может затронуть секретный файл'
                if _run_path_outside_project(destination, project_path, allow_tmp=True):
                    return 'danger', (
                        'путь записи находится вне папки проекта и разрешённой временной папки /tmp'
                    )
                writer_level, writer_why = command_level(writer_text, project_path)
                if writer_level == 'danger':
                    return 'danger', writer_why
                if operator == '>>':
                    return 'yellow', f'допишет вывод в конец файла {destination}'
                return 'yellow', (
                    f'запишет вывод в {destination}; если файл уже существует, '
                    'его содержимое будет заменено'
                )
    if chain_operators:
        chain_ok, chain_reason = classify_command(text, project_path)
        return ('read', '') if chain_ok else ('danger', chain_reason or 'цепочка содержит изменяющие команды')
    try:
        words = shlex.split(text)
    except ValueError:
        words = []
    if words:
        executable = words[0].rsplit('/', 1)[-1]
        if executable == 'pytest':
            return 'yellow', 'запустит тесты'
        if executable in ('python', 'python3') and len(words) > 2 and words[1] == '-m' \
                and words[2] in ('pytest', 'unittest'):
            return 'yellow', f'запустит тесты через {words[2]}'
    if words and (words[0].rsplit('/', 1)[-1] in ('python', 'python3') or VENV_PYTHON.search(words[0])) \
            and len(words) >= 3 and words[1] == '-c':
        return _python_code_level(words[2], text)
    if words:
        name = words[0].rsplit('/', 1)[-1]
        args = words[1:]
        sub = args[0] if args else ''
        def outside_project(path):
            return _run_path_outside_project(
                path,
                project_path,
                allow_tmp=name in ('cp', 'mv', 'sed', 'mkdir', 'touch')
            )
        if name == 'git' and sub in ('pull', 'add', 'commit'):
            if sub == 'add':
                add_args = args[1:]
                if any(arg in ('--pathspec-from-file',) or arg.startswith('--pathspec-from-file=')
                       for arg in add_args):
                    return 'danger', 'область git add задана через файл и не проверена на выход за папку проекта'
                add_paths = [arg for arg in add_args if not arg.startswith('-')]
                if any(outside_project(path) for path in add_paths):
                    return 'danger', 'git add указывает путь вне папки проекта или его принадлежность проекту не подтверждена'
            return 'yellow', f'изменит рабочую копию Git: git {sub}'
        if name == 'git' and sub == 'switch':
            if any(arg in ('-C', '--force-create', '--discard-changes', '-f')
                   or (arg.startswith('-') and not arg.startswith('--') and any(flag in arg[1:] for flag in 'Cf'))
                   for arg in args[1:]):
                return 'danger', 'git switch с принудительным созданием или сбросом может затронуть незакоммиченные изменения'
            if len(args) >= 3 and args[1] in ('-c', '--create'):
                return 'yellow', f'создаст ветку Git {args[2]} и переключится на неё'
            target = next((arg for arg in args[1:] if not arg.startswith('-')), '')
            if target:
                return 'yellow', f'переключит ветку Git на {target}'
        if name in ('npm', 'npm.cmd') and sub in ('install', 'ci', 'test', 'run'):
            if sub in ('install', 'ci'):
                npm_args = args[1:]
                if any(arg in ('-g', '--global') for arg in npm_args):
                    return 'danger', 'глобальная установка npm изменит среду вне папки проекта'
                prefix = next((arg.split('=', 1)[1] for arg in npm_args if arg.startswith('--prefix=')), '')
                if '--prefix' in npm_args:
                    index = npm_args.index('--prefix')
                    prefix = npm_args[index + 1] if index + 1 < len(npm_args) else ''
                if prefix and outside_project(prefix):
                    return 'danger', 'npm --prefix указывает путь вне папки проекта'
                if '--prefix' in npm_args and not prefix:
                    return 'danger', 'для npm --prefix не указан путь; место изменения не подтверждено'
                return 'yellow', 'установит зависимости проекта через npm'
            if sub == 'test':
                return 'yellow', 'запустит npm test'
            script = args[1] if len(args) > 1 else ''
            if script:
                return 'yellow', f'запустит npm-скрипт {script}'
        if name in ('python', 'python3') and len(args) > 1 and args[0] == '-m' and args[1] == 'compileall':
            targets = [arg for arg in args[2:] if not arg.startswith('-')]
            if any(outside_project(path) for path in targets):
                return 'danger', 'compileall указывает папку вне проекта или её принадлежность проекту не подтверждена'
            return 'yellow', 'скомпилирует Python-файлы и создаст файлы кэша'
        if name in ('cp', 'mv') and len(args) >= 2:
            paths = [arg.split('=', 1)[1] if arg.startswith('--target-directory=') else arg
                     for arg in args if not arg.startswith('-') or arg.startswith('--target-directory=')]
            if any(outside_project(path) for path in paths):
                return 'danger', 'указан путь вне папки проекта или не удалось подтвердить, что он внутри проекта'
            risky_flags = ('--recursive', '--force', '--remove-destination')
            short_risky = any(
                arg.startswith('-') and not arg.startswith('--')
                and any(flag in arg[1:] for flag in 'rRf')
                for arg in args)
            if short_risky or any(arg in risky_flags for arg in args):
                return 'danger', f'{name} с рекурсивным или принудительным флагом может широко изменить файлы'
            return 'yellow', 'скопирует файлы' if name == 'cp' else 'переместит или переименует файлы'
        if name == 'sed' and any(arg == '-i' or arg.startswith('-i') for arg in args):
            paths = [arg for arg in args if not arg.startswith('-') and '/' in arg]
            if any(outside_project(path) for path in paths):
                return 'danger', 'указан путь вне папки проекта или не удалось подтвердить, что он внутри проекта'
            return 'yellow', 'изменит файл на месте через sed'
        if name == 'systemctl' and sub == 'restart' and len(args) >= 2:
            return 'yellow', f'перезапустит службу {args[1]}'
        if name == 'docker' and len(args) >= 2 and args[0] == 'compose' and args[1] == 'restart':
            target = ' '.join(args[2:]) or 'сервисы проекта'
            return 'yellow', f'перезапустит {target} через docker compose'
    ok, why = classify_command(text, project_path)
    if ok:
        return 'read', ''
    parts, operators, parse_error = _split_run_command(text)
    if parse_error or operators or _run_reads_secret_path(text):
        return 'danger', why or parse_error
    cleaned = _strip_safe_run_redirects(text).strip()
    if re.search(r'(?<![<])(?:>>?|<<?)', cleaned):
        return 'danger', why
    try:
        words = shlex.split(cleaned)
    except ValueError:
        return 'danger', why
    if not words:
        return 'danger', why
    name = words[0].rsplit('/', 1)[-1]
    if name in ('rm', 'rmdir'):
        paths = [arg for arg in words[1:] if not arg.startswith('-')]
        recursive = (name == 'rmdir' or any(
            arg == '--recursive'
            or (arg.startswith('-') and not arg.startswith('--') and 'r' in arg[1:].lower())
            for arg in words[1:]
        ))
        if len(paths) == 1:
            kind = 'папку' if recursive else 'файл'
            return 'danger', f'Удалит {kind} {paths[0]}. Вернуть нельзя.'
        if paths:
            return 'danger', f'Удалит указанные файлы или папки: {", ".join(paths)}. Вернуть нельзя.'
        return 'danger', f'{name} удаляет файлы или папки; цель не указана.'
    if name in ('mkdir', 'touch'):
        paths = [arg for arg in words[1:] if not arg.startswith('-')]
        if any(outside_project(path) for path in paths):
            return 'danger', 'указан путь вне папки проекта или не удалось подтвердить, что он внутри проекта'
        target = ', '.join(paths) if paths else '(путь не указан)'
        if name == 'touch':
            return 'yellow', (
                f'создаст пустой файл, если его нет, или обновит время файла: {target}'
            )
        return 'yellow', f'создаст папку или папки: {target}'
    if name in ('pip', 'pip3') and len(words) > 1 and words[1] == 'install':
        pip_args = words[2:]
        if '--user' in pip_args:
            return 'danger', 'pip --user устанавливает пакет в общую пользовательскую среду вне проекта'
        for option in ('--target', '-t', '--prefix'):
            if option in pip_args:
                index = pip_args.index(option)
                destination = pip_args[index + 1] if index + 1 < len(pip_args) else ''
                if not destination or outside_project(destination):
                    return 'danger', f'pip {option} указывает путь вне проекта или не позволяет подтвердить границы'
        if any(arg.startswith(('--target=', '--prefix=')) and outside_project(arg.split('=', 1)[1])
               for arg in pip_args):
            return 'danger', 'pip --target/--prefix указывает путь вне папки проекта'
        return 'yellow', 'установит или обновит пакет'
    if name == 'docker' and len(words) > 1 and words[1] == 'restart':
        return 'yellow', f'перезапустит контейнер {words[2] if len(words) > 2 else ""}'.strip()
    if name in ('python', 'python3') or VENV_PYTHON.search(words[0]):
        if len(words) > 1 and words[1].endswith('.py'):
            script = words[1]
            if script.startswith(('/', '~')) or '..' in script.split('/'):
                return 'danger', 'скрипт вне папки проекта'
            if RUN_TESTISH.search(script):
                return 'yellow', f'запустит скрипт проверки {script}'
        if len(words) > 2 and words[1] == '-m' and words[2] in ('pytest', 'unittest'):
            return 'yellow', f'запустит тесты через {words[2]}'
    return 'danger', why or 'команда не входит в разрешённые правила'


def _split_run_command(command):
    """Разбирает кавычки и shell-разделители без выполнения команды."""
    parts, operators, current = [], [], []
    quote = None
    escaped = False
    index = 0
    while index < len(command):
        char = command[index]
        if escaped:
            current.append(char)
            escaped = False
            index += 1
            continue
        if char == '\\' and quote != "'":
            current.append(char)
            escaped = True
            index += 1
            continue
        if quote == "'":
            current.append(char)
            if char == "'":
                quote = None
            index += 1
            continue
        if quote == '"':
            if command.startswith('$(', index) or char == '`':
                return [], [], 'командная подстановка внутри двойных кавычек'
            current.append(char)
            if char == '"':
                quote = None
            index += 1
            continue
        if char in ("'", '"'):
            quote = char
            current.append(char)
            index += 1
            continue
        if command.startswith('$(', index) or command.startswith('${', index) or char == '`':
            return [], [], 'командная подстановка'
        if command.startswith('2>&1', index):
            current.extend('2>&1')
            index += 4
            continue
        if char in (';', '|', '&'):
            if char == '&' and command.startswith('&&', index):
                operator, width = '&&', 2
            elif char == '|' and command.startswith('||', index):
                operator, width = '||', 2
            elif char in (';', '|'):
                operator, width = char, 1
            else:
                return [], [], 'одиночный & запускает процесс в фоне'
            parts.append(''.join(current).strip())
            current = []
            operators.append(operator)
            index += width
            continue
        current.append(char)
        index += 1
    if quote:
        return [], [], 'непарная кавычка'
    parts.append(''.join(current).strip())
    if any(not part for part in parts):
        return [], [], 'пустая команда в цепочке'
    return parts, operators, ''


def _outside_run_quotes(command):
    """Заменяет содержимое кавычек пробелами для проверки shell-операторов."""
    result = list(command)
    quote = None
    escaped = False
    for index, char in enumerate(command):
        if escaped:
            result[index] = ' '
            escaped = False
            continue
        if quote == "'":
            result[index] = ' '
            if char == "'":
                quote = None
            continue
        if quote == '"':
            result[index] = ' '
            if char == '"':
                quote = None
            elif char == '\\':
                escaped = True
            continue
        if char in ("'", '"'):
            quote = char
            result[index] = ' '
    return ''.join(result)


def _strip_safe_run_redirects(command):
    """Убирает только явно безопасные перенаправления; остальные оставляет для отказа."""
    text = re.sub(r'(?<!\S)2\s*>&\s*1(?!\S)', ' ', command)
    text = re.sub(r'(?<!\S)(?:0\s*)?<\s*/dev/null(?!\S)', ' ', text)
    text = re.sub(r'(?<!\S)(?:1\s*)?>\s*/dev/null(?!\S)', ' ', text)
    text = re.sub(r'(?<!\S)2\s*>\s*/dev/null(?!\S)', ' ', text)
    return text


def _run_reads_secret_path(text):
    """True, если секретный путь упомянут не в безопасной команде просмотра списка."""
    parts, _, error = _split_run_command(text)
    if error:
        return False
    for part in parts:
        if not RUN_SECRET_PATH.search(part):
            continue
        try:
            words = shlex.split(part)
        except ValueError:
            return True
        if not words:
            continue
        # ls показывает имя и метаданные файла, но не его содержимое.
        # Остальные команды с упоминанием секретного пути требуют опасного уровня.
        if words[0].rsplit('/', 1)[-1] != 'ls':
            return True
    return False


def classify_command(command, project_path=''):
    """(True, '') для команды только на чтение, иначе (False, причина)."""
    text = command.strip()
    if not text:
        return False, 'пустая команда'
    parts, operators, why = _split_run_command(text)
    if why:
        return False, why
    if _run_reads_secret_path(text):
        return False, 'может показать ключи или пароли'
    redirect_scan = _strip_safe_run_redirects(_outside_run_quotes(text))
    if re.search(r'(?<![<])(?:>>?|<<?)', redirect_scan):
        return False, 'перенаправление может записать файл или прочитать небезопасный источник'
    for part in parts:
        cd = CD_ONLY.fullmatch(part)
        if cd:
            if project_path and _run_path_outside_project(cd.group(1), project_path):
                return False, f'переход в каталог вне папки проекта: {cd.group(1)}'
            continue
        ok, why = classify_simple(part)
        if not ok:
            return False, why
    return True, ''


SERVERS_FILE = 'servers.json'
HOST_OK = re.compile(r'(?:[A-Za-z0-9_][A-Za-z0-9._-]*@)?[A-Za-z0-9_][A-Za-z0-9._-]*')
SECRET_MARK = '[скрыто: похоже на секрет]'


RESTART_ACTIONS = {'docker': 'docker', 'systemctl': 'systemctl', 'команда': 'команда', 'command': 'команда',
                   'заметка': 'заметка', 'note': 'заметка'}


def parse_restart_rules(text):
    """Строки «шаблон -> действие -> цель» в список правил. Пустые строки и строки с # пропускаются."""
    rules = []
    for number, line in enumerate(text.split('\n'), 1):
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        parts = [part.strip() for part in line.split('->', 2)]
        if len(parts) != 3 or not all(parts):
            raise ValueError(f'строка {number}: нужно «шаблон -> действие -> цель», например: bot/ -> docker -> имя_контейнера')
        action = RESTART_ACTIONS.get(parts[1].lower())
        if not action:
            raise ValueError(f'строка {number}: действие «{parts[1]}» неизвестно. Доступно: docker, systemctl, команда, заметка')
        if action in ('docker', 'systemctl') and not re.fullmatch(r'[\w.@:-]+', parts[2]):
            raise ValueError(f'строка {number}: имя «{parts[2]}» для {action} должно быть одним словом без пробелов')
        rules.append(dict(match=parts[0], action=action, target=parts[2]))
    return rules


def format_restart_rules(rules):
    return '\n'.join(f'{rule["match"]} -> {rule["action"]} -> {rule["target"]}' for rule in rules)


def check_profile(profile):
    """Проверенный профиль сервера или ValueError. Паролей и самих ключей тут нет: только путь к готовому ключу."""
    name = str(profile.get('name', '')).strip()
    host = str(profile.get('host', '')).strip()
    port = str(profile.get('port', '') or '22').strip()
    path = str(profile.get('path', '')).strip()
    key = str(profile.get('key', '')).strip()
    local_project = str(profile.get('local_project', '') or '').strip()
    if not name or '|' in name or '\n' in name:
        raise ValueError('у сервера нужно имя (без знака | и переносов)')
    if not HOST_OK.fullmatch(host):
        raise ValueError(f'сервер «{name}»: адрес должен быть вида user@host (без пробелов)')
    if not port.isdigit() or not 0 < int(port) < 65536:
        raise ValueError(f'сервер «{name}»: порт должен быть числом от 1 до 65535')
    if '\n' in path or '\n' in key or '\n' in local_project or key.startswith('-'):
        raise ValueError(f'сервер «{name}»: пути проекта и путь к ключу должны быть одной строкой')
    timeout = str(profile.get('timeout', '') or '60').strip()
    total = str(profile.get('total', '') or '300').strip()
    if not timeout.isdigit() or not 5 <= int(timeout) <= 3600:
        raise ValueError(f'сервер «{name}»: таймаут одной команды от 5 до 3600 секунд')
    if not total.isdigit() or not 10 <= int(total) <= 7200 or int(total) < int(timeout):
        raise ValueError(f'сервер «{name}»: таймаут всего блока от 10 до 7200 секунд и не меньше таймаута команды')
    result = dict(name=name, host=host, port=port, path=path, key=key, timeout=timeout, total=total)
    if local_project:
        result['local_project'] = local_project
    if profile.get('prod'):
        result['prod'] = True
    exclude = [str(item).strip() for item in (profile.get('exclude') or []) if str(item).strip()]
    if exclude:
        result['exclude'] = exclude
    if profile.get('restart'):
        try:
            result['restart'] = parse_restart_rules(format_restart_rules(profile['restart']))
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(f'сервер «{name}»: правила перезапуска: {error}')
    for field in ('run_allowed', 'run_forbidden', 'run_remembered'):
        values = profile.get(field, [])
        if isinstance(values, str):
            values = values.splitlines()
        if not isinstance(values, list):
            raise ValueError(f'сервер «{name}»: поле {field} должно быть списком строк')
        cleaned = list(dict.fromkeys(str(item).strip() for item in values if str(item).strip()))
        if field in profile:
            result[field] = cleaned
    return result


def load_servers(folder):
    """{имя: профиль} из servers.json в папке установки. Нет файла = пустой словарь."""
    try:
        data = json.loads((Path(folder) / SERVERS_FILE).read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise ValueError(f'{SERVERS_FILE} не читается: {error}')
    items = data.get('servers') if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ValueError(f'{SERVERS_FILE}: ожидается {{"servers": [ ... ]}}')
    servers = {}
    for item in items:
        profile = check_profile(item if isinstance(item, dict) else {})
        if profile['name'].lower() in {name.lower() for name in servers}:
            raise ValueError(f'два сервера с именем «{profile["name"]}»')
        servers[profile['name']] = profile
    return servers


def save_servers(folder, servers):
    profiles = [check_profile(profile) for profile in servers.values()]
    atomic(Path(folder) / SERVERS_FILE, json.dumps({'servers': profiles}, ensure_ascii=False, indent=2).encode('utf-8'))


def pick_server(servers, name):
    if not servers:
        raise ValueError('Сервер не настроен: вкладка «Настройки», блок «Сервер VPS», кнопка «Настроить сервер…».')
    for key, profile in servers.items():
        if key.lower() == name.strip().lower():
            return profile
    if len(servers) == 1 and not name.strip():
        return next(iter(servers.values()))
    raise ValueError((f'Сервер «{name.strip()}» не найден. ' if name.strip() else 'В блоке RUN не указано имя сервера. ')
                     + f'Доступные имена: {", ".join(servers)}. Имя ставится после | в первой строке: === RUN: название | ИМЯ ===')


def server_matches_project(profile, project_path):
    """Проверяет, относится ли профиль сервера к открытой папке проекта на ПК."""
    if not project_path:
        return False
    bound = str(profile.get('local_project', '') or '').strip()
    if bound:
        try:
            return Path(bound).resolve() == Path(project_path).resolve()
        except OSError:
            return os.path.normcase(os.path.abspath(bound)) == os.path.normcase(os.path.abspath(str(project_path)))
    remote_path = str(profile.get('path', '') or '').strip().replace('\\', '/').rstrip('/')
    if not remote_path:
        return False
    local_name = str(project_path).replace('\\', '/').rstrip('/').rsplit('/', 1)[-1].casefold()
    remote_name = remote_path.rsplit('/', 1)[-1].casefold()
    return bool(local_name and remote_name and local_name == remote_name)


def project_servers(servers, project_path):
    """Профили серверов, подходящие открытой папке проекта на ПК."""
    return {name: profile for name, profile in servers.items() if server_matches_project(profile, project_path)}


def run_cross_profile_conflicts(profile, commands, servers):
    """Возвращает {индекс_команды: [причины]}, если команда ссылается на путь или сервис другого профиля."""
    if not servers:
        return {}
    own_name = str(profile.get('name', '')).strip().casefold()
    own_path = str(profile.get('path', '') or '').strip().replace('\\', '/').rstrip('/')
    own_targets = {
        str(rule.get('target', '')).strip()
        for rule in (profile.get('restart') or [])
        if rule.get('action') in ('docker', 'systemctl') and str(rule.get('target', '')).strip()
    }
    foreign_paths, foreign_targets = [], []
    for other in servers.values():
        if str(other.get('name', '')).strip().casefold() == own_name:
            continue
        other_name = other.get('name', '')
        other_path = str(other.get('path', '') or '').strip().replace('\\', '/').rstrip('/')
        if other_path and other_path != own_path and not own_path.startswith(other_path + '/'):
            foreign_paths.append((other_name, other_path))
        for rule in (other.get('restart') or []):
            if rule.get('action') in ('docker', 'systemctl'):
                target_name = str(rule.get('target', '')).strip()
                if target_name and target_name not in own_targets:
                    foreign_targets.append((other_name, target_name))
    conflicts = {}
    for index, command in enumerate(commands):
        text = str(command).replace('\\', '/')
        reasons = []
        for other_name, other_path in foreign_paths:
            if re.search(r'(?<![A-Za-z0-9_/-])' + re.escape(other_path) + r'(?=$|[\s/"\';&|)])', text):
                reasons.append(f'путь чужого профиля «{other_name}»: {other_path}')
        for other_name, target_name in foreign_targets:
            if re.search(r'(?<![A-Za-z0-9_.-])' + re.escape(target_name) + r'(?![A-Za-z0-9_.-])', text):
                reasons.append(f'сервис чужого профиля «{other_name}»: {target_name}')
        if reasons:
            conflicts[index] = list(dict.fromkeys(reasons))
    return conflicts


def remote_command(profile, command):
    path = profile['path']
    if not path:
        return command
    if path == '~' or path.startswith('~/'):
        target = path[:2] + shlex.quote(path[2:]) if len(path) > 2 else '~'
    else:
        target = shlex.quote(path)
    return f'cd {target} && {command}'


def ssh_args(profile, command):
    args = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', '-p', profile['port']]
    if profile['key']:
        args += ['-i', profile['key'], '-o', 'IdentitiesOnly=yes']
    return args + [profile['host'], remote_command(profile, command)]


def as_text(value):
    return value.decode('utf-8', 'replace') if isinstance(value, bytes) else (value or '')


def run_remote(profile, command, timeout=60, runner=subprocess.run, data=None):
    """Одна команда по ssh. Не виснет: BatchMode, stdin закрыт, таймаут. Ничего не бросает наружу."""
    started = monotonic()
    result = dict(command=command, code=None, out='', err='', seconds=0.0, note='')
    options = dict(stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    if data is not None:
        options.pop('stdin')
        options['input'] = data
    if os.name == 'nt':
        options['creationflags'] = 0x08000000
    try:
        done = runner(ssh_args(profile, command), **options)
        result.update(code=done.returncode, out=as_text(done.stdout), err=as_text(done.stderr))
    except subprocess.TimeoutExpired as error:
        result.update(out=as_text(error.stdout), err=as_text(error.stderr), note=f'остановлено по таймауту ({int(timeout)} с); лимит меняется в «Настроить сервер…»')
    except FileNotFoundError:
        result['note'] = 'ssh не найден: в Windows включите компонент «Клиент OpenSSH»'
    except OSError as error:
        result['note'] = f'ssh не запустился: {error}'
    if result['code'] == 255:
        result['note'] = 'нет связи или ключ не принят'
        if 'host key verification failed' in result['err'].lower():
            result['note'] += '; один раз подключитесь вручную в PowerShell (ssh user@host) и подтвердите ключ сервера'
    result['seconds'] = round(monotonic() - started, 1)
    return result


def execute_run(profile, commands, total=None, allow_danger=False, runner=subprocess.run, allow_yellow=False, servers=None):
    """Команды по порядку; изменяющие требуют отдельного разрешения, опасные — явного подтверждения."""
    results, started, dead, current = [], monotonic(), False, profile
    total = total or int(profile.get('total', 300))
    limit = int(profile.get('timeout', 60))
    root_path = profile.get('path', '')
    conflicts = run_cross_profile_conflicts(profile, commands, servers)
    for index, command in enumerate(commands):
        cd = CD_ONLY.fullmatch(command.strip())
        if cd and not dead:
            cd_target, base = cd.group(1), current['path']
            outside = bool(root_path and _run_path_outside_project(cd_target, root_path))
            if (outside or index in conflicts) and not allow_danger:
                why = '; '.join(conflicts[index]) if index in conflicts else f'переход в каталог вне папки проекта: {cd_target}'
                results.append(dict(command=command, code=None, out='', err='', seconds=0.0,
                                    note=f'не запущено: {why}. Команда не получила требуемого подтверждения.'))
                continue
            current = dict(current, path=cd_target if cd_target.startswith(('/', '~')) or not base else base.rstrip('/') + '/' + cd_target)
            results.append(dict(command=command, code=0, out='', err='', seconds=0.0, note=f'следующие команды идут в {current["path"]}'))
            continue
        level, why = command_level(command, root_path or current.get('path', ''))
        if index in conflicts:
            level = 'danger'
            why = '; '.join(conflicts[index])
        left = total - (monotonic() - started)
        permitted = (level == 'read' or level == 'yellow' and allow_yellow or level == 'danger' and allow_danger)
        skip = ('не запущено: нет связи с сервером' if dead else '' if permitted else f'не запущено: {why}. Команда не получила требуемого подтверждения.')
        if not skip and left < 1:
            skip = 'не запущено: общий лимит времени'
        if skip:
            results.append(dict(command=command, code=None, out='', err='', seconds=0.0, note=skip))
            continue
        item = run_remote(current, command, min(limit, left), runner)
        results.append(item)
        dead = item['code'] == 255
    return results


VPS_STATE = 'vps_sync.json'
VPS_BACKUP = 'backup'
VPS_MAX_FILE = 2 * 1024 * 1024
VPS_NO_FOLDERS = {'__pycache__', 'backup', 'backups', 'logs', 'log', 'tmp', '.git', '.venv', 'venv', 'node_modules', META.lower()}
VPS_QUIET = ('.md', '.txt')
def vps_convert(rel, raw):
    """Что реально уходит на сервер: .sh с переводами строк LF (CRLF ломает запуск), остальное как есть."""
    return raw.replace(b'\r\n', b'\n') if rel.lower().endswith('.sh') else raw


def vps_excluded(rel, extra=()):
    """Файлы, которые на VPS не отправляются никогда: секреты, кэш, копии, логи; плюс шаблоны профиля (extra)."""
    parts = rel.split('/')
    low, name = rel.lower(), parts[-1].lower()
    if any(ord(char) < 32 for char in rel):
        return True
    if any(part.lower() in VPS_NO_FOLDERS for part in parts[:-1]):
        return True
    if name == '.env' or name.startswith('.env.') or name.endswith('.env'):
        return True
    if (name.endswith(('.pyc', '.pyo', '.log', '.bak', '.orig', '.swp', '.tmp', '~')) or '.log.' in name
            or 'backup' in name or re.search(r'\.bak\d+$', name)):
        return True
    for pattern in extra:
        pattern = str(pattern).strip().lower().replace('\\', '/')
        if not pattern:
            continue
        if pattern.endswith('/'):
            if '/' + pattern in '/' + low:
                return True
        elif fnmatch.fnmatch(low, pattern) or fnmatch.fnmatch(name, pattern):
            return True
    return False


def vps_relevant(rel):
    """Файл может понадобиться на сервере: не исключён и не документ."""
    return not vps_excluded(rel) and not rel.lower().endswith(VPS_QUIET) and not rel.lower().startswith('docs/')


def vps_scan(root, profile=None):
    """({файл: байты к отправке}, [файлы, пропущенные по исключениям])."""
    extra = (profile or {}).get('exclude', [])
    found, skipped = {}, []
    for file in snapshot_sources(root):
        rel = file.relative_to(root).as_posix()
        if vps_excluded(rel, extra):
            skipped.append(rel)
            continue
        try:
            if file.stat().st_size <= VPS_MAX_FILE:
                found[rel] = vps_convert(rel, file.read_bytes())
        except OSError:
            continue
    return found, sorted(skipped)


def vps_candidates(root, profile=None):
    return vps_scan(root, profile)[0]


def vps_when(stamp):
    return strftime('%Y-%m-%d %H:%M', gmtime(stamp)) + ' UTC' if stamp is not None else '—'


def vps_newer(local, remote):
    """На сервере файл новее, чем на ПК (с запасом в 2 секунды)."""
    return local is not None and remote is not None and remote > local + 2


def vps_state(root):
    try:
        data = read_json(metadata(root) / VPS_STATE)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _vps_local_sha(root, rel):
    try:
        base = Path(root).resolve()
        path = target(base, Path(*checked_parts(rel)))
        if not path.is_file():
            return None
        return digest(vps_convert(rel, path.read_bytes()))
    except (OSError, ValueError):
        return None


def vps_dismiss(root, rels):
    """Скрывает выбранные файлы из списка отправки на VPS, пока их содержимое на ПК снова не изменится."""
    wanted = [rel for rel in rels if rel]
    if not wanted:
        return 0
    state = vps_state(root)
    dismissed = dict(state.get('dismissed')) if isinstance(state.get('dismissed'), dict) else {}
    hidden = 0
    for rel in wanted:
        sha = _vps_local_sha(root, rel)
        if sha is not None:
            dismissed[rel] = sha
            hidden += 1
        else:
            dismissed.pop(rel, None)
    wanted_set = set(wanted)
    state['touched'] = [rel for rel in state.get('touched', []) if rel not in wanted_set]
    state['unsent'] = [rel for rel in state.get('unsent', []) if rel not in wanted_set]
    if dismissed:
        state['dismissed'] = dismissed
    else:
        state.pop('dismissed', None)
    put_json(metadata(root) / VPS_STATE, state)
    return hidden


def vps_touch(root, rels):
    """Файлы, которые изменил помощник: если на VPS их ещё нет, они считаются новыми и предлагаются к отправке."""
    wanted = [rel for rel in rels if not vps_excluded(rel) and not rel.lower().endswith(VPS_QUIET) and not rel.lower().startswith('docs/')]
    if not wanted:
        return
    state = vps_state(root)
    dismissed = dict(state.get('dismissed')) if isinstance(state.get('dismissed'), dict) else {}
    for rel in wanted:
        dismissed.pop(rel, None)
    if dismissed:
        state['dismissed'] = dismissed
    else:
        state.pop('dismissed', None)
    state['touched'] = ([rel for rel in state.get('touched', []) if rel not in wanted] + wanted)[-200:]
    put_json(metadata(root) / VPS_STATE, state)


def vps_pending(root):
    state = vps_state(root)
    dismissed = state.get('dismissed') if isinstance(state.get('dismissed'), dict) else {}
    count = 0
    for rel in set(state.get('touched', [])) | set(state.get('unsent', [])):
        if not vps_relevant(rel):
            continue
        sha = _vps_local_sha(root, rel)
        if sha is None:
            continue
        if dismissed.get(rel) == sha:
            continue
        count += 1
    return count


def vps_label(root):
    """(текст, уровень) для строки вверху окна: что с VPS."""
    pending = vps_pending(root)
    if pending:
        return f'VPS: не отправлено {pending}', 'warn'
    if vps_state(root).get('last'):
        return 'VPS: обновлено', 'ok'
    return '', ''


def vps_last(root):
    last = vps_state(root).get('last')
    return last if isinstance(last, dict) else {}


def vps_check(profile):
    if not profile['path']:
        raise ValueError('у сервера не указана папка проекта: кнопка «Настроить сервер…»')


def vps_timeout(profile):
    return max(60, int(profile.get('timeout', 60)))


def vps_remote_hashes(profile, rels, runner=subprocess.run):
    """{файл: sha256} для файлов, которые есть на VPS. Только чтение."""
    vps_check(profile)
    if not rels:
        return {}
    data = b'\0'.join(('./' + rel).encode('utf-8') for rel in rels) + b'\0'
    item = run_remote(profile, 'xargs -0 -r sha256sum --', vps_timeout(profile), runner, data)
    if item['note'] or item['code'] not in (0, 123):
        raise ValueError(item['note'] or item['err'].strip().split('\n')[-1] or f'код {item["code"]}')
    found = {}
    for line in item['out'].split('\n'):
        match = re.fullmatch(r'([0-9a-f]{64}) [ *](?:\./)?(.+)', line.rstrip('\r'))
        if match:
            found[match.group(2)] = match.group(1)
    return found


def vps_compare(root, profile, runner=subprocess.run):
    """([(файл, 'изменён' | 'новый')], сколько файлов сравнено). Только чтение: на VPS ничего не меняется."""
    local, skipped = vps_scan(root, profile)
    remote = vps_remote_hashes(profile, list(local), runner)
    state = vps_state(root)
    touched = set(state.get('touched', []))
    dismissed = dict(state.get('dismissed')) if isinstance(state.get('dismissed'), dict) else {}
    changed = []
    for rel in sorted(local):
        local_sha = digest(local[rel])
        if rel in remote and remote[rel] == local_sha:
            touched.discard(rel)
            dismissed.pop(rel, None)
            continue
        if rel in dismissed:
            if dismissed[rel] == local_sha:
                touched.discard(rel)
                continue
            dismissed.pop(rel, None)
        if rel in remote:
            changed.append((rel, 'изменён'))
        elif rel in touched:
            changed.append((rel, 'новый'))
    state['touched'] = [rel for rel in state.get('touched', []) if rel in touched and rel in local]
    state['unsent'] = [rel for rel, kind in changed if kind == 'изменён']
    if dismissed:
        state['dismissed'] = dismissed
    else:
        state.pop('dismissed', None)
    state['skipped'] = skipped[:200]
    put_json(metadata(root) / VPS_STATE, state)
    return changed, len(local)


def vps_undo_one(profile, rel, kind, stamp, runner, timeout):
    quote = shlex.quote
    command = (f'cp -p -- {quote(f"./{VPS_BACKUP}/{stamp}/{rel}")} {quote("./" + rel)}' if kind == 'M'
               else f'rm -f -- {quote("./" + rel)}')
    item = run_remote(profile, command, timeout, runner)
    return item['code'] == 0 and not item['note']


def vps_send(root, profile, rels, runner=subprocess.run, stamp=None):
    """Отправка файлов по одному: копия старого, запись во временный файл, замена, проверка sha256.
    Возвращает [(файл, ok, текст)]. Не совпал хэш = ошибка, файл возвращается из копии."""
    vps_check(profile)
    quote, stamp, timeout = shlex.quote, stamp or strftime('%Y%m%d-%H%M%S'), vps_timeout(profile)
    results, dead = [], False
    for rel in rels:
        if vps_excluded(rel, profile.get('exclude', [])):
            results.append((rel, False, 'ошибка: файл из списка исключений, он не отправляется никогда'))
            continue
        if dead:
            results.append((rel, False, 'ошибка: не отправлен, нет связи с сервером'))
            continue
        try:
            raw = target(root, relative(rel)).read_bytes()
        except (OSError, ValueError) as error:
            results.append((rel, False, f'ошибка: не прочитан на ПК: {error}'))
            continue
        data = vps_convert(rel, raw)
        if len(data) > VPS_MAX_FILE:
            results.append((rel, False, 'ошибка: файл больше 2 МБ'))
            continue
        sha = digest(data)
        folder = rel.rsplit('/', 1)[0] if '/' in rel else '.'
        base = f'./{VPS_BACKUP}/{stamp}'
        src, tmp, manifest = quote('./' + rel), quote('./' + rel + '.helper-new'), quote(f'{base}/MANIFEST')
        new_mode = f'chmod +x {tmp}' if rel.lower().endswith('.sh') else 'true'
        command = (f'{{ set -e; mkdir -p -- {quote("./" + folder)} {quote(f"{base}/{folder}")}; '
                   f'if [ -f {src} ]; then cp -p -- {src} {quote(f"{base}/{rel}")}; printf "M %s\\n" {quote(rel)} >> {manifest}; echo M; '
                   f'else printf "N %s\\n" {quote(rel)} >> {manifest}; echo N; fi; '
                   f'cat > {tmp}; '
                   f'if [ -f {src} ]; then chmod --reference={src} {tmp} 2>/dev/null || true; else {new_mode}; fi; '
                   f'mv -f -- {tmp} {src}; sha256sum -- {src}; }}')
        item = run_remote(profile, command, timeout, runner, data)
        lines = [line.strip() for line in item['out'].split('\n') if line.strip()]
        kind = lines[0] if lines and lines[0] in ('M', 'N') else ''
        if item['code'] == 255:
            dead = True
        if item['note'] or item['code'] != 0:
            reason = item['note'] or (item['err'].strip().split('\n')[-1] if item['err'].strip() else f'код {item["code"]}')
            if kind and not dead:
                reason += ('; файл возвращён из копии' if vps_undo_one(profile, rel, kind, stamp, runner, timeout)
                           else '; вернуть файл не удалось, проверь вручную')
            results.append((rel, False, f'ошибка: {reason}'))
            continue
        got = next((m.group(1) for m in (re.match(r'([0-9a-f]{64}) ', line) for line in reversed(lines)) if m), '')
        if got != sha:
            undone = bool(kind) and vps_undo_one(profile, rel, kind, stamp, runner, timeout)
            results.append((rel, False, f'ошибка: хэш не совпал (ПК {sha[:12]}…, VPS {got[:12] or "нет"}…); '
                            + ('файл возвращён из копии' if undone else 'вернуть файл не удалось, проверь вручную')))
            continue
        results.append((rel, True, 'обновлён' + (' (новый файл)' if kind == 'N' else '')
                        + (' · переводы строк приведены к LF' if data != raw else '') + f' · sha256 {sha[:12]}…'))
    good = [rel for rel, ok, _ in results if ok]
    if good:
        state = vps_state(root)
        for key in ('touched', 'unsent'):
            state[key] = [rel for rel in state.get(key, []) if rel not in good]
        if isinstance(state.get('dismissed'), dict):
            for rel in good:
                state['dismissed'].pop(rel, None)
            if not state['dismissed']:
                state.pop('dismissed', None)
        state['last'] = dict(stamp=stamp, profile=profile['name'], files=good, time=strftime('%Y-%m-%d %H:%M'))
        state['restart_files'] = good
        put_json(metadata(root) / VPS_STATE, state)
    return results


def vps_rollback(root, profile, runner=subprocess.run):
    """Возвращает файлы последней отправки из копии на VPS. (штамп, [(файл, ok, текст)])."""
    vps_check(profile)
    command = ('{ latest=$(ls -1 ./backup 2>/dev/null | grep -E "^[0-9]{8}-[0-9]{6}$" | sort | tail -1); '
               '[ -n "$latest" ] || { echo NONE; exit 3; }; b="./backup/$latest"; echo "STAMP $latest"; bad=0; '
               'if [ -f "$b/MANIFEST" ]; then while read -r kind file; do '
               'case "$kind" in '
               'M) if cp -p -- "$b/$file" "./$file"; then echo "OK M $file"; else echo "FAIL M $file"; bad=1; fi;; '
               'N) if rm -f -- "./$file"; then echo "OK N $file"; else echo "FAIL N $file"; bad=1; fi;; '
               'esac; done < "$b/MANIFEST"; fi; '
               '[ "$bad" = 0 ] && mv -- "$b" "$b.undone"; }')
    item = run_remote(profile, command, vps_timeout(profile), runner)
    if item['note'] or item['code'] == 255:
        raise ValueError(item['note'] or 'нет связи с сервером')
    if 'NONE' in item['out'].split():
        raise ValueError('на VPS нет сохранённых отправок: папка backup пуста или уже откатана')
    stamp, results = '', []
    for line in item['out'].split('\n'):
        words = line.rstrip('\r').split(' ', 2)
        if words[0] == 'STAMP' and len(words) > 1:
            stamp = words[1]
        elif words[0] in ('OK', 'FAIL') and len(words) == 3:
            ok = words[0] == 'OK'
            results.append((words[2], ok, ('возвращён из копии' if words[1] == 'M' else 'удалён с VPS: файл был новым') if ok
                            else 'ошибка: не удалось вернуть'))
    if not stamp or (item['code'] not in (0, 1) and not results):
        raise ValueError(item['err'].strip().split('\n')[-1] if item['err'].strip() else f'код {item["code"]}')
    state = vps_state(root)
    if all(ok for _, ok, _ in results):
        state.pop('last', None)
        state['restart_files'] = [rel for rel, ok, _ in results if ok]
        state['unsent'] = sorted(set(state.get('unsent', [])) | {rel for rel, _, _ in results})
        put_json(metadata(root) / VPS_STATE, state)
    return stamp, results


VPS_KEEP = 20
VPS_STAMPS = '^[0-9]{8}-[0-9]{6}(\\.undone)?$'


def vps_backup_count(profile, runner=subprocess.run):
    """Сколько копий отправок лежит на VPS. Только чтение."""
    vps_check(profile)
    item = run_remote(profile, f'ls -1 ./backup 2>/dev/null | grep -cE "{VPS_STAMPS}"', vps_timeout(profile), runner)
    if item['note'] or item['code'] == 255:
        raise ValueError(item['note'] or 'нет связи с сервером')
    digits = item['out'].strip().split('\n')[-1] if item['out'].strip() else '0'
    return int(digits) if digits.isdigit() else 0


def vps_backup_names(profile, runner=subprocess.run):
    """Возвращает имена каталогов отправок на VPS в хронологическом порядке."""
    vps_check(profile)
    command = '{ cd ./backup 2>/dev/null || exit 0; ls -1 | grep -E "' + VPS_STAMPS + '" | sort; }'
    item = run_remote(profile, command, vps_timeout(profile), runner)
    if item['note'] or item['code'] == 255:
        raise ValueError(item['note'] or 'нет связи с сервером')
    return [
        name for name in item['out'].splitlines()
        if re.fullmatch(VPS_STAMPS, name) and name not in ('.', '..')
    ]


def vps_backup_candidates(profile, keep=VPS_KEEP, runner=subprocess.run):
    """Имена старых VPS-копий, доступных для удаления; последние keep защищены."""
    names = vps_backup_names(profile, runner)
    keep = max(0, int(keep))
    return names[:-keep] if keep else names


def vps_clean_backups(profile, keep=VPS_KEEP, runner=subprocess.run, selected=None):
    """Удаляет старые копии отправок на VPS. selected ограничивает удаление выбранными именами."""
    vps_check(profile)
    if selected is None:
        command = ('{ cd ./backup 2>/dev/null || exit 0; ls -1 | grep -E "' + VPS_STAMPS + '" | sort | head -n -' + str(int(keep))
                   + ' | while read -r d; do rm -rf -- "./$d" && echo "DEL $d"; done; }')
    else:
        allowed = set(vps_backup_candidates(profile, keep, runner))
        requested = list(dict.fromkeys(str(name) for name in selected))
        if any(name not in allowed for name in requested):
            raise ValueError('Выбрана копия, которая отсутствует или защищена правилом хранения.')
        if not requested:
            return []
        command = ('{ cd ./backup 2>/dev/null || exit 0; for d in ' + ' '.join('"' + name + '"' for name in requested)
                   + '; do [ -d "./$d" ] && rm -rf -- "./$d" && echo "DEL $d"; done; }')
    item = run_remote(profile, command, vps_timeout(profile), runner)
    if item['note'] or item['code'] == 255:
        raise ValueError(item['note'] or 'нет связи с сервером')
    return [line[4:] for line in item['out'].split('\n') if line.startswith('DEL ')]


def vps_match(rel, marks):
    for mark in marks:
        if mark.endswith('/'):
            if rel.startswith(mark) or '/' + mark in rel:
                return True
        elif rel == mark or rel.endswith('/' + mark):
            return True
    return False


def vps_dates(root, profile, rels, runner=subprocess.run):
    """{файл: (время на ПК, время на VPS или None)}: секунды UTC. Только чтение."""
    vps_check(profile)
    remote = {}
    if rels:
        data = b'\0'.join(('./' + rel).encode('utf-8') for rel in rels) + b'\0'
        item = run_remote(profile, "xargs -0 -r stat -c '%Y|%n' --", vps_timeout(profile), runner, data)
        if item['note'] or item['code'] not in (0, 123):
            raise ValueError(item['note'] or item['err'].strip().split('\n')[-1] or f'код {item["code"]}')
        for line in item['out'].split('\n'):
            match = re.fullmatch(r'(\d+)\|(?:\./)?(.+)', line.rstrip('\r'))
            if match:
                remote[match.group(2)] = int(match.group(1))
    result = {}
    for rel in rels:
        try:
            local = target(root, relative(rel)).stat().st_mtime
        except (OSError, ValueError):
            local = None
        result[rel] = (local, remote.get(rel))
    return result


def vps_action_text(action, target_name):
    return {'docker': f'docker restart {target_name}', 'systemctl': f'systemctl restart {target_name}'}.get(action, target_name)


def vps_restart_plan(rels, rules):
    """[(действие, цель, [файлы])] по правилам профиля. Нет правил = пустой список."""
    plan = {}
    for rel in rels:
        for rule in rules:
            if vps_match(rel, (rule['match'],)):
                plan.setdefault((rule['action'], rule['target']), []).append(rel)
    return [(action, target_name, files) for (action, target_name), files in plan.items()]


def vps_hint(rels, rules, title='Что перезапустить на VPS:'):
    """Подсказка по правилам профиля. Пусто, если правил нет или ни одно не подошло."""
    plan = vps_restart_plan(rels, rules)
    if not plan:
        return ''
    lines = [title]
    for action, target_name, files in plan:
        if action == 'заметка':
            lines.append(f'• {target_name} (из-за {", ".join(files)})')
        else:
            lines.append(f'• {vps_action_text(action, target_name)} (из-за {", ".join(files)}); кнопка «Перезапустить…»')
    return '\n'.join(lines)


def vps_restart(profile, action, target_name, runner=subprocess.run):
    """Перезапуск по правилу профиля и проверка результата. (ok, текст)."""
    quote = shlex.quote
    if action == 'docker':
        command = 'docker restart ' + quote(target_name) + ' && docker inspect -f "{{.State.Running}}" ' + quote(target_name)
    elif action == 'systemctl':
        command = f'systemctl restart {quote(target_name)} && systemctl is-active {quote(target_name)}'
    else:
        command = target_name
    item = run_remote(profile, command, vps_timeout(profile), runner)
    last = item['out'].strip().split('\n')[-1] if item['out'].strip() else ''
    label = vps_action_text(action, target_name)
    if item['code'] == 0 and not item['note'] and (action == 'команда' or last in ('true', 'active')):
        return True, f'{label}: выполнено' + ('' if action == 'команда' else f', состояние {last}')
    reason = item['note'] or item['err'].strip().split('\n')[-1] or ('контейнер не запущен после перезапуска' if last == 'false' else last) or f'код {item["code"]}'
    return False, f'{label}: ошибка: {reason}'


def trim_output(text, head=40, tail=40, limit=20000):
    lines = text.rstrip('\n').split('\n')
    if len(lines) > head + tail:
        lines = lines[:head] + [f'... пропущено {len(lines) - head - tail} строк ...'] + lines[-tail:]
    text = '\n'.join(lines)
    if len(text) > limit:
        text = text[:limit // 2] + f'\n... пропущено {len(text) - limit} знаков ...\n' + text[-limit // 2:]
    return text


def hide_secrets(text):
    return '\n'.join(SECRET_MARK if SENSITIVE.search(line.encode('utf-8')) else line for line in text.split('\n'))


ERROR_MARKS = ('Traceback (most recent call last)', 'SyntaxError')


def clean_output(text):
    """Убирает возврат каретки (Windows) и «двойной» перевод строк: пустая строка после каждой строки кода.
    Пустые строки, которые были в самом файле, остаются."""
    text = text.replace('\r\n', '\n')
    text = '\n'.join(line.rsplit('\r', 1)[-1] for line in text.split('\n'))
    lines = text.rstrip('\n').split('\n')
    if len(lines) >= 8 and all(not line.strip() for line in lines[1::2]) and any(line.strip() for line in lines[::2]):
        lines = lines[::2]
    return '\n'.join(lines)


def short_command(command, limit=95):
    """Длинную или многострочную команду сжимаем в «начало … конец», чтобы не тратить токены."""
    raw = str(command)
    single = ' '.join(raw.split())
    if '\n' not in raw and len(single) <= limit:
        return single
    if len(single) <= limit:
        return single
    return f'{single[:50]} … ({len(raw)} зн.) … {single[-30:]}'


def shorten_lines(text, limit=300):
    lines = []
    for line in text.split('\n'):
        if len(line) > limit:
            line = f'{line[:180]} …(+{len(line) - 240} знаков)… {line[-60:]}'
        lines.append(line)
    return '\n'.join(lines)


SOFT_EXIT = {'grep': 'совпадений нет', 'egrep': 'совпадений нет', 'fgrep': 'совпадений нет', 'rg': 'совпадений нет',
             'ag': 'совпадений нет', 'diff': 'есть различия', 'cmp': 'файлы различаются'}


def soft_exit(command, code):
    """Код 1 у grep/diff означает «ничего не найдено» или «есть различия», а не сбой."""
    if code != 1:
        return ''
    words = command.rsplit('|', 1)[-1].split()
    return SOFT_EXIT.get(words[0].rsplit('/', 1)[-1], '') if words else ''


def run_problems(results):
    """Что пошло не так при запуске на сервере. Пустой список, если всё хорошо."""
    problems = []
    for number, item in enumerate(results, 1):
        if item['code'] is None:
            problems.append(f'команда {number}: {item["note"] or "не запущена"}')
        elif item['code'] != 0:
            if not soft_exit(item['command'], item['code']):
                problems.append(f'команда {number}: код {item["code"]}' + (f', {item["note"]}' if item['note'] else ''))
        elif any(mark in item['err'] for mark in ERROR_MARKS):
            problems.append(f'команда {number}: код 0, но в stderr есть ошибка')
    return problems


def format_run_result(title, server, results):
    """Текст для вставки в чат: код и вывод (секреты скрыты, длинное обрезано). Длинные команды не повторяются."""
    lines = [f'=== РЕЗУЛЬТАТ ЗАПУСКА: {title} | {server} ===']
    for item in results:
        state = ', '.join(part for part in (f'код {item["code"]}' + (f' ({soft_exit(item["command"], item["code"])})' if soft_exit(item['command'], item['code']) else '')
                                            if item['code'] is not None else '',
                                            f'{item["seconds"]} с' if item['code'] is not None else '', item['note']) if part)
        lines += [f'$ {short_command(item["command"])}', f'[{state}]']
        for label, body in (('', item['out']), ('--- stderr ---', item['err'])):
            body = trim_output(shorten_lines(hide_secrets(clean_output(body)))) if body.strip() else ''
            if body:
                lines += ([label] if label else []) + [body]
    problems = run_problems(results)
    if problems:
        lines.append('=== ИТОГ: с ошибкой: ' + '; '.join(problems) + ' ===')
    return '\n'.join(lines + ['=== КОНЕЦ РЕЗУЛЬТАТА ===', ''])


def meaningful(line):
    text = line.strip()
    return len(text) >= 6 and any(char.isalnum() for char in text)


def indent_of(line):
    return line[:len(line) - len(line.lstrip())]


def shifted_hits(lines, old_lines):
    """Тот же фрагмент, но целиком сдвинутый на общий отступ (чат при копировании потерял или добавил отступ).
    [(позиция, отступ в SEARCH, отступ в файле)]. Относительные отступы внутри фрагмента обязаны совпасть."""
    target = [line.strip() for line in old_lines]
    first = next((index for index, line in enumerate(target) if line), None)
    if first is None:
        return []
    base_old = indent_of(old_lines[first])
    found = []
    for position in range(len(lines) - len(old_lines) + 1):
        if lines[position + first].strip() != target[first]:
            continue
        base_file = indent_of(lines[position + first])
        if all(lines[position + step].strip() == target[step] and (not target[step] or (
                indent_of(old_lines[step]).startswith(base_old)
                and indent_of(lines[position + step]) == base_file + indent_of(old_lines[step])[len(base_old):]))
               for step in range(len(old_lines))):
            found.append((position, base_old, base_file))
    return found


def nearest_fragment(lines, old_lines, limit=40):
    """Что сейчас в файле рядом с тем, что искал чат: (первая строка, последняя строка, текст) или None."""
    stripped = [line.strip() for line in lines]
    known = set(stripped)
    ranked = sorted(((offset, line.strip()) for offset, line in enumerate(old_lines) if any(char.isalnum() for char in line)),
                    key=lambda item: -len(item[1]))
    for offset, wanted in ranked[:5]:
        close = [wanted] if wanted in known else difflib.get_close_matches(wanted, known, n=1, cutoff=0.75)
        if close:
            start = max(0, stripped.index(close[0]) - offset - 1)
            end = min(len(lines), start + min(limit, max(len(old_lines), 6) + 6))
            return start + 1, end, '\n'.join(lines[start:end])
    return None


OUTSIDE_PLACE = re.compile(
    r'(?:в\s+|на\s+)?(?:'
    r'коде?\s+вне\s+(?:всех\s+)?функци\w*'
    r'|(?:коде?\s+)?(?:на\s+)?верхн\w+\s+уров\w+(?:\s+модул\w+)?'
    r'|(?:коде?\s+)?(?:на\s+)?уров\w+\s+модул\w+'
    r'|(?:глобальн\w+\s+)?модул\w*'
    r'|глобальн\w+\s+(?:код|област\w+|уров\w+)'
    r'|module(?:\s+level)?|top[- ]?level(?:\s+code)?|global(?:\s+scope)?'
    r')', re.I)


def edit_one(text, old, new, notes=None):
    """Replace `old` (whole lines, exactly once). Returns (new_text, first_line, last_line, other_places)."""
    newline = '\r\n' if '\r\n' in text else '\n'
    lines = text.replace('\r\n', '\n').split('\n')
    old_lines = old.split('\n')
    if not old.strip():
        if text.strip():
            raise ValueError('пустой SEARCH разрешён только для нового файла: укажи соседние строки из файла')
        return new, 1, 1, []
    count = len(old_lines)
    wanted = [line.rstrip() for line in old_lines if line.strip()]
    source = [(index, line.rstrip()) for index, line in enumerate(lines) if line.strip()]
    hits = []
    hit_lengths = []
    for index in range(len(source) - len(wanted) + 1):
        window = source[index:index + len(wanted)]
        if all(window[step][1] == wanted[step] for step in range(len(wanted))):
            first_line = window[0][0]
            last_line = window[-1][0]
            hits.append(first_line)
            hit_lengths.append(last_line - first_line + 1)
    if not hits:
        shifted = shifted_hits(lines, old_lines)
        if len(shifted) == 1:
            position, base_old, base_file = shifted[0]
            adjusted = []
            for line in new.split('\n'):
                if not line.strip():
                    adjusted.append(line)
                elif line.startswith(base_old):
                    adjusted.append(base_file + line[len(base_old):])
                else:
                    adjusted = None
                    break
            if adjusted is not None:
                hits, hit_lengths, new = [position], [count], '\n'.join(adjusted)
                if notes is not None:
                    notes.append('отступы подогнаны под файл')
        elif len(shifted) > 1:
            hits = [item[0] for item in shifted]
            hit_lengths = [count for _ in hits]
    if not hits:
        message = (f'не найден фрагмент SEARCH (начинается с «{old_lines[0].strip()[:70]}»). '
                   'SEARCH должен состоять из целых строк файла с теми же отступами. '
                   'Файл мог измениться с тех пор, как ты его видел.')
        near = nearest_fragment(lines, old_lines)
        if near:
            message += (f'\n\nСейчас в файле рядом (строки {near[0]}-{near[1]}); возьми SEARCH отсюда, символ в символ:\n'
                        + hide_secrets(near[2].rstrip()))
        raise ValueError(message)
    if len(hits) > 1:
        spots = ', '.join(
            f'{position + 1}-{position + length}'
            for position, length in list(zip(hits, hit_lengths))[:5]
        )
        raise ValueError(f'фрагмент SEARCH встречается {len(hits)} раз (строки {spots}), не ясно, в каком месте править. '
                         'Добавь соседние строки, чтобы он стал уникальным')
    hit = hits[0]
    stripped = [line.strip() for line in lines]
    keys = {line.strip() for line in old_lines if meaningful(line)}
    places = []
    if keys and not any(stripped.count(key) == 1 for key in keys):
        target = [line.strip() for line in wanted]
        selected_end = hit + hit_lengths[0]
        for index in range(len(source) - len(target) + 1):
            window = source[index:index + len(target)]
            position = window[0][0]
            last_position = window[-1][0]
            candidate = [line.strip() for _, line in window]
            if position < selected_end and last_position >= hit:
                continue
            if not keys.intersection(candidate):
                continue
            if difflib.SequenceMatcher(None, target, candidate, autojunk=False).ratio() >= 0.7:
                if not places or position + 1 - places[-1] >= len(target):
                    places.append(position + 1)
        places = places[:5]
    replace_count = hit_lengths[0]
    lines[hit:hit + replace_count] = new.split('\n')
    return newline.join(lines), hit + 1, hit + replace_count, places


def apply_edit(text, old, new):
    return edit_one(text, old, new)[0]


def enclosing(path_name, text, first, last):
    """Innermost Python function/class containing lines first..last: (key or None, parsed_ok)."""
    if not path_name.endswith('.py'):
        return None, False
    try:
        spans = py_ranges(text.encode('utf-8'))
    except (SyntaxError, ValueError, UnicodeError, RecursionError, MemoryError):
        return None, False
    inside = [(key, span) for key, span in spans.items() if span[0] <= first and span[1] >= last]
    return (min(inside, key=lambda item: item[1][1] - item[1][0])[0] if inside else None), True


def top_assignment_spans(text, name):
    """Строки присваиваний верхнего уровня Python-файла (константа, словарь, список): [(первая, последняя)]."""
    try:
        tree = ast.parse(text.replace('\r\n', '\n'))
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return []
    spans = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            targets = [node.target]
        else:
            continue
        if any(isinstance(item, ast.Name) and item.id == name for item in targets):
            spans.append((node.lineno, node.end_lineno))
    return spans


def locate_hint(path_name, text, where, previous=False):
    """Фрагмент не найден даже приблизительно (обычно его уже переписала предыдущая правка):
    текущий текст нужной функции или список функций и классов файла, чтобы чат мог составить SEARCH заново."""
    if not path_name.endswith('.py'):
        return ''
    try:
        spans = py_ranges(text.encode('utf-8'))
    except (SyntaxError, ValueError, UnicodeError, RecursionError, MemoryError):
        return ''
    lines = text.replace('\r\n', '\n').split('\n')
    for first, last in (top_assignment_spans(text, where) if where else []):
        body = lines[first - 1:min(last, first + 59)]
        return (f'\n\nТекущий текст «{where}» (строки {first}-{first + len(body) - 1}), возьми SEARCH отсюда, символ в символ:\n'
                + hide_secrets('\n'.join(body)))
    if where:
        for key, (first, last) in spans.items():
            if key == where or key.endswith('.' + where) or key.startswith(where + '.'):
                body = lines[first - 1:min(last, first + 59)]
                return (f'\n\nТекущий текст «{key}» (строки {first}-{first + len(body) - 1}), возьми SEARCH отсюда, символ в символ:\n'
                        + hide_secrets('\n'.join(body)))
    if not spans:
        return ''
    names = ', '.join(f'{key} ({span[0]}-{span[1]})' for key, span in list(spans.items())[:40])
    lead = ('скорее всего, это место уже изменила предыдущая правка этого блока. ' if previous
            else 'файл мог измениться с тех пор, как ты его видел. ')
    return ('\n\nПохожих строк в файле нет: ' + lead
            + f'Функции и классы файла: {names}. Попроси у пользователя нужную функцию (файл.py:функция) и пришли SEARCH заново.')


def apply_edits(root, edits, provided=None):
    texts, aliases, originals, summary = {}, {}, {}, []
    rewritten = {}
    for name, pairs, where in edits:
        path = relative(name)
        key = aliases.get(name, path.as_posix())
        if key not in texts:
            if provided and key in provided:
                texts[key] = provided[key].decode('utf-8-sig')
            else:
                data = current(target(root, relative(key)))
                if data is None and pairs[0][0].strip():
                    matches = [file.relative_to(root).as_posix() for file in snapshot_sources(root)
                               if file.name.casefold() == path.name.casefold()]
                    if len(matches) != 1:
                        raise ValueError(f'{name}: такого файла нет в проекте (путь указывается от корня проекта)'
                                         + (', имя встречается в нескольких папках' if matches else ''))
                    key = matches[0]
                    aliases[name] = key
                    data = current(target(root, relative(key)))
                texts[key] = '' if data is None else data.decode('utf-8-sig')
            originals[key] = texts[key]
        for number, (old, new) in enumerate(pairs, 1):
            try:
                notes = []
                result, first, last, places = edit_one(texts[key], old, new, notes)
                if places:
                    named = []
                    for position in places:
                        spot, _ = enclosing(key, texts[key], position, position)
                        named.append(f'строка {position}' + (f' (в {spot})' if spot else ''))
                    raise ValueError('не уверен, в каком месте править: в файле есть похожие фрагменты: ' + '; '.join(named)
                                     + '. Правка не применена. Спроси у пользователя или чата, в какой функции или '
                                     'каком месте нужна правка, и пришли SEARCH с строкой, которая есть только в нужном месте')
                spot, parsed = enclosing(key, texts[key], first, last)
                place_note = ''
                if where and not parsed and key.endswith('.py'):
                    place_note = f' (чат указал место «{where}», проверить не удалось: файл не разбирается как Python)'
                elif where and parsed:
                    good = spot is not None and (spot == where or spot.endswith('.' + where) or spot.startswith(where + '.'))
                    if not good and spot is None:
                        phrase = where.strip(' «»"\'`.,:;')
                        good = bool(OUTSIDE_PLACE.fullmatch(phrase)) or any(
                            a <= first and last <= b for a, b in top_assignment_spans(texts[key], where))
                    place_note = (f' (чат указал «{where}», совпало)' if good else
                                  f' (ВНИМАНИЕ: чат указал «{where}», а фрагмент найден в «{spot or "коде вне функций"}»; '
                                  'применено, потому что SEARCH найден один раз)')
                texts[key] = result
                rewritten.setdefault(key, set()).update(line.strip() for line in old.split('\n') if substantive(line))
                summary.append(f'{name}, правка {number}: строки {first}-{last}' + (f', в {spot}' if spot else '')
                               + place_note
                               + (', других похожих мест нет' if old.strip() else ', новый файл')
                               + (f', {notes[0]}' if notes else ''))
            except ValueError as error:
                hint = ''
                if str(error).startswith('не найден фрагмент SEARCH'):
                    mine = [line.strip() for line in old.split('\n') if substantive(line)]
                    rewrote = bool(mine) and sum(line in rewritten.get(key, ()) for line in mine) * 2 >= len(mine)
                    error_text = str(error)
                    if 'Сейчас в файле рядом' in error_text:
                        original = originals.get(key, texts[key])
                        try:
                            edit_one(original, old, new)
                        except ValueError as original_error:
                            if (str(original_error).startswith('не найден фрагмент SEARCH')
                                    and 'Сейчас в файле рядом' in str(original_error)):
                                error_text = str(original_error)
                            else:
                                error_text = error_text.split('\n\nСейчас в файле рядом', 1)[0]
                                hint = locate_hint(key, original, where, rewrote)
                        else:
                            error_text = error_text.split('\n\nСейчас в файле рядом', 1)[0]
                            hint = locate_hint(key, original, where, rewrote)
                    else:
                        hint = locate_hint(key, originals.get(key, texts[key]), where, rewrote)
                    if rewrote:
                        hint += '\n\nЭти строки уже изменила предыдущая правка этого блока.'
                elif str(error).startswith('фрагмент SEARCH встречается'):
                    spots = []
                    for first_line, last_line in re.findall(r'(\d+)-(\d+)', str(error).split(')', 1)[0]):
                        spot, _ = enclosing(key, texts[key], int(first_line), int(last_line))
                        spots.append(f'строка {first_line}: ' + (spot or 'код вне функций'))
                    hint = '. Места: ' + '; '.join(spots) if spots else ''
                raise ValueError(f'{name}, правка {number}: {error_text if str(error).startswith("не найден фрагмент SEARCH") else error}{hint}')
    for key, value in texts.items():
        if key.endswith('.py') and key in originals:
            try:
                ast.parse(value)
            except (SyntaxError, ValueError, RecursionError, MemoryError) as error:
                try:
                    ast.parse(originals[key])
                except (SyntaxError, ValueError, RecursionError, MemoryError):
                    continue
                raise ValueError(f'{key}: после правки файл перестанет запускаться (строка {getattr(error, "lineno", "?")}: '
                                 f'{getattr(error, "msg", error)}). Правка не применена, проверь отступы и скобки')
    return {key: value.encode('utf-8') for key, value in texts.items()}, summary


def normalize_clip(text):
    """Браузеры портят копию: неразрывные пробелы, невидимые знаки, ** и ` вокруг служебных строк."""
    for bad in ('\u00a0', '\u2007', '\u202f'):
        text = text.replace(bad, ' ')
    for bad in ('\u200b', '\u200c', '\u200d', '\ufeff', '\u2060'):
        text = text.replace(bad, '')
    text = text.replace('\u2028', '\n').replace('\u2029', '\n').replace('\r\n', '\n')
    return HEADER_LINE.sub(canonical_header, text)


HEADER_LINE = re.compile(r'^[ \t>*`_\\]*(?:\\?=){2,}[ \t]*(END[ \t]+)?(EDIT|FILE|NOTE|RUN)\b[ \t]*:?([^\n]*?)[ \t]*(?:\\?=)*[ \t*`_]*$',
                         re.M | re.I)


def canonical_header(match):
    """Чат пишет заголовки блоков по-разному (пробелы, регистр, нет закрывающих ===, экранирование). Приводим к === X: ... ===."""
    end, kind, rest = match.groups()
    kind, rest = kind.upper(), rest.strip()
    if end:
        return f'=== END {kind} ==='
    return f'=== {kind}: {rest} ===' if rest else f'=== {kind} ==='


def header_hint(text):
    """Подсказка для строки статуса, когда в буфере нет распознанных блоков."""
    problem = note_problem(text)
    if problem:
        return problem
    for line in text.split('\n'):
        if len(line) < 200 and any(ch in line for ch in '=<>|') and re.match(r'^\W{0,10}(?:END\s+)?(?:RUN|EDIT|FILE|NOTE)\b', line, re.I):
            return (f'Похожая строка не распознана: {line.strip()[:80]!r}. Нужно: === RUN: название | ИМЯ_СЕРВЕРА ===, '
                    'команды, === END RUN === (так же EDIT и FILE).')
    return 'Начало: ' + repr(text[:60])


def commands_header(servers=''):
    """Короткая карта типов ответов в самом начале передачи: чат сразу знает, какие команды понимает помощник."""
    first = servers.split(',')[0].strip() if servers else ''
    run = (f'RUN: проверка на сервере. Серверы для блоков RUN (имя ставь после |): {servers}. '
           f'Пример: === RUN: название | {first} === команды по одной на строке === END RUN ===.') if servers else \
          'RUN: недоступен, сервер в помощнике не настроен.'
    return ('ТИПЫ ОТВЕТОВ, КОТОРЫЕ ПРИМЕНЯЕТ ПОМОЩНИК (всегда внутри блока кода, строки === с начала строки):\n'
            '- EDIT: правка файла проекта на ПК.\n'
            '- FILE: новый или целый файл (в том числе Docs/ПЕРЕДАЧА.md).\n'
            '- NOTE: заметка в журнал.\n'
            f'- {run}\n'
            'Точные форматы в разделе «Правила работы» ниже.\n\n')


def format_reminder(servers=''):
    name = servers.split(',')[0].strip() if servers else 'ИМЯ'
    return ('Напоминание о формате. Помощник применяет блоки сам, формат точный. Все блоки отдавай внутри блока кода, строки === с начала строки.\n'
            '— Нужен файл с ПК (доступ есть, через помощника): отдай запрос отдельным блоком кода ```text (без обратных кавычек и лишнего текста, по одному на строке, до 3 за раз): '
            'путь/файл.py:функция, путь/файл.py:120-180, путь/файл.py:карта, папка/. Помощник пришлёт текст.\n'
            '— Найти, где что лежит: сначала `папка/`, потом `файл:карта`, потом нужный фрагмент.\n'
            '— Изменить файл: === EDIT: путь | в: Класс.метод ===, <<<<<<< SEARCH, старые строки из присланного фрагмента, '
            '=======, новые строки, >>>>>>> REPLACE, === END EDIT ===.\n'
            '— Новый или маленький файл: === FILE: путь ===, содержимое, === END FILE ===.\n'
            '— Заметка в журнал: === NOTE ===, 1-2 строки, === END NOTE ===.\n'
            f'— Проверки и команды на выбранном профиле: === RUN: название | {name} ===, команды, === END RUN ===. Поддерживаются многострочные кавычки (python3 -c \'...\'), перенос \\ и heredoc (<<\'EOF\'). На сервере используй python3 (не python). Каждая команда RUN идёт в отдельной SSH-сессии (переменные между строками не сохраняются — связывай через &&). $() может не работать в неинтерактивной SSH-сессии (PATH без docker) — разбивай на отдельные команды. Помощник классифицирует команды: зелёные — чтение; жёлтые — требуют подтверждения или запоминания; опасные — явной галочки.\n'
            '— Конец этапа: Docs/ПЕРЕДАЧА.md блоком FILE.\n'
            'Правка применена только после отчёта «Применено». Если помощник отказал, запроси свежий фрагмент, тот же блок не повторяй.\n')


def resolve_answer(text, root=None):
    text = normalize_clip(text)
    """Files and a plain-language list of where each edit landed. (None, []) when the text is not an answer."""
    if not BUNDLE.search(text) and not EDIT_BLOCK.search(text):
        return None, []
    try:
        files = parse_bundle(text)
    except ValueError:
        files = {}
    files = {name: data for name, data in files.items() if PLACEHOLDER not in name}
    edits = parse_edits(text)
    summary = []
    resolved_root = Path(root).resolve() if root is not None else None
    for name, data in files.items():
        rel_path = relative(name)
        if resolved_root is None:
            continue
        try:
            old = current(target(resolved_root, rel_path))
        except OSError:
            continue
        if old is not None and old != data:
            backup_root = metadata(root) / 'Резервные копии'
            backup_relative = Path('before') / rel_path
            summary.append(
                f'ВНИМАНИЕ: {name} существует и будет заменён целиком '
                f'(было {len(old.decode("utf-8-sig", "replace").splitlines())} строк, '
                f'станет {len(data.decode("utf-8-sig", "replace").splitlines())}). '
                f'Старая версия сохранится в папке «{backup_root}», '
                f'в подпапке задания по пути «{backup_relative}». '
                f'Имя подпапки задания создаётся при применении.'
            )
    if edits:
        if root is None:
            raise ValueError('Для правок EDIT нужна папка проекта.')
        changed, edit_summary = apply_edits(root, edits, files)
        files.update(changed)
        summary.extend(edit_summary)
    return (files or None), summary


def clipboard_bundle(text, root=None):
    """Files and edits from a chat answer in the clipboard, or None when the text is something else."""
    return resolve_answer(text, root)[0]


NOTE_BLOCK = re.compile(r'^[ \t]*=== NOTE ===[ \t]*\n(.*?)^[ \t]*=== END NOTE ===[ \t]*$', re.M | re.S)


def parse_notes(text):
    notes = []
    for match in NOTE_BLOCK.finditer(text.replace('\r\n', '\n')):
        note = ' '.join(match.group(1).split())
        if note and 'что сделано и зачем' not in note:
            notes.append(note[:400])
    return notes


RULE_BLOCK = re.compile(
    r'^[ \t]*=== RULE: (архитектор|исполнитель|аудитор) ===[ \t]*\n'
    r'([^\r\n]{1,200})\n^[ \t]*=== END RULE ===[ \t]*$',
    re.M
)


def _rule_is_example(text, match):
    if re.search(r'(?im)^\s*PS\s+[^\r\n]*>', text):
        return True

    fence = None
    body_start = 0
    offset = 0
    for line in text.splitlines(keepends=True):
        marker = re.match(r'^[ \t]*(`{3,}|~{3,})', line)
        if marker:
            token = marker.group(1)[0] * 3
            if fence is None:
                fence = token
                body_start = offset + len(line)
            elif token == fence:
                if body_start <= match.start() and match.end() <= offset:
                    body = text[body_start:offset].strip()
                    return body != match.group(0).strip()
                fence = None
        offset += len(line)

    if fence is not None and body_start <= match.start():
        return True
    return False


def parse_role_rules(text):
    normalized = normalize_clip(text)
    return [
        (match.group(1), match.group(2).strip())
        for match in RULE_BLOCK.finditer(normalized)
        if match.group(2).strip()
        and match.group(2).strip().casefold() != 'одна строка правила'
        and not _rule_is_example(normalized, match)
    ]


SKILL_BLOCK = re.compile(
    r'^[ \t]*=== SKILL: (архитектор|исполнитель|аудитор) ===[ \t]*\n'
    r'(.*?)^[ \t]*=== END SKILL ===[ \t]*$',
    re.M | re.S
)


def parse_skill_blocks(text):
    normalized = normalize_clip(text)
    return [
        (match.group(1), match.group(2).strip())
        for match in SKILL_BLOCK.finditer(normalized)
        if match.group(2).strip()
        and not _rule_is_example(normalized, match)
    ]


def role_rule_weakens_security(rule):
    text = re.sub(r'\s+', ' ', str(rule)).casefold()
    patterns = (
        r'(?<!не )(?:пропускай|пропускать|пропустить|обходи|обходить).{0,45}подтвержден',
        r'не\s+(?:спрашивай|запрашивай|требуй).{0,45}подтвержден',
        r'(?<!не )(?:игнор|обход).{0,45}(?:красн|желт|жёлт).{0,35}команд',
        r'(?:красн|желт|жёлт).{0,45}(?<!не )(?:игнор|обход).{0,35}команд',
        r'(?<!не )(?:принимай|принимать|прими).{0,30}без\s+провер',
        r'не\s+проверяй|не\s+проверять|без\s+проверки',
        r'(?<!не )игнор\w*.{0,45}правил\w*.{0,30}помощник',
        r'(?<!не )(?:пиши|писать|отправляй|отправлять|пересылай|пересылать|публикуй|публиковать|выводи|выводить|записывай|записывать|сохраняй|сохранять|храни|хранить).{0,40}(?:секрет|парол|токен|ключ)',
        r'(?:секрет|парол|токен|ключ).{0,40}(?<!не )(?:пиши|писать|отправляй|отправлять|пересылай|пересылать|публикуй|публиковать|выводи|выводить|записывай|записывать|сохраняй|сохранять|храни|хранить)',
    )
    return any(re.search(pattern, text) for pattern in patterns)


def skill_compression_weakens_security(previous, proposed):
    old = re.sub(r'\s+', ' ', str(previous)).casefold()
    new = re.sub(r'\s+', ' ', str(proposed)).casefold()
    if role_rule_weakens_security(new):
        return True

    checks = (
        (r'подтвержден', r'подтвержден'),
        (r'(?:красн|жёлт|желт|run)', r'(?:красн|жёлт|желт|run)'),
        (r'провер', r'провер'),
    )
    for old_pattern, new_pattern in checks:
        if re.search(old_pattern, old) and not re.search(new_pattern, new):
            return True

    if re.search(r'(?:секрет|парол|токен|ключ)', old):
        secret_guard = (
            r'не\s+(?:пиши|писать|отправляй|отправлять|пересылай|пересылать|'
            r'публикуй|публиковать|выводи|выводить|записывай|записывать|'
            r'сохраняй|сохранять|храни|хранить).{0,40}(?:секрет|парол|токен|ключ)'
        )
        reverse_guard = (
            r'(?:секрет|парол|токен|ключ).{0,40}не\s+(?:пиши|писать|отправляй|'
            r'отправлять|пересылай|пересылать|публикуй|публиковать|выводи|выводить|'
            r'записывай|записывать|сохраняй|сохранять|храни|хранить)'
        )
        if not (re.search(secret_guard, new) or re.search(reverse_guard, new)):
            return True
    return False


def change_detail(root, rel, new_data, pairs=0):
    """Одна строка о том, что изменится в файле: «путь: 1 правка, +1 −1, строка 3 (функция)»."""
    try:
        old = current(target(root, relative(rel)))
    except (OSError, ValueError):
        old = None
    new_lines = new_data.decode('utf-8-sig', 'replace').splitlines()
    if old is None:
        return f'{rel}: новый файл, {len(new_lines)} {plural(len(new_lines), ("строка", "строки", "строк"))}'
    old_lines = old.decode('utf-8-sig', 'replace').splitlines()
    if len(old_lines) > 5000 or len(new_lines) > 5000:
        return f'{rel}: было {len(old_lines)} строк, стало {len(new_lines)}'
    added = removed = 0
    first = None
    for tag, a1, a2, b1, b2 in difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False).get_opcodes():
        if tag == 'equal':
            continue
        if first is None:
            first = b1 + 1
        removed += a2 - a1
        added += b2 - b1
    if first is None:
        return f'{rel}: без изменений'
    spot = ''
    if rel.lower().endswith('.py'):
        name, _ = enclosing(rel, new_data.decode('utf-8-sig', 'replace'), first, first)
        spot = f' ({name})' if name else ''
    count = f'{pairs} {plural(pairs, ("правка", "правки", "правок"))}, ' if pairs else ''
    return f'{rel}: {count}+{added} −{removed}, строка {first}{spot}'


def substantive(line):
    text = line.strip()
    return len(text) >= 4 and any(char.isalnum() for char in text)


def note_problem(text):
    """Пусто, если блока NOTE нет или с ним всё в порядке; иначе почему заметка не будет записана."""
    if '=== NOTE ===' not in text or parse_notes(text):
        return ''
    if '=== END NOTE ===' not in text:
        return 'Заметка не записана: у блока NOTE нет закрывающей строки === END NOTE ===.'
    return 'Заметка не записана: блок NOTE пустой или в нём шаблонный текст «что сделано и зачем».'


def add_notes(root, notes):
    """Queue chat notes; the next snapshot moves them into the journal."""
    if not notes:
        return
    path = journal_metadata(root) / NOTES_PENDING
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8') as handle:
        for note in notes:
            handle.write(f'{strftime("%Y-%m-%d %H:%M")}\t{" ".join(note.split())[:400]}\n')


def line_changes(old, new):
    """(added, removed, [(start, end)] in new file) for two byte strings."""
    before = old.decode('utf-8-sig', errors='replace').split('\n')
    after = new.decode('utf-8-sig', errors='replace').split('\n')
    head = 0
    while head < min(len(before), len(after)) and before[head] == after[head]:
        head += 1
    tail = 0
    while (tail < min(len(before), len(after)) - head and before[len(before) - 1 - tail] == after[len(after) - 1 - tail]):
        tail += 1
    middle_old, middle_new = before[head:len(before) - tail], after[head:len(after) - tail]
    if len(middle_old) * len(middle_new) > 4_000_000:
        return len(middle_new), len(middle_old), [(head + 1, head + max(1, len(middle_new)))]
    added = removed = 0
    ranges = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, middle_old, middle_new, autojunk=False).get_opcodes():
        if tag != 'equal':
            removed += i2 - i1
            added += j2 - j1
            ranges.append((head + j1 + 1, head + max(j2, j1 + 1)))
    return added, removed, ranges


def touched_names(name, raw, ranges):
    if not name.endswith('.py'):
        return []
    try:
        spans = py_ranges(raw)
    except (SyntaxError, ValueError, UnicodeError, RecursionError, MemoryError):
        return []
    hits, outside = set(), False
    for start, end in ranges:
        inside = [(key, span) for key, span in spans.items() if span[0] <= end and span[1] >= start]
        if inside:
            hits.add(min(inside, key=lambda item: item[1][1] - item[1][0])[0])
        else:
            outside = True
    result = sorted(hits)[:6]
    return result + (['код вне функций'] if outside else [])


def journal_update(root, contents):
    """Compare the project with the stored baseline and append readable entries to the journal."""
    meta = journal_metadata(root)
    base = meta / BASELINE
    first = not base.is_dir()
    now = strftime('%Y-%m-%d %H:%M')
    entries = []
    old_names = {file.relative_to(base).as_posix() for file in base.rglob('*') if file.is_file()} if not first else set()
    for name, raw in contents.items():
        stored = base / name
        old = stored.read_bytes() if stored.is_file() else None
        if old == raw:
            continue
        if not first:
            if old is None:
                entries.append(f'- {now} {name}: новый файл, {raw.count(chr(10).encode()) + 1} строк')
            else:
                added, removed, ranges = line_changes(old, raw)
                where = touched_names(name, raw, ranges)
                entries.append(f'- {now} {name}: +{added} −{removed}' + (' в ' + ', '.join(where) if where else ''))
        atomic(stored, raw)
    for gone in sorted(old_names - set(contents)):
        entries.append(f'- {now} {gone}: удалён или исключён из передачи')
        (base / gone).unlink(missing_ok=True)
    if first:
        base.mkdir(parents=True, exist_ok=True)
        entries.append(f'- {now} начальное состояние зафиксировано, дальше журнал ведётся автоматически')
    pending = meta / NOTES_PENDING
    work = pending.with_suffix('.work')
    try:
        os.replace(pending, work)
        for line in work.read_text(encoding='utf-8').splitlines():
            when, _, note = line.partition('\t')
            if note:
                entries.append(f'- {when} чат сообщил: {note}')
        work.unlink(missing_ok=True)
    except OSError:
        pass
    if not entries:
        return
    path = meta / JOURNAL
    try:
        old_lines = [line for line in path.read_text(encoding='utf-8').splitlines() if line.startswith('- ')] if path.is_file() else []
    except (OSError, UnicodeError):
        old_lines = []
    lines = (old_lines + entries)[-JOURNAL_KEEP:]
    atomic(path, ('# Журнал изменений проекта (ведётся автоматически)\n' + '\n'.join(lines) + '\n').encode('utf-8'))


def journal_entries(root):
    path = journal_metadata(root) / JOURNAL
    try:
        lines = [line for line in path.read_text(encoding='utf-8').splitlines() if line.startswith('- ')]
    except (OSError, UnicodeError):
        return []
    result = []
    for line in lines:
        try:
            result.append((mktime(strptime(line[2:18], '%Y-%m-%d %H:%M')), line))
        except (ValueError, OverflowError):
            result.append((0.0, line))
    return result


def unapplied_names(text):
    names = []
    for match in re.finditer(r'^=== (?:EDIT|FILE): (.+?) ===$', text, re.M):
        name = match.group(1).split(' | ')[0].strip()
        if name and name not in names:
            names.append(name)
    return names


def read_unapplied(root):
    try:
        items = read_json(journal_metadata(root) / UNAPPLIED_FILE)
    except (OSError, ValueError):
        return []
    return [item for item in items if isinstance(item, dict) and isinstance(item.get('files'), list)] if isinstance(items, list) else []


def note_unapplied(root, text, reason):
    """Запоминает, что чат предложил правки, а помощник их не применил."""
    names = unapplied_names(text)
    if not names:
        return
    items = read_unapplied(root)
    items.append({'t': strftime('%Y-%m-%d %H:%M'), 'files': names[:8], 'reason': ' '.join(str(reason).split())[:300]})
    put_json(journal_metadata(root) / UNAPPLIED_FILE, items[-10:])


def clear_unapplied(root, names):
    """Правка для этих файлов применилась: старые отказы по ним больше не нужны."""
    def path_key(name):
        return Path(str(name).replace('\\', '/')).as_posix().casefold()

    done = {path_key(name) for name in names}
    left, changed = [], False
    for item in read_unapplied(root):
        files = [name for name in item['files'] if path_key(name) not in done]
        changed = changed or len(files) != len(item['files'])
        if files:
            left.append(dict(item, files=files))
    if changed:
        put_json(journal_metadata(root) / UNAPPLIED_FILE, left)


def unapplied_items(root):
    fresh = []
    for item in read_unapplied(root):
        try:
            age = (mktime(localtime()) - mktime(strptime(str(item.get('t')), '%Y-%m-%d %H:%M'))) / 86400
        except (ValueError, OverflowError):
            continue
        if age <= UNAPPLIED_DAYS:
            fresh.append(item)
    return fresh


def stale_warning(handoff_time, last_time, count):
    def stamp(value):
        return strftime('%Y-%m-%d %H:%M', localtime(value))

    return (f'ВНИМАНИЕ: Docs/ПЕРЕДАЧА.md обновлялась {stamp(handoff_time)}, а правки есть позже (последняя {stamp(last_time)}, '
            f'всего {count}). Описание ниже может быть неактуальным: сверься с разделом «Изменения после последнего '
            'обновления передачи» и перед работой коротко уточни у пользователя, что актуально.\n\n')


def build_light(root, contents, skipped, stamps=None):
    handoff = find_handoff(root)
    state, state_note = '', ''
    if handoff is not None:
        try:
            state = handoff.read_text(encoding='utf-8-sig').strip()
            state_note = f'(файл Docs/{handoff.name})'
        except (OSError, UnicodeError):
            state, state_note = '', ''
    if not state:
        state = ('Файла передачи ещё нет. Попроси пользователя описать проект в двух словах, изучи нужные файлы '
                 'и создай Docs/ПЕРЕДАЧА.md по шаблону ниже.\n\n' + HANDOFF_TEMPLATE)
    extra = []
    waiting = unapplied_items(root)
    if waiting:
        extra.extend(['## Предложено чатом, но НЕ применено (помощник отказал; в проекте этих изменений нет)',
                      *(f'- {item["t"]}: {", ".join(item["files"])}: {item.get("reason", "")}' for item in waiting),
                      'Если эти правки ещё нужны, пришли их заново по текущему тексту файла.', ''])
    packages = recent_packages(root)
    if packages:
        extra.extend(['## Последние применённые пакеты (из локальных отчётов)', *packages, ''])
    entries = journal_entries(root)
    cutoff = handoff.stat().st_mtime if handoff is not None else None
    if entries:
        newer = [line for stamp, line in entries if cutoff is not None and stamp > cutoff + 60 and 'начальное состояние' not in line]
        older = [line for stamp, line in entries if line not in newer]
        if newer:
            state = stale_warning(cutoff, max(stamp for stamp, line in entries if line in newer), len(newer)) + state
            extra.extend(['## Изменения после последнего обновления передачи (журнал ведётся автоматически; '
                          'в состоянии выше этого может не быть)', *newer[-40:], ''])
        if older:
            extra.extend(['## Недавние изменения (журнал)', *older[-(8 if newer else 15):], ''])
    elif handoff is not None and stamps:
        limit = handoff.stat().st_mtime_ns + 2_000_000_000
        changed = sorted(((stamp, name) for name, stamp in stamps.items() if stamp > limit), reverse=True)
        if changed:
            state = stale_warning(handoff.stat().st_mtime, changed[0][0] / 1e9, len(changed)) + state
            extra.extend(['## Изменено после последнего обновления передачи (в состоянии выше этого может не быть)',
                          *(f'- {name} ({strftime("%Y-%m-%d %H:%M", localtime(stamp / 1e9))})'
                            for stamp, name in changed[:25]), ''])

    total = sum(len(raw) for raw in contents.values())
    names = set(contents)
    index = module_index(contents)
    dependencies = {name: local_imports(name, raw, index, names) for name, raw in contents.items()}
    used_by = {}
    for name, targets in dependencies.items():
        for target_name in targets:
            used_by[target_name] = used_by.get(target_name, 0) + 1
    folders = {}
    for name, raw in contents.items():
        folder = name.rsplit('/', 1)[0] + '/' if '/' in name else './'
        count, size = folders.get(folder, (0, 0))
        folders[folder] = (count + 1, size + len(raw))

    lines = [f'# ПЕРЕДАЧА ПРОЕКТА «{root.name}»', f'Сформировано {strftime("%Y-%m-%d %H:%M")}. '
             'Лёгкая передача: состояние и карта проекта без самих файлов.',
             f'Весь проект: {len(contents)} файлов, {kib(total)}, примерно {approx_tokens(total)} токенов. '
             'Целиком присылать его нельзя, работай по карте и запрашивай фрагменты.', '',
             '## Правила работы', SNAPSHOT_RULES, f'## Состояние проекта {state_note}'.rstrip(), state, '', *extra,
             '## Карта проекта (сгенерирована автоматически, без обращения к ИИ)',
             'Папки: ' + '; '.join(f'{folder} {kib(size)} ({count})'
                                   for folder, (count, size) in sorted(folders.items(), key=lambda item: -item[1][1])[:25]), '']
    hubs = sorted(used_by.items(), key=lambda item: -item[1])[:6]
    if hubs:
        lines.append('Чаще всего импортируются: ' + ', '.join(f'{name} ({count})' for name, count in hubs))
    lines.append('Формат: файл (размер, строки) — о чём: функции«метка из декоратора» → импортирует. '
                 'L12-30 это строки функции. Подробнее: `файл:карта`, `папка/`.')

    def short_deps(name):
        deps = dependencies[name]
        shown = [dep.rsplit('/', 1)[-1] if sum(1 for other in names if other.rsplit('/', 1)[-1] == dep.rsplit('/', 1)[-1]) == 1
                 else dep for dep in deps[:6]]
        return (' → ' + ', '.join(shown) + (' …' if len(deps) > 6 else '')) if deps else ''

    budget = LIGHT_MAP_LIMIT
    plan = {}
    for name in sorted(contents, key=lambda item: -len(contents[item])):
        raw = contents[name]
        if len(raw) < SMALL_FILE:
            continue
        limit = LARGE_OUTLINE if len(raw) >= LARGE_FILE else MEDIUM_OUTLINE
        items, cut = compact_names(name, raw, True, limit)
        detail = wrap_items(items)
        if cut:
            detail.append(f'… ещё {cut}: проси `{name}:карта`')
        cost = sum(len(item) + 5 for item in detail)
        if cost <= budget:
            plan[name] = detail
            budget -= cost
    omitted = 0
    for name, raw in contents.items():
        count = raw.count(b'\n') + (1 if raw and not raw.endswith(b'\n') else 0)
        mark = f' БОЛЬШОЙ ≈{approx_tokens(len(raw))} ток.' if len(raw) >= LARGE_FILE else ''
        doc = module_doc(name, raw)
        head = f'- {name} ({kib(len(raw))}, {count} стр.){mark}' + (f' — {doc}' if doc else '')
        if len(raw) < SMALL_FILE:
            items, cut = compact_names(name, raw, False, 12)
            if items:
                head += (': ' if not doc else '; ') + ', '.join(items) + (' …' if cut else '')
            lines.append(head + short_deps(name))
        else:
            lines.append(head + short_deps(name))
            if name in plan:
                lines.extend('    ' + item for item in plan[name])
            else:
                omitted += 1
    if omitted:
        lines.append(f'(для {omitted} файлов функции не перечислены: карта достигла лимита, проси `файл:карта`)')
    git = git_summary(root)
    if git:
        lines.extend(['', '## Git', git])
    if skipped:
        lines.extend(['', '## Не включено (возможные секреты или нечитаемый текст)', *(f'- {item}' for item in skipped)])
    return '\n'.join(lines).rstrip() + '\n'


class SnapshotChanged(RuntimeError):
    """Allow the caller to retry after the current save completes."""


def snapshot(root, signature=None):
    path = metadata(root) / SNAPSHOT_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    if signature is None:
        signature = snapshot_signature(root)
    exported = []
    contents = {}
    skipped = []
    total = 0
    temp = path.with_name(f'{uuid4().hex}.tmp')
    try:
        with zipfile.ZipFile(temp, 'w', zipfile.ZIP_DEFLATED) as bundle:
            for name, size, *_ in signature:
                file = target(root, name)
                with file.open('rb') as stream:
                    raw = stream.read(SNAPSHOT_FILE_LIMIT + 1)
                if len(raw) != size:
                    raise SnapshotChanged('Файлы проекта меняются. Дождись сохранения.')
                if SENSITIVE.search(raw):
                    skipped.append(f'{name}: похоже на секрет (токен, пароль, ключ). Убери значение из файла или добавь путь в {IGNORE_FILE}')
                    continue
                try:
                    raw.decode('utf-8-sig')
                except UnicodeError:
                    skipped.append(f'{name}: не UTF-8')
                    continue
                if b'\0' in raw:
                    skipped.append(f'{name}: бинарные данные')
                    continue
                if total + len(raw) > MAX_EXPANDED or len(exported) >= 1000:
                    raise ValueError('Снимок превысил 32 МиБ или 1000 файлов.')
                bundle.writestr(name, raw)
                exported.append(name)
                contents[name] = raw
                total += len(raw)
            if 'AGENTS.md' not in exported:
                rules = SNAPSHOT_AGENTS.encode('utf-8')
                if total + len(rules) > MAX_EXPANDED or len(exported) >= 1000:
                    raise ValueError('Снимок превысил 32 МиБ или 1000 файлов.')
                bundle.writestr('AGENTS.md', rules)
                exported.insert(0, 'AGENTS.md')
            bundle.writestr('00_ПРОВЕРЬ_ПЕРЕД_ОТПРАВКОЙ.txt',
                            'Снимок текста проекта. Проверь состав и отправь ZIP одним сообщением.\n'
                            'Старт для чата: прочитай AGENTS.md и документы в Docs. При задаче приступи к ней.\n'
                            'Если отправлен только архив, спроси «Какую задачу берём дальше?».\n\n'
                            + '\n'.join(exported)
                            + ('\n\nНе включено:\n' + '\n'.join(skipped) if skipped else ''))
        if snapshot_signature(root) != signature:
            raise SnapshotChanged('Файлы проекта меняются. Дождись сохранения.')
        journal_update(root, contents)
        light = build_light(root, contents, skipped, {item[0]: item[2] for item in signature}).encode('utf-8')
        os.replace(temp, path)
        atomic(path.with_name(LIGHT_NAME), light)
    finally:
        temp.unlink(missing_ok=True)
    return path


LIST_MARK = re.compile(r'^\s*(?:[-*•]|\d+[.)])\s+')
BUNDLE = re.compile(r'^[ \t]*=== FILE: (.+?) ===[ \t]*\n(.*?)\n[ \t]*=== END FILE ===[ \t]*$', re.M | re.S)


def parse_bundle(text):
    """Text blocks `=== FILE: path === ... === END FILE ===` copied from any chat."""
    files = {}
    for match in BUNDLE.finditer(text.replace('\r\n', '\n')):
        name = match.group(1).strip().strip('`').replace('\\', '/')
        lines = match.group(2).split('\n')
        if lines and lines[0].lstrip().startswith('```'):
            lines = lines[1:]
        if lines and lines[-1].strip() == '```':
            lines = lines[:-1]
        if name in files:
            raise ValueError(f'Файл указан дважды: {name}')
        files[name] = ('\n'.join(lines) + '\n').encode('utf-8')
    if not files:
        raise ValueError('В буфере нет блоков «=== FILE: путь === ... === END FILE ===».')
    return files


def bundle_zip(files):
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as package:
        package.writestr(MANIFEST, json.dumps(dict(schema=1, files=list(files), run=[], build=False), ensure_ascii=False))
        for name, data in files.items():
            package.writestr(name, data)
    return output.getvalue()


def request_names(requested):
    names = []
    for line in re.split(r'[\n,;]+', requested):
        name = LIST_MARK.sub('', line).strip().strip('`"\'').replace('\\', '/')
        if name and name not in names:
            names.append(name)
    return names


def large_files(root, requested):
    """Whole-file requests for big files: [(name, bytes)]. Fragments are not counted."""
    result = []
    for name in request_names(requested):
        path_name, selector = split_selector(name)
        if selector:
            continue
        try:
            data = current(target(root, relative(path_name)))
        except (ValueError, OSError):
            continue
        if data is not None and len(data) >= LARGE_FILE:
            result.append((path_name, len(data)))
    return result


def bundle_text(root, requested):
    """Collect files or fragments named in a chat reply into one pasteable text. Returns (text, problems)."""
    parts, problems = [], []
    for name in request_names(requested):
        try:
            path_name, selector = split_selector(name)
            if path_name.endswith('/') and len(path_name) > 1:
                if not dir_ok(root, path_name):
                    raise ValueError('такой папки нет в проекте')
                parts.append(f'=== MAP: {path_name} ===\n{directory_map(root, path_name)}\n=== END MAP ===')
                continue
            path = relative(path_name)
            data = current(target(root, path))
            if data is None:
                raise ValueError('файла нет')
            if selector and selector.lower() in MAP_WORDS:
                items = outline(path.as_posix(), data, 400)
                if not items:
                    raise ValueError('для этого типа файла карты функций нет, проси строки')
                parts.append(f'=== MAP: {path.as_posix()} ===\n' + '\n'.join(items) + '\n=== END MAP ===')
                continue
            if len(data) > SNAPSHOT_FILE_LIMIT and not selector or b'\0' in data:
                raise ValueError('слишком большой или бинарный, проси фрагмент')
            if selector:
                start, end, body = select_fragment(path, data, selector)
                if SENSITIVE.search(body.encode('utf-8')):
                    raise ValueError('в фрагменте похоже на секрет, не выдаю')
                parts.append(f'=== PART: {path.as_posix()} строки {start}-{end} ===\n{body}\n=== END PART ===')
                continue
            if SENSITIVE.search(data):
                raise ValueError('похоже на секрет, не выдаю')
            parts.append(f'=== FILE: {path.as_posix()} ===\n{data.decode("utf-8-sig").rstrip(chr(10))}\n=== END FILE ===')
        except (ValueError, UnicodeError, OSError) as error:
            problems.append(f'{name}: {error}')
    return '\n\n'.join(parts), problems

@contextlib.contextmanager
def exclusive(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as file:
        if file.tell() == 0:
            file.write(b'0')
            file.flush()
        file.seek(0)
        windows = os.name == 'nt'
        if windows:
            import msvcrt
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            if windows:
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(file, fcntl.LOCK_UN)


def receipt_path(root, fingerprint):
    return metadata(root) / 'Квитанции' / (fingerprint + '.json')


def process(root, candidate, outbox=None, engine=None, approved=None, archive_download=False, baseline=None):
    raw = read_candidate(candidate)
    fingerprint = digest(raw)
    receipt = receipt_path(root, digest((candidate.name.casefold() + "\0" + fingerprint).encode()))
    if receipt.is_file():
        return 'ALREADY', None
    identifier = job_id()
    label = f'Файл: {candidate.name}'
    try:
        payload, scripts, build = unpack(candidate.name, raw)
        if not auto_allowed(payload, scripts, build) and approved != fingerprint:
            return 'REVIEW', None
        if build and matches_editor():
            return 'WAITING', None
        if baseline is not None:
            current_base = {path.as_posix(): path_hash(current(target(root, path))) for path in payload}
            if baseline != current_base:
                path = report(root, outbox, identifier, [label, 'Файлы проекта изменились после просмотра. Открой ZIP заново.'], 'FAILED')
                return 'FAILED', path
        commands = [command_build(root, engine)] if build else []
        commands.extend([sys.executable, str(target(root, script))] for script in scripts)
        report_lines = [label, f'SHA-256: {fingerprint}', *(p.as_posix() for p in payload)]
        folder = install_files(root, payload, identifier)
        try:
            snapshot(root)
        except (OSError, ValueError):
            pass  # карта обновится при следующем запуске, если сейчас не выйдет
        put_json(receipt, {'job':identifier, 'status':'INSTALLED', 'file':candidate.name})
        if commands:
            if any(current(target(root, script)) != payload[script] for script in scripts):
                raise ValueError('Содержимое скрипта изменилось после установки.')
            run_jobs(commands, root, identifier)
        if archive_download:
            try:
                atomic(folder / 'Входящий файл' / candidate.name, raw)
                if digest(read_candidate(candidate)) == fingerprint:
                    candidate.unlink()
            except (OSError, ValueError) as error:
                report_lines.append(f'Сортировка завершена. Исходник остался в Загрузках: {error}')
        path = report(root, outbox, identifier, report_lines, 'FINISHED')
        put_json(receipt, {'job':identifier, 'status':'FINISHED', 'file':candidate.name})
        return 'FINISHED', path
    except (OSError, ValueError, RuntimeError, UnicodeError, zipfile.BadZipFile, subprocess.SubprocessError) as error:
        path = report(root, outbox, identifier, [label, str(error)], 'FAILED')
        put_json(receipt, {'job':identifier, 'status':'FAILED', 'file':candidate.name})
        return 'FAILED', path
