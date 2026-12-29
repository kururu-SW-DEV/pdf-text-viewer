# -*- coding: utf-8 -*-
"""
네이티브 데스크톱 감성의 라이트/다크 중립 팔레트, QSS 스타일시트,
Windows 11/10 네이티브 타이틀바 색상 동기화(DWM) 및 벡터 아이콘 생성기.
"""
from __future__ import annotations

import ctypes
import sys
from typing import Dict

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap


LIGHT_THEME: Dict[str, str] = {
    "name": "light",
    "is_dark": "0",
    "bg_chrome": "#F4F4F3",      # 타이틀바 · 상단 툴바 · 사이드바 (완전 일치)
    "bg_app": "#ECECEB",         # 환영 화면 배경
    "bg_canvas": "#E4E4E2",      # PDF 용지 뒤 책상 배경
    "bg_surface": "#FFFFFF",     # 카드 · 입력창 · 텍스트 패널
    "bg_surface_alt": "#EAEAE8", # 세그먼트 트랙 · 보조 배경
    "bg_hover": "#E6E6E3",
    "bg_active": "#DCDCD8",
    "bg_input": "#FFFFFF",
    "border": "#DDDDDA",
    "border_strong": "#C6C6C1",
    "text": "#1A1A19",
    "text_muted": "#62625D",
    "text_subtle": "#8E8E88",
    "primary_bg": "#232321",     # 절제된 잉크 블랙 액션
    "primary_hover": "#383835",
    "primary_pressed": "#141413",
    "primary_text": "#FFFFFF",
    "accent": "#2F6FB0",         # 선택/포커스에만 절제하여 사용
    "accent_soft": "#E5EEF7",
    "tag_bg": "#EAEAE7",
    "tag_fg": "#3E3E3B",
    "tag_border": "#D6D6D1",
    "warn_bg": "#F5EFE0",
    "warn_fg": "#7C5817",
    "warn_border": "#E3D3AD",
    "toast_bg": "#222220",
    "toast_fg": "#F5F5F4",
    "shadow": "rgba(18, 18, 16, 36)",
    "sel_fill": "rgba(47, 111, 176, 62)",
    "search_fill": "rgba(243, 211, 107, 130)",
    "search_active_fill": "rgba(229, 148, 60, 165)",
    "search_active_border": "#C9751F",
    "scrollbar_handle": "#C4C4BF",
    "scrollbar_hover": "#9E9E98",
}

DARK_THEME: Dict[str, str] = {
    "name": "dark",
    "is_dark": "1",
    "bg_chrome": "#1D1D1F",      # 타이틀바 · 상단 툴바 · 사이드바 (순수 차콜 그래파이트)
    "bg_app": "#171719",         # 환영 화면 배경
    "bg_canvas": "#121214",      # PDF 용지 뒤 매트 다크 배경
    "bg_surface": "#232326",     # 카드 · 텍스트 패널
    "bg_surface_alt": "#2A2A2E", # 세그먼트 트랙 · 보조 배경
    "bg_hover": "#2B2B2F",
    "bg_active": "#35353A",
    "bg_input": "#18181A",
    "border": "#2E2E32",
    "border_strong": "#434349",
    "text": "#EBEBEA",
    "text_muted": "#98989D",
    "text_subtle": "#6A6A70",
    "primary_bg": "#E8E8E6",     # 절제된 오프화이트 모노크롬 액션
    "primary_hover": "#FFFFFF",
    "primary_pressed": "#CFCFCC",
    "primary_text": "#161618",
    "accent": "#5A9AE0",         # 선택/포커스에만 절제하여 사용
    "accent_soft": "#243447",
    "tag_bg": "#2A2A2E",
    "tag_fg": "#C8C8CC",
    "tag_border": "#3A3A40",
    "warn_bg": "#332B1D",
    "warn_fg": "#DFC080",
    "warn_border": "#4D4029",
    "toast_bg": "#E8E8E6",
    "toast_fg": "#18181A",
    "shadow": "rgba(0, 0, 0, 128)",
    "sel_fill": "rgba(90, 154, 224, 82)",
    "search_fill": "rgba(229, 193, 88, 118)",
    "search_active_fill": "rgba(224, 137, 53, 165)",
    "search_active_border": "#E59849",
    "scrollbar_handle": "#39393F",
    "scrollbar_hover": "#52525A",
}


