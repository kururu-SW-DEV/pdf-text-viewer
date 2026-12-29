# -*- coding: utf-8 -*-
"""
PDF 분석, 복구, 렌더링, 텍스트 좌표 추출 및 내보내기 엔진 (PyMuPDF 기반).

- 손상된 헤더/앞부분 바이트 자동 복구
- 복사/권한 제한 PDF 및 비밀번호 보호 PDF 지원
- 문자 단위 바운딩 박스 추출(드래그 선택, 더블클릭 단어 선택, 트리플클릭 줄 선택, 검색 하이라이트)
- 스레드 안전한 지연 렌더링 + LRU 이미지 캐시
- 선택 가능 HTML / 제한 해제 PDF / 순수 텍스트(TXT) 내보내기
"""
from __future__ import annotations

import base64
import html as html_lib
import io
import os
import re
import threading
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

import pymupdf as fitz  # PyMuPDF


@dataclass(slots=True)
class CharBox:
    """페이지 텍스트의 단일 문자와 PDF 포인트 좌표."""
    ch: str
    bbox: Optional[Tuple[float, float, float, float]]  # (x0, y0, x1, y1) or None for '\n'
    line_idx: int
    block_idx: int


@dataclass
class LineInfo:
    """줄 단위 메타데이터 (HTML 내보내기 및 히트 테스트 가속용)."""
    line_idx: int
    block_idx: int
    bbox: Tuple[float, float, float, float]
    start_char: int
    end_char: int  # exclusive
    font_size: float
    text: str


@dataclass
class PageTextLayout:
    """한 페이지의 문자 단위 텍스트 레이아웃."""
    page_index: int
    width: float
    height: float
    text: str = ""
    chars: List[CharBox] = field(default_factory=list)
    lines: List[LineInfo] = field(default_factory=list)
    has_text: bool = False


@dataclass(slots=True)
class SearchMatch:
    """검색 결과 항목."""
    page_index: int
    start_char: int
    end_char: int  # exclusive
    rects: List[Tuple[float, float, float, float]]


class PdfLoadError(Exception):
    """PDF 열기/분석 실패 예외."""
    def __init__(self, message: str, *, needs_password: bool = False):
        super().__init__(message)
        self.needs_password = needs_password


def normalize_pdf_bytes(data: bytes) -> Tuple[bytes, List[str]]:
    """
    헤더 오염/앞부분 불필요 바이트가 있는 PDF를 복구한다.
    반환: (복구된 바이트, 복구 메모 목록)
    """
    notes: List[str] = []
    if not data:
        return data, notes

    # 1) 앞 2MB 이내에 %PDF- 시그니처가 있는 경우
    pos = data.find(b"%PDF-", 0, 2097152)
    if pos > 0:
        data = data[pos:]
        notes.append("PDF 앞부분의 불필요한 바이트를 제거했습니다")
    elif pos < 0:
        # 2) 헤더가 덮어쓰여진 경우 obj 위치를 찾아 %PDF-1.4 헤더 복구
        scan_limit = min(len(data), 524288)
        head_chunk = data[:scan_limit]
        m = re.search(rb"\d+\s+\d+\s+obj", head_chunk)
        if m and b"endobj" in head_chunk:
            idx = m.start()
            hdr = b"%PDF-1.4\r\n"
            if len(hdr) > idx:
                hdr = b"%PDF-1.4\n"
            if idx >= len(hdr):
                # 길이를 유지해 xref 오프셋 손상을 최소화
                data = hdr + b" " * (idx - len(hdr)) + data[idx:]
            else:
                data = hdr + data
            notes.append("손상된 PDF 헤더를 복구했습니다")

    return data, notes


