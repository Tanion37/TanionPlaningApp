"""Снимок таблицы в приватный GitHub.

Слоты 09:00, 12:00, 18:00, 21:00 мск. Планировщик вызывает maybe_start из таймера:
если приложение в этот час было закрыто, снимок делается при следующем запуске.
Повтор той же неудачи — не чаще раза в 10 минут.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger("tanion.github_backup")

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
TZ = timezone(timedelta(hours=3))

GIT_NAME = "Tanion37"
GIT_EMAIL = "yury.yamshchikov@gmail.com"
GIT_BIN = shutil.which("git") or r"C:\Program Files\Git\cmd\git.exe"

BACKUP_PATHS = (
    "data/tasks.xlsx",
    "customers.json",
    "tasks.json",
    "data/tag_order.json",
)
BACKUP_HOURS = (9, 12, 18, 21)
RETRY_SEC = 600
LOCK_WAIT_SEC = 90

_gate = threading.Lock()
_running = False


def _root() -> Path:
    from .paths import app_root

    return app_root()


def _git(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    root = _root()
    cmd = [
        GIT_BIN,
        "-c",
        f"safe.directory={root.as_posix()}",
        "-c",
        f"user.name={GIT_NAME}",
        "-c",
        f"user.email={GIT_EMAIL}",
        "-C",
        str(root),
        *args,
    ]
    flags = CREATE_NO_WINDOW if sys.platform == "win32" else 0
    env = os.environ.copy()
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    startupinfo = None
    if sys.platform == "win32":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 0
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=check,
        env=env,
        startupinfo=startupinfo,
        creationflags=flags,
    )


def _existing_backup_paths() -> list[str]:
    root = _root()
    return [rel for rel in BACKUP_PATHS if (root / rel).is_file()]


def slot_key(now: datetime | None = None) -> str:
    now = now or datetime.now(TZ)
    return now.strftime("%Y-%m-%dT%H")


def latest_due_slot(now: datetime | None = None) -> str:
    """Последний слот, который уже должен был сняться. До 09:00 — вчерашний 21:00."""
    now = now or datetime.now(TZ)
    passed = [hour for hour in BACKUP_HOURS if hour <= now.hour]
    if passed:
        return now.strftime("%Y-%m-%d") + f"T{max(passed):02d}"
    yesterday = now - timedelta(days=1)
    return yesterday.strftime("%Y-%m-%d") + f"T{BACKUP_HOURS[-1]:02d}"


def is_backup_hour(now: datetime | None = None) -> bool:
    now = now or datetime.now(TZ)
    return now.hour in BACKUP_HOURS and now.minute == 0


def _state_path() -> Path:
    return _root() / "data" / "sync" / "github_backup.json"


def _load_state() -> dict:
    try:
        data = json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_state(data: dict) -> None:
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _parse_local(value) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=TZ)
    return parsed.astimezone(TZ)


def backup_due(now: datetime | None = None) -> str | None:
    """Слот, который пора снять. None — уже снят или неудача была меньше 10 минут назад."""
    now = now or datetime.now(TZ)
    slot = latest_due_slot(now)
    state = _load_state()
    if state.get("last_slot") == slot:
        return None
    if state.get("last_attempt_slot") == slot and state.get("last_ok") is False:
        attempted = _parse_local(state.get("last_attempt_at"))
        if attempted is not None and (now - attempted).total_seconds() < RETRY_SEC:
            return None
    return slot


def _remember(now: datetime, ok: bool, msg: str) -> None:
    state = _load_state()
    state["last_attempt_slot"] = latest_due_slot(now)
    state["last_attempt_at"] = now.isoformat(timespec="seconds")
    state["last_ok"] = bool(ok)
    state["last_message"] = msg
    if ok:
        state["last_slot"] = latest_due_slot(now)
    _save_state(state)


@contextmanager
def _git_lock():
    """Планировщик и бот не коммитят одну таблицу одновременно."""
    path = _root() / "data" / "sync" / "github_backup.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.time() + LOCK_WAIT_SEC
    with open(path, "a+b") as handle:
        if sys.platform != "win32":
            yield
            return
        import msvcrt

        while True:
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.time() >= deadline:
                    raise TimeoutError(path) from None
                time.sleep(0.2)
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def run_backup(*, now: datetime | None = None) -> tuple[bool, str]:
    """Commit+push снимок задач. Возвращает (ok, короткое сообщение)."""
    now = now or datetime.now(TZ)
    stamp = now.strftime("%Y-%m-%d %H:%M")
    try:
        with _git_lock():
            ok, msg = _run_backup(now)
    except TimeoutError:
        return False, f"Бекап {stamp}: уже выполняется"
    _remember(now, ok, msg)
    return ok, msg


def _run_backup(now: datetime) -> tuple[bool, str]:
    stamp = now.strftime("%Y-%m-%d %H:%M")
    if not Path(GIT_BIN).is_file() and not shutil.which("git"):
        msg = f"Бекап {stamp}: git не найден"
        _sync_reminder(False)
        return False, msg
    paths = _existing_backup_paths()
    if not paths:
        msg = f"Бекап {stamp}: нет файлов ({', '.join(BACKUP_PATHS)})"
        _sync_reminder(False)
        return False, msg

    try:
        status = _git("status", "--porcelain", "--", *paths)
    except subprocess.CalledProcessError as exc:
        err = (exc.stderr or exc.stdout or str(exc)).strip()
        msg = f"Бекап {stamp}: git status ошибка – {err[:200]}"
        _sync_reminder(False)
        return False, msg
    except OSError as exc:
        msg = f"Бекап {stamp}: OS ошибка – {exc}"
        _sync_reminder(False)
        return False, msg

    if not status.stdout.strip():
        _sync_reminder(True)
        return True, f"Бекап {stamp}: без изменений (уже в git)"

    try:
        _git("add", "--", *paths)
        commit_msg = f"backup(tasks): снимок {stamp} (мск)"
        commit = _git("commit", "-m", commit_msg, check=False)
        if commit.returncode != 0:
            out = (commit.stdout or "") + (commit.stderr or "")
            if "nothing to commit" in out.lower():
                _sync_reminder(True)
                return True, f"Бекап {stamp}: без изменений (уже в git)"
            msg = f"Бекап {stamp}: commit ошибка – {out.strip()[:240]}"
            _sync_reminder(False)
            return False, msg

        push = _git("push", "origin", "HEAD", check=False)
        if push.returncode != 0:
            err = (push.stderr or push.stdout or "").strip()
            msg = f"Бекап {stamp}: push ошибка – {err[:240]}"
            _sync_reminder(False)
            return False, msg

        short = _git("rev-parse", "--short", "HEAD").stdout.strip()
        _sync_reminder(True)
        return True, f"Бекап {stamp}: OK, GitHub ({short})"
    except subprocess.CalledProcessError as exc:
        err = (exc.stderr or exc.stdout or str(exc)).strip()
        msg = f"Бекап {stamp}: ошибка – {err[:240]}"
        _sync_reminder(False)
        return False, msg
    except OSError as exc:
        msg = f"Бекап {stamp}: OS ошибка – {exc}"
        _sync_reminder(False)
        return False, msg


def _sync_reminder(ok: bool) -> None:
    try:
        from .backup_task import sync_backup_reminder

        sync_backup_reminder(ok)
    except Exception:
        log.warning("напоминание о бэкапе не записалось", exc_info=True)


def maybe_start() -> None:
    """Снять слот в фоне, если он ещё не снят. Вызов из таймера интерфейса."""
    global _running
    with _gate:
        if _running:
            return
        try:
            due = backup_due()
        except Exception:
            log.warning("не удалось проверить слот бэкапа", exc_info=True)
            return
        if not due:
            return
        _running = True

    def work() -> None:
        global _running
        try:
            ok, msg = run_backup()
            if ok:
                log.info("%s", msg)
            else:
                log.warning("%s", msg)
        except Exception:
            log.warning("бэкап в GitHub не выполнен", exc_info=True)
        finally:
            with _gate:
                _running = False

    threading.Thread(target=work, name="github-backup", daemon=True).start()