def get_theme(name: str) -> Dict[str, str]:
    return DARK_THEME if name == "dark" else LIGHT_THEME


def _hex_to_colorref(hex_color: str) -> int:
    c = QColor(hex_color)
    return (c.blue() << 16) | (c.green() << 8) | c.red()


def apply_windows_titlebar_theme(hwnd: int, theme: Dict[str, str]) -> None:
    """
    Windows 11/10 DWM API로 네이티브 상단 타이틀바 색상을
    프로그램 상단 툴바(bg_chrome)와 픽셀 단위로 정확히 일치시킨다.
    """
    if sys.platform != "win32" or not hwnd:
        return
    try:
        dwmapi = ctypes.windll.dwmapi
        is_dark = ctypes.c_int(1 if theme.get("is_dark") == "1" else 0)
        # 20: DWMWA_USE_IMMERSIVE_DARK_MODE (Win10 20H1+ / Win11), 19: 구버전 폴백
        res = dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd), 20, ctypes.byref(is_dark), ctypes.sizeof(is_dark)
        )
        if res != 0:
            dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd), 19, ctypes.byref(is_dark), ctypes.sizeof(is_dark)
            )

        # 35: DWMWA_CAPTION_COLOR (Win11) — 타이틀바 배경색을 bg_chrome과 일치
        caption_col = ctypes.c_uint(_hex_to_colorref(theme["bg_chrome"]))
        dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd), 35, ctypes.byref(caption_col), ctypes.sizeof(caption_col)
        )

        # 36: DWMWA_TEXT_COLOR (Win11) — 타이틀바 제목 텍스트 색
        text_col = ctypes.c_uint(_hex_to_colorref(theme["text"]))
        dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd), 36, ctypes.byref(text_col), ctypes.sizeof(text_col)
        )

        # 34: DWMWA_BORDER_COLOR (Win11) — 창 테두리 색
        border_col = ctypes.c_uint(_hex_to_colorref(theme["border"]))
        dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd), 34, ctypes.byref(border_col), ctypes.sizeof(border_col)
        )
    except Exception:
        pass


