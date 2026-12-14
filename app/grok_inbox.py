"""Очередь задач от Grok: JSON в data/inbox, в таблицу пишет только приложение.

Запуск с ПК (рабочая папка не важна):

    py -3 D:\\CURSOR\\TanionPlaning\\scripts\\enqueue_grok_tasks.py

JSON приходит в stdin или через --json / --file.
"""

from __future__ import annotations

import argparse
import json
import logging
import shutil
import sys
import time
import uuid
from datetime import date, timedelta
from pathlib import Path

from .executors_store import DEFAULT_EXECUTOR
from .models import Task, parse_date
from .tags import (
    ACTUAL_TAG,
    BACKLOG_TAG,
    BY_KEY,
    CANCEL_TAG,
    DONE_TAG,
    INBOX_TAG,
    normalize_tag_token,
)
from .xlsx_store import TaskStore, now_date

log = logging.getLogger("tanion.grok_inbox")

MAX_TASKS = 30
KEEP_SNAPSHOTS = 40
FRESH_SEC = 2.0


def inbox_dir(root: Path | None = None) -> Path:
    from .paths import app_root

    base = root or app_root()
    return base / "data" / "inbox"


def _seen_path(folder: Path) -> Path:
    return folder / "seen.json"


def _load_seen(folder: Path) -> dict[str, str]:
    try:
        data = json.loads(_seen_path(folder).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError):
        return {}
    ids = data.get("ids") if isinstance(data, dict) else None
    if not isinstance(ids, dict):
        return {}
    return {str(key): str(value) for key, value in ids.items() if str(key).strip()}


