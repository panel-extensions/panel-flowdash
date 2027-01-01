"""A dashboard store that keeps each dashboard as a JSON file in a folder."""

from __future__ import annotations

import contextlib
import dataclasses
import errno
import itertools
import json
import logging
import os
import re
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt

from panel_flowdash.asset_store import (
    DASHBOARD_KIND,
    MALFORMED_ERRORS,
    REPORT_KIND,
    AssetConflictError,
    AssetModel,
    AssetStoreError,
    BaseAssetStore,
    _decode_comments,
    _decode_revision,
    blank_report,
    check_model_version,
    check_revision,
    decode_kind,
    decode_model,
    initial_permission,
)
from panel_flowdash.auth import Identity, Permission
from panel_flowdash.project import _retry_sharing

log = logging.getLogger(__name__)

# The id becomes a file name, so it may not contain separators or lead with a dot.
_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")

# A virus scanner or another reader can hold the target open for a few milliseconds
# on Windows, which makes ``os.replace`` raise ``PermissionError``.
_REPLACE_TRIES = 5
_REPLACE_PAUSE = 0.02

# An empty <id>.json older than this is a reservation whose writer crashed before
# filling it in (see ``_claim``); it holds the id until someone removes it.
_STALE_RESERVATION_NS = 5_000_000_000

# Windows cannot lock a directory, so writers there lock this file in the folder.
_LOCK_FILE = ".flowdash.lock"

# How long a writer waits for another process to release the folder lock, and the
# pauses between attempts, doubling from the first to the cap.
_LOCK_TIMEOUT = 30.0
_LOCK_PAUSE = 0.01
_LOCK_PAUSE_MAX = 0.5

# What a non-blocking lock attempt raises while another process holds the lock
# (msvcrt raises EACCES, or EDEADLOCK for its blocking mode). Any other error means
# the file system cannot lock at all.
_LOCK_BUSY = frozenset(
    {errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES, getattr(errno, "EDEADLOCK", errno.EDEADLK)}
)

# The folder, inside the store's, holding each dashboard's edit history as <id>.jsonl.
_HISTORY_DIR = ".history"
_COMMENTS_DIR = ".comments"


class _ReadOnlyError(AssetStoreError, PermissionError):
    pass


class _MissingFolderError(AssetStoreError, FileNotFoundError):
    pass


class _LockTimeoutError(AssetStoreError, TimeoutError):
    pass


def _model_json(model: AssetModel, **metadata) -> str:
    fields = model.to_dict()
    if model._creation_id is not None:
        fields["creation_id"] = model._creation_id
    fields.update(metadata)
    return json.dumps(fields, indent=2, ensure_ascii=False, sort_keys=True) + "\n"


def _decode_model(fields: dict, warn) -> AssetModel:
    model = decode_model(fields, warn)
    model._creation_id = fields.get("creation_id")
    if model.revision is None:
        model.revision = 0
    return model


def _history_line(record: dict) -> str:
    return json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n"


def _decode_history(text: str) -> list[dict]:
    records = []
    for line in text.splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            # A line cut short by a crash while it was appended.
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def _slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")


def _replace(tmp: str, target: Path) -> None:
    for attempt in range(1, _REPLACE_TRIES + 1):
        try:
            os.replace(tmp, target)
            return
        except PermissionError:
            if attempt == _REPLACE_TRIES:
                raise
            time.sleep(_REPLACE_PAUSE)


def _try_lock_file(fd: int) -> None:
    """Take the lock without waiting, raising an OSError in ``_LOCK_BUSY`` if it is held."""
    if fcntl is not None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    else:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)


