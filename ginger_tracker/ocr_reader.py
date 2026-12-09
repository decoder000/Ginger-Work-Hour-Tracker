"""Layer 3 — Targeted, Transition-Only Screen Text Reading (Windows Native OCR).

Provides a lightweight screen-reading fallback using Windows' built-in WinRT
``Windows.Media.Ocr.OcrEngine`` API (with optional dynamic fallback to
``winocr`` or ``rapidocr_onnxruntime`` if installed).

Strict performance & isolation guarantees:
* Invoked ONLY on the background worker thread during active transition windows
  (after Ctrl+D, after Ctrl+A, while awaiting confirmation, or immediately
  after submit confirmation) when Layer 1 (Win32) + Layer 2 (UIA) text is
  empty or ambiguous.
* Captures ONLY the target ``ginger-2025.exe`` HWND (or its owned modal popup /
  central dialog bounding box) — NEVER captures or OCRs the full desktop.
"""

from __future__ import annotations

import ctypes
import importlib
import logging
import sys
import time
import uuid
from ctypes import wintypes
from dataclasses import dataclass
from typing import Protocol

from .win32_enum import Rect, Win32RootWindow, rect_center_crop, rect_size

log = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"

PW_RENDERFULLCONTENT = 0x00000002
SRCCOPY = 0x00CC0020
HALFTONE = 4
BITMAP_PIXEL_FORMAT_BGRA8 = 87
BITMAP_ALPHA_MODE_IGNORE = 2
BITMAP_BUFFER_ACCESS_WRITE = 2
ASYNC_STATUS_STARTED = 0
ASYNC_STATUS_COMPLETED = 1

MAX_CAPTURE_WIDTH = 1440
MAX_CAPTURE_HEIGHT = 960
MIN_CAPTURE_DIM = 24


@dataclass(frozen=True)
class CapturedFrame:
    hwnd: int
    rect: Rect
    width: int
    height: int
    bgra: bytes


@dataclass(frozen=True)
class OcrSnapshot:
    invoked: bool = False
    target_hwnd: int = 0
    capture_rect: Rect = (0, 0, 0, 0)
    text: str = ""
    lines: tuple[str, ...] = ()
    engine: str = "none"
    elapsed_ms: float = 0.0
    error: str = ""


EMPTY_OCR_SNAPSHOT = OcrSnapshot(invoked=False)


class OcrBackend(Protocol):
    def recognize_window(
        self, root_win: Win32RootWindow, *, prefer_central_box: bool = False
    ) -> OcrSnapshot: ...
    def close(self) -> None: ...


