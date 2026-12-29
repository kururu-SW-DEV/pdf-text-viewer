# -*- coding: utf-8 -*-
"""
HiDPI 지원 연속 스크롤 PDF 캔버스 위젯.

- 가시 영역 + 인접 페이지 비동기 백그라운드 렌더링 (대용량 PDF도 즉시 반응)
- 정확한 문자 단위 마우스 드래그 텍스트 선택 (줄/페이지 간 연속 선택 지원)
- 더블클릭 단어 선택, 트리플클릭 줄 선택, Ctrl+C 복사, Ctrl+A 전체 선택
- 검색 하이라이트 및 자동 스크롤
- Ctrl+마우스 휠 부드러운 확대/축소
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from PySide6.QtCore import (
    QObject,
    QPoint,
    QPointF,
    QRectF,
    QRunnable,
    Qt,
    QThreadPool,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QWheelEvent,
)
from PySide6.QtWidgets import QMenu, QScrollArea, QWidget

from pdf_engine import PdfDocumentModel, SearchMatch
from ui_theme import LIGHT_THEME


@dataclass(slots=True)
class _PageSlot:
    index: int
    pdf_w: float
    pdf_h: float
    y_top: float
    disp_w: float
    disp_h: float


class _RenderSignals(QObject):
    finished = Signal(str, int, int, QImage)  # doc_uid, generation, page_index, image


class _PageRenderTask(QRunnable):
    def __init__(self, doc: PdfDocumentModel, doc_uid: str, generation: int, page_index: int, render_scale: float):
        super().__init__()
        self.doc = doc
        self.doc_uid = doc_uid
        self.generation = generation
        self.page_index = page_index
        self.render_scale = render_scale
        self.signals = _RenderSignals()

    def run(self):
        raw, w, h, stride = self.doc.render_page_rgb(self.page_index, self.render_scale)
        if not raw or w <= 0 or h <= 0:
            return
        # bytes 버퍼 수명 안전 보장을 위해 .copy() 호출
        img = QImage(raw, w, h, stride, QImage.Format.Format_RGB888).copy()
        self.signals.finished.emit(self.doc_uid, self.generation, self.page_index, img)


class PdfCanvasWidget(QWidget):
    """연속 페이지 렌더링 및 직접 텍스트 선택을 담당하는 캔버스 위젯."""

    selectionChanged = Signal(int)        # 선택된 문자 수
    textCopied = Signal(str)              # 복사 알림 메시지
    searchRequested = Signal(str)         # 컨텍스트 메뉴 '선택한 텍스트 검색'
    zoomChanged = Signal(float)           # 현재 줌 배율
    currentPageChanged = Signal(int)      # 현재 화면 중앙 기준 페이지 인덱스 (0-based)

    PAGE_GAP = 22
    PAD_V = 26
    PAD_H = 28

    def __init__(self, scroll_area: QScrollArea, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._scroll = scroll_area
        self._doc: Optional[PdfDocumentModel] = None
        self._theme: Dict[str, str] = LIGHT_THEME
        self._zoom: float = 1.0
        self._slots: List[_PageSlot] = []
        self._pixmaps: Dict[int, QPixmap] = {}
        self._pixmap_scales: Dict[int, int] = {}
        self._pending: set[Tuple[int, int]] = set()
        self._generation: int = 0
        self._pool = QThreadPool.globalInstance()

        # 텍스트 선택 상태 (inclusive (page_idx, char_idx))
        self._anchor: Optional[Tuple[int, int]] = None
        self._focus: Optional[Tuple[int, int]] = None
        self._dragging: bool = False
        self._click_count: int = 0
        self._last_click_pos: QPointF = QPointF()
        self._click_timer = QTimer(self)
        self._click_timer.setSingleShot(True)
        self._click_timer.setInterval(420)
        self._click_timer.timeout.connect(self._reset_click_count)

        # 드래그 중 가장자리 자동 스크롤
        self._auto_scroll_timer = QTimer(self)
        self._auto_scroll_timer.setInterval(25)
        self._auto_scroll_timer.timeout.connect(self._on_auto_scroll)
        self._last_drag_global_pos: Optional[QPoint] = None

        # 검색 하이라이트
        self._matches_by_page: Dict[int, List[Tuple[int, SearchMatch]]] = {}
        self._active_match_idx: int = -1

        self._current_page: int = 0

        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._open_context_menu)

    # ---------- 공개 API ----------

    def set_theme(self, theme: Dict[str, str]):
        self._theme = theme
        self.update()

    def set_document(self, doc: Optional[PdfDocumentModel]):
        self._doc = doc
        self._generation += 1
        self._pixmaps.clear()
        self._pixmap_scales.clear()
        self._pending.clear()
        self._matches_by_page.clear()
        self._active_match_idx = -1
        self._anchor = None
        self._focus = None
        self._dragging = False
        self._current_page = 0
        self._zoom = 1.0
        self._rebuild_layout()
        self.selectionChanged.emit(0)
        self.zoomChanged.emit(self._zoom)
        self.currentPageChanged.emit(0)
        self.update()

    @property
    def zoom(self) -> float:
        return self._zoom

    @property
    def current_page(self) -> int:
        return self._current_page

    def set_zoom(self, new_zoom: float, anchor_viewport_pos: Optional[QPointF] = None):
        if not self._doc:
            return
        clamped = max(0.35, min(4.0, round(new_zoom, 3)))
        if abs(clamped - self._zoom) < 1e-4:
            return

        # 줌 전 스크롤 기준 비율 유지
        vbar = self._scroll.verticalScrollBar()
        hbar = self._scroll.horizontalScrollBar()
        old_w = max(1, self.width())
        old_h = max(1, self.height())
        if anchor_viewport_pos is not None:
            rel_x = (hbar.value() + anchor_viewport_pos.x()) / old_w
            rel_y = (vbar.value() + anchor_viewport_pos.y()) / old_h
        else:
            vp = self._scroll.viewport()
            rel_x = (hbar.value() + vp.width() * 0.5) / old_w
            rel_y = (vbar.value() + vp.height() * 0.5) / old_h

        self._zoom = clamped
        self._generation += 1
        self._pending.clear()
        self._rebuild_layout()

        if anchor_viewport_pos is not None:
            hbar.setValue(int(rel_x * self.width() - anchor_viewport_pos.x()))
            vbar.setValue(int(rel_y * self.height() - anchor_viewport_pos.y()))
        else:
            vp = self._scroll.viewport()
            hbar.setValue(int(rel_x * self.width() - vp.width() * 0.5))
            vbar.setValue(int(rel_y * self.height() - vp.height() * 0.5))

        self.zoomChanged.emit(self._zoom)
        self.update()

    def fit_width(self):
        if not self._doc or not self._slots:
            return
        vp_w = max(200, self._scroll.viewport().width() - self.PAD_H * 2 - 12)
        slot = self._slots[min(self._current_page, len(self._slots) - 1)]
        self.set_zoom(vp_w / max(1.0, slot.pdf_w))

    def fit_page(self):
        if not self._doc or not self._slots:
            return
        vp = self._scroll.viewport()
        vp_w = max(200, vp.width() - self.PAD_H * 2 - 12)
        vp_h = max(200, vp.height() - self.PAD_V * 2)
        slot = self._slots[min(self._current_page, len(self._slots) - 1)]
        scale = min(vp_w / max(1.0, slot.pdf_w), vp_h / max(1.0, slot.pdf_h))
        self.set_zoom(scale)

    def scroll_to_page(self, page_index: int):
        if not self._slots:
            return
        idx = max(0, min(len(self._slots) - 1, page_index))
        slot = self._slots[idx]
        self._scroll.verticalScrollBar().setValue(max(0, int(slot.y_top - 14)))
        if idx != self._current_page:
            self._current_page = idx
            self.currentPageChanged.emit(idx)

    def set_search_matches(self, matches: List[SearchMatch], active_index: int):
        self._matches_by_page.clear()
        for idx, m in enumerate(matches):
            self._matches_by_page.setdefault(m.page_index, []).append((idx, m))
        self._active_match_idx = active_index
        if 0 <= active_index < len(matches):
            self.scroll_to_match(matches[active_index])
        self.update()

    def set_active_match(self, matches: List[SearchMatch], active_index: int):
        self._active_match_idx = active_index
        if 0 <= active_index < len(matches):
            self.scroll_to_match(matches[active_index])
        self.update()

    def scroll_to_match(self, match: SearchMatch):
        if not (0 <= match.page_index < len(self._slots)) or not match.rects:
            return
        slot = self._slots[match.page_index]
        rx0, ry0, rx1, ry1 = match.rects[0]
        target_y = slot.y_top + ry0 * self._zoom
        vp_h = self._scroll.viewport().height()
        self._scroll.verticalScrollBar().setValue(max(0, int(target_y - vp_h * 0.35)))

    def has_selection(self) -> bool:
        return self._anchor is not None and self._focus is not None

    def get_normalized_selection(self) -> Optional[Tuple[Tuple[int, int], Tuple[int, int]]]:
        if self._anchor is None or self._focus is None:
            return None
        if self._anchor <= self._focus:
            return self._anchor, self._focus
        return self._focus, self._anchor

    def get_selected_text(self) -> str:
        sel = self.get_normalized_selection()
        if not sel or not self._doc:
            return ""
        return self._doc.get_selected_text(sel[0], sel[1])

    def clear_selection(self):
        if self._anchor is not None or self._focus is not None:
            self._anchor = None
            self._focus = None
            self.selectionChanged.emit(0)
            self.update()

    def select_all(self):
        if not self._doc:
            return
        first_pos: Optional[Tuple[int, int]] = None
        last_pos: Optional[Tuple[int, int]] = None
        for pno in range(self._doc.page_count):
            lo = self._doc.get_page_layout(pno)
            if lo.chars:
                if first_pos is None:
                    first_pos = (pno, 0)
                last_pos = (pno, len(lo.chars) - 1)
        if first_pos is not None and last_pos is not None:
            self._anchor = first_pos
            self._focus = last_pos
            self._emit_selection_len()
            self.update()

    def copy_selection(self) -> bool:
        txt = self.get_selected_text()
        if not txt:
            return False
        QGuiApplication.clipboard().setText(txt)
        self.textCopied.emit(f"선택한 텍스트 {len(txt):,}자를 복사했습니다")
        return True

    def copy_current_page(self):
        if not self._doc:
            return
        lo = self._doc.get_page_layout(self._current_page)
        if not lo.text:
            self.textCopied.emit("현재 페이지에 추출할 텍스트가 없습니다")
            return
        QGuiApplication.clipboard().setText(lo.text)
        self.textCopied.emit(f"{self._current_page + 1}페이지 텍스트({len(lo.text):,}자)를 복사했습니다")

    def on_viewport_resized_or_scrolled(self):
        if not self._doc or not self._slots:
            return
        self._update_viewport_width()
        self._update_current_page_from_scroll()
        self.update()

    # ---------- 내부 레이아웃 & 렌더링 ----------

    def _rebuild_layout(self):
        self._slots.clear()
        if not self._doc:
            self.setMinimumSize(100, 100)
            self.resize(100, 100)
            return

        y = float(self.PAD_V)
        max_w = 0.0
        for idx, (pw, ph) in enumerate(self._doc.page_sizes):
            dw = pw * self._zoom
            dh = ph * self._zoom
            self._slots.append(_PageSlot(idx, pw, ph, y, dw, dh))
            y += dh + self.PAGE_GAP
            if dw > max_w:
                max_w = dw

        total_h = max(200, int(y - self.PAGE_GAP + self.PAD_V))
        vp_w = self._scroll.viewport().width() if self._scroll else 800
        total_w = max(vp_w, int(max_w + self.PAD_H * 2))
        self.setMinimumSize(total_w, total_h)
        self.resize(total_w, total_h)

    def _update_viewport_width(self):
        if not self._slots:
            return
        max_w = max(s.disp_w for s in self._slots)
        vp_w = self._scroll.viewport().width()
        target_w = max(vp_w, int(max_w + self.PAD_H * 2))
        if abs(target_w - self.width()) > 1:
            self.setMinimumWidth(target_w)
            self.resize(target_w, self.height())

    def _page_rect(self, slot: _PageSlot) -> QRectF:
        x = max(float(self.PAD_H), (self.width() - slot.disp_w) * 0.5)
        return QRectF(x, slot.y_top, slot.disp_w, slot.disp_h)

    def _visible_page_range(self) -> Tuple[int, int]:
        if not self._slots:
            return 0, -1
        v_top = self._scroll.verticalScrollBar().value()
        v_bot = v_top + self._scroll.viewport().height()
        first = len(self._slots)
        last = -1
        for i, s in enumerate(self._slots):
            if s.y_top + s.disp_h >= v_top - 400 and s.y_top <= v_bot + 400:
                first = min(first, i)
                last = max(last, i)
        if last < first:
            return 0, min(len(self._slots) - 1, 1)
        return max(0, first - 1), min(len(self._slots) - 1, last + 1)

    def _update_current_page_from_scroll(self):
        if not self._slots:
            return
        v_mid = self._scroll.verticalScrollBar().value() + self._scroll.viewport().height() * 0.35
        best = self._current_page
        for i, s in enumerate(self._slots):
            if s.y_top <= v_mid <= s.y_top + s.disp_h + self.PAGE_GAP:
                best = i
                break
        if best != self._current_page:
            self._current_page = best
            self.currentPageChanged.emit(best)

    def _request_page_render(self, page_index: int):
        if not self._doc:
            return
        dpr = max(1.0, float(self.devicePixelRatioF()))
        render_scale = self._zoom * dpr
        q_scale = max(25, min(600, int(round(render_scale * 100 / 5) * 5)))
        if self._pixmap_scales.get(page_index) == q_scale:
            return
        key = (page_index, q_scale)
        if key in self._pending:
            return
        self._pending.add(key)

        task = _PageRenderTask(self._doc, self._doc.uid, self._generation, page_index, render_scale)
        task.signals.finished.connect(self._on_page_rendered)
        self._pool.start(task)

    def _on_page_rendered(self, doc_uid: str, generation: int, page_index: int, img: QImage):
        if not self._doc or self._doc.uid != doc_uid or generation != self._generation:
            return
        dpr = max(1.0, float(self.devicePixelRatioF()))
        q_scale = max(25, min(600, int(round(self._zoom * dpr * 100 / 5) * 5)))
        self._pending.discard((page_index, q_scale))

        pix = QPixmap.fromImage(img)
        pix.setDevicePixelRatio(dpr)
        self._pixmaps[page_index] = pix
        self._pixmap_scales[page_index] = q_scale

        # 메모리 관리: 화면에서 멀리 떨어진 오래된 픽스맵 정리
        if len(self._pixmaps) > 36:
            vis_s, vis_e = self._visible_page_range()
            removable = [k for k in list(self._pixmaps.keys()) if k < vis_s - 6 or k > vis_e + 6]
            for k in removable[:12]:
                self._pixmaps.pop(k, None)
                self._pixmap_scales.pop(k, None)

        if 0 <= page_index < len(self._slots):
            r = self._page_rect(self._slots[page_index]).toAlignedRect().adjusted(-12, -12, 12, 12)
            self.update(r)

    # ---------- 페인트 ----------

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        bg = QColor(self._theme["bg_canvas"])
        p.fillRect(event.rect(), bg)

        if not self._doc or not self._slots:
            return

        vis_s, vis_e = self._visible_page_range()
        ev_rect = QRectF(event.rect())
        sel = self.get_normalized_selection()

        # 선택/검색 색상 파싱
        sel_color = _parse_rgba(self._theme["sel_fill"])
        srch_color = _parse_rgba(self._theme["search_fill"])
        srch_act_color = _parse_rgba(self._theme["search_active_fill"])
        srch_act_border = QColor(self._theme["search_active_border"])
        shadow_color = _parse_rgba(self._theme["shadow"])

        for i in range(vis_s, vis_e + 1):
            slot = self._slots[i]
            pr = self._page_rect(slot)

            # 가시 범위 페이지 비동기 렌더링 예약
            self._request_page_render(i)

            if not pr.intersects(ev_rect.adjusted(-20, -20, 20, 20)):
                continue

            # 부드러운 다층 카드 그림자
            for offset, alpha_mul in ((5, 0.35), (2, 0.65)):
                sc = QColor(shadow_color)
                sc.setAlpha(int(sc.alpha() * alpha_mul))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(sc)
                p.drawRoundedRect(pr.translated(0, offset).adjusted(-1, -1, 1, 1), 3, 3)

            # 페이지 용지 배경
            p.setBrush(QColor("#FFFFFF"))
            p.setPen(QPen(QColor(self._theme["border"]), 1))
            p.drawRect(pr)

            # 렌더링된 페이지 이미지
            pix = self._pixmaps.get(i)
            if pix is not None:
                p.drawPixmap(pr, pix, QRectF(0, 0, pix.width(), pix.height()))
            else:
                p.setPen(QColor("#94A3B8"))
                p.drawText(pr, Qt.AlignmentFlag.AlignCenter, f"{i + 1}페이지 불러오는 중…")

            # 검색 하이라이트
            page_matches = self._matches_by_page.get(i)
            if page_matches:
                for m_idx, match in page_matches:
                    is_active = (m_idx == self._active_match_idx)
                    p.setBrush(srch_act_color if is_active else srch_color)
                    p.setPen(QPen(srch_act_border, 1.5) if is_active else Qt.PenStyle.NoPen)
                    for rx0, ry0, rx1, ry1 in match.rects:
                        hr = QRectF(
                            pr.left() + rx0 * self._zoom - 1.0,
                            pr.top() + ry0 * self._zoom - 1.0,
                            (rx1 - rx0) * self._zoom + 2.0,
                            (ry1 - ry0) * self._zoom + 2.0,
                        )
                        p.drawRoundedRect(hr, 2.5, 2.5)

            # 텍스트 선택 하이라이트
            if sel is not None:
                rects = self._doc.get_selection_rects(i, sel[0], sel[1])
                if rects:
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(sel_color)
                    for rx0, ry0, rx1, ry1 in rects:
                        hr = QRectF(
                            pr.left() + rx0 * self._zoom,
                            pr.top() + ry0 * self._zoom - 0.5,
                            max(2.0, (rx1 - rx0) * self._zoom),
                            max(2.0, (ry1 - ry0) * self._zoom + 1.0),
                        )
                        p.drawRoundedRect(hr, 2.0, 2.0)

        p.end()

    # ---------- 마우스 / 키보드 인터랙션 ----------

    def _widget_pos_to_page_pdf(self, pos: QPointF, clamp_to_nearest: bool = False) -> Optional[Tuple[int, float, float]]:
        if not self._slots:
            return None
        for i, slot in enumerate(self._slots):
            pr = self._page_rect(slot)
            if pr.contains(pos):
                return i, (pos.x() - pr.left()) / self._zoom, (pos.y() - pr.top()) / self._zoom

        if not clamp_to_nearest:
            return None

        # 드래그 중 여백에 커서가 있을 때 가장 가까운 페이지로 클램핑
        best_i = 0
        best_dy = float("inf")
        for i, slot in enumerate(self._slots):
            pr = self._page_rect(slot)
            dy = 0.0 if pr.top() <= pos.y() <= pr.bottom() else min(abs(pos.y() - pr.top()), abs(pos.y() - pr.bottom()))
            if dy < best_dy:
                best_dy = dy
                best_i = i
        pr = self._page_rect(self._slots[best_i])
        cx = max(pr.left(), min(pr.right(), pos.x()))
        cy = max(pr.top(), min(pr.bottom(), pos.y()))
        return best_i, (cx - pr.left()) / self._zoom, (cy - pr.top()) / self._zoom

    def _reset_click_count(self):
        self._click_count = 0

    def _emit_selection_len(self):
        txt = self.get_selected_text()
        self.selectionChanged.emit(len(txt))

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() != Qt.MouseButton.LeftButton or not self._doc:
            super().mousePressEvent(event)
            return

        self.setFocus()
        pos = event.position()

        # 더블/트리플 클릭 판별
        if self._click_timer.isActive() and (pos - self._last_click_pos).manhattanLength() < 10:
            self._click_count += 1
        else:
            self._click_count = 1
        self._last_click_pos = pos
        self._click_timer.start()

        hit = self._widget_pos_to_page_pdf(pos, clamp_to_nearest=False)
        if hit is None:
            self.clear_selection()
            return

        pno, px, py = hit
        if not self._doc.is_over_text(pno, px, py) and self._click_count == 1:
            # 텍스트 밖 클릭: Shift 누르지 않았으면 선택 해제 후 드래그 시작 가능
            if not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
                self.clear_selection()
            cidx = self._doc.hit_test_char(pno, px, py)
            if cidx is not None:
                self._anchor = (pno, cidx)
                self._focus = None
                self._dragging = True
            return

        cidx = self._doc.hit_test_char(pno, px, py)
        if cidx is None:
            self.clear_selection()
            return

        if self._click_count == 2:
            s, e = self._doc.get_word_range(pno, cidx)
            self._anchor = (pno, s)
            self._focus = (pno, e)
            self._dragging = False
            self._emit_selection_len()
            self.update()
            return
        elif self._click_count >= 3:
            s, e = self._doc.get_line_range(pno, cidx)
            self._anchor = (pno, s)
            self._focus = (pno, e)
            self._dragging = False
            self._click_count = 0
            self._emit_selection_len()
            self.update()
            return

        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier and self._anchor is not None:
            self._focus = (pno, cidx)
            self._emit_selection_len()
            self.update()
        else:
            self._anchor = (pno, cidx)
            self._focus = None
            self._dragging = True
            self.selectionChanged.emit(0)
            self.update()

    def mouseMoveEvent(self, event: QMouseEvent):
        if not self._doc:
            return
        pos = event.position()

        if self._dragging and self._anchor is not None:
            self._last_drag_global_pos = event.globalPosition().toPoint()
            self._update_drag_selection(pos)

            # 뷰포트 상/하단 가장자리 근접 시 자동 스크롤
            vp_pos = self._scroll.viewport().mapFromGlobal(self._last_drag_global_pos)
            vp_h = self._scroll.viewport().height()
            if vp_pos.y() < 30 or vp_pos.y() > vp_h - 30:
                if not self._auto_scroll_timer.isActive():
                    self._auto_scroll_timer.start()
            else:
                self._auto_scroll_timer.stop()
            return

        # 호버 시 텍스트 위면 I-beam 커서
        hit = self._widget_pos_to_page_pdf(pos, clamp_to_nearest=False)
        if hit is not None and self._doc.is_over_text(hit[0], hit[1], hit[2]):
            self.setCursor(Qt.CursorShape.IBeamCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)

    def _update_drag_selection(self, pos: QPointF):
        if not self._doc or self._anchor is None:
            return
        hit = self._widget_pos_to_page_pdf(pos, clamp_to_nearest=True)
        if hit is None:
            return
        pno, px, py = hit
        cidx = self._doc.hit_test_char(pno, px, py)
        if cidx is None:
            return
        new_focus = (pno, cidx)
        if new_focus != self._focus:
            self._focus = new_focus
            self._emit_selection_len()
            self.update()

    def _on_auto_scroll(self):
        if not self._dragging or self._last_drag_global_pos is None:
            self._auto_scroll_timer.stop()
            return
        vp = self._scroll.viewport()
        vp_pos = vp.mapFromGlobal(self._last_drag_global_pos)
        vbar = self._scroll.verticalScrollBar()
        delta = 0
        if vp_pos.y() < 30:
            delta = -max(8, (30 - vp_pos.y()) // 2)
        elif vp_pos.y() > vp.height() - 30:
            delta = max(8, (vp_pos.y() - (vp.height() - 30)) // 2)
        if delta != 0:
            vbar.setValue(vbar.value() + delta)
            local_pos = QPointF(self.mapFromGlobal(self._last_drag_global_pos))
            self._update_drag_selection(local_pos)

    def mouseReleaseEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self._auto_scroll_timer.stop()
            if self._focus is None:
                self._anchor = None
            else:
                self._emit_selection_len()
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            if event.key() == Qt.Key.Key_C:
                if self.copy_selection():
                    event.accept()
                    return
            elif event.key() == Qt.Key.Key_A:
                self.select_all()
                event.accept()
                return
        elif event.key() == Qt.Key.Key_Escape:
            if self.has_selection():
                self.clear_selection()
                event.accept()
                return
        super().keyPressEvent(event)

    def _open_context_menu(self, pos: QPoint):
        if not self._doc:
            return
        menu = QMenu(self)
        sel_txt = self.get_selected_text()

        if sel_txt:
            act_copy = menu.addAction("선택 텍스트 복사  (Ctrl+C)")
            act_copy.triggered.connect(self.copy_selection)

            short_q = sel_txt.strip().splitlines()[0][:30]
            if short_q:
                act_find = menu.addAction(f'"{short_q}" 문서에서 검색')
                act_find.triggered.connect(lambda: self.searchRequested.emit(sel_txt.strip().splitlines()[0][:60]))

            menu.addSeparator()

        act_page = menu.addAction(f"현재 페이지({self._current_page + 1}p) 텍스트 복사")
        act_page.triggered.connect(self.copy_current_page)

        act_all = menu.addAction("전체 텍스트 선택  (Ctrl+A)")
        act_all.triggered.connect(self.select_all)

        if sel_txt:
            menu.addSeparator()
            act_clear = menu.addAction("선택 해제")
            act_clear.triggered.connect(self.clear_selection)

        menu.exec(self.mapToGlobal(pos))


class PdfScrollArea(QScrollArea):
    """Ctrl+휠 줌과 리사이즈/스크롤 시그널을 캔버스에 연결하는 스크롤 영역."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("PdfScroll")
        self.setWidgetResizable(False)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.canvas = PdfCanvasWidget(self, self)
        self.setWidget(self.canvas)

        self.verticalScrollBar().valueChanged.connect(self.canvas.on_viewport_resized_or_scrolled)
        self.horizontalScrollBar().valueChanged.connect(self.canvas.on_viewport_resized_or_scrolled)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.canvas.on_viewport_resized_or_scrolled()

    def wheelEvent(self, event: QWheelEvent):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            delta = event.angleDelta().y()
            if delta != 0:
                factor = 1.12 if delta > 0 else (1.0 / 1.12)
                self.canvas.set_zoom(self.canvas.zoom * factor, anchor_viewport_pos=event.position())
            event.accept()
            return
        super().wheelEvent(event)


def _parse_rgba(val: str) -> QColor:
    if val.startswith("rgba(") and val.endswith(")"):
        parts = [int(x.strip()) for x in val[5:-1].split(",")]
        return QColor(parts[0], parts[1], parts[2], parts[3])
    return QColor(val)