def _merge_rects_by_line(chars: List[CharBox], start: int, end: int) -> List[Tuple[float, float, float, float]]:
    """[start, end) 구간의 문자 박스를 같은 줄 단위로 병합해 깔끔한 하이라이트 사각형 목록을 만든다."""
    if start >= end or not chars:
        return []
    start = max(0, start)
    end = min(len(chars), end)

    rects: List[Tuple[float, float, float, float]] = []
    cur_line = -1
    cur_rect: Optional[List[float]] = None

    for i in range(start, end):
        cb = chars[i]
        if cb.bbox is None:
            if cur_rect is not None:
                rects.append((cur_rect[0], cur_rect[1], cur_rect[2], cur_rect[3]))
                cur_rect = None
                cur_line = -1
            continue
        x0, y0, x1, y1 = cb.bbox
        if x1 <= x0 or y1 <= y0:
            continue
        if cur_rect is not None and cb.line_idx == cur_line:
            # 같은 줄이면 합치기 (단, 수평으로 과도하게 멀어지면 분리)
            if x0 <= cur_rect[2] + max(18.0, (y1 - y0) * 1.6) and x1 >= cur_rect[0] - 4.0:
                cur_rect[0] = min(cur_rect[0], x0)
                cur_rect[1] = min(cur_rect[1], y0)
                cur_rect[2] = max(cur_rect[2], x1)
                cur_rect[3] = max(cur_rect[3], y1)
                continue
            rects.append((cur_rect[0], cur_rect[1], cur_rect[2], cur_rect[3]))
        elif cur_rect is not None:
            rects.append((cur_rect[0], cur_rect[1], cur_rect[2], cur_rect[3]))
        cur_line = cb.line_idx
        cur_rect = [x0, y0, x1, y1]

    if cur_rect is not None:
        rects.append((cur_rect[0], cur_rect[1], cur_rect[2], cur_rect[3]))
    return rects


