"""Layer 2 — Windows UI Automation (UIA) Control & Text Reader.

Inspects the active ``ginger-2025.exe`` window's UI Automation tree (and any
owned modal popup windows) on the background worker thread using pure ``ctypes``
COM ``IUIAutomation`` (``UIAutomationCore.dll``) with ``AutomationElementMode_None``
bulk property caching so cross-process queries complete in milliseconds without
holding live COM references inside ``ginger-2025.exe``.

Fails gracefully to Layer 1 + Layer 3 whenever a custom framework or widget
does not expose UIA nodes.
"""

from __future__ import annotations

import ctypes
import logging
import math
import re
import sys
import uuid
from ctypes import wintypes
from dataclasses import dataclass
from typing import Protocol, Sequence

from .win32_enum import Rect, Win32RootWindow, rect_contains, strip_win32_mnemonic

log = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"

# UIA ControlType IDs
UIA_BUTTON = 50000
UIA_EDIT = 50004
UIA_LIST_ITEM = 50007
UIA_LIST = 50008
UIA_MENU_BAR = 50010
UIA_MENU_ITEM = 50011
UIA_PROGRESS_BAR = 50012
UIA_STATUS_BAR = 50019
UIA_TEXT = 50020
UIA_TOOL_BAR = 50021
UIA_TREE = 50023
UIA_TREE_ITEM = 50024
UIA_CUSTOM = 50025
UIA_GROUP = 50026
UIA_DATA_GRID = 50028
UIA_DATA_ITEM = 50029
UIA_DOCUMENT = 50030
UIA_SPLIT_BUTTON = 50031
UIA_WINDOW = 50032
UIA_PANE = 50033
UIA_HEADER = 50034
UIA_TITLE_BAR = 50037

# UIA Property IDs
UIA_PROP_BOUNDING_RECT = 30001
UIA_PROP_CONTROL_TYPE = 30003
UIA_PROP_NAME = 30005
UIA_PROP_AUTOMATION_ID = 30011
UIA_PROP_CLASS_NAME = 30012
UIA_PROP_HELP_TEXT = 30013
UIA_PROP_VALUE_VALUE = 30045
UIA_PROP_LEGACY_NAME = 30092
UIA_PROP_LEGACY_VALUE = 30093

TREE_SCOPE_SUBTREE = 7
AUTOMATION_ELEMENT_MODE_NONE = 0

