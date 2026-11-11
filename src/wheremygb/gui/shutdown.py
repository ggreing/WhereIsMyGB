"""Keep a move from being cut off by a sign-out, a shutdown or the installer (DESIGN §10.5).

Three guards are active only while items are being moved, and only in a real Windows
window. Offscreen tests and other operating systems get disabled stand-ins that never
call Windows:

* **Session end.** Windows asks every top-level window before the session ends
  (``WM_QUERYENDSESSION``; the Restart Manager, which the installer uses through
  ``CloseApplications``, sends the same message with ``ENDSESSION_CLOSEAPP``). While a
  move runs, :func:`blocks_query_end_session` makes the app's native event filter
  consume that message and answer FALSE, *before* Qt sees it. Qt's own handler is not
  used for this: after a veto through ``commitDataRequest`` it keeps answering with the
  cached "cancelled" state until a ``WM_ENDSESSION`` arrives, which could refuse later
  sign-outs as well.
* **Block reason.** :class:`ShutdownBlock` registers a reason for the window with
  ``ShutdownBlockReasonCreate``. Windows shows it on its sign-out/shutdown screen ("This
  app is preventing you from signing out") and nowhere else; the installer never shows it.
* **Installer.** :class:`MoveMutex` holds the named mutex :data:`MOVE_MUTEX_NAME` in the
  session namespace. The Inno Setup script checks it (``AppMutex`` at start-up,
  ``CheckForMutexes`` before installing and in ``InitializeUninstall``) and does not
  upgrade or uninstall while it exists, so no bundle file is deleted from under a move.

This module does not import Qt; every Windows function is replaced in tests.
"""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Callable

__all__ = [
    "MOVE_MUTEX_NAME",
    "NATIVE_WINDOW_MESSAGE",
    "WM_QUERYENDSESSION",
    "MoveMutex",
    "ShutdownBlock",
    "blocks_query_end_session",
    "message_id",
]

MOVE_MUTEX_NAME = "WhereDidMyGBGo.MoveInProgress"
"""Exists while items are being moved (no ``Global\\`` prefix: the session namespace,
where the per-user installer looks). The ``.iss`` defines the same name (tested)."""
WM_QUERYENDSESSION = 0x0011
NATIVE_WINDOW_MESSAGE = b"windows_generic_MSG"
"""``nativeEventFilter`` event type of messages to a Qt window procedure."""


class _Msg(ctypes.Structure):
    """The start of the Win32 ``MSG`` structure (``hwnd``, ``message``)."""

    _fields_ = (("hwnd", ctypes.c_void_p), ("message", ctypes.c_uint32))


def message_id(address: int) -> int:
    """``MSG.message`` of the ``MSG`` at ``address`` (the ``message`` pointer of
    ``nativeEventFilter``)."""
    return int(_Msg.from_address(address).message)


def blocks_query_end_session(
    event_type: bytes,
    message: int,
    *,
    moving: bool,
    read: Callable[[int], int] = message_id,
) -> bool:
    """True when the native message is ``WM_QUERYENDSESSION`` to a window while items are
    being moved: the filter then consumes it and answers 0 (FALSE, do not end the
    session). Otherwise False, and Qt handles the message as usual."""
    if not moving or event_type != NATIVE_WINDOW_MESSAGE or not message:
        return False
    return read(message) == WM_QUERYENDSESSION


def _no_create(_hwnd: int, _reason: str) -> int:
    return 0


def _no_destroy(_hwnd: int) -> int:
    return 0