def _extract_page_layout(page: fitz.Page, page_index: int) -> PageTextLayout:
    """
    PyMuPDF rawdict를 사용하여 정확한 문자 단위 좌표와 자연스러운 읽기 순서 텍스트를 구성한다.
    기존 pdfplumber의 줄 분할(0.8pt 임계값) 버그를 해결하고 한글/영문/위첨자 혼용 줄도 안정적으로 묶는다.
    """
    rect = page.rect
    layout = PageTextLayout(page_index=page_index, width=float(rect.width), height=float(rect.height))

    try:
        raw = page.get_text(
            "rawdict",
            flags=fitz.TEXT_PRESERVE_WHITESPACE | fitz.TEXT_PRESERVE_LIGATURES,
            sort=True,
        )
    except Exception:
        return layout

    chars: List[CharBox] = []
    lines_out: List[LineInfo] = []
    text_parts: List[str] = []

    line_counter = 0
    block_counter = 0

    blocks = raw.get("blocks", [])
    for blk in blocks:
        if blk.get("type") != 0:
            continue

        raw_lines = blk.get("lines", [])
        if not raw_lines:
            continue

        # 블록 내부에서 시각적으로 같은 줄에 속하는 라인(예: 굵기/첨자 차이로 분리된 span)을 안전하게 정렬
        block_has_any = False

        for ln in raw_lines:
            spans = ln.get("spans", [])
            if not spans:
                continue

            # 스팬 내 모든 유효 문자 수집
            line_char_items: List[Tuple[str, Tuple[float, float, float, float], float]] = []
            for sp in spans:
                sp_size = float(sp.get("size", 10.0) or 10.0)
                sp_chars = sp.get("chars")
                if sp_chars:
                    for cinfo in sp_chars:
                        ch = cinfo.get("c", "")
                        if not ch or ch in ("\r", "\n"):
                            continue
                        cbbox = cinfo.get("bbox")
                        if not cbbox or len(cbbox) != 4:
                            continue
                        x0, y0, x1, y1 = float(cbbox[0]), float(cbbox[1]), float(cbbox[2]), float(cbbox[3])
                        # 매우 좁은 공백 문자 보정
                        if x1 < x0:
                            x0, x1 = x1, x0
                        if y1 < y0:
                            y0, y1 = y1, y0
                        line_char_items.append((ch, (x0, y0, x1, y1), sp_size))
                else:
                    # 혹시 chars가 비어 있고 text만 있는 예외 폰트 대응
                    stxt = sp.get("text", "")
                    sbbox = sp.get("bbox")
                    if stxt and sbbox and len(sbbox) == 4:
                        sx0, sy0, sx1, sy1 = map(float, sbbox)
                        n = len(stxt)
                        step = (sx1 - sx0) / max(1, n)
                        for k, ch in enumerate(stxt):
                            if ch in ("\r", "\n"):
                                continue
                            line_char_items.append(
                                (ch, (sx0 + k * step, sy0, sx0 + (k + 1) * step, sy1), sp_size)
                            )

            # 줄 앞뒤 불필요한 제어/공백 정리 (단, 순수 공백만 있는 줄은 건너뜀)
            if not any(not item[0].isspace() for item in line_char_items):
                continue

            # 앞뒤 공백 트림
            while line_char_items and line_char_items[0][0].isspace():
                line_char_items.pop(0)
            while line_char_items and line_char_items[-1][0].isspace():
                line_char_items.pop()

            if not line_char_items:
                continue

            # 이전 줄이 있었다면 줄바꿈 추가
            if chars:
                chars.append(CharBox("\n", None, line_counter - 1, block_counter))
                text_parts.append("\n")

            start_idx = len(chars)
            lx0, ly0, lx1, ly1 = 1e9, 1e9, -1e9, -1e9
            sizes: List[float] = []
            prev_x1: Optional[float] = None
            prev_was_space = False

            for ch, bbox, fsize in line_char_items:
                x0, y0, x1, y1 = bbox
                # 인접 문자 사이 시각적 간격이 크면 공백 자동 삽입 (단어 간격 누락 방지)
                if (
                    prev_x1 is not None
                    and not prev_was_space
                    and not ch.isspace()
                    and (x0 - prev_x1) > max(1.8, fsize * 0.24)
                ):
                    gap_box = (prev_x1, min(ly0 if ly0 < 1e8 else y0, y0), x0, max(ly1 if ly1 > -1e8 else y1, y1))
                    chars.append(CharBox(" ", gap_box, line_counter, block_counter))
                    text_parts.append(" ")

                # 연속 공백 2개 이상은 하나로 압축하되, 탭은 공백으로
                if ch.isspace():
                    if prev_was_space:
                        prev_x1 = max(prev_x1 or x1, x1)
                        continue
                    ch_norm = " "
                    prev_was_space = True
                else:
                    ch_norm = ch
                    prev_was_space = False

                chars.append(CharBox(ch_norm, bbox, line_counter, block_counter))
                text_parts.append(ch_norm)
                lx0 = min(lx0, x0)
                ly0 = min(ly0, y0)
                lx1 = max(lx1, x1)
                ly1 = max(ly1, y1)
                sizes.append(fsize)
                prev_x1 = x1

            end_idx = len(chars)
            if end_idx > start_idx:
                avg_size = sum(sizes) / len(sizes) if sizes else 10.0
                line_text = "".join(text_parts[start_idx:end_idx])
                lines_out.append(
                    LineInfo(
                        line_idx=line_counter,
                        block_idx=block_counter,
                        bbox=(lx0, ly0, lx1, ly1),
                        start_char=start_idx,
                        end_char=end_idx,
                        font_size=avg_size,
                        text=line_text,
                    )
                )
                line_counter += 1
                block_has_any = True

        if block_has_any:
            block_counter += 1

    layout.chars = chars
    layout.lines = lines_out
    layout.text = "".join(text_parts)
    layout.has_text = bool(lines_out)
    return layout