# ----------------------------------------------------------------------
# Win32 GDI single-window / dialog-box frame capture (never full desktop)
# ----------------------------------------------------------------------
if IS_WINDOWS:
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    _ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    _combase = ctypes.WinDLL("combase", use_last_error=True)

    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

        @classmethod
        def from_str(cls, text: str) -> "_GUID":
            u = uuid.UUID(text)
            d1, d2, d3 = u.fields[:3]
            d4 = (ctypes.c_ubyte * 8)(*u.bytes[8:])
            return cls(d1, d2, d3, d4)

    class _BitmapPlaneDescription(ctypes.Structure):
        _fields_ = [
            ("StartIndex", ctypes.c_int),
            ("Width", ctypes.c_int),
            ("Height", ctypes.c_int),
            ("Stride", ctypes.c_int),
        ]

    _user32.IsWindow.argtypes = [wintypes.HWND]
    _user32.IsWindow.restype = wintypes.BOOL
    _user32.IsIconic.argtypes = [wintypes.HWND]
    _user32.IsIconic.restype = wintypes.BOOL
    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.GetWindowRect.restype = wintypes.BOOL
    _user32.GetDC.argtypes = [wintypes.HWND]
    _user32.GetDC.restype = wintypes.HDC
    _user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    _user32.ReleaseDC.restype = ctypes.c_int
    _user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    _user32.PrintWindow.restype = wintypes.BOOL

    _gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    _gdi32.CreateCompatibleDC.restype = wintypes.HDC
    _gdi32.DeleteDC.argtypes = [wintypes.HDC]
    _gdi32.DeleteDC.restype = wintypes.BOOL
    _gdi32.CreateDIBSection.argtypes = [
        wintypes.HDC,
        ctypes.POINTER(_BITMAPINFOHEADER),
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.HANDLE,
        wintypes.DWORD,
    ]
    _gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    _gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    _gdi32.SelectObject.restype = wintypes.HGDIOBJ
    _gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    _gdi32.DeleteObject.restype = wintypes.BOOL
    _gdi32.BitBlt.argtypes = [
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.DWORD,
    ]
    _gdi32.BitBlt.restype = wintypes.BOOL
    _gdi32.SetStretchBltMode.argtypes = [wintypes.HDC, ctypes.c_int]
    _gdi32.SetStretchBltMode.restype = ctypes.c_int
    _gdi32.StretchBlt.argtypes = [
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.DWORD,
    ]
    _gdi32.StretchBlt.restype = wintypes.BOOL

    _ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    _ole32.CoInitializeEx.restype = ctypes.c_long

    _combase.WindowsCreateString.argtypes = [
        wintypes.LPCWSTR,
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    _combase.WindowsCreateString.restype = ctypes.c_long
    _combase.WindowsDeleteString.argtypes = [ctypes.c_void_p]
    _combase.WindowsDeleteString.restype = ctypes.c_long
    _combase.WindowsGetStringRawBuffer.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.UINT),
    ]
    _combase.WindowsGetStringRawBuffer.restype = wintypes.LPCWSTR
    _combase.RoGetActivationFactory.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    _combase.RoGetActivationFactory.restype = ctypes.c_long

    _IID_IOCR_ENGINE_STATICS = _GUID.from_str("{5BFFA85A-3384-3540-9940-699120D428A8}")
    _IID_ISOFTWARE_BITMAP_FACTORY = _GUID.from_str("{C99FEB69-2D62-4D47-A6B3-4FDB6A07FDF8}")
    _IID_IMEMORY_BUFFER = _GUID.from_str("{FBC4DD2A-245B-11E4-AF98-689423260CF8}")
    _IID_IMEMORY_BUFFER_BYTE_ACCESS = _GUID.from_str("{5B0D3235-4DBA-4D44-865E-8F1D0E4FD04D}")
    _IID_ICLOSABLE = _GUID.from_str("{30D5A829-7FA4-4026-83BB-D75BAE4EA99E}")
    _IID_IASYNC_INFO = _GUID.from_str("{00000036-0000-0000-C000-000000000046}")

    def _vtbl(ptr: ctypes.c_void_p, index: int):
        table = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        return table[index]

    def _com_release(ptr: ctypes.c_void_p | None) -> None:
        if ptr is not None and ptr.value:
            try:
                rel = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(_vtbl(ptr, 2))
                rel(ptr)
            except Exception:
                pass
            ptr.value = None

    def _com_qi(ptr: ctypes.c_void_p, iid: "_GUID") -> ctypes.c_void_p:
        out = ctypes.c_void_p()
        qi = ctypes.WINFUNCTYPE(
            ctypes.c_long,
            ctypes.c_void_p,
            ctypes.POINTER(_GUID),
            ctypes.POINTER(ctypes.c_void_p),
        )(_vtbl(ptr, 0))
        hr = qi(ptr, ctypes.byref(iid), ctypes.byref(out))
        if hr != 0 or not out.value:
            return ctypes.c_void_p()
        return out

    def _com_close_and_release(ptr: ctypes.c_void_p | None) -> None:
        if ptr is None or not ptr.value:
            return
        closable = _com_qi(ptr, _IID_ICLOSABLE)
        if closable.value:
            try:
                close_fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(
                    _vtbl(closable, 6)
                )
                close_fn(closable)
            except Exception:
                pass
            _com_release(closable)
        _com_release(ptr)

    def _make_hstring(text: str) -> ctypes.c_void_p:
        hs = ctypes.c_void_p()
        if _combase.WindowsCreateString(text, len(text), ctypes.byref(hs)) != 0:
            return ctypes.c_void_p()
        return hs

    def _read_and_free_hstring(hs: ctypes.c_void_p) -> str:
        if not hs or not hs.value:
            return ""
        try:
            length = wintypes.UINT(0)
            buf = _combase.WindowsGetStringRawBuffer(hs, ctypes.byref(length))
            return ctypes.wstring_at(buf, length.value) if buf else ""
        finally:
            _combase.WindowsDeleteString(hs)


