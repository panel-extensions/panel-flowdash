"""Thread pools and free-threaded import helpers shared across sessions."""

from __future__ import annotations

import concurrent.futures
import contextvars
import importlib
import importlib.abc
import sys
import sysconfig
import threading


class SharedThreadPool(concurrent.futures.ThreadPoolExecutor):
    """A thread pool whose threads start with an empty context, whichever call starts them.

    On free-threaded Python a new thread starts with a copy of the starting
    thread's context (``sys.flags.thread_inherit_context``), and a pool starts
    its threads in ``submit``. A pool that sessions share would then keep the
    context variables of the session whose task happened to start a thread
    and show them to every later task on it. Tasks that need a context pass
    one, e.g. ``pool.submit(context.run, fn)``.
    """

    def submit(self, fn, /, *args, **kwargs):
        return contextvars.Context().run(super().submit, fn, *args, **kwargs)


def gil_disabled() -> bool:
    """Return whether this interpreter is a free-threaded build running with the GIL off."""
    return bool(sysconfig.get_config_var("Py_GIL_DISABLED")) and not sys._is_gil_enabled()


class _ExtensionBlocker(importlib.abc.MetaPathFinder):
    """Hide named optional C extensions on the thread currently running an import."""

    def __init__(self) -> None:
        self._local = threading.local()

    def find_spec(self, fullname, path, target=None):
        blocked = getattr(self._local, "blocked", None)
        if blocked:
            for prefix in blocked:
                if fullname == prefix or fullname.startswith(prefix + "."):
                    raise ModuleNotFoundError(
                        f"{fullname!r} skipped while the GIL is disabled", name=fullname
                    )
        return None


_BLOCKER_LOCK = threading.Lock()
_BLOCKER: _ExtensionBlocker | None = None


def _blocker() -> _ExtensionBlocker:
    global _BLOCKER
    blocker = _BLOCKER
    if blocker is not None:
        return blocker
    with _BLOCKER_LOCK:
        if _BLOCKER is None:
            _BLOCKER = _ExtensionBlocker()
            sys.meta_path.insert(0, _BLOCKER)
        return _BLOCKER


def import_without_extensions(name: str, blocked: tuple[str, ...]):
    """Import *name*, hiding optional C extensions in *blocked* while the GIL is off.

    Several packages (``ruamel.yaml``, ``openpyxl``, ``fontTools`` via
    ``weasyprint``) opportunistically import ``_ruamel_yaml`` or ``lxml.etree``
    at module import time whenever they are installed, which re-enables the GIL
    on free-threaded builds even when pure-Python paths are used (and
    ``openpyxl`` evaluates ``lxml_available()`` before checking
    ``OPENPYXL_LXML``). On GIL builds this is a plain ``importlib.import_module``.
    """
    if not gil_disabled():
        return importlib.import_module(name)
    blocker = _blocker()
    previous = getattr(blocker._local, "blocked", ())
    blocker._local.blocked = (*previous, *blocked)
    try:
        return importlib.import_module(name)
    finally:
        blocker._local.blocked = previous