def build_stylesheet(t: Dict[str, str]) -> str:
    return f"""
    QMainWindow, QWidget {{
        background-color: {t['bg_app']};
        color: {t['text']};
        font-family: 'Malgun Gothic', '맑은 고딕', 'Segoe UI', sans-serif;
        font-size: 12.5px;
    }}
    QLabel {{
        background-color: transparent;
    }}

    /* Chrome bars (타이틀바와 일체화) */
    QFrame#TopBar {{
        background-color: {t['bg_chrome']};
        border-bottom: 1px solid {t['border']};
    }}
    QFrame#FindBar {{
        background-color: {t['bg_chrome']};
        border-bottom: 1px solid {t['border']};
    }}
    QFrame#StatusBarFrame {{
        background-color: {t['bg_chrome']};
        border-top: 1px solid {t['border']};
    }}
    QFrame#SidePanel {{
        background-color: {t['bg_chrome']};
        border-right: 1px solid {t['border']};
    }}
    QFrame#TextPanel {{
        background-color: {t['bg_chrome']};
        border-left: 1px solid {t['border']};
    }}
    QFrame#PanelHeader {{
        background-color: {t['bg_chrome']};
        border-bottom: 1px solid {t['border']};
    }}
    QFrame#ToolbarSep {{
        background-color: {t['border']};
        max-width: 1px;
        min-width: 1px;
        margin-top: 7px;
        margin-bottom: 7px;
    }}
    QFrame#HLine {{
        background-color: {t['border']};
        max-height: 1px;
        min-height: 1px;
    }}

    /* Quiet native flat buttons */
    QPushButton, QToolButton {{
        background-color: transparent;
        color: {t['text']};
        border: 1px solid transparent;
        border-radius: 6px;
        padding: 4px 9px;
        font-weight: 500;
    }}
    QPushButton:hover, QToolButton:hover {{
        background-color: {t['bg_hover']};
    }}
    QPushButton:pressed, QToolButton:pressed {{
        background-color: {t['bg_active']};
    }}
    QPushButton:checked, QToolButton:checked {{
        background-color: {t['bg_active']};
        color: {t['text']};
    }}
    QPushButton:disabled, QToolButton:disabled {{
        color: {t['text_subtle']};
        background-color: transparent;
        border-color: transparent;
    }}

    QPushButton#IconBtn, QToolButton#IconBtn {{
        padding: 4px 6px;
        min-width: 28px;
        min-height: 28px;
    }}

    QPushButton#ZoomBtn {{
        padding: 4px 6px;
        min-width: 52px;
        font-weight: 600;
    }}

    QPushButton#PrimaryBtn {{
        background-color: {t['primary_bg']};
        color: {t['primary_text']};
        border: 1px solid {t['primary_bg']};
        border-radius: 6px;
        padding: 5px 13px;
        font-weight: 600;
    }}
    QPushButton#PrimaryBtn:hover {{
        background-color: {t['primary_hover']};
        border-color: {t['primary_hover']};
    }}
    QPushButton#PrimaryBtn:pressed {{
        background-color: {t['primary_pressed']};
    }}
    QPushButton#PrimaryBtn:disabled {{
        background-color: {t['bg_surface_alt']};
        border-color: {t['border']};
        color: {t['text_subtle']};
    }}

    QToolButton#ExportBtn {{
        background-color: transparent;
        border: 1px solid transparent;
        border-radius: 6px;
        padding: 4px 16px 4px 9px;
    }}
    QToolButton#ExportBtn:hover {{
        background-color: {t['bg_hover']};
    }}
    QToolButton#ExportBtn:pressed {{
        background-color: {t['bg_active']};
    }}
    QToolButton#ExportBtn::menu-indicator {{
        width: 9px;
        subcontrol-position: right center;
        subcontrol-origin: padding;
        right: 5px;
    }}

    /* Segmented switch */
    QFrame#SegmentWrap {{
        background-color: {t['bg_surface_alt']};
        border: 1px solid {t['border']};
        border-radius: 6px;
        padding: 2px;
    }}
    QPushButton#SegmentBtn {{
        background-color: transparent;
        color: {t['text_muted']};
        border: none;
        border-radius: 4px;
        padding: 3px 9px;
        font-size: 11.5px;
        font-weight: 600;
    }}
    QPushButton#SegmentBtn:checked {{
        background-color: {t['bg_surface']};
        color: {t['text']};
    }}

    /* Inputs */
    QLineEdit {{
        background-color: {t['bg_input']};
        color: {t['text']};
        border: 1px solid {t['border']};
        border-radius: 6px;
        padding: 3px 8px;
        selection-background-color: {t['accent']};
        selection-color: #FFFFFF;
    }}
    QLineEdit:focus {{
        border: 1px solid {t['accent']};
    }}
    QLineEdit#PageInput {{
        padding: 2px 4px;
        font-weight: 600;
        qproperty-alignment: AlignCenter;
    }}

    /* Text Panel Editor */
    QPlainTextEdit {{
        background-color: {t['bg_surface']};
        color: {t['text']};
        border: none;
        padding: 12px 14px;
        font-family: 'Malgun Gothic', '맑은 고딕', sans-serif;
        font-size: 13px;
        selection-background-color: {t['accent']};
        selection-color: #FFFFFF;
    }}

    /* Thumbnail List */
    QListWidget#ThumbList {{
        background-color: {t['bg_chrome']};
        border: none;
        outline: none;
        padding: 8px 6px;
    }}
    QListWidget#ThumbList::item {{
        background-color: transparent;
        border: none;
    }}

    /* Welcome Workspace */
    QFrame#WelcomeCard {{
        background-color: {t['bg_surface']};
        border: 1px solid {t['border']};
        border-radius: 10px;
    }}
    QFrame#RecentWrap {{
        background-color: {t['bg_surface']};
        border: 1px solid {t['border']};
        border-radius: 8px;
    }}
    QPushButton#RecentRowBtn {{
        background-color: transparent;
        border: none;
        border-radius: 6px;
        padding: 8px 12px;
        text-align: left;
        color: {t['text']};
    }}
    QPushButton#RecentRowBtn:hover {{
        background-color: {t['bg_hover']};
    }}
    QPushButton#GhostLinkBtn {{
        background-color: transparent;
        border: none;
        padding: 2px 6px;
        color: {t['text_subtle']};
        font-size: 11.5px;
    }}
    QPushButton#GhostLinkBtn:hover {{
        color: {t['text']};
        background-color: transparent;
    }}

    /* Typography roles */
    QLabel#WelcomeTitle {{
        font-size: 17px;
        font-weight: 700;
        color: {t['text']};
    }}
    QLabel#WelcomeSub {{
        font-size: 12.5px;
        color: {t['text_muted']};
    }}
    QLabel#WelcomeMeta {{
        font-size: 11.5px;
        color: {t['text_subtle']};
    }}
    QLabel#KbdChip {{
        background-color: {t['bg_surface_alt']};
        color: {t['text_muted']};
        border: 1px solid {t['border']};
        border-radius: 4px;
        padding: 1px 6px;
        font-size: 11px;
        font-weight: 600;
    }}
    QLabel#PanelTitle {{
        font-size: 12px;
        font-weight: 700;
        color: {t['text_muted']};
    }}
    QLabel#MutedLabel {{
        color: {t['text_muted']};
        font-size: 12px;
    }}
    QLabel#SubtleLabel {{
        color: {t['text_subtle']};
        font-size: 11.5px;
    }}

    /* Understated status tags */
    QLabel#BadgeOk {{
        background-color: {t['tag_bg']};
        color: {t['tag_fg']};
        border: 1px solid {t['tag_border']};
        border-radius: 4px;
        padding: 1px 7px;
        font-size: 11px;
        font-weight: 600;
    }}
    QLabel#BadgeWarn {{
        background-color: {t['warn_bg']};
        color: {t['warn_fg']};
        border: 1px solid {t['warn_border']};
        border-radius: 4px;
        padding: 1px 7px;
        font-size: 11px;
        font-weight: 600;
    }}

    /* Menus */
    QMenu {{
        background-color: {t['bg_surface']};
        color: {t['text']};
        border: 1px solid {t['border_strong']};
        border-radius: 8px;
        padding: 4px;
    }}
    QMenu::item {{
        padding: 6px 16px 6px 12px;
        border-radius: 5px;
    }}
    QMenu::item:selected {{
        background-color: {t['bg_hover']};
    }}
    QMenu::separator {{
        height: 1px;
        background: {t['border']};
        margin: 4px 6px;
    }}

    /* ScrollArea & ScrollBars */
    QScrollArea#PdfScroll {{
        background-color: {t['bg_canvas']};
        border: none;
    }}
    QScrollBar:vertical {{
        background: transparent;
        width: 10px;
        margin: 2px;
    }}
    QScrollBar::handle:vertical {{
        background: {t['scrollbar_handle']};
        min-height: 36px;
        border-radius: 4px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: {t['scrollbar_hover']};
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
        background: none;
        height: 0px;
    }}
    QScrollBar:horizontal {{
        background: transparent;
        height: 10px;
        margin: 2px;
    }}
    QScrollBar::handle:horizontal {{
        background: {t['scrollbar_handle']};
        min-width: 36px;
        border-radius: 4px;
    }}
    QScrollBar::handle:horizontal:hover {{
        background: {t['scrollbar_hover']};
    }}
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
    QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
        background: none;
        width: 0px;
    }}

    QSplitter::handle {{
        background-color: {t['border']};
        width: 1px;
    }}
    QSplitter::handle:hover {{
        background-color: {t['border_strong']};
    }}

    QToolTip {{
        background-color: {t['toast_bg']};
        color: {t['toast_fg']};
        border: 1px solid {t['border_strong']};
        border-radius: 5px;
        padding: 4px 8px;
        font-size: 11.5px;
    }}
    """


