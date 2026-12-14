"""Главное окно планировщика: экраны, свайп, fullscreen."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
import logging
import threading
import uuid

from PyQt6.QtCore import QEventLoop, QObject, QPoint, QRect, Qt, QThread, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMenu,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .annotations import AnnotationStore, LabelAnn, RectAnn
from .catalog_board import CatalogCanvas
from .activity_log import (
    append_log,
    apply_state_to_task,
    find_redo_target,
    find_undo_target,
    find_redo_targets,
    find_undo_targets,
    format_task_snapshot,
    snapshot_dict,
    task_from_state,
)
from .create_presets import PRESET_DONE, PRESET_INBOX, apply_preset_to_new_task_data
from .day_hide import hide_task as hide_task_on_day
from .day_tasks import (
    apply_done_keep,
    apply_inbox_to_task,
    apply_priority_section,
    refresh_inbox_tags,
)
from .day_tasks_board import DayTasksCanvas
from .executors_store import DEFAULT_EXECUTOR, DEMO_EXECUTORS, ExecutorsStore
from .focus_board import FocusCanvas
from .morning_review_board import MorningReviewCanvas
from .layout_metrics import content_left, content_right
from .lists_board import ListsCanvas
from .lists_store import ListsStore
from .logs_board import LogsCanvas
from .models import Task
from .period_roll import spawn_periodic_copies
from .sorting import SCREENS, TRIAGE_COLUMNS, apply_task_to_triage_column
from .tags import (
    ACTUAL_TAG,
    ANSWERS_TAG,
    BACKLOG_TAG,
    BY_KEY,
    CANCEL_TAG,
    CONTROL_TAG,
    CORRESPONDENCE_TAG,
    DELEGATE_TAG,
    DONE_CHECK_ACTION,
    DONE_KEEP_ACTION,
    DONE_TAG,
    IMPORTANT_TAG,
    INBOX_TAG,
    SOCIAL_TAG,
    SPECIAL_ACTION_KEYS,
    THINK_TAG,
    MONTH_ACTION,
    TODAY_ACTION,
    TOMORROW_ACTION,
    URGENT_TAG,
    WEEK_ACTION,
    canonicalize_tag_key,
    clear_actual_tag,
)
from .widgets import (
    CIRCLE,
    TASK_BLOCK_H,
    TASK_W,
    CircleButton,
    EditTaskDialog,
    NewTaskDialog,
    TagBar,
    TagCircle,
    TaskBlock,
)
from .xlsx_store import TaskStore


def apply_status_tag(task, tag_key: str) -> None:
    """Назначить выполнена / отменена / беклог / контроль с побочными эффектами."""
    from .sorting import apply_backlog_deferral
    from .tags import BACKLOG_TAG, CONTROL_TAG, apply_control_tag

    key = canonicalize_tag_key(tag_key)
    if key == DONE_TAG:
        task.remove_tag(CANCEL_TAG)
        task.add_tag(DONE_TAG)
        if task.completed_at is None:
            task.completed_at = date.today()
        return
    if key == CANCEL_TAG:
        task.remove_tag(DONE_TAG)
        task.add_tag(CANCEL_TAG)
        return
    if key == BACKLOG_TAG:
        task.add_tag(BACKLOG_TAG)
        apply_backlog_deferral(task)
        return
    if key == CONTROL_TAG:
        apply_control_tag(task)
        return
    if key == ACTUAL_TAG:
        from .tags import clear_inbox_tag

        clear_inbox_tag(task)
        task.add_tag(ACTUAL_TAG)
        return
    task.add_tag(key)


def move_task_to_today(task, today: date | None = None) -> None:
    """Как drop в колонку ДЕЛАЕМ."""
    from .sorting import apply_task_to_triage_column

    apply_task_to_triage_column(task, "ДЕЛАЕМ", today)


def move_task_to_tomorrow(task, today: date | None = None) -> None:
    """Как drop в колонку ЗАВТРА."""
    from .sorting import apply_task_to_triage_column

    apply_task_to_triage_column(task, "ЗАВТРА", today)


def move_task_by_week(task, today: date | None = None) -> None:
    """Как drop в колонку НЕДЕЛЯ."""
    from .sorting import apply_task_to_triage_column

    apply_task_to_triage_column(task, "НЕДЕЛЯ", today)


def move_task_by_month(task, today: date | None = None) -> None:
    """Старт +1 календарный месяц, как кнопка «Мес»."""
    from .sorting import apply_month_shift

    apply_month_shift(task, today)


def apply_answers_tag(task, today: date | None = None) -> None:
    from .tags import CORRESPONDENCE_TAG, assign_start_at

    today = today or date.today()
    task.add_tag(CORRESPONDENCE_TAG)
    assign_start_at(task, today + timedelta(days=7))


def _demo_tasks(today: date | None = None) -> list[Task]:
    today = today or date.today()
    tomorrow = today + timedelta(days=1)
    return [
        Task(
            id="demo-1",
            title="Накормить кота философией",
            project="Котоплан",
            tags=[IMPORTANT_TAG, URGENT_TAG, ACTUAL_TAG],
            start_at=today,
            due_at=today,
        ),
        Task(
            id="demo-2",
            title="Найти смысл кнопки «ещё»",
            project="UX абсурд",
            tags=[URGENT_TAG, IMPORTANT_TAG, ACTUAL_TAG, "геймдизайн"],
            start_at=today - timedelta(days=2),
            due_at=today,
        ),
        Task(
            id="demo-3",
            title="Погладить кактус осторожно",
            project="Флора",
            tags=[IMPORTANT_TAG, ACTUAL_TAG, "личная"],
            start_at=tomorrow,
        ),
        Task(
            id="demo-4",
            title="Пересчитать облака",
            project="Метео",
            tags=["быстрая", INBOX_TAG],
            start_at=today + timedelta(days=3),
        ),
        Task(
            id="demo-5",
            title="Написать письмо будущему себе",
            project="Тайм-капс",
            tags=[THINK_TAG, ACTUAL_TAG],
            start_at=today,
        ),
        Task(
            id="demo-6",
            title="Изобрести вечный дедлайн",
            project="R&D шуток",
            tags=[BACKLOG_TAG, "сложная"],
        ),
        Task(
            id="demo-7",
            title="Выгулять дракона по расписанию",
            project="Мифология",
            tags=["уличная", INBOX_TAG],
            start_at=today,
        ),
        Task(
            id="demo-8",
            title="Починить вчера (аккуратно)",
            project="Ретро",
            tags=["сложная", ACTUAL_TAG],
            start_at=today - timedelta(days=1),
        ),
        Task(
            id="demo-9",
            title="Согласовать цвет невидимости",
            project="UX абсурд",
            tags=[IMPORTANT_TAG, URGENT_TAG, ACTUAL_TAG],
            start_at=today,
            due_at=today,
        ),
        Task(
            id="demo-10",
            title="Научить чайник ждать очереди",
            project="Быт",
            tags=[IMPORTANT_TAG, URGENT_TAG, ACTUAL_TAG, "быстрая"],
            start_at=today,
            due_at=today,
            executor="Чайник",
        ),
        Task(
            id="demo-11",
            title="Переименовать понедельник",
            project="Календарь",
            tags=[IMPORTANT_TAG, ACTUAL_TAG],
            start_at=today,
        ),
        Task(
            id="demo-12",
            title="Объяснить коту матрицу Эйзенхауэра",
            project="Котоплан",
            tags=[IMPORTANT_TAG, ACTUAL_TAG, "личная"],
            start_at=today,
        ),
        Task(
            id="demo-13",
            title="Измерить длину «пяти минут»",
            project="R&D шуток",
            tags=[ACTUAL_TAG, THINK_TAG],
            start_at=today,
        ),
        Task(
            id="demo-14",
            title="Сделать вид, что календарь согласен",
            project="Календарь",
            tags=[ACTUAL_TAG, "быстрая"],
            start_at=today,
        ),
        Task(
            id="demo-15",
            title="Найти носок из бэклога",
            project="Быт",
            tags=[INBOX_TAG, "личная"],
            start_at=today,
        ),
        Task(
            id="demo-16",
            title="Собрать колоду несделанных дел",
            project="Настолки",
            tags=[INBOX_TAG, "геймдизайн"],
            start_at=today,
        ),
        Task(
            id="demo-17",
            title="Протестировать кнопку «потом»",
            project="UX абсурд",
            tags=[INBOX_TAG, "сложная"],
            start_at=today,
        ),
        Task(
            id="demo-18",
            title="Уговорить принтер не судить",
            project="Офис",
            tags=[INBOX_TAG, "быстрая"],
            start_at=today,
        ),
        Task(
            id="demo-19",
            title="Помирить стикеры на холодильнике",
            project="Быт",
            tags=["личная", INBOX_TAG],
            start_at=tomorrow,
        ),
        Task(
            id="demo-20",
            title="Выдать кактусу премию за стойкость",
            project="Флора",
            tags=[IMPORTANT_TAG, ACTUAL_TAG, "личная"],
            start_at=tomorrow,
        ),
        Task(
            id="demo-21",
            title="Забронировать стол на двоих с дедлайном",
            project="Тайм-капс",
            tags=[THINK_TAG, ACTUAL_TAG],
            start_at=tomorrow,
        ),
        Task(
            id="demo-22",
            title="Провести ретроспективу вчерашнего сна",
            project="Ретро",
            tags=[THINK_TAG, INBOX_TAG],
            start_at=today + timedelta(days=3),
        ),
        Task(
            id="demo-23",
            title="Разложить кубики по характеру",
            project="Настолки",
            tags=["геймдизайн", ACTUAL_TAG],
            start_at=today + timedelta(days=4),
        ),
        Task(
            id="demo-24",
            title="Написать правила, которые никто не просил",
            project="Настолки",
            tags=["геймдизайн", "сложная", INBOX_TAG],
            start_at=today + timedelta(days=5),
        ),
        Task(
            id="demo-25",
            title="Перевести «срочно» на человеческий",
            project="R&D шуток",
            tags=[BACKLOG_TAG, THINK_TAG],
        ),
        Task(
            id="demo-26",
            title="Спрятать прокрастинацию в подвал",
            project="Быт",
            tags=[BACKLOG_TAG, "личная"],
        ),
        Task(
            id="demo-27",
            title="Найти кнопку «отменить вчера»",
            project="Ретро",
            tags=[BACKLOG_TAG, "сложная"],
        ),
        Task(
            id="demo-28",
            title="Научить Excel шутить",
            project="Офис",
            tags=[BACKLOG_TAG, "сложная"],
        ),
        Task(
            id="demo-29",
            title="Проверить, дышит ли дедлайн",
            project="R&D шуток",
            tags=[IMPORTANT_TAG, URGENT_TAG, ACTUAL_TAG],
            start_at=today - timedelta(days=1),
            due_at=today,
            executor="Кот",
        ),
        Task(
            id="demo-30",
            title="Собрать кворум из одной тарелки",
            project="Офис",
            tags=[ACTUAL_TAG, "быстрая"],
            start_at=today,
            executor="Кактус",
        ),
        Task(
            id="demo-31",
            title="Нарисовать карту к холодильнику",
            project="Мифология",
            tags=[ACTUAL_TAG, "уличная"],
            start_at=today,
            executor="Дракон",
        ),
        Task(
            id="demo-32",
            title="Вернуть смысл совещанию без повестки",
            project="Офис",
            tags=[DELEGATE_TAG, CONTROL_TAG, ACTUAL_TAG],
            start_at=today,
            executor="Кот",
        ),
        Task(
            id="demo-32b",
            title="Проверить, что Кактус нарисовал карту",
            project="Мифология",
            tags=[CONTROL_TAG],
            start_at=today,
        ),
        Task(
            id="demo-33",
            title="Ответить всем «ок» и жить дальше",
            project="Переписка",
            tags=[CORRESPONDENCE_TAG, "быстрая"],
            start_at=today,
        ),
        Task(
            id="demo-34",
            title="Подписать акт приёмки тишины",
            project="Переписка",
            tags=[CORRESPONDENCE_TAG, THINK_TAG],
            start_at=today + timedelta(days=2),
        ),
        Task(
            id="demo-35",
            title="Выгулять мысль вокруг квартала",
            project="Мифология",
            tags=["уличная", INBOX_TAG],
            start_at=today,
        ),
        Task(
            id="demo-36",
            title="Погладить свитер, который сам себя",
            project="Быт",
            tags=["личная", ACTUAL_TAG],
            start_at=today,
        ),
        Task(
            id="demo-37",
            title="Пересчитать слонов в комнате",
            project="Метео",
            tags=[SOCIAL_TAG, INBOX_TAG],
            start_at=today,
        ),
        Task(
            id="demo-38",
            title="Согласовать с луной время сна",
            project="Календарь",
            tags=[SOCIAL_TAG, "личная", ACTUAL_TAG],
            start_at=today,
        ),
    ]


class LabelBlock(QWidget):
    moved = pyqtSignal(str, float, float)
    selected = pyqtSignal(str)
    delete_requested = pyqtSignal(str)

    def __init__(self, item: LabelAnn, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.item = item
        self._drag_start: QPoint | None = None
        self._dragging = False
        self._selected = False
        self.setCursor(Qt.CursorShape.SizeAllCursor)
        self._relayout()

    def _relayout(self) -> None:
        font = QFont("Segoe UI", 11)
        metrics = QFontMetrics(font)
        w = max(40, metrics.horizontalAdvance(self.item.text) + 16)
        h = max(24, metrics.height() + 8)
        self.setFixedSize(w, h)
        self.update()

    def set_selected(self, value: bool) -> None:
        self._selected = value
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        bd = QColor("#1976D2") if self._selected else QColor("#888888")
        p.setPen(QPen(bd, 2 if self._selected else 1))
        p.setBrush(QColor("#FFFDE7"))
        p.drawRoundedRect(1, 1, self.width() - 2, self.height() - 2, 4, 4)
        p.setPen(QColor("#222222"))
        p.setFont(QFont("Segoe UI", 11))
        p.drawText(self.rect(), int(Qt.AlignmentFlag.AlignCenter), self.item.text)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start = event.position().toPoint()
            self._dragging = False
            self.selected.emit(self.item.id)
            self.raise_()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_start is None or not (event.buttons() & Qt.MouseButton.LeftButton):
            return
        if (event.position().toPoint() - self._drag_start).manhattanLength() < 6:
            return
        self._dragging = True
        parent = self.parentWidget()
        if parent is None:
            return
        pos = self.mapToParent(event.position().toPoint()) - self._drag_start
        self.move(max(0, pos.x()), max(0, pos.y()))

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self._dragging:
            self.moved.emit(self.item.id, float(self.x()), float(self.y()))
        self._drag_start = None
        self._dragging = False


class RectBlock(QWidget):
    moved = pyqtSignal(str, float, float)
    selected = pyqtSignal(str)

    def __init__(self, item: RectAnn, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.item = item
        self._drag_start: QPoint | None = None
        self._dragging = False
        self._selected = False
        self.setFixedSize(max(40, int(item.w)), max(30, int(item.h)))
        self.setCursor(Qt.CursorShape.SizeAllCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)

    def set_selected(self, value: bool) -> None:
        self._selected = value
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        bd = QColor("#D32F2F") if self._selected else QColor("#666666")
        p.setPen(QPen(bd, 2))
        p.setBrush(QColor(100, 100, 100, 30))
        p.drawRect(1, 1, self.width() - 2, self.height() - 2)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start = event.position().toPoint()
            self._dragging = False
            self.selected.emit(self.item.id)
            self.raise_()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_start is None or not (event.buttons() & Qt.MouseButton.LeftButton):
            return
        if (event.position().toPoint() - self._drag_start).manhattanLength() < 6:
            return
        self._dragging = True
        parent = self.parentWidget()
        if parent is None:
            return
        pos = self.mapToParent(event.position().toPoint()) - self._drag_start
        self.move(max(0, pos.x()), max(0, pos.y()))

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self._dragging:
            self.moved.emit(self.item.id, float(self.x()), float(self.y()))
        self._drag_start = None
        self._dragging = False


class ColumnScroll(QScrollArea):
    """Колонка фиксированной ширины задачи со скроллом колесом."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedWidth(TASK_W + 12)
        self.setFrameShape(QScrollArea.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setWidgetResizable(True)
        self._inner = QWidget()
        self._layout = QVBoxLayout(self._inner)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(8)
        self._layout.addStretch(1)
        self.setWidget(self._inner)

    def clear_tasks(self) -> None:
        while self._layout.count():
            item = self._layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)

    def add_block(self, block: TaskBlock) -> None:
        # stretch is last
        self._layout.insertWidget(self._layout.count() - 1, block)