def _buffer_looks_blank(raw: bytes) -> bool:
    """Fast O(1) stride check to detect all-black PrintWindow swapchain output."""
    n = len(raw)
    if n < 16:
        return True
    mv = memoryview(raw)
    step = max(4, ((n // 256) // 4) * 4)
    for offset in range(0, n - 3, step):
        # Check B, G, R channels (skip alpha byte offset + 3)
        if mv[offset] or mv[offset + 1] or mv[offset + 2]:
            return False
    return True


def capture_hwnd_bgra(
    hwnd: int,
    *,
    crop_to_center: bool = False,
    allow_screen_blt: bool = True,
) -> CapturedFrame | None:
    """Capture ONLY ``hwnd`` (or its central dialog region) into a top-down
    BGRA8 buffer. Never captures the full desktop."""
    if not IS_WINDOWS or not hwnd or not _user32.IsWindow(hwnd) or _user32.IsIconic(hwnd):
        return None
    rc = wintypes.RECT()
    if not _user32.GetWindowRect(hwnd, ctypes.byref(rc)):
        return None
    win_rect: Rect = (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
    src_w, src_h = rect_size(win_rect)
    if src_w < MIN_CAPTURE_DIM or src_h < MIN_CAPTURE_DIM:
        return None

    target_rect = rect_center_crop(win_rect) if crop_to_center else win_rect
    cap_w, cap_h = rect_size(target_rect)
    if cap_w < MIN_CAPTURE_DIM or cap_h < MIN_CAPTURE_DIM:
        return None

    # Downscale oversized 4K editor windows gently so OCR finishes in <30 ms.
    scale = min(1.0, MAX_CAPTURE_WIDTH / cap_w, MAX_CAPTURE_HEIGHT / cap_h)
    out_w = max(MIN_CAPTURE_DIM, int(round(cap_w * scale)))
    out_h = max(MIN_CAPTURE_DIM, int(round(cap_h * scale)))

    hdc_screen = _user32.GetDC(None)
    if not hdc_screen:
        return None
    hdc_src = _gdi32.CreateCompatibleDC(hdc_screen)
    hdc_out = _gdi32.CreateCompatibleDC(hdc_screen) if (crop_to_center or scale < 1.0) else None

    src_bits = ctypes.c_void_p()
    out_bits = ctypes.c_void_p()
    hbmp_src = None
    hbmp_out = None
    old_src = None
    old_out = None
    try:
        bmi_src = _BITMAPINFOHEADER()
        bmi_src.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi_src.biWidth = src_w
        bmi_src.biHeight = -src_h
        bmi_src.biPlanes = 1
        bmi_src.biBitCount = 32
        hbmp_src = _gdi32.CreateDIBSection(
            hdc_src, ctypes.byref(bmi_src), 0, ctypes.byref(src_bits), None, 0
        )
        if not hbmp_src or not src_bits.value:
            return None
        old_src = _gdi32.SelectObject(hdc_src, hbmp_src)

        ok = bool(_user32.PrintWindow(hwnd, hdc_src, PW_RENDERFULLCONTENT))
        raw_probe = ctypes.string_at(src_bits, min(src_w * src_h * 4, 65536)) if ok else b""
        if (not ok or _buffer_looks_blank(raw_probe)) and allow_screen_blt:
            # Fallback strictly to this HWND's screen rectangle (never full desktop)
            _gdi32.BitBlt(
                hdc_src, 0, 0, src_w, src_h, hdc_screen, win_rect[0], win_rect[1], SRCCOPY
            )

        if hdc_out is None:
            raw = ctypes.string_at(src_bits, src_w * src_h * 4)
            if _buffer_looks_blank(raw):
                return None
            return CapturedFrame(hwnd=hwnd, rect=win_rect, width=src_w, height=src_h, bgra=raw)

        bmi_out = _BITMAPINFOHEADER()
        bmi_out.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi_out.biWidth = out_w
        bmi_out.biHeight = -out_h
        bmi_out.biPlanes = 1
        bmi_out.biBitCount = 32
        hbmp_out = _gdi32.CreateDIBSection(
            hdc_out, ctypes.byref(bmi_out), 0, ctypes.byref(out_bits), None, 0
        )
        if not hbmp_out or not out_bits.value:
            return None
        old_out = _gdi32.SelectObject(hdc_out, hbmp_out)

        off_x = target_rect[0] - win_rect[0]
        off_y = target_rect[1] - win_rect[1]
        if out_w == cap_w and out_h == cap_h:
            _gdi32.BitBlt(hdc_out, 0, 0, out_w, out_h, hdc_src, off_x, off_y, SRCCOPY)
        else:
            _gdi32.SetStretchBltMode(hdc_out, HALFTONE)
            _gdi32.StretchBlt(
                hdc_out, 0, 0, out_w, out_h, hdc_src, off_x, off_y, cap_w, cap_h, SRCCOPY
            )
        raw_out = ctypes.string_at(out_bits, out_w * out_h * 4)
        if _buffer_looks_blank(raw_out):
            return None
        return CapturedFrame(
            hwnd=hwnd, rect=target_rect, width=out_w, height=out_h, bgra=raw_out
        )
    finally:
        if old_out and hdc_out:
            _gdi32.SelectObject(hdc_out, old_out)
        if hbmp_out:
            _gdi32.DeleteObject(hbmp_out)
        if hdc_out:
            _gdi32.DeleteDC(hdc_out)
        if old_src and hdc_src:
            _gdi32.SelectObject(hdc_src, old_src)
        if hbmp_src:
            _gdi32.DeleteObject(hbmp_src)
        if hdc_src:
            _gdi32.DeleteDC(hdc_src)
        _user32.ReleaseDC(None, hdc_screen)


# ----------------------------------------------------------------------
# Native Windows.Media.Ocr WinRT engine (+ optional winocr/rapidocr adapter)
# ----------------------------------------------------------------------
class _WindowsNativeOcrBackend:
    """In-process ``Windows.Media.Ocr.OcrEngine`` reader for the worker thread."""

    def __init__(self, timeout_s: float = 0.75) -> None:
        self.timeout_s = timeout_s
        self._init_attempted = False
        self._sb_factory = ctypes.c_void_p()
        self._ocr_engine = ctypes.c_void_p()
        self._ext_kind: str = ""
        self._ext_runner = None

    def _ensure_init(self) -> bool:
        if self._ocr_engine.value or self._ext_runner is not None:
            return True
        if self._init_attempted:
            return False
        self._init_attempted = True

        if IS_WINDOWS:
            try:
                _ole32.CoInitializeEx(None, 0)
                hs_sb = _make_hstring("Windows.Graphics.Imaging.SoftwareBitmap")
                sb_fac = ctypes.c_void_p()
                hr_sb = _combase.RoGetActivationFactory(
                    hs_sb, ctypes.byref(_IID_ISOFTWARE_BITMAP_FACTORY), ctypes.byref(sb_fac)
                )
                if hs_sb.value:
                    _combase.WindowsDeleteString(hs_sb)

                hs_ocr = _make_hstring("Windows.Media.Ocr.OcrEngine")
                ocr_statics = ctypes.c_void_p()
                hr_ocr = _combase.RoGetActivationFactory(
                    hs_ocr, ctypes.byref(_IID_IOCR_ENGINE_STATICS), ctypes.byref(ocr_statics)
                )
                if hs_ocr.value:
                    _combase.WindowsDeleteString(hs_ocr)

                if hr_sb == 0 and sb_fac.value and hr_ocr == 0 and ocr_statics.value:
                    try_create = ctypes.WINFUNCTYPE(
                        ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
                    )(_vtbl(ocr_statics, 10))
                    eng = ctypes.c_void_p()
                    hr_eng = try_create(ocr_statics, ctypes.byref(eng))
                    _com_release(ocr_statics)
                    if hr_eng == 0 and eng.value:
                        self._sb_factory = sb_fac
                        self._ocr_engine = eng
                        return True
                _com_release(ocr_statics)
                _com_release(sb_fac)
            except Exception:
                log.debug("Native Windows.Media.Ocr init failed", exc_info=True)

        # Optional third-party fallback if installed in custom environments
        for mod_name in ("winocr", "rapidocr_onnxruntime"):
            try:
                mod = importlib.import_module(mod_name)
                if mod_name == "rapidocr_onnxruntime" and hasattr(mod, "RapidOCR"):
                    self._ext_kind = "rapidocr"
                    self._ext_runner = mod.RapidOCR()
                    return True
                if mod_name == "winocr" and hasattr(mod, "recognize_pil_sync"):
                    self._ext_kind = "winocr"
                    self._ext_runner = mod
                    return True
            except Exception:
                continue
        return False

    def _build_software_bitmap(self, frame: CapturedFrame) -> ctypes.c_void_p:
        create_with_alpha = ctypes.WINFUNCTYPE(
            ctypes.c_long,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_void_p),
        )(_vtbl(self._sb_factory, 7))
        sb = ctypes.c_void_p()
        hr = create_with_alpha(
            self._sb_factory,
            BITMAP_PIXEL_FORMAT_BGRA8,
            frame.width,
            frame.height,
            BITMAP_ALPHA_MODE_IGNORE,
            ctypes.byref(sb),
        )
        if hr != 0 or not sb.value:
            return ctypes.c_void_p()

        bmp_buf = ctypes.c_void_p()
        mem_buf = ctypes.c_void_p()
        mem_ref = ctypes.c_void_p()
        byte_acc = ctypes.c_void_p()
        try:
            lock_buf = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)
            )(_vtbl(sb, 15))
            if lock_buf(sb, BITMAP_BUFFER_ACCESS_WRITE, ctypes.byref(bmp_buf)) != 0 or not bmp_buf.value:
                _com_close_and_release(sb)
                return ctypes.c_void_p()

            get_plane = ctypes.WINFUNCTYPE(
                ctypes.c_long,
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.POINTER(_BitmapPlaneDescription),
            )(_vtbl(bmp_buf, 7))
            plane = _BitmapPlaneDescription()
            if get_plane(bmp_buf, 0, ctypes.byref(plane)) != 0:
                plane.StartIndex = 0
                plane.Stride = frame.width * 4

            mem_buf = _com_qi(bmp_buf, _IID_IMEMORY_BUFFER)
            if not mem_buf.value:
                _com_close_and_release(sb)
                return ctypes.c_void_p()

            create_ref = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
            )(_vtbl(mem_buf, 6))
            if create_ref(mem_buf, ctypes.byref(mem_ref)) != 0 or not mem_ref.value:
                _com_close_and_release(sb)
                return ctypes.c_void_p()

            byte_acc = _com_qi(mem_ref, _IID_IMEMORY_BUFFER_BYTE_ACCESS)
            if not byte_acc.value:
                _com_close_and_release(sb)
                return ctypes.c_void_p()

            get_buffer = ctypes.WINFUNCTYPE(
                ctypes.c_long,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.POINTER(wintypes.UINT),
            )(_vtbl(byte_acc, 3))
            dest_ptr = ctypes.c_void_p()
            cap = wintypes.UINT(0)
            if get_buffer(byte_acc, ctypes.byref(dest_ptr), ctypes.byref(cap)) != 0 or not dest_ptr.value:
                _com_close_and_release(sb)
                return ctypes.c_void_p()

            row_bytes = frame.width * 4
            dst_base = int(dest_ptr.value) + max(0, int(plane.StartIndex))
            dst_stride = int(plane.Stride) if plane.Stride >= row_bytes else row_bytes
            src_buf = ctypes.create_string_buffer(frame.bgra)
            src_base = ctypes.addressof(src_buf)

            if dst_stride == row_bytes and cap.value >= row_bytes * frame.height:
                ctypes.memmove(dst_base, src_base, row_bytes * frame.height)
            else:
                for row in range(frame.height):
                    dst_off = dst_base + row * dst_stride
                    if (dst_off - int(dest_ptr.value)) + row_bytes > cap.value:
                        break
                    ctypes.memmove(dst_off, src_base + row * row_bytes, row_bytes)
            return sb
        finally:
            _com_release(byte_acc)
            _com_close_and_release(mem_ref)
            _com_release(mem_buf)
            _com_close_and_release(bmp_buf)

    def recognize_bgra_frame(self, frame: CapturedFrame) -> OcrSnapshot:
        t0 = time.perf_counter()
        if not self._ensure_init():
            return OcrSnapshot(
                invoked=False,
                target_hwnd=frame.hwnd,
                capture_rect=frame.rect,
                engine="unavailable",
            )

        if self._ocr_engine.value:
            sb = self._build_software_bitmap(frame)
            if not sb.value:
                return OcrSnapshot(
                    invoked=True,
                    target_hwnd=frame.hwnd,
                    capture_rect=frame.rect,
                    engine="windows_media_ocr",
                    error="software_bitmap_failed",
                )
            async_op = ctypes.c_void_p()
            async_info = ctypes.c_void_p()
            ocr_result = ctypes.c_void_p()
            try:
                rec_async = ctypes.WINFUNCTYPE(
                    ctypes.c_long,
                    ctypes.c_void_p,
                    ctypes.c_void_p,
                    ctypes.POINTER(ctypes.c_void_p),
                )(_vtbl(self._ocr_engine, 6))
                if rec_async(self._ocr_engine, sb, ctypes.byref(async_op)) != 0 or not async_op.value:
                    return OcrSnapshot(
                        invoked=True,
                        target_hwnd=frame.hwnd,
                        capture_rect=frame.rect,
                        engine="windows_media_ocr",
                        error="recognize_async_failed",
                    )

                async_info = _com_qi(async_op, _IID_IASYNC_INFO)
                if not async_info.value:
                    return OcrSnapshot(
                        invoked=True,
                        target_hwnd=frame.hwnd,
                        capture_rect=frame.rect,
                        engine="windows_media_ocr",
                        error="async_info_qi_failed",
                    )

                get_status = ctypes.WINFUNCTYPE(
                    ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)
                )(_vtbl(async_info, 7))
                status = ctypes.c_int(ASYNC_STATUS_STARTED)
                deadline = time.perf_counter() + self.timeout_s
                while time.perf_counter() < deadline:
                    if get_status(async_info, ctypes.byref(status)) != 0:
                        break
                    if status.value != ASYNC_STATUS_STARTED:
                        break
                    time.sleep(0.003)

                if status.value != ASYNC_STATUS_COMPLETED:
                    return OcrSnapshot(
                        invoked=True,
                        target_hwnd=frame.hwnd,
                        capture_rect=frame.rect,
                        engine="windows_media_ocr",
                        elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                        error=f"async_status_{status.value}",
                    )

                get_results = ctypes.WINFUNCTYPE(
                    ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
                )(_vtbl(async_op, 8))
                if get_results(async_op, ctypes.byref(ocr_result)) != 0 or not ocr_result.value:
                    return OcrSnapshot(
                        invoked=True,
                        target_hwnd=frame.hwnd,
                        capture_rect=frame.rect,
                        engine="windows_media_ocr",
                        elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                        error="get_results_failed",
                    )

                get_text = ctypes.WINFUNCTYPE(
                    ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
                )(_vtbl(ocr_result, 8))
                hs_text = ctypes.c_void_p()
                text = ""
                if get_text(ocr_result, ctypes.byref(hs_text)) == 0 and hs_text.value:
                    text = _read_and_free_hstring(hs_text).strip()
                lines = tuple(ln.strip() for ln in text.splitlines() if ln.strip())
                return OcrSnapshot(
                    invoked=True,
                    target_hwnd=frame.hwnd,
                    capture_rect=frame.rect,
                    text=text,
                    lines=lines,
                    engine="windows_media_ocr",
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                )
            finally:
                _com_release(ocr_result)
                _com_release(async_info)
                _com_release(async_op)
                _com_close_and_release(sb)

        # External optional library fallback (winocr / rapidocr_onnxruntime)
        return self._run_external_fallback(frame, t0)

    def _run_external_fallback(self, frame: CapturedFrame, t0: float) -> OcrSnapshot:
        try:
            if self._ext_kind == "winocr":
                pil_img = importlib.import_module("PIL.Image")
                img = pil_img.frombytes(
                    "RGBA", (frame.width, frame.height), frame.bgra, "raw", "BGRA"
                )
                res = self._ext_runner.recognize_pil_sync(img)
                txt = str(getattr(res, "text", "") or "").strip()
                lines = tuple(ln.strip() for ln in txt.splitlines() if ln.strip())
                return OcrSnapshot(
                    invoked=True,
                    target_hwnd=frame.hwnd,
                    capture_rect=frame.rect,
                    text=txt,
                    lines=lines,
                    engine="winocr",
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                )
            if self._ext_kind == "rapidocr":
                np = importlib.import_module("numpy")
                arr = np.frombuffer(frame.bgra, dtype=np.uint8).reshape(
                    (frame.height, frame.width, 4)
                )[:, :, :3]
                result, _ = self._ext_runner(arr)
                lines = tuple(str(item[1]).strip() for item in (result or []) if item and item[1])
                return OcrSnapshot(
                    invoked=True,
                    target_hwnd=frame.hwnd,
                    capture_rect=frame.rect,
                    text="\n".join(lines),
                    lines=lines,
                    engine="rapidocr",
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                )
        except Exception as exc:
            return OcrSnapshot(
                invoked=True,
                target_hwnd=frame.hwnd,
                capture_rect=frame.rect,
                engine=self._ext_kind or "external",
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                error=str(exc),
            )
        return EMPTY_OCR_SNAPSHOT

    def recognize_window(
        self, root_win: Win32RootWindow, *, prefer_central_box: bool = False
    ) -> OcrSnapshot:
        if not IS_WINDOWS:
            return EMPTY_OCR_SNAPSHOT
        # If an owned modal popup is visible, capture ONLY that popup dialog HWND!
        target_hwnd = root_win.hwnd
        crop_center = prefer_central_box
        for pop in root_win.popups:
            pw, ph = rect_size(pop.rect)
            if pw >= MIN_CAPTURE_DIM and ph >= MIN_CAPTURE_DIM:
                target_hwnd = pop.hwnd
                crop_center = False
                break

        frame = capture_hwnd_bgra(
            target_hwnd,
            crop_to_center=crop_center,
            allow_screen_blt=root_win.is_foreground,
        )
        if frame is None:
            return OcrSnapshot(
                invoked=False,
                target_hwnd=target_hwnd,
                capture_rect=root_win.rect,
                engine="windows_media_ocr",
                error="capture_unavailable",
            )
        return self.recognize_bgra_frame(frame)

    def close(self) -> None:
        if IS_WINDOWS:
            _com_release(self._ocr_engine)
            _com_release(self._sb_factory)
        self._ext_runner = None
        self._init_attempted = False


