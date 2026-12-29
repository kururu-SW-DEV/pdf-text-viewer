# -*- coding: utf-8 -*-
"""
PDF 텍스트 선택 뷰어 (PySide6 네이티브 데스크톱 GUI)

텍스트 레이어는 있으나 선택·복사가 막히거나 헤더가 손상된 PDF를
선명하게 렌더링하고, 마우스 드래그로 직접 텍스트를 선택·복사·검색·내보내기 할 수 있는 데스크톱 앱.

실행: python pdf_text_viewer.py [파일경로.pdf]
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional


# .bat 실행 시 콘솔 창 없이 python.exe로 GUI만 남기기 위한 즉시 분리 실행
if (
    __name__ == "__main__"
    and sys.platform == "win32"
    and "--no-console" in sys.argv[1:]
    and not getattr(sys, "frozen", False)
):
    forwarded = [a for a in sys.argv[1:] if a != "--no-console"]
    subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), *forwarded],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        close_fds=True,
    )
    sys.exit(0)


def _bootstrap_local_libs() -> None:
    """폴더 내부의 libs/ 디렉터리에서 로컬 의존성을 최우선으로 로드한다(폐쇄망/오프라인 실행 대응)."""
    if getattr(sys, "frozen", False):
        return
    libs_dir = Path(__file__).resolve().parent / "libs"
    if not libs_dir.is_dir():
        return
    libs_str = str(libs_dir)
    if libs_str not in sys.path:
        sys.path.insert(0, libs_str)
    if sys.platform == "win32" and hasattr(os, "add_dll_directory"):
        for sub in ("shiboken6", "PySide6", "pymupdf"):
            sub_dir = libs_dir / sub
            if sub_dir.is_dir():
                try:
                    os.add_dll_directory(str(sub_dir))
                except OSError:
                    pass


_bootstrap_local_libs()

from PySide6.QtCore import (
    QAbstractAnimation,
    QEvent,
    QObject,
    QPropertyAnimation,
    QRect,
    QRectF,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QImage,
    QIntValidator,
    QKeySequence,
    QPainter,
    QPen,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from pdf_canvas import PdfScrollArea
from pdf_engine import PdfDocumentModel, PdfLoadError, SearchMatch, open_pdf_file
from ui_theme import (
    apply_windows_titlebar_theme,
    build_stylesheet,
    get_theme,
    make_app_icon,
    make_icon,
)


CONFIG_PATH = Path.home() / ".pdf_text_viewer_config.json"
MAX_RECENT_FILES = 6
THUMB_ROLE_PIXMAP = Qt.ItemDataRole.UserRole + 1
THUMB_ROLE_PAGE = Qt.ItemDataRole.UserRole + 2


# ---------- 백그라운드 워커 ----------

class _IndexSignals(QObject):
    finished = Signal(str, int, int)  # doc_uid, total_lines, no_text_pages


class _IndexWorker(QRunnable):
    def __init__(self, doc: PdfDocumentModel):
        super().__init__()
        self.doc = doc
        self.signals = _IndexSignals()

    def run(self):
        total_lines, no_text = self.doc.ensure_all_layouts()
        self.signals.finished.emit(self.doc.uid, total_lines, no_text)


class _ThumbSignals(QObject):
    ready = Signal(str, int, QImage)  # doc_uid, page_index, image


class _ThumbWorker(QRunnable):
    def __init__(self, doc: PdfDocumentModel, page_index: int):
        super().__init__()
        self.doc = doc
        self.page_index = page_index
        self.signals = _ThumbSignals()

    def run(self):
        raw, w, h, stride = self.doc.render_thumbnail_rgb(self.page_index, max_width=220)
        if not raw or w <= 0 or h <= 0:
            return
        img = QImage(raw, w, h, stride, QImage.Format.Format_RGB888).copy()
        self.signals.ready.emit(self.doc.uid, self.page_index, img)


# ---------- 썸네일 델리게이트 ----------

class _ThumbDelegate(QStyledItemDelegate):
    """페이지 썸네일을 중앙 정렬 카드 + 페이지 번호로 깔끔하게 그린다."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._theme = get_theme("light")

    def set_theme(self, theme: Dict[str, str]):
        self._theme = theme

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:
        return QSize(148, 178)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index):
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        rect = option.rect.adjusted(6, 4, -6, -4)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)

        # 호버 시에만 아주 은은한 배경
        if hovered and not selected:
            painter.setBrush(QColor(self._theme["bg_hover"]))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(rect, 7, 7)

        # 썸네일 영역
        img_box = QRect(rect.left() + 14, rect.top() + 8, rect.width() - 28, rect.height() - 34)
        pix = index.data(THUMB_ROLE_PIXMAP)

        if isinstance(pix, QPixmap) and not pix.isNull():
            scaled = pix.scaled(
                img_box.size() * 2,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            scaled.setDevicePixelRatio(2.0)
            dw = int(scaled.width() / 2.0)
            dh = int(scaled.height() / 2.0)
            target = QRect(
                img_box.left() + (img_box.width() - dw) // 2,
                img_box.top() + (img_box.height() - dh) // 2,
                dw,
                dh,
            )
            # 자연스러운 용지 그림자
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(0, 0, 0, 32))
            painter.drawRect(target.translated(0, 2))

            painter.drawPixmap(target, scaled)
            if selected:
                painter.setPen(QPen(QColor(self._theme["accent"]), 2))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(target.adjusted(-2, -2, 2, 2), 3, 3)
            else:
                painter.setPen(QPen(QColor(self._theme["border_strong"]), 1))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRect(target)
        else:
            pw = min(img_box.width(), int(img_box.height() * 0.72))
            ph = img_box.height()
            target = QRect(
                img_box.left() + (img_box.width() - pw) // 2,
                img_box.top(),
                pw,
                ph,
            )
            painter.setBrush(QColor("#FFFFFF"))
            painter.setPen(
                QPen(QColor(self._theme["accent"]), 2)
                if selected
                else QPen(QColor(self._theme["border"]), 1)
            )
            painter.drawRect(target)

        # 페이지 번호
        page_num = int(index.data(THUMB_ROLE_PAGE) or 0) + 1
        label_rect = QRect(rect.left(), rect.bottom() - 20, rect.width(), 16)
        painter.setPen(QColor(self._theme["text"] if selected else self._theme["text_muted"]))
        font = painter.font()
        font.setPointSize(8.5)
        font.setBold(selected)
        painter.setFont(font)
        painter.drawText(label_rect, Qt.AlignmentFlag.AlignCenter, f"{page_num}")

        painter.restore()


# ---------- 플로팅 토스트 & 드롭 오버레이 ----------