_CHROME_BUTTON_NAMES = frozenset(
    {"minimize", "maximize", "restore", "close", "system"}
)
_CHROME_AIDS = frozenset(
    {"menubar", "minimize", "maximize", "restore", "close", "titlebar"}
)
_DIALOG_HINTS = (
    "dialog",
    "modal",
    "popup",
    "overlay",
    "messagebox",
    "qmessagebox",
    "qprogressdialog",
    "#32770",
    "alert",
    "banner",
    "toast",
    "confirm",
    "notification",
)
_DIALOG_TEXT_KEYWORDS = (
    "downloading",
    "submitting",
    "topology",
    "are you sure",
    "do you want to",
    "confirm",
    "submit map",
    "submit task",
    "submit current",
    "cannot submit",
    "self-intersection",
    "self intersection",
    "overlap",
    "invalid geometry",
    "failed",
    "error",
)
_TASK_COUNT_RE = re.compile(
    r"\b(?:tasks?|loaded\s+tasks?|task\s+count|items?)\s*[:=(\[]\s*(\d+)\b"
    r"|\b(\d+)\s+tasks?\s*(?:loaded|active|in\s+list)?\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class UiaNode:
    control_type: int
    name: str = ""
    value: str = ""
    automation_id: str = ""
    class_name: str = ""
    rect: Rect = (0, 0, 0, 0)
    source_hwnd: int = 0
    is_popup: bool = False


@dataclass(frozen=True)
class UiaButtonInfo:
    label: str
    automation_id: str = ""
    rect: Rect = (0, 0, 0, 0)
    is_popup: bool = False


@dataclass(frozen=True)
class UiaSnapshot:
    available: bool = False
    status_texts: tuple[str, ...] = ()
    project_task_labels: tuple[str, ...] = ()
    task_list_count: int | None = None
    dialog_texts: tuple[str, ...] = ()
    buttons: tuple[UiaButtonInfo, ...] = ()
    all_texts: tuple[str, ...] = ()
    node_count: int = 0
    error: str = ""


EMPTY_UIA_SNAPSHOT = UiaSnapshot(available=False)


class UiaBackend(Protocol):
    def read_hwnd_nodes(
        self, hwnd: int, *, is_popup: bool = False, max_nodes: int = 260
    ) -> list[UiaNode]: ...
    def close(self) -> None: ...


def _is_chrome_node(node: UiaNode, win_title: str) -> bool:
    aid_l = node.automation_id.strip().casefold()
    name_l = node.name.strip().casefold()
    if aid_l in _CHROME_AIDS:
        return True
    if node.control_type in (UIA_MENU_BAR, UIA_MENU_ITEM) and name_l == "system":
        return True
    if node.control_type == UIA_BUTTON and name_l in _CHROME_BUTTON_NAMES:
        return True
    if node.control_type == UIA_TITLE_BAR:
        return True
    if node.control_type == UIA_WINDOW and not node.is_popup:
        # Root window node repeating its own Win32 caption is not inner UIA content
        if not name_l or name_l == (win_title or "").strip().casefold():
            return True
    return False


def parse_uia_nodes(root_win: Win32RootWindow, nodes: Sequence[UiaNode]) -> UiaSnapshot:
    """Categorize raw UIA nodes from a ``ginger-2025.exe`` window + its popups
    into status bar text, project/task labels, task list counts, dialog texts,
    and actionable dialog buttons."""
    if not nodes:
        return EMPTY_UIA_SNAPSHOT

    status_rects: list[Rect] = []
    dialog_rects: list[Rect] = []
    has_list_container = False
    list_item_count = 0
    parsed_text_count: int | None = None

    status_texts: list[str] = []
    project_task_labels: list[str] = []
    dialog_texts: list[str] = []
    buttons: list[UiaButtonInfo] = []
    all_texts: list[str] = []
    meaningful_nodes = 0

    def _add_unique(target: list[str], text: str) -> None:
        cleaned = text.strip()
        if cleaned and cleaned not in target:
            target.append(cleaned)

    # First pass: locate status bar and dialog/list containers.
    for node in nodes:
        cls_l = node.class_name.casefold()
        aid_l = node.automation_id.casefold()
        if node.control_type == UIA_STATUS_BAR or "status" in cls_l or "status" in aid_l:
            if node.rect != (0, 0, 0, 0):
                status_rects.append(node.rect)
        if node.is_popup or any(h in cls_l or h in aid_l for h in _DIALOG_HINTS):
            if node.rect != (0, 0, 0, 0):
                dialog_rects.append(node.rect)
        if node.control_type in (UIA_LIST, UIA_DATA_GRID, UIA_TREE):
            has_list_container = True
        elif node.control_type in (UIA_LIST_ITEM, UIA_DATA_ITEM, UIA_TREE_ITEM):
            list_item_count += 1

    # Second pass: classify content controls & texts.
    for node in nodes:
        if _is_chrome_node(node, root_win.title):
            continue

        cls_l = node.class_name.casefold()
        aid_l = node.automation_id.casefold()
        raw_texts = [t.strip() for t in (node.name, node.value) if t and t.strip()]

        if node.control_type in (UIA_BUTTON, UIA_SPLIT_BUTTON):
            btn_label = strip_win32_mnemonic(node.name or node.value)
            if btn_label or node.automation_id:
                meaningful_nodes += 1
                in_dlg = node.is_popup or any(
                    rect_contains(dr, (node.rect[0] + node.rect[2]) // 2, (node.rect[1] + node.rect[3]) // 2)
                    for dr in dialog_rects
                    if node.rect != (0, 0, 0, 0)
                )
                buttons.append(
                    UiaButtonInfo(
                        label=btn_label or node.automation_id,
                        automation_id=node.automation_id,
                        rect=node.rect,
                        is_popup=in_dlg,
                    )
                )
                if btn_label:
                    _add_unique(all_texts, btn_label)
                    if in_dlg:
                        _add_unique(dialog_texts, btn_label)
            continue

        if not raw_texts and node.control_type not in (
            UIA_LIST,
            UIA_DATA_GRID,
            UIA_TREE,
            UIA_LIST_ITEM,
            UIA_DATA_ITEM,
            UIA_TREE_ITEM,
            UIA_PROGRESS_BAR,
        ):
            continue

        meaningful_nodes += 1
        cx = (node.rect[0] + node.rect[2]) // 2
        cy = (node.rect[1] + node.rect[3]) // 2
        has_pt = node.rect != (0, 0, 0, 0)

        in_status = (
            node.control_type == UIA_STATUS_BAR
            or "status" in cls_l
            or "status" in aid_l
            or (has_pt and any(rect_contains(sr, cx, cy) for sr in status_rects))
        )
        in_dialog = (
            node.is_popup
            or any(h in cls_l or h in aid_l for h in _DIALOG_HINTS)
            or (has_pt and any(rect_contains(dr, cx, cy) for dr in dialog_rects))
        )

        for txt in raw_texts:
            norm = strip_win32_mnemonic(txt)
            if not norm:
                continue
            _add_unique(all_texts, norm)
            norm_l = norm.casefold()

            if parsed_text_count is None:
                m = _TASK_COUNT_RE.search(norm)
                if m:
                    num_str = m.group(1) or m.group(2)
                    if num_str is not None:
                        parsed_text_count = int(num_str)

            if in_dialog or any(kw in norm_l for kw in _DIALOG_TEXT_KEYWORDS):
                _add_unique(dialog_texts, norm)
            elif in_status:
                _add_unique(status_texts, norm)
            else:
                _add_unique(project_task_labels, norm)

    task_count: int | None = None
    if has_list_container or list_item_count > 0:
        task_count = list_item_count
    elif parsed_text_count is not None:
        task_count = parsed_text_count

    available = bool(
        meaningful_nodes > 0
        and (all_texts or buttons or task_count is not None)
    )
    return UiaSnapshot(
        available=available,
        status_texts=tuple(status_texts),
        project_task_labels=tuple(project_task_labels),
        task_list_count=task_count,
        dialog_texts=tuple(dialog_texts),
        buttons=tuple(buttons),
        all_texts=tuple(all_texts),
        node_count=len(nodes),
    )


# ----------------------------------------------------------------------
# Native COM IUIAutomation implementation (pure ctypes, zero external deps)
# ----------------------------------------------------------------------
if IS_WINDOWS:
    _ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    _oleaut32 = ctypes.WinDLL("oleaut32", use_last_error=True)
    _user32 = ctypes.WinDLL("user32", use_last_error=True)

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

    class _SAFEARRAYBOUND(ctypes.Structure):
        _fields_ = [("cElements", wintypes.ULONG), ("lLbound", wintypes.LONG)]

    class _SAFEARRAY(ctypes.Structure):
        _fields_ = [
            ("cDims", wintypes.USHORT),
            ("fFeatures", wintypes.USHORT),
            ("cbElements", wintypes.ULONG),
            ("cLocks", wintypes.ULONG),
            ("pvData", ctypes.c_void_p),
            ("rgsabound", _SAFEARRAYBOUND * 1),
        ]

    class _VARIANT(ctypes.Structure):
        class _U(ctypes.Union):
            _fields_ = [
                ("lVal", wintypes.LONG),
                ("bstrVal", wintypes.LPWSTR),
                ("llVal", ctypes.c_longlong),
                ("punkVal", ctypes.c_void_p),
                ("parray", ctypes.POINTER(_SAFEARRAY)),
            ]

        _fields_ = [
            ("vt", wintypes.WORD),
            ("wReserved1", wintypes.WORD),
            ("wReserved2", wintypes.WORD),
            ("wReserved3", wintypes.WORD),
            ("u", _U),
        ]

    _ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    _ole32.CoInitializeEx.restype = ctypes.c_long
    _ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(_GUID),
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    _ole32.CoCreateInstance.restype = ctypes.c_long
    _oleaut32.VariantInit.argtypes = [ctypes.POINTER(_VARIANT)]
    _oleaut32.VariantClear.argtypes = [ctypes.POINTER(_VARIANT)]
    _user32.IsWindow.argtypes = [wintypes.HWND]
    _user32.IsWindow.restype = wintypes.BOOL

    _CLSID_CUIAUTOMATION = _GUID.from_str("{FF48DBA4-60EF-4201-AA87-54103EEF594E}")
    _IID_IUIAUTOMATION = _GUID.from_str("{30CBE57D-D9D0-452A-AB13-7AC5AC4825EE}")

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


class _ComUiaBackend:
    """Thread-affine COM ``IUIAutomation`` reader for the background worker."""

    def __init__(self) -> None:
        self._initialized = False
        self._failed_init = False
        self._uia = ctypes.c_void_p()
        self._true_cond = ctypes.c_void_p()
        self._cache_req = ctypes.c_void_p()

    def _ensure_init(self) -> bool:
        if not IS_WINDOWS or self._failed_init:
            return False
        if self._initialized and self._uia.value:
            return True
        try:
            # COINIT_MULTITHREADED (0x0); RPC_E_CHANGED_MODE (0x80010106) is also safe to use
            _ole32.CoInitializeEx(None, 0)
            uia = ctypes.c_void_p()
            hr = _ole32.CoCreateInstance(
                ctypes.byref(_CLSID_CUIAUTOMATION),
                None,
                1,
                ctypes.byref(_IID_IUIAUTOMATION),
                ctypes.byref(uia),
            )
            if hr != 0 or not uia.value:
                self._failed_init = True
                return False

            create_cache = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
            )(_vtbl(uia, 20))
            create_true = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
            )(_vtbl(uia, 21))

            cond = ctypes.c_void_p()
            req = ctypes.c_void_p()
            if create_true(uia, ctypes.byref(cond)) != 0 or create_cache(uia, ctypes.byref(req)) != 0:
                _com_release(cond)
                _com_release(req)
                _com_release(uia)
                self._failed_init = True
                return False

            add_prop = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_int)(
                _vtbl(req, 3)
            )
            put_mode = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_int)(
                _vtbl(req, 11)
            )
            for pid in (
                UIA_PROP_BOUNDING_RECT,
                UIA_PROP_CONTROL_TYPE,
                UIA_PROP_NAME,
                UIA_PROP_AUTOMATION_ID,
                UIA_PROP_CLASS_NAME,
                UIA_PROP_HELP_TEXT,
                UIA_PROP_VALUE_VALUE,
                UIA_PROP_LEGACY_NAME,
                UIA_PROP_LEGACY_VALUE,
            ):
                add_prop(req, pid)
            put_mode(req, AUTOMATION_ELEMENT_MODE_NONE)

            self._uia = uia
            self._true_cond = cond
            self._cache_req = req
            self._initialized = True
            return True
        except Exception:
            log.debug("COM IUIAutomation init failed", exc_info=True)
            self._failed_init = True
            return False

    @staticmethod
    def _read_cached_str(item: ctypes.c_void_p, get_prop_fn, prop_id: int) -> str:
        v = _VARIANT()
        _oleaut32.VariantInit(ctypes.byref(v))
        try:
            if get_prop_fn(item, prop_id, ctypes.byref(v)) == 0 and v.vt == 8 and v.u.bstrVal:
                return str(v.u.bstrVal)
            return ""
        finally:
            _oleaut32.VariantClear(ctypes.byref(v))

    @staticmethod
    def _read_cached_int(item: ctypes.c_void_p, get_prop_fn, prop_id: int) -> int:
        v = _VARIANT()
        _oleaut32.VariantInit(ctypes.byref(v))
        try:
            if get_prop_fn(item, prop_id, ctypes.byref(v)) == 0 and v.vt == 3:
                return int(v.u.lVal)
            return 0
        finally:
            _oleaut32.VariantClear(ctypes.byref(v))

    @staticmethod
    def _read_cached_rect(item: ctypes.c_void_p, get_prop_fn) -> Rect:
        v = _VARIANT()
        _oleaut32.VariantInit(ctypes.byref(v))
        try:
            if (
                get_prop_fn(item, UIA_PROP_BOUNDING_RECT, ctypes.byref(v)) == 0
                and v.vt == 0x2005
                and v.u.parray
            ):
                sa = v.u.parray.contents
                if sa.cDims == 1 and sa.rgsabound[0].cElements >= 4 and sa.pvData:
                    vals = (ctypes.c_double * 4).from_address(sa.pvData)
                    l_f, t_f, w_f, h_f = vals[0], vals[1], vals[2], vals[3]
                    if all(math.isfinite(x) for x in (l_f, t_f, w_f, h_f)) and w_f > 0 and h_f > 0:
                        left, top = int(round(l_f)), int(round(t_f))
                        return (left, top, left + int(round(w_f)), top + int(round(h_f)))
            return (0, 0, 0, 0)
        finally:
            _oleaut32.VariantClear(ctypes.byref(v))

    def read_hwnd_nodes(
        self, hwnd: int, *, is_popup: bool = False, max_nodes: int = 260
    ) -> list[UiaNode]:
        if not IS_WINDOWS or not hwnd or not self._ensure_init():
            return []
        if not _user32.IsWindow(hwnd):
            return []

        el = ctypes.c_void_p()
        arr = ctypes.c_void_p()
        out: list[UiaNode] = []
        try:
            elem_from_handle = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, wintypes.HWND, ctypes.POINTER(ctypes.c_void_p)
            )(_vtbl(self._uia, 6))
            if elem_from_handle(self._uia, hwnd, ctypes.byref(el)) != 0 or not el.value:
                return []

            find_all_cache = ctypes.WINFUNCTYPE(
                ctypes.c_long,
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            )(_vtbl(el, 8))
            hr = find_all_cache(
                el, TREE_SCOPE_SUBTREE, self._true_cond, self._cache_req, ctypes.byref(arr)
            )
            if hr != 0 or not arr.value:
                return []

            get_len = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)
            )(_vtbl(arr, 3))
            get_elem = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)
            )(_vtbl(arr, 4))

            count = ctypes.c_int(0)
            if get_len(arr, ctypes.byref(count)) != 0 or count.value <= 0:
                return []

            limit = min(int(count.value), max_nodes)
            get_prop_proto = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(_VARIANT)
            )
            for idx in range(limit):
                item = ctypes.c_void_p()
                if get_elem(arr, idx, ctypes.byref(item)) != 0 or not item.value:
                    continue
                try:
                    get_prop = get_prop_proto(_vtbl(item, 12))
                    ct = self._read_cached_int(item, get_prop, UIA_PROP_CONTROL_TYPE)
                    name = (
                        self._read_cached_str(item, get_prop, UIA_PROP_NAME)
                        or self._read_cached_str(item, get_prop, UIA_PROP_LEGACY_NAME)
                        or self._read_cached_str(item, get_prop, UIA_PROP_HELP_TEXT)
                    )
                    val = (
                        self._read_cached_str(item, get_prop, UIA_PROP_VALUE_VALUE)
                        or self._read_cached_str(item, get_prop, UIA_PROP_LEGACY_VALUE)
                    )
                    aid = self._read_cached_str(item, get_prop, UIA_PROP_AUTOMATION_ID)
                    cls = self._read_cached_str(item, get_prop, UIA_PROP_CLASS_NAME)
                    rect = self._read_cached_rect(item, get_prop)
                    out.append(
                        UiaNode(
                            control_type=ct,
                            name=name,
                            value=val,
                            automation_id=aid,
                            class_name=cls,
                            rect=rect,
                            source_hwnd=hwnd,
                            is_popup=is_popup,
                        )
                    )
                finally:
                    _com_release(item)
        except Exception:
            log.debug("UIA read_hwnd_nodes failed for hwnd=%s", hwnd, exc_info=True)
        finally:
            _com_release(arr)
            _com_release(el)
        return out

    def close(self) -> None:
        if not IS_WINDOWS:
            return
        _com_release(self._cache_req)
        _com_release(self._true_cond)
        _com_release(self._uia)
        self._initialized = False