class PdfDocumentModel:
    """스레드 안전한 PDF 문서 모델 (PyMuPDF 기반)."""

    def __init__(
        self,
        data: bytes,
        name: str,
        file_path: Optional[str] = None,
        password: str = "",
        max_image_cache: int = 48,
    ):
        self.uid = uuid.uuid4().hex
        self.name = name
        self.file_path = file_path
        self._lock = threading.RLock()
        self._image_cache: OrderedDict[Tuple[int, int], bytes] = OrderedDict()
        self._thumb_cache: OrderedDict[int, bytes] = OrderedDict()
        self._max_image_cache = max_image_cache
        self._layouts: dict[int, PageTextLayout] = {}
        self._closed = False

        repaired, notes = normalize_pdf_bytes(data)
        self.repair_notes: List[str] = list(notes)
        self._raw_bytes = repaired

        try:
            doc = fitz.open(stream=repaired, filetype="pdf")
        except Exception as e:
            if file_path and os.path.isfile(file_path):
                try:
                    doc = fitz.open(file_path)
                except Exception as e2:
                    raise PdfLoadError(f"PDF 파일을 열 수 없습니다: {e2}") from e2
            else:
                raise PdfLoadError(f"PDF 파일을 열 수 없습니다: {e}") from e

        enc_meta = bool((doc.metadata or {}).get("encryption"))
        self.is_encrypted = bool(doc.is_encrypted or doc.needs_pass or enc_meta)
        self.copy_restricted = False

        if doc.needs_pass:
            ok = doc.authenticate(password or "")
            if not ok:
                doc.close()
                raise PdfLoadError(
                    "비밀번호가 설정된 PDF입니다.",
                    needs_password=True,
                )

        if self.is_encrypted:
            try:
                perms = int(doc.permissions)
                if not (perms & fitz.PDF_PERM_COPY):
                    self.copy_restricted = True
            except Exception:
                self.copy_restricted = True

        if doc.page_count <= 0:
            doc.close()
            raise PdfLoadError("페이지가 없는 빈 PDF 파일입니다.")

        self._doc: fitz.Document = doc
        self.page_count: int = doc.page_count
        self.page_sizes: List[Tuple[float, float]] = [
            (float(doc[i].rect.width), float(doc[i].rect.height))
            for i in range(self.page_count)
        ]

    def close(self):
        with self._lock:
            if not self._closed:
                self._closed = True
                try:
                    self._doc.close()
                except Exception:
                    pass
                self._image_cache.clear()
                self._thumb_cache.clear()
                self._layouts.clear()

    @property
    def note_summary(self) -> str:
        return " · ".join(self.repair_notes)

    def get_page_layout(self, page_index: int) -> PageTextLayout:
        with self._lock:
            if self._closed or not (0 <= page_index < self.page_count):
                return PageTextLayout(page_index=page_index, width=595.0, height=842.0)
            cached = self._layouts.get(page_index)
            if cached is not None:
                return cached
            layout = _extract_page_layout(self._doc[page_index], page_index)
            self._layouts[page_index] = layout
            return layout

    def ensure_all_layouts(self) -> Tuple[int, int]:
        """모든 페이지의 텍스트 레이아웃을 추출한다. -> (전체 줄 수, 텍스트 없는 페이지 수)"""
        total_lines = 0
        no_text_pages = 0
        for i in range(self.page_count):
            lo = self.get_page_layout(i)
            total_lines += len(lo.lines)
            if not lo.has_text:
                no_text_pages += 1
        return total_lines, no_text_pages

    def get_full_plain_text(self) -> str:
        parts = []
        for i in range(self.page_count):
            lo = self.get_page_layout(i)
            if lo.text:
                parts.append(lo.text)
        return "\n\n".join(parts)

    def render_page_rgb(self, page_index: int, zoom: float) -> Tuple[bytes, int, int, int]:
        """
        페이지를 RGB 바이트로 렌더링하여 (bytes, width, height, bytes_per_line) 반환.
        zoom은 0.05 단위로 양자화하여 캐시 효율을 높인다.
        """
        q_scale = max(25, min(600, int(round(zoom * 100 / 5) * 5)))
        actual_scale = q_scale / 100.0
        key = (page_index, q_scale)

        with self._lock:
            if self._closed or not (0 <= page_index < self.page_count):
                return b"", 0, 0, 0
            if key in self._image_cache:
                self._image_cache.move_to_end(key)
                return self._image_cache[key]  # type: ignore[return-value]

            page = self._doc[page_index]
            mat = fitz.Matrix(actual_scale, actual_scale)
            pix = page.get_pixmap(matrix=mat, alpha=False)
            result = (bytes(pix.samples), pix.width, pix.height, pix.stride)

            self._image_cache[key] = result  # type: ignore[assignment]
            while len(self._image_cache) > self._max_image_cache:
                self._image_cache.popitem(last=False)
            return result

    def render_thumbnail_rgb(self, page_index: int, max_width: int = 132) -> Tuple[bytes, int, int, int]:
        with self._lock:
            if self._closed or not (0 <= page_index < self.page_count):
                return b"", 0, 0, 0
            if page_index in self._thumb_cache:
                self._thumb_cache.move_to_end(page_index)
                return self._thumb_cache[page_index]  # type: ignore[return-value]

            page = self._doc[page_index]
            w = max(1.0, float(page.rect.width))
            scale = max(0.1, min(1.0, max_width / w))
            pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
            result = (bytes(pix.samples), pix.width, pix.height, pix.stride)

            self._thumb_cache[page_index] = result  # type: ignore[assignment]
            while len(self._thumb_cache) > 120:
                self._thumb_cache.popitem(last=False)
            return result

    def render_page_png(self, page_index: int, scale: float = 2.0) -> bytes:
        with self._lock:
            if self._closed or not (0 <= page_index < self.page_count):
                return b""
            page = self._doc[page_index]
            pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
            return pix.tobytes("png")

    def search(self, query: str, case_sensitive: bool = False) -> List[SearchMatch]:
        """전체 문서에서 문자열을 검색해 페이지별 정확한 하이라이트 사각형을 반환한다."""
        q = query.strip()
        if not q:
            return []
        needle = q if case_sensitive else q.lower()
        matches: List[SearchMatch] = []

        for pno in range(self.page_count):
            lo = self.get_page_layout(pno)
            if not lo.text:
                continue
            hay = lo.text if case_sensitive else lo.text.lower()
            pos = 0
            qlen = len(needle)
            while True:
                idx = hay.find(needle, pos)
                if idx < 0:
                    break
                rects = _merge_rects_by_line(lo.chars, idx, idx + qlen)
                if rects:
                    matches.append(
                        SearchMatch(
                            page_index=pno,
                            start_char=idx,
                            end_char=idx + qlen,
                            rects=rects,
                        )
                    )
                pos = idx + max(1, qlen)
        return matches

    def hit_test_char(self, page_index: int, pdf_x: float, pdf_y: float) -> Optional[int]:
        """
        PDF 포인트 좌표 (pdf_x, pdf_y)에서 가장 가까운 문자 인덱스를 찾는다.
        - 정확히 문자 박스 안에 있으면 즉시 반환
        - 같은 줄 위/옆에 있으면 줄 내 가장 가까운 문자 반환
        - 줄 사이나 여백이면 가장 가까운 줄의 문자 반환 (드래그 선택 연속성 보장)
        """
        lo = self.get_page_layout(page_index)
        if not lo.lines:
            return None

        # 1) 먼저 클릭 지점을 직접 포함하는 줄 탐색
        target_line: Optional[LineInfo] = None
        best_line_dist = float("inf")

        for ln in lo.lines:
            x0, y0, x1, y1 = ln.bbox
            pad_y = max(2.0, ln.font_size * 0.25)
            if (y0 - pad_y) <= pdf_y <= (y1 + pad_y):
                # 같은 Y 대역에 여러 단(2단 컬럼 등)이 있을 수 있으므로 X 거리로 판별
                dx = 0.0 if x0 <= pdf_x <= x1 else min(abs(pdf_x - x0), abs(pdf_x - x1))
                if dx < best_line_dist:
                    best_line_dist = dx
                    target_line = ln

        # 2) 직접 맞는 줄이 없으면 가장 가까운 줄 선택
        if target_line is None:
            for ln in lo.lines:
                x0, y0, x1, y1 = ln.bbox
                dy = 0.0 if y0 <= pdf_y <= y1 else min(abs(pdf_y - y0), abs(pdf_y - y1))
                dx = 0.0 if x0 <= pdf_x <= x1 else min(abs(pdf_x - x0), abs(pdf_x - x1))
                dist = dy * 4.0 + dx
                if dist < best_line_dist:
                    best_line_dist = dist
                    target_line = ln

        if target_line is None:
            return None

        # 3) 선택된 줄 안에서 가장 가까운 문자 찾기
        best_idx = target_line.start_char
        best_dx = float("inf")
        for i in range(target_line.start_char, target_line.end_char):
            cb = lo.chars[i]
            if cb.bbox is None:
                continue
            cx0, cy0, cx1, cy1 = cb.bbox
            if cx0 <= pdf_x <= cx1:
                return i
            mid = (cx0 + cx1) * 0.5
            d = abs(pdf_x - mid)
            if d < best_dx:
                best_dx = d
                best_idx = i
        return best_idx

    def is_over_text(self, page_index: int, pdf_x: float, pdf_y: float) -> bool:
        """마우스 커서가 텍스트 영역 위에 있는지 확인 (I-beam 커서 전환용)."""
        lo = self.get_page_layout(page_index)
        for ln in lo.lines:
            x0, y0, x1, y1 = ln.bbox
            if (x0 - 4.0) <= pdf_x <= (x1 + 4.0) and (y0 - 3.0) <= pdf_y <= (y1 + 3.0):
                return True
        return False

    def get_word_range(self, page_index: int, char_idx: int) -> Tuple[int, int]:
        """더블클릭 시 해당 위치의 단어 [start, end_inclusive] 반환."""
        lo = self.get_page_layout(page_index)
        if not lo.chars or not (0 <= char_idx < len(lo.chars)):
            return char_idx, char_idx

        def is_word_ch(c: str) -> bool:
            return c.isalnum() or c == "_" or ("\uac00" <= c <= "\ud7a3") or ("\u3131" <= c <= "\u318e")

        target_is_word = is_word_ch(lo.chars[char_idx].ch)
        s = char_idx
        e = char_idx
        while s > 0 and lo.chars[s - 1].ch != "\n" and is_word_ch(lo.chars[s - 1].ch) == target_is_word:
            if not target_is_word and lo.chars[s - 1].ch.isspace() != lo.chars[char_idx].ch.isspace():
                break
            s -= 1
        while e + 1 < len(lo.chars) and lo.chars[e + 1].ch != "\n" and is_word_ch(lo.chars[e + 1].ch) == target_is_word:
            if not target_is_word and lo.chars[e + 1].ch.isspace() != lo.chars[char_idx].ch.isspace():
                break
            e += 1
        return s, e

    def get_line_range(self, page_index: int, char_idx: int) -> Tuple[int, int]:
        """트리플클릭 시 해당 줄 전체 [start, end_inclusive] 반환."""
        lo = self.get_page_layout(page_index)
        if not lo.lines:
            return char_idx, char_idx
        for ln in lo.lines:
            if ln.start_char <= char_idx < ln.end_char:
                return ln.start_char, max(ln.start_char, ln.end_char - 1)
        return char_idx, char_idx

    def get_selection_rects(
        self,
        page_index: int,
        sel_start: Tuple[int, int],
        sel_end: Tuple[int, int],
    ) -> List[Tuple[float, float, float, float]]:
        """전역 선택 범위(sel_start <= sel_end, 둘 다 inclusive)에 대해 해당 페이지의 하이라이트 사각형 반환."""
        p_s, c_s = sel_start
        p_e, c_e = sel_end
        if page_index < p_s or page_index > p_e:
            return []
        lo = self.get_page_layout(page_index)
        if not lo.chars:
            return []
        start = c_s if page_index == p_s else 0
        end = (c_e + 1) if page_index == p_e else len(lo.chars)
        return _merge_rects_by_line(lo.chars, start, end)

    def get_selected_text(self, sel_start: Tuple[int, int], sel_end: Tuple[int, int]) -> str:
        """전역 선택 범위(sel_start <= sel_end, inclusive)의 텍스트를 추출한다."""
        p_s, c_s = sel_start
        p_e, c_e = sel_end
        parts: List[str] = []
        for pno in range(p_s, p_e + 1):
            lo = self.get_page_layout(pno)
            if not lo.text:
                continue
            start = c_s if pno == p_s else 0
            end = (c_e + 1) if pno == p_e else len(lo.text)
            seg = lo.text[max(0, start):min(len(lo.text), end)]
            if seg:
                parts.append(seg)
        return "\n\n".join(parts)

    # ---------- 내보내기 ----------

    def export_unlocked_pdf(self, dest_path: str) -> None:
        """암호/복사 제한이 제거되고 구조가 정리된 PDF로 저장한다."""
        with self._lock:
            if self._closed:
                raise RuntimeError("닫힌 문서입니다.")
            self._doc.save(
                dest_path,
                encryption=fitz.PDF_ENCRYPT_NONE,
                garbage=3,
                deflate=True,
                clean=True,
            )

    def export_plain_text(self, dest_path: str) -> None:
        text = self.get_full_plain_text()
        Path(dest_path).write_text(text, encoding="utf-8")

    def export_selectable_html(self, dest_path: str, scale: float = 2.0) -> None:
        """브라우저에서도 바로 열 수 있는 독립형 선택 가능 HTML 파일로 저장한다."""
        def pct(v: float, total: float) -> str:
            return f"{(v / max(1.0, total)) * 100.0:.4f}%"

        pages_html: List[str] = []
        for pno in range(self.page_count):
            lo = self.get_page_layout(pno)
            png = self.render_page_png(pno, scale=scale)
            b64 = base64.b64encode(png).decode("ascii")
            lines_html: List[str] = []
            for ln in lo.lines:
                x0, y0, x1, y1 = ln.bbox
                w_pct = pct(max(1.0, x1 - x0), lo.width)
                lines_html.append(
                    f'<div class="ln" style="left:{pct(x0, lo.width)};top:{pct(y0, lo.height)};'
                    f'width:{w_pct};font-size:{ln.font_size:.2f}em">{html_lib.escape(ln.text)}\n</div>'
                )
            pages_html.append(
                f'<div class="page" data-w="{lo.width:.2f}" data-h="{lo.height:.2f}">'
                f'<img src="data:image/png;base64,{b64}" alt="Page {pno + 1}">'
                f'<div class="layer">{"".join(lines_html)}</div></div>'
            )

        plain = html_lib.escape(self.get_full_plain_text())
        title = html_lib.escape(self.name)
        doc_html = f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><title>{title} — 텍스트 선택 뷰어</title>