class ToastWidget(QWidget):
    """화면 하단 중앙에 부드럽게 나타났다가 사라지는 둥근 필 형태 알림 토스트."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._text = ""
        self._effect = QGraphicsOpacityEffect(self)
        self._effect.setOpacity(0.0)
        self.setGraphicsEffect(self._effect)
        self._anim = QPropertyAnimation(self._effect, b"opacity", self)
        self._anim.setDuration(220)
        self._anim.finished.connect(self._on_anim_finished)
        self._fading_out = False
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._fade_out)
        self._theme = get_theme("light")
        self.hide()

    def set_theme(self, theme: Dict[str, str]):
        self._theme = theme
        self.update()

    def show_message(self, message: str, duration_ms: int = 2100):
        self._text = message
        font = QFont("Malgun Gothic", 10, QFont.Weight.DemiBold)
        fm = QFontMetrics(font)
        tw = fm.horizontalAdvance(message)
        th = fm.height()
        self.resize(tw + 44, th + 20)
        self._reposition()
        self.raise_()
        self.show()
        self.update()

        self._fading_out = False
        self._anim.stop()
        self._anim.setStartValue(self._effect.opacity())
        self._anim.setEndValue(0.96)
        self._anim.start()
        self._hide_timer.start(duration_ms)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = r.height() * 0.5
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(self._theme["toast_bg"]))
        p.drawRoundedRect(r, radius, radius)
        font = QFont("Malgun Gothic", 10, QFont.Weight.DemiBold)
        p.setFont(font)
        p.setPen(QColor(self._theme["toast_fg"]))
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, self._text)
        p.end()

    def _fade_out(self):
        self._fading_out = True
        self._anim.stop()
        self._anim.setStartValue(self._effect.opacity())
        self._anim.setEndValue(0.0)
        self._anim.start()

    def _on_anim_finished(self):
        if self._fading_out:
            self.hide()

    def _reposition(self):
        if not self.parentWidget():
            return
        pw = self.parentWidget().width()
        ph = self.parentWidget().height()
        x = (pw - self.width()) // 2
        y = max(20, ph - self.height() - 48)
        self.move(x, y)


class DropOverlay(QWidget):
    """파일을 창 위로 드래그할 때 표시되는 반투명 오버레이."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._theme = get_theme("light")
        self.hide()

    def set_theme(self, theme: Dict[str, str]):
        self._theme = theme
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        is_dark = self._theme.get("is_dark") == "1"
        veil = QColor(12, 12, 14, 140) if is_dark else QColor(240, 240, 238, 175)
        p.fillRect(self.rect(), veil)

        pen = QPen(QColor(self._theme["border_strong"]), 1.5, Qt.PenStyle.DashLine)
        p.setPen(pen)
        r = self.rect().adjusted(16, 16, -16, -16)
        p.drawRoundedRect(r, 10, 10)

        badge = QRectF(
            self.width() * 0.5 - 160,
            self.height() * 0.5 - 30,
            320,
            60,
        )
        p.setPen(QPen(QColor(self._theme["border_strong"]), 1))
        p.setBrush(QColor(self._theme["bg_surface"]))
        p.drawRoundedRect(badge, 8, 8)

        font = QFont("Malgun Gothic", 11, QFont.Weight.DemiBold)
        p.setFont(font)
        p.setPen(QColor(self._theme["text"]))
        p.drawText(badge, Qt.AlignmentFlag.AlignCenter, "여기에 놓으면 PDF를 엽니다")
        p.end()


# ---------- 메인 윈도우 ----------

