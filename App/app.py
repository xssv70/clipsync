"""Windows installer, control panel and background worker."""
import argparse
from dataclasses import dataclass
import difflib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import zipfile
from uuid import uuid4

import core
import ui_theme

RUN_KEY = r'Software\Microsoft\Windows\CurrentVersion\Run'
RUN_NAME = 'PomoshnikDesktop'
CONFIG = 'settings.json'
STATUS = 'status.json'
SNAPSHOT_STATUS = 'snapshot_status.json'
INSTALL_DIR = Path(os.environ.get('LOCALAPPDATA', Path.home() / '.local' / 'share')) / RUN_NAME
HERE = Path(__file__).resolve().parent
SNAPSHOT_QUIET_SECONDS = 4.0
SNAPSHOT_RETRY_SECONDS = 8.0


@dataclass(frozen=True)
class Settings:
    project: Path
    downloads: Path
    exchange: Path | None
    engine: Path | None

    @classmethod
    def create(cls, project, downloads, exchange=None, engine=None):
        project, downloads = Path(project).resolve(), Path(downloads).resolve()
        exchange = Path(exchange).resolve() if exchange else None
        engine = Path(engine).resolve() if engine else None
        locations = [project, downloads] + ([exchange] if exchange else [])
        if any(not item.is_dir() or item == item.parent for item in locations):
            raise ValueError('Выбери существующие папки проекта, загрузок и обмена.')
        for index, left in enumerate(locations):
            for right in locations[index + 1:]:
                if left.is_relative_to(right) or right.is_relative_to(left):
                    raise ValueError('Проект, загрузки и папка обмена должны быть отдельными деревьями.')
        return cls(project, downloads, exchange, engine)

    @classmethod
    def read(cls, install_dir):
        return cls.create(**core.read_json(install_dir / CONFIG))

    def save(self, install_dir):
        data = {name: str(value) if value is not None else None for name, value in vars(self).items()}
        if self.exchange:
            for name in ('inbox', 'outbox'):
                path = self.exchange / name
                if core.reparse(path):
                    raise ValueError(f'Папка обмена перенаправлена: {path}')
                path.mkdir(exist_ok=True)
        core.put_json(install_dir / CONFIG, data)

    def outbox(self):
        folder = self.exchange / 'outbox' if self.exchange else None
        return folder if folder and not core.reparse(folder) else None


def downloads_default():
    if os.name == 'nt':
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r'Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders') as key:
            try:
                configured = winreg.QueryValueEx(key, '{374DE290-123F-4565-9164-39C4925E467B}')[0]
            except FileNotFoundError:
                configured = None
        if configured:
            path = Path(os.path.expandvars(configured))
            if path.is_dir():
                return path
    return Path.home() / 'Downloads'


def worker_command(install_dir):
    executable = Path(sys.executable)
    if executable.name.lower() == 'python.exe' and executable.with_name('pythonw.exe').is_file():
        executable = executable.with_name('pythonw.exe')
    return [str(executable), str(Path(__file__).resolve()), 'watch', '--install-dir', str(install_dir)]


def startup_enabled():
    if os.name != 'nt':
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, RUN_NAME)
            return True
    except OSError:
        return False


def set_startup(install_dir, enabled):
    if os.name != 'nt':
        if enabled:
            raise RuntimeError('Автозапуск поддерживается в Windows.')
        return
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        if enabled:
            command = subprocess.list2cmdline(worker_command(install_dir))
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, command)
        else:
            try:
                winreg.DeleteValue(key, RUN_NAME)
            except FileNotFoundError:
                pass


def launcher_text(exe, install_dir):
    def q(text):
        return '""' + str(text) + '""'
    command = ' '.join([q(exe), '-X utf8', q(install_dir / 'app.py'), 'gui', '--install-dir', q(install_dir)])
    return ('Set shell = CreateObject("WScript.Shell")\r\n'
            f'shell.Run "{command}", 0, False\r\n')


def desktop_folder():
    if os.name == 'nt':
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r'Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders') as key:
            try:
                path = Path(os.path.expandvars(winreg.QueryValueEx(key, 'Desktop')[0]))
                if path.is_dir():
                    return path
            except FileNotFoundError:
                pass
    return Path.home() / 'Desktop'


def desktop_shortcut(install_dir):
    """Основной ярлык с иконкой (Pomoshnik.lnk) создаёт Start.vbs;
    второй файл «Помощник.vbs» больше не создаём."""
    lnk_target = desktop_folder() / 'Pomoshnik.lnk'
    return str(lnk_target) if lnk_target.is_file() else ''


def setup(settings, install_dir, auto_start=False):
    install_dir.mkdir(parents=True, exist_ok=True)
    for item in (settings.project, settings.downloads, settings.exchange):
        if item and (install_dir.is_relative_to(item) or item.is_relative_to(install_dir)):
            raise ValueError('Папка программы должна храниться отдельно от проекта, загрузок и обмена.')
    settings.save(install_dir)
    for item in ('app.py', 'core.py', 'OPEN.cmd', 'ui_theme.py'):
        source = HERE / item
        destination = install_dir / item
        if source != destination:
            core.atomic(destination, source.read_bytes())
    if auto_start is not None:
        set_startup(install_dir, auto_start)


def update(install_dir, message, filename=STATUS):
    core.put_json(install_dir / filename, {'time':time.strftime('%H:%M:%S'), 'message':message})


def read_status(install_dir, filename=STATUS):
    path = install_dir / filename
    if not path.is_file():
        return 'Ожидание запуска.'
    data = core.read_json(path)
    return f'{data["time"]}  {data["message"]}'


def code_stamp(folder):
    try:
        return core.digest((folder / 'app.py').read_bytes() + (folder / 'core.py').read_bytes())[:12]
    except OSError:
        return ''


def worker_info(install_dir):
    try:
        data = core.read_json(install_dir / 'worker_info.json')
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def recover(project):
    backups = core.metadata(project) / 'Резервные копии'
    for record in sorted(backups.glob('*/' + core.PHASE_RECORD)):
        if core.read_json(record)['phase'] in {'writing', 'restoring'}:
            core.restore(project, record.parent, interrupted=True)


def enqueue(settings, install_dir, path, sha, baseline):
    if core.digest(core.read_candidate(path)) != sha:
        raise ValueError('Архив изменился. Открой его на просмотр ещё раз.')
    core.put_json(install_dir / 'approvals' / (core.job_id() + '.json'),
                  {'path': str(path), 'sha': sha, 'project': str(settings.project), 'baseline':baseline})


def process_approved(settings, install_dir, progress):
    for approval in sorted((install_dir / 'approvals').glob('*.json')):
        data = core.read_json(approval)
        candidate = Path(data['path'])
        if data['project'] != str(settings.project):
            approval.unlink()
            continue
        try:
            if core.digest(core.read_candidate(candidate)) != data['sha']:
                raise ValueError('После подтверждения файл изменился.')
            result, report = core.process(settings.project, candidate, settings.outbox(), settings.engine,
                                          approved=data['sha'], archive_download=candidate.parent == settings.downloads,
                                          baseline=data['baseline'])
            cleanup_note = ''
            if result == 'FINISHED':
                project_key = str(settings.project.resolve())
                mode = cleanup_mode(install_dir, 'local', project_key, 'manual')
                count, _ = core.backup_summary(settings.project)
                if count > core.BACKUPS_KEEP and mode == 'auto':
                    try:
                        removed, freed, skipped = core.clean_backups(settings.project)
                        cleanup_note = (
                            f' · локальная очистка: удалено {removed}, '
                            f'освобождено {core.size_text(freed)}'
                        )
                    except (OSError, ValueError) as error:
                        cleanup_note = f' · локальная очистка не выполнена: {error}'
                elif count > core.BACKUPS_KEEP and mode == 'confirm':
                    request_dir = install_dir / 'cleanup_requests'
                    request_dir.mkdir(parents=True, exist_ok=True)
                    core.put_json(
                        request_dir / f'{core.job_id()}.json',
                        {'project': project_key, 'candidate': candidate.name}
                    )
                    cleanup_note = ' · ожидает подтверждения очистки локальных копий'
            if result in {'WAITING', 'REVIEW'}:
                progress('Пакет в очереди. Для сборки закрой Unreal Editor.' if result == 'WAITING'
                         else 'Пакет ждёт подтверждения.')
                continue
            progress(f'{candidate.name} — {result}' + (f' · {report.name}' if report else '') + cleanup_note)
        except (OSError, ValueError) as error:
            progress(f'{candidate.name} — FAILED · {error}')
        approval.unlink()


def incoming(settings):
    folders = [(settings.downloads, True)]
    if settings.exchange:
        folders.append((settings.exchange / 'inbox', False))
    for folder, local in folders:
        if core.reparse(folder) or not folder.is_dir():
            continue
        for file in sorted(folder.iterdir()):
            if core.recognized(file.name) and not core.reparse(file) and file.is_file():
                yield file, local


def scan(settings, install_dir, last, seen, progress):
    process_approved(settings, install_dir, progress)
    now = {}
    for candidate, local in incoming(settings):
        try:
            stat = candidate.stat()
            stamp = (stat.st_size, stat.st_mtime_ns)
            now[candidate] = stamp
            if last.get(candidate) != stamp or seen.get(candidate) == stamp:
                continue
            result, report = core.process(settings.project, candidate, settings.outbox(), settings.engine,
                                          archive_download=local)
            seen[candidate] = stamp
            if result == 'REVIEW':
                progress(f'{candidate.name} ждёт просмотра и подтверждения.')
            elif result != 'ALREADY':
                progress(f'{candidate.name} — {result}' + (f' · {report.name}' if report else ''))
        except (OSError, ValueError) as error:
            progress(f'{candidate.name} — FAILED · {error}')
    for candidate in set(seen) - set(now):
        seen.pop(candidate, None)
    return now


class AutoSnapshot:
    def __init__(self):
        self.observed = None
        self.written = None
        self.ready_at = 0.0
        self.last_error = None

    def tick(self, project, progress):
        now = time.monotonic()
        try:
            signature = core.snapshot_signature(project)
            if signature != self.observed:
                self.observed = signature
                self.ready_at = now + SNAPSHOT_QUIET_SECONDS
            if now < self.ready_at:
                return
            existing = core.metadata(project) / core.SNAPSHOT_NAME
            if signature == self.written and existing.is_file():
                self.last_error = None
                return
            core.snapshot(project, signature)
            self.written = signature
            self.last_error = None
            progress('Снимок для нового чата обновлён.')
        except (OSError, ValueError, RuntimeError) as error:
            self.ready_at = now + SNAPSHOT_RETRY_SECONDS
            message = 'Снимок для чата ждёт повторной попытки: ' + str(error)
            if message != self.last_error:
                progress(message)
                self.last_error = message


def watch(install_dir):
    if worker_running(install_dir):
        return
    try:
        with core.exclusive(install_dir / 'worker.lock'):
            (install_dir / 'stop').unlink(missing_ok=True)
            settings = Settings.read(install_dir)
            core.put_json(install_dir / 'worker_info.json', {'project': str(settings.project), 'code': code_stamp(install_dir)})
            last, seen = {}, {}
            snapshots = AutoSnapshot()
            with core.exclusive(install_dir / 'operations.lock'):
                recover(settings.project)
            def scan_progress(message):
                lang = read_ui(install_dir).get('lang', 'ru')
                if message.endswith(' ждёт просмотра и подтверждения.'):
                    name = message[:-len(' ждёт просмотра и подтверждения.')]
                    message = ui_theme.t(lang, 'worker_waiting_review').format(name=name)
                update(install_dir, message)

            def snap_progress(message):
                lang = read_ui(install_dir).get('lang', 'ru')
                if message == 'Снимок для нового чата обновлён.':
                    message = ui_theme.t(lang, 'worker_snapshot_updated')
                elif message.startswith('Снимок для чата ждёт повторной попытки: '):
                    message = ui_theme.t(lang, 'worker_snapshot_retry').format(
                        error=message.split(': ', 1)[1]
                    )
                update(install_dir, message, SNAPSHOT_STATUS)

            update(install_dir, ui_theme.t(read_ui(install_dir).get('lang', 'ru'), 'worker_watching'))
            while not (install_dir / 'stop').exists():
                try:
                    with core.exclusive(install_dir / 'operations.lock'):
                        last = scan(settings, install_dir, last, seen, scan_progress)
                        snapshots.tick(settings.project, snap_progress)
                except OSError:
                    pass
                time.sleep(2)
            (install_dir / 'stop').unlink(missing_ok=True)
            update(install_dir, ui_theme.t(read_ui(install_dir).get('lang', 'ru'), 'worker_stopped'))
    except (OSError, ValueError, RuntimeError) as error:
        if not worker_running(install_dir):
            update(install_dir, f'FAILED · {error}')


def worker_running(install_dir):
    try:
        with core.exclusive(install_dir / 'worker.lock'):
            return False
    except OSError:
        return True


def start_worker(install_dir):
    if not worker_running(install_dir):
        (install_dir / 'stop').unlink(missing_ok=True)
        error_log = open(install_dir / 'worker_errors.log', 'ab')
        return subprocess.Popen(worker_command(install_dir), stdin=subprocess.DEVNULL, stdout=error_log,
                                stderr=error_log, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))


def stop_worker(install_dir):
    if worker_running(install_dir):
        core.atomic(install_dir / 'stop', b'1')
        return True
    return False


def preview(settings, candidate, lang='ru'):
    raw = core.read_candidate(candidate)
    payload, scripts, build = core.unpack(candidate.name, raw)
    summary = [
        ui_theme.t(lang, 'pc_summary_archive').format(name=candidate.name),
        ui_theme.t(lang, 'pc_summary_project').format(project=settings.project),
        f'SHA-256: {core.digest(raw)}',
    ]
    if build:
        summary.append(ui_theme.t(lang, 'pc_summary_build'))
    if scripts:
        summary.extend(['Будут запущены Python-скрипты с правами пользователя:', *(path.as_posix() for path in scripts)])
    baseline = {}
    for path, replacement in payload.items():
        old = core.current(core.target(settings.project, path))
        baseline[path.as_posix()] = core.path_hash(old)
        before = (old or b'').decode('utf-8-sig', errors='replace').splitlines(keepends=True)
        after = replacement.decode('utf-8-sig').splitlines(keepends=True)
        summary.append(f'\n{path.as_posix()}')
        if path in scripts:
            summary.extend(after)
        else:
            summary.extend(difflib.unified_diff(before, after, fromfile='было', tofile='станет'))
    return core.digest(raw), '\n'.join(line.rstrip('\n') for line in summary), baseline


def demo(settings):
    name = f'HELPER_PROBA_{time.strftime("%H%M%S")}_{uuid4().hex[:4]}.txt'
    path = settings.downloads / name
    core.atomic(path, 'Проба сортировки. Найди этот файл в папке Docs проекта.\n'.encode())

    return (
        f'Проба создана:\n{path}\n\n'
        'Проверка выполняется автоматически.\n'
        'Помощник должен обработать этот файл и переместить его '
        'в папку Docs выбранного проекта:\n'
        f'{settings.project / "Docs"}\n\n'
        'Проверьте папку Docs проекта. В ней должен появиться файл проверки.'
    )


def undo_last(settings):
    history = core.metadata(settings.project) / 'Резервные копии'
    for record_path in sorted(history.glob('*/' + core.PHASE_RECORD),
                              key=lambda path: path.stat().st_mtime_ns, reverse=True):
        record = core.read_json(record_path)
        if record['phase'] == 'installed' and record['changes']:
            core.restore(settings.project, record_path.parent)
            return record_path.parent.name
    raise ValueError('Нет установленных файлов для отката.')


def open_folder(path):
    path.mkdir(parents=True, exist_ok=True)
    os.startfile(path)


def clipboard_sequence():
    """Windows counter that grows on every copy, even of identical text. None elsewhere."""
    try:
        import ctypes
        return int(ctypes.windll.user32.GetClipboardSequenceNumber())
    except (AttributeError, OSError, ImportError, ValueError):
        return None


BUILD = 'v3.0'
_clip_broken = [False]


def clipboard_text():
    """Текст буфера прямо из Windows: Tk после собственной записи может отдавать устаревшее содержимое.
    '' = пусто или буфер занят (повторить), None = способ недоступен (читать через Tk)."""
    if os.name != 'nt' or _clip_broken[0]:
        return None
    import ctypes
    try:
        from ctypes import wintypes
        user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.OpenClipboard.restype = wintypes.BOOL
        user32.GetClipboardData.argtypes = [wintypes.UINT]
        user32.GetClipboardData.restype = wintypes.HANDLE
        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        if not user32.OpenClipboard(None):
            return ''
        try:
            handle = user32.GetClipboardData(13)
            pointer = kernel32.GlobalLock(handle) if handle else None
            if not pointer:
                return ''
            try:
                return ctypes.wstring_at(pointer)
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()
    except (AttributeError, OSError, ValueError, ImportError, ctypes.ArgumentError):
        _clip_broken[0] = True
        return None


def log_error(install_dir):
    import traceback
    try:
        with (install_dir / 'gui_errors.log').open('a', encoding='utf-8') as handle:
            handle.write(time.strftime('%Y-%m-%d %H:%M:%S') + '\n' + traceback.format_exc() + '\n')
    except OSError:
        pass


def open_file(path):
    if not path.is_file():
        raise ValueError('Файла ещё нет. Сохрани настройки и подожди несколько секунд.')
    try:
        subprocess.Popen(['notepad.exe', str(path)])
    except OSError:
        os.startfile(path)


UI_FILE = 'ui.json'
CHAT_SITES = ['https://claude.ai/new', 'https://manus.im/', 'https://chatgpt.com/']


def read_ui(install_dir):
    try:
        data = core.read_json(install_dir / UI_FILE)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


CLEANUP_MODES = {'auto', 'confirm', 'manual'}


def cleanup_mode(install_dir, scope, key, default):
    settings = read_ui(install_dir)
    modes = settings.get('cleanup_modes', {})
    values = modes.get(scope, {}) if isinstance(modes, dict) else {}
    value = values.get(key, default) if isinstance(values, dict) else default
    return value if value in CLEANUP_MODES else default


def save_cleanup_mode(install_dir, scope, key, value):
    if value not in CLEANUP_MODES:
        raise ValueError('Неизвестный режим очистки.')
    settings = read_ui(install_dir)
    modes = settings.get('cleanup_modes', {})
    if not isinstance(modes, dict):
        modes = {}
    values = modes.get(scope, {})
    if not isinstance(values, dict):
        values = {}
    values[key] = value
    modes[scope] = values
    settings['cleanup_modes'] = modes
    core.put_json(install_dir / UI_FILE, settings)