class UiaWindowReader:
    """High-level Layer 2 reader inspecting a ``Win32RootWindow`` and its popups."""

    def __init__(self, backend: UiaBackend | None = None, max_nodes_per_hwnd: int = 260) -> None:
        self._backend: UiaBackend = backend if backend is not None else _ComUiaBackend()
        self.max_nodes_per_hwnd = max_nodes_per_hwnd

    def inspect_window(self, root_win: Win32RootWindow) -> UiaSnapshot:
        try:
            nodes: list[UiaNode] = []
            # Read owned modal popups first so dialog controls are never truncated.
            for pop in root_win.popups:
                nodes.extend(
                    self._backend.read_hwnd_nodes(
                        pop.hwnd, is_popup=True, max_nodes=self.max_nodes_per_hwnd
                    )
                )
            nodes.extend(
                self._backend.read_hwnd_nodes(
                    root_win.hwnd, is_popup=False, max_nodes=self.max_nodes_per_hwnd
                )
            )
            return parse_uia_nodes(root_win, nodes)
        except Exception as exc:
            log.debug("UIA inspect_window graceful fallback for %s: %s", root_win.window_key, exc)
            return UiaSnapshot(available=False, error=str(exc))

    def close(self) -> None:
        try:
            self._backend.close()
        except Exception:
            pass