class MainWindow(QMainWindow):
    def __init__(self, initial_file: Optional[str] = None):
        super().__init__()
        self.setWindowTitle("PDF 텍스트 선택 뷰어")
        self.setWindowIcon(make_app_icon())
        self.resize(1260, 840)
        self.setMinimumSize(860, 560)
        self.setAcceptDrops(True)

        self._config = self._load_config()
        self._theme_name: str = self._config.get("theme", "light")
        self._theme = get_theme(self._theme_name)
        self._recent_files: List[str] = list(self._config.get("recent_files", []))

        self._doc: Optional[PdfDocumentModel] = None
        self._pool = QThreadPool.globalInstance()
        self._search_matches: List[SearchMatch] = []
        self._active_match_idx: int = -1
        self._text_panel_mode: str = "page"  # "page" or "all"
        self._updating_thumb_selection: bool = False
        self._total_lines_cached: Optional[int] = None
        self._no_text_pages_cached: int = 0

        self._search_debounce = QTimer(self)
        self._search_debounce.setSingleShot(True)
        self._search_debounce.setInterval(160)
        self._search_debounce.timeout.connect(self._execute_search)

        self._build_ui()
        self._setup_shortcuts()
        self._apply_theme(self._theme_name)
        self._set_doc_controls_enabled(False)
        self._rebuild_recent_list()

        if initial_file and os.path.isfile(initial_file):
            QTimer.singleShot(80, lambda: self.open_pdf(initial_file))

    # ---------- 설정 영속화 ----------

    def _load_config(self) -> dict:
        try:
            if CONFIG_PATH.is_file():
                return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
        return {}

    def _save_config(self):
        data = {
            "theme": self._theme_name,
            "recent_files": self._recent_files[:MAX_RECENT_FILES],
            "show_thumbs": self.btn_thumbs.isChecked(),
            "show_text_panel": self.btn_text_panel.isChecked(),
        }
        try:
            CONFIG_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _add_recent_file(self, path: str):
        norm = str(Path(path).resolve())
        self._recent_files = [p for p in self._recent_files if p.lower() != norm.lower()]
        self._recent_files.insert(0, norm)
        self._recent_files = self._recent_files[:MAX_RECENT_FILES]
        self._save_config()
        self._rebuild_recent_list()

    # ---------- UI 구성 ----------

    def _build_ui(self):
        central = QWidget(self)
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 1) 상단 통합 툴바
        root.addWidget(self._build_top_bar())

        # 2) 접이식 검색 바 (Ctrl+F)
        root.addWidget(self._build_find_bar())

        # 3) 메인 컨텐츠 스택 (0: 환영 화면, 1: PDF 뷰어)
        self.stack = QStackedWidget(self)
        self.stack.addWidget(self._build_welcome_page())
        self.stack.addWidget(self._build_viewer_workspace())
        root.addWidget(self.stack, 1)

        # 4) 하단 상태바
        root.addWidget(self._build_status_bar())

        # 5) 플로팅 토스트 & 드롭 오버레이
        self.toast = ToastWidget(central)
        self.drop_overlay = DropOverlay(central)

    def _make_sep(self) -> QFrame:
        sep = QFrame(self)
        sep.setObjectName("ToolbarSep")
        sep.setFrameShape(QFrame.Shape.VLine)
        return sep

    def _build_top_bar(self) -> QFrame:
        bar = QFrame(self)
        bar.setObjectName("TopBar")
        bar.setFixedHeight(44)
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(10, 4, 10, 4)
        lay.setSpacing(4)

        # 왼쪽: 열기 + 썸네일 토글
        self.btn_open = QPushButton(" 열기")
        self.btn_open.setToolTip("PDF 파일 열기 (Ctrl+O)")
        self.btn_open.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open.clicked.connect(self.choose_pdf_dialog)
        lay.addWidget(self.btn_open)

        self.btn_thumbs = QPushButton()
        self.btn_thumbs.setObjectName("IconBtn")
        self.btn_thumbs.setCheckable(True)
        self.btn_thumbs.setChecked(bool(self._config.get("show_thumbs", True)))
        self.btn_thumbs.setToolTip("페이지 썸네일 사이드바")
        self.btn_thumbs.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_thumbs.toggled.connect(self._toggle_thumbs)
        lay.addWidget(self.btn_thumbs)

        lay.addWidget(self._make_sep())

        # 페이지 이동
        self.btn_prev_page = QPushButton()
        self.btn_prev_page.setObjectName("IconBtn")
        self.btn_prev_page.setToolTip("이전 페이지 (PgUp)")
        self.btn_prev_page.clicked.connect(lambda: self._step_page(-1))
        lay.addWidget(self.btn_prev_page)

        self.page_input = QLineEdit("1")
        self.page_input.setObjectName("PageInput")
        self.page_input.setFixedWidth(44)
        self.page_input.setFixedHeight(26)
        self.page_input.setValidator(QIntValidator(1, 99999, self))
        self.page_input.returnPressed.connect(self._jump_to_input_page)
        lay.addWidget(self.page_input)

        self.lbl_page_total = QLabel("/ 0")
        self.lbl_page_total.setObjectName("MutedLabel")
        lay.addWidget(self.lbl_page_total)

        self.btn_next_page = QPushButton()
        self.btn_next_page.setObjectName("IconBtn")
        self.btn_next_page.setToolTip("다음 페이지 (PgDn)")
        self.btn_next_page.clicked.connect(lambda: self._step_page(1))
        lay.addWidget(self.btn_next_page)

        lay.addStretch(1)

        # 중앙: 확대/축소 + 맞춤
        self.btn_zoom_out = QPushButton()
        self.btn_zoom_out.setObjectName("IconBtn")
        self.btn_zoom_out.setToolTip("축소 (Ctrl+-)")
        self.btn_zoom_out.clicked.connect(lambda: self.pdf_scroll.canvas.set_zoom(self.pdf_scroll.canvas.zoom - 0.15))
        lay.addWidget(self.btn_zoom_out)

        self.btn_zoom_reset = QPushButton("100%")
        self.btn_zoom_reset.setObjectName("ZoomBtn")
        self.btn_zoom_reset.setFixedWidth(58)
        self.btn_zoom_reset.setToolTip("100% 원래 크기로 (Ctrl+0)")
        self.btn_zoom_reset.clicked.connect(lambda: self.pdf_scroll.canvas.set_zoom(1.0))
        lay.addWidget(self.btn_zoom_reset)

        self.btn_zoom_in = QPushButton()
        self.btn_zoom_in.setObjectName("IconBtn")
        self.btn_zoom_in.setToolTip("확대 (Ctrl++)")
        self.btn_zoom_in.clicked.connect(lambda: self.pdf_scroll.canvas.set_zoom(self.pdf_scroll.canvas.zoom + 0.15))
        lay.addWidget(self.btn_zoom_in)

        lay.addWidget(self._make_sep())

        self.btn_fit_width = QPushButton(" 폭 맞춤")
        self.btn_fit_width.setToolTip("창 너비에 페이지 맞추기")
        self.btn_fit_width.clicked.connect(lambda: self.pdf_scroll.canvas.fit_width())
        lay.addWidget(self.btn_fit_width)

        self.btn_fit_page = QPushButton(" 쪽 맞춤")
        self.btn_fit_page.setToolTip("한 페이지 전체가 보이도록 맞추기")
        self.btn_fit_page.clicked.connect(lambda: self.pdf_scroll.canvas.fit_page())
        lay.addWidget(self.btn_fit_page)

        lay.addStretch(1)

        # 오른쪽: 검색 + 전체 복사 + 내보내기 + 텍스트 패널 + 테마
        self.btn_find = QPushButton()
        self.btn_find.setObjectName("IconBtn")
        self.btn_find.setCheckable(True)
        self.btn_find.setToolTip("문서 내 텍스트 검색 (Ctrl+F)")
        self.btn_find.toggled.connect(self._toggle_find_bar)
        lay.addWidget(self.btn_find)

        self.btn_copy_all = QPushButton(" 전체 복사")
        self.btn_copy_all.setObjectName("PrimaryBtn")
        self.btn_copy_all.setToolTip("문서 전체 추출 텍스트 복사")
        self.btn_copy_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_copy_all.clicked.connect(self.copy_all_text)
        lay.addWidget(self.btn_copy_all)

        self.btn_export = QToolButton()
        self.btn_export.setObjectName("ExportBtn")
        self.btn_export.setText(" 내보내기")
        self.btn_export.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_export.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.btn_export.setToolTip("PDF / HTML / TXT 파일로 저장")
        self.btn_export.setCursor(Qt.CursorShape.PointingHandCursor)

        export_menu = QMenu(self)
        act_pdf = QAction("복사 제한 해제 PDF 저장 (.pdf)", self)
        act_pdf.triggered.connect(self.export_unlocked_pdf)
        export_menu.addAction(act_pdf)

        act_html = QAction("선택 가능 HTML 저장 (.html)", self)
        act_html.triggered.connect(self.export_html)
        export_menu.addAction(act_html)

        act_txt = QAction("순수 텍스트 저장 (.txt)", self)
        act_txt.triggered.connect(self.export_txt)
        export_menu.addAction(act_txt)
        self.btn_export.setMenu(export_menu)
        lay.addWidget(self.btn_export)

        lay.addWidget(self._make_sep())

        self.btn_text_panel = QPushButton()
        self.btn_text_panel.setObjectName("IconBtn")
        self.btn_text_panel.setCheckable(True)
        self.btn_text_panel.setChecked(bool(self._config.get("show_text_panel", False)))
        self.btn_text_panel.setToolTip("추출된 텍스트 사이드 패널")
        self.btn_text_panel.toggled.connect(self._toggle_text_panel)
        lay.addWidget(self.btn_text_panel)

        self.btn_theme = QPushButton()
        self.btn_theme.setObjectName("IconBtn")
        self.btn_theme.setToolTip("라이트 / 다크 테마 전환")
        self.btn_theme.clicked.connect(self._toggle_theme)
        lay.addWidget(self.btn_theme)

        return bar

    def _build_find_bar(self) -> QFrame:
        self.find_bar = QFrame(self)
        self.find_bar.setObjectName("FindBar")
        self.find_bar.setFixedHeight(44)
        lay = QHBoxLayout(self.find_bar)
        lay.setContentsMargins(14, 5, 14, 5)
        lay.setSpacing(6)

        lbl = QLabel("찾기")
        lbl.setObjectName("MutedLabel")
        lay.addWidget(lbl)

        self.find_input = QLineEdit()
        self.find_input.setPlaceholderText("검색어를 입력하세요… (Enter: 다음, Shift+Enter: 이전)")
        self.find_input.setMaximumWidth(340)
        self.find_input.textChanged.connect(lambda: self._search_debounce.start())
        self.find_input.installEventFilter(self)
        lay.addWidget(self.find_input, 1)

        self.btn_case = QPushButton("Aa")
        self.btn_case.setCheckable(True)
        self.btn_case.setFixedWidth(34)
        self.btn_case.setToolTip("대소문자 구분")
        self.btn_case.toggled.connect(self._execute_search)
        lay.addWidget(self.btn_case)

        self.lbl_find_count = QLabel("")
        self.lbl_find_count.setObjectName("MutedLabel")
        self.lbl_find_count.setMinimumWidth(72)
        self.lbl_find_count.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.lbl_find_count)

        self.btn_find_prev = QPushButton()
        self.btn_find_prev.setObjectName("IconBtn")
        self.btn_find_prev.setToolTip("이전 결과 (Shift+Enter)")
        self.btn_find_prev.clicked.connect(lambda: self._step_match(-1))
        lay.addWidget(self.btn_find_prev)

        self.btn_find_next = QPushButton()
        self.btn_find_next.setObjectName("IconBtn")
        self.btn_find_next.setToolTip("다음 결과 (Enter)")
        self.btn_find_next.clicked.connect(lambda: self._step_match(1))
        lay.addWidget(self.btn_find_next)

        lay.addStretch(1)

        self.btn_find_close = QPushButton()
        self.btn_find_close.setObjectName("IconBtn")
        self.btn_find_close.setToolTip("검색 닫기 (Esc)")
        self.btn_find_close.clicked.connect(self._close_find_bar)
        lay.addWidget(self.btn_find_close)

        self.find_bar.hide()
        return self.find_bar

    def _build_welcome_page(self) -> QWidget:
        page = QWidget(self)
        outer = QVBoxLayout(page)
        outer.setContentsMargins(32, 32, 32, 32)
        outer.setSpacing(18)
        outer.addStretch(2)

        # 정돈된 데스크톱 시작 카드 (과장된 점선/아이콘 배제)
        self.welcome_card = QFrame(page)
        self.welcome_card.setObjectName("WelcomeCard")
        self.welcome_card.setFixedWidth(560)
        self.welcome_card.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Minimum)

        card_lay = QVBoxLayout(self.welcome_card)
        card_lay.setContentsMargins(28, 26, 28, 22)
        card_lay.setSpacing(14)

        # 상단 타이틀 + 아이콘 행
        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        self.welcome_doc_icon = QLabel()
        self.welcome_doc_icon.setFixedSize(24, 24)
        hdr.addWidget(self.welcome_doc_icon)

        title = QLabel("PDF 문서 열기")
        title.setObjectName("WelcomeTitle")
        hdr.addWidget(title)
        hdr.addStretch(1)
        card_lay.addLayout(hdr)

        sub = QLabel(
            "복사·선택이 제한되거나 손상된 PDF의 텍스트를 직접 선택·복사합니다.\n"
            "파일을 이 창 위로 끌어다 놓거나 아래 버튼으로 선택하세요."
        )
        sub.setObjectName("WelcomeSub")
        sub.setWordWrap(True)
        card_lay.addWidget(sub)

        # 액션 행
        act_row = QHBoxLayout()
        act_row.setSpacing(10)
        btn_big_open = QPushButton(" PDF 파일 선택")
        btn_big_open.setObjectName("PrimaryBtn")
        btn_big_open.setFixedHeight(36)
        btn_big_open.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_big_open.clicked.connect(self.choose_pdf_dialog)
        self.btn_big_open = btn_big_open
        act_row.addWidget(btn_big_open)

        kbd_open = QLabel("Ctrl+O")
        kbd_open.setObjectName("KbdChip")
        kbd_open.setFixedHeight(22)
        act_row.addWidget(kbd_open, 0, Qt.AlignmentFlag.AlignVCenter)
        act_row.addStretch(1)
        card_lay.addLayout(act_row)

        # 구분선 + 단축키/로컬 안내
        hline = QFrame(self.welcome_card)
        hline.setObjectName("HLine")
        card_lay.addWidget(hline)

        meta_row = QHBoxLayout()
        meta_row.setSpacing(12)
        meta_left = QLabel("로컬에서만 처리 · 스캔 전용 PDF(OCR) 미지원")
        meta_left.setObjectName("WelcomeMeta")
        meta_row.addWidget(meta_left)
        meta_row.addStretch(1)
        meta_right = QLabel("Ctrl+F 검색  ·  Ctrl+C 복사")
        meta_right.setObjectName("WelcomeMeta")
        meta_row.addWidget(meta_right)
        card_lay.addLayout(meta_row)

        outer.addWidget(self.welcome_card, 0, Qt.AlignmentFlag.AlignHCenter)

        # 최근 문서 리스트
        self.recent_container = QWidget(page)
        self.recent_container.setFixedWidth(560)
        rec_lay = QVBoxLayout(self.recent_container)
        rec_lay.setContentsMargins(0, 4, 0, 0)
        rec_lay.setSpacing(6)

        rec_hdr = QHBoxLayout()
        rec_hdr.setContentsMargins(4, 0, 2, 0)
        lbl_rec = QLabel("최근 문서")
        lbl_rec.setObjectName("PanelTitle")
        rec_hdr.addWidget(lbl_rec)
        rec_hdr.addStretch(1)
        btn_clear_rec = QPushButton("목록 비우기")
        btn_clear_rec.setObjectName("GhostLinkBtn")
        btn_clear_rec.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_clear_rec.clicked.connect(self._clear_recent_files)
        rec_hdr.addWidget(btn_clear_rec)
        rec_lay.addLayout(rec_hdr)

        recent_wrap = QFrame(self.recent_container)
        recent_wrap.setObjectName("RecentWrap")
        self.recent_list_layout = QVBoxLayout(recent_wrap)
        self.recent_list_layout.setContentsMargins(6, 6, 6, 6)
        self.recent_list_layout.setSpacing(2)
        rec_lay.addWidget(recent_wrap)

        outer.addWidget(self.recent_container, 0, Qt.AlignmentFlag.AlignHCenter)
        outer.addStretch(3)
        return page

    def _build_viewer_workspace(self) -> QWidget:
        self.splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.splitter.setHandleWidth(1)

        # 왼쪽: 썸네일 패널
        self.thumb_panel = QFrame(self)
        self.thumb_panel.setObjectName("SidePanel")
        self.thumb_panel.setMinimumWidth(148)
        self.thumb_panel.setMaximumWidth(230)
        t_lay = QVBoxLayout(self.thumb_panel)
        t_lay.setContentsMargins(0, 0, 0, 0)
        t_lay.setSpacing(0)

        t_hdr = QFrame(self.thumb_panel)
        t_hdr.setObjectName("PanelHeader")
        t_hdr.setFixedHeight(38)
        th_lay = QHBoxLayout(t_hdr)
        th_lay.setContentsMargins(12, 0, 10, 0)
        lbl_th = QLabel("페이지")
        lbl_th.setObjectName("PanelTitle")
        th_lay.addWidget(lbl_th)
        th_lay.addStretch(1)
        self.lbl_thumb_count = QLabel("0p")
        self.lbl_thumb_count.setObjectName("MutedLabel")
        th_lay.addWidget(self.lbl_thumb_count)
        t_lay.addWidget(t_hdr)

        self.thumb_list = QListWidget(self.thumb_panel)
        self.thumb_list.setObjectName("ThumbList")
        self.thumb_list.setUniformItemSizes(True)
        self.thumb_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.thumb_delegate = _ThumbDelegate(self.thumb_list)
        self.thumb_list.setItemDelegate(self.thumb_delegate)
        self.thumb_list.currentRowChanged.connect(self._on_thumb_clicked)
        t_lay.addWidget(self.thumb_list, 1)

        self.splitter.addWidget(self.thumb_panel)

        # 중앙: PDF 캔버스 스크롤 영역
        self.pdf_scroll = PdfScrollArea(self)
        c = self.pdf_scroll.canvas
        c.selectionChanged.connect(self._on_selection_changed)
        c.textCopied.connect(self.show_toast)
        c.searchRequested.connect(self._search_from_selection)
        c.zoomChanged.connect(self._on_zoom_changed)
        c.currentPageChanged.connect(self._on_current_page_changed)
        self.splitter.addWidget(self.pdf_scroll)

        # 오른쪽: 추출 텍스트 패널
        self.text_panel = QFrame(self)
        self.text_panel.setObjectName("TextPanel")
        self.text_panel.setMinimumWidth(260)
        self.text_panel.setMaximumWidth(560)
        tp_lay = QVBoxLayout(self.text_panel)
        tp_lay.setContentsMargins(0, 0, 0, 0)
        tp_lay.setSpacing(0)

        tp_hdr = QFrame(self.text_panel)
        tp_hdr.setObjectName("PanelHeader")
        tp_hdr.setFixedHeight(42)
        tph_lay = QHBoxLayout(tp_hdr)
        tph_lay.setContentsMargins(12, 4, 8, 4)
        tph_lay.setSpacing(6)

        lbl_tp = QLabel("추출 텍스트")
        lbl_tp.setObjectName("PanelTitle")
        tph_lay.addWidget(lbl_tp)

        seg_wrap = QFrame(tp_hdr)
        seg_wrap.setObjectName("SegmentWrap")
        seg_lay = QHBoxLayout(seg_wrap)
        seg_lay.setContentsMargins(2, 2, 2, 2)
        seg_lay.setSpacing(2)

        self.btn_mode_page = QPushButton("현재 쪽")
        self.btn_mode_page.setObjectName("SegmentBtn")
        self.btn_mode_page.setCheckable(True)
        self.btn_mode_page.setChecked(True)
        self.btn_mode_page.clicked.connect(lambda: self._set_text_panel_mode("page"))

        self.btn_mode_all = QPushButton("전체")
        self.btn_mode_all.setObjectName("SegmentBtn")
        self.btn_mode_all.setCheckable(True)
        self.btn_mode_all.clicked.connect(lambda: self._set_text_panel_mode("all"))

        seg_lay.addWidget(self.btn_mode_page)
        seg_lay.addWidget(self.btn_mode_all)
        tph_lay.addWidget(seg_wrap)
        tph_lay.addStretch(1)

        self.btn_panel_copy = QPushButton()
        self.btn_panel_copy.setObjectName("IconBtn")
        self.btn_panel_copy.setToolTip("패널 텍스트 복사")
        self.btn_panel_copy.clicked.connect(self._copy_panel_text)
        tph_lay.addWidget(self.btn_panel_copy)

        tp_lay.addWidget(tp_hdr)

        self.text_edit = QPlainTextEdit(self.text_panel)
        self.text_edit.setReadOnly(True)
        self.text_edit.setPlaceholderText("이 페이지에 추출된 텍스트가 없습니다.")
        tp_lay.addWidget(self.text_edit, 1)

        self.splitter.addWidget(self.text_panel)

        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setStretchFactor(2, 0)
        self.splitter.setSizes([170, 820, 340])

        self.thumb_panel.setVisible(self.btn_thumbs.isChecked())
        self.text_panel.setVisible(self.btn_text_panel.isChecked())
        return self.splitter

    def _build_status_bar(self) -> QFrame:
        bar = QFrame(self)
        bar.setObjectName("StatusBarFrame")
        bar.setFixedHeight(28)
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(12, 0, 12, 0)
        lay.setSpacing(10)

        self.lbl_status_file = QLabel("준비됨")
        self.lbl_status_file.setObjectName("MutedLabel")
        lay.addWidget(self.lbl_status_file)

        self.badge_container = QHBoxLayout()
        self.badge_container.setSpacing(6)
        lay.addLayout(self.badge_container)

        lay.addStretch(1)

        self.lbl_status_sel = QLabel("")
        self.lbl_status_sel.setObjectName("MutedLabel")
        lay.addWidget(self.lbl_status_sel)

        self.lbl_status_hint = QLabel("드래그 선택 · Ctrl+C · Ctrl+F · Ctrl+휠 확대")
        self.lbl_status_hint.setObjectName("SubtleLabel")
        lay.addWidget(self.lbl_status_hint)

        return bar

    def _setup_shortcuts(self):
        QShortcut(QKeySequence("Ctrl+O"), self, self.choose_pdf_dialog)
        QShortcut(QKeySequence("Ctrl+F"), self, self._open_find_bar)
        QShortcut(QKeySequence("Ctrl++"), self, lambda: self.pdf_scroll.canvas.set_zoom(self.pdf_scroll.canvas.zoom + 0.15))
        QShortcut(QKeySequence("Ctrl+="), self, lambda: self.pdf_scroll.canvas.set_zoom(self.pdf_scroll.canvas.zoom + 0.15))
        QShortcut(QKeySequence("Ctrl+-"), self, lambda: self.pdf_scroll.canvas.set_zoom(self.pdf_scroll.canvas.zoom - 0.15))
        QShortcut(QKeySequence("Ctrl+0"), self, lambda: self.pdf_scroll.canvas.set_zoom(1.0))
        QShortcut(QKeySequence("PgUp"), self, lambda: self._step_page(-1))
        QShortcut(QKeySequence("PgDown"), self, lambda: self._step_page(1))
        QShortcut(QKeySequence("Escape"), self, self._on_escape)

    # ---------- 테마 & 아이콘 ----------

    def _apply_theme(self, name: str):
        self._theme_name = name
        self._theme = get_theme(name)
        self.setStyleSheet(build_stylesheet(self._theme))
        self.pdf_scroll.canvas.set_theme(self._theme)
        self.thumb_delegate.set_theme(self._theme)
        self.toast.set_theme(self._theme)
        self.drop_overlay.set_theme(self._theme)

        ic = self._theme["text"]
        muted = self._theme["text_muted"]
        pri_fg = self._theme["primary_text"]

        self.welcome_doc_icon.setPixmap(make_icon("file_pdf", muted, 20).pixmap(20, 20))
        self.btn_open.setIcon(make_icon("open", ic))
        self.btn_big_open.setIcon(make_icon("open", pri_fg))
        self.btn_thumbs.setIcon(make_icon("sidebar_left", ic))
        self.btn_prev_page.setIcon(make_icon("prev", ic))
        self.btn_next_page.setIcon(make_icon("next", ic))
        self.btn_zoom_out.setIcon(make_icon("zoom_out", ic))
        self.btn_zoom_in.setIcon(make_icon("zoom_in", ic))
        self.btn_fit_width.setIcon(make_icon("fit_width", ic))
        self.btn_fit_page.setIcon(make_icon("fit_page", ic))
        self.btn_find.setIcon(make_icon("search", ic))
        self.btn_copy_all.setIcon(make_icon("copy", pri_fg))
        self.btn_export.setIcon(make_icon("export", ic))
        self.btn_text_panel.setIcon(make_icon("sidebar_right", ic))
        self.btn_panel_copy.setIcon(make_icon("copy", ic))
        self.btn_find_prev.setIcon(make_icon("up", ic))
        self.btn_find_next.setIcon(make_icon("down", ic))
        self.btn_find_close.setIcon(make_icon("close", ic))
        self.btn_theme.setIcon(make_icon("sun" if name == "dark" else "moon", ic))

        self._rebuild_recent_list()
        self.thumb_list.viewport().update()
        self._sync_native_titlebar()

    def _sync_native_titlebar(self):
        try:
            hwnd = int(self.winId())
            apply_windows_titlebar_theme(hwnd, self._theme)
        except Exception:
            pass

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_native_titlebar()

    def _toggle_theme(self):
        self._apply_theme("dark" if self._theme_name == "light" else "light")
        self._save_config()

    # ---------- 최근 파일 UI ----------

    def _rebuild_recent_list(self):
        while self.recent_list_layout.count():
            item = self.recent_list_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()

        existing = [p for p in self._recent_files if os.path.isfile(p)]
        self.recent_container.setVisible(bool(existing))
        ic = self._theme["text_muted"]

        for path in existing:
            p = Path(path)
            parent_str = str(p.parent)
            if len(parent_str) > 36:
                parent_str = "…" + parent_str[-35:]

            btn = QPushButton()
            btn.setObjectName("RecentRowBtn")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(path)
            btn.setFixedHeight(34)

            row_lay = QHBoxLayout(btn)
            row_lay.setContentsMargins(10, 0, 10, 0)
            row_lay.setSpacing(8)

            ico_lbl = QLabel()
            ico_lbl.setPixmap(make_icon("file_pdf", ic, 14).pixmap(14, 14))
            ico_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            row_lay.addWidget(ico_lbl)

            name_lbl = QLabel(p.name)
            name_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            row_lay.addWidget(name_lbl)

            row_lay.addStretch(1)

            dir_lbl = QLabel(parent_str)
            dir_lbl.setObjectName("SubtleLabel")
            dir_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            row_lay.addWidget(dir_lbl)

            btn.clicked.connect(lambda checked=False, fp=path: self.open_pdf(fp))
            self.recent_list_layout.addWidget(btn)

    def _clear_recent_files(self):
        self._recent_files.clear()
        self._save_config()
        self._rebuild_recent_list()

    # ---------- 문서 열기 / 닫기 ----------

    def choose_pdf_dialog(self):
        start_dir = ""
        if self._doc and self._doc.file_path:
            start_dir = str(Path(self._doc.file_path).parent)
        elif self._recent_files:
            start_dir = str(Path(self._recent_files[0]).parent)

        path, _ = QFileDialog.getOpenFileName(
            self,
            "PDF 파일 선택",
            start_dir,
            "PDF 파일 (*.pdf);;모든 파일 (*.*)",
        )
        if path:
            self.open_pdf(path)

    def open_pdf(self, path: str):
        password = ""
        while True:
            try:
                new_doc = open_pdf_file(path, password=password)
                break
            except PdfLoadError as e:
                if e.needs_password:
                    msg = (
                        "비밀번호가 올바르지 않습니다. 다시 입력해 주세요:"
                        if password
                        else f"'{Path(path).name}' 파일의 열기 비밀번호를 입력하세요:"
                    )
                    pwd, ok = QInputDialog.getText(
                        self,
                        "비밀번호 입력",
                        msg,
                        QLineEdit.EchoMode.Password,
                    )
                    if not ok:
                        return
                    password = pwd
                    continue
                QMessageBox.warning(self, "PDF 열기 실패", str(e))
                return
            except Exception as e:
                QMessageBox.warning(self, "PDF 열기 실패", f"예기치 않은 오류가 발생했습니다:\n{e}")
                return

        # 이전 문서 정리
        if self._doc is not None:
            self._doc.close()

        self._doc = new_doc
        self._total_lines_cached = None
        self._no_text_pages_cached = 0
        self._search_matches.clear()
        self._active_match_idx = -1
        self.lbl_find_count.setText("")

        self.setWindowTitle(f"{new_doc.name} — PDF 텍스트 선택 뷰어")
        self.stack.setCurrentIndex(1)
        self._set_doc_controls_enabled(True)
        self._add_recent_file(path)

        # 캔버스 및 썸네일 초기화
        self.pdf_scroll.canvas.set_document(new_doc)
        self.page_input.setText("1")
        self.lbl_page_total.setText(f"/ {new_doc.page_count}")
        self.lbl_thumb_count.setText(f"{new_doc.page_count}p")
        self._populate_thumbnails(new_doc)

        # 첫 페이지 텍스트 패널 즉시 갱신
        self._refresh_text_panel()
        self._refresh_status_bar()

        # 창 폭에 맞게 초기 보기 자동 조정 (큰 화면에서 보기 좋게 1.0~1.25 사이로)
        QTimer.singleShot(30, self._fit_initial_zoom)

        # 백그라운드 전체 텍스트 인덱싱 시작
        idx_worker = _IndexWorker(new_doc)
        idx_worker.signals.finished.connect(self._on_index_finished)
        self._pool.start(idx_worker)

        if new_doc.repair_notes:
            self.show_toast(new_doc.note_summary, 2800)

    def _fit_initial_zoom(self):
        if not self._doc:
            return
        vp_w = self.pdf_scroll.viewport().width() - 64
        pw = max(1.0, self._doc.page_sizes[0][0])
        ideal = min(1.35, max(0.85, vp_w / pw))
        self.pdf_scroll.canvas.set_zoom(ideal)

    def _populate_thumbnails(self, doc: PdfDocumentModel):
        self._updating_thumb_selection = True
        self.thumb_list.clear()
        for i in range(doc.page_count):
            item = QListWidgetItem()
            item.setData(THUMB_ROLE_PAGE, i)
            self.thumb_list.addItem(item)
        if doc.page_count > 0:
            self.thumb_list.setCurrentRow(0)
        self._updating_thumb_selection = False

        # 비동기 썸네일 렌더링 (앞부분 우선)
        for i in range(doc.page_count):
            w = _ThumbWorker(doc, i)
            w.signals.ready.connect(self._on_thumb_ready)
            self._pool.start(w)

    def _on_thumb_ready(self, doc_uid: str, page_index: int, img: QImage):
        if not self._doc or self._doc.uid != doc_uid:
            return
        item = self.thumb_list.item(page_index)
        if item is not None:
            item.setData(THUMB_ROLE_PIXMAP, QPixmap.fromImage(img))
            self.thumb_list.viewport().update()

    def _on_index_finished(self, doc_uid: str, total_lines: int, no_text_pages: int):
        if not self._doc or self._doc.uid != doc_uid:
            return
        self._total_lines_cached = total_lines
        self._no_text_pages_cached = no_text_pages
        self._refresh_status_bar()
        if self._text_panel_mode == "all" and self.text_panel.isVisible():
            self._refresh_text_panel()
        if self.find_bar.isVisible() and self.find_input.text().strip():
            self._execute_search()

    def _set_doc_controls_enabled(self, on: bool):
        for w in (
            self.btn_prev_page,
            self.page_input,
            self.btn_next_page,
            self.btn_zoom_out,
            self.btn_zoom_reset,
            self.btn_zoom_in,
            self.btn_fit_width,
            self.btn_fit_page,
            self.btn_find,
            self.btn_copy_all,
            self.btn_export,
        ):
            w.setEnabled(on)

    # ---------- 상태바 ----------

    def _refresh_status_bar(self):
        while self.badge_container.count():
            it = self.badge_container.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

        if not self._doc:
            self.lbl_status_file.setText("준비됨 — PDF 파일을 열거나 창으로 끌어다 놓으세요")
            return

        line_str = f" · 텍스트 {self._total_lines_cached:,}줄" if self._total_lines_cached is not None else " · 텍스트 분석 중…"
        self.lbl_status_file.setText(f"{self._doc.name}  ({self._doc.page_count}페이지{line_str})")

        if self._doc.copy_restricted or self._doc.is_encrypted:
            b = QLabel("복사 제한 해제됨")
            b.setObjectName("BadgeOk")
            self.badge_container.addWidget(b)

        if self._doc.repair_notes:
            b = QLabel("헤더 자동 복구")
            b.setObjectName("BadgeOk")
            b.setToolTip(self._doc.note_summary)
            self.badge_container.addWidget(b)

        if self._no_text_pages_cached > 0:
            b = QLabel(f"텍스트 없는 쪽 {self._no_text_pages_cached}개")
            b.setObjectName("BadgeWarn")
            b.setToolTip("텍스트 레이어가 없는 이미지/스캔 페이지입니다 (OCR 미지원)")
            self.badge_container.addWidget(b)

    # ---------- 페이지 / 줌 / 사이드바 ----------

    def _on_thumb_clicked(self, row: int):
        if self._updating_thumb_selection or row < 0:
            return
        self.pdf_scroll.canvas.scroll_to_page(row)

    def _on_current_page_changed(self, page_index: int):
        if not self._doc:
            return
        self.page_input.setText(str(page_index + 1))
        self._updating_thumb_selection = True
        if 0 <= page_index < self.thumb_list.count():
            self.thumb_list.setCurrentRow(page_index)
        self._updating_thumb_selection = False
        if self._text_panel_mode == "page" and self.text_panel.isVisible():
            self._refresh_text_panel()

    def _step_page(self, delta: int):
        if not self._doc:
            return
        target = max(0, min(self._doc.page_count - 1, self.pdf_scroll.canvas.current_page + delta))
        self.pdf_scroll.canvas.scroll_to_page(target)

    def _jump_to_input_page(self):
        if not self._doc:
            return
        try:
            num = int(self.page_input.text())
        except ValueError:
            return
        target = max(0, min(self._doc.page_count - 1, num - 1))
        self.page_input.setText(str(target + 1))
        self.pdf_scroll.canvas.scroll_to_page(target)
        self.pdf_scroll.canvas.setFocus()

    def _on_zoom_changed(self, zoom: float):
        self.btn_zoom_reset.setText(f"{int(round(zoom * 100))}%")

    def _on_selection_changed(self, char_count: int):
        self.lbl_status_sel.setText(f"선택됨: {char_count:,}자" if char_count > 0 else "")

    def _toggle_thumbs(self, checked: bool):
        self.thumb_panel.setVisible(checked)
        self._save_config()

    def _toggle_text_panel(self, checked: bool):
        self.text_panel.setVisible(checked)
        if checked:
            self._refresh_text_panel()
        self._save_config()

    def _set_text_panel_mode(self, mode: str):
        self._text_panel_mode = mode
        self.btn_mode_page.setChecked(mode == "page")
        self.btn_mode_all.setChecked(mode == "all")
        self._refresh_text_panel()

    def _refresh_text_panel(self):
        if not self._doc:
            self.text_edit.clear()
            return
        if self._text_panel_mode == "page":
            lo = self._doc.get_page_layout(self.pdf_scroll.canvas.current_page)
            self.text_edit.setPlainText(lo.text)
        else:
            self.text_edit.setPlainText(self._doc.get_full_plain_text())

    def _copy_panel_text(self):
        txt = self.text_edit.toPlainText()
        if not txt:
            self.show_toast("복사할 텍스트가 없습니다")
            return
        QGuiApplication.clipboard().setText(txt)
        label = "현재 페이지" if self._text_panel_mode == "page" else "전체 문서"
        self.show_toast(f"{label} 텍스트 {len(txt):,}자를 복사했습니다")

    def copy_all_text(self):
        if not self._doc:
            return
        txt = self._doc.get_full_plain_text()
        if not txt:
            self.show_toast("이 PDF에는 추출할 텍스트 레이어가 없습니다")
            return
        QGuiApplication.clipboard().setText(txt)
        self.show_toast(f"전체 텍스트 {len(txt):,}자를 복사했습니다")

    # ---------- 검색 (Ctrl+F) ----------

    def _open_find_bar(self):
        if not self._doc:
            return
        self.btn_find.setChecked(True)
        self.find_bar.show()
        self.find_input.setFocus()
        self.find_input.selectAll()

    def _toggle_find_bar(self, checked: bool):
        if checked and self._doc:
            self.find_bar.show()
            self.find_input.setFocus()
            self.find_input.selectAll()
        else:
            self._close_find_bar()

    def _close_find_bar(self):
        self.btn_find.setChecked(False)
        self.find_bar.hide()
        self._search_matches.clear()
        self._active_match_idx = -1
        self.lbl_find_count.setText("")
        self.pdf_scroll.canvas.set_search_matches([], -1)
        self.pdf_scroll.canvas.setFocus()

    def _search_from_selection(self, query: str):
        self._open_find_bar()
        self.find_input.setText(query)
        self._execute_search()

    def _execute_search(self):
        if not self._doc:
            return
        q = self.find_input.text().strip()
        if not q:
            self._search_matches.clear()
            self._active_match_idx = -1
            self.lbl_find_count.setText("")
            self.pdf_scroll.canvas.set_search_matches([], -1)
            return

        matches = self._doc.search(q, case_sensitive=self.btn_case.isChecked())
        self._search_matches = matches
        if matches:
            # 현재 보고 있는 페이지 이후 첫 매치를 우선 선택
            cur_p = self.pdf_scroll.canvas.current_page
            first_idx = 0
            for i, m in enumerate(matches):
                if m.page_index >= cur_p:
                    first_idx = i
                    break
            self._active_match_idx = first_idx
            self.lbl_find_count.setText(f"{first_idx + 1} / {len(matches)}")
            self.pdf_scroll.canvas.set_search_matches(matches, first_idx)
        else:
            self._active_match_idx = -1
            self.lbl_find_count.setText("결과 없음")
            self.pdf_scroll.canvas.set_search_matches([], -1)

    def _step_match(self, delta: int):
        if not self._search_matches:
            return
        self._active_match_idx = (self._active_match_idx + delta) % len(self._search_matches)
        self.lbl_find_count.setText(f"{self._active_match_idx + 1} / {len(self._search_matches)}")
        self.pdf_scroll.canvas.set_active_match(self._search_matches, self._active_match_idx)

    def _on_escape(self):
        if self.find_bar.isVisible():
            self._close_find_bar()
        else:
            self.pdf_scroll.canvas.clear_selection()

    # ---------- 내보내기 ----------

    def _default_export_dir(self) -> Path:
        if self._doc and self._doc.file_path:
            return Path(self._doc.file_path).parent
        return Path.home() / "Desktop"

    def export_unlocked_pdf(self):
        if not self._doc:
            return
        stem = Path(self._doc.name).stem
        default_path = str(self._default_export_dir() / f"{stem}_선택가능.pdf")
        dest, _ = QFileDialog.getSaveFileName(self, "복사 제한 해제 PDF 저장", default_path, "PDF 파일 (*.pdf)")
        if not dest:
            return
        try:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            self._doc.export_unlocked_pdf(dest)
            self.show_toast(f"PDF 저장 완료: {Path(dest).name}", 2500)
        except Exception as e:
            QMessageBox.warning(self, "PDF 저장 실패", str(e))
        finally:
            QApplication.restoreOverrideCursor()

    def export_html(self):
        if not self._doc:
            return
        stem = Path(self._doc.name).stem
        default_path = str(self._default_export_dir() / f"{stem}_텍스트뷰어.html")
        dest, _ = QFileDialog.getSaveFileName(self, "선택 가능 HTML 저장", default_path, "HTML 파일 (*.html)")
        if not dest:
            return
        try:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            self._doc.export_selectable_html(dest)
            self.show_toast(f"HTML 저장 완료: {Path(dest).name}", 2500)
        except Exception as e:
            QMessageBox.warning(self, "HTML 저장 실패", str(e))
        finally:
            QApplication.restoreOverrideCursor()

    def export_txt(self):
        if not self._doc:
            return
        stem = Path(self._doc.name).stem
        default_path = str(self._default_export_dir() / f"{stem}_텍스트.txt")
        dest, _ = QFileDialog.getSaveFileName(self, "순수 텍스트 저장", default_path, "텍스트 파일 (*.txt)")
        if not dest:
            return
        try:
            self._doc.export_plain_text(dest)
            self.show_toast(f"TXT 저장 완료: {Path(dest).name}", 2500)
        except Exception as e:
            QMessageBox.warning(self, "TXT 저장 실패", str(e))

    # ---------- 토스트 / 드래그앤드롭 / 이벤트 ----------

    def show_toast(self, message: str, duration_ms: int = 2100):
        self.toast.show_message(message, duration_ms)

    def eventFilter(self, obj, event):
        if obj is self.find_input and event.type() == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                    self._step_match(-1)
                else:
                    self._step_match(1)
                return True
            if event.key() == Qt.Key.Key_Escape:
                self._close_find_bar()
                return True
        return super().eventFilter(obj, event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "drop_overlay") and self.centralWidget():
            self.drop_overlay.setGeometry(self.centralWidget().rect())
        if hasattr(self, "toast") and self.toast.isVisible():
            self.toast._reposition()

    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                if url.isLocalFile() and url.toLocalFile().lower().endswith(".pdf"):
                    event.acceptProposedAction()
                    self.drop_overlay.setGeometry(self.centralWidget().rect())
                    self.drop_overlay.raise_()
                    self.drop_overlay.show()
                    return
        event.ignore()

    def dragLeaveEvent(self, event):
        self.drop_overlay.hide()
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent):
        self.drop_overlay.hide()
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                if url.isLocalFile() and url.toLocalFile().lower().endswith(".pdf"):
                    event.acceptProposedAction()
                    self.open_pdf(url.toLocalFile())
                    return
        event.ignore()

    def closeEvent(self, event):
        self._save_config()
        if self._doc is not None:
            self._doc.close()
            self._doc = None
        super().closeEvent(event)


def main():
    # Windows 작업표시줄에서 python.exe 기본 아이콘 대신 앱 고유 아이콘을 표시하도록 AppUserModelID 지정
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("PDFTextViewer.Desktop.App.1")
        except Exception:
            pass

    # Windows HiDPI 선명도 활성화
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setApplicationName("PDF 텍스트 선택 뷰어")
    app_icon = make_app_icon()
    app.setWindowIcon(app_icon)

    initial_file = sys.argv[1] if len(sys.argv) > 1 else None
    win = MainWindow(initial_file=initial_file)
    win.setWindowIcon(app_icon)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