def make_icon(name: str, color: str, size: int = 16) -> QIcon:
    """절제된 1.55px 스트로크의 HiDPI 벡터 아이콘."""
    scale = 2
    px = QPixmap(size * scale, size * scale)
    px.fill(Qt.GlobalColor.transparent)
    px.setDevicePixelRatio(scale)

    p = QPainter(px)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(QColor(color), 1.55, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    u = float(size) / 24.0

    def pt(x: float, y: float) -> QPointF:
        return QPointF(x * u, y * u)

    if name == "open":
        path = QPainterPath()
        path.moveTo(pt(3, 7))
        path.lineTo(pt(3, 18))
        path.quadTo(pt(3, 20), pt(5, 20))
        path.lineTo(pt(19, 20))
        path.quadTo(pt(21, 20), pt(21, 18))
        path.lineTo(pt(21, 9))
        path.quadTo(pt(21, 7), pt(19, 7))
        path.lineTo(pt(12, 7))
        path.lineTo(pt(10, 4.5))
        path.lineTo(pt(5, 4.5))
        path.quadTo(pt(3, 4.5), pt(3, 7))
        p.drawPath(path)

    elif name == "zoom_in":
        p.drawLine(pt(12, 6), pt(12, 18))
        p.drawLine(pt(6, 12), pt(18, 12))

    elif name == "zoom_out":
        p.drawLine(pt(6, 12), pt(18, 12))

    elif name == "fit_width":
        p.drawRoundedRect(QRectF(3 * u, 5 * u, 18 * u, 14 * u), 2 * u, 2 * u)
        p.drawLine(pt(7, 12), pt(17, 12))
        p.drawLine(pt(9.5, 9.5), pt(7, 12))
        p.drawLine(pt(9.5, 14.5), pt(7, 12))
        p.drawLine(pt(14.5, 9.5), pt(17, 12))
        p.drawLine(pt(14.5, 14.5), pt(17, 12))

    elif name == "fit_page":
        p.drawRoundedRect(QRectF(5 * u, 3 * u, 14 * u, 18 * u), 2 * u, 2 * u)
        p.drawLine(pt(12, 7), pt(12, 17))
        p.drawLine(pt(9.5, 9.5), pt(12, 7))
        p.drawLine(pt(14.5, 9.5), pt(12, 7))
        p.drawLine(pt(9.5, 14.5), pt(12, 17))
        p.drawLine(pt(14.5, 14.5), pt(12, 17))

    elif name == "prev":
        p.drawLine(pt(15, 6), pt(9, 12))
        p.drawLine(pt(9, 12), pt(15, 18))

    elif name == "next":
        p.drawLine(pt(9, 6), pt(15, 12))
        p.drawLine(pt(15, 12), pt(9, 18))

    elif name == "up":
        p.drawLine(pt(6, 15), pt(12, 9))
        p.drawLine(pt(12, 9), pt(18, 15))

    elif name == "down":
        p.drawLine(pt(6, 9), pt(12, 15))
        p.drawLine(pt(12, 15), pt(18, 9))

    elif name == "close":
        p.drawLine(pt(6.5, 6.5), pt(17.5, 17.5))
        p.drawLine(pt(17.5, 6.5), pt(6.5, 17.5))

    elif name == "search":
        p.drawEllipse(QRectF(4.5 * u, 4.5 * u, 12 * u, 12 * u))
        p.drawLine(pt(14.8, 14.8), pt(19.5, 19.5))

    elif name == "copy":
        p.drawRoundedRect(QRectF(9 * u, 9 * u, 11 * u, 11 * u), 2 * u, 2 * u)
        path = QPainterPath()
        path.moveTo(pt(6, 15))
        path.lineTo(pt(5, 15))
        path.quadTo(pt(4, 15), pt(4, 13.5))
        path.lineTo(pt(4, 6))
        path.quadTo(pt(4, 4), pt(6, 4))
        path.lineTo(pt(13.5, 4))
        path.quadTo(pt(15, 4), pt(15, 5.5))
        path.lineTo(pt(15, 6.5))
        p.drawPath(path)

    elif name == "export":
        p.drawLine(pt(12, 4), pt(12, 14.5))
        p.drawLine(pt(8.2, 10.7), pt(12, 14.5))
        p.drawLine(pt(15.8, 10.7), pt(12, 14.5))
        path = QPainterPath()
        path.moveTo(pt(4.5, 15.5))
        path.lineTo(pt(4.5, 18.5))
        path.quadTo(pt(4.5, 20), pt(6.2, 20))
        path.lineTo(pt(17.8, 20))
        path.quadTo(pt(19.5, 20), pt(19.5, 18.5))
        path.lineTo(pt(19.5, 15.5))
        p.drawPath(path)

    elif name == "sidebar_left":
        p.drawRoundedRect(QRectF(3 * u, 4.5 * u, 18 * u, 15 * u), 2 * u, 2 * u)
        p.drawLine(pt(9.2, 4.5), pt(9.2, 19.5))

    elif name == "sidebar_right":
        p.drawRoundedRect(QRectF(3 * u, 4.5 * u, 18 * u, 15 * u), 2 * u, 2 * u)
        p.drawLine(pt(14.8, 4.5), pt(14.8, 19.5))

    elif name == "moon":
        path = QPainterPath()
        path.moveTo(pt(19, 14.5))
        path.arcTo(QRectF(5 * u, 4 * u, 14 * u, 15 * u), -25, -240)
        path.quadTo(pt(13, 14), pt(19, 14.5))
        p.drawPath(path)

    elif name == "sun":
        p.drawEllipse(QRectF(8 * u, 8 * u, 8 * u, 8 * u))
        for dx, dy in [(0, -1), (0, 1), (-1, 0), (1, 0), (-0.7, -0.7), (0.7, -0.7), (-0.7, 0.7), (0.7, 0.7)]:
            p.drawLine(pt(12 + dx * 6.5, 12 + dy * 6.5), pt(12 + dx * 8.6, 12 + dy * 8.6))

    elif name == "file_pdf":
        path = QPainterPath()
        path.moveTo(pt(6, 3))
        path.lineTo(pt(14, 3))
        path.lineTo(pt(19, 8))
        path.lineTo(pt(19, 20))
        path.quadTo(pt(19, 21), pt(17.5, 21))
        path.lineTo(pt(6.5, 21))
        path.quadTo(pt(5, 21), pt(5, 20))
        path.lineTo(pt(5, 4))
        path.quadTo(pt(5, 3), pt(6, 3))
        p.drawPath(path)
        p.drawLine(pt(14, 3), pt(14, 8))
        p.drawLine(pt(14, 8), pt(19, 8))
        p.drawLine(pt(8.5, 13), pt(15.5, 13))
        p.drawLine(pt(8.5, 16.5), pt(13.5, 16.5))

    p.end()
    return QIcon(px)


def make_app_icon() -> QIcon:
    """차분한 잉크 그래파이트 톤의 다중 해상도 앱 아이콘 (Windows 작업표시줄 대응)."""
    from pathlib import Path

    ico_path = Path(__file__).resolve().parent / "app_icon.ico"
    if ico_path.is_file():
        ico = QIcon(str(ico_path))
        if not ico.isNull():
            return ico

    ico = QIcon()
    for sz in (16, 24, 32, 48, 64, 128, 256):
        px = QPixmap(sz, sz)
        px.fill(Qt.GlobalColor.transparent)
        p = QPainter(px)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        s = sz / 64.0
        p.scale(s, s)

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#242426"))
        p.drawRoundedRect(QRectF(4, 4, 56, 56), 13, 13)

        p.setBrush(QColor("#F7F7F5"))
        doc = QPainterPath()
        doc.moveTo(18, 13)
        doc.lineTo(38, 13)
        doc.lineTo(46, 21)
        doc.lineTo(46, 49)
        doc.quadTo(46, 51, 44, 51)
        doc.lineTo(20, 51)
        doc.quadTo(18, 51, 18, 49)
        doc.lineTo(18, 15)
        doc.quadTo(18, 13, 20, 13)
        p.drawPath(doc)

        p.setBrush(QColor("#B9D3EE"))
        p.drawRoundedRect(QRectF(23, 27, 18, 5), 1.5, 1.5)
        p.setBrush(QColor("#3B3B3F"))
        p.drawRoundedRect(QRectF(23, 35.5, 18, 2.8), 1.2, 1.2)
        p.drawRoundedRect(QRectF(23, 41.5, 12, 2.8), 1.2, 1.2)
        p.end()
        ico.addPixmap(px)
    return ico