<style>
  *{{box-sizing:border-box}}
  body{{margin:0;background:#eef1f5;font-family:'Malgun Gothic',sans-serif;color:#1a1a1a}}
  .toolbar{{position:sticky;top:0;z-index:20;display:flex;flex-wrap:wrap;gap:8px;align-items:center;padding:10px 16px;background:#fff;border-bottom:1px solid #d9dfe8}}
  .toolbar h1{{font-size:14px;margin:0 12px 0 0}}
  .tb{{border:1px solid #cfd7e3;background:#fff;border-radius:6px;padding:5px 10px;font-size:13px;cursor:pointer}}
  .tb.primary{{background:#2563eb;border-color:#2563eb;color:#fff}}
  .zoom{{font-size:13px;min-width:48px;text-align:center}}
  .hint{{font-size:12px;color:#64748b;margin-left:auto}}
  .stage{{padding:22px}}
  .page{{position:relative;background:#fff;margin:0 auto 20px;box-shadow:0 4px 20px rgba(15,23,42,.12)}}
  .page>img{{display:block;width:100%;height:auto;user-select:none;-webkit-user-drag:none;pointer-events:none}}
  .layer{{position:absolute;inset:0;overflow:hidden;color:transparent;cursor:text;font-family:'Malgun Gothic',sans-serif;line-height:1}}
  .layer .ln{{position:absolute;white-space:pre;transform-origin:0 0}}
  .layer ::selection{{background:rgba(37,99,235,.28);color:transparent}}
  #panel{{display:none;position:fixed;right:18px;top:64px;bottom:18px;width:380px;overflow:auto;background:#fff;border:1px solid #d9dfe8;border-radius:10px;padding:14px 16px;font-size:13px;box-shadow:0 10px 30px rgba(15,23,42,.15)}}
  #panel.open{{display:block}}
  #panel pre{{margin:0;white-space:pre-wrap;font-family:'Malgun Gothic',sans-serif;line-height:1.7}}
</style></head><body>
<div class="toolbar">
  <h1>{title}</h1>
  <button class="tb" id="zo">－</button><span class="zoom" id="zl">100%</span><button class="tb" id="zi">＋</button>
  <button class="tb" id="fit">화면에 맞추기</button>
  <button class="tb" id="tbtn">텍스트 패널</button>
  <button class="tb primary" id="copyAll">전체 텍스트 복사</button>
  <span class="hint">드래그 선택 · Ctrl+C · Ctrl+F</span>
</div>
<div class="stage" id="stage">{"".join(pages_html)}</div>
<div id="panel"><pre id="plain">{plain}</pre></div>
<script>
(function(){{
  var z=1, pages=[].slice.call(document.querySelectorAll('.page'));
  function layout(){{
    pages.forEach(function(p){{
      var w=parseFloat(p.dataset.w)||595;
      p.style.width=(w*z)+'px';
      p.style.fontSize=(p.clientWidth/w)+'px';
    }});
    document.getElementById('zl').textContent=Math.round(z*100)+'%';
  }}
  function setZoom(v){{ z=Math.max(0.4,Math.min(3,v)); requestAnimationFrame(layout); }}
  document.getElementById('zi').onclick=function(){{setZoom(z+0.1)}};
  document.getElementById('zo').onclick=function(){{setZoom(z-0.1)}};
  document.getElementById('fit').onclick=function(){{if(pages.length)setZoom((document.getElementById('stage').clientWidth-44)/(parseFloat(pages[0].dataset.w)||595))}};
  document.getElementById('tbtn').onclick=function(){{document.getElementById('panel').classList.toggle('open')}};
  document.getElementById('copyAll').onclick=function(){{
    var t=document.getElementById('plain').innerText;
    if(navigator.clipboard&&window.isSecureContext){{navigator.clipboard.writeText(t)}}
    else{{var a=document.createElement('textarea');a.value=t;document.body.appendChild(a);a.select();document.execCommand('copy');a.remove()}}
  }};
  window.addEventListener('resize',layout);
  window.addEventListener('load',layout);
  setZoom(1);
}})();
</script></body></html>"""
        Path(dest_path).write_text(doc_html, encoding="utf-8")


def open_pdf_file(path: str, password: str = "") -> PdfDocumentModel:
    """디스크 경로에서 PDF 파일을 직접 읽어 PdfDocumentModel을 생성한다."""
    p = Path(path)
    if not p.is_file():
        raise PdfLoadError(f"파일을 찾을 수 없습니다:\n{path}")
    try:
        data = p.read_bytes()
    except Exception as e:
        raise PdfLoadError(f"파일을 읽을 수 없습니다: {e}") from e
    return PdfDocumentModel(data, name=p.name, file_path=str(p), password=password)