class BoardCanvas(QWidget):
    """Холст одного экрана с колонками задач и панелью тегов."""

    def __init__(
        self,
        store: TaskStore,
        screen_id: str,
        main: "MainWindow",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.store = store
        self.screen_id = screen_id
        self.main = main
        self.blocks: dict[str, TaskBlock] = {}
        self.label_blocks: dict[str, LabelBlock] = {}
        self.rect_blocks: dict[str, RectBlock] = {}
        self._column_scrolls: list[ColumnScroll] = []
        self.setMinimumSize(900, 600)
        self.setAttribute(Qt.WidgetAttribute.WA_AcceptTouchEvents, True)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)

        self.tag_bar = TagBar(self)
        self.tag_bar.tag_clicked.connect(self.main.on_tag_pick)
        self.tag_bar.order_changed.connect(self.main.on_tag_order_changed)
        self.setProperty("tag_bar", self.tag_bar)

        self._press_pos: QPoint | None = None
        self._swipe_armed = False
        self.swipe_callback = None
        self._column_titles: list[tuple[str, int, bool]] = []
        self._rect_drag_origin: QPoint | None = None
        self._rect_rubber: QRect | None = None
        # (title, x_left, x_right) for triage drop hit-test
        self._column_bounds: list[tuple[str, int, int]] = []
        self._gorit_task_ids: set[str] = set()
        self._column_task_ids: dict[str, list[str]] = {}

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.tag_bar.setGeometry(
            0, self.height() - self.tag_bar.height(), self.width(), self.tag_bar.height()
        )
        self.tag_bar.raise_()
        if self.screen_id == "triage" and not self.main.filter_tag and self.main.filter_project is None:
            self.rebuild()

    def _visible_tasks(self) -> list[Task]:
        return self.main.visible_tasks()

    def rebuild(self) -> None:
        for block in list(self.blocks.values()):
            block.setParent(None)
            block.deleteLater()
        self.blocks.clear()
        for col in self._column_scrolls:
            col.setParent(None)
            col.deleteLater()
        self._column_scrolls.clear()
        for w in list(self.label_blocks.values()) + list(self.rect_blocks.values()):
            w.setParent(None)
            w.deleteLater()
        self.label_blocks.clear()
        self.rect_blocks.clear()

        filter_tag = self.main.filter_tag
        filter_project = self.main.filter_project
        self.tag_bar.set_active_filter(filter_tag)
        tasks_all = self._visible_tasks()

        if filter_tag == DONE_TAG:
            tasks_pool = [t for t in tasks_all if t.is_done()]
            columns = [("Выполнена", tasks_pool)]
            center_titles = True
            use_scroll = False
        elif filter_tag == CANCEL_TAG:
            tasks_pool = [t for t in tasks_all if t.is_cancelled()]
            columns = [("Отменена", tasks_pool)]
            center_titles = True
            use_scroll = False
        elif filter_tag:
            tasks_pool = [
                t
                for t in tasks_all
                if t.has_tag(filter_tag) and not t.is_hidden_from_boards()
            ]
            columns = [(f"Тег: {filter_tag}", tasks_pool)]
            center_titles = False
            use_scroll = False
        elif filter_project is not None:
            from .projects import resolve_project_name, same_project

            needle = filter_project.strip()
            display = resolve_project_name(needle, tasks_all) or needle or "без проекта"
            tasks_pool = [t for t in tasks_all if same_project(t.project, needle)]
            tasks_pool.sort(
                key=lambda t: (
                    0 if not t.is_hidden_from_boards() else 1,
                    0 if t.is_done() else 1 if t.is_cancelled() else 0,
                    t.title.casefold(),
                )
            )
            columns = [(display, tasks_pool)]
            center_titles = True
            use_scroll = False
        elif self.screen_id == "backlog":
            from .sorting import screen_backlog

            columns = screen_backlog(tasks_all)
            center_titles = False
            use_scroll = True
        else:
            layout_fn = next(fn for sid, _title, fn in SCREENS if sid == self.screen_id)
            columns = layout_fn(tasks_all)
            center_titles = self.screen_id == "projects"
            use_scroll = self.screen_id == "triage"

        self._column_task_ids = {
            title: [t.id for t in lst] for title, lst in columns
        }
        col_gap = 20 if self.screen_id == "triage" else 24
        top = 48
        usable_h = max(100, self.height() - self.tag_bar.height() - top - 16)
        self._column_bounds = []
        self._gorit_task_ids = set()
        on_left = bool(getattr(self.main, "_controls_on_left", False))
        left_m = content_left(on_left, base=16)
        right_m = content_right(on_left, base=16)
        content_w = max(TASK_W, self.width() - left_m - right_m)

        if use_scroll and self.screen_id == "triage" and columns:
            # Справа: ДЕЛАЕМ…ТУМАН; слева: свободная зона ГОРИТ
            gorit_title, gorit_tasks = columns[0]
            other_cols = columns[1:]
            n_other = len(other_cols)
            other_w = n_other * TASK_W + max(0, n_other - 1) * col_gap
            other_start = max(
                left_m + TASK_W + col_gap,
                left_m + content_w - other_w,
            )

            title_xs: list[int] = []
            # ГОРИТ zone: [left_m .. other_start)
            title_xs.append(left_m)
            self._column_bounds.append((gorit_title, left_m, other_start))
            self._gorit_task_ids = {t.id for t in gorit_tasks}
            stack_y = top
            stack_x = left_m
            max_x = max(left_m, other_start - TASK_W)
            for task in gorit_tasks:
                block = self._make_block(task)
                if (
                    task.pos_x is not None
                    and task.pos_y is not None
                    and not self.main.demo_mode
                    and left_m <= int(task.pos_x) < other_start
                ):
                    bx = min(max(left_m, int(task.pos_x)), max_x)
                    by = int(task.pos_y)
                else:
                    bx, by = stack_x, stack_y
                    stack_y += block.height() + 8
                    if stack_y + TASK_BLOCK_H > top + usable_h:
                        stack_y = top
                        stack_x += TASK_W + 8
                        if stack_x > max_x:
                            stack_x = left_m
                        bx = stack_x
                block.move(bx, by)
                block.show()
                self.blocks[task.id] = block

            for col_idx, (title, tasks) in enumerate(other_cols):
                x = other_start + col_idx * (TASK_W + col_gap)
                title_xs.append(x)
                x_right = x + TASK_W + (col_gap if col_idx < n_other - 1 else right_m)
                if col_idx == n_other - 1:
                    x_right = self.width() - right_m
                self._column_bounds.append((title, x, x_right))
                scroll = ColumnScroll(self)
                scroll.setGeometry(x, top, TASK_W + 12, usable_h)
                for task in tasks:
                    block = self._make_block(task)
                    scroll.add_block(block)
                    self.blocks[task.id] = block
                scroll.show()
                self._column_scrolls.append(scroll)

            self._column_titles = [
                (c[0], title_xs[i], False) for i, c in enumerate(columns)
            ]
        elif use_scroll:
            n = len(columns)
            total_w = n * TASK_W + max(0, n - 1) * col_gap
            start_x = max(left_m, left_m + content_w - total_w)
            title_xs = []
            for col_idx, (title, tasks) in enumerate(columns):
                x = start_x + col_idx * (TASK_W + col_gap)
                title_xs.append(x)
                scroll = ColumnScroll(self)
                scroll.setGeometry(x, top, TASK_W + 12, usable_h)
                for task in tasks:
                    block = self._make_block(task)
                    scroll.add_block(block)
                    self.blocks[task.id] = block
                scroll.show()
                self._column_scrolls.append(scroll)
            self._column_titles = [
                (c[0], title_xs[i], center_titles) for i, c in enumerate(columns)
            ]
        else:
            left = left_m
            max_task_x = max(left_m, self.width() - right_m - TASK_W)
            for col_idx, (title, tasks) in enumerate(columns):
                x = left + col_idx * (TASK_W + col_gap)
                y = top
                for task in tasks:
                    block = self._make_block(task)
                    if (
                        task.pos_x is not None
                        and task.pos_y is not None
                        and self.screen_id == "urgency"
                        and not filter_tag
                        and filter_project is None
                        and not self.main.demo_mode
                    ):
                        bx = min(max(left_m, int(task.pos_x)), max_task_x)
                        by = int(task.pos_y)
                    else:
                        bx = min(x, max_task_x)
                        by = y
                        y += block.height() + 8
                        if y + TASK_BLOCK_H > top + usable_h:
                            y = top
                            x += TASK_W + col_gap
                            bx = min(x, max_task_x)
                    block.move(bx, by)
                    block.show()
                    self.blocks[task.id] = block
            self._column_titles = [
                (c[0], left + i * (TASK_W + col_gap), center_titles)
                for i, c in enumerate(columns)
            ]

        if not self.main.demo_mode:
            self._rebuild_annotations()
        self.tag_bar.raise_()
        self.update()

    def column_at(self, x: int) -> str | None:
        for title, left, right in self._column_bounds:
            if left <= x < right:
                return title
        return None

    def handle_task_drop_position(self, task_id: str, x: float, y: float) -> None:
        """После drag на triage: колонка → мутация полей; в ГОРИТ ещё и pos."""
        if self.screen_id != "triage":
            return
        if self.main.filter_tag or self.main.filter_project is not None:
            return
        col = self.column_at(int(x + TASK_W / 2))
        if not col or col not in TRIAGE_COLUMNS:
            self.main.reload_boards()
            return
        if self.main.demo_mode:
            task = next((t for t in self.main.demo_tasks if t.id == task_id), None)
            if not task:
                return
            apply_task_to_triage_column(task, col)
            if col == "ГОРИТ":
                task.pos_x = x
                task.pos_y = y
            self.main.reload_boards()
            return
        task = self.store.get(task_id)
        if not task:
            return
        before = format_task_snapshot(task)
        before_state = snapshot_dict(task)
        apply_task_to_triage_column(task, col)
        if col == "ГОРИТ":
            task.pos_x = x
            task.pos_y = y
        else:
            task.pos_x = None
            task.pos_y = None
        self.main.request_save()
        append_log(
            "moved",
            task,
            before=before,
            detail=col,
            source="app",
            before_state=before_state,
        )
        self.main._last_paint_key = None
        self.main.reload_boards()
        self.main._sync_history_buttons()

    def _make_block(self, task: Task) -> TaskBlock:
        block = TaskBlock(task, self, executor_names=self.main._executor_names())
        block.moved.connect(self._on_moved)
        block.dropped_on_tag.connect(self._on_tag_drop)
        block.tag_dropped.connect(self._on_tag_drop)
        block.double_clicked.connect(self.main.edit_task)
        block.project_clicked.connect(self.main.on_project_filter)
        block.clicked.connect(self.main.on_task_clicked)
        block.role_changed.connect(self.main.on_task_role)
        block.executor_changed.connect(self.main.on_assignment_executor)
        block.add_linked.connect(self.main.on_task_add_linked)
        from .task_graph import linked_task_title

        block.set_linked_title(linked_task_title(self.main.visible_tasks(), task))
        block.set_marked(task.id == self.main.selected_task_id)
        return block

    def _rebuild_annotations(self) -> None:
        labels, rects = self.main.annotations.for_screen(self.screen_id)
        for item in labels:
            w = LabelBlock(item, self)
            w.move(int(item.x), int(item.y))
            w.moved.connect(self._on_label_moved)
            w.selected.connect(self.main.on_annotation_selected)
            w.show()
            self.label_blocks[item.id] = w
        for item in rects:
            w = RectBlock(item, self)
            w.move(int(item.x), int(item.y))
            w.moved.connect(self._on_rect_moved)
            w.selected.connect(self.main.on_annotation_selected)
            w.show()
            self.rect_blocks[item.id] = w

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        from .theme import board_bg, readable

        painter.fillRect(self.rect(), QColor(board_bg()))
        painter.setPen(QColor(readable("#666666")))
        font = QFont("Segoe UI", 10)
        font.setBold(True)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        for title, x, centered in getattr(self, "_column_titles", []):
            if centered:
                text_w = metrics.horizontalAdvance(title)
                tx = x + (TASK_W - text_w) // 2
                painter.drawText(max(x, tx), 28, title)
            else:
                painter.drawText(x, 28, title)
        if self._rect_rubber is not None:
            painter.setPen(QPen(QColor("#D32F2F"), 2, Qt.PenStyle.DashLine))
            painter.setBrush(QColor(211, 47, 47, 40))
            painter.drawRect(self._rect_rubber)

    def _on_moved(self, task_id: str, x: float, y: float) -> None:
        if self.main.demo_mode:
            if self.screen_id == "triage":
                self.handle_task_drop_position(task_id, x, y)
            return
        if self.screen_id == "triage":
            self.handle_task_drop_position(task_id, x, y)
            return
        task = self.store.get(task_id)
        if not task:
            return
        if y + TASK_BLOCK_H > self.height() - self.tag_bar.height():
            return
        task.pos_x = x
        task.pos_y = y
        self.main.request_save()

    def _on_label_moved(self, ann_id: str, x: float, y: float) -> None:
        for item in self.main.annotations.labels:
            if item.id == ann_id:
                item.x = x
                item.y = y
                self.main.annotations.update_label(item)
                break

    def _on_rect_moved(self, ann_id: str, x: float, y: float) -> None:
        for item in self.main.annotations.rects:
            if item.id == ann_id:
                item.x = x
                item.y = y
                self.main.annotations.update_rect(item)
                break

    def _on_tag_drop(self, task_id: str, tag_key: str) -> None:
        self.main.apply_action_to_task(task_id, tag_key)

    def _column_title_at(self, x: int) -> str | None:
        for title, left, right in self._column_bounds:
            if left <= x < right:
                return title
        for title, tx, _centered in self._column_titles:
            if tx <= x < tx + TASK_W + 24:
                return title
        return None

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pos = event.position().toPoint()
        if pos.y() <= 40 and getattr(self.main, "paint_mode", None):
            title = self._column_title_at(pos.x())
            if title:
                ids = self._column_task_ids.get(title) or []
                if self.main._apply_current_brush_to_ids(ids):
                    return
        child = self.childAt(pos)

        if self.main.place_label_mode:
            self.main.begin_label_at(self.screen_id, pos)
            return
        if self.main.draw_rect_mode:
            self._rect_drag_origin = pos
            self._rect_rubber = QRect(pos, pos)
            self.update()
            return

        if child is None:
            self._press_pos = pos
            self._swipe_armed = True
            self.main.on_annotation_selected("")
            if self.main.paint_mode:
                self.main.clear_paint_mode()
        elif isinstance(child, TagBar):
            self._press_pos = None
            self._swipe_armed = False
        else:
            self._press_pos = None
            self._swipe_armed = False

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._rect_drag_origin is not None and self.main.draw_rect_mode:
            cur = event.position().toPoint()
            self._rect_rubber = QRect(self._rect_drag_origin, cur).normalized()
            self.update()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self._rect_drag_origin is not None and self._rect_rubber is not None:
            r = self._rect_rubber
            self._rect_drag_origin = None
            self._rect_rubber = None
            self.update()
            if r.width() >= 20 and r.height() >= 20:
                self.main.finish_rect(
                    self.screen_id, float(r.x()), float(r.y()), float(r.width()), float(r.height())
                )
            else:
                self.main.cancel_draw_modes()
            return
        if self._press_pos is None:
            return
        delta = event.position().toPoint() - self._press_pos
        self._press_pos = None
        if abs(delta.x()) > 80 and abs(delta.x()) > abs(delta.y()):
            if self.swipe_callback and self._swipe_armed:
                self.swipe_callback(-1 if delta.x() < 0 else 1)


