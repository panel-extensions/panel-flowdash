"""Thread pools shared by every session of the process."""

from __future__ import annotations

import concurrent.futures
import contextvars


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