def _save_seen(folder: Path, ids: dict[str, str]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    _seen_path(folder).write_text(
        json.dumps({"ids": ids}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _snapshot(xlsx: Path) -> None:
    if not xlsx.is_file():
        return
    dest_dir = xlsx.parent / "backups"
    dest_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = dest_dir / f"tasks-{stamp}-before-import.xlsx"
    n = 2
    while dest.exists():
        dest = dest_dir / f"tasks-{stamp}-before-import-{n}.xlsx"
        n += 1
    shutil.copy2(xlsx, dest)
    files = sorted(
        (
            path
            for path in dest_dir.glob("tasks-*.xlsx")
            if "before-grok" not in path.name
        ),
        key=lambda path: path.stat().st_mtime,
    )
    for old in files[:-KEEP_SNAPSHOTS]:
        try:
            old.unlink()
        except OSError:
            log.warning("не удалось удалить старый снимок %s", old, exc_info=True)


def parse_when(value, *, today: date | None = None) -> date | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    folded = text.casefold().replace("ё", "е")
    base = today or now_date()
    if folded == "сегодня":
        return base
    if folded == "завтра":
        return base + timedelta(days=1)
    if folded == "послезавтра":
        return base + timedelta(days=2)
    return parse_date(text)


def _tag_lists(raw) -> tuple[list[str], list[str]]:
    if raw is None:
        parts: list[str] = []
    elif isinstance(raw, list):
        parts = [str(item).strip() for item in raw if str(item).strip()]
    else:
        parts = [part.strip() for part in str(raw).replace(",", " ").split() if part.strip()]
    known: list[str] = []
    unknown: list[str] = []
    for part in parts:
        key = normalize_tag_token(part)
        if key and key in BY_KEY:
            if key not in known:
                known.append(key)
        else:
            unknown.append(part)
    return known, unknown


def _executor(name, names: list[str] | None) -> str:
    raw = str(name or "").strip()
    if not raw:
        return DEFAULT_EXECUTOR
    folded = raw.casefold()
    for item in names or []:
        if str(item).casefold() == folded:
            return str(item)
    return raw


def _tasks_from_payload(payload) -> list[dict]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        raise ValueError("нужен объект с полем tasks или одна задача с title")
    tasks = payload.get("tasks")
    if isinstance(tasks, list):
        return [item for item in tasks if isinstance(item, dict)]
    if payload.get("title"):
        return [payload]
    raise ValueError("в JSON нет задач")


def _move(path: Path, folder_name: str) -> None:
    dest_dir = path.parent / folder_name
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / path.name
    if dest.exists():
        dest = dest_dir / f"{path.stem}-{uuid.uuid4().hex[:6]}{path.suffix}"
    shutil.move(str(path), str(dest))


def import_pending(
    store: TaskStore,
    *,
    folder: Path | None = None,
    executor_names: list[str] | None = None,
) -> list[Task]:
    """Забрать *.json из папки. Незнакомые теги уходят в описание, файл после разбора уезжает в done/."""
    folder = folder or inbox_dir()
    if not folder.is_dir():
        return []
    created: list[Task] = []
    files = sorted(
        path
        for path in folder.glob("*.json")
        if path.is_file() and path.name != "seen.json"
    )
    for path in files:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            items = _tasks_from_payload(payload)
        except (OSError, json.JSONDecodeError, UnicodeError, ValueError) as exc:
            age = time.time() - path.stat().st_mtime
            if age < FRESH_SEC:
                continue
            log.warning("файл очереди отклонён %s: %s", path.name, exc)
            _move(path, "failed")
            continue
        if len(items) > MAX_TASKS:
            log.warning("в %s больше %s задач", path.name, MAX_TASKS)
            _move(path, "failed")
            continue
        batch = _import_items(store, folder, items, executor_names)
        created.extend(batch)
        _move(path, "done")
    return created


def _import_items(
    store: TaskStore,
    folder: Path,
    items: list[dict],
    executor_names: list[str] | None,
) -> list[Task]:
    seen = _load_seen(folder)
    today = now_date()
    pending: list[tuple[str, Task]] = []
    added_ids: list[str] = []
    try:
        return _append_items(
            store, folder, items, executor_names, seen, today, pending, added_ids
        )
    except Exception:
        if added_ids:
            store.tasks[:] = [task for task in store.tasks if task.id not in set(added_ids)]
        raise


def _append_items(
    store: TaskStore,
    folder: Path,
    items: list[dict],
    executor_names: list[str] | None,
    seen: dict[str, str],
    today: date,
    pending: list[tuple[str, Task]],
    added_ids: list[str],
) -> list[Task]:
    for item in items:
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        external_id = str(item.get("external_id") or "").strip()
        if external_id and external_id in seen:
            continue
        tags, unknown = _tag_lists(item.get("tags"))
        start_at = parse_when(item.get("start"), today=today)
        if start_at is None:
            start_at = today
        due_at = parse_when(item.get("due"), today=today)
        skip_inbox = start_at > today or any(
            tag in {ACTUAL_TAG, BACKLOG_TAG, DONE_TAG, CANCEL_TAG} for tag in tags
        )
        if not skip_inbox and INBOX_TAG not in tags:
            tags.insert(0, INBOX_TAG)
        description = str(item.get("description") or "").strip()
        if unknown:
            note = "Неизвестные теги: " + ", ".join(unknown)
            description = f"{description}\n{note}".strip()
        task = store.add_task(
            title[:500],
            start_at=start_at,
            due_at=due_at,
            project=str(item.get("project") or "").strip(),
            description=description[:4000],
            tags=tags,
            author=str(item.get("author") or "Grok").strip() or "Grok",
            executor=_executor(item.get("executor"), executor_names),
            source="grok",
            persist=False,
        )
        added_ids.append(task.id)
        pending.append((external_id, task))
    if not pending:
        return []
    _snapshot(store.path)
    store.save()
    added_ids.clear()
    for external_id, task in pending:
        if external_id:
            seen[external_id] = task.id
    if any(external_id for external_id, _task in pending):
        try:
            _save_seen(folder, seen)
        except OSError:
            log.warning("не удалось запомнить external_id", exc_info=True)
    return [task for _external_id, task in pending]


def enqueue(payload: dict, folder: Path | None = None) -> Path:
    """Положить проверенный JSON в очередь. Пишет через временный файл, чтобы приложение не прочитало обрывок."""
    folder = folder or inbox_dir()
    folder.mkdir(parents=True, exist_ok=True)
    _tasks_from_payload(payload)
    name = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8] + ".json"
    dest = folder / name
    tmp = dest.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(dest)
    return dest


def _read_payload(args: argparse.Namespace) -> dict:
    if args.json and args.file:
        raise SystemExit("Укажите что-то одно: --json или --file")
    if args.json:
        raw = args.json
    elif args.file:
        raw = Path(args.file).read_text(encoding="utf-8")
    else:
        raw = sys.stdin.read()
    if not str(raw).strip():
        raise SystemExit("Пустой JSON. Передайте задачи в stdin, --json или --file")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"JSON не разобран: {exc}") from exc
    if not isinstance(payload, dict):
        raise SystemExit("Нужен объект {\"tasks\": [...]}")
    items = _tasks_from_payload(payload)
    if not items:
        raise SystemExit("В tasks нет ни одной задачи")
    if len(items) > MAX_TASKS:
        raise SystemExit(f"Не больше {MAX_TASKS} задач за раз")
    if not any(str(item.get("title") or "").strip() for item in items):
        raise SystemExit("У задачи нет названия")
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Поставить задачи Grok в очередь планировщика")
    parser.add_argument("--json", help="JSON одной строкой")
    parser.add_argument("--file", help="Путь к JSON-файлу")
    parser.add_argument("--inbox", help="Папка очереди (по умолчанию data/inbox)")
    args = parser.parse_args(argv)
    payload = _read_payload(args)
    folder = Path(args.inbox) if args.inbox else inbox_dir()
    dest = enqueue(payload, folder)
    count = len(_tasks_from_payload(payload))
    print(f"В очереди: {count}. Файл {dest}")
    print("Запущенный планировщик заберёт задачи сам. Если окно закрыто — при следующем запуске.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