def _lock_file(fd: int, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    pause = _LOCK_PAUSE
    while True:
        try:
            _try_lock_file(fd)
            return
        except OSError as exc:
            if exc.errno not in _LOCK_BUSY:
                raise
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        time.sleep(min(pause, remaining))
        pause = min(pause * 2, _LOCK_PAUSE_MAX)


def _unlock_file(fd: int) -> None:
    if fcntl is not None:
        fcntl.flock(fd, fcntl.LOCK_UN)
    else:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


def _claim(tmp: str, target: Path) -> None:
    """Move *tmp* to *target*, raising FileExistsError instead of replacing it."""
    try:
        # A hard link fails if the target exists and publishes the complete file at once.
        os.link(tmp, target)
    except FileExistsError:
        raise
    except OSError:
        # No hard links on this file system: reserve the name, then fill it in.
        os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        try:
            _replace(tmp, target)
        except OSError:
            with contextlib.suppress(OSError):
                os.unlink(target)
            raise
    else:
        with contextlib.suppress(OSError):
            os.unlink(tmp)


def _write_atomic(
    target: Path,
    write: Callable[[TextIO], object],
    *,
    fsync: bool = False,
    exclusive: bool = False,
) -> None:
    """Write *target* via a temp file in its folder, removing the temp file on any error."""
    handle, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        try:
            file = os.fdopen(handle, "w", encoding="utf-8", newline="\n")
        except BaseException:
            os.close(handle)
            raise
        with file as f:
            write(f)
            if fsync:
                f.flush()
                os.fsync(f.fileno())
        if exclusive:
            _claim(tmp, target)
        else:
            _replace(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


class JSONFolderAssetStore(BaseAssetStore):
    """Stores each dashboard as ``<folder>/<asset_id>.json``.

    The files are plain, human-readable ``AssetModel`` JSON, so a folder can
    be reviewed, diffed and versioned alongside the project that serves it, or
    shipped read-only with a deployment. Every listing scans the folder, so
    files edited or added outside the application show up on the next request;
    only files whose size, modification time or inode changed since the last
    listing are parsed again. Models returned by listings are shared with that
    cache and must not be mutated; ``load_asset`` and the other single
    dashboard lookups return a private copy.

    New dashboards get an id derived from their title (``Sales Overview`` becomes
    ``sales-overview``, then ``sales-overview-2`` and so on), which keeps file
    names and ``/asset/<id>`` URLs readable. A file whose ``asset_id`` differs
    from its name, or that cannot be parsed, is skipped with one warning.

    Writes are atomic, so a reader never sees a half-written file. Several
    server processes may share a folder: creating a dashboard claims its id
    exclusively, and the other writes hold an advisory lock on the folder
    (on Windows on a ``.flowdash.lock`` file in it) while they check the file
    they replace. Saving
    never replaces a file that belongs to another user, and each file stores
    a ``revision`` that saving checks and increments, so a save based on an
    outdated copy raises :class:`AssetConflictError`. Edit the files by
    hand only while no server writes to the folder; a hand edit that keeps
    the ``revision`` is not detected as a conflict.

    A store over several folders, for example a read-only shared folder and
    a per-user one, can delegate to one store per folder: :meth:`scan` lists
    a folder's files with their parsed models and :meth:`parse_file` parses
    one file, both skipping unusable files with the warning described above.

    Parameters
    ----------
    path
        The folder holding the dashboard files. Created if missing unless
        *read_only* is set or *create* is False.
    create
        Create the folder if it is missing. With False the store never
        creates it: while it is missing the store lists no dashboards and
        writes raise an ``AssetStoreError`` (also a ``FileNotFoundError``)
        naming the folder.
    read_only
        Serve the dashboards without allowing changes. Writes raise
        ``PermissionError`` (also an ``AssetStoreError``) and nobody may
        edit or administer a dashboard, so the editor offers no way to modify,
        rename, share or delete one.
    """

    # Ids are title slugs, so whether one exists must not be revealed to
    # someone who may not open it.
    random_ids = False

    def __init__(self, path: str | Path, *, read_only: bool = False, create: bool = True):
        self.path = Path(path)
        self.read_only = read_only
        self._create = create
        self._warned: set[tuple] = set()
        self._warn_lock = threading.Lock()
        self._cache: dict[Path, tuple[tuple[int, int, int], AssetModel | str]] = {}
        self._skipped: list[tuple[Path, str]] = []
        self._unreachable = False
        self._thread_lock = threading.Lock()
        self._lock_warned = False
        if create and not read_only:
            self.path.mkdir(parents=True, exist_ok=True)

    def save_asset(self, dashboard: AssetModel) -> None:
        """Write *dashboard*, refusing to replace a file another user owns.

        Raises :class:`AssetConflictError` if the dashboard was replaced
        or the file holds a different revision than *dashboard* was loaded at.
        """
        self._check_writable()
        if not _SAFE_ID.match(dashboard.asset_id):
            raise ValueError(
                f"Dashboard id {dashboard.asset_id!r} cannot be used as a file name; "
                "use letters, digits, '.', '_' and '-', starting with a letter or digit."
            )
        with self._locked():
            stored = self._fields_on_disk(self.path / f"{dashboard.asset_id}.json")
            if dashboard._expected_metadata is not None:
                dashboard._check_metadata(
                    None
                    if not stored
                    else (
                        stored.get("user_id"),
                        stored.get("title"),
                        Permission.from_dict(stored.get("permission", {})),
                        stored.get("creation_id"),
                    )
                )
            creation_id = stored.get("creation_id") if stored else uuid.uuid4().hex
            revision = _decode_revision(stored.get("revision"))
            if stored and revision is None:
                revision = 0
            if (
                stored
                and dashboard._creation_id is not None
                and dashboard._creation_id != creation_id
            ):
                raise AssetConflictError(dashboard.asset_id, dashboard.revision, revision)
            owner = stored.get("user_id")
            if isinstance(owner, str) and owner != dashboard.user_id:
                raise AssetStoreError(
                    f"The dashboard id {dashboard.asset_id!r} is already used by another user."
                )
            check_model_version(dashboard, stored.get("version") if stored else None)
            revision = check_revision(dashboard, revision)
            if not stored:
                self._delete_leftovers(dashboard.asset_id)
            self._write(
                dataclasses.replace(dashboard, revision=revision, _creation_id=creation_id)
            )
        dashboard._creation_id = creation_id
        dashboard.revision = revision

    def _created_path(self, asset_id: str) -> Path:
        return self.path / ".flowdash" / "created" / asset_id

    def _restore_metadata(self, model: AssetModel) -> None:
        # Only moved assets have a creation time. Keep it outside the model JSON.
        with self._locked():
            if model.revision == 0:
                self._write(model)
            if model.created_at is not None:
                created = self._created_path(model.asset_id)
                created.parent.mkdir(parents=True, exist_ok=True)
                created.write_text(model.created_at.isoformat(), encoding="utf-8")
            if model.updated_at is not None:
                path = self.path / f"{model.asset_id}.json"
                stamp = model.updated_at.timestamp()
                os.utime(path, (stamp, stamp))

    def load(self, asset_id: str) -> AssetModel | None:
        """Load a dashboard by id whoever owns it, or None if it is missing or unusable.

        Ids that cannot be file names give None without touching the disk.
        No access check is applied.
        """
        return self._load_any(asset_id)

    def _load_any(self, asset_id: str) -> AssetModel | None:
        if not _SAFE_ID.match(asset_id):
            return None
        try:
            return self.parse_file(self.path / f"{asset_id}.json")
        except OSError:
            return None

    def _all_assets(self) -> list[AssetModel]:
        return [model for _, model in self.scan()]

    def scan(self) -> list[tuple[Path, AssetModel]]:
        """Every usable dashboard file in the folder with its model, most recently updated first.

        Only files whose size, modification time or inode changed since the
        last scan are parsed again, so the models are shared with that cache
        and must not be mutated. See :meth:`skipped` for files left out and
        why. A missing or unreadable folder gives an empty list for both.
        """
        try:
            with os.scandir(self.path) as entries:
                paths = [Path(e.path) for e in entries if e.name.endswith(".json") and e.is_file()]
        except OSError as exc:
            self._skipped = []
            if not self._create and isinstance(exc, FileNotFoundError):
                # A folder the store does not create is expected to be missing at times.
                self._cache = {}
                return []
            if not self._unreachable:
                self._unreachable = True
                log.error("Dashboard folder %s is unreachable (%s)", self.path, exc)
            return []
        if self._unreachable:
            self._unreachable = False
            log.info("Dashboard folder %s is reachable again", self.path)
        # Build a fresh cache so deleted files drop out; replacing the dict in one
        # assignment keeps concurrent listings from tripping over each other.
        previous, cache = self._cache, {}
        skipped = []
        for path in paths:
            mtime = None
            try:
                stat = path.stat()
                mtime = stat.st_mtime_ns
                key = (stat.st_ino, mtime, stat.st_size)
                hit = previous.get(path)
                # Empty files are re-checked so a stale reservation gets reported.
                if hit is not None and hit[0] == key and stat.st_size:
                    cache[path] = hit
                else:
                    cache[path] = (key, self._parse(path, stat))
            except FileNotFoundError:
                continue
            except OSError as exc:
                reason = self._warn_once(
                    path, mtime, "Skipping dashboard file %s: cannot read it (%s)", exc
                )
                skipped.append((path, reason))
        found = []
        for path, (key, result) in cache.items():
            if isinstance(result, str):
                skipped.append((path, result))
            else:
                found.append((path, key[1], result))
        found.sort(key=lambda f: (-f[1], f[2].asset_id))
        self._cache = cache
        self._skipped = skipped
        return [(path, model) for path, _, model in found]

    def skipped(self) -> list[tuple[Path, str]]:
        """Return a copy of the ``(path, reason)`` pairs from the last :meth:`scan`.

        Each reason includes the path, just as in the log. Unchanged files
        stay on the list without another warning. A newly reserved empty file
        appears here but is only logged if it stays empty. Before the first
        scan or if the folder was unreachable, the list is empty.
        """
        return self._skipped.copy()

    def delete_asset(self, user_id: str, asset_id: str) -> bool:
        self._check_writable()
        with self._locked():
            model = self._load_any(asset_id)
            if model is None or model.user_id != user_id:
                return False
            self._delete_files(asset_id)
        return True

    def delete_asset_unless_discussed(
        self, user_id: str, asset_id: str, expected_revision: int | None = None
    ) -> bool:
        self._check_writable()
        with self._locked():
            model = self._load_any(asset_id)
            if model is None or model.user_id != user_id:
                return False
            if expected_revision is not None and model.revision != expected_revision:
                return False
            document = self.load_comments(asset_id)
            if any(not c.get("thread") for c in document.get("comments") or []):
                return False
            self._delete_files(asset_id)
        return True

    def _delete_files(self, asset_id):
        (self.path / f"{asset_id}.json").unlink(missing_ok=True)
        self._delete_leftovers(asset_id)

    def _delete_leftovers(self, asset_id):
        # A dashboard file removed outside the store (by hand, by git or by a
        # delete cut short) leaves these behind for the next asset given its id.
        self._history_path(asset_id).unlink(missing_ok=True)
        self._comments_path(asset_id).unlink(missing_ok=True)
        self._created_path(asset_id).unlink(missing_ok=True)

    def _comments_path(self, asset_id: str) -> Path:
        return self.path / _COMMENTS_DIR / f"{asset_id}.json"

    def load_comments(self, asset_id: str) -> dict:
        if not _SAFE_ID.match(asset_id):
            return {}
        try:
            text = self._comments_path(asset_id).read_text(encoding="utf-8")
        except OSError:
            return {}
        return _decode_comments(text)

    def update_comments(self, asset_id, change):
        if not self._keeps_history(asset_id):
            return None
        with self._locked():
            if not (self.path / f"{asset_id}.json").exists():
                return None
            document = change(self.load_comments(asset_id))
            target = self._comments_path(asset_id)
            target.parent.mkdir(exist_ok=True)
            _write_atomic(
                target,
                lambda f: json.dump(document, f, ensure_ascii=False, sort_keys=True, indent=1),
            )
        return document

    def delete_comments(self, asset_id: str) -> None:
        if not self._keeps_history(asset_id):
            return
        with self._locked():
            self._comments_path(asset_id).unlink(missing_ok=True)

    def _keeps_history(self, asset_id: str) -> bool:
        if self.read_only or not _SAFE_ID.match(asset_id):
            return False
        return self._create or self.path.is_dir()

    def _history_path(self, asset_id: str) -> Path:
        return self.path / _HISTORY_DIR / f"{asset_id}.jsonl"

    def load_history(self, asset_id: str) -> list[dict]:
        if not _SAFE_ID.match(asset_id):
            return []
        try:
            text = self._history_path(asset_id).read_text(encoding="utf-8")
        except OSError:
            return []
        return _decode_history(text)

    def append_history(self, asset_id: str, record: dict) -> None:
        if not self._keeps_history(asset_id):
            return
        line = _history_line(record)
        with self._locked():
            if not (self.path / f"{asset_id}.json").exists():
                return
            path = self._history_path(asset_id)
            path.parent.mkdir(exist_ok=True)
            with open(path, "a", encoding="utf-8", newline="\n") as f:
                f.write(line)

    def replace_history(self, asset_id: str, records: list[dict]) -> None:
        if not self._keeps_history(asset_id):
            return
        with self._locked():
            self._write_history(asset_id, records)

    def rewrite_history(self, asset_id, rewrite):
        if not self._keeps_history(asset_id):
            return rewrite(self.load_history(asset_id))
        with self._locked():
            records = self.load_history(asset_id)
            kept = rewrite(records)
            if kept is not records:
                self._write_history(asset_id, kept)
        return kept

    def _write_history(self, asset_id: str, records: list[dict]) -> None:
        """Atomically replace a dashboard's history file, holding the folder lock."""
        if not (self.path / f"{asset_id}.json").exists():
            return
        target = self._history_path(asset_id)
        target.parent.mkdir(exist_ok=True)
        _write_atomic(
            target,
            lambda f: f.writelines(_history_line(record) for record in records),
        )

    def delete_history(self, asset_id: str) -> None:
        if not self._keeps_history(asset_id):
            return
        with self._locked():
            self._history_path(asset_id).unlink(missing_ok=True)

    def rename_asset(self, user_id: str, asset_id: str, new_title: str) -> bool:
        self._check_writable()
        with self._locked():
            model = self._load_any(asset_id)
            if model is None or model.user_id != user_id:
                return False
            self._write(dataclasses.replace(model, title=new_title))
        return True

    def set_permission(self, asset_id: str, permission: Permission) -> bool:
        self._check_writable()
        with self._locked():
            model = self._load_any(asset_id)
            if model is None:
                return False
            self._write(dataclasses.replace(model, permission=permission))
        return True

    def set_owner(self, asset_id: str, owner: str) -> bool:
        self._check_writable()
        with self._locked():
            model = self._load_any(asset_id)
            if model is None:
                return False
            self._write(dataclasses.replace(model, user_id=owner))
        return True

    def create_asset(self, user_id: str, title: str, kind: str = DASHBOARD_KIND) -> AssetModel:
        self._check_writable()
        kind = decode_kind(kind)
        slug = _slug(title) or kind
        for n in itertools.count(1):
            asset_id = slug if n == 1 else f"{slug}-{n}"
            dashboard = AssetModel(
                asset_id=asset_id,
                user_id=user_id,
                title=title,
                revision=1,
                _creation_id=uuid.uuid4().hex,
                kind=kind,
                permission=initial_permission(user_id, kind),
                report=blank_report() if kind == REPORT_KIND else None,
            )
            target = self.path / f"{asset_id}.json"
            with self._locked() as locked:
                if os.path.lexists(target):
                    continue
                if locked:
                    # Readers take no lock, so the leftovers go before the file
                    # that would make them visible as the new asset's.
                    self._delete_leftovers(asset_id)
                try:
                    self._write(dashboard, exclusive=True)
                except FileExistsError:
                    continue
                if not locked:
                    # Without the folder lock another process may create the
                    # same id meanwhile, so only the winner of the exclusive
                    # write may clear leftovers, and it backs out if it cannot.
                    try:
                        self._delete_leftovers(asset_id)
                    except BaseException:
                        target.unlink(missing_ok=True)
                        raise
            break
        return dashboard

    def can_administer_model(
        self,
        identity: Identity,
        dashboard: AssetModel,
        admin_groups: frozenset[str] = frozenset(),
    ) -> bool:
        if self.read_only:
            return False
        return super().can_administer_model(identity, dashboard, admin_groups)

    @contextlib.contextmanager
    def _locked(self):
        """Hold the folder's write lock, shared with other processes using the folder.

        Yields whether the OS lock was taken; without it only this process's
        writers are serialized.
        """
        with self._thread_lock:
            try:
                if fcntl is not None:
                    fd = os.open(self.path, os.O_RDONLY)
                else:
                    fd = os.open(self.path / _LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o644)
            except FileNotFoundError:
                if self._create:
                    raise
                # Removed since _check_writable looked.
                raise _MissingFolderError(
                    f"The dashboard folder {self.path} does not exist."
                ) from None
            try:
                locked = self._lock_fd(fd)
                try:
                    yield locked
                finally:
                    if locked:
                        _unlock_file(fd)
            finally:
                os.close(fd)

    def _lock_fd(self, fd: int) -> bool:
        try:
            _lock_file(fd, _LOCK_TIMEOUT)
        except TimeoutError:
            raise _LockTimeoutError(
                f"Another process has held the lock on the dashboard folder {self.path} "
                f"for more than {_LOCK_TIMEOUT:g} seconds, so the change was not saved. "
                "Try again once it has finished."
            ) from None
        except OSError as exc:
            # Some network file systems do not support locks; this process's
            # writers are still serialized by the thread lock.
            if not self._lock_warned:
                self._lock_warned = True
                log.warning("Cannot lock the dashboard folder %s (%s)", self.path, exc)
            return False
        return True

    def can_edit_model(
        self,
        identity: Identity,
        dashboard: AssetModel,
        admin_groups: frozenset[str] = frozenset(),
    ) -> bool:
        if self.read_only:
            return False
        return super().can_edit_model(identity, dashboard, admin_groups)

    def _check_writable(self) -> None:
        if self.read_only:
            raise _ReadOnlyError("Dashboards are read-only on this server.")
        if not self._create and not self.path.is_dir():
            raise _MissingFolderError(f"The dashboard folder {self.path} does not exist.")

    def parse_file(self, path: str | Path) -> AssetModel | None:
        """Parse one dashboard file, or return None if it cannot be used.

        A file that is malformed, holds another dashboard id than its name or
        was left empty by a crashed writer is logged once with its path and
        the reason. The model is a private copy, not shared with the cache of
        :meth:`scan`. Raises ``OSError`` if the file cannot be read.

        For a file in this folder, run :meth:`scan` and look up its path in
        ``dict(store.skipped())`` for the reason. Parsing one file does not
        change the last scan's results.

        Does not check that *path* is inside the folder: build paths from
        :meth:`scan`, or use :meth:`load` to look a dashboard up by id.
        """
        path = Path(path)
        result = self._parse(path, path.stat())
        return None if isinstance(result, str) else result

    def _parse(self, path: Path, stat: os.stat_result) -> AssetModel | str:
        """Return the model or the reason for skipping a file whose *stat* was just read.

        Raises ``OSError`` if the file cannot be read, so callers do not cache
        what may be a passing failure.
        """
        mtime = stat.st_mtime_ns
        if stat.st_size == 0:
            # Only seen while another process claims an id without hard links,
            # unless that process died before filling the file in.
            if time.time_ns() - mtime > _STALE_RESERVATION_NS:
                return self._warn_once(
                    path,
                    mtime,
                    "Skipping dashboard file %s: it is empty, likely left by a writer that "
                    "crashed while creating it; delete it to free the id %r",
                    path.stem,
                )
            return f"Skipping dashboard file {path}: it is empty; a writer may be creating it"
        data = path.read_bytes()
        dropped: list[tuple[str, BaseException]] = []
        try:
            model = _decode_model(
                json.loads(data.decode("utf-8")),
                lambda name, exc: dropped.append((name, exc)),
            )
        except MALFORMED_ERRORS as exc:
            return self._warn_once(path, mtime, "Skipping dashboard file %s: malformed (%r)", exc)
        model.updated_at = datetime.fromtimestamp(mtime / 1e9, UTC)
        if model.asset_id != path.stem:
            return self._warn_once(
                path,
                mtime,
                "Skipping dashboard file %s: it holds dashboard id %r but is named for %r",
                model.asset_id,
                path.stem,
            )
        # Only a dashboard that loads reports the sections it lost, so the
        # warning for a skipped file is the reason it was skipped.
        for name, exc in dropped:
            self._warn_once(
                path,
                mtime,
                f"Ignoring malformed {name} in dashboard file %s (%s)",
                type(exc).__name__,
                section=name,
            )
        try:
            created = self._created_path(model.asset_id).read_text(encoding="utf-8")
            model.created_at = datetime.fromisoformat(created)
        except FileNotFoundError:
            return model
        except (OSError, ValueError) as exc:
            self._warn_once(path, mtime, "Ignoring invalid creation time for %s (%r)", exc)
        return model

    @staticmethod
    def _fields_on_disk(path: Path) -> dict:
        """Return the JSON object stored in *path*, or {} if it does not exist.

        Raises :class:`AssetStoreError` if *path* cannot be read, is not a
        JSON object, or has no string ``user_id``, so a damaged or unreadable
        file is never overwritten without checking who owns it. Does not
        require the stored id to match the name: on a case-insensitive file
        system ``Foo.json`` opens ``foo.json`` and its owner must still be
        found.
        """
        message = (
            f"The dashboard id {path.stem!r} is stored in a file that cannot be read, "
            "so it cannot be saved. Ask an administrator to check it."
        )
        try:
            raw = _retry_sharing(path.read_bytes)
            data = json.loads(raw.decode("utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, *MALFORMED_ERRORS) as exc:
            log.warning("Cannot read dashboard file %s to check who owns it: %s", path, exc)
            raise AssetStoreError(message) from exc
        if not isinstance(data, dict) or not isinstance(data.get("user_id"), str):
            log.warning(
                "Cannot read dashboard file %s to check who owns it: "
                "expected a JSON object with a string user_id",
                path,
            )
            raise AssetStoreError(message)
        return data

    def _warn_once(
        self,
        path: Path,
        mtime: int | None,
        message: str,
        *args: object,
        section: str | None = None,
    ) -> str:
        reason = message % (path, *args)
        # A failed stat has no mtime to deduplicate by and stays silent.
        key = (path, mtime) if section is None else (path, mtime, section)
        with self._warn_lock:
            if mtime is None or key in self._warned:
                return reason
            self._warned.add(key)
        log.warning(reason)
        return reason

    def _write(self, model: AssetModel, *, exclusive: bool = False) -> None:
        """Atomically write *model*; with *exclusive*, raise FileExistsError if it exists."""
        check_model_version(model)
        target = self.path / f"{model.asset_id}.json"
        _write_atomic(
            target,
            lambda f: f.write(_model_json(model)),
            fsync=True,
            exclusive=exclusive,
        )