class ShutdownBlock:
    """``ShutdownBlockReasonCreate`` / ``ShutdownBlockReasonDestroy`` for one window."""

    def __init__(
        self,
        create: Callable[[int, str], int],
        destroy: Callable[[int], int],
        *,
        enabled: bool = True,
    ) -> None:
        self.create = create
        self.destroy = destroy
        self.enabled = enabled
        """False: nothing is ever called (not Windows, or not the ``windows`` Qt platform)."""
        self._hwnd: int | None = None

    @classmethod
    def disabled(cls) -> ShutdownBlock:
        return cls(_no_create, _no_destroy, enabled=False)

    @classmethod
    def load(cls, platform_name: str) -> ShutdownBlock:
        """The real user32 functions when the window is a native Windows window (Qt
        platform ``windows``); a disabled block otherwise (offscreen tests, other OSes)."""
        if sys.platform == "win32" and platform_name == "windows":
            from ctypes import wintypes

            try:
                user32 = ctypes.WinDLL("user32", use_last_error=True)
                create = user32.ShutdownBlockReasonCreate
                destroy = user32.ShutdownBlockReasonDestroy
            except (OSError, AttributeError):  # pragma: no cover - every Windows 10+ has them
                return cls.disabled()
            create.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
            create.restype = wintypes.BOOL
            destroy.argtypes = [wintypes.HWND]
            destroy.restype = wintypes.BOOL
            return cls(create, destroy)
        return cls.disabled()

    @property
    def active(self) -> bool:
        return self._hwnd is not None

    def start(self, hwnd: int, reason: str) -> bool:
        """Register ``reason`` for ``hwnd`` (best effort: False when Windows refused)."""
        if not self.enabled:
            return False
        self.stop()
        if not self.create(hwnd, reason):
            return False
        self._hwnd = hwnd
        return True

    def stop(self) -> None:
        """Remove the reason registered by :meth:`start`, if any."""
        hwnd, self._hwnd = self._hwnd, None
        if hwnd is not None:
            self.destroy(hwnd)


def _no_mutex(_name: str) -> int:
    return 0


def _no_close(_handle: int) -> int:
    return 0


class MoveMutex:
    """The named mutex :data:`MOVE_MUTEX_NAME` while a move runs (``CreateMutexW`` /
    ``CloseHandle``).

    The mutex is created without an initial owner: the installer only checks that it
    exists, so there is nothing to release, and closing the only handle removes it.
    """

    def __init__(
        self,
        create: Callable[[str], int],
        close: Callable[[int], int],
        *,
        name: str = MOVE_MUTEX_NAME,
        enabled: bool = True,
    ) -> None:
        self.create = create
        self.close = close
        self.name = name
        self.enabled = enabled
        """False: nothing is ever called (not Windows, or not the ``windows`` Qt platform)."""
        self._handle: int | None = None

    @classmethod
    def disabled(cls) -> MoveMutex:
        return cls(_no_mutex, _no_close, enabled=False)

    @classmethod
    def load(cls, platform_name: str) -> MoveMutex:
        """``CreateMutexW(NULL, FALSE, name)`` and ``CloseHandle`` from kernel32 for a
        native Windows window (Qt platform ``windows``); disabled otherwise."""
        if sys.platform == "win32" and platform_name == "windows":
            from ctypes import wintypes

            try:
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                create_mutex = kernel32.CreateMutexW
                close_handle = kernel32.CloseHandle
            except (OSError, AttributeError):  # pragma: no cover - always in kernel32
                return cls.disabled()
            create_mutex.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
            create_mutex.restype = wintypes.HANDLE
            close_handle.argtypes = [wintypes.HANDLE]
            close_handle.restype = wintypes.BOOL

            def create(name: str) -> int:
                return int(create_mutex(None, False, name) or 0)

            return cls(create, close_handle)
        return cls.disabled()

    @property
    def active(self) -> bool:
        return self._handle is not None

    def acquire(self) -> bool:
        """Create the mutex (best effort: False when Windows refused)."""
        if not self.enabled:
            return False
        self.release()
        handle = self.create(self.name)
        if not handle:
            return False
        self._handle = handle
        return True

    def release(self) -> None:
        """Close the handle of :meth:`acquire`, if any (the mutex then disappears)."""
        handle, self._handle = self._handle, None
        if handle is not None:
            self.close(handle)