class TransitionOcrReader:
    """Throttled Layer 3 OCR coordinator: ensures OCR runs ONLY during active
    transition windows and at a bounded per-HWND cadence."""

    def __init__(
        self,
        backend: OcrBackend | None = None,
        min_interval_s: float = 0.25,
    ) -> None:
        self._backend: OcrBackend = backend if backend is not None else _WindowsNativeOcrBackend()
        self.min_interval_s = max(0.0, float(min_interval_s))
        self._last_run_by_hwnd: dict[int, tuple[float, OcrSnapshot]] = {}
        self.total_invocations: int = 0

    def read_during_transition(
        self,
        root_win: Win32RootWindow,
        now: float,
        *,
        prefer_central_box: bool = False,
    ) -> OcrSnapshot:
        prev = self._last_run_by_hwnd.get(root_win.hwnd)
        if prev is not None and (now - prev[0]) < self.min_interval_s:
            return prev[1]
        snap = self._backend.recognize_window(root_win, prefer_central_box=prefer_central_box)
        if snap.invoked:
            self.total_invocations += 1
        self._last_run_by_hwnd[root_win.hwnd] = (now, snap)
        return snap

    def prune_hwnds(self, live_hwnds: set[int]) -> None:
        for h in list(self._last_run_by_hwnd):
            if h not in live_hwnds:
                self._last_run_by_hwnd.pop(h, None)

    def close(self) -> None:
        try:
            self._backend.close()
        except Exception:
            pass