def center_window(window, parent=None):
    try:
        if not window.winfo_exists():
            return
        anchor = parent
        if anchor is None:
            parent_name = window.winfo_parent()
            anchor = window.nametowidget(parent_name) if parent_name else None
        window.update_idletasks()
        size_part = str(window.geometry() or '').split('+', 1)[0].split('-', 1)[0]
        geom_w = geom_h = 0
        if 'x' in size_part:
            parts = size_part.split('x', 1)
            if parts[0].isdigit() and parts[1].isdigit():
                geom_w, geom_h = int(parts[0]), int(parts[1])
        min_w, min_h = window.minsize()
        w = max(window.winfo_width(), window.winfo_reqwidth(), min_w, geom_w, 240)
        h = max(window.winfo_height(), window.winfo_reqheight(), min_h, geom_h, 120)
        sw = window.winfo_screenwidth()
        sh = window.winfo_screenheight()
        if anchor is not None and anchor.winfo_exists():
            anchor.update_idletasks()
            aw = anchor.winfo_width()
            ah = anchor.winfo_height()
            if aw > 1 and ah > 1:
                ax = anchor.winfo_x()
                ay = anchor.winfo_y()
                x = ax + (aw - w) // 2
                y = ay + (ah - h) // 2
                if 0 <= ax < sw and 0 <= ay < sh:
                    x = max(8, min(x, max(8, sw - w - 8)))
                    y = max(8, min(y, max(8, sh - h - 48)))
            else:
                x = max(8, (sw - w) // 2)
                y = max(8, (sh - h - 48) // 2)
        else:
            x = max(8, (sw - w) // 2)
            y = max(8, (sh - h - 48) // 2)
        window.geometry(f'+{x}+{y}')
    except Exception:
        pass


def choose_cleanup_mode(root, tk, ttk, current):
    def ctr(key):
        return ui_theme.t(ui_theme.CURRENT_LANG, key)

    top = tk.Toplevel(root)
    top.title(ctr('cleanup_win_title'))
    top.configure(bg=ui_theme.CURRENT_PALETTE['bg'])
    top.transient(root)
    top.resizable(False, False)
    value = tk.StringVar(value=current)
    ttk.Label(top, text=ctr('cleanup_ask_lbl')).pack(
        anchor='w', padx=12, pady=(12, 6)
    )
    for mode, label in (
        ('auto', ctr('cleanup_opt_auto')),
        ('confirm', ctr('cleanup_opt_confirm')),
        ('manual', ctr('cleanup_opt_manual')),
    ):
        ttk.Radiobutton(top, text=label, variable=value, value=mode).pack(
            anchor='w', padx=12, pady=3
        )
    result = []

    def accept():
        result.append(value.get())
        top.destroy()

    buttons = ttk.Frame(top)
    buttons.pack(fill='x', padx=12, pady=12)
    ttk.Button(buttons, text=ctr('cleanup_btn_save'), command=accept).pack(side='left')
    ttk.Button(buttons, text=ctr('btn_cancel'), command=top.destroy).pack(side='right')
    if root.state() == 'iconic':
        root.deiconify()
    center_window(top, root)
    top.after_idle(lambda: center_window(top, root))
    top.grab_set()
    root.wait_window(top)
    return result[0] if result else None


def show_productivity(root, tk, ttk, front, lines):
    def ptr(key):
        return ui_theme.t(ui_theme.CURRENT_LANG, key)

    p = ui_theme.CURRENT_PALETTE
    top = tk.Toplevel(root)
    top.title(ptr('prod_win_title'))
    top.configure(bg=p['bg'])
    front(top)
    ttk.Label(top, text=ptr('prod_banner'), font=('Segoe UI', 11, 'bold'), foreground=p['clock_fg']).pack(anchor='w', padx=16, pady=(14, 4))
    ttk.Label(top, text='\n'.join(lines), justify='left', font=('Segoe UI', 10)).pack(anchor='w', padx=16, pady=(0, 10))
    ttk.Button(top, text=ptr('prod_btn_close'), command=top.destroy).pack(pady=(0, 14))
    return top

SOUNDS = {'ok': 'Windows Exclamation.wav', 'warn': 'Windows Notify System Generic.wav'}


def play_sound(level):
    # Короткий системный звук из папки Windows\Media; не блокирует окно.
    # Нет файла или не Windows: возвращает False, и вызывающий делает обычный сигнал.
    try:
        import winsound
        path = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'Media' / SOUNDS[level]
        if path.is_file():
            winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC)
            return True
    except (ImportError, RuntimeError, KeyError, OSError):
        pass
    return False

    
def ask_text(title, prompt, parent):
    from tkinter import simpledialog
    return simpledialog.askstring(title, prompt, parent=parent)


def vps_rules_window(root, tk, ttk, front, install_dir, name, after):
    """Правила сервера: «боевой», свои исключения при отправке и таблица перезапуска."""
    def rtr(key):
        return ui_theme.t(ui_theme.CURRENT_LANG, key)

    servers = core.load_servers(install_dir)
    item = servers[name]
    p = ui_theme.CURRENT_PALETTE
    top = tk.Toplevel(root)
    top.title(rtr('rules_win_title').format(name=name))
    top.configure(bg=p['bg'])
    top.minsize(640, 560)
    front(top)
    prod = tk.BooleanVar(value=bool(item.get('prod')))
    message = tk.StringVar()
    ttk.Label(top, text=rtr('rules_banner').format(name=name), font=('Segoe UI', 11, 'bold'), foreground=p['clock_fg']).pack(anchor='w', padx=14, pady=(12, 4))
    ttk.Checkbutton(top, text=rtr('rules_chk_prod'), variable=prod).pack(anchor='w', padx=14)
    ttk.Label(top, text=rtr('rules_lbl_exclude'), wraplength=600, justify='left').pack(anchor='w', padx=14, pady=(10, 2))
    exclude_box = tk.Text(
        top, height=6, font=('Consolas', 10),
        bg=p['entry_bg'], fg=p['entry_fg'], insertbackground=p['fg'],
        relief='flat', highlightthickness=1, highlightbackground=p['card_border'],
    )
    exclude_box.insert('1.0', '\n'.join(item.get('exclude', [])))
    exclude_box.pack(fill='x', padx=14)
    ttk.Label(top, text=rtr('rules_lbl_restart'), wraplength=600, justify='left').pack(anchor='w', padx=14, pady=(10, 2))
    rules_box = tk.Text(
        top, height=9, font=('Consolas', 10),
        bg=p['entry_bg'], fg=p['entry_fg'], insertbackground=p['fg'],
        relief='flat', highlightthickness=1, highlightbackground=p['card_border'],
    )
    rules_box.insert('1.0', core.format_restart_rules(item.get('restart', [])))
    rules_box.pack(fill='x', padx=14)
    ttk.Label(top, textvariable=message, foreground=p['vps_err_fg'], wraplength=600, justify='left').pack(anchor='w', padx=14, pady=(6, 0))

    def save():
        try:
            profile = core.check_profile(dict(
                item, prod=bool(prod.get()),
                exclude=[line.strip() for line in exclude_box.get('1.0', 'end').split('\n') if line.strip()],
                restart=core.parse_restart_rules(rules_box.get('1.0', 'end'))))
            if not profile.get('prod'):
                profile.pop('prod', None)
            servers[name] = profile
            core.save_servers(install_dir, servers)
        except (ValueError, OSError) as error:
            message.set(rtr('rules_err_save').format(error=error))
            return
        after()
        top.destroy()

    buttons = ttk.Frame(top)
    buttons.pack(fill='x', padx=14, pady=12)
    ttk.Button(buttons, text=rtr('rules_btn_save'), command=save).pack(side='left')
    ttk.Button(buttons, text=rtr('btn_cancel'), command=top.destroy).pack(side='left', padx=8)
    return top


def vps_window(root, tk, ttk, messagebox, front, run_in_thread, install_dir, project_of, say, refresh, ask_text):
    """Окно «Отправка на VPS»: список изменённых файлов с датами, отправка после подтверждения, откат, перезапуск."""
    lang = read_ui(install_dir).get('lang', 'ru')

    def vtr(key):
        return ui_theme.t(lang, key)

    servers = core.load_servers(install_dir)
    if not servers:
        raise ValueError(vtr('vps_err_no_servers'))
    project = project_of()
    p = ui_theme.CURRENT_PALETTE
    top = tk.Toplevel(root)
    top.title(vtr('vps_win_title'))
    top.configure(bg=p['bg'])
    top.minsize(740, 640)
    front(top)
    busy, rows, newer_files = [False], [], set()
    names = list(servers)
    matched = core.project_servers(servers, project)
    initial_server = next(iter(matched), names[0])
    chosen = tk.StringVar(value=initial_server)
    where = tk.StringVar()
    cleanup_labels = {
        'auto': vtr('vps_cleanup_auto'),
        'confirm': vtr('vps_cleanup_confirm'),
        'manual': vtr('vps_cleanup_manual'),
    }
    cleanup_mode_value = tk.StringVar(
        value=cleanup_labels[cleanup_mode(install_dir, 'vps', initial_server, 'auto')]
    )

    def load_vps_cleanup_mode():
        mode = cleanup_mode(install_dir, 'vps', chosen.get(), 'auto')
        cleanup_mode_value.set(cleanup_labels[mode])

    def save_vps_cleanup_mode(event=None):
        selected = cleanup_mode_value.get()
        mode = next(key for key, label in cleanup_labels.items() if label == selected)
        save_cleanup_mode(install_dir, 'vps', chosen.get(), mode)
    danger = tk.StringVar()
    status = tk.StringVar(value=vtr('vps_status_comparing'))

    ttk.Label(top, text=vtr('vps_banner_title'), font=('Segoe UI', 11, 'bold'), foreground=p['clock_fg']).pack(anchor='w', padx=14, pady=(12, 2))
    head = ttk.Frame(top)
    head.pack(fill='x', padx=14)
    ttk.Label(head, text=vtr('vps_lbl_server')).pack(side='left')
    picker = ttk.Combobox(head, textvariable=chosen, values=names, state='readonly', width=16)
    picker.pack(side='left', padx=6)
    ttk.Label(head, textvariable=where, style='Muted.TLabel').pack(side='left')
    cleanup_row = ttk.Frame(top)
    cleanup_row.pack(anchor='w', padx=14, pady=(3, 2))
    ttk.Label(cleanup_row, text=vtr('vps_lbl_cleanup')).pack(side='left')
    cleanup_picker = ttk.Combobox(
        cleanup_row, textvariable=cleanup_mode_value,
        values=tuple(cleanup_labels.values()), state='readonly', width=20
    )
    cleanup_picker.pack(side='left', padx=(6, 0))
    cleanup_picker.bind('<<ComboboxSelected>>', save_vps_cleanup_mode)
    ttk.Label(top, textvariable=danger, foreground=p['vps_err_fg'], font=('Segoe UI', 9, 'bold'), wraplength=700, justify='left').pack(anchor='w', padx=14)
    ttk.Label(top, text=vtr('vps_lbl_diff_hint')).pack(anchor='w', padx=14, pady=(8, 2))
    frame = ttk.Frame(top)
    frame.pack(fill='both', expand=True, padx=14)
    listing = tk.Listbox(
        frame, selectmode='extended', height=9, exportselection=False,
        font=('Consolas', 9), activestyle='none',
        bg=p['entry_bg'], fg=p['entry_fg'],
        selectbackground=p['accent'], selectforeground='#FFFFFF',
        relief='flat', highlightthickness=1, highlightbackground=p['card_border'],
    )
    bar = ttk.Scrollbar(frame, command=listing.yview)
    listing.configure(yscrollcommand=bar.set)
    listing.pack(side='left', fill='both', expand=True)
    bar.pack(side='right', fill='y')
    ttk.Label(top, textvariable=status, wraplength=700, justify='left').pack(anchor='w', padx=14, pady=(6, 2))
    log = tk.Text(
        top, height=10, wrap='word', bg=p['entry_bg'], fg=p['entry_fg'],
        relief='flat', highlightthickness=1, highlightbackground=p['card_border'],
        font=('Segoe UI', 9), state='disabled',
    )
    log.tag_configure('ok', foreground=p['status_ok_fg'])
    log.tag_configure('bad', foreground=p['vps_err_fg'])
    log.pack(fill='x', padx=14, pady=(0, 6))

    def profile():
        return servers[chosen.get()]

    def show_where(*args):
        item = profile()
        where.set(vtr('vps_where_tpl').format(host=item['host'], path=item['path'] or vtr('vps_path_unset')))
        warnings = []
        if not core.server_matches_project(item, project):
            warnings.append(vtr('vps_warn_unlinked').format(name=item['name'], proj=project.name))
        if item.get('prod'):
            warnings.append(vtr('vps_warn_prod'))
        danger.set('\n'.join(warnings))

    def reload():
        servers.clear()
        servers.update(core.load_servers(install_dir))
        show_where()

    def report(lines):
        log.configure(state='normal')
        log.delete('1.0', 'end')
        for text, tag in lines:
            log.insert('end', text + '\n', tag)
        log.configure(state='disabled')

    def work(job, waiting):
        busy[0] = True
        status.set(waiting)
        try:
            outcome = run_in_thread(job)
        finally:
            busy[0] = False
        if isinstance(outcome, Exception):
            err_msg = vtr('vps_err_prefix').format(err=outcome)
            status.set(err_msg)
            report([(err_msg, 'bad')])
            return None
        return outcome

    def check():
        item = profile()

        def scan():
            changed, total = core.vps_compare(project, item)
            return changed, total, core.vps_dates(project, item, [rel for rel, kind in changed if kind == 'изменён'])

        found = work(scan, vtr('vps_status_scanning'))
        if found is None:
            return
        changed, total, dates = found
        picked_before = {rows[index][0] for index in listing.curselection()}
        known = {rel for rel, kind in rows}
        rows[:] = changed
        newer_files.clear()
        listing.delete(0, 'end')
        for index, (rel, kind) in enumerate(changed):
            local, remote = dates.get(rel, (None, None))
            newer = core.vps_newer(local, remote)
            kind_lbl = vtr('vps_kind_changed') if kind == 'изменён' else (vtr('vps_kind_new') if kind == 'новый' else kind)
            listing.insert(
                'end',
                vtr('vps_list_row').format(
                    rel=rel, kind=kind_lbl,
                    local=core.vps_when(local), remote=core.vps_when(remote),
                    newer=vtr('vps_newer_tag') if newer else '',
                ),
            )
            if newer:
                newer_files.add(rel)
                listing.itemconfig(index, foreground=p['vps_err_fg'])
            selected = rel in picked_before if rel in known else (kind == 'изменён' and not newer and not item.get('prod'))
            if selected:
                listing.selection_set(index)
        skipped = core.vps_state(project).get('skipped', [])
        report([(
            vtr('vps_log_skipped').format(
                count=len(skipped), items=', '.join(skipped[:12]), more=' …' if len(skipped) > 12 else ''
            ),
            ''
        )] if skipped else [])
        status.set(vtr('vps_status_summary').format(
            total=total,
            changed=len(changed),
            newer=vtr('vps_status_newer_part').format(count=len(newer_files)) if newer_files else '.',
            kept=vtr('vps_status_sel_kept') if picked_before else '',
        ))
        refresh()

    def cleanup_vps(item, count):
        candidates = work(lambda: core.vps_backup_candidates(item), vtr('vps_cleanup_listing'))
        if candidates is None:
            return None
        if not candidates:
            status.set(vtr('vps_cleanup_none'))
            return None
        choice = messagebox.askyesnocancel(
            vtr('vps_cleanup_title'),
            vtr('vps_cleanup_ask').format(name=item['name'], count=count, keep=core.VPS_KEEP),
            parent=top, default='no'
        )
        selected = None
        if choice is False:
            chooser = tk.Toplevel(top)
            chooser.title(vtr('vps_chooser_title'))
            chooser.configure(bg=p['bg'])
            chooser.transient(top)
            front(chooser)
            ttk.Label(chooser, text=vtr('vps_chooser_hint')).pack(anchor='w', padx=12, pady=(12, 6))
            choice_box = tk.Listbox(
                chooser, selectmode='extended', height=16, width=42, exportselection=False,
                bg=p['entry_bg'], fg=p['entry_fg'],
                selectbackground=p['accent'], selectforeground='#FFFFFF',
                relief='flat', highlightthickness=1, highlightbackground=p['card_border'],
            )
            for name in candidates:
                choice_box.insert('end', name)
            choice_box.pack(fill='both', expand=True, padx=12, pady=4)
            selection = [None]
            controls = ttk.Frame(chooser)
            controls.pack(fill='x', padx=12, pady=(4, 12))

            def accept_selection():
                indexes = choice_box.curselection()
                if not indexes:
                    messagebox.showwarning(vtr('vps_chooser_empty_title'), vtr('vps_chooser_empty_msg'), parent=chooser)
                    return
                selection[0] = [candidates[index] for index in indexes]
                chooser.destroy()

            ttk.Button(controls, text=vtr('vps_chooser_del'), command=accept_selection).pack(side='right')
            ttk.Button(controls, text=vtr('btn_cancel'), command=chooser.destroy).pack(side='right', padx=8)
            chooser.grab_set()
            root.wait_window(chooser)
            selected = selection[0]
            if selected is None:
                choice = None
        if choice is None:
            current = cleanup_mode(install_dir, 'vps', item['name'], 'auto')
            next_mode = choose_cleanup_mode(top, tk, ttk, current)
            if next_mode:
                save_cleanup_mode(install_dir, 'vps', item['name'], next_mode)
            return None
        waiting = vtr('vps_cleanup_wait_all') if selected is None else vtr('vps_cleanup_wait_sel')
        return work(lambda: core.vps_clean_backups(item, selected=selected), waiting)

    def send():
        picked = [rows[index][0] for index in listing.curselection()]
        if not picked:
            messagebox.showinfo(vtr('vps_win_title'), vtr('vps_send_pick_hint'), parent=top)
            return
        item = profile()
        folder = item['path'].rstrip('/')
        shown = '\n'.join('• ' + rel for rel in picked[:15]) + (
            vtr('vps_more_items').format(count=len(picked) - 15) if len(picked) > 15 else ''
        )
        older = [rel for rel in picked if rel in newer_files]
        older_block = (
            vtr('vps_send_older_warn').format(items='\n'.join('• ' + rel for rel in older[:10]))
            if older else ''
        )
        question = vtr('vps_send_question').format(
            count=len(picked), name=item['name'], host=item['host'],
            path=item['path'], shown=shown, older=older_block, folder=folder,
        )
        needs_confirm = bool(older) or bool(item.get('prod'))
        if needs_confirm and not messagebox.askyesno(
            vtr('vps_win_title'), question, parent=top, default='no'
        ):
            return
        if item.get('prod'):
            typed = ask_text(vtr('vps_prod_title'), vtr('vps_prod_prompt').format(name=item['name']), top)
            if (typed or '').strip() != item['name']:
                status.set(vtr('vps_prod_cancelled'))
                return

        def job():
            results = core.vps_send(project, item, picked)
            removed = []
            mode = cleanup_mode(install_dir, 'vps', item['name'], 'auto')
            if any(ok for _, ok, _ in results) and mode == 'auto':
                try:
                    removed = core.vps_clean_backups(item)
                except ValueError:
                    removed = []
            return results, removed

        outcome = work(job, vtr('vps_send_wait').format(count=len(picked)))
        if outcome is None:
            return
        results, removed = outcome
        good = [rel for rel, ok, _ in results if ok]
        mode = cleanup_mode(install_dir, 'vps', item['name'], 'auto')
        if good and mode == 'confirm':
            count = work(lambda: core.vps_backup_count(item), vtr('vps_count_wait'))
            if count is not None and count > core.VPS_KEEP:
                removed = cleanup_vps(item, count) or []
        lines = [(f'{"✓" if ok else "✗"} {rel}: {text}', 'ok' if ok else 'bad') for rel, ok, text in results]
        hint = core.vps_hint(good, item.get('restart', []))
        if hint:
            lines += [('', ''), (hint, '')]
        if removed:
            lines += [('', ''), (vtr('vps_removed_backups').format(count=len(removed), keep=core.VPS_KEEP), '')]
        check()
        report(lines)
        failed = len(results) - len(good)
        status.set(vtr('vps_send_done').format(
            good=len(good),
            tail=vtr('vps_send_done_err').format(failed=failed) if failed else vtr('vps_send_done_ok'),
        ))
        refresh()

    def rollback():
        item = profile()
        if not messagebox.askyesno(
            vtr('vps_rb_title'),
            vtr('vps_rb_ask').format(name=item['name'], path=item['path']),
            parent=top, default='no',
        ):
            return
        outcome = work(lambda: core.vps_rollback(project, item), vtr('vps_rb_wait'))
        if outcome is None:
            return
        stamp, results = outcome
        lines = [(f'{"✓" if ok else "✗"} {rel}: {text}', 'ok' if ok else 'bad') for rel, ok, text in results]
        hint = core.vps_hint([rel for rel, ok, _ in results if ok], item.get('restart', []), vtr('vps_rb_hint_prefix'))
        lines += [('', ''), (vtr('vps_rb_done_stamp').format(stamp=stamp), '')] + ([(hint, '')] if hint else [])
        check()
        report(lines)
        refresh()

    def restart():
        item = profile()
        files = core.vps_state(project).get('restart_files', [])
        plan = core.vps_restart_plan(files, item.get('restart', []))
        steps = [(action, name, why) for action, name, why in plan if action != 'заметка']
        notes = [vtr('vps_rs_note_item').format(name=name, why=', '.join(why)) for action, name, why in plan if action == 'заметка']
        if not steps:
            messagebox.showinfo(
                vtr('vps_rs_title'),
                vtr('vps_rs_none').format(
                    no_rules='' if item.get('restart') else vtr('vps_rs_no_rules_hint'),
                    notes=('\n\n' + '\n'.join(notes)) if notes else '',
                ),
                parent=top,
            )
            return
        commands = '\n'.join(
            f'{core.vps_action_text(action, name)}   ({vtr("vps_rs_reason").format(why=", ".join(why))})'
            for action, name, why in steps
        )
        if not messagebox.askyesno(
            vtr('vps_rs_ask_title'),
            vtr('vps_rs_ask').format(name=item['name'], commands=commands),
            parent=top, default='no',
        ):
            return
        results = work(lambda: [core.vps_restart(item, action, name) for action, name, why in steps], vtr('vps_rs_wait'))
        if results is None:
            return
        report([(('✓ ' if ok else '✗ ') + text, 'ok' if ok else 'bad') for ok, text in results] + [('', '')] + [(note, '') for note in notes])
        status.set(vtr('vps_rs_ok') if all(ok for ok, _ in results) else vtr('vps_rs_err'))

    def tidy():
        item = profile()
        found = work(lambda: core.vps_backup_count(item), vtr('vps_tidy_wait'))
        if found is None:
            return
        if found <= core.VPS_KEEP:
            status.set(vtr('vps_tidy_nothing').format(found=found, keep=core.VPS_KEEP))
            return
        removed = cleanup_vps(item, found)
        if removed is None:
            return
        report([(vtr('vps_tidy_log_title').format(count=len(removed)), 'ok')] + [(f'  {name}', '') for name in removed[:30]])
        status.set(vtr('vps_tidy_done').format(count=len(removed), keep=core.VPS_KEEP))

    def dismiss():
        picked = [rows[index][0] for index in listing.curselection()]
        if not picked:
            messagebox.showinfo(vtr('vps_btn_dismiss'), vtr('vps_dismiss_hint'), parent=top)
            return
        hidden = core.vps_dismiss(project, picked)
        picked_set = set(picked)
        kept = [(rel, kind) for rel, kind in rows if rel not in picked_set]
        for index in reversed(listing.curselection()):
            listing.delete(index)
        rows[:] = kept
        for rel in picked:
            newer_files.discard(rel)
        report([(
            vtr('vps_dismiss_log').format(
                count=hidden, items=', '.join(picked[:12]), more=' …' if len(picked) > 12 else ''
            ),
            '',
        )])
        status.set(vtr('vps_dismiss_status').format(count=hidden))
        refresh()

    def rules():
        vps_rules_window(root, tk, ttk, front, install_dir, chosen.get(), lambda: (reload(), refresh()))

    def idle(action):
        def wrapper(*args):
            if busy[0]:
                return
            try:
                action()
            except Exception as error:
                busy[0] = False
                status.set(vtr('vps_err_prefix').format(err=error))
        return wrapper

    def close():
        if not busy[0]:
            top.destroy()

    top.protocol('WM_DELETE_WINDOW', close)
    first = ttk.Frame(top)
    first.pack(fill='x', padx=14, pady=(0, 4))
    second = ttk.Frame(top)
    second.pack(fill='x', padx=14, pady=(0, 12))
    for text, action in ((vtr('vps_btn_check'), check), (vtr('vps_btn_send'), send), (vtr('vps_btn_dismiss'), dismiss), (vtr('vps_btn_restart'), restart)):
        ttk.Button(first, text=text, command=idle(action)).pack(side='left', padx=(0, 6))
    for text, action in ((vtr('vps_btn_rollback'), rollback), (vtr('vps_btn_tidy'), tidy), (vtr('vps_btn_rules'), rules)):
        ttk.Button(second, text=text, command=idle(action)).pack(side='left', padx=(0, 6))
    ttk.Button(second, text=vtr('vps_btn_close'), command=close).pack(side='right')
    picker.bind(
        '<<ComboboxSelected>>',
        lambda event: (show_where(), load_vps_cleanup_mode(), idle(check)())
    )
    show_where()
    if matched:
        top.after(300, idle(check))
    else:
        status.set(vtr('vps_unmatched_status').format(proj=project.name))
        report([
            (vtr('vps_unmatched_log1').format(proj=project.name), 'bad'),
            (vtr('vps_unmatched_log2'), ''),
        ])
    return top


TRANSFER_TEMPLATE_FILES = {
    'general': 'general.txt',
    'architect': 'architect.txt',
    'executor': 'executor.txt',
    'auditor': 'auditor.txt',
}

PREVIOUS_TRANSFER_TEMPLATES = {
    'general': (
        'ПЕРЕДАЧА: {проект}. ВЕТКА: {ветка}\n'
        'Работаем только в этой ветке, другие не трогай.\n\n'
        'СОСТОЯНИЕ И ТЕКУЩАЯ ЗАДАЧА\n{состояние}\n\n'
        'КАРТА ПРОЕКТА\n{карта}\n\n'
        'ЖУРНАЛ ИЗМЕНЕНИЙ\n{журнал_изменений}\n\n'
        'ДО И ПОСЛЕ\n{до_после}\n\n'
        'РЕЗУЛЬТАТЫ ЗАПУСКОВ\n{результаты_запусков}\n\n'
        'ПРАВИЛА ФОРМАТА\n{правила_формата}\n\n'
        'СВЯЗАННЫЕ СЕРВЕРЫ\n{серверы}\n\n'
        'Продолжай с указанного следующего шага.'
    ),
    'architect': (
        'РОЛЬ: Архитектор. ПРОЕКТ: {проект}. ВЕТКА: {ветка}\n'
        'Работаем только в этой ветке, другие не трогай.\n\n'
        'ЦЕЛЬ И СОСТОЯНИЕ\n{состояние}\n\n'
        'СДЕЛАНО / ПРЕДЛОЖЕНО, НО НЕ ПРИМЕНЕНО\n{журнал_изменений}\n\n'
        'ПРОВЕРЕНО / НЕ ПРОВЕРЕНО\n{результаты_запусков}\n\n'
        'СЛЕДУЮЩИЙ ШАГ\n{до_после}\n\n'
        'КАРТА ПРОЕКТА\n{карта}\n\n'
        'Не пиши код: составь задание исполнителю.'
    ),
    'executor': (
        'РОЛЬ: Исполнитель. ПРОЕКТ: {проект}. ВЕТКА: {ветка}\n'
        'Работаем только в этой ветке, другие не трогай.\n\n'
        'ТЕКУЩЕЕ ЗАДАНИЕ\n{состояние}\n\n'
        'ФАЙЛЫ, КОТОРЫЕ МОЖНО МЕНЯТЬ: не зафиксировано. Если список файлов не указан, '
        'запроси его у пользователя до правок.\n\n'
        'ПРАВИЛА ФОРМАТА\n{правила_формата}\n\n'
        'Решений об архитектуре не принимай. RUN выполняется на сервере только с подтверждением пользователя.\n'
        'КАРТА ПРОЕКТА\n{карта}\n\n'
        'ВЫПОЛНИ только согласованное задание и укажи результат проверки.'
    ),
    'auditor': (
        'РОЛЬ: Аудитор. ПРОЕКТ: {проект}. ВЕТКА: {ветка}\n'
        'Работаем только в этой ветке, другие не трогай.\n\n'
        'ЦЕЛЬ\n{состояние}\n\n'
        'КРИТЕРИЙ ГОТОВНОСТИ\nКритерий не задан: спроси у пользователя.\n\n'
        'ИЗМЕНЕНИЯ ДО / ПОСЛЕ\n{до_после}\n\n'
        'ПОСЛЕДНИЕ ЗАПИСИ ЖУРНАЛА (без отчёта исполнителя)\n{последние_записи}\n\n'
        'РЕЗУЛЬТАТЫ ЗАПУСКОВ\n{результаты_запусков}\n\n'
        'КАРТА ПРОЕКТА\n{карта}\n\n'
        'СЕРВЕРЫ\n{серверы}\n'
        'RUN только для чтения: === RUN: название | имя сервера до пояснения в скобках ===; команды по одной на строке.\n\n'
        'Ты ничего не меняешь, только читаешь и проверяешь. Для просмотра кода запроси свежие фрагменты '
        'в формате путь:функция, путь:120-180 или путь:карта.\n'
        'Ответь одним вариантом: принято / не принято / нужны исправления, с причиной.'
    ),
}


class _TransferTemplateValues(dict):
    def __missing__(self, key):
        return 'не зафиксировано'


def transfer_template_folder(install_dir):
    return Path(install_dir) / 'Templates'


ROLE_SKILL_FILES = {
    'architect': ('architect.core.txt', 'architect.archive.txt'),
    'executor': ('executor.core.txt', 'executor.archive.txt'),
    'auditor': ('auditor.core.txt', 'auditor.archive.txt'),
}

DEFAULT_ROLE_SKILLS = {
    'architect': (
        '- Не пиши код: реши, что менять, и составь задание исполнителю.\n'
        '- Не придумывай факты. Если данных нет, пиши «не зафиксировано» и спроси.\n'
        '- Разделяй: сделано / предложено / проверено / не проверено. Слова исполнителя проверкой не считай.\n'
        '- Задание делай маленьким: один шаг, список файлов, критерий готовности.\n'
        '- Решения предыдущих чатов не меняй без причины.\n'
        '- Работай одной темой за раз.\n'
    ),
    'executor': (
        '- Меняй только файлы из списка; других не трогай.\n'
        '- Большой файл целиком не запрашивай.\n'
        '- Не выдумывай уровни достоверности и результаты запусков.\n'
        '- В конце этапа запиши NOTE.\n'
        '- Секреты не пиши, только имена переменных.\n'
    ),
    'auditor': (
        '- Ты ничего не меняешь. Выводам исполнителя не доверяй, проверяй по файлам.\n'
        '- Фрагменты запрашивай в виде путь:функция; RUN — только чтение.\n'
        '- Не пиши «принято» без проверяемых данных; если не хватает, укажи, чего.\n'
        '- Сверяй цель, критерий, список файлов и ограничения; проверяй, не тронуты ли лишние файлы.\n'
        '- Различай: исполнитель сообщил / тесты прошли / проверено тобой.\n'
        '- Секреты не пиши.\n'
    ),
}


def role_skill_folder(install_dir):
    return transfer_template_folder(install_dir) / 'Skills'


def initialize_role_skills(install_dir, reset_cores=False):
    folder = role_skill_folder(install_dir)
    folder.mkdir(parents=True, exist_ok=True)
    for role, filenames in ROLE_SKILL_FILES.items():
        core_path = folder / filenames[0]
        archive_path = folder / filenames[1]
        if reset_cores or not core_path.exists():
            core_path.write_text(DEFAULT_ROLE_SKILLS[role], encoding='utf-8')
        if not archive_path.exists():
            archive_path.write_text('', encoding='utf-8')
    return folder


def load_role_skill_core(install_dir, role):
    folder = initialize_role_skills(install_dir)
    path = folder / ROLE_SKILL_FILES[role][0]
    try:
        return path.read_text(encoding='utf-8').strip()
    except (OSError, UnicodeError):
        return ''


def role_skill_size_summary(install_dir):
    folder = role_skill_folder(install_dir)

    def line_count(path):
        try:
            return len(path.read_text(encoding='utf-8').splitlines())
        except (OSError, UnicodeError):
            return 0

    labels = {
        'architect': 'Архитектор',
        'executor': 'Исполнитель',
        'auditor': 'Аудитор',
    }
    parts = []
    for role, filenames in ROLE_SKILL_FILES.items():
        core_count = line_count(folder / filenames[0])
        archive_count = line_count(folder / filenames[1])
        parts.append(f'{labels[role].lower()} {core_count}/{archive_count}')
    return 'Навыки, строк (ядро/архив): ' + ', '.join(parts)


def record_skill_template_fallback(project, role):
    labels = {
        'architect': 'архитектора',
        'executor': 'исполнителя',
        'auditor': 'аудитора',
    }
    note = (
        'В шаблоне нет {навык}, ядро добавлено в конец '
        f'({labels.get(role, role)})'
    )
    try:
        if any(note in line for _, line in core.journal_entries(project)):
            return
        path = core.journal_metadata(project) / core.JOURNAL
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a', encoding='utf-8', newline='\n') as stream:
            stream.write(
                f'- {time.strftime("%Y-%m-%d %H:%M")} {note}\n'
            )
    except (AttributeError, OSError, UnicodeError):
        pass


PROJECT_SKILLS_FOLDER = 'Навыки проекта'
PROJECT_SKILLS_LIMIT = 2


def project_skill_folder(project):
    return core.metadata(project) / PROJECT_SKILLS_FOLDER


def load_project_skills(project):
    """Навыки проекта для передачи: (текст блока, список замечаний)."""
    notes = []
    try:
        folder = project_skill_folder(project)
        folder.mkdir(parents=True, exist_ok=True)
        files = sorted(
            (
                item for item in folder.iterdir()
                if item.is_file() and item.suffix.casefold() == '.txt'
            ),
            key=lambda item: item.name.casefold(),
        )
    except (AttributeError, OSError):
        return '', notes
    parts = []
    for path in files:
        try:
            text = path.read_text(encoding='utf-8-sig').strip()
        except (OSError, UnicodeError):
            notes.append(f'Навык проекта «{path.stem}» не удалось прочитать.')
            continue
        if not text:
            continue
        if len(text.splitlines()) > 15 or len(text) > 1500:
            notes.append(
                f'Навык проекта «{path.stem}» длиннее 15 строк или 1500 знаков '
                'и не добавлен в передачу.'
            )
            continue
        if core.role_rule_weakens_security(text):
            notes.append(
                f'Навык проекта «{path.stem}» ослабляет защиту '
                '(подтверждения, проверки, секреты) и не добавлен в передачу.'
            )
            continue
        if len(parts) >= PROJECT_SKILLS_LIMIT:
            notes.append(
                f'Навык проекта «{path.stem}» не вошёл: в передачу идёт '
                f'не больше {PROJECT_SKILLS_LIMIT}.'
            )
            continue
        parts.append(f'[{path.stem}]\n{text}')
    return '\n\n'.join(parts), notes


def initialize_transfer_templates(install_dir, reset=False):
    folder = transfer_template_folder(install_dir)
    folder.mkdir(parents=True, exist_ok=True)
    for key, filename in TRANSFER_TEMPLATE_FILES.items():
        path = folder / filename
        write_default = reset or not path.exists()
        if path.exists() and not reset:
            try:
                existing = path.read_text(encoding='utf-8')
            except (OSError, UnicodeError):
                existing = None
            if existing in (
                PREVIOUS_TRANSFER_TEMPLATES[key],
                PREVIOUS_ROLE_TRANSFER_TEMPLATES[key],
            ):
                write_default = True
        if write_default:
            path.write_text(DEFAULT_TRANSFER_TEMPLATES[key], encoding='utf-8')
    return folder


def load_transfer_template(install_dir, key):
    path = transfer_template_folder(install_dir) / TRANSFER_TEMPLATE_FILES[key]
    try:
        text = path.read_text(encoding='utf-8')
        if not text.strip():
            raise ValueError('empty template')
        text.format_map(_TransferTemplateValues())
        return text, True
    except (OSError, UnicodeError, ValueError):
        return DEFAULT_TRANSFER_TEMPLATES[key], False


PREVIOUS_ROLE_TRANSFER_TEMPLATES = {
    'general': (
        'ПЕРЕДАЧА: {проект}. ВЕТКА: {ветка}\n'
        'Эта передача актуальнее твоей памяти; проект заново не изучай. '
        'Работаем только в этой ветке, другие не трогай.\n'
        '{предупреждение}\n\n'
        'СОСТОЯНИЕ ИЗ Docs/ПЕРЕДАЧА.md\n{состояние}\n\n'
        'ЦЕЛЬ: {цель}\nЗАДАНИЕ: {задание}\nКРИТЕРИЙ: {критерий}\n'
        'ФАЙЛЫ, КОТОРЫЕ МОЖНО МЕНЯТЬ:\n{файлы}\n'
        'ОГРАНИЧЕНИЯ: {ограничения}\nСЛЕДУЮЩИЙ ШАГ: {следующий_шаг}\n\n'
        'КАРТА ПРОЕКТА\n{карта}\n\n'
        'ПОСЛЕДНИЕ ЗАПИСИ И ИЗМЕНЁННЫЕ ФАЙЛЫ\n{журнал_изменений}\n\n'
        'ПРАВИЛА ФОРМАТА\n{правила_формата}\n\n'
        'СЕРВЕРЫ\n{серверы}\n\n'
        '{команда_в_конце}'
    ),
    'architect': (
        'РОЛЬ: Архитектор. ПРОЕКТ: {проект}. ВЕТКА: {ветка}\n'
        'Эта передача актуальнее твоей памяти; проект заново не изучай. '
        'Работаем только в этой ветке, другие не трогай.\n'
        '{предупреждение}\n\n'
        'ЦЕЛЬ: {цель}\nКРИТЕРИЙ ГОТОВНОСТИ: {критерий}\nОГРАНИЧЕНИЯ: {ограничения}\n\n'
        'СОСТОЯНИЕ ИЗ Docs/ПЕРЕДАЧА.md\n{состояние_архитектора}\n\n'
        'СДЕЛАНО (последние записи; сведения со слов исполнителя помечены как непроверенные)\n{журнал_изменений}\n\n'
        'ПРЕДЛОЖЕНО, НО НЕ ПРИМЕНЕНО\n{предложено_не_применено}\n\n'
        'ПРОВЕРЕНО\n{проверено}\nНЕ ПРОВЕРЕНО\n{не проверено}\n\n'
        'СЛЕДУЮЩИЙ ШАГ: {следующий_шаг}\n\n'
        'КРАТКАЯ КАРТА: только папки и файлы, по одной строке описания; функций нет.\n{карта}\n\n'
        'Секреты не пиши, только имена переменных. Не запрашивай БОЛЬШОЙ файл целиком.\n'
        'Не пиши код, составь задание исполнителю.\n'
        '{команда_в_конце}'
    ),
    'executor': (
        'РОЛЬ: Исполнитель. ПРОЕКТ: {проект}. ВЕТКА: {ветка}\n'
        'ЦЕЛЬ: {цель}\nЗАДАНИЕ: {задание}\nКРИТЕРИЙ ГОТОВНОСТИ: {критерий}\n'
        'ФАЙЛЫ, КОТОРЫЕ МОЖНО МЕНЯТЬ (по одному на строку): {файлы}\n'
        'ОГРАНИЧЕНИЯ: {ограничения}\nСЛЕДУЮЩИЙ ШАГ: {следующий_шаг}\n\n'
        'Эта передача актуальнее твоей памяти; проект заново не изучай. '
        'Работаем только в этой ветке, другие не трогай.\n'
        '{предупреждение}\n\n'
        'СОСТОЯНИЕ ПРОЕКТА ИЗ Docs/ПЕРЕДАЧА.md\n{состояние}\n\n'
        'ПРАВИЛА ФОРМАТА — ПОЛНЫЕ\n{правила_формата}\n\n'
        'РЕШЕНИЙ ОБ АРХИТЕКТУРЕ НЕ ПРИНИМАЙ.\n'
        '{карта}\n\n'
        'СЕРВЕРЫ\n{серверы}\n'
        '{команда_в_конце}'
    ),
    'auditor': (
        'РОЛЬ: Аудитор. ПРОЕКТ: {проект}. ВЕТКА: {ветка}\n'
        'Эта передача актуальнее твоей памяти; проект заново не изучай. '
        'Работаем только в этой ветке, другие не трогай.\n'
        '{предупреждение}\n\n'
        'ЦЕЛЬ: {цель}\nЗАДАНИЕ: {задание}\n'
        'КРИТЕРИЙ ГОТОВНОСТИ: {критерий}\nФАЙЛЫ: {файлы}\n'
        'ОГРАНИЧЕНИЯ: {ограничения}\n\n'
        'ДО / ПОСЛЕ — список изменённых файлов; построчный diff будет добавлен отдельным этапом:\n{до_после}\n\n'
        'РЕЗУЛЬТАТЫ ЗАПУСКОВ\n{результаты_запусков}\n\n'
        'ПОСЛЕДНИЕ ЗАПИСИ (без отчёта исполнителя)\n{журнал_изменений}\n\n'
        'Ты ничего не меняешь. Выводам исполнителя не доверяй, проверяй по файлам.\n'
        'Запроси свежие фрагменты в формате путь:функция (до 3 за раз). RUN — только чтение.\n'
        'Не объявляй «принято» без проверяемых данных. Секреты не пиши, только имена переменных.\n'
        'Ответь одним из четырёх вариантов: принято / не принято / нужны исправления / проверить не могу '
        '(с указанием, чего не хватает).\n'
        '{команда_в_конце}'
    ),
}


DEFAULT_TRANSFER_TEMPLATES = dict(PREVIOUS_ROLE_TRANSFER_TEMPLATES)
DEFAULT_TRANSFER_TEMPLATES['auditor'] = (
    'РОЛЬ: Аудитор. ПРОЕКТ: {проект}. ВЕТКА: {ветка}\n'
    'Эта передача актуальнее твоей памяти; проект заново не изучай. '
    'Работаем только в этой ветке, другие не трогай.\n'
    '{предупреждение}\n\n'
    'ЦЕЛЬ: {цель}\nЗАДАНИЕ: {задание}\n'
    'КРИТЕРИЙ ГОТОВНОСТИ: {критерий}\n'
    'ФАЙЛЫ, КОТОРЫЕ МОЖНО МЕНЯТЬ:\n{файлы}\n'
    'ОГРАНИЧЕНИЯ: {ограничения}\nСЛЕДУЮЩИЙ ШАГ: {следующий_шаг}\n\n'
    'ИЗМЕНЁННЫЕ ФАЙЛЫ — список по журналу; построчный diff будет добавлен отдельным этапом:\n'
    '{изменённые_файлы}\n\n'
    'ПОСЛЕДНИЕ ЗАПИСИ ЖУРНАЛА (без сообщений чата и отчётов исполнителя)\n'
    '{последние_записи}\n\n'
    'РЕЗУЛЬТАТЫ ЗАПУСКОВ (только явные записи запусков и тестов)\n'
    '{результаты_запусков}\n\n'
    'КАРТА ПРОЕКТА\n{карта}\n\n'
    'СЕРВЕРЫ\n{серверы}\n\n'
    'Ты ничего не меняешь. Выводам исполнителя не доверяй, проверяй по файлам.\n'
    'Запроси свежие фрагменты в формате путь:функция (до 3 за раз). RUN — только чтение.\n'
    'Не объявляй «принято» без проверяемых данных. Секреты не пиши, только имена переменных.\n'
    'Ответь одним из четырёх вариантов: принято / не принято / нужны исправления / проверить не могу '
    '(с указанием, чего не хватает).\n'
    '{команда_в_конце}'
)

DEFAULT_TRANSFER_TEMPLATES['architect'] = DEFAULT_TRANSFER_TEMPLATES['architect'].replace(
    'СОСТОЯНИЕ ИЗ Docs/ПЕРЕДАЧА.md\n{состояние_архитектора}\n\n',
    'НАВЫК РОЛИ — ЯДРО\n{навык}\n\n'
    'СОСТОЯНИЕ ИЗ Docs/ПЕРЕДАЧА.md\n{состояние_архитектора}\n\n'
).replace(
    'Не пиши код, составь задание исполнителю.\n',
    ''
)

DEFAULT_TRANSFER_TEMPLATES['executor'] = DEFAULT_TRANSFER_TEMPLATES['executor'].replace(
    'СОСТОЯНИЕ ПРОЕКТА ИЗ Docs/ПЕРЕДАЧА.md\n{состояние}\n\n',
    'НАВЫК РОЛИ — ЯДРО\n{навык}\n\n'
    'СОСТОЯНИЕ ПРОЕКТА ИЗ Docs/ПЕРЕДАЧА.md\n{состояние}\n\n'
)

DEFAULT_TRANSFER_TEMPLATES['auditor'] = DEFAULT_TRANSFER_TEMPLATES['auditor'].replace(
    'ОГРАНИЧЕНИЯ: {ограничения}\nСЛЕДУЮЩИЙ ШАГ: {следующий_шаг}\n\n',
    'ОГРАНИЧЕНИЯ: {ограничения}\nСЛЕДУЮЩИЙ ШАГ: {следующий_шаг}\n\n'
    'НАВЫК РОЛИ — ЯДРО\n{навык}\n\n'
).replace(
    'Ты ничего не меняешь. Выводам исполнителя не доверяй, проверяй по файлам.\n',
    ''
).replace(
    'Запроси свежие фрагменты в формате путь:функция (до 3 за раз). RUN — только чтение.\n',
    ''
).replace(
    'Не объявляй «принято» без проверяемых данных. Секреты не пиши, только имена переменных.\n',
    ''
)


TASK_CARD_FIELDS = (
    ('цель', 'Цель'),
    ('задание', 'Задание исполнителю'),
    ('критерий', 'Критерий готовности'),
    ('файлы', 'Файлы, которые можно менять (по одному на строку)'),
    ('ограничения', 'Ограничения (что нельзя трогать)'),
    ('следующий_шаг', 'Следующий шаг'),
)


def transfer_project_branch(project):
    try:
        result = subprocess.run(
            ['git', '-C', str(project), 'branch', '--show-current'],
            capture_output=True, text=True, encoding='utf-8', errors='replace',
            timeout=4, check=False
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return 'не зафиксировано'


def task_card_project_key(project):
    return os.path.normcase(str(Path(project).resolve()))


def read_task_card(install_dir, project, branch):
    path = Path(install_dir) / 'task_cards.json'
    try:
        data = core.read_json(path)
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(data, dict):
        return {}
    key = task_card_project_key(project)
    projects = data.get(key, {})
    if not isinstance(projects, dict):
        return {}
    stored = projects.get(branch, {})
    if not isinstance(stored, dict):
        return {}

    card = {
        field: str(stored.get(field, '') or '')
        for field, _ in TASK_CARD_FIELDS
    }
    identity = '\n'.join(
        card.get(field, '').strip() for field in ('цель', 'задание')
    ).strip()
    saved_identity = str(stored.get('_task_identity', '') or '').strip()
    try:
        started_at = float(stored.get('_task_started_at'))
        if started_at <= 0:
            started_at = None
    except (TypeError, ValueError):
        started_at = None

    if identity and (started_at is None or (saved_identity and saved_identity != identity)):
        started_at = time.time()
        stored['_task_started_at'] = started_at
        stored['_task_identity'] = identity
        projects[branch] = stored
        data[key] = projects
        try:
            core.put_json(path, data)
        except (OSError, TypeError, ValueError):
            pass
    elif identity and not saved_identity:
        stored['_task_identity'] = identity
        if started_at is not None:
            stored['_task_started_at'] = started_at
        projects[branch] = stored
        data[key] = projects
        try:
            core.put_json(path, data)
        except (OSError, TypeError, ValueError):
            pass
    elif not identity:
        started_at = None

    card['_task_started_at'] = started_at
    return card


def write_task_card(install_dir, project, branch, card):
    path = Path(install_dir) / 'task_cards.json'
    try:
        data = core.read_json(path)
    except (OSError, ValueError, TypeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    key = task_card_project_key(project)
    projects = data.get(key)
    if not isinstance(projects, dict):
        projects = {}
    existing = projects.get(branch, {})
    if not isinstance(existing, dict):
        existing = {}

    values = {
        field: str(card.get(field, '') or '') for field, _ in TASK_CARD_FIELDS
    }
    identity = '\n'.join(
        values.get(field, '').strip() for field in ('цель', 'задание')
    ).strip()
    saved_identity = str(existing.get('_task_identity', '') or '').strip()
    try:
        started_at = float(existing.get('_task_started_at'))
        if started_at <= 0:
            started_at = None
    except (TypeError, ValueError):
        started_at = None

    if identity:
        if started_at is None or (saved_identity and saved_identity != identity):
            started_at = time.time()
    else:
        started_at = None

    values['_task_identity'] = identity
    values['_task_started_at'] = started_at
    projects[branch] = values
    data[key] = projects
    path.parent.mkdir(parents=True, exist_ok=True)
    core.put_json(path, data)


COMMON_TRANSFER_GUIDE = (
    'КАК РАБОТАТЬ С ПОМОЩНИКОМ\n'
    'Запрос файлов (до 3 за раз, по одному на строке) отдавай отдельным блоком кода ```text без обратных кавычек и лишнего текста, чтобы пользователь скопировал одной кнопкой:\n'
    '```text\n'
    'путь/файл.py:функция\n'
    'путь/файл.py:120-180\n'
    'путь/файл.py:карта\n'
    'папка/\n'
    '```\n'
    'RUN — только для чтения; результат запуска пользователь вставит обратно:\n'
    '```text\n'
    '=== RUN: название | {имя_сервера} ===\n'
    'команда\n'
    '=== END RUN ===\n'
    '```\n'
    'NOTE:\n'
    '```text\n'
    '=== NOTE ===\n'
    '1–2 строки\n'
    '=== END NOTE ===\n'
    '```\n'
    'Если я тебя поправил или ты нашёл свою ошибку, предложи правило блоком RULE. '
    'Сам навык ты не хранишь: его даёт помощник.\n'
    '```text\n'
    '=== RULE: роль ===\n'
    'одна строка правила, до 200 знаков\n'
    '=== END RULE ===\n'
    '```\n'
    'Если помощник отказал, запроси свежий фрагмент, тот же блок не повторяй.\n'
    'Все блоки отдавай внутри блока кода.'
)


def render_transfer_template(text, values):
    skill_core = str(values.get('навык', '') or '').strip()
    append_skill = bool(values.get('_append_skill_to_template'))
    command = str(values.get('команда_в_конце', '') or '').strip()
    rendered = text.format_map(_TransferTemplateValues(values)).strip()

    if skill_core and append_skill:
        skill_section = 'НАВЫК РОЛИ — ЯДРО\n' + skill_core
        if command and rendered.endswith(command):
            rendered = (
                rendered[:-len(command)].rstrip()
                + '\n\n' + skill_section + '\n\n' + command
            )
        else:
            rendered = rendered.rstrip() + '\n\n' + skill_section

    project_skills = str(values.get('навыки_проекта', '') or '').strip()
    if project_skills:
        project_section = (
            'НАВЫКИ ПРОЕКТА — знания об этом проекте из папки помощника. '
            'У тебя нет доступа к папке, всё нужное здесь. '
            'Это не правила поведения: ядро роли главнее.\n' + project_skills
        )
        if command and rendered.endswith(command):
            rendered = (
                rendered[:-len(command)].rstrip()
                + '\n\n' + project_section + '\n\n' + command
            )
        else:
            rendered = rendered.rstrip() + '\n\n' + project_section

    if 'КАК РАБОТАТЬ С ПОМОЩНИКОМ' not in rendered:
        server_name = (
            str(values.get('серверы', '') or '').split(',')[0].split(' [', 1)[0].strip()
            or 'ИМЯ'
        )
        guide = COMMON_TRANSFER_GUIDE.replace('{имя_сервера}', server_name)
        if command and rendered.endswith(command):
            rendered = (
                rendered[:-len(command)].rstrip()
                + '\n\n' + guide + '\n\n' + command
            )
        else:
            rendered = rendered.rstrip() + '\n\n' + guide

    seen = set()
    lines = []
    for line in rendered.splitlines():
        lowered = line.casefold()
        keys = []
        if 'секреты не пиши' in lowered:
            keys.append('secrets')
        if 'большой файл целиком' in lowered:
            keys.append('large')
        if (
            line.strip() == 'БОЛЬШАЯ КАРТА ПРОЕКТА'
            and lines and lines[-1].strip() == line.strip()
        ):
            continue
        if keys and all(key in seen for key in keys):
            continue
        seen.update(keys)
        lines.append(line)
    return '\n'.join(lines).strip()


def build_transfer_values(project, branch, role, card, servers):
    import re

    handoff = core.find_handoff(project)
    handoff_text = 'не зафиксировано'
    handoff_stamp = None
    if handoff is not None:
        try:
            handoff_text = handoff.read_text(encoding='utf-8-sig').strip() or 'не зафиксировано'
            handoff_stamp = handoff.stat().st_mtime
        except (OSError, UnicodeError):
            handoff_text = 'не зафиксировано'

    entries = sorted(core.journal_entries(project), key=lambda item: item[0])
    latest_stamp = entries[-1][0] if entries else None
    warning = ''
    if handoff_stamp is not None and latest_stamp is not None and latest_stamp >= handoff_stamp - 60:
        handoff_time = time.strftime('%d.%m в %H:%M', time.localtime(handoff_stamp))
        changes_time = time.strftime('%d.%m в %H:%M', time.localtime(latest_stamp))
        if latest_stamp >= handoff_stamp - 60:
            warning = (
                f'ПЕРЕДАЧА.md обновлялась в {handoff_time}, а правки есть до {changes_time}; '
                'уточни у пользователя, что актуально.'
            )

    try:
        task_started_stamp = float(card.get('_task_started_at'))
        if task_started_stamp <= 0:
            task_started_stamp = None
    except (TypeError, ValueError):
        task_started_stamp = None
    change_entries = [
        item for item in entries
        if task_started_stamp is not None and item[0] >= task_started_stamp
    ]
    def is_reported_line(line):
        folded = line.casefold()
        return any(marker in folded for marker in (
            'чат сообщил:', 'отчёт исполнителя', 'отчет исполнителя'
        ))

    def unique_lines(lines):
        seen = set()
        result = []
        for line in lines:
            key = line.strip()
            if not key or key in seen:
                continue
            seen.add(key)
            result.append(line)
        return result

    clean_change_lines = unique_lines(
        line for _, line in change_entries if not is_reported_line(line)
    )
    journal_lines = [line for _, line in entries]
    if role == 'auditor':
        journal_lines = [line for line in journal_lines if not is_reported_line(line)]
    else:
        journal_lines = [
            f'Со слов исполнителя (не проверено): {line}'
            if is_reported_line(line) else line
            for line in journal_lines
        ]
    journal_lines = unique_lines(journal_lines)
    recent_journal = '\n'.join(journal_lines[-5:]) or 'не зафиксировано'

    file_counts = {}
    change_pattern = re.compile(r'([\w.\\/-]+):\s*(\d+)\s+правк(?:а|и|ок)\b', re.IGNORECASE)
    diff_pattern = re.compile(r'([\w.\\/-]+):\s*\+(\d+)\s*[−-]\s*(\d+)\b')
    for line in clean_change_lines:
        for filename, added, removed in diff_pattern.findall(line):
            filename = filename.replace('\\', '/')
            counts = file_counts.setdefault(filename, {'edits': 0, 'added': 0, 'removed': 0})
            counts['added'] += int(added)
            counts['removed'] += int(removed)
        for filename, count in change_pattern.findall(line):
            filename = filename.replace('\\', '/')
            counts = file_counts.setdefault(filename, {'edits': 0, 'added': 0, 'removed': 0})
            counts['edits'] += int(count)

    def edits_word(count):
        tail = count % 10
        hundred = count % 100
        if 11 <= hundred <= 14:
            return 'правок'
        return 'правка' if tail == 1 else 'правки' if 2 <= tail <= 4 else 'правок'

    def file_summary(filename, counts):
        detail = ''
        if counts['added'] or counts['removed']:
            detail = f' (+{counts["added"]} −{counts["removed"]})'
        if counts['edits']:
            return f'{filename}: {counts["edits"]} {edits_word(counts["edits"])}{detail}'
        return f'{filename}: +{counts["added"]} −{counts["removed"]}'

    changes_summary = '; '.join(
        file_summary(filename, counts)
        for filename, counts in sorted(file_counts.items())
    ) or 'не зафиксировано'
    journal_text = (
        recent_journal + '\nИзменённые файлы: ' + changes_summary
    )
    before_after = (
        'Список изменённых файлов: ' + changes_summary +
        '. Построчный diff будет добавлен отдельным этапом.'
    )
    run_markers = (
        'результат запуска:', '=== результат запуска', 'run:',
        'syntax ok', 'syntax: ok', 'syntax error', 'syntax: error',
        'pytest', 'unittest', 'тесты пройдены', 'тесты: ok', 'тесты: passed',
    )
    run_lines = []
    seen_run_lines = set()
    for line in clean_change_lines:
        if role == 'auditor' and is_reported_line(line):
            continue
        folded = line.casefold()
        if any(marker in folded for marker in run_markers):
            key = line.strip()
            if key and key not in seen_run_lines:
                seen_run_lines.add(key)
                run_lines.append(line)
    run_results = '\n'.join(run_lines[-5:]) or 'не зафиксировано'

    section_headings = {
        'цель', 'цель проекта', 'состояние', 'состояние проекта',
        'текущее состояние', 'следующий шаг', 'следующие шаги', 'дальше',
        'проверено', 'не проверено', 'непроверено',
        'предложено, но не применено', 'предложено не применено', 'сделано',
    }

    def heading_value(line):
        value = line.strip()
        level = len(value) - len(value.lstrip('#'))
        value = value[level:].strip()
        value = re.sub(r'^\d+[.)]\s*', '', value)
        value = value.strip('*_` -').rstrip(':').strip().casefold()
        return value, level

    def handoff_section(labels, limit=10):
        wanted = {label.strip().casefold() for label in labels}
        lines = handoff_text.splitlines()
        start = None
        start_level = 0
        for index, line in enumerate(lines):
            title, level = heading_value(line)
            if title in wanted:
                start = index
                start_level = level
                break
        if start is None:
            return 'не зафиксировано'

        content = []
        for line in lines[start + 1:]:
            if not line.strip():
                continue
            title, level = heading_value(line)
            if level and (not start_level or level <= start_level):
                break
            if title in section_headings:
                break
            content.append(line.rstrip())
            if len(content) >= limit:
                break
        return '\n'.join(content) or 'не зафиксировано'

    verified_text = handoff_section(('проверено',), 10)
    unverified_text = handoff_section(('не проверено', 'непроверено'), 10)
    architect_state_text = '\n'.join((
        'Цель:\n' + handoff_section(('цель', 'цель проекта'), 5),
        'Состояние:\n' + handoff_section(('состояние', 'состояние проекта', 'текущее состояние'), 5),
        'Следующий шаг:\n' + handoff_section(('следующий шаг', 'следующие шаги', 'дальше'), 5),
    ))
    proposed_text = handoff_section(
        ('предложено, но не применено', 'предложено не применено'), 10
    )

    def card_value(key):
        value = str(card.get(key, '') or '').strip()
        return value or 'не зафиксировано'

    assignment = str(card.get('задание', '') or '').strip()
    command_at_end = (
        'Приступай' if assignment else
        'Задание пришлёт пользователь следующим сообщением. Пока ответь одной строкой: готов'
    )

    if role == 'architect':
        signature = core.snapshot_signature(project)
        files = sorted({str(item[0]).replace('\\', '/') for item in signature})
        directories = set()
        for filename in files:
            parts = filename.split('/')[:-1]
            for index in range(1, len(parts) + 1):
                directories.add('/'.join(parts[:index]) + '/')
        descriptions = {
            '.py': 'файл Python', '.js': 'файл JavaScript', '.ts': 'файл TypeScript',
            '.jsx': 'файл JavaScript UI', '.tsx': 'файл TypeScript UI',
            '.php': 'файл PHP', '.cs': 'файл C#', '.html': 'HTML-страница',
            '.htm': 'HTML-страница', '.css': 'файл стилей', '.json': 'файл данных/настроек',
            '.md': 'документация', '.txt': 'текстовый файл', '.yml': 'файл настроек',
            '.yaml': 'файл настроек', '.ps1': 'скрипт PowerShell', '.sql': 'файл SQL',
        }
        project_map = '\n'.join(
            [f'{directory} — папка проекта' for directory in sorted(directories)] +
            [f'{filename} — {descriptions.get(Path(filename).suffix.casefold(), "файл проекта")}'
             for filename in files]
        ) or 'не зафиксировано'
    else:
        snapshot_path = core.snapshot(project)
        light = snapshot_path.with_name(core.LIGHT_NAME).read_text(encoding='utf-8')
        map_heading = '## Карта проекта'
        project_map = (
            map_heading + light.split(map_heading, 1)[1]
            if map_heading in light else 'не зафиксировано'
        )
        if role == 'executor':
            project_map = 'БОЛЬШАЯ КАРТА ПРОЕКТА\n' + project_map

    format_rules = 'не зафиксировано'
    if role in ('general', 'executor'):
        full_rules = core.format_reminder(servers)
        format_rules = (
            'EDIT:\n'
            '```text\n'
            '=== EDIT: путь | в: Класс.метод ===\n'
            '<<<<<<< SEARCH\n'
            'старые строки из свежего фрагмента\n'
            '=======\n'
            'новые строки\n'
            '>>>>>>> REPLACE\n'
            '=== END EDIT ===\n'
            '```\n'
            'FILE:\n'
            '```text\n'
            '=== FILE: путь ===\n'
            'содержимое\n'
            '=== END FILE ===\n'
            '```\n'
            'Для .py поле «в: Класс.метод» обязательно; SEARCH копируй из текущего текста, не по памяти.\n'
            'Конец этапа: Docs/ПЕРЕДАЧА.md блоком FILE.\n'
            'Правка применена только после отчёта «Применено».'
        )

    return {
        'проект': project.name or str(project),
        'ветка': branch,
        'дата': time.strftime('%Y-%m-%d'),
        'состояние': handoff_text,
        'состояние_архитектора': architect_state_text,
        'предложено_не_применено': proposed_text,
        'цель': card_value('цель'),
        'задание': card_value('задание'),
        'критерий': (
            'Критерий не задан: спроси у пользователя до проверки'
            if role == 'auditor' and card_value('критерий') == 'не зафиксировано'
            else card_value('критерий')
        ),
        'файлы': card_value('файлы'),
        'ограничения': card_value('ограничения'),
        'следующий_шаг': card_value('следующий_шаг'),
        'проверено': verified_text,
        'не проверено': unverified_text,
        'карта': project_map,
        'правила_формата': format_rules,
        'журнал_изменений': journal_text,
        'последние_записи': recent_journal,
        'изменённые_файлы': changes_summary,
        'до_после': before_after,
        'результаты_запусков': run_results,
        'серверы': servers or 'не зафиксировано',
        'предупреждение': warning,
        'команда_в_конце': command_at_end,
    }


def launch_gui(install_dir):
    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog, ttk

    try:
        initialize_transfer_templates(install_dir)
    except OSError:
        pass
    try:
        initialize_role_skills(install_dir)
    except OSError:
        pass
    skill_status_var = None

    initial_ui = read_ui(install_dir)
    current_theme = [initial_ui.get('theme', 'dark') if initial_ui.get('theme') in ui_theme.THEMES else 'dark']
    current_lang = [initial_ui.get('lang', 'ru') if initial_ui.get('lang') in ui_theme.TEXTS else 'ru']
    palette_ref = [ui_theme.THEMES[current_theme[0]]]

    def tr(key):
        return ui_theme.t(current_lang[0], key)

    root = tk.Tk()
    for _icon_path in (HERE / 'icon.ico', HERE.parent / 'icon.ico', install_dir / 'icon.ico'):
        if _icon_path.is_file():
            try:
                root.iconbitmap(default=str(_icon_path))
            except tk.TclError:
                pass
            break
    palette_ref[0] = ui_theme.configure_ttk_styles(ttk, current_theme[0])
    root.configure(bg=palette_ref[0]['bg'])
    root.title(f'{tr("app_title")} · {BUILD}')
    root.minsize(640, 620)
    root.maxsize(640, 100000)
    clock = tk.Frame(root, bg=palette_ref[0]['bg'])
    clock.pack(side='top', fill='x', padx=8, pady=(4, 0))
    tabs = ttk.Notebook(root)
    tabs.pack(fill='both', expand=True, padx=8, pady=(4, 8))
    clock_time = tk.Label(clock, bg=palette_ref[0]['bg'], fg=palette_ref[0]['clock_fg'], font=('Segoe UI', 11, 'bold'))
    clock_date = tk.Label(clock, bg=palette_ref[0]['bg'], fg=palette_ref[0]['fg_muted'], font=('Segoe UI', 9))
    clock_time.pack(side='left')
    clock_date.pack(side='left', padx=(4, 0))
    pinned = tk.BooleanVar(value=False)

    def toggle_pin():
        root.attributes('-topmost', pinned.get())

    project_label = tk.Label(clock, bg=palette_ref[0]['bg'], fg=palette_ref[0]['clock_fg'], font=('Segoe UI', 9, 'bold'), anchor='w', cursor='hand2')
    project_label.pack(side='left', before=clock_time, expand=True, fill='x', padx=(0, 6))
    project_label.bind('<Button-1>', lambda event: tabs.select(setup_tab))
    today_label = tk.Label(clock, bg=palette_ref[0]['bg'], fg=palette_ref[0]['today_fg'], font=('Segoe UI', 9, 'bold'), cursor='hand2')
    today_label.pack(side='left', before=clock_time, padx=(0, 6))
    DAYS_RU = ('пн', 'вт', 'ср', 'чт', 'пт', 'сб', 'вс')
    MONTHS_RU = ('янв', 'фев', 'мар', 'апр', 'мая', 'июн', 'июл', 'авг', 'сен', 'окт', 'ноя', 'дек')
    DAYS_EN = ('Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun')
    MONTHS_EN = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')

    def tick():
        now = time.localtime()
        clock_time.configure(text=time.strftime('%H:%M', now))
        if current_lang[0] == 'en':
            clock_date.configure(text=f'{DAYS_EN[now.tm_wday]}, {MONTHS_EN[now.tm_mon - 1]} {now.tm_mday}')
        else:
            clock_date.configure(text=f'{DAYS_RU[now.tm_wday]}, {now.tm_mday} {MONTHS_RU[now.tm_mon - 1]}')
        root.after(1000, tick)

    tick()

    theme_hooks = []
    theme_switch = None
    theme_buttons = {}

    def set_theme_choice(mode):
        if mode not in ui_theme.THEMES:
            return
        current_theme[0] = mode
        p = ui_theme.configure_ttk_styles(ttk, mode)
        palette_ref[0] = p
        root.configure(bg=p['bg'])
        clock.configure(bg=p['bg'])
        clock_time.configure(bg=p['bg'], fg=p['clock_fg'])
        clock_date.configure(bg=p['bg'], fg=p['fg_muted'])
        project_label.configure(bg=p['bg'], fg=p['clock_fg'])
        today_label.configure(bg=p['bg'], fg=p['today_fg'])
        vps_label.configure(bg=p['bg'])
        if theme_switch is not None:
            theme_switch.configure(bg=p['card'], highlightbackground=p['card_border'])
        for key, btn in theme_buttons.items():
            active = (key == mode)
            btn.configure(
                bg=p['accent'] if active else p['card'],
                fg='#FFFFFF' if active else p['fg_muted'],
                activebackground=p['accent_hover'] if active else p['btn_hover'],
                activeforeground='#FFFFFF' if active else p['fg'],
            )
        update_vps()
        for hook in theme_hooks:
            hook(p)

    vps_label = tk.Label(clock, bg=palette_ref[0]['bg'], font=('Segoe UI', 9, 'bold'), cursor='hand2')

    def update_vps():
        p = palette_ref[0]
        try:
            if not (install_dir / CONFIG).is_file():
                vps_label.pack_forget()
                return
            servers = core.load_servers(install_dir)
            if not servers:
                vps_label.pack_forget()
                return
            project = Settings.read(install_dir).project
            if not core.project_servers(servers, project):
                vps_label.configure(text=tr('vps_disconnected'), fg=p['vps_err_fg'])
                if not vps_label.winfo_ismapped():
                    vps_label.pack(side='left', before=clock_time, padx=(0, 10))
                return
            text, level = core.vps_label(project)
        except (OSError, ValueError, KeyError, TypeError):
            return
        if text:
            vps_label.configure(text=text, fg=p['warn'] if level == 'warn' else p['vps_ok_fg'])
            if not vps_label.winfo_ismapped():
                vps_label.pack(side='left', before=clock_time, padx=(0, 10))
        else:
            vps_label.pack_forget()

    def update_today():
        try:
            if (install_dir / CONFIG).is_file():
                project = Settings.read(install_dir).project
                project_name = project.name or str(project)
                if len(project_name) > 26:
                    project_name = project_name[:25] + '…'
                project_label.configure(text=f'{tr("project_prefix")}: {project_name}')
                stats = core.productivity(project)
                today_label.configure(text=f'{tr("today_prefix")}: {stats["today"][0]}')
                update_vps()
            else:
                project_label.configure(text=f'{tr("project_prefix")}: {tr("project_none")}')
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def periodic_today():
        update_today()
        root.after(120000, periodic_today)

    periodic_today()
    work = ttk.Frame(tabs, padding=12)
    roles_tab = ttk.Frame(tabs, padding=12)
    setup_tab = ttk.Frame(tabs, padding=12)
    tabs.add(work, text=tr('tab_workspace'))
    tabs.add(roles_tab, text=tr('tab_roles'))
    tabs.add(setup_tab, text=tr('tab_settings'))
    set_theme_choice(current_theme[0])

    def refresh_chrome_language():
        root.title(f'{tr("app_title")} · {BUILD}')
        tabs.tab(work, text=tr('tab_workspace'))
        tabs.tab(roles_tab, text=tr('tab_roles'))
        tabs.tab(setup_tab, text=tr('tab_settings'))
        update_today()

    last_clip = ['']
    busy = [False]
    failed, current = set(), ['']

    def show(text):
        messagebox.showinfo('Помощник', text, parent=root)

    def failure(error):
        messagebox.showerror('Помощник', str(error).split('\n\n', 1)[0], parent=root)

    def guarded(action):
        def invoke():
            try:
                action()
            except (OSError, ValueError, RuntimeError, zipfile.BadZipFile, tk.TclError) as error:
                failure(error)
        return invoke

    def choose_folder(variable):
        value = filedialog.askdirectory(parent=root, initialdir=variable.get() or str(Path.home()))
        if value:
            variable.set(value)

    def window():
        ui = read_ui(install_dir)
        current_settings = Settings.read(install_dir) if (install_dir / CONFIG).is_file() else None
        values = {
            'project': tk.StringVar(value='' if not current_settings else str(current_settings.project)),
            'downloads': tk.StringVar(value=str(downloads_default() if not current_settings else current_settings.downloads)),
            'exchange': tk.StringVar(value=str(current_settings.exchange) if current_settings and current_settings.exchange else ''),
            'engine': tk.StringVar(value=str(current_settings.engine) if current_settings and current_settings.engine else ''),
        }
        auto = tk.BooleanVar(value=startup_enabled() if (install_dir / CONFIG).is_file() else True)
        task = tk.StringVar()
        site = tk.StringVar(value=ui.get('site', CHAT_SITES[0]))
        open_site = tk.BooleanVar(value=ui.get('open_site', True))
        watch_clip = tk.BooleanVar(value=ui.get('watch_clipboard', True))
        auto_collect = tk.BooleanVar(value=ui.get('auto_collect_requests', False))
        note = tk.StringVar(value=tr('status_ready'))
        panel = {}
        events = []
        pending = {}
        expected = {}
        warned = {}
        detail = {}
        deadlines = {}
        last_worker = {}
        last_level = ['ok' if watch_clip.get() else 'idle']

        def level_style(level):
            p = palette_ref[0]
            icons = {'ok': '✓', 'work': '⏳', 'warn': '⚠', 'idle': '●'}
            return (
                icons.get(level, '●'),
                p[f'status_{level}_bg'],
                p[f'status_{level}_fg'],
            )

        def render_events():
            box = panel.get('history')
            if box is None:
                return
            box.configure(state='normal')
            box.delete('1.0', 'end')
            for stamp, level, text in events[-30:]:
                box.insert('end', f'{stamp}  {level_style(level)[0]} {text}\n', level)
            box.configure(state='disabled')
            box.see('end')

        def add_event(level, text, stamp=None):
            events.append((stamp or time.strftime('%H:%M:%S'), level, text))
            del events[:-60]
            render_events()

        def say(text, level=None):
            """Главная строка состояния. work (синяя) = идёт процесс, ok (зелёная) = готово, warn (красная) = не вышло.
            Звук только на итог, а не на «применяю»."""
            if level is None:
                level = 'warn' if text.startswith(('Ответ чата не применён', 'Ничего не собрано', 'Сначала')) or (
                    text.startswith('Блок RUN') and 'не запущен' in text) else 'ok'
            last_level[0] = level
            icon, bg_col, fg_col = level_style(level)
            note.set(f'{icon} {text}')
            head = panel.get('headline')
            if head is not None:
                head.configure(bg=bg_col, fg=fg_col)
            add_event(level, text)
            if level in ('ok', 'warn'):
                if not play_sound(level):
                    root.bell()

        def clip_note(text):
            add_event('idle', text)

        def finish(name, text):
            """Итог фонового применения. Главную строку меняет только окончательный результат:
            «ждёт просмотра и подтверждения» итогом не считается (раньше из-за этого пакет терялся и строка оставалась синей)."""
            marker = name + ' — '
            result = text.split(marker, 1)[1].split(' ·', 1)[0].strip().split(' ')[0] if marker in text else ''
            if result in ('FINISHED', 'ALREADY'):
                files = pending.pop(name, '')
                deadlines.pop(name, None)
                missing, wanted = [], {}
                try:
                    project = active_settings().project
                    wanted = expected.pop(name, {})
                    for rel, sha in wanted.items():
                        if core.path_hash(core.current(core.target(project, rel))) != sha:
                            missing.append(rel)
                except (OSError, ValueError):
                    project, missing = None, ['(не удалось проверить файлы на диске)']
                if missing:
                    say(
                        tr('status_finish_mismatch').format(
                            result=result, project=project, missing=', '.join(missing)
                        ),
                        'warn'
                    )
                else:
                    if result == 'FINISHED':
                        facts = detail.pop(name, files)
                        chat_note = tr('status_applied').format(facts=facts) + ' '
                        line = tr('status_applied_short').format(facts=facts)
                    else:
                        chat_note = tr('status_no_changes').format(files=files)
                        line = tr('status_no_changes').format(files=files)
                    if result == 'FINISHED':
                        extra_note = ' '.join(warned.pop(name, []))
                        if extra_note:
                            chat_note += ' ' + extra_note
                        try:
                            core.clear_unapplied(project, list(wanted))
                        except (OSError, ValueError):
                            pass
                        try:
                            core.vps_touch(project, list(wanted))
                            matched_servers = core.project_servers(core.load_servers(install_dir), project)
                            if matched_servers and core.vps_pending(project):
                                line += tr('status_vps_pending').format(count=core.vps_pending(project))
                                chat_note += ' На сервере: не отправлено.'
                        except (OSError, ValueError):
                            pass
                    try:
                        to_clipboard(chat_note)
                        line += tr('status_chat_in_clip')
                    except tk.TclError:
                        pass
                    say(line, 'ok')
                    update_today()
            elif result == 'FAILED':
                pending.pop(name, None)
                expected.pop(name, None)
                deadlines.pop(name, None)
                say(f'Не применено: {text}', 'warn')

        def save_ui():
            settings = read_ui(install_dir)
            settings.update({
                'site': site.get().strip(),
                'open_site': open_site.get(),
                'watch_clipboard': watch_clip.get(),
                'auto_collect_requests': auto_collect.get(),
                'theme': current_theme[0],
                'lang': current_lang[0],
            })
            core.put_json(install_dir / UI_FILE, settings)

        def persist_theme_hook(_palette):
            try:
                save_ui()
            except (OSError, ValueError):
                pass

        theme_hooks.append(persist_theme_hook)

        def active_settings():
            return Settings.read(install_dir)

        def norm(text):
            return text.replace('\r\n', '\n').strip()

        def clip_key(text):
            seq = clipboard_sequence()
            return seq if seq is not None else norm(text)

        def read_clip(attempts=6, pause=0.12):
            """clipboard_get с повторами: Windows на долю секунды держит буфер занятым (браузер ещё копирует)."""
            for attempt in range(attempts):
                text = clipboard_text()
                if text is None:
                    try:
                        text = root.clipboard_get()
                    except tk.TclError:
                        text = ''
                if text:
                    return text
                if attempt < attempts - 1:
                    root.update()
                    time.sleep(pause)
            return ''

        def enable_paste():
            """Ctrl+V/C/X/A на любой раскладке (Tk ждёт латинскую букву) и меню правой кнопки у полей ввода."""
            def select_all(widget):
                if isinstance(widget, tk.Text):
                    widget.tag_add('sel', '1.0', 'end')
                else:
                    widget.select_range(0, 'end')
                    widget.icursor('end')

            def on_key(event):
                if os.name != 'nt' or event.keycode not in (65, 67, 86, 88):
                    return None
                if event.keycode == 65:
                    select_all(event.widget)
                else:
                    event.widget.event_generate({67: '<<Copy>>', 86: '<<Paste>>', 88: '<<Cut>>'}[event.keycode])
                return 'break'

            def menu(event):
                widget = event.widget
                widget.focus_set()
                popup = tk.Menu(widget, tearoff=0)
                for label, name in (('Вырезать', '<<Cut>>'), ('Копировать', '<<Copy>>'), ('Вставить', '<<Paste>>')):
                    popup.add_command(label=label, command=lambda name=name: widget.event_generate(name))
                popup.add_command(label='Выделить всё', command=lambda: select_all(widget))
                popup.tk_popup(event.x_root, event.y_root)
                return 'break'

            for name in ('Entry', 'TEntry', 'TCombobox', 'Text'):
                root.bind_class(name, '<Control-KeyPress>', on_key)
                root.bind_class(name, '<Button-3>', menu)

        enable_paste()

        def front(window):
            """Окно поверх всех и в фокусе, по центру над главным окном.
            Диалог при свёрнутом помощнике или под браузером не виден,
            а ожидание его закрытия останавливает слежение за буфером."""
            try:
                if root.state() == 'iconic':
                    root.deiconify()
                center_window(window, root)
                window.after_idle(lambda: center_window(window, root))
                window.lift()
                window.attributes('-topmost', True)
                window.focus_force()
                window.after(500, lambda: window.attributes('-topmost', pinned.get()) if window.winfo_exists() else None)
            except tk.TclError:
                pass

        def server_names(project=None):
            try:
                profiles = core.load_servers(install_dir)
                if project is None:
                    return ', '.join(profiles)
                labels = []
                for name, profile in profiles.items():
                    profile_path = str(profile.get('path', '')).strip()
                    tag = ' [БОЕВОЙ]' if profile.get('prod') else ''
                    if not profile_path:
                        labels.append(f'{name}{tag} [путь не указан]')
                    elif not core.server_matches_project(profile, project):
                        labels.append(f'{name}{tag} [ДРУГОЙ ПРОЕКТ — проверь путь: {profile_path}]')
                    else:
                        labels.append(f'{name}{tag} [путь: {profile_path}]')
                return ', '.join(labels)
            except ValueError:
                return ''

        icons = []

        def make_icon(kind, size=24, line='#1a4fb4', fill='#cfe0ff'):
            """Значок, нарисованный кодом (картинки не нужны): 'globe' = сервер в интернете, 'pc' = компьютер."""
            image = tk.PhotoImage(width=size, height=size)
            half = (size - 1) / 2
            radius = size / 2 - 1.5
            for y in range(size):
                for x in range(size):
                    dx, dy = x - half, y - half
                    color = None
                    if kind == 'globe':
                        dist = (dx * dx + dy * dy) ** 0.5
                        if abs(dist - radius) < 0.9:
                            color = line
                        elif dist < radius:
                            ring = (dx / (radius * 0.55)) ** 2 + (dy / radius) ** 2
                            lines = abs(dy) < 0.7 or abs(dx) < 0.7 or abs(ring - 1) < 0.16 or abs(abs(dy) - radius * 0.5) < 0.6
                            color = line if lines else fill
                    else:
                        left, right, upper, lower = size * 0.08, size * 0.92, size * 0.12, size * 0.68
                        if left <= x <= right and upper <= y <= lower:
                            edge = x < left + 1.5 or x > right - 1.5 or y < upper + 1.5 or y > lower - 1.5
                            color = line if edge else fill
                        elif abs(dx) < size * 0.06 and lower < y <= size * 0.82:
                            color = line
                        elif abs(dx) < size * 0.26 and size * 0.82 < y <= size * 0.92:
                            color = line
                    if color:
                        image.put(color, to=(x, y))
            icons.append(image)
            return image

        def banner(window, kind, text, sub=''):
            """Цветная шапка окна: синяя = сервер, красная = боевой сервер, зелёная = ПК."""
            back = '#b00020' if kind == 'prod' else '#1a4fb4' if kind == 'globe' else '#1f6b4a'
            icon_kind = 'globe' if kind in ('globe', 'prod') else 'pc'
            fill_color = '#d9485f' if kind == 'prod' else '#3d6fd0' if kind == 'globe' else '#3f8f6c'
            sub_fg = '#ffd6dc' if kind == 'prod' else '#dbe6ff' if kind == 'globe' else '#d9f0e5'
            bar = tk.Frame(window, bg=back)
            bar.pack(side='top', fill='x')
            tk.Label(bar, image=make_icon(icon_kind, 30, 'white', fill_color),
                     bg=back).pack(side='left', padx=(10, 8), pady=6)
            box = tk.Frame(bar, bg=back)
            box.pack(side='left', fill='x', expand=True, pady=4)
            tk.Label(box, text=text, bg=back, fg='white', font=('Segoe UI', 13, 'bold'), anchor='w').pack(fill='x')
            if sub:
                tk.Label(box, text=sub, bg=back, fg=sub_fg, font=('Segoe UI', 9), anchor='w').pack(fill='x')
            try:
                window.iconphoto(False, make_icon(icon_kind, 32, back, '#ffffff'))
            except tk.TclError:
                pass

        recent = []
        recent_scope = [None]

        def recent_path():
            settings = active_settings()
            key = core.project_branch_key(settings.project)
            return install_dir / f'last_results_{key}.json'

        def load_recent():
            path = recent_path()
            scope = str(path)
            if recent_scope[0] == scope:
                return
            recent.clear()
            recent_scope[0] = scope
            try:
                saved = json.loads(path.read_text(encoding='utf-8'))
                if isinstance(saved, list):
                    recent.extend(
                        item for item in saved[:5]
                        if isinstance(item, dict)
                        and {'time', 'label', 'text'} <= set(item)
                        and all(isinstance(item[name], str) for name in ('time', 'label', 'text'))
                    )
            except (OSError, ValueError, TypeError):
                pass

        def label_of(text):
            if text.startswith('=== РЕЗУЛЬТАТ ЗАПУСКА'):
                head = text.split('\n', 1)[0].replace('=== РЕЗУЛЬТАТ ЗАПУСКА:', '').replace('===', '').strip()
                return tr('lbl_recent_run').format(head=head)
            if text.startswith('ТИПЫ ОТВЕТОВ'):
                return tr('lbl_recent_handoff')
            if text.startswith('Напоминание о формате'):
                return tr('lbl_recent_format')
            if text.startswith('Помощник не смог применить'):
                return tr('lbl_recent_apply_err')
            return tr('lbl_recent_default')

        def save_recent():
            try:
                load_recent()
                keep = [item for item in recent if len(item['text']) <= 300000][:5]
                core.atomic(recent_path(), json.dumps(keep, ensure_ascii=False).encode('utf-8'))
            except (OSError, ValueError, TypeError):
                pass

        load_recent()

        def to_clipboard(text, remember=True):
            if remember:
                load_recent()
            was_busy = busy[0]
            busy[0] = True
            try:
                root.clipboard_clear()
                root.clipboard_append(text)
                root.update()
                seq = clipboard_sequence()
                last_clip[0] = seq if seq is not None else norm(text)
            finally:
                busy[0] = was_busy
            if remember:
                recent.insert(0, {'time': time.strftime('%H:%M'), 'label': label_of(text), 'text': text})
                del recent[5:]
                save_recent()

        def recopy(index=0):
            """Кладёт в буфер один из последних результатов помощника снова (без повторного запуска)."""
            load_recent()
            if index >= len(recent):
                say(tr('status_recopy_empty'), 'warn')
                return
            item = recent[index]
            to_clipboard(item['text'], remember=False)
            say(tr('status_recopy_ok').format(label=item['label'], stamp=item['time'], chars=len(item['text'])), 'ok')

        def recopy_menu(event):
            load_recent()
            menu = tk.Menu(root, tearoff=0)
            if not recent:
                menu.add_command(label=tr('lbl_menu_empty'), state='disabled')
            for index, item in enumerate(recent):
                menu.add_command(label=f'{item["time"]} · {item["label"]}', command=lambda index=index: recopy(index))
            menu.tk_popup(event.x_root, event.y_root)

        def operate(action):
            with core.exclusive(install_dir / 'operations.lock'):
                settings = active_settings()
                return action(settings)

        def review_file(settings, candidate, summary=()):
            sha, description, baseline = preview(settings, candidate, current_lang[0])
            p = palette_ref[0]
            dialogue = tk.Toplevel(root)
            dialogue.title(tr('pc_win_title'))
            dialogue.configure(bg=p['bg'])
            dialogue.geometry('770x540')
            dialogue.minsize(560, 360)
            front(dialogue)
            banner(dialogue, 'pc', tr('pc_banner_title'), tr('pc_banner_sub').format(project=settings.project))
            bottom = ttk.Frame(dialogue)
            bottom.pack(side='bottom', fill='x')
            if summary:
                ttk.Label(dialogue, text='\n'.join(summary), justify='left', wraplength=740).pack(side='top', anchor='w', padx=8, pady=4)            
            text = tk.Text(
                dialogue, wrap='none',
                bg=p['entry_bg'], fg=p['entry_fg'], insertbackground=p['fg'],
                relief='flat', highlightthickness=1, highlightbackground=p['card_border'],
                padx=8, pady=6,
            )
            bar = ttk.Scrollbar(dialogue, orient='vertical', command=text.yview)
            bar.pack(side='right', fill='y')
            text.configure(yscrollcommand=bar.set)
            text.pack(fill='both', expand=True)
            text.insert('1.0', description)
            text.configure(state='disabled')

            approved = [False]

            def approve():
                enqueue(settings, install_dir, candidate, sha, baseline)
                approved[0] = True
                start_worker(install_dir)
                deadlines[candidate.name] = time.monotonic() + 180
                say(tr('pc_status_applying').format(name=candidate.name), 'work')
                dialogue.destroy()

            def closed(event):
                if str(event.widget) == str(dialogue) and not approved[0] and pending.pop(candidate.name, None) is not None:
                    say(tr('pc_status_cancelled'), 'idle')

            dialogue.bind('<Destroy>', closed)

            ttk.Button(bottom, text=tr('pc_btn_confirm'), command=guarded(approve)).pack(side='left', padx=8, pady=8)
            ttk.Button(bottom, text=tr('pc_btn_close'), command=dialogue.destroy).pack(side='left', padx=5, pady=8)

        def review():
            settings = active_settings()
            selected = filedialog.askopenfilename(parent=root, title=tr('pc_pick_title'),
                                                   initialdir=settings.downloads, filetypes=[(tr('pc_pick_zip'), '*.zip')])
            if selected:
                review_file(settings, Path(selected).resolve())

        def ask_text(title, prompt, label):
            p = palette_ref[0]
            top = tk.Toplevel(root)
            top.title(title)
            top.configure(bg=p['bg'])
            top.geometry('640x420')
            top.minsize(480, 300)
            front(top)
            ttk.Label(top, text=prompt, wraplength=610).pack(anchor='w', padx=8, pady=6)
            bottom = ttk.Frame(top)
            bottom.pack(side='bottom', fill='x')
            box = tk.Text(
                top, wrap='word',
                bg=p['entry_bg'], fg=p['entry_fg'], insertbackground=p['fg'],
                relief='flat', highlightthickness=1, highlightbackground=p['card_border'],
                padx=8, pady=6,
            )
            box.pack(fill='both', expand=True, padx=8)
            result = []

            def accept():
                result.append(box.get('1.0', 'end'))
                top.destroy()

            ttk.Button(bottom, text=label, command=accept).pack(side='left', padx=8, pady=8)
            ttk.Button(bottom, text=tr('btn_cancel'), command=top.destroy).pack(side='left')
            box.focus_set()
            root.wait_window(top)
            return result[0] if result else None

        def _legacy_transfer_for_role(role):
            role_names = {
                'architect': 'архитектор',
                'executor': 'исполнитель',
                'auditor': 'аудитор',
            }
            role_name = role_names[role]
            save_ui()

            def compose(settings):
                project = settings.project
                project_name = project.name
                current_task = task.get().strip()
                header = (
                    f'РОЛЬ: {role_name}. ПРОЕКТ: {project_name}. ВЕТКА: не подключена.\n'
                    'Работай только с указанным проектом. Не выдумывай ветки или уровни '
                    'достоверности: они пока не подключены.\n\n'
                )

                if role == 'auditor':
                    core.snapshot(project)
                    entries = core.journal_entries(project)
                    handoff = core.find_handoff(project)
                    cutoff = None
                    if handoff is not None:
                        try:
                            cutoff = handoff.stat().st_mtime
                        except OSError:
                            pass
                    newer = [
                        (stamp, line) for stamp, line in entries
                        if cutoff is not None and stamp > cutoff + 60
                        and 'начальное состояние' not in line
                    ]
                    warning = ''
                    if newer:
                        warning = (
                            f'Журнал новее последнего документа передачи: {len(newer)} записей. '
                            'Сверь раздел «ЗАПИСИ АВТОЖУРНАЛА ПРОЕКТА» ниже.\n\n'
                        )
                    journal_lines = [
                        line for _, line in entries if 'чат сообщил:' not in line
                    ]
                    shown = [
                        line for _, line in newer if 'чат сообщил:' not in line
                    ] if newer else journal_lines[-15:]
                    journal_text = '\n'.join(shown[-40:]) or '(нет записей автожурнала проекта)'
                    objective = current_task or 'Цель не задана.'
                    criterion = 'Критерий не задан: спроси у пользователя до проверки.'
                    return (
                        header + warning
                        + f'ИСХОДНАЯ ЦЕЛЬ: {objective}\n'
                        + f'КРИТЕРИЙ ГОТОВНОСТИ: {criterion}\n\n'
                        + 'ЗАПИСИ АВТОЖУРНАЛА ПРОЕКТА (без отчёта исполнителя):\n'
                        + journal_text + '\n\n'
                        + 'Сравнение до/после: журнал показывает имена файлов и счётчики изменений, '
                          'но не полный построчный diff.\n'
                        + 'RUN и тесты: отдельного реестра результатов, связанного с конкретными '
                          'правками, нет; результаты не добавлены.\n'
                        + 'Отчёт исполнителя и его выводы не включены. Отсутствие записи не доказывает '
                          'успешную проверку.\n\n'
                        + 'Ты только читаешь и сравниваешь материалы: не меняй файлы и не запускай команды.\n'
                        + 'Для проверки запроси у пользователя свежие фрагменты: `путь.py:функция`, '
                          '`путь.py:120-180`, `путь.py:карта` или `папка/`; не более трёх запросов за раз.\n'
                        + 'Проверь самостоятельно и укажи вывод с причинами.'
                    )

                snapshot_path = core.snapshot(project)
                light = snapshot_path.with_name(core.LIGHT_NAME).read_text(encoding='utf-8')
                map_heading = '## Карта проекта'
                project_map = (
                    map_heading + light.split(map_heading, 1)[1]
                    if map_heading in light else '(карта проекта недоступна)'
                )
                entries = core.journal_entries(project)
                journal = '\n'.join(line for _, line in entries[-20:]) or '(нет записей автожурнала)'
                base = (
                    f'ТЕКУЩАЯ ЗАДАЧА: {current_task or "не задана — спроси у пользователя"}\n\n'
                    + project_map + '\n\n'
                    + 'ПОСЛЕДНИЕ ЗАПИСИ АВТОЖУРНАЛА ПРОЕКТА:\n'
                    + journal
                )
                if role == 'architect':
                    instructions = (
                        '## Задача архитектора\n'
                        'Только анализ: не пиши и не исправляй код, не меняй файлы.\n'
                        'По текущей задаче, карте и журналу перечисли: сделано; предложено, но не '
                        'применено; проверено и не проверено; следующий шаг. Если факт не записан, '
                        'укажи «не зафиксировано».\n'
                        'Затем прими архитектурное решение и составь однозначное задание исполнителю.'
                    )
                else:
                    instructions = (
                        '## Задание исполнителю\n'
                        'Выполняй только текущую задачу и ограничения пользователя. Архитектурных '
                        'решений не принимай.\n'
                        'Разрешённые для изменения пути не заданы. До получения явного списка путей '
                        'от пользователя не меняй файлы — запроси список.\n\n'
                        + core.format_reminder(server_names())
                        + '\nИзменяй файлы только через помощника.'
                    )
                return header + base + '\n\n' + instructions

            text = operate(compose)
            to_clipboard(text)
            project_name = active_settings().project.name
            size_kb = len(text.encode('utf-8')) / 1024
            say(
                f'Скопировано для: {role_name}, проект {project_name}, {size_kb:.0f} КБ. '
                'Вставьте в нужный чат (Ctrl+V).'
            )

        def edit_task_card():
            settings = active_settings()
            project = settings.project
            branch = transfer_project_branch(project)
            card = read_task_card(install_dir, project, branch)
            window = tk.Toplevel(root)
            window.title(tr('tc_win_title'))
            window.configure(bg=palette_ref[0]['bg'])
            window.geometry('640x680')
            window.minsize(580, 600)
            window.maxsize(640, 100000)
            window.transient(root)
            front(window)
            ttk.Label(
                window,
                text=tr('tc_header').format(proj=project.name, branch=branch),
                wraplength=720, style='Muted.TLabel'
            ).pack(anchor='w', padx=12, pady=(10, 6))
            body = ttk.Frame(window)
            body.pack(fill='both', expand=True, padx=12)
            editors = {}
            heights = {
                'цель': 3, 'задание': 4, 'критерий': 3,
                'файлы': 4, 'ограничения': 3, 'следующий_шаг': 3,
            }
            for key, label in TASK_CARD_FIELDS:
                row = ttk.Frame(body)
                row.pack(fill='x', pady=3)
                field_label = ui_theme.TEXTS.get(current_lang[0], {}).get(f'tc_field_{key}', label)
                ttk.Label(row, text=field_label).pack(anchor='w')
                editor = tk.Text(
                    row, height=heights[key], wrap='word',
                    font=('Segoe UI', 9), undo=True,
                    bg=palette_ref[0]['entry_bg'], fg=palette_ref[0]['entry_fg'],
                    insertbackground=palette_ref[0]['fg'],
                    relief='flat', highlightthickness=1, highlightbackground=palette_ref[0]['card_border'],
                )
                editor.insert('1.0', card.get(key, ''))
                editor.pack(fill='x', expand=True)
                editors[key] = editor

            def save_card():
                values = {
                    key: editor.get('1.0', 'end-1c').strip()
                    for key, editor in editors.items()
                }
                try:
                    write_task_card(install_dir, project, branch, values)
                except (OSError, ValueError) as error:
                    failure(error)
                    return
                say(tr('tc_saved').format(proj=project.name, branch=branch))
                window.destroy()

            controls = ttk.Frame(window)
            controls.pack(fill='x', padx=12, pady=10)
            ttk.Button(controls, text=tr('tc_btn_save'), command=save_card).pack(side='right')
            ttk.Button(controls, text=tr('tc_btn_close'), command=window.destroy).pack(
                side='right', padx=8
            )
            window.protocol('WM_DELETE_WINDOW', window.destroy)
            window.grab_set()

        def transfer_for_role(role):
            role_names = {
                'general': tr('role_general'),
                'architect': tr('role_architect'),
                'executor': tr('role_executor'),
                'auditor': tr('role_auditor'),
            }
            role_name = role_names[role]
            save_ui()
            used_fallback = [False]
            skill_state = {
                'long': False, 'missing': False, 'project': None,
            }

            def compose(settings):
                project = settings.project
                branch = transfer_project_branch(project)
                card = read_task_card(install_dir, project, branch)
                servers = server_names(project)
                template, from_file = load_transfer_template(install_dir, role)
                used_fallback[0] = not from_file
                values = build_transfer_values(project, branch, role, card, servers)

                if role in ROLE_SKILL_FILES:
                    skill_core = load_role_skill_core(install_dir, role)
                    skill_missing = bool(skill_core) and '{навык}' not in template
                    skill_long = (
                        len(skill_core.splitlines()) > 15 or len(skill_core) > 1500
                    )
                    skill_state.update({
                        'long': skill_long,
                        'missing': skill_missing,
                        'project': project,
                    })
                    values['навык'] = skill_core
                    values['_append_skill_to_template'] = skill_missing

                    if skill_long:
                        warning = (
                            'Навык длинный, расходует лимит чата. '
                            'Нажмите «Сжать навык».'
                        )
                        previous = str(values.get('предупреждение', '') or '').strip()
                        values['предупреждение'] = '\n'.join(
                            item for item in (previous, warning) if item
                        )

                project_skills, project_skill_notes = load_project_skills(project)
                values['навыки_проекта'] = project_skills
                if project_skill_notes:
                    previous = str(values.get('предупреждение', '') or '').strip()
                    values['предупреждение'] = '\n'.join(
                        item for item in [previous] + project_skill_notes if item
                    )

                return render_transfer_template(template, values)

            text = operate(compose)
            if used_fallback[0]:
                say(tr('tr_fallback_used').format(role=role_name), 'idle')
            if skill_state['missing'] and skill_state['project'] is not None:
                record_skill_template_fallback(skill_state['project'], role)
            if skill_state['long']:
                messagebox.showwarning(
                    tr('tr_skill_long_title'),
                    tr('tr_skill_long_body'),
                    parent=root
                )

            to_clipboard(text)
            project_name = active_settings().project.name
            size_kb = len(text.encode('utf-8')) / 1024
            status = tr('tr_copied_status').format(
                role=role_name, proj=project_name, size=f'{size_kb:.0f}'
            )
            if skill_state['missing']:
                status += tr('tr_missing_skill_var')
            if skill_state['long']:
                status += tr('tr_long_skill_tail')
            say(status, 'warn' if skill_state['long'] else 'ok')

        def open_transfer_templates():
            folder = initialize_transfer_templates(install_dir)
            if os.name == 'nt':
                os.startfile(str(folder))
            else:
                subprocess.Popen(['xdg-open', str(folder)])

        def reset_transfer_templates():
            if not messagebox.askyesno(
                'Сбросить шаблоны',
                'Ваши правки шаблонов будут стёрты. Вернуть стандартные тексты всех четырёх шаблонов?',
                parent=root, default='no'
            ):
                return
            initialize_transfer_templates(install_dir, reset=True)
            say('Стандартные тексты четырёх шаблонов восстановлены.', 'idle')

        def open_role_skills():
            folder = initialize_role_skills(install_dir)
            if os.name == 'nt':
                os.startfile(str(folder))
            else:
                subprocess.Popen(['xdg-open', str(folder)])

        def reset_role_skills():
            if not messagebox.askyesno(
                'Сбросить навыки',
                'Ваши правки навыка будут стёрты. '
                'Вернуть стандартные тексты трёх ядер? Архивы останутся без изменений.',
                parent=root, default='no'
            ):
                return
            initialize_role_skills(install_dir, reset_cores=True)
            if skill_status_var is not None:
                skill_status_var.set(role_skill_size_summary(install_dir))
            say('Ядра трёх навыков восстановлены; архивы не изменены.', 'idle')

        def copy_skill_compression_request(role):
            role_names = {
                'architect': 'архитектор',
                'executor': 'исполнитель',
                'auditor': 'аудитор',
            }
            role_name = role_names[role]
            folder = initialize_role_skills(install_dir)
            core_path = folder / ROLE_SKILL_FILES[role][0]
            archive_path = folder / ROLE_SKILL_FILES[role][1]
            core_text = core_path.read_text(encoding='utf-8').strip()
            archive_text = archive_path.read_text(encoding='utf-8').strip() or 'пока пуст'
            prompt = (
                f'СЖАТИЕ НАВЫКА: {role_name}\n\n'
                'ТЕКУЩЕЕ ЯДРО:\n' + core_text + '\n\n'
                'АРХИВ УРОКОВ:\n' + archive_text + '\n\n'
                'Слей повторы и полезные уроки в короткое ядро: не больше 15 строк '
                'и 1500 знаков. Ничего не ослабляй: сохраняй ограничения по '
                'подтверждениям, RUN, проверкам и секретам. Не добавляй данные '
                'проекта или предположения. Верни только один SKILL-блок в code fence. '
                'В заголовке замени слово «роль» на указанную роль: '
                '`=== SKILL: роль ===`, затем строки нового ядра, '
                'затем `=== END SKILL ===`. Не копируй этот образец как содержимое ядра.'
            )
            to_clipboard(prompt)
            say(
                f'Скопирован запрос на сжатие навыка «{role_name}» вместе с архивом. '
                'Вставь в чат; архив попадёт в чат только при этом действии.',
                'idle'
            )

        def open_skill_compression_menu():
            menu = tk.Menu(root, tearoff=False)
            for role, label in (
                ('architect', 'Архитектор'),
                ('executor', 'Исполнитель'),
                ('auditor', 'Аудитор'),
            ):
                menu.add_command(
                    label=label,
                    command=lambda selected=role: copy_skill_compression_request(selected)
                )
            menu.tk_popup(root.winfo_pointerx(), root.winfo_pointery())

        def remind_format():
            to_clipboard(core.format_reminder(server_names()))
            say(tr('status_format_copied'))

        collect_button_ref = [None]
        collect_reset_after = [None]

        def reset_collect_button():
            collect_reset_after[0] = None
            btn = collect_button_ref[0]
            if btn is not None and btn.winfo_exists():
                btn.configure(text=tr('btn_collect_files'), style='Accent.TButton')

        def highlight_collect_button(count):
            btn = collect_button_ref[0]
            if btn is None or not btn.winfo_exists():
                return
            if collect_reset_after[0] is not None:
                try:
                    root.after_cancel(collect_reset_after[0])
                except tk.TclError:
                    pass
            btn.configure(text=f'{tr("btn_collect_files")} ({count})!', style='Warn.TButton')
            collect_reset_after[0] = root.after(6000, reset_collect_button)

        def collect_requests(request_text, auto=False):
            settings = active_settings()
            project_tag = f'{tr("project_prefix")}: {settings.project.name}'
            found, missing = core.find_requested(settings.project, request_text)
            if not found and not auto:
                missing_info = (
                    tr('status_ask_files_missing').format(items=', '.join(missing))
                    if missing else ''
                )
                entered = ask_text(
                    tr('status_ask_files_title'),
                    tr('status_ask_files_prompt').format(
                        tag=project_tag, folder=settings.project,
                        chars=len(request_text), missing=missing_info,
                    ),
                    tr('btn_collect_to_clip')
                )
                if not entered or not entered.strip():
                    return
                found, missing = core.find_requested(settings.project, entered)
            if not found:
                missing_text = (tr('status_missing_prefix') + ', '.join(missing) + '. ') if missing else ''
                report = f'Не удалось собрать файлы (Проект: {settings.project.name}). ' + (
                    ('Не найдены: ' + ', '.join(missing) + '. ') if missing else ''
                )
                try:
                    to_clipboard(report)
                except Exception:
                    say(tr('status_nothing_collected').format(tag=project_tag) + ' ' + tr('status_nothing_clip_fail') + missing_text, 'warn')
                else:
                    say(tr('status_nothing_collected').format(tag=project_tag) + ' ' + tr('status_nothing_in_clip') + missing_text, 'warn')
                return
            big = core.large_files(settings.project, '\n'.join(found))
            if big:
                front(root)
                listing = '\n'.join(
                    tr('lbl_approx_tokens').format(
                        name=name, size=core.kib(size), tokens=core.approx_tokens(size)
                    ) for name, size in big
                )
                if not messagebox.askyesno(
                    tr('msg_large_files_title'),
                    tr('msg_large_files_body').format(listing=listing),
                    parent=root, default='no'
                ):
                    skipped_names = {name for name, size in big}
                    found = [item for item in found if item not in skipped_names]
                    missing = missing + [tr('lbl_large_skipped').format(name=name) for name, size in big]
            text, problems = core.bundle_text(settings.project, '\n'.join(found)) if found else ('', [])
            missing_text = (tr('status_missing_prefix') + ', '.join(missing) + '. ') if missing else ''
            problem_text = (tr('status_problems_prefix') + '; '.join(problems) + '. ') if problems else ''
            if text:
                payload = text
                if missing_text or problem_text:
                    payload += f'\n\nПримечание сборки ({project_tag}): файлы собраны не полностью. ' + missing_text + problem_text
                size_kb = max(1, round(len(payload.encode('utf-8')) / 1024))
                count = max(0, len(found) - len(problems))
                try:
                    to_clipboard(payload)
                except Exception:
                    say(tr('status_collected_clip_fail').format(tag=project_tag) + missing_text + problem_text, 'warn')
                else:
                    reset_collect_button()
                    extra = tr('status_missing_copied') if missing_text or problem_text else ''
                    # Сбор прошёл — всегда зелёный со звуком успеха.
                    # Тяжёлый пакет помечаем словами про токены, а не цветом (цвет = ошибка).
                    tokens = core.approx_tokens(len(payload))
                    heavy_note = tr('status_heavy_request') if size_kb >= 10 else ''
                    if auto:
                        base_msg = tr('status_collected').format(count=count, size=size_kb, tokens=tokens)
                        say(base_msg + heavy_note + extra + ' ' + missing_text + problem_text, 'ok')
                    else:
                        base_msg = tr('status_collected_manual').format(count=count, size=size_kb, tokens=tokens)
                        say(f'{base_msg}{heavy_note}{extra} {missing_text}{problem_text}', 'ok')
            else:
                report = f'Не удалось собрать файлы ({project_tag}). ' + missing_text + problem_text
                try:
                    to_clipboard(report)
                except Exception:
                    say(tr('status_nothing_collected').format(tag=project_tag) + ' ' + tr('status_nothing_clip_fail')
                        + missing_text + problem_text, 'warn')
                else:
                    say(tr('status_nothing_collected').format(tag=project_tag) + ' ' + tr('status_nothing_in_clip')
                        + missing_text + problem_text, 'warn')

        def files_for_chat():
            if '=== РЕЗУЛЬТАТ ЗАПУСКА' in read_clip(1):
                say(tr('status_run_result_in_clip'))
                return
            request = read_clip()
            settings = active_settings()
            found, _ = core.find_requested(settings.project, request)
            if not found:
                time.sleep(0.4)
                request = read_clip()
            collect_requests(request, auto=False)

        def apply_files(files, notes=(), summary=()):
            settings = active_settings()
            data = core.bundle_zip(files)
            name = f'HELPER_buffer_{time.strftime("%H%M%S")}_{uuid4().hex[:4]}.zip'
            payload, scripts, build = core.unpack(name, data)
            if all(core.current(core.target(settings.project, item)) == body for item, body in payload.items()):
                say(tr('status_no_file_changes'))
                return
            info = worker_info(install_dir)
            if worker_running(install_dir) and info.get('project') and (
                    os.path.normcase(info['project']) != os.path.normcase(str(settings.project))):
                say(tr('status_wrong_project').format(worker_proj=info['project'], proj=settings.project), 'warn')
                return
            if worker_running(install_dir) and info.get('code') != code_stamp(install_dir):
                add_event('warn', tr('status_old_worker'))
            expected[name] = {p.as_posix(): core.digest(b) for p, b in payload.items()}
            warned[name] = [line for line in summary if 'ВНИМАНИЕ' in line]
            detail[name] = '; '.join(
                core.change_detail(settings.project, p.as_posix(), body,
                                   sum(1 for line in summary if ', правка ' in line and Path(line.split(',')[0]).name == p.name))
                for p, body in payload.items())
            try:
                core.add_notes(settings.project, notes)
                if notes:
                    add_event('idle', tr('status_note_saved').format(count=len(notes)))
            except OSError as error:
                add_event('warn', tr('status_note_error').format(error=error))
            path = settings.downloads / name
            core.atomic(path, data)
            pending[name] = ', '.join(p.as_posix() for p in payload)
            if core.auto_allowed(payload, scripts, build):
                say(tr('status_applying_docs').format(files=', '.join(p.as_posix() for p in payload)), 'work')
                for line in summary:
                    add_event('idle', line)
            else:
                say(tr('status_review_prompt').format(count=len(payload)), 'work')
                review_file(settings, path, summary)

        running = [False]

        def confirm_run(title, profile, commands, target_warning='', conflicts=None):
            """Возвращает разрешения на жёлтые/опасные команды или None при отмене."""
            conflicts = conflicts or {}
            rated = []
            for index, command in enumerate(commands):
                level, why = core.command_level(command, profile.get('path', ''))
                if index in conflicts:
                    level = 'danger'
                    why = 'ПЕРЕСЕЧЕНИЕ ПРОФИЛЕЙ: ' + '; '.join(conflicts[index]) + (f' ({why})' if why else '')
                rated.append((command, level, why))
            risky = [item for item in rated if item[1] == 'danger']
            remembered = {str(item).strip() for item in profile.get('run_remembered', [])}
            remembered_yellow = [
                item for item in rated
                if item[1] == 'yellow' and item[0].strip() in remembered
            ]
            yellow = [
                item for item in rated
                if item[1] == 'yellow' and item[0].strip() not in remembered
            ]
            if not risky and not yellow and not target_warning:
                return bool(remembered_yellow), False
            p = palette_ref[0]
            top = tk.Toplevel(root)
            top.title(tr('run_win_title'))
            top.configure(bg=p['bg'])
            top.minsize(620, 400)
            where = f'{profile["name"]} ({profile["host"]}' + (
                tr('run_folder_suffix').format(path=profile['path']) if profile['path'] else ''
            ) + ')'
            header_kind = 'prod' if profile.get('prod') else 'globe'
            header_title = tr('run_banner_prod' if profile.get('prod') else 'run_banner_dev').format(name=profile['name'])
            banner(top, header_kind, header_title, where)
            ttk.Label(
                top,
                text=tr('run_timeout_info').format(
                    title=title,
                    t_cmd=profile.get('timeout', '60'),
                    t_total=profile.get('total', '300'),
                ),
                wraplength=650,
                font=('Segoe UI', 10, 'bold'),
            ).pack(anchor='w', padx=8, pady=6)
            if target_warning:
                ttk.Label(top, text=target_warning, wraplength=650, foreground=p['vps_err_fg'],
                          font=('Segoe UI', 10, 'bold')).pack(anchor='w', padx=8, pady=(0, 6))
            answer = []
            remember_yellow = tk.BooleanVar(value=False)

            def choose(value):
                if (isinstance(value, tuple) and value and value[0]
                        and yellow and remember_yellow.get()):
                    try:
                        profiles = core.load_servers(install_dir)
                        saved_profile = dict(profiles.get(profile['name'], profile))
                        existing = saved_profile.get('run_remembered', [])
                        if isinstance(existing, str):
                            existing = existing.splitlines()
                        new_commands = [command.strip() for command, _, _ in yellow]
                        saved_profile['run_remembered'] = list(dict.fromkeys(
                            str(item).strip()
                            for item in list(existing) + new_commands
                            if str(item).strip()
                        ))
                        profiles[profile['name']] = saved_profile
                        core.save_servers(install_dir, profiles)
                        profile['run_remembered'] = saved_profile['run_remembered']
                    except (OSError, ValueError) as error:
                        say(tr('run_remember_err').format(error=error), 'warn')
                answer.append(value)
                top.destroy()

            buttons = ttk.Frame(top)
            buttons.pack(side='bottom', fill='x', padx=8, pady=8)
            box_frame = ttk.Frame(top)
            box_frame.pack(fill='both', expand=True, padx=8)
            box = tk.Text(
                box_frame, wrap='word', height=12,
                bg=p['entry_bg'], fg=p['entry_fg'],
                relief='flat', highlightthickness=1, highlightbackground=p['card_border'],
                padx=6, pady=4,
            )
            box_scroll = ttk.Scrollbar(box_frame, command=box.yview)
            box.configure(yscrollcommand=box_scroll.set)
            box.pack(side='left', fill='both', expand=True)
            box_scroll.pack(side='right', fill='y')
            box.tag_configure('danger', foreground=p['vps_err_fg'])
            box.tag_configure('yellow', foreground=p['warn'])
            box.tag_configure('safe', foreground=p['status_ok_fg'])
            for command, level, why in rated:
                if level == 'read':
                    box.insert('end', tr('run_line_read').format(cmd=command), 'safe')
                elif level == 'yellow' and command.strip() in remembered:
                    box.insert('end', tr('run_line_remembered').format(cmd=command), 'safe')
                elif level == 'yellow':
                    box.insert('end', tr('run_line_yellow').format(cmd=command, why=why), 'yellow')
                else:
                    box.insert('end', tr('run_line_danger').format(cmd=command, why=why), 'danger')
            box.configure(state='disabled')
            if yellow:
                ttk.Checkbutton(
                    top,
                    text=tr('run_chk_remember').format(name=profile['name']),
                    variable=remember_yellow
                ).pack(side='bottom', anchor='w', padx=8, pady=4)
            if risky:
                is_dark = (p['bg'] == ui_theme.THEMES['dark']['bg'])
                armed_bg = '#991B1B' if is_dark else '#fce4e4'
                armed_fg = '#FFFFFF' if is_dark else '#7a0019'
                ttk.Label(top, text=tr('run_danger_hint'),
                          wraplength=640, foreground=p['vps_err_fg']).pack(side='bottom', anchor='w', padx=8)
                confirm_value = tk.BooleanVar(value=False)
                run_button = tk.Button(
                    buttons, text=tr('run_btn_exec_danger'),
                    bg=p['btn_bg'], fg=p['fg_muted'],
                    activebackground=armed_bg, activeforeground=armed_fg,
                    disabledforeground=p['fg_muted'],
                    relief='solid', bd=1, font=('Segoe UI', 10, 'bold'),
                    state='disabled',
                    command=lambda: choose((bool(yellow or remembered_yellow), True)))
                run_button.pack(side='left', padx=8)
                ttk.Checkbutton(top, text=tr('run_chk_confirm_risk'),
                                variable=confirm_value).pack(side='bottom', anchor='w', padx=8, pady=4)
                confirm_value.trace_add('write', lambda *_: run_button.configure(
                    state='normal' if confirm_value.get() else 'disabled',
                    bg=armed_bg if confirm_value.get() else p['btn_bg'],
                    fg=armed_fg if confirm_value.get() else p['fg_muted']))
                ttk.Button(buttons, text=tr('run_btn_exec_safe'),
                           command=lambda: choose((bool(yellow or remembered_yellow), False))).pack(side='left')
            else:
                ttk.Button(buttons, text=tr('run_btn_exec'), command=lambda: choose((True, False))).pack(side='left')
            ttk.Button(buttons, text=tr('run_btn_cancel'), command=top.destroy).pack(side='left', padx=8)
            front(top)
            root.wait_window(top)
            return answer[0] if answer else None

        def run_in_thread(job):
            """Запускает job() в потоке, окно при этом не замирает. Возвращает результат job или текст ошибки."""
            outcome = []

            def work():
                try:
                    outcome.append(job())
                except Exception as error:
                    outcome.append(error)

            threading.Thread(target=work, daemon=True).start()
            while not outcome:
                root.update()
                time.sleep(0.05)
            return outcome[0]

        def run_servers(text):
            if running[0]:
                say(tr('status_run_already_busy'), 'idle')
                return
            servers = core.load_servers(install_dir)
            for title, name, commands in core.parse_runs(text):
                if servers and (
                    not name.strip()
                    or name.strip().casefold() not in {key.casefold() for key in servers}
                ):
                    dialog = tk.Toplevel(root)
                    dialog.title('Выбор сервера')
                    dialog.configure(bg=palette_ref[0]['bg'])
                    dialog.transient(root)
                    dialog.resizable(False, False)
                    ttk.Label(
                        dialog,
                        text=f'Имя «{name or "пусто"}» не найдено. Выбери профиль:'
                    ).pack(anchor='w', padx=12, pady=(12, 6))
                    selected_name = tk.StringVar(value='')
                    selector = ttk.Combobox(
                        dialog, textvariable=selected_name,
                        values=list(servers), state='readonly', width=36
                    )
                    selector.pack(fill='x', padx=12, pady=6)
                    result = []
                    buttons = ttk.Frame(dialog)
                    buttons.pack(fill='x', padx=12, pady=12)

                    def accept_selection():
                        value = selected_name.get().strip()
                        if value:
                            result.append(value)
                            dialog.destroy()

                    choose_button = ttk.Button(
                        buttons, text='Выбрать сервер',
                        command=accept_selection, state='disabled'
                    )
                    choose_button.pack(side='left')
                    ttk.Button(
                        buttons, text='Отмена', command=dialog.destroy
                    ).pack(side='right')
                    selector.bind(
                        '<<ComboboxSelected>>',
                        lambda event: choose_button.configure(
                            state='normal' if selected_name.get().strip() else 'disabled'
                        )
                    )
                    dialog.protocol('WM_DELETE_WINDOW', dialog.destroy)
                    dialog.grab_set()
                    selector.focus_set()
                    root.wait_window(dialog)
                    selected = result[0] if result else None
                    if selected is None or not selected.strip():
                        say(f'Выбор сервера отменён; блок RUN «{title}» не запущен.', 'warn')
                        continue
                    name = selected.strip()
                try:
                    profile = core.pick_server(servers, name)
                except ValueError as error:
                    say(f'Блок RUN «{title}» не запущен: {error}', 'warn')
                    to_clipboard(f'=== РЕЗУЛЬТАТ ЗАПУСКА: {title} ===\nНе запущено: {error}\n=== КОНЕЦ РЕЗУЛЬТАТА ===\n')
                    continue

                local_project = active_settings().project
                remote_project = str(profile.get('path', '')).strip()
                target_warning = ''
                if not core.server_matches_project(profile, local_project):
                    target_warning = (
                        f'ВНИМАНИЕ: открыт проект «{local_project.name}», а сервер «{profile["name"]}» '
                        f'(папка {remote_project or "не указана"}) к нему не привязан. '
                        'Команды выполнятся на сервере и могут затронуть другой проект.'
                    )
                if profile.get('prod'):
                    prod_note = f'БОЕВОЙ СЕРВЕР «{profile["name"]}»: проверь команды и путь перед запуском.'
                    target_warning = (target_warning + '\n' + prod_note) if target_warning else prod_note
                conflicts = core.run_cross_profile_conflicts(profile, commands, servers)

                forbidden = {str(item).strip() for item in profile.get('run_forbidden', [])}
                blocked = [command.strip() for command in commands if command.strip() in forbidden]
                if blocked:
                    blocked_text = ', '.join(f'«{command}»' for command in blocked)
                    say(f'Блок RUN «{title}» не запущен: профиль «{profile["name"]}» запрещает {blocked_text}.',
                        'warn')
                    blocked_results = [
                        dict(command=cmd, code=None, out='', err='', seconds=0.0,
                             note=f'запрещено профилем «{profile["name"]}»')
                        for cmd in blocked
                    ]
                    to_clipboard(core.format_run_result(title, profile['name'], blocked_results))
                    continue
                shown = title + (f' (в блоке указано «{name}», использую {profile["name"]})'
                                 if name.strip().lower() != profile['name'].lower() else '')
                permissions = confirm_run(shown, profile, commands, target_warning=target_warning, conflicts=conflicts)
                if permissions is None:
                    say(tr('status_run_cancelled').format(title=title), 'idle')
                    continue
                running[0] = True
                say(tr('status_run_running').format(title=title, server=profile['name']), 'work')
                try:
                    allow_yellow, allow_danger = permissions
                    results = run_in_thread(lambda: core.execute_run(
                        profile, commands, allow_danger=allow_danger, allow_yellow=allow_yellow, servers=servers))
                finally:
                    running[0] = False
                if isinstance(results, Exception):
                    raise RuntimeError(tr('status_run_failed').format(results=results))
                to_clipboard(core.format_run_result(title, profile['name'], results))
                problems = core.run_problems(results)
                if problems:
                    say(tr('status_run_err').format(title=title, problems='; '.join(problems[:3])), 'warn')
                else:
                    say(tr('status_run_ok').format(title=title, count=len(results)), 'ok')

        def servers_dialog():
            servers = core.load_servers(install_dir)
            p = palette_ref[0]
            top = tk.Toplevel(root)
            top.title(tr('srv_win_title'))
            top.configure(bg=p['bg'])
            top.minsize(640, 560)
            top.maxsize(640, 100000)
            front(top)
            banner(top, 'globe', tr('srv_banner_title'), tr('srv_banner_sub'))
            names = tk.Variable(value=list(servers))
            listbox = tk.Listbox(
                top, listvariable=names, exportselection=False, width=14,
                bg=p['entry_bg'], fg=p['entry_fg'],
                selectbackground=p['accent'], selectforeground='#FFFFFF',
                relief='flat', highlightthickness=1, highlightbackground=p['card_border'],
            )
            listbox.pack(side='left', fill='y', padx=8, pady=8)
            form = ttk.Frame(top)
            form.pack(side='left', fill='both', expand=True, padx=(0, 8), pady=8)
            fields = {}
            for key, label in (('name', tr('srv_lbl_name')), ('host', tr('srv_lbl_host')),
                               ('port', tr('srv_lbl_port')), ('path', tr('srv_lbl_path')),
                               ('local_project', tr('srv_lbl_local_project')),
                               ('key', tr('srv_lbl_key')),
                               ('timeout', tr('srv_lbl_timeout')),
                               ('total', tr('srv_lbl_total'))):
                ttk.Label(form, text=label).pack(anchor='w')
                fields[key] = tk.StringVar()
                if key == 'local_project':
                    row_lp = ttk.Frame(form)
                    row_lp.pack(fill='x', pady=(0, 4))
                    ttk.Entry(row_lp, textvariable=fields[key]).pack(side='left', fill='x', expand=True)
                    ttk.Button(
                        row_lp, text=tr('srv_btn_current_proj'),
                        command=lambda v=fields[key]: v.set(str(active_settings().project)) if (install_dir / CONFIG).is_file() else None
                    ).pack(side='left', padx=(6, 0))
                else:
                    ttk.Entry(form, textvariable=fields[key]).pack(fill='x', pady=(0, 4))
            prod_var = tk.BooleanVar(value=False)
            ttk.Checkbutton(
                form,
                text=tr('srv_chk_prod'),
                variable=prod_var
            ).pack(anchor='w', pady=(0, 4))
            run_lists = {}
            for key, label in (
                    ('run_allowed', tr('srv_lbl_run_allowed')),
                    ('run_forbidden', tr('srv_lbl_run_forbidden')),
                    ('run_remembered', tr('srv_lbl_run_remembered'))):
                ttk.Label(form, text=label).pack(anchor='w')
                run_lists[key] = tk.Text(
                    form, height=3, wrap='none',
                    bg=p['entry_bg'], fg=p['entry_fg'], insertbackground=p['fg'],
                    relief='flat', highlightthickness=1, highlightbackground=p['card_border'],
                )
                run_lists[key].pack(fill='x', pady=(0, 4))
            info = tk.StringVar(value=tr('srv_info_default'))
            ttk.Label(form, textvariable=info, wraplength=400, style='Muted.TLabel').pack(anchor='w')

            def picked_name():
                picked = listbox.curselection()
                return list(servers)[picked[0]] if picked else None

            def fill(event=None):
                profile = servers.get(picked_name(), {})
                for key, variable in fields.items():
                    variable.set(profile.get(key, ''))
                prod_var.set(bool(profile.get('prod')))
                for key, widget in run_lists.items():
                    widget.delete('1.0', 'end')
                    widget.insert('1.0', '\n'.join(profile.get(key, [])))

            def current():
                profile = {key: variable.get() for key, variable in fields.items()}
                profile['prod'] = prod_var.get()
                for key, widget in run_lists.items():
                    profile[key] = [
                        line.strip()
                        for line in widget.get('1.0', 'end-1c').splitlines()
                        if line.strip()
                    ]
                return core.check_profile(profile)

            def save_one():
                try:
                    old = picked_name()
                    base = dict(servers.get(old, {}))
                    base.pop('prod', None)
                    base.pop('local_project', None)
                    profile = core.check_profile({**base, **current()})
                    if old and old != profile['name']:
                        servers.pop(old)
                    servers[profile['name']] = profile
                    core.save_servers(install_dir, servers)
                    names.set(list(servers))
                    info.set(tr('srv_saved').format(name=profile['name']))
                except (ValueError, OSError) as error:
                    info.set(str(error))

            def delete_one():
                old = picked_name()
                if old:
                    servers.pop(old)
                    core.save_servers(install_dir, servers)
                    names.set(list(servers))
                    fill()
                    info.set(tr('srv_deleted').format(name=old))

            def new_one():
                listbox.selection_clear(0, 'end')
                fill()

            def test_one():
                try:
                    profile = current()
                except ValueError as error:
                    info.set(str(error))
                    return
                info.set(tr('srv_checking'))
                top.update()
                item = run_in_thread(lambda: core.run_remote(profile, 'echo ok', 20))
                if isinstance(item, Exception):
                    info.set(tr('srv_check_err').format(error=item))
                elif item['code'] == 0 and 'ok' in item['out']:
                    info.set(tr('srv_check_ok'))
                else:
                    info.set('✗ ' + (item['note'] or item['err'].strip() or tr('srv_check_code').format(code=item['code'])))

            listbox.bind('<<ListboxSelect>>', fill)
            top.bind('<Destroy>', lambda event: (refresh_servers(), check_links()) if str(event.widget) == str(top) else None)
            buttons = ttk.Frame(form)
            buttons.pack(fill='x', pady=(6, 0))
            for text, action in ((tr('srv_btn_save'), save_one), (tr('srv_btn_new'), new_one),
                                 (tr('srv_btn_delete'), delete_one), (tr('srv_btn_test'), test_one),
                                 (tr('srv_btn_close'), top.destroy)):
                ttk.Button(buttons, text=text, command=action).pack(side='left', padx=(0, 3))

        def offer_role_rule(role, proposed_rule):
            role_labels = {
                'архитектор': 'архитектора',
                'исполнитель': 'исполнителя',
                'аудитор': 'аудитора',
            }
            label = role_labels[role]
            rule = proposed_rule.strip()

            while True:
                if not rule or len(rule) > 200 or '\n' in rule or '\r' in rule:
                    add_event('warn', 'Правило не добавлено: нужна одна строка до 200 знаков.')
                    return
                if core.role_rule_weakens_security(rule):
                    messagebox.showwarning(
                        'Правило отклонено',
                        'Правило отклонено: ослабляет защиту',
                        parent=root
                    )
                    return

                role_keys = {
                    'архитектор': 'architect',
                    'исполнитель': 'executor',
                    'аудитор': 'auditor',
                }
                skill_key = role_keys[role]
                folder = initialize_role_skills(install_dir)
                core_path = folder / ROLE_SKILL_FILES[skill_key][0]
                archive_path = folder / ROLE_SKILL_FILES[skill_key][1]
                try:
                    current_core = core_path.read_text(encoding='utf-8')
                except (OSError, UnicodeError) as error:
                    add_event('warn', f'Не удалось прочитать ядро навыка: {error}')
                    return

                core_line = rule if rule.startswith(('- ', '• ')) else '- ' + rule
                core_available = (
                    len(current_core.splitlines()) < 15
                    and len(current_core.rstrip()) + len(core_line) + 1 <= 1500
                )
                choice = [None]
                window = tk.Toplevel(root)
                window.title('Новое правило навыка')
                window.transient(root)
                front(window)
                window.grab_set()
                ttk.Label(
                    window,
                    text=f'Добавить правило в навык {label}:\n\n«{rule}»?',
                    wraplength=440, justify='left', padding=12
                ).pack(fill='x')
                if not core_available:
                    ttk.Label(
                        window,
                        text='Ядро заполнено. Сожми его, чтобы добавить правило в ядро.',
                        foreground=GREY, padding=(12, 0, 12, 8)
                    ).pack(anchor='w')
                buttons = ttk.Frame(window, padding=10)
                buttons.pack(fill='x')

                def choose(value):
                    choice[0] = value
                    window.destroy()

                ttk.Button(
                    buttons, text='В ядро',
                    state='normal' if core_available else 'disabled',
                    command=lambda: choose('core')
                ).pack(side='left', padx=(0, 6))
                ttk.Button(
                    buttons, text='Только в архив',
                    command=lambda: choose('archive')
                ).pack(side='left', padx=6)
                ttk.Button(
                    buttons, text='Изменить',
                    command=lambda: choose('edit')
                ).pack(side='left', padx=6)
                ttk.Button(
                    buttons, text='Нет',
                    command=lambda: choose('no')
                ).pack(side='right')
                window.protocol('WM_DELETE_WINDOW', lambda: choose('no'))
                root.wait_window(window)

                if choice[0] == 'edit':
                    edited = simpledialog.askstring(
                        'Изменить правило', 'Правило (одна строка, до 200 знаков):',
                        initialvalue=rule, parent=root
                    )
                    if edited is None:
                        return
                    rule = edited.strip()
                    continue
                if choice[0] not in ('core', 'archive'):
                    return

                try:
                    if choice[0] == 'core':
                        if not core_available:
                            add_event('warn', 'Ядро заполнено. Сожми навык перед добавлением.')
                            return
                        updated = current_core.rstrip() + '\n' + core_line + '\n'
                        core_path.write_text(updated, encoding='utf-8')
                        destination = 'ядро'
                    else:
                        with archive_path.open('a', encoding='utf-8', newline='\n') as stream:
                            stream.write(
                                f'- {time.strftime("%Y-%m-%d %H:%M")} {rule}\n'
                            )
                        destination = 'архив'
                except OSError as error:
                    add_event('warn', f'Правило не записано: {error}')
                    return

                status = f'Правило добавлено в навык {label} ({destination})'
                try:
                    core.add_notes(active_settings().project, [status])
                except (OSError, ValueError):
                    pass
                if skill_status_var is not None:
                    skill_status_var.set(role_skill_size_summary(install_dir))
                add_event('ok', status)
                return

        def offer_skill_compression(role, proposed_core):
            role_keys = {
                'архитектор': 'architect',
                'исполнитель': 'executor',
                'аудитор': 'auditor',
            }
            role_key = role_keys[role]
            role_name = role
            proposed_core = proposed_core.strip()
            if (
                not proposed_core
                or len(proposed_core.splitlines()) > 15
                or len(proposed_core) > 1500
            ):
                messagebox.showwarning(
                    'Сжатое ядро слишком длинное',
                    'Ядро должно быть не больше 15 строк и 1500 знаков. '
                    'Оно не обрезано и не сохранено.',
                    parent=root
                )
                return

            folder = initialize_role_skills(install_dir)
            core_path = folder / ROLE_SKILL_FILES[role_key][0]
            archive_path = folder / ROLE_SKILL_FILES[role_key][1]
            try:
                previous_core = core_path.read_text(encoding='utf-8')
            except (OSError, UnicodeError) as error:
                add_event('warn', f'Не удалось прочитать ядро навыка: {error}')
                return
            if core.skill_compression_weakens_security(previous_core, proposed_core):
                messagebox.showwarning(
                    'Сжатие отклонено',
                    'Правило отклонено: ослабляет защиту. Ядро и архив не изменены.',
                    parent=root
                )
                return

            p = palette_ref[0]
            dialog = tk.Toplevel(root)
            dialog.title(f'Сжатие навыка: {role_name}')
            dialog.configure(bg=p['bg'])
            dialog.transient(root)
            front(dialog)
            dialog.grab_set()
            columns = ttk.Frame(dialog, padding=10)
            columns.pack(fill='both', expand=True)
            columns.columnconfigure(0, weight=1)
            columns.columnconfigure(1, weight=1)
            for column, title, body in (
                (0, 'БЫЛО — текущее ядро', previous_core),
                (1, 'СТАНЕТ — предложенное ядро', proposed_core),
            ):
                pane = ttk.Frame(columns)
                pane.grid(row=0, column=column, sticky='nsew', padx=5)
                ttk.Label(pane, text=title).pack(anchor='w', pady=(0, 4))
                text_box = tk.Text(
                    pane, height=17, width=42, wrap='word',
                    bg=p['entry_bg'], fg=p['entry_fg'],
                    relief='flat', highlightthickness=1, highlightbackground=p['card_border'],
                )
                text_box.pack(fill='both', expand=True)
                text_box.insert('1.0', body)
                text_box.configure(state='disabled')
            decision = [False]

            def close_dialog(accept=False):
                decision[0] = accept
                dialog.destroy()

            buttons = ttk.Frame(dialog, padding=(10, 0, 10, 10))
            buttons.pack(fill='x')
            ttk.Button(
                buttons, text='Да, заменить ядро',
                command=lambda: close_dialog(True)
            ).pack(side='left')
            ttk.Button(
                buttons, text='Нет',
                command=lambda: close_dialog(False)
            ).pack(side='right')
            dialog.protocol('WM_DELETE_WINDOW', lambda: close_dialog(False))
            root.wait_window(dialog)
            if not decision[0]:
                return

            try:
                current_core = core_path.read_text(encoding='utf-8')
            except (OSError, UnicodeError) as error:
                add_event('warn', f'Не удалось повторно прочитать ядро: {error}')
                return
            if current_core != previous_core:
                messagebox.showwarning(
                    'Сжатие отменено',
                    'Ядро изменилось во время просмотра. Повтори сжатие, чтобы '
                    'не перезаписать новые правки.',
                    parent=root
                )
                return
            if core.skill_compression_weakens_security(current_core, proposed_core):
                messagebox.showwarning(
                    'Сжатие отклонено',
                    'Правило отклонено: ослабляет защиту. Ядро и архив не изменены.',
                    parent=root
                )
                return

            try:
                stamp = time.strftime('%Y-%m-%d %H:%M:%S')
                if previous_core.strip():
                    with archive_path.open('a', encoding='utf-8', newline='\n') as stream:
                        stream.write(f'\n=== {stamp} прежнее ядро ===\n')
                        stream.write(previous_core.rstrip() + '\n')
                core.atomic(
                    core_path,
                    (proposed_core.rstrip() + '\n').encode('utf-8')
                )
            except (OSError, ValueError) as error:
                add_event('warn', f'Сжатие не сохранено: {error}')
                return

            status = f'Навык {role_name} сжат; прежнее ядро сохранено в архиве.'
            try:
                core.add_notes(active_settings().project, [status])
            except (OSError, ValueError):
                pass
            if skill_status_var is not None:
                skill_status_var.set(role_skill_size_summary(install_dir))
            add_event('ok', status)

        def apply_from_clipboard():
            clip = core.normalize_clip(read_clip())
            proposed_rules = core.parse_role_rules(clip)
            for role, rule in proposed_rules:
                offer_role_rule(role, rule)
            proposed_skills = core.parse_skill_blocks(clip)
            for role, skill in proposed_skills:
                offer_skill_compression(role, skill)
            has_runs = '=== RUN:' in clip
            files, summary = (core.resolve_answer(clip, active_settings().project)
                              if '=== EDIT:' in clip or '=== FILE:' in clip else (None, []))
            notes = core.parse_notes(clip)
            if (proposed_rules or proposed_skills) and files is None and not has_runs and not notes:
                return
            if files is None and not has_runs and notes:
                core.add_notes(active_settings().project, notes)
                say(tr('status_note_saved').format(count=len(notes)), 'ok')
                return
            if files is None and not has_runs:
                raise ValueError(tr('err_no_clip_blocks'))
            if files is not None:
                if core.note_problem(clip):
                    add_event('warn', core.note_problem(clip))
                apply_files(files, core.parse_notes(clip), summary)
            if has_runs:
                run_servers(clip)

        def poll_clipboard():
            try:
                if watch_clip.get() and not busy[0] and not running[0]:
                    seq_before = clipboard_sequence()
                    text = read_clip(1)
                    seq_after = clipboard_sequence()
                    if (seq_before is not None and seq_after is not None
                            and seq_before != seq_after):
                        text = ''
                    text = core.normalize_clip(text) if text else text
                    key = seq_after if seq_after is not None else norm(text)
                    if text and key != last_clip[0]:
                        last_clip[0] = key
                        edits_count = sum(1 for _ in core.EDIT_BLOCK.finditer(text))
                        files_count = sum(1 for _ in core.BUNDLE.finditer(text))
                        runs_count = len(core.parse_runs(text))
                        proposed_rules = core.parse_role_rules(text)
                        rules_count = len(proposed_rules)
                        proposed_skills = core.parse_skill_blocks(text)
                        skills_count = len(proposed_skills)
                        notes_only = core.parse_notes(text) if not (
                            edits_count or files_count or runs_count or rules_count or skills_count
                        ) else []
                        has_blocks = bool(edits_count or files_count or runs_count or rules_count or skills_count)
                        req_items = core.extract_file_requests(text) if not (has_blocks or notes_only) else []
                        if req_items:
                            clip_note(
                                tr('status_clip_requests').format(
                                    stamp=time.strftime('%H:%M:%S'),
                                    chars=len(text),
                                    count=len(req_items),
                                )
                            )
                        else:
                            tail = (
                                '' if has_blocks or notes_only else
                                tr('status_clip_plain_tail').format(hint=core.header_hint(text))
                            )
                            clip_note(
                                tr('status_clip_stats').format(
                                    stamp=time.strftime('%H:%M:%S'),
                                    chars=len(text),
                                    edits=edits_count,
                                    files=files_count,
                                    runs=runs_count,
                                    rules=rules_count,
                                    skills=skills_count,
                                    tail=tail,
                                )
                            )
                        files = None
                        if has_blocks and hash(text) in failed:
                            add_event('idle', tr('status_clip_already_failed'))
                        elif has_blocks:
                            current[0] = text
                            busy[0] = True
                            try:
                                for role, skill in proposed_skills:
                                    offer_skill_compression(role, skill)
                                for role, rule in proposed_rules:
                                    offer_role_rule(role, rule)
                                if edits_count or files_count:
                                    files, summary = core.resolve_answer(text, active_settings().project)
                                    if files is not None:
                                        if core.note_problem(text):
                                            add_event('warn', core.note_problem(text))
                                        apply_files(files, core.parse_notes(text), summary)
                                    else:
                                        add_event('idle', tr('status_clip_example_skipped'))
                                if runs_count:
                                    run_servers(text)
                            finally:
                                busy[0] = False
                        elif req_items:
                            if auto_collect.get():
                                busy[0] = True
                                try:
                                    collect_requests(text, auto=True)
                                finally:
                                    busy[0] = False
                            else:
                                highlight_collect_button(len(req_items))
                                say(
                                    tr('status_clip_req_hint').format(
                                        count=len(req_items),
                                        proj=active_settings().project.name,
                                    ),
                                    'work'
                                )
                        elif notes_only:
                            core.add_notes(active_settings().project, notes_only)
                            acknowledgement = tr('status_note_saved').format(count=len(notes_only))
                            try:
                                to_clipboard(acknowledgement, remember=False)
                            except tk.TclError:
                                say(acknowledgement + tr('status_note_ack_fail'), 'warn')
                            else:
                                say(acknowledgement + tr('status_note_ack_ok'), 'ok')
            except (OSError, ValueError, RuntimeError, zipfile.BadZipFile, tk.TclError) as error:
                failed.add(hash(current[0]))
                short = str(error).split('\n\n', 1)[0]
                try:
                    core.note_unapplied(active_settings().project, current[0], short)
                except (OSError, ValueError, KeyError, TypeError):
                    pass
                try:
                    tail = ('Файл не записан: путь или тип не поддерживается (защищены, например, имена .env и системные пути). '
                            'Выбери другое имя файла или попроси пользователя внести это вручную.' if 'не поддерживается' in str(error) else
                            'Исправь SEARCH по текущему тексту файла из этого сообщения (если он приложен) и пришли блок заново; '
                            'если фрагмента нет, попроси его у пользователя.')
                    to_clipboard(f'Помощник не смог применить твой ответ: {error}\n\nПравки не внесены. {tail}')
                except Exception:
                    say(tr('status_apply_fail_no_clip').format(short=short.rstrip('. ')), 'warn')
                else:
                    say(tr('status_apply_fail_clip').format(short=short.rstrip('. ')), 'warn')
            except Exception as error:
                failed.add(hash(current[0]))
                log_error(install_dir)
                report = (f'Ответ чата не применён: внутренняя ошибка {type(error).__name__}: {error}. '
                          'Подробности в файле gui_errors.log рядом с программой.')
                ui_report = tr('status_internal_err').format(kind=type(error).__name__, error=error)
                try:
                    to_clipboard(report)
                except Exception:
                    say(ui_report + tr('status_err_clip_fail'), 'warn')
                else:
                    say(ui_report + tr('status_err_clip_ok'), 'warn')
            finally:
                root.after(1000, poll_clipboard)

        def save():
            if worker_running(install_dir):
                show(tr('msg_stop_before_save'))
                return
            fields = {name: value.get().strip() for name, value in values.items()}
            if not fields['project'] or not fields['downloads']:
                raise ValueError(tr('err_need_project_downloads'))
            settings = Settings.create(**fields)
            setup(settings, install_dir, auto.get())
            start_worker(install_dir)
            load_recent()
            update_today()
            paint_links()
            check_links()
            refresh_project_skills()
            say(tr('status_settings_saved'), 'idle')

        def rollback():
            settings = active_settings()
            latest = next((item for item in core.backup_jobs(settings.project)
                           if item[1].get('phase') == 'installed' and item[1].get('changes')), None)
            if latest is None:
                show(tr('msg_no_rollback'))
                return
            folder, record, stamp = latest
            files = [str(core.relative(change['path'])) for change in record['changes']]
            shown = '\n'.join('• ' + name for name in files[:10])
            if len(files) > 10:
                shown += tr('msg_rollback_more').format(count=len(files) - 10)
            when = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(core.job_time(folder.name, stamp)))
            question = tr('msg_rollback_question').format(
                folder=folder.name, when=when, count=len(files), shown=shown
            )
            if messagebox.askyesno(tr('msg_rollback_title'), question, parent=root, default='no'):
                try:
                    restored = operate(undo_last)
                except (OSError, ValueError, KeyError, TypeError) as error:
                    show(tr('msg_rollback_err').format(error=error))
                else:
                    show(tr('msg_rollback_ok').format(restored=restored))

        cleanup_manager = [None]

        def local_cleanup_window(settings, confirmation=False):
            existing = cleanup_manager[0]
            if existing is not None and existing.winfo_exists():
                existing.lift()
                return
            project = settings.project
            project_key = str(project.resolve())
            labels = {'auto': tr('vps_cleanup_auto'), 'confirm': tr('vps_cleanup_confirm'), 'manual': tr('vps_cleanup_manual')}
            modes = {label: mode for mode, label in labels.items()}
            current_mode = cleanup_mode(install_dir, 'local', project_key, 'manual')
            p = palette_ref[0]
            dialog = tk.Toplevel(root)
            cleanup_manager[0] = dialog
            dialog.title(tr('lc_win_title'))
            dialog.configure(bg=p['bg'])
            dialog.geometry('880x540')
            dialog.minsize(700, 420)
            dialog.transient(root)
            front(dialog)

            banner_text = tr('lc_banner_confirm' if confirmation else 'lc_banner_manage')
            ttk.Label(dialog, text=banner_text, wraplength=820, justify='left').pack(
                anchor='w', padx=14, pady=(12, 6)
            )
            mode_row = ttk.Frame(dialog)
            mode_row.pack(fill='x', padx=14, pady=(0, 4))
            ttk.Label(mode_row, text=tr('lc_lbl_mode')).pack(side='left')
            mode_value = tk.StringVar(value=labels[current_mode])
            mode_box = ttk.Combobox(
                mode_row, textvariable=mode_value, values=list(labels.values()),
                state='readonly', width=18
            )
            mode_box.pack(side='left', padx=8)
            mode_help = tk.StringVar()
            ttk.Label(
                dialog, textvariable=mode_help, wraplength=820,
                justify='left', foreground=GREY
            ).pack(anchor='w', padx=14, pady=(0, 6))
            summary_text = tk.StringVar()
            ttk.Label(dialog, textvariable=summary_text, wraplength=820, justify='left').pack(
                anchor='w', padx=14, pady=(0, 4)
            )

            list_frame = ttk.Frame(dialog)
            list_frame.pack(fill='both', expand=True, padx=14, pady=4)
            copy_list = tk.Listbox(
                list_frame, selectmode='extended', height=14, width=110,
                exportselection=False, font=('Consolas', 9), activestyle='none',
                bg=p['entry_bg'], fg=p['entry_fg'],
                selectbackground=p['accent'], selectforeground='#FFFFFF',
                relief='flat', highlightthickness=1, highlightbackground=p['card_border'],
            )
            scrollbar = ttk.Scrollbar(list_frame, orient='vertical', command=copy_list.yview)
            copy_list.configure(yscrollcommand=scrollbar.set)
            copy_list.pack(side='left', fill='both', expand=True)
            scrollbar.pack(side='right', fill='y')
            folders = []
            eligible = set()
            status_text = tk.StringVar()
            ttk.Label(dialog, textvariable=status_text, wraplength=820, justify='left').pack(
                anchor='w', padx=14, pady=(2, 6)
            )

            def selected_mode():
                return modes.get(mode_value.get(), 'manual')

            def update_mode_help(event=None):
                mode = selected_mode()
                if mode == 'auto':
                    mode_help.set(tr('lc_help_auto').format(keep=core.BACKUPS_KEEP))
                elif mode == 'confirm':
                    mode_help.set(tr('lc_help_confirm'))
                else:
                    mode_help.set(tr('lc_help_manual'))

            def refresh_rows():
                try:
                    jobs = core.backup_jobs(project)
                    allowed = set(core.backup_cleanup_candidates(project))
                    count, size = core.backup_summary(project)
                except (OSError, ValueError) as error:
                    status_text.set(tr('lc_read_err').format(error=error))
                    return
                folders[:] = [folder for folder, _, _ in jobs]
                eligible.clear()
                eligible.update(allowed)
                copy_list.delete(0, 'end')
                for folder, record, stamp in jobs:
                    when = time.strftime(
                        '%Y-%m-%d %H:%M', time.localtime(core.job_time(folder.name, stamp))
                    )
                    state = tr('lc_state_can_del' if folder in allowed else 'lc_state_protected')
                    copy_list.insert(
                        'end',
                        tr('lc_row_tpl').format(
                            folder=folder.name, when=when,
                            count=len(record.get('changes', [])), state=state,
                        )
                    )
                summary_text.set(tr('lc_summary_tpl').format(
                    count=count, size=core.size_text(size), keep=core.BACKUPS_KEEP,
                ))

            def persist_mode():
                mode = selected_mode()
                save_cleanup_mode(install_dir, 'local', project_key, mode)
                return mode

            def perform_cleanup(selected=None, close_after=False):
                try:
                    result = operate(lambda active: core.clean_backups(project, selected=selected))
                    text = core.clean_result(*result)
                    status_text.set(text)
                    update_today()
                    refresh_rows()
                    if close_after:
                        show(text)
                        close_window()
                except (OSError, ValueError) as error:
                    status_text.set(tr('lc_clean_err').format(error=error))

            def save_mode():
                mode = persist_mode()
                if mode == 'auto':
                    perform_cleanup(close_after=True)
                else:
                    status_text.set(tr('lc_mode_saved').format(mode=labels[mode]))

            def clean_old():
                persist_mode()
                perform_cleanup()

            def delete_selected():
                indexes = copy_list.curselection()
                selected = [folders[index] for index in indexes if folders[index] in eligible]
                if not selected:
                    status_text.set(tr('lc_pick_deletable'))
                    return
                persist_mode()
                perform_cleanup(selected=selected)

            def close_window():
                cleanup_manager[0] = None
                dialog.destroy()

            mode_box.bind('<<ComboboxSelected>>', update_mode_help)
            buttons = ttk.Frame(dialog)
            buttons.pack(fill='x', padx=14, pady=(4, 12))
            ttk.Button(buttons, text=tr('cleanup_btn_save'), command=save_mode).pack(side='left')
            ttk.Button(
                buttons, text=tr('lc_btn_clean_old').format(keep=core.BACKUPS_KEEP), command=clean_old
            ).pack(side='left', padx=6)
            ttk.Button(buttons, text=tr('vps_chooser_del'), command=delete_selected).pack(side='left')
            ttk.Button(buttons, text=tr('prod_btn_close'), command=close_window).pack(side='right')
            dialog.protocol('WM_DELETE_WINDOW', close_window)
            dialog.grab_set()
            update_mode_help()
            refresh_rows()

        def clean_copies():
            local_cleanup_window(active_settings())

        def productivity():
            settings = active_settings()
            stats = core.productivity(settings.project)
            show_productivity(root, tk, ttk, front, core.productivity_lines(stats, core.backup_summary(settings.project)))
            update_today()

        today_label.bind('<Button-1>', lambda event: guarded(productivity)())

        def vps():
            vps_window(root, tk, ttk, messagebox, front, run_in_thread, install_dir, lambda: active_settings().project, say, update_vps, ask_text)

        vps_label.bind('<Button-1>', lambda event: guarded(vps)())

        def uninstall():
            if messagebox.askyesno(tr('uninst_title'), tr('uninst_ask'),
                                   parent=root, default='no'):
                set_startup(install_dir, False)
                auto.set(False)
                stop_worker(install_dir)
                show(tr('uninst_done'))

        # Вкладка «Работа»
        BLUE, BLUE_SOFT, ORANGE = '#1d5fd1', '#4a86e8', '#d9680f'
        GREY = palette_ref[0]['fg_muted']

        def big_button(parent, text_key, action, busy_key, done_key, style='Accent.TButton'):
            button = ttk.Button(parent, text=tr(text_key), style=style, cursor='hand2')

            def run():
                button.configure(state='disabled')
                say(tr(busy_key).replace('…', '').strip(), 'work')
                root.update_idletasks()
                try:
                    action()
                    button.configure(text=tr(done_key))
                except (OSError, ValueError, RuntimeError, zipfile.BadZipFile, tk.TclError) as error:
                    button.configure(text=tr(text_key))
                    failure(error)
                button.configure(state='normal')
                root.after(4000, lambda: button.configure(text=tr(text_key)))
            button.configure(command=run)
            return button

        def card(title):
            frame = ttk.LabelFrame(work, text='  ' + title + '  ', padding=(10, 3, 10, 5))
            frame.pack(fill='x', pady=(0, 5))
            return frame

        TEAL = '#1f8a5b'
        handoff_card = card(tr('card_handoff'))
        step = handoff_card
        pair = ttk.Frame(step, style='Card.TFrame')
        pair.pack(fill='x', pady=(4, 6))
        for column in range(4):
            pair.columnconfigure(column, weight=1, uniform='roles')
        btn_arch = big_button(pair, 'btn_architect', lambda: transfer_for_role('architect'),
                   'busy_handoff', 'done_copied', 'Muted.TButton')
        btn_arch.grid(row=0, column=0, sticky='ew', padx=3)
        btn_exec = big_button(pair, 'btn_builder', lambda: transfer_for_role('executor'),
                   'busy_handoff', 'done_copied', 'Muted.TButton')
        btn_exec.grid(row=0, column=1, sticky='ew', padx=3)
        btn_aud = big_button(pair, 'btn_reviewer', lambda: transfer_for_role('auditor'),
                   'busy_handoff', 'done_copied', 'Muted.TButton')
        btn_aud.grid(row=0, column=2, sticky='ew', padx=3)
        btn_gen = big_button(pair, 'btn_full_handoff', lambda: transfer_for_role('general'),
                   'busy_handoff', 'done_copied', 'Muted.TButton')
        btn_gen.grid(row=0, column=3, sticky='ew', padx=3)
        task_card_row = ttk.Frame(step, style='Card.TFrame')
        task_card_row.pack(fill='x', pady=(0, 4))
        btn_task_card = ttk.Button(
            task_card_row, text=tr('btn_task_card'), command=edit_task_card
        )
        btn_task_card.pack(side='left')
        hint_handoff_lbl = ttk.Label(
            step,
            text=tr('hint_handoff_note'),
            wraplength=580, style='CardMuted.TLabel'
        )
        hint_handoff_lbl.pack(anchor='w')

        gather_card = card(tr('card_gather'))
        step = gather_card
        request_buttons = ttk.Frame(step, style='Card.TFrame')
        request_buttons.pack(fill='x', pady=(4, 6))
        request_buttons.columnconfigure(0, weight=1, uniform='requests')
        request_buttons.columnconfigure(1, weight=1, uniform='requests')
        collect_button_ref[0] = big_button(request_buttons, 'btn_collect_files', files_for_chat,
                   'busy_collecting', 'done_collected', 'Accent.TButton')
        collect_button_ref[0].grid(row=0, column=0, sticky='ew', padx=3)
        _collect_icon = ui_theme.ACTIVE_ICONS.get('collect')
        if _collect_icon is not None:
            collect_button_ref[0].configure(image=_collect_icon, compound='left')
        btn_fmt = big_button(request_buttons, 'btn_format_hint', remind_format,
                   'busy_copying', 'done_paste_chat', 'Ok.TButton')
        btn_fmt.grid(row=0, column=1, sticky='ew', padx=3)
        _hint_icon = ui_theme.ACTIVE_ICONS.get('hint')
        if _hint_icon is not None:
            btn_fmt.configure(image=_hint_icon, compound='left')
        chk_collect = ttk.Checkbutton(
            step,
            text=tr('chk_auto_collect'),
            style='Card.TCheckbutton',
            variable=auto_collect, command=save_ui
        )
        chk_collect.pack(anchor='w', pady=(0, 2))

        apply_card = card(tr('card_apply'))
        step = apply_card
        chk_watch = ttk.Checkbutton(
            step,
            text=tr('chk_watch_clip'),
            style='Big.TCheckbutton',
            variable=watch_clip, command=save_ui
        )
        chk_watch.pack(anchor='w', pady=(2, 4))
        trio = ttk.Frame(step, style='Card.TFrame')
        trio.pack(fill='x', pady=(2, 2))
        for column in range(3):
            trio.columnconfigure(column, weight=1, uniform='trio')
        apply_button = big_button(trio, 'btn_apply_clip', apply_from_clipboard, 'busy_checking', 'done_applied', 'Warn.TButton')
        apply_button.grid(row=0, column=0, sticky='ew')

        def quick_button(column, text, action, style='Muted.TButton'):
            button = ttk.Button(trio, text=text, command=guarded(action), style=style, cursor='hand2')
            button.grid(row=0, column=column, sticky='ew', padx=(6, 0))
            return button

        undo_button = quick_button(1, tr('btn_undo_last'), rollback, 'Muted.TButton')
        vps_button = quick_button(2, tr('btn_push_vps'), vps, 'Accent.TButton')

        quick_card = card(tr('card_quick'))
        row = ttk.Frame(quick_card, style='Card.TFrame')
        row.pack(fill='x', pady=(2, 2))
        btn_map = ttk.Button(row, text=tr('btn_project_map'), command=guarded(
            lambda: open_file(core.metadata(active_settings().project) / core.LIGHT_NAME)))
        btn_map.pack(side='left', fill='y')
        btn_changelog = ttk.Button(row, text=tr('btn_changelog'), command=guarded(
            lambda: open_file(core.journal_metadata(active_settings().project) / core.JOURNAL)))
        btn_changelog.pack(side='left', fill='y', padx=6)
        btn_handoffs = ttk.Button(row, text=tr('btn_handoffs'), command=guarded(
            lambda: open_folder(core.metadata(active_settings().project))))
        btn_handoffs.pack(side='left', fill='y', padx=(0, 6))
        more = ttk.Button(row, text='▾', width=3, style='Muted.TButton', cursor='hand2')
        more.pack(side='right', fill='y')
        more.bind('<Button-1>', recopy_menu)
        btn_copy_last = ttk.Button(row, text=tr('btn_copy_last'), command=guarded(recopy), style='Muted.TButton', cursor='hand2')
        btn_copy_last.pack(side='right', fill='y', padx=(0, 2))
        tooltips = [
            ui_theme.ToolTip(btn, (lambda k=key: tr(k)), (lambda: palette_ref[0]))
            for btn, key in (
                (btn_arch, 'tip_architect'),
                (btn_exec, 'tip_builder'),
                (btn_aud, 'tip_reviewer'),
                (btn_gen, 'tip_full_handoff'),
                (btn_task_card, 'tip_task_card'),
                (collect_button_ref[0], 'tip_collect_files'),
                (btn_fmt, 'tip_format_hint'),
                (apply_button, 'tip_apply_clip_long'),
                (undo_button, 'tip_undo_last_long'),
                (vps_button, 'tip_push_vps_long'),
                (btn_map, 'tip_project_map'),
                (btn_changelog, 'tip_changelog'),
                (btn_handoffs, 'tip_handoffs'),
                (btn_copy_last, 'tip_copy_last'),
            )
        ]
        status_frame = ttk.LabelFrame(work, text='  ' + tr('card_status') + '  ', padding=(8, 4, 8, 6))
        status_frame.pack(fill='x', pady=(2, 0))
        _idle_icon, _idle_bg, _idle_fg = level_style(last_level[0])
        headline = tk.Label(status_frame, textvariable=note, bg=_idle_bg, fg=_idle_fg, font=('Segoe UI', 11, 'bold'),
                            anchor='w', justify='left', wraplength=570, padx=8, pady=5)
        headline.pack(fill='x')
        panel['headline'] = headline
        history = tk.Text(
            status_frame, height=5, width=10, wrap='word',
            bg=palette_ref[0]['entry_bg'], fg=palette_ref[0]['fg'],
            relief='flat', font=('Segoe UI', 9), state='disabled',
            cursor='arrow', padx=6, pady=4
        )
        for _lvl in ('ok', 'work', 'warn', 'idle'):
            history.tag_configure(_lvl, foreground=level_style(_lvl)[2])
        history.pack(fill='x', pady=(4, 0))
        panel['history'] = history

        def apply_status_palette(p):
            _, bg_col, fg_col = level_style(last_level[0])
            headline.configure(bg=bg_col, fg=fg_col)
            history.configure(bg=p['entry_bg'], fg=p['fg'])
            for _lvl in ('ok', 'work', 'warn', 'idle'):
                history.tag_configure(_lvl, foreground=level_style(_lvl)[2])
            for dot in dots.values():
                dot.configure(bg=p['bg'])

        theme_hooks.append(apply_status_palette)
        add_event(
            'idle',
            tr('status_idle_clipboard')
            if watch_clip.get()
            else tr('status_idle_no_clipboard')
        )

        # Вкладка «Роли и навыки»
        roles_intro_lbl = ttk.Label(roles_tab, text=tr('roles_intro'), wraplength=600, style='Muted.TLabel')
        roles_intro_lbl.pack(anchor='w', pady=(0, 6))
        tools_card = ttk.LabelFrame(roles_tab, text='  ' + tr('card_prompts') + '  ', padding=(10, 6, 10, 8))
        tools_card.pack(fill='x', pady=(0, 6))
        template_controls = ttk.Frame(tools_card, style='Card.TFrame')
        template_controls.pack(fill='x', pady=(0, 4))
        lbl_templates = ttk.Label(template_controls, text=tr('lbl_templates'), width=26, style='Card.TLabel')
        lbl_templates.pack(side='left')
        btn_tpl_open = ttk.Button(
            template_controls, text=tr('btn_open_folder'),
            command=guarded(open_transfer_templates)
        )
        btn_tpl_open.pack(side='left')
        btn_tpl_reset = ttk.Button(
            template_controls, text=tr('btn_reset'),
            command=guarded(reset_transfer_templates)
        )
        btn_tpl_reset.pack(side='left', padx=8)

        skill_card = tools_card
        skill_controls = ttk.Frame(skill_card, style='Card.TFrame')
        skill_controls.pack(fill='x', pady=(0, 4))
        lbl_role_skills = ttk.Label(skill_controls, text=tr('lbl_role_skills'), width=26, style='Card.TLabel')
        lbl_role_skills.pack(side='left')
        btn_skill_open = ttk.Button(
            skill_controls, text=tr('btn_open_folder'),
            command=guarded(open_role_skills)
        )
        btn_skill_open.pack(side='left')
        btn_skill_reset = ttk.Button(
            skill_controls, text=tr('btn_reset'),
            command=guarded(reset_role_skills)
        )
        btn_skill_reset.pack(side='left', padx=8)
        btn_skill_compress = ttk.Button(
            skill_controls, text=tr('btn_compress'),
            command=guarded(open_skill_compression_menu)
        )
        btn_skill_compress.pack(side='left', padx=8)
        skill_status_var = tk.StringVar(value=role_skill_size_summary(install_dir))
        ttk.Label(
            skill_card, textvariable=skill_status_var,
            style='CardMuted.TLabel', wraplength=640
        ).pack(anchor='w', pady=(0, 4))

        project_skill_card = ttk.Frame(tools_card, style='Card.TFrame')
        project_skill_card.pack(fill='x')
        lbl_proj_skills = ttk.Label(project_skill_card, text=tr('lbl_project_skills'), width=26, style='Card.TLabel')
        lbl_proj_skills.pack(side='left')
        project_skill_var = tk.StringVar(value='')

        def saved_project():
            try:
                return Settings.read(install_dir).project
            except (OSError, ValueError, KeyError, TypeError):
                return None

        def refresh_project_skills():
            project = saved_project()
            if project is None:
                project_skill_var.set('Проект не запущен.')
                return None
            try:
                folder = project_skill_folder(project)
                count = sum(
                    1 for item in folder.iterdir()
                    if item.is_file() and item.suffix.casefold() == '.txt'
                ) if folder.is_dir() else 0
            except OSError:
                count = 0
            project_skill_var.set(
                f'{project.name}: навыков {count}, '
                f'в передачу не больше {PROJECT_SKILLS_LIMIT}'
            )
            return project

        def open_project_skills():
            project = refresh_project_skills()
            if project is None:
                return
            folder = project_skill_folder(project)
            folder.mkdir(parents=True, exist_ok=True)
            if os.name == 'nt':
                os.startfile(str(folder))
            else:
                subprocess.Popen(['xdg-open', str(folder)])
            refresh_project_skills()

        btn_proj_skill_open = ttk.Button(
            project_skill_card, text=tr('btn_open_folder'),
            command=guarded(open_project_skills)
        )
        btn_proj_skill_open.pack(side='left')
        ttk.Label(
            project_skill_card, textvariable=project_skill_var,
            style='CardMuted.TLabel', wraplength=330
        ).pack(side='left', padx=8)
        refresh_project_skills()

        # Вкладка «Настройки»
        def setup_card(title):
            frame = ttk.LabelFrame(setup_tab, text='  ' + title + '  ', padding=(10, 1, 10, 3))
            frame.pack(fill='x', pady=(0, 4))
            return frame

        dirs_card = setup_card(tr('card_dirs'))
        step = dirs_card
        dir_labels = {}
        dir_hint_labels = []
        dir_browse_buttons = []
        for name, label_key, hint_key in [
                ('project', 'lbl_project_dir', 'hint_project_dir'),
                ('downloads', 'lbl_downloads_dir', 'hint_downloads_dir'),
                ('exchange', 'lbl_dropbox_dir', ''),
                ('engine', 'lbl_engine_dir', '')]:
            line = ttk.Frame(step, style='Card.TFrame')
            line.pack(fill='x', pady=(3, 0))
            lbl = ttk.Label(line, text=tr(label_key), width=28, style='Card.TLabel')
            lbl.pack(side='left')
            dir_labels[label_key] = lbl
            b_btn = ttk.Button(line, text=tr('btn_browse'), command=lambda v=values[name]: choose_folder(v))
            b_btn.pack(side='right')
            dir_browse_buttons.append(b_btn)
            ttk.Entry(line, textvariable=values[name]).pack(side='left', expand=True, fill='x', padx=5)
            if hint_key:
                hlbl = ttk.Label(step, text=tr(hint_key), wraplength=580, style='CardMuted.TLabel')
                hlbl.pack(anchor='w')
                dir_hint_labels.append((hlbl, hint_key))

        watcher_card = setup_card(tr('card_watcher'))
        step = watcher_card
        lbl_watcher_hint = ttk.Label(
            step,
            text=tr('hint_watcher_ctrl'),
            wraplength=580, style='CardMuted.TLabel'
        )
        lbl_watcher_hint.pack(anchor='w', pady=(2, 6))
        launch_controls = ttk.Frame(step, style='Card.TFrame')
        launch_controls.pack(fill='x', pady=(2, 3))
        launch_controls.columnconfigure(0, weight=1, uniform='step2')
        launch_controls.columnconfigure(1, weight=1, uniform='step2')

        def stop_action():
            stopped = stop_worker(install_dir)
            message = tr('status_stop_sent' if stopped else 'status_already_stopped')
            say(message, 'idle')
            show(message)

        btn_stop = big_button(
            launch_controls, 'btn_stop', stop_action,
            'busy_stopping', 'done_stop_sent', 'Warn.TButton'
        )
        btn_stop.grid(row=0, column=0, sticky='ew', padx=(0, 6))
        btn_save_start = big_button(
            launch_controls, 'btn_save_start', save,
            'busy_saving', 'done_save_start', 'Accent.TButton'
        )
        btn_save_start.grid(row=0, column=1, sticky='ew', padx=(6, 0))


        servers_info = tk.StringVar()

        def refresh_servers():
            try:
                servers = core.load_servers(install_dir)
            except ValueError as error:
                servers_info.set(tr('status_servers_error').format(error=error))
                return
            servers_info.set(
                tr('status_servers_list').format(
                    items=', '.join(f'{item["name"]} ({item["host"]})' for item in servers.values())
                ) if servers else tr('status_servers_none')
            )

        dots, link, link_state = {}, {'busy': False}, {}

        def paint_links():
            try:
                all_servers = core.load_servers(install_dir)
                project = Settings.read(install_dir).project if (install_dir / CONFIG).is_file() else None
                servers = core.project_servers(all_servers, project) if project is not None else {}
            except (OSError, ValueError, KeyError, TypeError):
                servers = {}
            for name in list(dots):
                if name not in servers:
                    dots.pop(name).destroy()
                    link_state.pop(name, None)
            for name, profile in servers.items():
                text = f'● {name}{tr("status_prod_tag")}' if profile.get('prod') else f'● {name}'
                if name not in dots:
                    label = tk.Label(clock, text=text, bg=root.cget('bg'), fg='#888888', font=('Segoe UI', 9, 'bold'), cursor='hand2')
                    label.pack(side='left', padx=(0, 8), before=clock_time)
                    label.bind('<Button-1>', lambda event: check_links(True))
                    dots[name] = label
                else:
                    dots[name].configure(text=text)
            return servers

        def check_links(manual=False):
            """Зелёная точка у имени сервера = отвечает по ssh, красная = нет, серая = проверяю. Раз в минуту и по клику."""
            if link['busy'] or running[0]:
                return
            servers = paint_links()
            if not servers:
                return
            link['busy'] = True
            for label in dots.values():
                label.configure(fg='#888888')
            results = {}

            def work():
                for name, profile in servers.items():
                    started = time.monotonic()
                    results[name] = (core.run_remote(dict(profile, path=''), 'echo ok', 8), time.monotonic() - started)
                results['done'] = True

            def collect():
                if 'done' not in results:
                    root.after(300, collect)
                    return
                for name, label in dots.items():
                    item, took = results.get(name, ({'code': None, 'out': '', 'err': '', 'note': tr('status_srv_no_reply')}, 0))
                    good = item['code'] == 0 and 'ok' in item['out']
                    label.configure(fg='#1f8a5b' if good else '#c0392b')
                    if good and (manual or link_state.get(name) is False):
                        add_event('ok', tr('status_srv_online').format(name=name, secs=f'{took:.1f}'))
                    if not good and (manual or link_state.get(name) is not False):
                        reason = item['note'] or item['err'].strip().split('\n')[-1][:100] or tr('srv_check_code').format(code=item['code'])
                        add_event('warn', tr('status_srv_offline').format(name=name, reason=reason))
                    link_state[name] = good
                link['busy'] = False

            threading.Thread(target=work, daemon=True).start()
            root.after(300, collect)

        def periodic_links():
            check_links()
            root.after(60000, periodic_links)

        root.after(3000, periodic_links)

        vps_card = setup_card(tr('card_vps'))
        step = vps_card
        line = ttk.Frame(step, style='Card.TFrame')
        line.pack(fill='x', pady=(2, 2))
        btn_setup_vps = ttk.Button(line, text=tr('btn_setup_vps'), command=guarded(servers_dialog), style='Accent.TButton', cursor='hand2')
        btn_setup_vps.pack(side='right')
        ttk.Label(line, textvariable=servers_info, wraplength=400, style='Card.TLabel', font=('Segoe UI', 9, 'bold')).pack(side='left', fill='x', expand=True)
        lbl_vps_hint = ttk.Label(step, text=tr('hint_vps_setup'), wraplength=580, style='CardMuted.TLabel')
        lbl_vps_hint.pack(anchor='w')
        refresh_servers()

        extra_card = setup_card(tr('card_extra'))
        step = extra_card
        step.columnconfigure(0, weight=1, uniform='extra')
        step.columnconfigure(1, weight=1, uniform='extra')

        lang_row = ttk.Frame(step, style='Card.TFrame')
        lang_row.grid(row=0, column=0, columnspan=2, sticky='ew', pady=(2, 4))
        lbl_lang = ttk.Label(lang_row, text=tr('lbl_language'), style='Card.TLabel')
        lbl_lang.pack(side='left')
        lang_switch = tk.Frame(
            lang_row, bg=palette_ref[0]['card'],
            highlightbackground=palette_ref[0]['card_border'], highlightthickness=1
        )
        lang_switch.pack(side='left', padx=(8, 0))
        lang_buttons = {}
        lbl_theme = ttk.Label(lang_row, text=tr('lbl_theme'), style='Card.TLabel')
        lbl_theme.pack(side='left', padx=(18, 0))
        theme_switch = tk.Frame(
            lang_row, bg=palette_ref[0]['card'],
            highlightbackground=palette_ref[0]['card_border'], highlightthickness=1
        )
        theme_switch.pack(side='left', padx=(8, 0))
        for _mode in ('dark', 'light'):
            _tbtn = tk.Button(
                theme_switch, text=tr(f'theme_{_mode}'), relief='flat', bd=0, cursor='hand2',
                font=('Segoe UI', 8, 'bold'), padx=10, pady=2,
                command=lambda m=_mode: set_theme_choice(m)
            )
            _tbtn.pack(side='left')
            theme_buttons[_mode] = _tbtn
        set_theme_choice(current_theme[0])

        # Чекбокс "Поверх окон" — в ряд с языком и темой
        pin_check = ttk.Checkbutton(
            lang_row, text=tr('always_on_top'), variable=pinned, command=toggle_pin,
            style='Card.TCheckbutton'
        )
        pin_check.pack(side='left', padx=(18, 0))

        def refresh_all_language():
            refresh_chrome_language()
            hint_handoff_lbl.configure(text=tr('hint_handoff_note'))
            handoff_card.configure(text='  ' + tr('card_handoff') + '  ')
            btn_arch.configure(text=tr('btn_architect'))
            btn_exec.configure(text=tr('btn_builder'))
            btn_aud.configure(text=tr('btn_reviewer'))
            btn_gen.configure(text=tr('btn_full_handoff'))
            btn_task_card.configure(text=tr('btn_task_card'))
            gather_card.configure(text='  ' + tr('card_gather') + '  ')
            btn_fmt.configure(text=tr('btn_format_hint'))
            collect_button_ref[0].configure(text=tr('btn_collect_files'))
            chk_collect.configure(text=tr('chk_auto_collect'))
            apply_card.configure(text='  ' + tr('card_apply') + '  ')
            chk_watch.configure(text=tr('chk_watch_clip'))
            apply_button.configure(text=tr('btn_apply_clip'))
            undo_button.configure(text=tr('btn_undo_last'))
            vps_button.configure(text=tr('btn_push_vps'))
            quick_card.configure(text='  ' + tr('card_quick') + '  ')
            btn_map.configure(text=tr('btn_project_map'))
            btn_changelog.configure(text=tr('btn_changelog'))
            btn_handoffs.configure(text=tr('btn_handoffs'))
            btn_copy_last.configure(text=tr('btn_copy_last'))
            status_frame.configure(text='  ' + tr('card_status') + '  ')
            if note.get() in (ui_theme.t('ru', 'status_ready'), ui_theme.t('en', 'status_ready')):
                note.set(tr('status_ready'))
            roles_intro_lbl.configure(text=tr('roles_intro'))
            tools_card.configure(text='  ' + tr('card_prompts') + '  ')
            lbl_templates.configure(text=tr('lbl_templates'))
            lbl_role_skills.configure(text=tr('lbl_role_skills'))
            lbl_proj_skills.configure(text=tr('lbl_project_skills'))
            for b in (btn_tpl_open, btn_skill_open, btn_proj_skill_open):
                b.configure(text=tr('btn_open_folder'))
            for b in (btn_tpl_reset, btn_skill_reset):
                b.configure(text=tr('btn_reset'))
            btn_skill_compress.configure(text=tr('btn_compress'))
            dirs_card.configure(text='  ' + tr('card_dirs') + '  ')
            for k, lbl in dir_labels.items():
                lbl.configure(text=tr(k))
            for lbl, key in dir_hint_labels:
                lbl.configure(text=tr(key))
            for b in dir_browse_buttons:
                b.configure(text=tr('btn_browse'))
            watcher_card.configure(text='  ' + tr('card_watcher') + '  ')
            lbl_watcher_hint.configure(text=tr('hint_watcher_ctrl'))
            btn_stop.configure(text=tr('btn_stop'))
            btn_save_start.configure(text=tr('btn_save_start'))
            vps_card.configure(text='  ' + tr('card_vps') + '  ')
            lbl_vps_hint.configure(text=tr('hint_vps_setup'))
            btn_setup_vps.configure(text=tr('btn_setup_vps'))
            extra_card.configure(text='  ' + tr('card_extra') + '  ')
            lbl_lang.configure(text=tr('lbl_language'))
            lbl_theme.configure(text=tr('lbl_theme'))
            for _m, _tb in theme_buttons.items():
                _tb.configure(text=tr(f'theme_{_m}'))
            pin_check.configure(text=tr('always_on_top'))
            chk_startup.configure(text=tr('chk_startup'))
            hint_text.set(tr('hint_quick_idle'))
            for b, key in extra_buttons:
                b.configure(text=tr(key))

        def set_lang_choice(code):
            if code not in ui_theme.TEXTS:
                return
            current_lang[0] = code
            ui_theme.CURRENT_LANG = code
            p = palette_ref[0]
            lang_switch.configure(bg=p['card'], highlightbackground=p['card_border'])
            for key, btn in lang_buttons.items():
                active = (key == code)
                btn.configure(
                    bg=p['accent'] if active else p['card'],
                    fg='#FFFFFF' if active else p['fg_muted'],
                    activebackground=p['accent_hover'] if active else p['btn_hover'],
                    activeforeground='#FFFFFF' if active else p['fg'],
                )
            refresh_all_language()
            try:
                save_ui()
            except (OSError, ValueError):
                pass

        for _code, _caption in (('en', 'EN'), ('ru', 'RU')):
            _lbtn = tk.Button(
                lang_switch, text=_caption, relief='flat', bd=0, cursor='hand2',
                font=('Segoe UI', 8, 'bold'), padx=10, pady=2,
                command=lambda c=_code: set_lang_choice(c)
            )
            _lbtn.pack(side='left')
            lang_buttons[_code] = _lbtn

        theme_hooks.append(lambda _p: set_lang_choice(current_lang[0]))

        chk_startup = ttk.Checkbutton(
            step,
            text=tr('chk_startup'),
            style='Card.TCheckbutton',
            variable=auto
        )
        chk_startup.grid(row=1, column=0, columnspan=2, sticky='w', pady=(2, 6))
        actions = [
            ('btn_view_zip', review, 'extra_hint_zip'),
            ('btn_demo', lambda: show(str(demo(active_settings()))), 'extra_hint_demo'),
            ('btn_reports', lambda: open_folder(core.metadata(active_settings().project) / 'Отчёты'), 'extra_hint_reports'),
            ('btn_clean_backups', clean_copies, 'extra_hint_clean'),
        ]

        hint_text = tk.StringVar(value=tr('hint_quick_idle'))
        extra_buttons = []
        for index, (label_key, command, hint_key) in enumerate(actions):
            button = ttk.Button(step, text=tr(label_key), command=guarded(command))
            button.grid(row=index // 2 + 3, column=index % 2, padx=(0, 6) if index % 2 == 0 else 0, pady=1, sticky='ew')
            button.bind('<Enter>', lambda event, k=hint_key: hint_text.set(tr(k).format(keep=core.BACKUPS_KEEP)))
            button.bind('<Leave>', lambda event: hint_text.set(tr('hint_quick_idle')))
            extra_buttons.append((button, label_key))
        ttk.Label(step, textvariable=hint_text, wraplength=580, style='CardMuted.TLabel').grid(
            row=(len(actions) + 1) // 2 + 3, column=0, columnspan=2, sticky='w')
        set_lang_choice(current_lang[0])
        if current_settings is None:
            shortcut_path = desktop_folder() / 'Pomoshnik.lnk'
            if not shortcut_path.is_file():
                try:
                    desktop_shortcut(install_dir)
                except (OSError, RuntimeError):
                    pass
            messagebox.showinfo(
                tr('first_run_title'),
                tr('first_run_msg'),
                parent=root
            )
            tabs.select(setup_tab)
            say(tr('first_run_say'), 'idle')

        def redraw():
            try:
                request_dir = install_dir / 'cleanup_requests'
                for request_file in sorted(request_dir.glob('*.json')) if request_dir.is_dir() else []:
                    try:
                        request = core.read_json(request_file)
                        request_project = str(Path(request.get('project', '')).resolve())
                        active_project = str(active_settings().project.resolve())
                    except (OSError, ValueError, TypeError, AttributeError):
                        request_file.unlink(missing_ok=True)
                        continue
                    if request_project != active_project:
                        continue
                    request_file.unlink(missing_ok=True)
                    settings = active_settings()
                    mode = cleanup_mode(
                        install_dir, 'local', str(settings.project.resolve()), 'manual'
                    )
                    if mode == 'auto':
                        try:
                            result = operate(
                                lambda current: core.clean_backups(current.project)
                            )
                            show(core.clean_result(*result))
                            update_today()
                        except (OSError, ValueError) as error:
                            say(tr('auto_clean_err').format(error=error), 'warn')
                    else:
                        local_cleanup_window(settings, confirmation=True)
                    continue
                    count, size = core.backup_summary(active_settings().project)
                    if count <= core.BACKUPS_KEEP:
                        continue
                    candidates = core.backup_cleanup_candidates(active_settings().project)
                    if not candidates:
                        continue
                    choice = messagebox.askyesnocancel(
                        tr('lc_prompt_title'),
                        tr('lc_prompt_body').format(question=core.clean_question(count, size)),
                        parent=root, default='no'
                    )
                    selected = None
                    if choice is False:
                        p = palette_ref[0]
                        chooser = tk.Toplevel(root)
                        chooser.title(tr('lc_chooser_title'))
                        chooser.configure(bg=p['bg'])
                        chooser.transient(root)
                        front(chooser)
                        ttk.Label(
                            chooser,
                            text=tr('lc_chooser_hint')
                        ).pack(anchor='w', padx=12, pady=(12, 6))
                        choice_box = tk.Listbox(
                            chooser, selectmode='extended', height=16, width=64, exportselection=False,
                            bg=p['entry_bg'], fg=p['entry_fg'],
                            selectbackground=p['accent'], selectforeground='#FFFFFF',
                            relief='flat', highlightthickness=1, highlightbackground=p['card_border'],
                        )
                        for folder in candidates:
                            choice_box.insert('end', folder.name)
                        choice_box.pack(fill='both', expand=True, padx=12, pady=4)
                        selection = [None]
                        controls = ttk.Frame(chooser)
                        controls.pack(fill='x', padx=12, pady=(4, 12))

                        def accept_selection():
                            indexes = choice_box.curselection()
                            if not indexes:
                                messagebox.showwarning(tr('vps_chooser_empty_title'), tr('vps_chooser_empty_msg'), parent=chooser)
                                return
                            selection[0] = [candidates[index] for index in indexes]
                            chooser.destroy()

                        ttk.Button(controls, text=tr('vps_chooser_del'), command=accept_selection).pack(side='right')
                        ttk.Button(controls, text=tr('btn_cancel'), command=chooser.destroy).pack(side='right', padx=8)
                        chooser.grab_set()
                        root.wait_window(chooser)
                        selected = selection[0]
                        if selected is None:
                            choice = None
                    if choice is None:
                        next_mode = choose_cleanup_mode(root, tk, ttk, 'confirm')
                        if next_mode:
                            save_cleanup_mode(
                                install_dir, 'local',
                                str(active_settings().project.resolve()), next_mode
                            )
                    else:
                        try:
                            result = operate(lambda settings: core.clean_backups(settings.project, selected=selected))
                            show(core.clean_result(*result))
                            update_today()
                        except (OSError, ValueError) as error:
                            say(tr('lc_clean_err').format(error=error), 'warn')

                for key, filename in (('worker', STATUS), ('snapshot', SNAPSHOT_STATUS)):
                    if not (install_dir / filename).is_file():
                        continue
                    stamp, _, text = read_status(install_dir, filename).partition('  ')
                    if last_worker.get(key) != (stamp, text):
                        last_worker[key] = (stamp, text)
                        shown_text = text
                        if text == 'Снимок для нового чата обновлён.':
                            shown_text = tr('worker_snapshot_updated')
                        elif text.startswith('Снимок для чата ждёт повторной попытки: '):
                            shown_text = tr('worker_snapshot_retry').format(error=text.split(': ', 1)[1])
                        elif text == 'Слежу за загрузками, папкой обмена и снимком для нового чата.':
                            shown_text = tr('worker_watching')
                        elif text == 'Остановлен.':
                            shown_text = tr('worker_stopped')
                        elif text.endswith(' ждёт просмотра и подтверждения.'):
                            shown_text = tr('worker_waiting_review').format(
                                name=text[:-len(' ждёт просмотра и подтверждения.')]
                            )
                        elif text == 'Пакет ждёт подтверждения.':
                            shown_text = tr('worker_pkg_waiting_confirm')
                        elif text == 'Пакет в очереди. Для сборки закрой Unreal Editor.':
                            shown_text = tr('worker_pkg_waiting_ue')
                        add_event('warn' if 'FAILED' in text else 'ok' if 'FINISHED' in text else 'idle', shown_text, stamp)
                        if text.startswith('Пакет в очереди'):
                            for name in deadlines:
                                deadlines[name] = time.monotonic() + 900
                        for name in list(pending):
                            if name in text:
                                finish(name, text)
                for name, due in list(deadlines.items()):
                    if time.monotonic() > due and name in pending:
                        pending.pop(name, None)
                        deadlines.pop(name, None)
                        say(tr('worker_timeout_3min'), 'warn')
            except (OSError, ValueError, KeyError):
                pass
            root.after(1000, redraw)

        redraw()
        try:
            last_clip[0] = clip_key(root.clipboard_get())
        except tk.TclError:
            last_clip[0] = clip_key('')
        root.after(1000, poll_clipboard)

    guarded(window)()
    root.mainloop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('gui', 'watch', 'stop'), nargs='?', default='gui')
    parser.add_argument('--install-dir', type=Path, default=INSTALL_DIR)
    args = parser.parse_args()
    if args.mode == 'watch':
        watch(args.install_dir.resolve())
    elif args.mode == 'stop':
        stop_worker(args.install_dir.resolve())
    else:
        target = args.install_dir.resolve()
        if HERE.resolve() != target and (target / 'app.py').is_file():
            for item in ('app.py', 'core.py', 'OPEN.cmd', 'ui_theme.py'):
                try:
                    core.atomic(target / item, (HERE / item).read_bytes())
                except OSError:
                    pass
        # Ярлык с иконкой создаёт Start.vbs (через cscript в УСТАНОВИТЬ.cmd),
        # поэтому здесь старый VBS-ярлык больше не нужен.
        launch_gui(target)


if __name__ == '__main__':
    main()