def _restart_supervised_bots() -> None:
    """Снять и сразу поднять ботов из TAS-реестра. Нет TAS — пропустить."""
    import subprocess
    import sys

    try:
        from .tas_secrets import tas_root

        script = tas_root() / "scripts" / "bots_supervisor.py"
    except FileNotFoundError:
        return
    if not script.is_file():
        return
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    if pythonw.is_file():
        exe = pythonw
    flags = 0x08000000 | 0x00000008 | 0x00000200
    subprocess.Popen(
        [str(exe), str(script), "--restart-bots"],
        cwd=str(script.parent),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        close_fds=True,
    )


log = logging.getLogger("tanion.main_window")


class _BookWorker(QObject):
    """Запись книги и обмен с Supabase вне потока окна."""

    kick = pyqtSignal(bool, bool)
    done = pyqtSignal(object)

    def __init__(self, store) -> None:
        super().__init__()
        self.store = store

    @pyqtSlot(bool, bool)
    def run_job(self, do_save: bool, do_sync: bool) -> None:
        result: dict = {"changed": False, "conflict_ids": [], "reauth": False, "error": ""}
        try:
            if do_save:
                self.store.save()
            if do_sync:
                state = _cloud_session_state()
                if state == "reauth":
                    result["reauth"] = True
                elif state == "ok":
                    from .supabase_sync import sync_store

                    changed, conflicts = sync_store(self.store)
                    result["changed"] = bool(changed)
                    result["conflict_ids"] = [
                        task.id for task in conflicts if getattr(task, "conflict", 0)
                    ]
        except Exception as exc:
            log.warning("фоновая запись не удалась", exc_info=True)
            result["error"] = str(exc)
        self.done.emit(result)


def _cloud_session_state() -> str:
    """ok — можно синхронизировать, reauth — нужен пароль, skip — сейчас не с чем."""
    from .supa import has_live_session, refresh_saved_session, remembered

    if not remembered():
        return "ok" if has_live_session() else "skip"
    state = refresh_saved_session()
    if state == "rejected":
        return "reauth"
    if state == "offline" and not has_live_session():
        return "skip"
    if state not in ("ok", "offline"):
        return "skip"
    return "ok"


class MainWindow(QMainWindow):
    def __init__(
        self,
        store: TaskStore,
        annotations: AnnotationStore | None = None,
        *,
        sync_enabled: bool = True,
    ) -> None:
        from .theme import load as load_theme

        load_theme()
        super().__init__()
        self.store = store
        self.lists_store = ListsStore(store.path)
        self.executors_store = ExecutorsStore(store.path)
        self.executors_store.load()
        self.annotations = annotations or AnnotationStore.load()
        self.filter_tag: str | None = None
        self.filter_project: str | None = None
        self.selected_task_id: str | None = None
        self.selected_ann_id: str | None = None
        self.demo_mode = False
        self._sync_enabled = sync_enabled
        self.demo_tasks: list[Task] = []
        self.place_label_mode = False
        self.draw_rect_mode = False
        self._label_editor: QLineEdit | None = None
        # Режим «кисти»: ("tag", key) | ("action", key) | None
        self.paint_mode: tuple[str, str] | None = None
        self._last_paint_key: tuple[str, str] | None = None  # (task_id, action) для повторного клика
        self._controls_on_left = False
        self._save_pending = False
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(250)
        self._save_timer.timeout.connect(self._flush_save)
        self._periodic_day = date.today()
        self.setWindowTitle("TanionPlaning")
        self.resize(1280, 800)
        self._fullscreen = False

        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.chrome = QWidget()
        chrome_layout = QHBoxLayout(self.chrome)
        self.title_label = QLabel("TanionPlaning")
        self.title_label.setStyleSheet("font-size: 18px; font-weight: 600; padding: 8px;")
        chrome_layout.addWidget(self.title_label)
        chrome_layout.addStretch(1)

        self.screen_label = QLabel("")
        chrome_layout.addWidget(self.screen_label)

        self.filter_label = QLabel("")
        self.filter_label.setStyleSheet("color: #886600; padding: 4px;")
        chrome_layout.addWidget(self.filter_label)

        self.btn_clear_filter = QPushButton("Сбросить фильтр")
        self.btn_clear_filter.clicked.connect(self.clear_filters)
        self.btn_clear_filter.hide()
        chrome_layout.addWidget(self.btn_clear_filter)

        self.btn_update = QPushButton("Обновить")
        self.btn_update.setToolTip(
            "Обновить приложение до последней версии ветки main на GitHub."
        )
        self.btn_update.clicked.connect(lambda: self._start_update_check(manual=True))
        chrome_layout.addWidget(self.btn_update)

        self.btn_sync = QPushButton("Синхронизация")
        self.btn_sync.setToolTip(
            "Войти в аккаунт и синхронизировать задачи с Supabase. Без входа локальные правки не отправляются."
        )
        self.btn_sync.clicked.connect(self.sync_with_account)
        chrome_layout.addWidget(self.btn_sync)

        self.btn_logout = QPushButton("Выйти из аккаунта")
        self.btn_logout.setToolTip("Забыть вход и закрыть приложение. Следующий запуск снова спросит почту и пароль.")
        self.btn_logout.clicked.connect(self.logout_and_quit)
        chrome_layout.addWidget(self.btn_logout)

        layout.addWidget(self.chrome)

        self.stack = QStackedWidget()
        self.boards: list[BoardCanvas] = []
        # Логи → Бэклог → Списки → Задачи дня → triage…
        self.logs_board = LogsCanvas(self)
        self.logs_board.swipe_callback = self._on_swipe
        self.stack.addWidget(self.logs_board)
        self.backlog_board = BoardCanvas(store, "backlog", self)
        self.backlog_board.swipe_callback = self._on_swipe
        self.stack.addWidget(self.backlog_board)
        self.lists_board = ListsCanvas(self.lists_store, self, self.executors_store)
        self.lists_board.swipe_callback = self._on_swipe
        self.stack.addWidget(self.lists_board)
        self.catalog_board = CatalogCanvas(self)
        self.catalog_board.swipe_callback = self._on_swipe
        self.stack.addWidget(self.catalog_board)
        self.day_board = DayTasksCanvas(self)
        self.day_board.swipe_callback = self._on_swipe
        self.stack.addWidget(self.day_board)
        self.morning_board = MorningReviewCanvas(self)
        self.morning_board.swipe_callback = self._on_swipe
        self.stack.addWidget(self.morning_board)
        self.focus_board = FocusCanvas(self)
        self.focus_board.swipe_callback = self._on_swipe
        self.stack.addWidget(self.focus_board)
        self.screen_titles: list[tuple[str, str]] = [
            ("logs", "Логи"),
            ("backlog", "Бэклог"),
            ("lists", "Списки"),
            ("catalog", "Проекты и Preset"),
            ("day_tasks", "Задачи дня"),
            ("morning_review", "Утренний разбор"),
            ("focus", "Фокус"),
        ]
        for screen_id, title, _fn in SCREENS:
            board = BoardCanvas(store, screen_id, self)
            board.swipe_callback = self._on_swipe
            self.boards.append(board)
            self.stack.addWidget(board)
            self.screen_titles.append((screen_id, title))
        layout.addWidget(self.stack, 1)

        self.controls = QWidget(self)
        controls_layout = QVBoxLayout(self.controls)
        controls_layout.setContentsMargins(0, 0, 0, 0)
        controls_layout.setSpacing(8)
        self.btn_new_global = CircleButton("+")
        self.btn_new_global.setToolTip("Новая задача")
        self.btn_new_global.clicked.connect(self.new_task)
        controls_layout.addWidget(self.btn_new_global)
        self.btn_new_preset = CircleButton("", glyph="fork")
        self.btn_new_preset.setToolTip("Новый Preset проекта или новый проект")
        self.btn_new_preset.clicked.connect(self._open_preset_menu)
        controls_layout.addWidget(self.btn_new_preset)
        self.btn_theme = CircleButton("◐")
        self.btn_theme.setToolTip("Тема: светлая или тёмная")
        self.btn_theme.clicked.connect(self.toggle_theme)
        controls_layout.addWidget(self.btn_theme)
        self.btn_fullscreen = CircleButton("⛶")
        self.btn_fullscreen.setToolTip("Полный экран")
        self.btn_fullscreen.clicked.connect(self.toggle_fullscreen)
        controls_layout.addWidget(self.btn_fullscreen)
        self.btn_restart = CircleButton("↻")
        self.btn_restart.setToolTip(
            "Перезапустить приложение в полном экране и всех ботов (подтянуть обновления)"
        )
        self.btn_restart.clicked.connect(self.restart_app_fullscreen)
        controls_layout.addWidget(self.btn_restart)
        self.btn_undo = CircleButton("↶")
        self.btn_undo.setToolTip("Отменить последнее действие (массовое — к состоянию 5 с назад)")
        self.btn_undo.clicked.connect(self.history_undo)
        controls_layout.addWidget(self.btn_undo)
        self.btn_redo = CircleButton("↷")
        self.btn_redo.setToolTip("Повторить отменённое действие")
        self.btn_redo.clicked.connect(self.history_redo)
        controls_layout.addWidget(self.btn_redo)
        self.btn_done_dup = TagCircle(
            DONE_TAG, "✅", self.controls, draggable=True, reorderable=False
        )
        self.btn_done_dup.setToolTip("Выполнена")
        self.btn_done_dup.clicked.connect(self._on_action_tool_clicked)
        controls_layout.addWidget(self.btn_done_dup)

        self.btn_done_keep = TagCircle(
            DONE_KEEP_ACTION, "✅↻", self.controls, draggable=True, reorderable=False
        )
        self.btn_done_keep.setToolTip(
            "Отметить выполненным, но оставить: в отчёт за сегодня, задача во входящие на завтра"
        )
        self.btn_done_keep.clicked.connect(self._on_action_tool_clicked)
        controls_layout.addWidget(self.btn_done_keep)

        self.btn_done_check = TagCircle(
            DONE_CHECK_ACTION, "✅👁", self.controls, draggable=True, reorderable=False
        )
        self.btn_done_check.setToolTip("Сделано и проверить: выполнена + копия «Проверить …» на завтра")
        self.btn_done_check.clicked.connect(self._on_action_tool_clicked)
        controls_layout.addWidget(self.btn_done_check)

        self.btn_cancel_dup = TagCircle(
            CANCEL_TAG, "🗑", self.controls, draggable=True, reorderable=False
        )
        self.btn_cancel_dup.setToolTip("Отменена")
        self.btn_cancel_dup.clicked.connect(self._on_action_tool_clicked)
        controls_layout.addWidget(self.btn_cancel_dup)

        self.btn_today = TagCircle(
            TODAY_ACTION, "Сег", self.controls, draggable=True, reorderable=False
        )
        self.btn_today.setToolTip("Сегодня: спрятать с экрана «Задачи дня» на 4 часа")
        self.btn_today.clicked.connect(self._on_action_tool_clicked)
        controls_layout.addWidget(self.btn_today)

        self.btn_tomorrow = TagCircle(
            TOMORROW_ACTION, "З", self.controls, draggable=True, reorderable=False
        )
        self.btn_tomorrow.setToolTip("Завтра: кисть; по разделу — все задачи раздела")
        self.btn_tomorrow.clicked.connect(self._on_action_tool_clicked)
        controls_layout.addWidget(self.btn_tomorrow)

        self.btn_week = TagCircle(
            WEEK_ACTION, "Нед", self.controls, draggable=True, reorderable=False
        )
        self.btn_week.setToolTip("Неделя: кисть; по разделу — все задачи раздела")
        self.btn_week.clicked.connect(self._on_action_tool_clicked)
        controls_layout.addWidget(self.btn_week)

        self.btn_month = TagCircle(
            MONTH_ACTION, "Мес", self.controls, draggable=True, reorderable=False
        )
        self.btn_month.setToolTip("Месяц: кисть; по разделу — все задачи раздела")
        self.btn_month.clicked.connect(self._on_action_tool_clicked)
        controls_layout.addWidget(self.btn_month)

        backlog_symbol = BY_KEY[BACKLOG_TAG].symbol
        self.btn_backlog = TagCircle(
            BACKLOG_TAG, backlog_symbol, self.controls, draggable=True, reorderable=False
        )
        self.btn_backlog.setToolTip("Бэклог: кисть; по разделу — все задачи раздела")
        self.btn_backlog.clicked.connect(self._on_action_tool_clicked)
        controls_layout.addWidget(self.btn_backlog)

        inbox_symbol = BY_KEY[INBOX_TAG].symbol
        self.btn_inbox = TagCircle(
            INBOX_TAG, inbox_symbol, self.controls, draggable=True, reorderable=False
        )
        self.btn_inbox.setToolTip("Во входящие: кисть; по разделу — все задачи раздела")
        self.btn_inbox.clicked.connect(self._on_action_tool_clicked)
        controls_layout.addWidget(self.btn_inbox)

        answers_symbol = BY_KEY[ANSWERS_TAG].symbol
        self.btn_answers = TagCircle(
            ANSWERS_TAG, answers_symbol, self.controls, draggable=True, reorderable=False
        )
        self.btn_answers.setToolTip("Переписка: старт через неделю")
        self.btn_answers.clicked.connect(self._on_action_tool_clicked)
        controls_layout.addWidget(self.btn_answers)

        self.btn_label = CircleButton("Aa")
        self.btn_label.setToolTip("Создать надпись: следующий клик на экране")
        self.btn_label.clicked.connect(self._toggle_place_label)
        controls_layout.addWidget(self.btn_label)

        self.btn_rect = CircleButton("▢")
        self.btn_rect.setToolTip("Очертить область: протяните прямоугольник")
        self.btn_rect.clicked.connect(self._toggle_draw_rect)
        controls_layout.addWidget(self.btn_rect)

        self._action_circles = (
            self.btn_done_dup,
            self.btn_done_keep,
            self.btn_done_check,
            self.btn_cancel_dup,
            self.btn_today,
            self.btn_tomorrow,
            self.btn_week,
            self.btn_month,
            self.btn_backlog,
            self.btn_inbox,
            self.btn_answers,
        )
        self.controls.show()

        self.btn_left = CircleButton("◀")
        self.btn_left.setToolTip("Предыдущий экран")
        self.btn_left.clicked.connect(lambda: self._on_swipe(1))
        self.btn_left.setParent(self)
        self.btn_left.show()
        self.btn_right = CircleButton("▶")
        self.btn_right.setToolTip("Следующий экран")
        self.btn_right.clicked.connect(lambda: self._on_swipe(-1))
        self.btn_right.setParent(self)
        self.btn_right.show()

        self.btn_demo = QPushButton("ДЕМО", self)
        self.btn_demo.setToolTip("Демо-режим со смешными задачами")
        self.btn_demo.setFixedSize(72, 36)
        self.btn_demo.clicked.connect(self.toggle_demo)
        self.btn_demo.show()

        self.stack.currentChanged.connect(self._on_screen_changed)
        # Главный экран — Задачи дня
        if not self.demo_mode:
            refresh_inbox_tags(self.store.tasks)
            self._roll_periodic_copies()
            self.store.save()
        day_index = self._screen_index("day_tasks")
        self.stack.setCurrentIndex(day_index)
        self._update_screen_label(day_index)
        self.reload_boards()
        self._place_floating_controls()

        self._supabase_busy = False
        self._reauth_open = False
        self._reauth_dismissed = False
        self._io_running = False
        self._io_again = False
        self._io_again_save = False
        self._io_again_sync = False
        self._quit_flush = False
        self._own_xlsx_saves = 0
        self._xlsx_flag_lock = threading.Lock()
        self._io_thread = QThread(self)
        self._book_worker = _BookWorker(self.store)
        self._book_worker.moveToThread(self._io_thread)
        self._book_worker.kick.connect(
            self._book_worker.run_job,
            Qt.ConnectionType.QueuedConnection,
        )
        self._book_worker.done.connect(self._on_book_io_done)
        self._io_thread.start()
        self._supabase_timer = QTimer(self)
        self._supabase_timer.setInterval(45 * 1000)
        self._supabase_timer.timeout.connect(self._supabase_sync)
        self._supabase_timer.start()
        QTimer.singleShot(2000, self._supabase_sync)
        self.lists_store.on_change = self._note_lists_change
        self._periodic_timer = QTimer(self)
        self._periodic_timer.setInterval(60 * 1000)
        self._periodic_timer.timeout.connect(self._on_periodic_timer)
        self._periodic_timer.start()
        QTimer.singleShot(8000, self._github_backup_tick)
        self._install_xlsx_live_reload()
        self._apply_theme_chrome()
        self._update_thread: QThread | None = None
        self._update_manual = False
        QTimer.singleShot(800, lambda: self._start_update_check(manual=False))

    def _executor_names(self) -> list[str]:
        if self.demo_mode:
            return list(DEMO_EXECUTORS)
        if not self.executors_store.names:
            self.executors_store.load()
        return list(self.executors_store.names)

    def _note_task_change(
        self,
        task,
        *,
        before: dict | None = None,
        action: str = "upsert",
    ) -> None:
        sync = getattr(self, "notion_sync", None)
        if sync is None:
            return
        sync.notify_local_change(task, action=action, before=before)

    def _note_lists_change(self) -> None:
        sync = getattr(self, "notion_sync", None)
        if sync is None:
            return
        sync.notify_lists_change()

    def _on_notion_applied(self) -> None:
        self.reload_boards()

    def _on_notion_conflicts(self, conflicts: list) -> None:
        if not conflicts:
            return
        for item in conflicts[:12]:
            tid = item.get("task_id") or ""
            title = item.get("title") or tid
            fields = ", ".join(item.get("fields") or [])
            msg = (
                f"Расхождение по задаче «{title}» (#{tid}).\n"
                f"Поля: {fields}\n\n"
                f"Локально: {item.get('local')}\n"
                f"Notion: {item.get('remote')}\n\n"
                "Да = взять локальное, Нет = взять Notion, Отмена = пропустить."
            )
            box = QMessageBox(self)
            box.setWindowTitle("Сверка с Notion")
            box.setText(msg)
            box.setStandardButtons(
                QMessageBox.StandardButton.Yes
                | QMessageBox.StandardButton.No
                | QMessageBox.StandardButton.Cancel
            )
            box.button(QMessageBox.StandardButton.Yes).setText("Локальное")
            box.button(QMessageBox.StandardButton.No).setText("Notion")
            box.button(QMessageBox.StandardButton.Cancel).setText("Пропустить")
            reply = box.exec()
            if reply == QMessageBox.StandardButton.Yes:
                self.notion_sync.resolve_conflict(tid, prefer="local")
            elif reply == QMessageBox.StandardButton.No:
                self.notion_sync.resolve_conflict(tid, prefer="remote")
        self.reload_boards()

    def _read_xlsx_mtime(self) -> float:
        try:
            return self.store.path.stat().st_mtime
        except OSError:
            return 0.0

    def _install_xlsx_live_reload(self) -> None:
        """Подхватить запись бота в xlsx без перезапуска окна."""
        self._xlsx_mtime = self._read_xlsx_mtime()
        orig_save = self.store.save

        def save_tracked(*args, **kwargs) -> None:
            self._begin_own_save()
            try:
                orig_save(*args, **kwargs)
            finally:
                self._end_own_save()

        self.store.save = save_tracked  # type: ignore[method-assign]
        self._xlsx_poll = QTimer(self)
        self._xlsx_poll.setInterval(1500)
        self._xlsx_poll.timeout.connect(self._poll_xlsx_mtime)
        self._xlsx_poll.start()

    def _begin_own_save(self) -> None:
        with self._xlsx_flag_lock:
            self._own_xlsx_saves += 1

    def _end_own_save(self) -> None:
        mtime = self._read_xlsx_mtime()
        with self._xlsx_flag_lock:
            self._xlsx_mtime = mtime
            self._own_xlsx_saves = max(0, self._own_xlsx_saves - 1)

    def _poll_xlsx_mtime(self) -> None:
        if self.demo_mode:
            return
        self._take_grok_inbox()
        with self._xlsx_flag_lock:
            if self._own_xlsx_saves:
                return
            seen = self._xlsx_mtime
        mtime = self._read_xlsx_mtime()
        if mtime <= seen:
            return
        self._xlsx_mtime = mtime
        self.store.load()
        self.lists_store.load()
        self.executors_store.load()
        self._xlsx_mtime = self._read_xlsx_mtime()
        self._roll_periodic_copies()
        self.reload_boards()

    def reload(self) -> None:
        self.store.load()
        self.reload_boards()

    def request_save(self) -> None:
        """Записать xlsx после текущего кадра, слить быстрые клики в одну запись."""
        if self.demo_mode:
            return
        self._save_pending = True
        self._save_timer.start()

    def _flush_save(self) -> None:
        if self.demo_mode or not self._save_pending:
            return
        if self._io_running:
            self._io_again = True
            self._io_again_save = True
            self._io_again_sync = self._sync_enabled
            return
        self._save_pending = False
        self._start_book_io(save=True, sync=self._sync_enabled)

    def flush_save(self) -> None:
        """Дождаться фоновой записи и дописать то, что кликнули после неё."""
        self._save_timer.stop()
        if self.demo_mode:
            return
        self._quit_flush = True
        try:
            self._wait_book_io()
            if self._save_pending or self._io_again_save:
                self.store.save()
                self._save_pending = False
                self._io_again = False
                self._io_again_save = False
        finally:
            self._quit_flush = False

    def _wait_book_io(self) -> None:
        if not self._io_running:
            return
        loop = QEventLoop()

        def _stop(_result: object = None) -> None:
            if loop.isRunning():
                loop.quit()

        self._book_worker.done.connect(_stop)
        QTimer.singleShot(30000, _stop)
        loop.exec()
        try:
            self._book_worker.done.disconnect(_stop)
        except TypeError:
            pass

    def _start_book_io(self, *, save: bool, sync: bool) -> None:
        if self.demo_mode:
            return
        if self._io_running:
            self._io_again = True
            self._io_again_save = self._io_again_save or save
            self._io_again_sync = self._io_again_sync or sync
            return
        if not save and not sync:
            return
        self._io_running = True
        self._book_worker.kick.emit(save, sync)

    def _on_book_io_done(self, result: object) -> None:
        self._io_running = False
        if not isinstance(result, dict):
            result = {}
        if result.get("error"):
            log.warning("фоновая запись: %s", result.get("error"))
            self._save_pending = True
            self._io_again = False
            self._io_again_save = False
            self._io_again_sync = False
            if not self._quit_flush:
                self._save_timer.start()
            return
        if self._quit_flush:
            if self._io_again_save or result.get("error"):
                self._save_pending = True
            return
        if result.get("reauth") and not self._reauth_dismissed:
            self._prompt_reauth()
        else:
            ids = result.get("conflict_ids") or []
            tasks = [
                task
                for task in self.store.tasks
                if task.id in ids and task.conflict
            ]
            if tasks:
                self._ask_supabase_conflicts(tasks)
            if result.get("changed") or tasks:
                self.reload_boards()
        if self._io_running:
            return
        if self._io_again or self._save_pending:
            save = self._io_again_save or self._save_pending
            sync = self._io_again_sync or (self._save_pending and self._sync_enabled)
            self._io_again = False
            self._io_again_save = False
            self._io_again_sync = False
            self._save_pending = False
            self._start_book_io(save=save, sync=sync)

    def _schedule_supabase_sync(self) -> None:
        if self.demo_mode or not self._sync_enabled:
            return
        QTimer.singleShot(400, self._supabase_sync)

    def sync_with_account(self) -> None:
        """Вход, если сессии нет, и сразу синхронизация. Отмена оставляет локальный режим."""
        from .login_dialog import LoginDialog
        from .supa import has_live_session

        if not has_live_session():
            dialog = LoginDialog(
                self,
                notice=(
                    "Войдите в аккаунт. После входа локальные задачи отправятся в Supabase, "
                    "а облачные подтянутся сюда."
                ),
                allow_local=False,
            )
            if dialog.exec() != dialog.DialogCode.Accepted or dialog.local_only:
                return
        self._sync_enabled = True
        self._reauth_dismissed = False
        self._supabase_sync()

    def _supabase_sync(self) -> None:
        if self.demo_mode or not self._sync_enabled:
            return
        self._start_book_io(save=False, sync=True)

    def _prompt_reauth(self) -> None:
        """Пароль поверх открытого окна. Отмена оставляет локальную работу."""
        if self._reauth_open:
            return
        from .login_dialog import LoginDialog
        from .supa import remembered_email

        self._reauth_open = True
        try:
            dialog = LoginDialog(
                self,
                notice=(
                    "Сессия на сервере закончилась. Введите пароль, чтобы снова "
                    "синхронизировать задачи. Локальная работа уже открыта."
                ),
                email=remembered_email(),
                allow_local=False,
            )
            if dialog.exec() != dialog.DialogCode.Accepted:
                self._reauth_dismissed = True
                return
            self._run_supabase_sync()
        finally:
            self._reauth_open = False

    def _run_supabase_sync(self) -> None:
        self._start_book_io(save=False, sync=True)

    def _ask_supabase_conflicts(self, conflicts: list) -> None:
        from .supabase_sync import keep_local, take_remote

        for task in conflicts:
            if not task.conflict:
                continue
            box = QMessageBox(self)
            box.setWindowTitle("Синхронизация")
            box.setText(
                f"Задачу «{task.title}» изменил другой человек.\n"
                "Оставить его версию или мою?"
            )
            box.setStandardButtons(
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
            )
            box.button(QMessageBox.StandardButton.Yes).setText("Мою")
            box.button(QMessageBox.StandardButton.No).setText("Его версию")
            reply = box.exec()
            if reply == QMessageBox.StandardButton.Yes:
                keep_local(self.store, task)
            elif reply == QMessageBox.StandardButton.No:
                take_remote(self.store, task)

    def _roll_periodic_copies(self) -> bool:
        if self.demo_mode:
            return False
        created, changed = spawn_periodic_copies(self.store)
        if not changed:
            return False
        for task in created:
            append_log(
                "created",
                task,
                source="app",
                detail="периодичность",
                before_state=None,
            )
            self._note_task_change(task, action="upsert")
        return True

    def _on_periodic_timer(self) -> None:
        if self.demo_mode:
            return
        today = date.today()
        date_changed = today != self._periodic_day
        self._periodic_day = today
        inbox_changed = refresh_inbox_tags(self.store.tasks, today)
        rolled = self._roll_periodic_copies()
        if inbox_changed or rolled:
            self.request_save()
        if date_changed or inbox_changed or rolled:
            self.reload_boards()
        self._github_backup_tick()

    def _github_backup_tick(self) -> None:
        if self.demo_mode:
            return
        from .github_backup import maybe_start

        maybe_start()

    def _take_grok_inbox(self) -> None:
        from .grok_inbox import import_pending

        try:
            created = import_pending(self.store, executor_names=self._executor_names())
        except Exception:
            log.warning("приём задач от Grok не удался", exc_info=True)
            return
        if not created:
            return
        for task in created:
            append_log("created", task, source="grok", detail="очередь Grok")
            self._note_task_change(task, action="upsert")
        self.reload_boards()

    def reload_boards(self) -> None:
        self._rebuild_visible_board()
        self._sync_day_controls_visibility()
        self._sync_history_buttons()

    def _screen_index(self, screen_id: str) -> int:
        for i, (sid, _title) in enumerate(self.screen_titles):
            if sid == screen_id:
                return i
        return -1

    def _current_screen_id(self) -> str:
        idx = self.stack.currentIndex()
        if 0 <= idx < len(self.screen_titles):
            return self.screen_titles[idx][0]
        return ""

    def _board_for_screen(self, screen_id: str):
        if screen_id == "logs":
            return self.logs_board
        if screen_id == "backlog":
            return self.backlog_board
        if screen_id == "lists":
            return self.lists_board
        if screen_id == "day_tasks":
            return self.day_board
        if screen_id == "morning_review":
            return self.morning_board
        if screen_id == "focus":
            return self.focus_board
        if screen_id == "catalog":
            return self.catalog_board
        for board in self.boards:
            if board.screen_id == screen_id:
                return board
        return None

    def _rebuild_visible_board(self) -> None:
        board = self._board_for_screen(self._current_screen_id())
        if board is not None:
            board.rebuild()

    def _update_screen_label(self, index: int) -> None:
        n = len(self.screen_titles)
        if 0 <= index < n:
            self.screen_label.setText(
                f"  {self.screen_titles[index][1]}  ({index + 1}/{n})  "
            )

    def _on_screen_changed(self, index: int) -> None:
        self._update_screen_label(index)
        self._sync_day_controls_visibility()
        self._sync_new_button()
        self._rebuild_visible_board()

    def _is_day_screen(self) -> bool:
        return self._current_screen_id() == "day_tasks"

    def _is_morning_screen(self) -> bool:
        return self._current_screen_id() == "morning_review"

    def _set_all_tag_highlights(self, key: str | None) -> None:
        for board in self.boards:
            board.tag_bar.set_highlight(key)
        self.day_board.set_tag_highlight(key)
        self.morning_board.set_tag_highlight(key)
        self.focus_board.set_tag_highlight(key)

    def _rebuild_all_tag_bars(self) -> None:
        active = self.filter_tag
        for board in self.boards:
            board.tag_bar.rebuild_circles()
            board.tag_bar.set_active_filter(active)
        self.day_board.tag_bar.rebuild_circles()
        self.day_board.tag_bar.set_active_filter(active)
        self.morning_board.tag_bar.rebuild_circles()
        self.morning_board.tag_bar.set_active_filter(active)
        self.focus_board.tag_bar.rebuild_circles()
        self.focus_board.tag_bar.set_active_filter(active)

    def _is_lists_screen(self) -> bool:
        return self._current_screen_id() == "lists"

    def _sync_new_button(self) -> None:
        if self._is_lists_screen():
            self.btn_new_global.setToolTip("Новый список")
        else:
            self.btn_new_global.setToolTip("Новая задача")

    def _sync_day_controls_visibility(self) -> None:
        on_day = self._is_day_screen()
        self.btn_answers.setVisible(not on_day)
        self.btn_label.setVisible(not on_day)
        self.btn_rect.setVisible(not on_day)
        if on_day:
            self.place_label_mode = False
            self.draw_rect_mode = False
            self.btn_label.set_active(False)
            self.btn_rect.set_active(False)
        if not on_day and self._controls_on_left:
            self._controls_on_left = False
            self._place_floating_controls()

    def on_day_inbox_changed(self, has_inbox: bool, has_control: bool = False) -> None:
        want_left = has_inbox and self._is_day_screen()
        side_changed = want_left != self._controls_on_left
        prev = getattr(self, "_day_has_inbox", None)
        inbox_changed = prev is not None and prev != has_inbox
        prev_control = getattr(self, "_day_has_control", None)
        control_changed = prev_control is not None and prev_control != has_control
        self._day_has_inbox = has_inbox
        self._day_has_control = has_control
        if not self._is_day_screen():
            return
        if side_changed or inbox_changed or control_changed:
            self._controls_on_left = want_left
            self._place_floating_controls()
            self.day_board._apply_side_margins(want_left)

    def _on_swipe(self, direction: int) -> None:
        idx = self.stack.currentIndex()
        n = len(self.screen_titles)
        nxt = (idx + (1 if direction < 0 else -1)) % n
        self.stack.setCurrentIndex(nxt)

    def _show_filter_ui(self, text: str) -> None:
        self.filter_label.setText(text)
        self.btn_clear_filter.show()

    def on_tag_order_changed(self) -> None:
        self._rebuild_all_tag_bars()

    def on_tag_filter(self, tag_key: str) -> None:
        key = canonicalize_tag_key(tag_key)
        if not key:
            return
        if self.filter_tag == key and self.filter_project is None:
            self.clear_filters()
            return
        self.filter_tag = key
        self.filter_project = None
        self._show_filter_ui(f"Фильтр: {key}")
        self.reload_boards()

    def clear_paint_mode(self) -> None:
        self.paint_mode = None
        self.set_action_highlight(None)
        self._set_all_tag_highlights(None)
        self.day_board.set_priority_highlight(None)
        self.day_board.set_executor_highlight(None)
        QApplication.restoreOverrideCursor()
        self.unsetCursor()

    def on_section_tag_circle(self, tag_key: str) -> None:
        """Кружок тега в заголовке раздела Дня: кисть красит раздел, иначе берёт тег."""
        look = canonicalize_tag_key(tag_key) if tag_key not in SPECIAL_ACTION_KEYS else tag_key
        ids = self.day_board.section_task_ids("tag", look or tag_key)
        if self._apply_current_brush_to_ids(ids):
            return
        self.on_tag_pick(tag_key)

    def on_tag_pick(self, tag_key: str) -> None:
        """Клик по кружку тега внизу/сбоку: взять кисть, не красить раздел."""
        key = canonicalize_tag_key(tag_key) if tag_key not in SPECIAL_ACTION_KEYS else tag_key
        if not key and tag_key not in SPECIAL_ACTION_KEYS:
            # для обычных тегов
            key = tag_key
        if self.paint_mode == ("tag", key):
            self.clear_paint_mode()
            return
        self.paint_mode = ("tag", key)
        self.set_action_highlight(None)
        self.day_board.set_priority_highlight(None)
        self.day_board.set_executor_highlight(None)
        self._set_all_tag_highlights(key)
        QApplication.restoreOverrideCursor()
        QApplication.setOverrideCursor(Qt.CursorShape.PointingHandCursor)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def on_priority_pick(self, section: str) -> None:
        """Клик по заголовку Горит/Нужно/Можно: кисть как drop в раздел."""
        ids = self.day_board.section_task_ids("priority", section)
        if self._apply_current_brush_to_ids(ids):
            return
        if self.paint_mode == ("priority", section):
            self.clear_paint_mode()
            return
        self.paint_mode = ("priority", section)
        self.set_action_highlight(None)
        self._set_all_tag_highlights(None)
        self.day_board.set_executor_highlight(None)
        self.day_board.set_priority_highlight(section)
        QApplication.restoreOverrideCursor()
        QApplication.setOverrideCursor(Qt.CursorShape.PointingHandCursor)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def _on_action_tool_clicked(self, action_key: str) -> None:
        """Боковой кружок: взять кисть, не красить раздел."""
        if self.paint_mode == ("action", action_key):
            self.clear_paint_mode()
            return
        self.paint_mode = ("action", action_key)
        self.set_action_highlight(action_key)
        self._set_all_tag_highlights(None)
        self.day_board.set_priority_highlight(None)
        self.day_board.set_executor_highlight(None)
        QApplication.restoreOverrideCursor()
        QApplication.setOverrideCursor(Qt.CursorShape.PointingHandCursor)

    def on_executor_pick(self, name: str) -> None:
        """Клик по разделу исполнителя: кисть «этот исполнитель»."""
        who = (name or "").strip()
        if not who:
            return
        ids = self.day_board.section_task_ids("executor", who)
        if self.paint_mode and self.paint_mode[0] != "executor":
            if self._apply_current_brush_to_ids(ids):
                return
        if self.paint_mode == ("executor", who):
            self.clear_paint_mode()
            return
        self.paint_mode = ("executor", who)
        self.set_action_highlight(None)
        self._set_all_tag_highlights(None)
        self.day_board.set_priority_highlight(None)
        self.day_board.set_executor_highlight(who)
        QApplication.restoreOverrideCursor()
        QApplication.setOverrideCursor(Qt.CursorShape.PointingHandCursor)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def section_brush_key(self) -> str | None:
        """Ключ кисти кнопки/тега для покраски раздела (не исполнитель)."""
        pm = self.paint_mode
        if not pm:
            return None
        if pm[0] in {"action", "tag"}:
            return pm[1]
        return None

    def _apply_current_brush_to_ids(self, ids: list[str]) -> bool:
        """Покрасить список задач текущей кистью. False, если кисти нет."""
        pm = self.paint_mode
        if not pm or not ids:
            return False
        kind, key = pm
        if kind == "executor":
            self.apply_executor_to_tasks(ids, key, mass=True)
            return True
        if kind == "priority":
            from .day_tasks import apply_priority_section

            batch = str(uuid.uuid4())
            changed = False
            for tid in ids:
                task = (
                    next((t for t in self.demo_tasks if t.id == tid), None)
                    if self.demo_mode
                    else self.store.get(tid)
                )
                if not task:
                    continue
                before_state = snapshot_dict(task)
                before_text = format_task_snapshot(task)
                apply_priority_section(task, key)
                if snapshot_dict(task) == before_state:
                    continue
                changed = True
                if not self.demo_mode:
                    self._log_action_result(task, key, before_text, before_state, batch=batch)
                    self._note_task_change(task, before=before_state)
            if changed and not self.demo_mode:
                self.request_save()
            if changed:
                self._last_paint_key = None
                self.reload_boards()
                self._sync_history_buttons()
            return True
        if kind in {"action", "tag"}:
            self.apply_brush_to_tasks(ids, key, mass=True)
            return True
        return False

    def apply_brush_to_tasks(
        self, task_ids: list[str], action_key: str, *, mass: bool = False
    ) -> None:
        ids = [tid for tid in task_ids if tid]
        if not ids:
            return
        batch = str(uuid.uuid4()) if mass else None
        changed = False
        for tid in ids:
            if self.demo_mode:
                task = next((t for t in self.demo_tasks if t.id == tid), None)
            else:
                task = self.store.get(tid)
            if not task:
                continue
            before_state = snapshot_dict(task)
            before_text = format_task_snapshot(task)
            self._apply_action(task, action_key)
            if action_key != TODAY_ACTION and snapshot_dict(task) == before_state:
                continue
            changed = True
            if not self.demo_mode:
                self._log_action_result(
                    task, action_key, before_text, before_state, batch=batch
                )
                self._note_task_change(task, before=before_state)
        if changed and not self.demo_mode:
            self.request_save()
        if changed:
            self._last_paint_key = None
            self.reload_boards()
            self._sync_history_buttons()

    def apply_executor_to_tasks(
        self, task_ids: list[str], executor: str, *, mass: bool = False
    ) -> bool:
        from .day_tasks import apply_executor_assignment

        name = (executor or "").strip()
        if not name:
            return False
        ids = [tid for tid in task_ids if tid]
        if not ids:
            return False
        batch = str(uuid.uuid4()) if mass else None
        changed = False
        for tid in ids:
            if self.demo_mode:
                task = next((t for t in self.demo_tasks if t.id == tid), None)
            else:
                task = self.store.get(tid)
            if not task:
                continue
            before_state = snapshot_dict(task)
            before_text = format_task_snapshot(task)
            book = None if self.demo_mode else self.store
            if not apply_executor_assignment(task, name, store=book):
                continue
            from .project_roles import settle_assignment

            settle_assignment(self.store, task)
            changed = True
            if not self.demo_mode:
                append_log(
                    "changed",
                    task,
                    before=before_text,
                    detail=f"исполнитель {name}",
                    source="app",
                    before_state=before_state,
                    batch=batch,
                )
                self._note_task_change(task, before=before_state)
        if changed and not self.demo_mode:
            self.request_save()
        if changed:
            self._last_paint_key = None
            self.reload_boards()
            self._sync_history_buttons()
        return changed

    def on_day_section_click(self, kind: str, name: str) -> None:
        ids = self.day_board.section_task_ids(kind, name)
        if self.paint_mode and not (kind == "executor" and self.paint_mode[0] == "executor"):
            if self._apply_current_brush_to_ids(ids):
                return
        if kind == "executor":
            self.on_executor_pick(name)
            return

    def _snapshot_task(self, task: Task) -> dict:
        return snapshot_dict(task)

    def _restore_task(self, task: Task, snap: dict) -> None:
        apply_state_to_task(task, snap)
        task.deleted = 1 if snap.get("deleted") else 0
        task.conflict = 0

    def _sync_history_buttons(self) -> None:
        if self.demo_mode:
            self.btn_undo.setEnabled(False)
            self.btn_redo.setEnabled(False)
            return
        self.btn_undo.setEnabled(find_undo_target() is not None)
        self.btn_redo.setEnabled(find_redo_target() is not None)

    def history_undo(self) -> None:
        if self.demo_mode:
            return
        targets = find_undo_targets()
        if not targets:
            self._sync_history_buttons()
            return
        for target in targets:
            self._undo_one(target)
        self.request_save()
        self.reload_boards()
        self._sync_history_buttons()

    def _undo_one(self, target) -> None:
        tid = (target.task_id or "").strip()
        current = self.store.get(tid) if tid else None
        current_snap = snapshot_dict(current) if current else None

        if target.action == "created":
            if tid:
                self.store.remove_task(tid, persist=False)
            append_log(
                "changed",
                task_id=tid,
                before=format_task_snapshot(current) if current else target.after,
                after="(удалено)",
                detail="undo",
                source="app",
                before_state=current_snap or target.after_state,
                after_state=None,
                undoes_ts=target.ts_key,
            )
            return
        if not target.before_state:
            return
        if current is None:
            restored = task_from_state(target.before_state)
            if restored.id:
                self.store.insert_task(restored, persist=False)
                current = restored
        else:
            self._restore_task(current, target.before_state)
        append_log(
            "changed",
            current,
            before=format_task_snapshot(task_from_state(target.after_state))
            if target.after_state
            else (target.after or ""),
            detail="undo",
            source="app",
            before_state=target.after_state or current_snap,
            after_state=target.before_state,
            undoes_ts=target.ts_key,
        )

    def history_redo(self) -> None:
        if self.demo_mode:
            return
        targets = find_redo_targets()
        if not targets:
            self._sync_history_buttons()
            return
        for undo_entry in targets:
            self._redo_one(undo_entry)
        self.request_save()
        self.reload_boards()
        self._sync_history_buttons()

    def _redo_one(self, undo_entry) -> None:
        tid = (undo_entry.task_id or "").strip()
        # undo_entry.before_state = состояние после исходного действия
        # undo_entry.after_state = состояние до исходного (куда откатили)
        forward = undo_entry.before_state
        current = self.store.get(tid) if tid else None

        if forward is None and tid and current is not None:
            before_snap = snapshot_dict(current)
            self.store.remove_task(tid, persist=False)
            append_log(
                "changed",
                task_id=tid,
                before=format_task_snapshot(current),
                after="(удалено)",
                detail="redo",
                source="app",
                before_state=before_snap,
                after_state=None,
                undoes_ts=undo_entry.undoes_ts,
            )
            return
        if forward is None:
            return
        restored = task_from_state(forward)
        if not restored.id and tid:
            restored.id = tid
        if self.store.get(restored.id) is None:
            self.store.insert_task(restored, persist=False)
            current = restored
        else:
            current = self.store.get(restored.id)
            assert current is not None
            self._restore_task(current, forward)
        append_log(
            "changed",
            current,
            before=format_task_snapshot(task_from_state(undo_entry.after_state))
            if undo_entry.after_state
            else (undo_entry.after or ""),
            detail="redo",
            source="app",
            before_state=undo_entry.after_state,
            after_state=forward,
            undoes_ts=undo_entry.undoes_ts,
        )

    def _undo_last_paint(self) -> None:
        self.history_undo()

    def _apply_paint_to_task(self, task_id: str) -> None:
        if not self.paint_mode:
            return
        kind, key = self.paint_mode
        # Повторный клик по той же задаче той же кистью — отмена
        if (
            self._last_paint_key
            and self._last_paint_key[0] == task_id
            and self._last_paint_key[1] == key
            and not self.demo_mode
        ):
            self.history_undo()
            self._last_paint_key = None
            return
        if self.demo_mode:
            task = next((t for t in self.demo_tasks if t.id == task_id), None)
        else:
            task = self.store.get(task_id)
        if not task:
            return
        before_state = self._snapshot_task(task)
        before_text = format_task_snapshot(task)
        if kind == "tag":
            from .tags import CANCEL_TAG, CONTROL_TAG, DONE_TAG, apply_control_tag

            log_action = "changed"
            log_detail = f"toggle {key}"
            if key == CONTROL_TAG:
                if task.has_tag(CONTROL_TAG):
                    task.remove_tag(CONTROL_TAG)
                else:
                    apply_control_tag(task)
            elif key == DONE_TAG:
                was_done = task.is_done()
                if was_done:
                    task.remove_tag(DONE_TAG)
                    task.completed_at = None
                else:
                    if not self._claim_role_assignment(task):
                        return
                    apply_status_tag(task, DONE_TAG)
                    log_action = "completed"
                    log_detail = ""
                if not was_done and task.is_done():
                    self._advance_preset_chain(task)
            elif key == CANCEL_TAG:
                if task.is_cancelled():
                    task.remove_tag(CANCEL_TAG)
                else:
                    apply_status_tag(task, CANCEL_TAG)
                    self._cancel_linked_subtree(task)
                    log_action = "cancelled"
                    log_detail = ""
            else:
                task.toggle_tag(key)
            if not self.demo_mode:
                self.request_save()
                append_log(
                    log_action,
                    task,
                    before=before_text,
                    detail=log_detail,
                    source="app",
                    before_state=before_state,
                )
                self._note_task_change(task, before=before_state)
                self._last_paint_key = (task_id, key)
            self.reload_boards()
            self._sync_history_buttons()
            return
        if kind == "priority":
            apply_priority_section(task, key)
            if not self.demo_mode:
                self.request_save()
                append_log(
                    "moved",
                    task,
                    before=before_text,
                    detail=key,
                    source="app",
                    before_state=before_state,
                )
                self._note_task_change(task, before=before_state)
                self._last_paint_key = (task_id, key)
            self.reload_boards()
            self._sync_history_buttons()
            return
        if kind == "executor":
            from .day_tasks import apply_executor_assignment

            book = None if self.demo_mode else self.store
            if not apply_executor_assignment(task, key, store=book):
                return
            from .project_roles import settle_assignment

            settle_assignment(self.store, task)
            if not self.demo_mode:
                self.request_save()
                append_log(
                    "changed",
                    task,
                    before=before_text,
                    detail=f"исполнитель {key}",
                    source="app",
                    before_state=before_state,
                )
                self._note_task_change(task, before=before_state)
                self._last_paint_key = (task_id, key)
            self.reload_boards()
            self._sync_history_buttons()
            return
        # action
        self._apply_action(task, key)
        if not self.demo_mode:
            self.request_save()
            self._log_action_result(task, key, before_text, before_state)
            self._note_task_change(task, before=before_state)
            self._last_paint_key = (task_id, key)
        self.reload_boards()
        self._sync_history_buttons()

    def on_project_filter(self, project: str) -> None:
        from .projects import resolve_project_name, same_project

        name = resolve_project_name(project, self.visible_tasks()) or project.strip()
        if same_project(self.filter_project or "", name) and self.filter_tag is None:
            self.clear_filters()
            return
        self.filter_project = name
        self.filter_tag = None
        self._show_filter_ui(f"Проект: {name}")
        self.reload_boards()

    def _nav_contains_global(self, global_pos: QPoint) -> bool:
        for btn in (self.btn_left, self.btn_right):
            local = btn.mapFromGlobal(global_pos)
            if btn.rect().contains(local):
                return True
        return False

    def action_at_global(self, global_pos: QPoint) -> str | None:
        if self._nav_contains_global(global_pos):
            return None
        for circle in self._action_circles:
            local = circle.mapFromGlobal(global_pos)
            if circle.rect().contains(local):
                return circle.tag_key
        return None

    def set_action_highlight(self, key: str | None) -> None:
        for circle in self._action_circles:
            circle.set_highlighted(circle.tag_key == key)

    def apply_action_to_task(self, task_id: str, action_key: str) -> None:
        if self.demo_mode:
            task = next((t for t in self.demo_tasks if t.id == task_id), None)
            if not task:
                return
            self._apply_action(task, action_key)
            self.reload_boards()
            return
        task = self.store.get(task_id)
        if not task:
            return
        before_snap = format_task_snapshot(task)
        before_state = snapshot_dict(task)
        before_tags = list(task.tags)
        before_completed = task.completed_at
        before_start = task.start_at
        before_due = task.due_at
        before_remind = task.remind_at
        self._apply_action(task, action_key)
        changed = (
            action_key in (TODAY_ACTION, DONE_CHECK_ACTION, DONE_KEEP_ACTION)
            or task.tags != before_tags
            or task.completed_at != before_completed
            or task.start_at != before_start
            or task.due_at != before_due
            or task.remind_at != before_remind
        )
        if changed:
            self.request_save()
            self._log_action_result(task, action_key, before_snap, before_state)
            self._note_task_change(task, before=before_state)
            self._last_paint_key = None
            self.reload_boards()
            self._sync_history_buttons()

    def apply_morning_review_action(self, action: str) -> None:
        from .morning_review import current_inbox_task

        self._apply_review_action(current_inbox_task(self.visible_tasks()), action)

    def apply_focus_action(self, action: str) -> None:
        self._apply_review_action(self.focus_board.shown_task(), action)

    def _apply_review_action(self, task, action: str) -> None:
        from .morning_review import (
            ACTION_BACKLOG,
            ACTION_DONE,
            ACTION_GORIT,
            ACTION_MONTH,
            ACTION_MOZHNO,
            ACTION_NUZHNO,
            ACTION_TOMORROW,
            ACTION_WEEK,
            apply_morning_action,
        )

        if not task:
            return
        before_state = snapshot_dict(task)
        before_text = format_task_snapshot(task)
        was_done = task.is_done()
        if action == ACTION_DONE and not was_done and not self._claim_role_assignment(task):
            return
        apply_morning_action(task, action, store=None if self.demo_mode else self.store)
        from .project_roles import is_role_and_executor_task, settle_assignment

        from .project_roles import role_from_assignment as _role_from_assignment

        if is_role_and_executor_task(task) or _role_from_assignment(task):
            settle_assignment(self.store, task)
        if action == ACTION_DONE and not was_done and task.is_done():
            self._advance_preset_chain(task)
        if self.demo_mode:
            self.reload_boards()
            return
        self.request_save()
        if action == ACTION_DONE:
            append_log(
                "completed",
                task,
                before=before_text,
                source="app",
                before_state=before_state,
            )
        elif action == ACTION_GORIT:
            append_log(
                "moved",
                task,
                before=before_text,
                detail="Горит",
                source="app",
                before_state=before_state,
            )
        elif action == ACTION_NUZHNO:
            append_log(
                "moved",
                task,
                before=before_text,
                detail="Нужно",
                source="app",
                before_state=before_state,
            )
        elif action == ACTION_MOZHNO:
            append_log(
                "moved",
                task,
                before=before_text,
                detail="Можно",
                source="app",
                before_state=before_state,
            )
        elif action == ACTION_TOMORROW:
            self._log_action_result(task, TOMORROW_ACTION, before_text, before_state)
        elif action == ACTION_WEEK:
            self._log_action_result(task, WEEK_ACTION, before_text, before_state)
        elif action == ACTION_MONTH:
            self._log_action_result(task, MONTH_ACTION, before_text, before_state)
        elif action == ACTION_BACKLOG:
            self._log_action_result(task, BACKLOG_TAG, before_text, before_state)
        elif action.startswith("executor:"):
            name = action.split(":", 1)[1]
            append_log(
                "changed",
                task,
                before=before_text,
                detail=f"исполнитель {name}",
                source="app",
                before_state=before_state,
            )
        else:
            append_log(
                "changed",
                task,
                before=before_text,
                detail=action,
                source="app",
                before_state=before_state,
            )
        self._note_task_change(task, before=before_state)
        self._last_paint_key = None
        self.reload_boards()
        self._sync_history_buttons()

    def _log_action_result(
        self,
        task: Task,
        action_key: str,
        before: str,
        before_state: dict | None = None,
        *,
        batch: str | None = None,
    ) -> None:
        key = canonicalize_tag_key(action_key) if action_key not in SPECIAL_ACTION_KEYS else action_key
        kwargs = {"before": before, "source": "app", "before_state": before_state, "batch": batch}
        if key == DONE_KEEP_ACTION:
            append_log("completed", task, detail="оставить на завтра", **kwargs)
        elif key == DONE_TAG or key == DONE_CHECK_ACTION:
            append_log("completed", task, **kwargs)
        elif key == CANCEL_TAG:
            append_log("cancelled", task, **kwargs)
        elif key == TODAY_ACTION:
            append_log("moved", task, detail="скрыта на 4 часа", **kwargs)
        elif key == TOMORROW_ACTION:
            append_log("moved", task, detail="ЗАВТРА", **kwargs)
        elif key == WEEK_ACTION:
            append_log("moved", task, detail="НЕДЕЛЯ", **kwargs)
        elif key == MONTH_ACTION:
            append_log("moved", task, detail="МЕСЯЦ", **kwargs)
        elif key == INBOX_TAG:
            append_log("moved", task, detail="ВХОДЯЩИЕ", **kwargs)
        elif key == BACKLOG_TAG:
            append_log("moved", task, detail="БЭКЛОГ", **kwargs)
        else:
            append_log(
                "changed",
                task,
                detail=str(action_key),
                **kwargs,
            )

    def _mark_selected_blocks(self) -> None:
        selected = self.selected_task_id
        board = self._board_for_screen(self._current_screen_id())
        blocks = []
        if board is not None:
            mapped = getattr(board, "blocks", None)
            if isinstance(mapped, dict):
                blocks = list(mapped.values())
            else:
                blocks = list(getattr(board, "_blocks", []))
        for block in blocks:
            if hasattr(block, "set_marked"):
                block.set_marked(getattr(block, "task", None) is not None and block.task.id == selected)

    def _apply_action(self, task: Task, action_key: str) -> None:
        was_done = task.is_done()
        key = action_key
        if key in {DONE_CHECK_ACTION, DONE_KEEP_ACTION, DONE_TAG} and not was_done:
            if not self._claim_role_assignment(task):
                return
        if key == TODAY_ACTION:
            if not self.demo_mode:
                hide_task_on_day(task.id, hours=4)
        elif key == DONE_CHECK_ACTION:
            apply_status_tag(task, DONE_TAG)
            clear_actual_tag(task)
            if not self.demo_mode:
                self._spawn_verify_task(task)
        elif key == DONE_KEEP_ACTION:
            apply_done_keep(task)
        elif key == TOMORROW_ACTION:
            move_task_to_tomorrow(task)
        elif key == WEEK_ACTION:
            move_task_by_week(task)
        elif key == MONTH_ACTION:
            move_task_by_month(task)
        elif key == INBOX_TAG:
            apply_inbox_to_task(task)
        elif key == ANSWERS_TAG:
            apply_answers_tag(task)
        else:
            apply_status_tag(task, key)
        if canonicalize_tag_key(key) == CANCEL_TAG and task.is_cancelled():
            self._cancel_linked_subtree(task)
        if not was_done and task.is_done():
            self._advance_preset_chain(task)

    def _spawn_verify_task(self, source: Task) -> None:
        tags = [
            t
            for t in source.tags
            if t not in {DONE_TAG, CANCEL_TAG, ACTUAL_TAG}
        ]
        title = (source.title or "").strip()
        if not title.casefold().startswith("проверить "):
            title = f"Проверить {title}"
        tomorrow = date.today() + timedelta(days=1)
        new = self.store.add_task(
            title=title,
            persist=False,
            created_at=date.today(),
            start_at=tomorrow,
            tags=tags,
            project=source.project,
            executor=source.executor or DEFAULT_EXECUTOR,
            description=source.description,
            author=source.author,
        )
        append_log("created", new, source="app", before_state=None)
        self._note_task_change(new, action="upsert")

    def _find_task(self, task_id: str) -> Task | None:
        pool = self.demo_tasks if self.demo_mode else self.store.tasks
        for task in pool:
            if task.id == task_id:
                return task
        return None

    def on_task_role(self, task_id: str, role: str) -> None:
        from .roles import coerce_role

        task = self._find_task(task_id)
        if task is None:
            return
        from .project_roles import is_role_and_executor_task, remember_role, settle_assignment

        if is_role_and_executor_task(task):
            from .project_roles import pin_assignment_lead

            role = coerce_role(role)
            remember_role(task, role)
            pin_assignment_lead(self.store, task)
            settle_assignment(self.store, task)
            if not self.demo_mode:
                self.request_save()
            self._last_paint_key = None
            self.reload_boards()
            self._sync_history_buttons()
            return
        role = coerce_role(role)
        if task.role == role:
            return
        if self.demo_mode:
            task.role = role
            self.reload_boards()
            return
        before = format_task_snapshot(task)
        before_state = snapshot_dict(task)
        task.role = role
        append_log(
            "changed",
            task,
            before=before,
            detail="роль",
            source="app",
            before_state=before_state,
        )
        self.request_save()
        self._last_paint_key = None
        self.reload_boards()
        self._sync_history_buttons()

    def on_assignment_executor(self, task_id: str, name: str) -> None:
        task = self._find_task(task_id)
        if task is None:
            return
        from .project_roles import (
            is_role_and_executor_task,
            pin_assignment_lead,
            remember_executor,
            settle_assignment,
        )

        if not is_role_and_executor_task(task):
            return
        remember_executor(task, name)
        pin_assignment_lead(self.store, task)
        settle_assignment(self.store, task)
        if not self.demo_mode:
            self.request_save()
        self._last_paint_key = None
        self.reload_boards()
        self._sync_history_buttons()

    def _find_task_block(self, task_id: str):
        board = self._board_for_screen(self._current_screen_id())
        if board is None:
            return None
        blocks = getattr(board, "blocks", None)
        if isinstance(blocks, dict) and task_id in blocks:
            return blocks[task_id]
        for block in getattr(board, "_blocks", []):
            if getattr(block, "task", None) is not None and block.task.id == task_id:
                return block
        return None

    def on_task_add_linked(self, task_id: str, title: str, drafts: object = ()) -> None:
        from .task_graph import attach_named_child

        parent = self._find_task(task_id)
        name = (title or "").strip()
        if parent is None or not name:
            return
        pending = [str(item) for item in (drafts or [])]
        tasks = self.demo_tasks if self.demo_mode else self.store.tasks
        before_links = list(parent.after_ids)
        before = format_task_snapshot(parent)
        before_state = snapshot_dict(parent)
        child, created = attach_named_child(tasks, parent, name)
        if child is None:
            return
        if self.demo_mode:
            self.reload_boards()
            self._restore_link_drafts(task_id, pending)
            return
        batch = uuid.uuid4().hex
        if created:
            append_log(
                "created",
                child,
                detail="связанная задача",
                source="app",
                batch=batch,
            )
        if list(parent.after_ids) != before_links:
            append_log(
                "changed",
                parent,
                before=before,
                detail="связанная задача",
                source="app",
                before_state=before_state,
                batch=batch,
            )
        if created or list(parent.after_ids) != before_links:
            self.request_save()
            self._last_paint_key = None
        self.reload_boards()
        self._restore_link_drafts(task_id, pending)
        self._sync_history_buttons()

    def _restore_link_drafts(self, task_id: str, drafts: list[str]) -> None:
        if not drafts:
            return
        block = self._find_task_block(task_id)
        if block is not None and hasattr(block, "restore_drafts"):
            block.restore_drafts(drafts)

    def on_task_clicked(self, task_id: str) -> None:
        if self.paint_mode:
            self._apply_paint_to_task(task_id)
            return
        self.selected_task_id = task_id
        self.selected_ann_id = None
        self._mark_selected_blocks()

    def on_annotation_selected(self, ann_id: str) -> None:
        self.selected_ann_id = ann_id or None
        self.selected_task_id = None
        board = self._board_for_screen(self._current_screen_id())
        if board is None or not hasattr(board, "label_blocks"):
            return
        for lid, w in board.label_blocks.items():
            w.set_selected(lid == ann_id)
        for rid, w in board.rect_blocks.items():
            w.set_selected(rid == ann_id)

    def clear_filters(self) -> None:
        self.filter_tag = None
        self.filter_project = None
        self.filter_label.setText("")
        self.btn_clear_filter.hide()
        self.reload_boards()

    def clear_tag_filter(self) -> None:
        self.clear_filters()

    def toggle_demo(self) -> None:
        self.demo_mode = not self.demo_mode
        if self.demo_mode:
            self.demo_tasks = _demo_tasks()
            self.filter_tag = None
            self.filter_project = None
            self.filter_label.setText("ДЕМО")
            self.btn_clear_filter.hide()
            self.btn_demo.setStyleSheet("background:#FFECB3; font-weight:600;")
        else:
            self.demo_tasks = []
            self.btn_demo.setStyleSheet("")
            if not self.filter_tag and self.filter_project is None:
                self.filter_label.setText("")
        self.reload_boards()

    def visible_tasks(self) -> list[Task]:
        """Единственный источник задач для UI."""
        if self.demo_mode:
            return list(self.demo_tasks)
        return [task for task in list(self.store.tasks) if not task.deleted]

    def _project_names(self) -> list[str]:
        from .projects import project_key
        from .tag_order import projects_by_usage_frequency

        names = projects_by_usage_frequency(self.visible_tasks())
        return [n for n in names if project_key(n) != SOCIAL_TAG]

    def send_executor_list(self, executor: str) -> None:
        from .day_hide import without_hidden
        from .day_tasks import executor_sections
        from .studio_notify import send_executor_tasks

        if self.demo_mode:
            QMessageBox.information(self, "ДЕМО", "В демо-режиме отправка в Telegram отключена.")
            return
        tasks = without_hidden(self.visible_tasks())
        found: list[Task] = []
        for name, lst in executor_sections(tasks):
            if name == executor:
                found = lst
                break
        try:
            send_executor_tasks(executor, found)
        except Exception as exc:  # noqa: BLE001 — показать текст API пользователю
            QMessageBox.warning(self, "Telegram", str(exc))
            return
        QMessageBox.information(
            self,
            "Telegram",
            f"Список «{executor}» отправлен в чат PGD studio AI.",
        )

    def cancel_draw_modes(self) -> None:
        self.place_label_mode = False
        self.draw_rect_mode = False
        self.btn_label.set_active(False)
        self.btn_rect.set_active(False)

    def _toggle_place_label(self) -> None:
        self.draw_rect_mode = False
        self.btn_rect.set_active(False)
        self.place_label_mode = not self.place_label_mode
        self.btn_label.set_active(self.place_label_mode)

    def _toggle_draw_rect(self) -> None:
        self.place_label_mode = False
        self.btn_label.set_active(False)
        self.draw_rect_mode = not self.draw_rect_mode
        self.btn_rect.set_active(self.draw_rect_mode)

    def begin_label_at(self, screen_id: str, pos: QPoint) -> None:
        board = self._board_for_screen(screen_id)
        if board is None or not hasattr(board, "label_blocks"):
            return
        if self._label_editor is not None:
            self._label_editor.deleteLater()
        editor = QLineEdit(board)
        editor.setGeometry(pos.x(), pos.y(), 180, 28)
        editor.setPlaceholderText("Текст надписи…")
        editor.show()
        editor.setFocus()
        self._label_editor = editor
        self.place_label_mode = False
        self.btn_label.set_active(False)

        def commit() -> None:
            text = editor.text().strip()
            editor.deleteLater()
            self._label_editor = None
            if not text or self.demo_mode:
                return
            item = self.annotations.add_label(text, float(pos.x()), float(pos.y()), screen_id)
            board.rebuild()
            self.on_annotation_selected(item.id)

        editor.returnPressed.connect(commit)

    def finish_rect(self, screen_id: str, x: float, y: float, w: float, h: float) -> None:
        self.draw_rect_mode = False
        self.btn_rect.set_active(False)
        if self.demo_mode:
            return
        item = self.annotations.add_rect(x, y, w, h, screen_id)
        self.reload_boards()
        self.on_annotation_selected(item.id)

    def enter_fullscreen(self) -> None:
        self._fullscreen = True
        self.chrome.hide()
        self.btn_left.hide()
        self.btn_right.hide()
        self.showFullScreen()
        self._place_floating_controls()
        self._raise_floating()
        self.reload_boards()

    def exit_fullscreen(self) -> None:
        self._fullscreen = False
        self.chrome.show()
        self.btn_left.show()
        self.btn_right.show()
        self.showNormal()
        self._place_floating_controls()
        self._raise_floating()
        self.reload_boards()

    def toggle_fullscreen(self) -> None:
        if self._fullscreen:
            self.exit_fullscreen()
        else:
            self.enter_fullscreen()

    def restart_app_fullscreen(self) -> None:
        """Закрыть текущий процесс и открыть новый в полном экране (для обновлений кода)."""
        self.flush_save()
        import sys
        from pathlib import Path

        from PyQt6.QtCore import QProcess

        from .paths import app_root

        _restart_supervised_bots()
        root = str(app_root())
        if getattr(sys, "frozen", False):
            ok = QProcess.startDetached(sys.executable, ["--fullscreen"], root)
        else:
            exe = sys.executable
            if exe.lower().endswith("python.exe"):
                cand = exe[:-10] + "pythonw.exe"
                if Path(cand).exists():
                    exe = cand
            ok = QProcess.startDetached(exe, ["-m", "app", "--fullscreen"], root)
        if not ok:
            QMessageBox.warning(
                self,
                "Перезапуск",
                "Не удалось запустить новый процесс. Закрой приложение вручную и открой снова.",
            )
            return
        QApplication.instance().quit()

    def _place_floating_controls(self) -> None:
        gap = 8
        cy = max(80, self.height() // 2 - CIRCLE // 2)
        if self._fullscreen:
            self.btn_left.hide()
            self.btn_right.hide()
            right_geom = QRect()  # нет пересечения со стрелкой
        else:
            self.btn_left.show()
            self.btn_right.show()
            self.btn_left.setGeometry(12, cy, CIRCLE, CIRCLE)
            right_x = self.width() - CIRCLE - 12
            self.btn_right.setGeometry(right_x, cy, CIRCLE, CIRCLE)
            right_geom = self.btn_right.geometry()

        panel_x = 16 if self._controls_on_left else self.width() - CIRCLE - 16
        left_geom = self.btn_left.geometry() if not self._fullscreen else QRect()
        nav_geom = left_geom if self._controls_on_left else right_geom
        children: list[QWidget] = []
        layout = self.controls.layout()
        if layout is not None:
            layout.setEnabled(False)
            for i in range(layout.count()):
                item = layout.itemAt(i)
                w = item.widget() if item else None
                if w is not None and not w.isHidden():
                    children.append(w)

        y = 16
        shifted = False
        for w in children:
            win_rect = QRect(panel_x, y, CIRCLE, CIRCLE)
            if not shifted and nav_geom.isValid() and win_rect.intersects(nav_geom):
                y = nav_geom.bottom() + gap
                shifted = True
            local_y = y - 16
            w.setGeometry(0, local_y, CIRCLE, CIRCLE)
            w.show()
            y += CIRCLE + gap

        panel_h = max(CIRCLE, y - 16)
        self.controls.setGeometry(panel_x, 16, CIRCLE, panel_h)
        demo_w, demo_h = 72, 36
        self.btn_demo.setGeometry(
            self.width() - demo_w - CIRCLE - 24,
            self.height() - demo_h - 12,
            demo_w,
            demo_h,
        )

    def _raise_floating(self) -> None:
        self.controls.raise_()
        self.btn_demo.raise_()
        if not self._fullscreen:
            self.btn_left.raise_()
            self.btn_right.raise_()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._place_floating_controls()
        self._raise_floating()

    def _apply_theme_chrome(self) -> None:
        from .theme import apply_palette, readable

        apply_palette(QApplication.instance())
        self.title_label.setStyleSheet(
            f"font-size: 18px; font-weight: 600; padding: 8px; color:{readable('#222222')};"
        )
        self.screen_label.setStyleSheet(f"color:{readable('#333333')};")
        self.filter_label.setStyleSheet(f"color:{readable('#886600')}; padding: 4px;")
        self.controls.update()
        self.update()

    def toggle_theme(self) -> None:
        from .theme import board_style, toggle

        toggle()
        style = board_style()
        self.setStyleSheet(style)
        self._apply_theme_chrome()
        for index in range(self.stack.count()):
            widget = self.stack.widget(index)
            if hasattr(widget, "apply_theme"):
                widget.apply_theme()
            else:
                widget.setStyleSheet(style)
        self.reload_boards()

    def open_preset_window(self, preset_name: str | None = None) -> None:
        from .preset_window import PresetWindow

        if self.demo_mode:
            QMessageBox.information(self, "ДЕМО", "В демо-режиме Preset отключён.")
            return
        dialog = PresetWindow(self, preset_name)
        if dialog.exec() != dialog.DialogCode.Accepted or not dialog.saved_name:
            return
        self.reload_boards()

    def _open_preset_menu(self) -> None:
        menu = QMenu(self)
        menu.addAction("Новый Preset Проекта", lambda: self.open_preset_window(None))
        menu.addAction("Новый Проект", lambda: self.catalog_board._new_project())
        menu.exec(self.btn_new_preset.mapToGlobal(QPoint(0, self.btn_new_preset.height())))

    def _ensure_project_lead(self, project: str) -> bool:
        from .project_roles import PROJECT_LEAD, assign_executor, executor_for

        project = (project or "").strip()
        if not project:
            return False
        if executor_for(project, PROJECT_LEAD):
            return True
        names = self._executor_names()
        if not names:
            QMessageBox.warning(self, "Проект", "Нет исполнителей, чтобы назначить руководителя проекта.")
            return False
        person, ok = QInputDialog.getItem(
            self,
            "Руководитель проекта",
            "Кто руководитель проекта? Без этого корневые задачи не уйдут во входящие.",
            names,
            0,
            False,
        )
        if not ok or not str(person).strip():
            return False
        assign_executor(project, PROJECT_LEAD, str(person).strip())
        return True

    def _claim_role_assignment(self, task: Task) -> bool:
        from .project_roles import (
            apply_executor_to_tasks,
            assign_executor,
            is_role_and_executor_task,
            role_from_assignment,
        )

        if is_role_and_executor_task(task) or role_from_assignment(task):
            from .project_roles import settle_assignment

            if settle_assignment(self.store, task):
                return True
        if is_role_and_executor_task(task):
            return self._claim_role_and_executor(task)
        role = role_from_assignment(task)
        if not role:
            return True
        names = self._executor_names()
        if not names:
            QMessageBox.warning(self, "Назначить роль", "Список исполнителей пуст.")
            return False
        from .project_roles import pending_executor

        current = pending_executor(task)
        start = names.index(current) if current in names else 0
        person, ok = QInputDialog.getItem(
            self,
            "Назначить роль",
            f"Кто исполнитель роли «{role}» в проекте «{task.project}»?",
            names,
            start,
            False,
        )
        if not ok or not str(person).strip():
            return False
        person = str(person).strip()
        assign_executor(task.project, role, person)
        apply_executor_to_tasks(self.store, task.project, role, person)
        return True

    def _claim_role_and_executor(self, task: Task) -> bool:
        from .project_roles import PROJECT_LEAD, apply_executor_to_tasks, assign_executor
        from .roles import role_labels

        from .project_roles import pending_executor, pending_role

        source = self.store.get(task.prev_id) if task.prev_id else None
        if source is not None and getattr(source, "deleted", 0):
            source = None
        names = self._executor_names()
        roles = [label for label in role_labels() if label != PROJECT_LEAD]
        if not names or not roles:
            QMessageBox.warning(self, "Назначить роль и исполнителя", "Нет ролей или исполнителей.")
            return False
        dialog = QDialog(self)
        dialog.setWindowTitle("Назначить роль и исполнителя")
        dialog.resize(420, 220)
        box = QVBoxLayout(dialog)
        title = source.title if source is not None else (task.project or "проект")
        box.addWidget(QLabel(f"Задача «{title}»"))
        box.addWidget(QLabel("Роль"))
        role_combo = QComboBox()
        for label in roles:
            role_combo.addItem(label, label)
        wanted_role = pending_role(task)
        role_index = role_combo.findData(wanted_role)
        if role_index >= 0:
            role_combo.setCurrentIndex(role_index)
        box.addWidget(role_combo)
        box.addWidget(QLabel("Исполнитель"))
        person_combo = QComboBox()
        for person in names:
            person_combo.addItem(person, person)
        wanted_person = pending_executor(task)
        person_index = person_combo.findData(wanted_person)
        if person_index >= 0:
            person_combo.setCurrentIndex(person_index)
        box.addWidget(person_combo)
        save = QPushButton("Назначить")
        save.clicked.connect(dialog.accept)
        box.addWidget(save)
        if dialog.exec() != dialog.DialogCode.Accepted:
            return False
        role = str(role_combo.currentData() or "").strip()
        person = str(person_combo.currentData() or "").strip()
        if not role or not person:
            return False
        if source is not None and source.id != task.id:
            source.role = role
            source.executor = person
            self.store.mark_changed(source)
        project = (task.project or (source.project if source is not None else "") or "").strip()
        assign_executor(project, role, person)
        apply_executor_to_tasks(self.store, project, role, person)
        return True

    def create_project_from_preset(self, project: str, preset_name: str) -> None:
        from .preset_store import spawn_roots_inbox

        if self.demo_mode:
            QMessageBox.information(self, "ДЕМО", "В демо-режиме Preset отключён.")
            return
        from .projects import recall_forgotten_project

        recall_forgotten_project(project)
        if not self._ensure_project_lead(project):
            return
        created = spawn_roots_inbox(self.store, preset_name, project)
        if not created:
            QMessageBox.information(self, "Проект", "В этом Preset нет корневых задач.")
            return
        for task in created:
            append_log("created", task, detail="проект из Preset", source="app")
            self._note_task_change(task, action="upsert")
        self.request_save()
        self.reload_boards()
        self._sync_history_buttons()

    def _cancel_linked_subtree(self, task: Task) -> None:
        from .task_graph import subtree_tasks

        pool = self.demo_tasks if self.demo_mode else self.store.tasks
        for other in subtree_tasks(pool, task.id, include_self=False):
            if not other.is_cancelled():
                apply_status_tag(other, CANCEL_TAG)

    def _delete_task_subtree(self, task_id: str) -> None:
        from .task_graph import subtree_tasks

        if self.demo_mode:
            return
        victims = subtree_tasks(self.store.tasks, task_id, include_self=True)
        if not victims:
            return
        drop = {item.id for item in victims}
        for item in victims:
            before = format_task_snapshot(item)
            before_state = snapshot_dict(item)
            self.store.remove_task(item.id, persist=False)
            append_log(
                "changed",
                task_id=item.id,
                before=before,
                after="(удалено)",
                detail="удаление ветки",
                source="app",
                before_state=before_state,
                after_state=None,
            )
        for item in self.store.tasks:
            item.after_ids = [link for link in item.after_ids if link not in drop]
            if item.prev_id in drop:
                item.prev_id = ""
            item.after_count = len(item.after_ids)
        if self.selected_task_id in drop:
            self.selected_task_id = None
        self.request_save()
        self.reload_boards()
        self._sync_history_buttons()

    def _advance_preset_chain(self, task: Task) -> None:
        from .preset_store import spawn_linked_inbox

        if self.demo_mode:
            return
        created = spawn_linked_inbox(self.store, task)
        if not created:
            return
        for item in created:
            append_log("created", item, detail="следующий шаг Preset", source="app")
        self.request_save()

    def new_task(self) -> None:
        if self._is_lists_screen():
            self.lists_board.add_new_list()
            return
        self.new_task_at(None, None)

    def new_task_at(self, x: float | None, y: float | None) -> None:
        if self.demo_mode:
            QMessageBox.information(self, "ДЕМО", "В демо-режиме создание задач отключено.")
            return
        day_screen = self._is_day_screen() or self._is_morning_screen()
        dlg_kwargs: dict = {
            "project_names": self._project_names(),
            "all_tasks": self.visible_tasks(),
            "executor_names": self._executor_names(),
        }
        if day_screen:
            dlg_kwargs["default_start"] = date.today()
            dlg_kwargs["default_tags"] = INBOX_TAG
        dlg = NewTaskDialog(self, **dlg_kwargs)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        data = dlg.result_data()
        if not data:
            QMessageBox.warning(self, "Ошибка", "Название обязательно.")
            return
        from .lists_store import split_semicolon_items

        titles = split_semicolon_items(data.get("title") or "")
        if not titles:
            QMessageBox.warning(self, "Ошибка", "Название обязательно.")
            return
        data["executor"] = (data.get("executor") or "").strip() or DEFAULT_EXECUTOR
        if x is not None and y is not None:
            data["pos_x"] = x
            data["pos_y"] = y
        chain_preset = str(data.pop("chain_preset", "") or "")
        chain_step = data.pop("chain_step", -1)
        chain_role = str(data.pop("chain_role", "") or "")
        preset = data.pop("create_preset", None) or dlg.create_preset()
        tags = [canonicalize_tag_key(t) for t in data.get("tags") or []]
        tags = [t for t in tags if t]
        data["tags"] = list(dict.fromkeys(tags))
        if day_screen and not preset:
            data["start_at"] = date.today()
            if INBOX_TAG not in data["tags"]:
                data["tags"].insert(0, INBOX_TAG)
        elif day_screen and preset == PRESET_INBOX:
            data["start_at"] = date.today()
        if chain_preset and int(chain_step if chain_step is not None else -1) >= 0:
            project_name = str(data.get("project") or "").strip()
            if not project_name:
                QMessageBox.warning(
                    self,
                    "Проект",
                    "Укажите проект. Корневая задача уйдёт во входящие только после назначения "
                    "исполнителя на роль «Руководитель проекта».",
                )
                return
            if not self._ensure_project_lead(project_name):
                return
        data = apply_preset_to_new_task_data(data, preset)
        if preset and preset != PRESET_INBOX:
            data["tags"] = [t for t in data["tags"] if t != INBOX_TAG]
        for i, title in enumerate(titles):
            payload = dict(data)
            payload["title"] = title
            if i > 0:
                payload.pop("pos_x", None)
                payload.pop("pos_y", None)
            task = self.store.add_task(persist=False, **payload)
            if not chain_preset and task.project and not task.preset_name:
                from .projects import preset_of_project

                task.preset_name = preset_of_project(
                    [item for item in self.store.tasks if item.id != task.id],
                    task.project,
                )
            if i == 0 and chain_preset and int(chain_step if chain_step is not None else -1) >= 0:
                from .tags import CANCEL_TAG as _CANCEL
                from .tags import DONE_TAG as _DONE
                from .tags import INBOX_TAG as _INBOX

                task.preset_name = chain_preset
                task.preset_step = int(chain_step)
                if chain_role and not task.role:
                    task.role = chain_role
                task.remove_tag(_DONE)
                task.remove_tag(_CANCEL)
                task.completed_at = None
                if not task.has_tag(_INBOX):
                    task.tags.insert(0, _INBOX)
                from .project_roles import bind_task_executor

                for extra in bind_task_executor(self.store, task):
                    append_log("created", extra, detail="назначить роль", source="app")
                    self._note_task_change(extra, action="upsert")
            elif (task.project or "").strip() and not (task.role or "").strip():
                from .project_roles import bind_task_executor

                for extra in bind_task_executor(self.store, task):
                    append_log("created", extra, detail="назначить роль", source="app")
                    self._note_task_change(extra, action="upsert")
            if (task.project or "").strip() and not (task.role or "").strip():
                from .project_roles import hold_executor_without_role

                hold_executor_without_role(self.store, task, task.executor)
            if task.is_done() and task.completed_at is None:
                task.completed_at = date.today()
            append_log("created", task, source="app", before_state=None)
            if task.is_done():
                before_done = snapshot_dict(task)
                append_log("completed", task, source="app", before_state=before_done)
            self._note_task_change(task, action="upsert")
        self.request_save()
        self._last_paint_key = None
        self.reload_boards()
        self._sync_history_buttons()

    def edit_task(self, task_id: str) -> None:
        if self.demo_mode:
            QMessageBox.information(self, "ДЕМО", "В демо-режиме редактирование отключено.")
            return
        task = self.store.get(task_id)
        if not task:
            return
        dlg = EditTaskDialog(
            task,
            self,
            project_names=self._project_names(),
            all_tasks=self.visible_tasks(),
            executor_names=self._executor_names(),
        )
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        data = dlg.result_data()
        if not data:
            QMessageBox.warning(self, "Ошибка", "Название обязательно.")
            return
        preset = data.pop("create_preset", None)
        data = apply_preset_to_new_task_data(data, preset)
        if preset and preset != PRESET_DONE and DONE_TAG not in (data.get("tags") or []):
            data["completed_at"] = None
        before = format_task_snapshot(task)
        before_state = snapshot_dict(task)
        was_done = task.is_done()
        was_cancelled = task.is_cancelled()
        old_start = task.start_at
        task.title = data["title"]
        from .projects import resolve_project_name
        from .tags import CONTROL_TAG, apply_control_tag, clear_inbox_tag

        from .project_roles import (
            hold_executor_without_role,
            is_role_and_executor_task,
            pin_assignment_lead,
            remember_executor,
            role_from_assignment,
            set_description_keep_choices,
            settle_assignment,
        )

        task.project = resolve_project_name(data["project"], self.store.tasks)
        task.author = data["author"]
        chosen_executor = str(data.get("executor") or "").strip()
        keeps_choice = is_role_and_executor_task(task) or bool(role_from_assignment(task))
        if is_role_and_executor_task(task):
            set_description_keep_choices(
                task,
                data["description"],
                role=str(data.get("assign_role") or ""),
                person=str(data.get("assign_executor") or ""),
            )
            pin_assignment_lead(self.store, task)
        elif role_from_assignment(task):
            set_description_keep_choices(task, data["description"])
            remember_executor(task, chosen_executor)
        else:
            task.description = data["description"]
            held = hold_executor_without_role(self.store, task, chosen_executor)
            if held is None:
                task.executor = chosen_executor
        task.created_at = data["created_at"]
        task.completed_at = data["completed_at"]
        new_start = data["start_at"]
        if new_start != old_start:
            clear_inbox_tag(task)
        task.start_at = new_start
        task.due_at = data["due_at"]
        task.remind_at = data["remind_at"]
        task.remind_time = str(data.get("remind_time") or "").strip()
        task.remind_period = data["remind_period"]
        from .period_roll import ensure_task_series

        ensure_task_series(task)
        tags = [canonicalize_tag_key(t) for t in data["tags"]]
        if new_start != old_start:
            tags = [t for t in tags if t and t != INBOX_TAG and t != "входящие"]
        had_backlog = task.is_backlog()
        had_control = task.has_tag(CONTROL_TAG)
        task.tags = list(dict.fromkeys(tags))
        if task.is_actual() or task.is_control():
            clear_inbox_tag(task)
        if new_start != old_start:
            clear_inbox_tag(task)
        if task.is_backlog() and not had_backlog:
            from .sorting import apply_backlog_deferral

            apply_backlog_deferral(task)
        if task.has_tag(CONTROL_TAG) and not had_control:
            apply_control_tag(task)
        if task.is_done():
            task.remove_tag(CANCEL_TAG)
            if DONE_TAG not in task.tags:
                task.tags.append(DONE_TAG)
        elif task.is_cancelled():
            task.remove_tag(DONE_TAG)
            if CANCEL_TAG not in task.tags:
                task.tags.append(CANCEL_TAG)
        if (
            (task.project or "").strip()
            and not (task.role or "").strip()
            and not is_role_and_executor_task(task)
        ):
            from .project_roles import bind_task_executor

            for extra in bind_task_executor(self.store, task):
                append_log("created", extra, detail="назначить роль", source="app")
                self._note_task_change(extra, action="upsert")
        if keeps_choice:
            settle_assignment(self.store, task)
        self.request_save()
        if task.is_done() and not was_done:
            self._advance_preset_chain(task)
            append_log(
                "completed",
                task,
                before=before,
                source="app",
                before_state=before_state,
            )
        elif task.is_cancelled() and not was_cancelled:
            self._cancel_linked_subtree(task)
            append_log(
                "cancelled",
                task,
                before=before,
                source="app",
                before_state=before_state,
            )
        else:
            after = format_task_snapshot(task)
            if after != before:
                append_log(
                    "changed",
                    task,
                    before=before,
                    after=after,
                    source="app",
                    before_state=before_state,
                )
        self._note_task_change(task, before=before_state, action="upsert")
        self._last_paint_key = None
        self.reload_boards()
        self._sync_history_buttons()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            from PyQt6.QtWidgets import QAbstractSpinBox, QComboBox, QPlainTextEdit

            focus = QApplication.focusWidget()
            if isinstance(focus, (QLineEdit, QPlainTextEdit, QComboBox, QAbstractSpinBox)):
                super().keyPressEvent(event)
                return
            if self.selected_task_id and not self.demo_mode:
                self._delete_task_subtree(self.selected_task_id)
                return
            if self.selected_ann_id and not self.demo_mode:
                if self.annotations.remove(self.selected_ann_id):
                    self.selected_ann_id = None
                    self.reload_boards()
                return
        if event.key() == Qt.Key.Key_Escape:
            if self.place_label_mode or self.draw_rect_mode:
                self.cancel_draw_modes()
                return
            if self.filter_tag or self.filter_project is not None:
                self.clear_filters()
                return
            if self._fullscreen:
                self.exit_fullscreen()
                return
        if event.key() == Qt.Key.Key_Left:
            self._on_swipe(1)
            return
        if event.key() == Qt.Key.Key_Right:
            self._on_swipe(-1)
            return
        super().keyPressEvent(event)

    def _start_update_check(self, *, manual: bool) -> None:
        thread = getattr(self, "_update_thread", None)
        if thread is not None and thread.isRunning():
            return
        self._update_manual = manual
        if manual:
            self.btn_update.setEnabled(False)

        class _Probe(QThread):
            done = pyqtSignal(object)

            def run(self) -> None:
                from .updater import update_available

                self.done.emit(update_available())

        probe = _Probe(self)
        probe.done.connect(self._on_update_check)
        probe.finished.connect(lambda: self.btn_update.setEnabled(True))
        self._update_thread = probe
        probe.start()

    def _on_update_check(self, available: object) -> None:
        manual = self._update_manual
        if available is None:
            if manual:
                QMessageBox.information(
                    self,
                    "Обновление",
                    "Нет связи с GitHub. Обновление не проверено.",
                )
            return
        if not available:
            if manual:
                QMessageBox.information(
                    self,
                    "Обновление",
                    "Уже установлена последняя версия.",
                )
            return
        if not manual:
            box = QMessageBox(self)
            box.setWindowTitle("Обновление")
            box.setText("Обновить ли приложение до текущей версии?")
            update_btn = box.addButton("Обновить", QMessageBox.ButtonRole.AcceptRole)
            box.addButton("Отмена", QMessageBox.ButtonRole.RejectRole)
            box.exec()
            if box.clickedButton() is not update_btn:
                return
        self._install_update()

    def _install_update(self) -> None:
        from .updater import apply_update, restart_app

        self.btn_update.setEnabled(False)
        ok, detail = apply_update()
        self.btn_update.setEnabled(True)
        if not ok:
            QMessageBox.warning(
                self,
                "Обновление",
                detail or "Не удалось обновить приложение.",
            )
            return
        self.flush_save()
        restart_app()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def logout_and_quit(self) -> None:
        """Сбросить сессию и закрыть приложение. Следующий запуск потребует вход."""
        self.flush_save()
        from .supa import logout

        logout()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def closeEvent(self, event) -> None:  # noqa: N802
        self.flush_save()
        thread = getattr(self, "_io_thread", None)
        if thread is not None:
            thread.quit()
            thread.wait(2000)
        from .supa import discard_if_not_remembered

        discard_if_not_remembered()
        super().closeEvent(event)


def run_app(xlsx_path: Path | None = None) -> int:
    import sys

    from .icons import app_icon, set_windows_app_id
    from .tag_order import load_order

    set_windows_app_id("Tanion37.TanionPlaning")

    app = QApplication(sys.argv)
    from .paths import app_root
    from .theme import apply_palette
    from .theme import load as load_theme

    root = app_root()
    icon = app_icon(root)
    app.setWindowIcon(icon)
    load_theme()
    apply_palette(app)
    from .login_dialog import ensure_login

    login_mode = ensure_login()
    if not login_mode:
        return 0
    load_order(root)
    store = TaskStore(xlsx_path)
    store.load()
    annotations = AnnotationStore.load(root)
    window = MainWindow(store, annotations, sync_enabled=login_mode == "sync")
    window.setWindowIcon(icon)
    window.show()
    if "--fullscreen" in sys.argv:
        window.enter_fullscreen()
    return app.exec()
