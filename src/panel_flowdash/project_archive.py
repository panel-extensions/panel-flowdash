"""Export a project to one archive and import it into another, e.g. to promote it from dev to prod.

An archive is a zip file holding:

- ``manifest.json``: the archive format, the FlowDash version that wrote it,
  the stored model version of its assets (``MODEL_VERSION``), the project
  file version, what it holds, the secrets left out and the data sources
  its assets use;
- ``flowdash.yaml``: the project file's sections (settings, theme, AI
  models, permissions, components, MCP servers and any extension's), with
  every secret left out;
- ``assets/<id>.json``: each dashboard, report and, if asked for, chat as
  its stored model, with its edit history in ``assets/<id>.history.json``
  if asked for;
- ``files/<path>``: the logo and favicon the theme names, when they are
  files in the project directory.

A secret is never written: a value stored encrypted, or any text under a
credential-like key (``api_key``, ``password``, ``token``, ...) that is not a
``${VARIABLE}`` reference, is left out and its place listed in the
manifest. ``${VARIABLE}`` references are kept, as they name a variable
rather than hold its value. Data sources are listed by name, kind and
location only; their connections stay with the app's source registry.

Importing reads an archive into a `ImportPlan` first, which says what
would happen to each section, file, asset and source without changing
anything (a dry run). Assets are matched by id, then by kind and title;
a match that differs is ``changed`` (same id) or ``conflict`` (same title,
other id), and the conflict policy decides: ``skip`` keeps what the
project has, ``overwrite`` replaces it, and ``keep_both`` imports the asset
as a new one beside it (for a section, merges the two with the project's
values winning). `apply_import` then carries the plan out. Source names can
be remapped (a dashboard's ``source`` config naming ``dev_db`` names
``prod_db`` instead), ``${VARIABLE}`` references renamed, and the secrets
left out filled with references; a secret the archive left out keeps the
project's own value when it has one. The access settings (``general.admins``
and ``permissions``) and an overwritten asset's owner and sharing stay the
project's unless the import is asked to include access.
"""

from __future__ import annotations

import copy
import dataclasses
import datetime as dt
import io
import json
import re
import stat
import tempfile
import typing as t
import uuid
import zipfile
import zlib
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from pathlib import Path, PurePosixPath

from panel_flowdash.asset_store import (
    DASHBOARD_KIND,
    MODEL_VERSION,
    REPORT_KIND,
    AssetModel,
    BaseAssetStore,
)
from panel_flowdash.favicon import IMAGE_SUFFIXES, is_image
from panel_flowdash.project import (
    Project,
    ProjectError,
    _dump,
    _read,
    current_raw_section,
    parse_project_data,
    sections,
)
from panel_flowdash.secret_store import changed_destinations, is_destination
from panel_flowdash.value_text import error_text, redact_secrets

if t.TYPE_CHECKING:
    from panel_flowdash.audit import AuditTrail
    from panel_flowdash.sources import SourceRegistry

__all__ = [
    "ACCESS",
    "ARCHIVE_FORMAT",
    "DEFAULT_KINDS",
    "FORMAT_VERSION",
    "POLICIES",
    "PROJECT_FILE_VERSION",
    "SOURCE_KEYS",
    "Archive",
    "ArchiveError",
    "ImportPlan",
    "ImportResult",
    "PlanRow",
    "access_after",
    "apply_import",
    "ensure_sections",
    "export_project",
    "path_text",
    "plan_import",
    "read_archive",
    "rename_references",
    "strip_secrets",
]

ARCHIVE_FORMAT = "flowdash-project"

#: The version of the archive layout; an archive of a newer one is refused.
FORMAT_VERSION = 1

#: The version of the project file's layout the archive's ``flowdash.yaml`` is written in.
PROJECT_FILE_VERSION = 1

#: What happens to an item the project already has in another form.
POLICIES = {"skip": "Skip", "overwrite": "Overwrite", "keep_both": "Keep both"}

#: The config keys of an asset's items that name a data source, renamed by a source remap.
SOURCE_KEYS = ("source", "sources", "source_name")

#: The asset kinds exported unless asked otherwise; chats are private, so only on request.
DEFAULT_KINDS = (DASHBOARD_KIND, REPORT_KIND)

MANIFEST = "manifest.json"
PROJECT_ENTRY = "flowdash.yaml"
_ASSETS_DIR = "assets/"
_FILES_DIR = "files/"
_THEME_FILES = ("logo", "favicon")

#: The largest file under ``files/`` an archive may hold, e.g. a logo.
MAX_FILE_BYTES = 5 * 1024 * 1024

#: The largest asset or edit history an archive may hold, uncompressed.
MAX_ENTRY_BYTES = 256 * 1024 * 1024
MAX_MANIFEST_BYTES = 4 * 1024 * 1024
MAX_PROJECT_FILE_BYTES = 4 * 1024 * 1024
MAX_ARCHIVE_BYTES = 512 * 1024 * 1024

#: The access settings, as (section, key): who administers the project and who may see
#: and do what. ``None`` is the whole section. An import keeps the project's own unless
#: asked to include them.
ACCESS = (("general", "admins"), ("permissions", None))
_ACCESS_KEYS = {name: key for name, key in ACCESS if key is not None}
_ACCESS_SECTIONS = {name for name, key in ACCESS if key is None}
_ACCESS_LABELS = {"general": "Admins", "permissions": "Permissions"}

#: An archive must not redirect a deployment's user directory or asset writes.
KEPT_SECTIONS = ("users", "database", "stores", "store_routing")
_KEPT_DETAIL = "Kept: imports never change who can sign in or where assets are stored"

_REFERENCE = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")
_REMOVED = object()
_ASSET_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_ANY_REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)((?::-[^}]*)?)\}")


class ArchiveError(ValueError):
    """Why an archive cannot be written or read; the message is for the person who gave it."""


def _is_secret_name(key: t.Any) -> bool:
    from panel_flowdash.audit import is_secret_name

    return is_secret_name(key)


def _is_encrypted(value: t.Any) -> bool:
    return isinstance(value, Mapping) and set(value) == {"encrypted", "key_id"}


# Keys recognisable by their shape alone, wherever they are: OpenAI, Anthropic and OpenRouter
# (``sk-``), GitHub (``ghp_`` and its kin) and Slack (``xoxb-``, ``xoxp-``) tokens, and a
# URL's ``key=`` query parameter.
_KEY_VALUE = re.compile(
    r"\bsk-[A-Za-z0-9_-]{16,}|\bgh[pousr]_[A-Za-z0-9]{20,}|\bxox[abposr]-[A-Za-z0-9-]{10,}"
    r"|[?&;]key=[^\s&;#]+",
)


def strip_secrets(
    value: t.Any, path: tuple = (), *, redact_inline: bool = False
) -> tuple[t.Any, list[tuple]]:
    """Return a copy of *value* without its secrets, and the paths of the values left out.

    Left out are encrypted values, text under a credential-like key that is
    not a ``${VARIABLE}`` reference, and text that holds a credential
    anywhere: a URL's password or ``key=`` parameter, a bearer token, a
    private key, a key of a well-known shape (``sk-...``, ``ghp_...``,
    ``xoxb-...``) or the value of one of the server's secret environment
    variables. With *redact_inline*, mask credentials in text rather than
    dropping required asset fields such as a pending turn's question.
    """
    from panel_flowdash.audit import _redact_text, _secret_env_values

    env_values = _secret_env_values()
    removed: list[tuple] = []

    def walk(node: t.Any, where: tuple, secret_key: bool) -> t.Any:
        if _is_encrypted(node):
            removed.append(where)
            return _REMOVED
        if isinstance(node, Mapping):
            out = {}
            for key, item in node.items():
                kept = walk(item, (*where, key), _is_secret_name(key))
                if kept is not _REMOVED:
                    out[key] = kept
            return out
        if isinstance(node, list):
            out_list = []
            for i, item in enumerate(node):
                kept = walk(item, (*where, i), secret_key)
                out_list.append(None if kept is _REMOVED else kept)
            return out_list
        if isinstance(node, str) and not _REFERENCE.match(node.strip()):
            if secret_key and node:
                removed.append(where)
                return _REMOVED
            masked = _KEY_VALUE.sub("***", _redact_text(node, env_values))
            if masked != node:
                if redact_inline:
                    return masked
                removed.append(where)
                return _REMOVED
        return node

    kept = walk(copy.deepcopy(value), path, False)
    return (None if kept is _REMOVED else kept), removed


def path_text(path: Sequence) -> str:
    """Return a value's path as people type it, e.g. ``ai.providers.openrouter.api_key``."""
    return ".".join(str(p) for p in path)


def _references(value: t.Any) -> set[str]:
    found: set[str] = set()
    if isinstance(value, Mapping):
        for item in value.values():
            found |= _references(item)
    elif isinstance(value, list):
        for item in value:
            found |= _references(item)
    elif isinstance(value, str):
        found |= {m.group(1) for m in _ANY_REFERENCE.finditer(value)}
    return found


def rename_references(value: t.Any, renames: Mapping[str, str]) -> t.Any:
    """Return a copy of *value* with each ``${OLD}`` reference renamed ``${NEW}`` by *renames*."""
    if not renames:
        return value
    if isinstance(value, Mapping):
        return {k: rename_references(v, renames) for k, v in value.items()}
    if isinstance(value, list):
        return [rename_references(v, renames) for v in value]
    if isinstance(value, str):
        return _ANY_REFERENCE.sub(
            lambda m: f"${{{renames.get(m.group(1), m.group(1))}{m.group(2)}}}", value
        )
    return value


def _get_path(value: t.Any, path: Sequence) -> t.Any:
    for key in path:
        if isinstance(value, Mapping) and key in value:
            value = value[key]
        elif isinstance(value, list) and isinstance(key, int) and 0 <= key < len(value):
            value = value[key]
        else:
            return _REMOVED
    return value


def _set_path(value: t.Any, path: Sequence, new: t.Any) -> bool:
    if not path:
        return False
    for i, key in enumerate(path[:-1]):
        if isinstance(value, list):
            if not (isinstance(key, int) and not isinstance(key, bool) and 0 <= key < len(value)):
                return False
            if value[key] is None:
                if not all(isinstance(k, str) for k in path[i + 1 :]):
                    return False
                value[key] = {}
            value = value[key]
        elif isinstance(value, MutableMapping):
            if not (isinstance(key, str) or key in value):
                return False
            if key not in value:
                if not all(isinstance(k, str) for k in path[i + 1 :]):
                    return False
                value[key] = {}
            value = value[key]
        else:
            return False
    last = path[-1]
    if isinstance(value, list):
        if isinstance(last, int) and not isinstance(last, bool) and 0 <= last < len(value):
            value[last] = new
            return True
        return False
    if isinstance(value, MutableMapping):
        if not (isinstance(last, str) or last in value):
            return False
        value[last] = new
        return True
    return False


def _holds_secret(value: t.Any, secret_key: bool = False) -> bool:
    if _is_encrypted(value):
        return True
    if isinstance(value, Mapping):
        return any(_holds_secret(v, _is_secret_name(k)) for k, v in value.items())
    if isinstance(value, list):
        return any(_holds_secret(v, secret_key) for v in value)
    return secret_key and value not in (None, "")


def _merge(ours: t.Any, theirs: t.Any, depth: int = 0) -> t.Any:
    """Merge *theirs* into *ours*: mappings key by key, with our value winning where both have one.

    A setting of ours holding a credential stays whole when *theirs* sends
    it elsewhere (another ``url``, ``base_url`` or ``host``), so the merge
    never pairs our credential with their server.
    """
    if isinstance(ours, Mapping) and isinstance(theirs, Mapping):
        if depth and _holds_secret(ours) and changed_destinations(ours, theirs):
            return copy.deepcopy(ours)
        merged = dict(copy.deepcopy(theirs))
        for key, value in ours.items():
            merged[key] = (
                _merge(value, theirs[key], depth + 1) if key in theirs else copy.deepcopy(value)
            )
        return merged
    return copy.deepcopy(ours)


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


def _version() -> str:
    from panel_flowdash import __version__

    return __version__


# ----------------------------------------------------------------------
# Export
# ----------------------------------------------------------------------


def _theme_files(raw: Mapping[str, t.Any], directory: Path | None) -> dict[str, Path]:
    """Return the theme's logo and favicon that are files inside *directory*, by relative path."""
    theme = raw.get("theme")
    if directory is None or not isinstance(theme, Mapping):
        return {}
    root = directory.resolve()
    files = {}
    for key in _THEME_FILES:
        value = theme.get(key)
        if not isinstance(value, str) or not value or "://" in value or value.startswith("data:"):
            continue
        path = (root / value).resolve()
        if not (path.is_file() and path.is_relative_to(root)):
            continue
        rel = path.relative_to(root)
        # Only an image goes in, never a dotfile, the project file or a database it names.
        if (
            any(part.startswith(".") for part in rel.parts)
            or rel.suffix.lower() not in IMAGE_SUFFIXES
        ):
            continue
        try:
            if path.stat().st_size > MAX_FILE_BYTES or not is_image(path.read_bytes(), rel.suffix):
                continue
        except OSError:
            continue
        files[rel.as_posix()] = path
    return files


def _source_rows(registry: SourceRegistry | None) -> list[dict[str, t.Any]]:
    if registry is None:
        return []
    from panel_flowdash.sources import public_values

    rows = []
    for source in registry.sources():
        kind = registry.kind(source.kind)
        values = dict(source.values or {})
        if kind is not None:
            values = public_values(kind.schema, values)
        values, _ = strip_secrets(values)
        rows.append(
            {
                "name": source.name,
                "kind": source.kind,
                "location": redact_secrets(source.location or ""),
                "values": values or {},
            }
        )
    return rows


def _asset_sources(model: AssetModel) -> set[str]:
    found: set[str] = set()
    for item in model.nodes():
        for key in SOURCE_KEYS:
            value = item.config.get(key)
            if isinstance(value, str) and value:
                found.add(value)
            elif isinstance(value, list):
                found |= {v for v in value if isinstance(v, str) and v}
    return found


def export_project(
    project: Project | None,
    store: BaseAssetStore | None,
    *,
    kinds: Sequence[str] = DEFAULT_KINDS,
    asset_ids: Sequence[str] | None = None,
    history: bool = False,
    source_registry: SourceRegistry | None = None,
    exported_by: str | None = None,
    audit: AuditTrail | None = None,
) -> bytes:
    """Return the archive of *project* and the assets of *kinds* in *store*, as zip bytes.

    *asset_ids* limits the assets to those ids. With *history* each asset's
    edit history is included. *source_registry* lists the data sources, by
    name, kind and location only. The export is written to *audit*.
    """
    raw: dict[str, t.Any] = {}
    if project is not None:
        if project.path and Path(project.path).is_file():
            raw, _ = parse_project_data(_read(Path(project.path)), project.path)
        else:
            raw = copy.deepcopy(project.data)
    clean: dict[str, t.Any] = {}
    removed: list[list] = []
    for name, value in raw.items():
        kept, gone = strip_secrets(value, (name,))
        if kept is not None:
            clean[name] = kept
        removed.extend(list(p) for p in gone)
    directory = project.directory if project is not None and project.path else None
    files = _theme_files(clean, directory)

    models: list[AssetModel] = []
    if store is not None:
        wanted = set(asset_ids) if asset_ids is not None else None
        for model in store.all_assets(None):
            if model.kind not in kinds or (wanted is not None and model.asset_id not in wanted):
                continue
            models.append(model)

    buffer = io.BytesIO()
    assets_meta = []
    used_sources: set[str] = set()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(PROJECT_ENTRY, _dump(clean) if clean else "")
        for rel, path in sorted(files.items()):
            archive.write(path, _FILES_DIR + rel)
        for model in sorted(models, key=lambda m: (m.kind, m.title.casefold(), m.asset_id)):
            data, _ = strip_secrets(model.to_dict(), redact_inline=True)
            data["revision"] = None
            entry = f"{_ASSETS_DIR}{model.asset_id}.json"
            archive.writestr(entry, json.dumps(data, indent=1, default=str))
            meta = {"id": model.asset_id, "title": data["title"], "kind": model.kind}
            if history:
                records, _ = strip_secrets(store.load_history(model.asset_id), redact_inline=True)
                if records:
                    archive.writestr(
                        f"{_ASSETS_DIR}{model.asset_id}.history.json",
                        json.dumps(records, default=str),
                    )
                    meta["history"] = len(records)
            used_sources |= _asset_sources(model)
            assets_meta.append(meta)
        sources = _source_rows(source_registry)
        known = {s["name"] for s in sources}
        sources += [{"name": n, "kind": None} for n in sorted(used_sources - known)]
        manifest = {
            "format": ARCHIVE_FORMAT,
            "format_version": FORMAT_VERSION,
            "flowdash_version": _version(),
            "model_version": MODEL_VERSION,
            "project_file_version": PROJECT_FILE_VERSION,
            "exported_at": _now(),
            "exported_by": exported_by,
            "sections": sorted(clean),
            "files": sorted(files),
            "assets": assets_meta,
            "sources": sources,
            "secrets_removed": removed,
            "variables": sorted(_references(clean)),
        }
        archive.writestr(MANIFEST, json.dumps(manifest, indent=1))
    if audit is not None:
        audit.record(
            "project",
            person=exported_by,
            action="export",
            assets=len(assets_meta),
            sections=sorted(clean),
            history=history,
            secrets_removed=len(removed),
        )
    return buffer.getvalue()


# ----------------------------------------------------------------------
# Reading an archive
# ----------------------------------------------------------------------


@dataclasses.dataclass
class Archive:
    """An archive read back: its manifest, project file sections, files, assets and histories."""

    manifest: dict[str, t.Any]
    sections: dict[str, t.Any]
    files: dict[str, bytes]
    assets: list[AssetModel]
    histories: dict[str, list[dict[str, t.Any]]]

    @property
    def secrets_removed(self) -> list[tuple]:
        return [tuple(p) for p in self.manifest.get("secrets_removed", [])]

    @property
    def sources(self) -> list[dict[str, t.Any]]:
        return [s for s in self.manifest.get("sources", []) if isinstance(s, dict)]


def _safe_relative(name: str) -> str | None:
    path = PurePosixPath(name)
    if path.is_absolute() or not path.parts or ".." in path.parts or "\\" in name:
        return None
    return path.as_posix()


def _theme_target(sections, rel, content, directory=None):
    theme = sections.get("theme")
    name = PurePosixPath(rel)
    if (
        not isinstance(theme, Mapping)
        or not any(theme.get(key) == rel for key in _THEME_FILES)
        or _safe_relative(rel) != rel
        or any(part.startswith(".") or ":" in part for part in name.parts)
        or name.suffix.lower() not in IMAGE_SUFFIXES
    ):
        raise ArchiveError(f"{rel!r} is not a local theme image.")
    if len(content) > MAX_FILE_BYTES or not is_image(content, name.suffix):
        raise ArchiveError(f"{rel!r} is not a valid image.")
    if directory is None:
        return None
    target = directory.resolve()
    for i, part in enumerate(name.parts):
        target /= part
        if target.is_symlink() or (
            target.exists()
            and not (target.is_file() if i == len(name.parts) - 1 else target.is_dir())
        ):
            raise ArchiveError(f"Invalid theme image destination: {rel!r}.")
    return target


def read_archive(data: bytes | t.BinaryIO | str | Path) -> Archive:
    """Read an archive written by `export_project`; raises `ArchiveError` when it isn't one."""
    try:
        return _read_archive(data)
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError) as exc:
        raise ArchiveError(f"The archive is damaged: {exc}") from None


def _read_archive(data: bytes | t.BinaryIO | str | Path) -> Archive:
    source: t.Any = io.BytesIO(data) if isinstance(data, (bytes, bytearray)) else data
    try:
        archive = zipfile.ZipFile(source)
    except (zipfile.BadZipFile, OSError) as exc:
        raise ArchiveError(f"Not a FlowDash project archive: {exc}") from None
    with archive:
        names = set(archive.namelist())
        remaining = MAX_ARCHIVE_BYTES

        def read(name: str, limit: int, what: str) -> bytes:
            nonlocal remaining
            info = archive.getinfo(name)
            if stat.S_IFMT(info.external_attr >> 16) not in (0, stat.S_IFREG):
                raise ArchiveError(f"{what} is not a regular file.")
            limit = min(limit, remaining)
            if info.file_size <= limit:
                with archive.open(info) as stream:
                    raw = stream.read(limit + 1)
                if len(raw) <= limit:
                    remaining -= len(raw)
                    return raw
            size = f"{limit} bytes" if limit < 1024**2 else f"{limit // 1024**2} MB"
            raise ArchiveError(f"{what} in the archive is larger than {size}.")

        if MANIFEST not in names:
            raise ArchiveError("Not a FlowDash project archive: it has no manifest.json.")
        try:
            manifest = json.loads(read(MANIFEST, MAX_MANIFEST_BYTES, MANIFEST))
        except ValueError as exc:
            raise ArchiveError(f"The archive's manifest.json is not JSON: {exc}") from None
        if not isinstance(manifest, dict) or manifest.get("format") != ARCHIVE_FORMAT:
            raise ArchiveError(
                "Not a FlowDash project archive: its manifest names another format."
            )
        for key, current, what in (
            ("format_version", FORMAT_VERSION, "archive format"),
            ("model_version", MODEL_VERSION, "stored model"),
            ("project_file_version", PROJECT_FILE_VERSION, "project file"),
        ):
            version = manifest.get(key, 1)
            if not isinstance(version, int) or version > current:
                raise ArchiveError(
                    f"The archive was written by FlowDash {manifest.get('flowdash_version')} with "
                    f"{what} version {version}; this FlowDash reads up to {current}. Upgrade it first."
                )
        for key in ("assets", "sources", "files", "secrets_removed"):
            if not isinstance(manifest.get(key, []), list):
                raise ArchiveError(f"The archive's manifest.json has {key} that is not a list.")
        for path in manifest.get("secrets_removed", []):
            if (
                not isinstance(path, list)
                or not path
                or not isinstance(path[0], str)
                or not all(
                    isinstance(p, str)
                    or (isinstance(p, int) and not isinstance(p, bool) and p >= 0)
                    for p in path[1:]
                )
            ):
                raise ArchiveError(
                    "The archive's manifest.json has secrets_removed with an invalid path."
                )

        try:
            text = (
                read(PROJECT_ENTRY, MAX_PROJECT_FILE_BYTES, "flowdash.yaml").decode("utf-8")
                if PROJECT_ENTRY in names
                else ""
            )
        except UnicodeDecodeError as exc:
            raise ArchiveError(f"The archive's flowdash.yaml is not UTF-8 text: {exc}") from None
        try:
            project_data, _ = parse_project_data(text, PROJECT_ENTRY)
        except ProjectError as exc:
            raise ArchiveError(f"The archive's flowdash.yaml cannot be read: {exc}") from None
        files = {}
        for listed in manifest.get("files", []):
            rel = _safe_relative(listed) if isinstance(listed, str) else None
            if rel is not None and _FILES_DIR + rel in names:
                files[rel] = read(_FILES_DIR + rel, MAX_FILE_BYTES, f"The file {rel}")
                _theme_target(project_data, rel, files[rel])
        assets, histories = [], {}
        for meta in manifest.get("assets", []):
            asset_id = meta.get("id") if isinstance(meta, dict) else None
            entry = f"{_ASSETS_DIR}{asset_id}.json"
            if not isinstance(asset_id, str) or not _ASSET_ID.fullmatch(asset_id):
                raise ArchiveError(f"The archive names an asset with the invalid id {asset_id!r}.")
            if entry not in names:
                raise ArchiveError(f"The archive lists asset {asset_id!r} but does not hold it.")
            history_entry = f"{_ASSETS_DIR}{asset_id}.history.json"
            try:
                model = AssetModel.from_dict(
                    json.loads(read(entry, MAX_ENTRY_BYTES, f"Asset {asset_id!r}"))
                )
                if model.asset_id != asset_id:
                    raise ValueError("it has another id inside")
                records = (
                    json.loads(
                        read(history_entry, MAX_ENTRY_BYTES, f"The history of {asset_id!r}")
                    )
                    if history_entry in names
                    else None
                )
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                raise ArchiveError(
                    f"Asset {asset_id!r} in the archive cannot be read: {exc}"
                ) from None
            if records is not None and not (
                isinstance(records, list) and all(isinstance(r, dict) for r in records)
            ):
                raise ArchiveError(
                    f"Asset {asset_id!r} in the archive has an edit history that is not a list."
                )
            model.revision = None
            assets.append(model)
            if records:
                histories[asset_id] = records
    return Archive(manifest, project_data, files, assets, histories)


# ----------------------------------------------------------------------
# Planning an import
# ----------------------------------------------------------------------

ADDED, UNCHANGED, CHANGED, CONFLICT, MISSING = (
    "added",
    "unchanged",
    "changed",
    "conflict",
    "missing",
)


@dataclasses.dataclass
class PlanRow:
    """What importing does to one item.

    *kind* is ``section``, ``file``, ``source`` or an asset kind; *status*
    ``added``, ``unchanged``, ``changed`` (the project has it, different),
    ``conflict`` (the project has another asset of this kind and title),
    ``missing`` (a source or secret the project lacks) or ``unchecked`` (a
    source, without a source registry to check it against); *action* what the import does
    with it under the policy, and *target* the id of the project's asset it
    matched.
    """

    key: str
    kind: str
    name: str
    status: str
    action: str
    detail: str = ""
    target: str | None = None


@dataclasses.dataclass
class ImportPlan:
    """A dry run of importing an archive into a project: one row per item, and what was asked."""

    archive: Archive
    rows: list[PlanRow]
    policy: str
    source_map: dict[str, str]
    env_map: dict[str, str]
    secrets: dict[str, str]
    owner: str | None
    include_access: bool = False

    def counts(self) -> dict[str, int]:
        """Return how many rows have each status."""
        counts: dict[str, int] = {}
        for row in self.rows:
            counts[row.status] = counts.get(row.status, 0) + 1
        return counts

    @property
    def changes(self) -> list[PlanRow]:
        """The rows the import writes."""
        return [r for r in self.rows if r.action in _WRITES]

    def secrets_needed(self) -> list[str]:
        """Return the secrets the archive left out that neither the project nor *secrets* fill in."""
        return [r.name for r in self.rows if r.kind == "secret" and r.status == MISSING]

    def table(self) -> str:
        """Return the plan as plain text, one row per item, for the command line."""
        rows = [("KIND", "NAME", "STATUS", "ACTION")]
        rows += [(r.kind, r.name, r.status, r.action) for r in self.rows]
        widths = [max(len(str(r[i])) for r in rows) for i in range(3)]
        return "\n".join(
            "  ".join(str(c).ljust(widths[i]) if i < 3 else str(c) for i, c in enumerate(r))
            for r in rows
        )


_WRITES = {"add", "overwrite", "keep both", "merge", "write"}


def _content(model: AssetModel) -> dict[str, t.Any]:
    """Return what an import compares of an asset: not its id, owner, sharing or revision."""
    data = model.to_dict()
    for key in ("revision", "asset_id", "dashboard_id", "user_id", "permission"):
        data.pop(key, None)
    data["items"] = [
        {k: v for k, v in item.items() if k not in ("uid", "copied_from")}
        for item in data.get("items") or []
    ]
    return data


def _remapped(model: AssetModel, source_map: Mapping[str, str], owner: str | None) -> AssetModel:
    model = AssetModel.from_dict(copy.deepcopy(model.to_dict()))
    if owner:
        if model.user_id in model.permission.allow_users:
            users = (model.permission.allow_users - {model.user_id}) | {owner}
            model.permission = dataclasses.replace(model.permission, allow_users=frozenset(users))
        model.user_id = owner
    if source_map:
        for item in model.nodes():
            for key in SOURCE_KEYS:
                value = item.config.get(key)
                if isinstance(value, str) and value in source_map:
                    item.config[key] = source_map[value]
                elif isinstance(value, list):
                    item.config[key] = [
                        source_map.get(v, v) if isinstance(v, str) else v for v in value
                    ]
    return model


def _incoming_section(
    archive: Archive, name: str, env_map: Mapping[str, str], secrets: Mapping[str, str]
) -> tuple[t.Any, list[tuple]]:
    value = rename_references(copy.deepcopy(archive.sections[name]), env_map)
    filled = []
    for path in archive.secrets_removed:
        if path[0] != name or len(path) == 1:
            continue
        given = secrets.get(path_text(path))
        if given is not None and _set_path(value, path[1:], given):
            filled.append(path)
    return value, filled


def _sends_elsewhere(value: t.Any, current: t.Any, path: tuple) -> bool:
    """Whether a setting holding *path* in *value* names another server than it does in *current*."""
    for end in range(2, len(path)):
        theirs, mine = _get_path(value, path[1:end]), _get_path(current, path[1:end])
        if changed_destinations(
            None if mine is _REMOVED else mine, None if theirs is _REMOVED else theirs
        ):
            return True
    return False


def _keep_project_secrets(value: t.Any, current: t.Any, paths: Sequence[tuple]) -> list[tuple]:
    """Put the project's own value back at each of *paths* the archive left out; return those still empty.

    A credential is kept only for the server it was stored for: when the
    archive points its setting at another ``url``, ``base_url``, ``host`` or
    ``port``, it stays empty and must be entered again.
    """
    empty = []
    # A server address left out (it held a password) is the project's own, so restore those first.
    ordered = sorted(paths, key=lambda p: not is_destination(p[-1]))
    for path in ordered:
        if len(path) == 1:
            empty.append(path)
            continue
        mine = _get_path(current, path[1:])
        if mine is _REMOVED or mine is None:
            empty.append(path)
        elif not is_destination(path[-1]) and _sends_elsewhere(value, current, path):
            empty.append(path)
        elif not _set_path(value, path[1:], copy.deepcopy(mine)):
            empty.append(path)
    return [p for p in paths if p in empty]


def _section_value(
    plan_policy: str,
    archive: Archive,
    name: str,
    current: t.Any,
    env_map: Mapping[str, str],
    secrets: Mapping[str, str],
) -> tuple[t.Any, list[tuple]]:
    """Return what section *name* becomes under *plan_policy*, and the secrets left empty.

    Its access settings (`ACCESS`) stay the project's: they are imported on their own.
    """
    incoming, filled = _incoming_section(archive, name, env_map, secrets)
    left_out = [p for p in archive.secrets_removed if p[0] == name and p not in filled]
    empty = _keep_project_secrets(incoming, current, left_out)
    key = _ACCESS_KEYS.get(name)
    if key is not None and isinstance(incoming, Mapping):
        incoming = {k: v for k, v in incoming.items() if k != key}
        if isinstance(current, Mapping) and key in current:
            incoming[key] = copy.deepcopy(current[key])
    if plan_policy == "keep_both" and current is not None:
        return _merge(current, incoming), empty
    return incoming, empty


def _access_key(name: str, key: str | None) -> str:
    return f"access:{name}" + (f".{key}" if key else "")


def _access_value(section: t.Any, key: str | None) -> t.Any:
    if key is None:
        return section
    return section.get(key) if isinstance(section, Mapping) else None


def _access_result(policy: str, current: t.Any, incoming: t.Any) -> t.Any:
    """Return what an access setting becomes when imported under *policy*."""
    if current is None or policy == "overwrite":
        return copy.deepcopy(incoming)
    if policy == "skip":
        return copy.deepcopy(current)
    if isinstance(current, list) and isinstance(incoming, list):
        return [*current, *(v for v in incoming if v not in current)]
    return _merge(current, incoming)


def _principals(value: t.Any, key: str | None) -> set[str]:
    """Return the people and groups an access setting names, as the dry run shows them."""
    if key is not None:
        return {str(v) for v in value or [] if isinstance(v, str)}
    value = _as_mapping(value)
    found = {f"person {p}" for p in _as_mapping(value.get("people"))}
    for field, label in (("admin_groups", "admin group"), ("assistant_groups", "assistant group")):
        items = value.get(field)
        if isinstance(items, list):
            found |= {f"{label} {g}" for g in items if isinstance(g, str)}
    return found


def _access_detail(current: t.Any, result: t.Any, key: str | None, included: bool) -> str:
    parts = []
    before, after = _principals(current, key), _principals(result, key)
    if after - before:
        parts.append("adds " + ", ".join(sorted(after - before)))
    if before - after:
        parts.append("removes " + ", ".join(sorted(before - after)))
    if key is None:
        other = sorted(
            str(k)
            for k in set(_as_mapping(current)) | set(_as_mapping(result))
            if k not in ("people", "admin_groups", "assistant_groups")
            and _as_mapping(current).get(k) != _as_mapping(result).get(k)
        )
        if other:
            parts.append("changes " + ", ".join(other))
    text = "; ".join(parts)
    if included:
        return f"{text[:1].upper()}{text[1:]}." if text else ""
    note = "Kept as it is here: access settings are imported only when you include them."
    return f"Importing it {text}. {note}" if text else note


_ENTRA_SECRET_PATH = ("permissions", "entra_graph", "client_secret")


def _entra_graph_identity_changed(current: t.Any, incoming: t.Any) -> bool:
    """Whether *current* and *incoming* ``permissions`` name different Entra Graph apps."""
    cur_eg = _as_mapping(_as_mapping(current).get("entra_graph"))
    inc_eg = _as_mapping(_as_mapping(incoming).get("entra_graph"))
    if not cur_eg or not inc_eg:
        return False
    return (cur_eg.get("tenant_id"), cur_eg.get("client_id")) != (
        inc_eg.get("tenant_id"),
        inc_eg.get("client_id"),
    )


def _access_incoming(
    archive: Archive,
    name: str,
    key: str | None,
    current: t.Any,
    env_map: Mapping[str, str],
    secrets: Mapping[str, str],
) -> tuple[t.Any, list[tuple]]:
    """Return the incoming value for an access entry with secrets filled or kept from *current*."""
    raw = _access_value(archive.sections[name], key)
    if raw is None:
        return None, []
    if key is not None:
        return rename_references(copy.deepcopy(raw), env_map), []
    incoming, filled = _incoming_section(archive, name, env_map, secrets)
    left_out = [p for p in archive.secrets_removed if p[0] == name and p not in filled]
    keepable: list[tuple] = []
    changed_app: list[tuple] = []
    for path in left_out:
        if path == _ENTRA_SECRET_PATH and _entra_graph_identity_changed(current, incoming):
            changed_app.append(path)
        else:
            keepable.append(path)
    empty = _keep_project_secrets(incoming, current, keepable) + changed_app
    return incoming, empty


def _access_rows(
    archive: Archive,
    project: Project | None,
    policy: str,
    env_map: Mapping[str, str],
    secrets: Mapping[str, str],
    include_access: bool,
) -> list[PlanRow]:
    rows = []
    for name, key in ACCESS:
        if name not in archive.sections:
            continue
        section = current_raw_section(project, name) if project is not None else None
        current = _access_value(section, key)
        incoming, empty = _access_incoming(archive, name, key, current, env_map, secrets)
        if incoming is None:
            continue
        if current is None:
            status = ADDED
        elif current == incoming:
            status = UNCHANGED
        else:
            status = CHANGED
        if status == UNCHANGED:
            action = "none"
        elif not include_access:
            action = "skip"
        elif status == ADDED:
            action = "add"
        else:
            action = {"skip": "skip", "overwrite": "overwrite", "keep_both": "merge"}[policy]
        result = _access_result(policy if include_access else "overwrite", current, incoming)
        detail = (
            "" if status == UNCHANGED else _access_detail(current, result, key, include_access)
        )
        rows.append(
            PlanRow(
                _access_key(name, key),
                "access",
                _ACCESS_LABELS.get(name, name),
                status,
                action,
                detail,
            )
        )
        if action in ("add", "overwrite", "merge"):
            entra_changed = name == "permissions" and _entra_graph_identity_changed(
                current, incoming
            )
            for path in empty:
                if action == "merge" and _get_path(result, path[1:]) is not _REMOVED:
                    continue
                if path == _ENTRA_SECRET_PATH and entra_changed:
                    secret_detail = (
                        "Left out of the archive and entra_graph tenant_id or client_id changed, "
                        "so the existing secret was not reused: set it in Admin or pass a "
                        "${VARIABLE} for it."
                    )
                else:
                    secret_detail = (
                        "Left out of the archive and not set here: set it in Admin or "
                        "pass a ${VARIABLE} for it."
                    )
                rows.append(
                    PlanRow(
                        f"secret:{path_text(path)}",
                        "secret",
                        path_text(path),
                        MISSING,
                        "set it",
                        secret_detail,
                    )
                )
    return rows


def access_after(plan: ImportPlan, project: Project | None) -> tuple[list[str], dict[str, t.Any]]:
    """Return the project's ``general.admins`` and ``permissions`` as importing *plan* leaves them."""
    values = {}
    rows = {r.key: r for r in plan.rows}
    for name, key in ACCESS:
        section = current_raw_section(project, name) if project is not None else None
        current = _access_value(section, key)
        row = rows.get(_access_key(name, key))
        if row is not None and row.action in ("add", "overwrite", "merge"):
            incoming, _ = _access_incoming(
                plan.archive, name, key, current, plan.env_map, plan.secrets
            )
            current = _access_result(plan.policy, current, incoming)
        values[name] = current
    admins = values["general"]
    return (
        list(admins) if isinstance(admins, list) else [],
        dict(_as_mapping(values["permissions"])),
    )


def plan_import(
    archive: Archive | bytes | t.BinaryIO | str | Path,
    project: Project | None,
    store: BaseAssetStore | None,
    *,
    policy: str = "skip",
    source_map: Mapping[str, str] | None = None,
    env_map: Mapping[str, str] | None = None,
    secrets: Mapping[str, str] | None = None,
    owner: str | None = None,
    source_registry: SourceRegistry | None = None,
    include_sections: bool = True,
    include_assets: bool = True,
    include_access: bool = False,
) -> ImportPlan:
    """Return what importing *archive* into *project* and *store* would do, changing nothing.

    *policy* is one of `POLICIES`. *source_map* renames data sources in
    the assets, *env_map* renames ``${VARIABLE}`` references, *secrets* fills
    the secrets the archive left out, by path (e.g.
    ``{"ai.providers.openrouter.api_key": "${PROD_OPENROUTER_KEY}"}``), each a
    ``${VARIABLE}`` reference, and *owner* gives every asset the import adds
    to that person; an asset it overwrites keeps the project's owner and
    sharing.

    The access settings (`ACCESS`: ``general.admins`` and the
    ``permissions`` section) are rows of their own, naming the people and
    groups they would add and remove, and keep the project's values unless
    *include_access* is true. The ``users``, ``database``, ``stores`` and ``store_routing`` sections
    (`KEPT_SECTIONS`) always keep the destination project's settings.
    """
    if policy not in POLICIES:
        raise ArchiveError(
            f"Unknown conflict policy {policy!r}; use one of {', '.join(POLICIES)}."
        )
    if not isinstance(archive, Archive):
        archive = read_archive(archive)
    source_map = {k: v for k, v in (source_map or {}).items() if v and v != k}
    env_map = {k: v for k, v in (env_map or {}).items() if v and v != k}
    secrets = dict(secrets or {})
    for where, value in secrets.items():
        if not isinstance(value, str) or not _REFERENCE.match(value):
            raise ArchiveError(
                f"The secret for {where} must be a ${{VARIABLE}} reference, never the value itself."
            )
    for old, new in env_map.items():
        for name in (old, new):
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
                raise ArchiveError(f"{name!r} is not an environment variable name.")
    rows: list[PlanRow] = []

    if include_sections:
        for name in sorted(archive.sections):
            if name in _ACCESS_SECTIONS:
                continue
            key = _ACCESS_KEYS.get(name)
            if key is not None and set(_as_mapping(archive.sections[name])) <= {key}:
                continue
            current = current_raw_section(project, name) if project is not None else None
            value, empty = _section_value(policy, archive, name, current, env_map, secrets)
            label = sections()[name].label if name in sections() else name
            if current is None:
                status, action = ADDED, "add"
            elif current == value:
                status, action = UNCHANGED, "none"
            else:
                status = CHANGED
                action = {"skip": "skip", "overwrite": "overwrite", "keep_both": "merge"}[policy]
            detail = ""
            if status == CHANGED:
                changed = sorted(
                    (
                        k
                        for k in set(_as_mapping(current)) | set(_as_mapping(value))
                        if _as_mapping(current).get(k) != _as_mapping(value).get(k)
                    ),
                    key=str,
                )
                detail = "Differs in " + ", ".join(map(str, changed)) if changed else ""
            if name in KEPT_SECTIONS and status != UNCHANGED:
                action, detail = "skip", _KEPT_DETAIL
            rows.append(PlanRow(f"section:{name}", "section", label, status, action, detail))
            if action in ("add", "overwrite", "merge"):
                for path in empty:
                    if action == "merge" and _get_path(value, path[1:]) is not _REMOVED:
                        continue
                    rows.append(
                        PlanRow(
                            f"secret:{path_text(path)}",
                            "secret",
                            path_text(path),
                            MISSING,
                            "set it",
                            "Left out of the archive and not set here: set it in Admin or "
                            "pass a ${VARIABLE} for it.",
                        )
                    )
        rows += _access_rows(archive, project, policy, env_map, secrets, include_access)
        directory = project.directory if project is not None and project.path else None
        for rel, content in sorted(archive.files.items()):
            existing = _theme_target(archive.sections, rel, content, directory)
            if existing is None:
                rows.append(
                    PlanRow(f"file:{rel}", "file", rel, ADDED, "none", "No project directory.")
                )
            elif not existing.exists():
                rows.append(PlanRow(f"file:{rel}", "file", rel, ADDED, "write"))
            elif existing.read_bytes() == content:
                rows.append(PlanRow(f"file:{rel}", "file", rel, UNCHANGED, "none"))
            else:
                action = "write" if policy == "overwrite" else "skip"
                rows.append(PlanRow(f"file:{rel}", "file", rel, CHANGED, action))

    have = {s.name: s for s in source_registry.sources()} if source_registry is not None else None
    for source in archive.sources:
        name = source.get("name")
        if not isinstance(name, str):
            continue
        target = source_map.get(name, name)
        renamed = f" as {target}" if target != name else ""
        if have is None:
            rows.append(
                PlanRow(
                    f"source:{name}",
                    "source",
                    name,
                    "unchecked",
                    f"use{renamed}",
                    "Not checked here.",
                )
            )
        elif target in have:
            rows.append(PlanRow(f"source:{name}", "source", name, UNCHANGED, f"use{renamed}"))
        else:
            rows.append(
                PlanRow(
                    f"source:{name}",
                    "source",
                    name,
                    MISSING,
                    "connect it",
                    f"Connect {target} in Admin, Sources, or map it to one the project has.",
                )
            )

    if include_assets:
        existing_assets = store.all_assets(None) if store is not None else []
        by_id = {m.asset_id: m for m in existing_assets}
        by_title = {(m.kind, m.title.casefold()): m for m in existing_assets}
        for model in archive.assets:
            incoming = _remapped(model, source_map, owner)
            match = by_id.get(model.asset_id)
            key = f"asset:{model.asset_id}"
            if match is not None:
                if _content(match) == _content(incoming):
                    status, action = UNCHANGED, "none"
                else:
                    status, action = CHANGED, _asset_action(policy)
                rows.append(
                    PlanRow(key, model.kind, model.title, status, action, target=match.asset_id)
                )
                continue
            match = by_title.get((model.kind, model.title.casefold()))
            if match is None:
                rows.append(PlanRow(key, model.kind, model.title, ADDED, "add"))
                continue
            if _content(match) == _content(incoming):
                rows.append(
                    PlanRow(key, model.kind, model.title, UNCHANGED, "none", target=match.asset_id)
                )
                continue
            rows.append(
                PlanRow(
                    key,
                    model.kind,
                    model.title,
                    CONFLICT,
                    _asset_action(policy),
                    f"The project has another {model.kind} named {match.title!r} ({match.asset_id}).",
                    target=match.asset_id,
                )
            )

    return ImportPlan(
        archive,
        rows,
        policy,
        dict(source_map),
        dict(env_map),
        secrets,
        owner,
        include_access=include_access,
    )


def _as_mapping(value: t.Any) -> Mapping:
    return value if isinstance(value, Mapping) else {}


def _asset_action(policy: str) -> str:
    return {"skip": "skip", "overwrite": "overwrite", "keep_both": "keep both"}[policy]


# ----------------------------------------------------------------------
# Applying it
# ----------------------------------------------------------------------


@dataclasses.dataclass
class ImportResult:
    """What an import did: the rows it wrote, those that failed and why, and the ids of new assets."""

    written: list[PlanRow] = dataclasses.field(default_factory=list)
    failed: list[tuple[PlanRow, str]] = dataclasses.field(default_factory=list)
    new_ids: dict[str, str] = dataclasses.field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.failed


def _unique_title(title: str, taken: set[str]) -> str:
    n = 2
    candidate = f"{title} ({n})"
    while candidate.casefold() in taken:
        n += 1
        candidate = f"{title} ({n})"
    return candidate


def apply_import(
    plan: ImportPlan,
    project: Project | None,
    store: BaseAssetStore | None,
    *,
    imported_by: str | None = None,
    audit: AuditTrail | None = None,
    on_change: Callable[[PlanRow], None] | None = None,
    keeps_admin: Callable[[list[str], dict[str, t.Any]], bool] | None = None,
) -> ImportResult:
    """Carry out *plan*: write its sections, files and assets, and log the import to *audit*.

    The project file and the store are read again first, so a section or
    asset changed since the plan was made is compared as it is now. Each item
    is written on its own; one that fails is reported in the result and the
    others are still written.

    When the plan writes access settings, *keeps_admin* is asked first with
    the admins and permissions the import leaves; if it says the person
    importing would no longer be an admin, nothing is written and
    `ArchiveError` is raised.
    """
    result = ImportResult()
    archive = plan.archive
    rows = {r.key: r for r in plan.rows}
    writes_access = any(r.kind == "access" and r.action in _WRITES for r in plan.rows)
    if writes_access and keeps_admin is not None and not keeps_admin(*access_after(plan, project)):
        raise ArchiveError(
            "Importing these access settings would take away your own admin access. "
            "Add yourself to the archive's admins, or import without its access settings."
        )

    for row in plan.rows:
        if row.kind != "section" or row.action not in ("add", "overwrite", "merge"):
            continue
        name = row.key.split(":", 1)[1]
        if name in KEPT_SECTIONS:
            result.failed.append((row, _KEPT_DETAIL + "."))
            continue
        if project is None:
            result.failed.append((row, "No project file to write to."))
            continue
        try:
            current = current_raw_section(project, name)
            value, _ = _section_value(
                "keep_both" if row.action == "merge" else "overwrite",
                archive,
                name,
                current,
                plan.env_map,
                plan.secrets,
            )
            project.set(name, value)
        except (ProjectError, OSError, ValueError, TypeError) as exc:
            result.failed.append((row, error_text(exc)))
            continue
        result.written.append(row)
        if on_change is not None:
            on_change(row)

    for name, key in ACCESS:
        row = rows.get(_access_key(name, key))
        if row is None or row.action not in ("add", "overwrite", "merge"):
            continue
        if project is None:
            result.failed.append((row, "No project file to write to."))
            continue
        try:
            section = current_raw_section(project, name)
            current = _access_value(section, key)
            incoming, _ = _access_incoming(archive, name, key, current, plan.env_map, plan.secrets)
            value = _access_result(plan.policy, current, incoming)
            if key is not None:
                value = {**_as_mapping(section), key: value}
            project.set(name, value)
        except (ProjectError, OSError, ValueError, TypeError) as exc:
            result.failed.append((row, error_text(exc)))
            continue
        result.written.append(row)
        if on_change is not None:
            on_change(row)

    directory = project.directory if project is not None and project.path else None
    for rel, content in archive.files.items():
        row = rows.get(f"file:{rel}")
        if row is None or row.action != "write" or directory is None:
            continue
        try:
            target = _theme_target(archive.sections, rel, content, directory)
            target.parent.mkdir(parents=True, exist_ok=True)
            if plan.policy == "overwrite":
                with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
                    image = Path(tmp) / target.name
                    image.write_bytes(content)
                    image.replace(target)
            else:
                with target.open("xb") as f:
                    f.write(content)
        except (OSError, ArchiveError) as exc:
            result.failed.append((row, error_text(exc)))
            continue
        result.written.append(row)

    if store is not None:
        existing = store.all_assets(None)
        titles = {m.title.casefold() for m in existing}
        for model in archive.assets:
            row = rows.get(f"asset:{model.asset_id}")
            if row is None or row.action not in ("add", "overwrite", "keep both"):
                continue
            incoming = _remapped(model, plan.source_map, plan.owner)
            history = archive.histories.get(model.asset_id)
            try:
                if row.action == "add":
                    incoming.revision = None
                    if store.get_asset(incoming.asset_id) is not None:
                        raise ArchiveError("An asset with this id was added since the dry run.")
                    store.save_asset(incoming)
                    if history:
                        store.replace_history(incoming.asset_id, history)
                elif row.action == "overwrite":
                    target = store.get_asset(row.target) if row.target else None
                    if target is None:
                        raise ArchiveError(
                            "The asset it would replace was deleted since the dry run."
                        )
                    incoming.asset_id = target.asset_id
                    incoming.user_id = target.user_id
                    incoming.permission = target.permission
                    incoming.revision = target.revision
                    store.save_asset(incoming)
                else:
                    from panel_flowdash.graph_ops import copy_nodes

                    copied = copy_nodes(
                        incoming,
                        [item.instance_id for item in incoming.nodes()],
                        source_asset_id=model.asset_id,
                    )
                    incoming.replace_nodes(copied.items, copied.edges)
                    incoming.asset_id = uuid.uuid4().hex[:12]
                    incoming.title = _unique_title(incoming.title, titles)
                    incoming.revision = None
                    store.save_asset(incoming)
                    result.new_ids[model.asset_id] = incoming.asset_id
                titles.add(incoming.title.casefold())
            except Exception as exc:
                result.failed.append((row, error_text(exc)))
                continue
            result.written.append(row)

    if audit is not None:
        audit.record(
            "project",
            person=imported_by,
            action="import",
            policy=plan.policy,
            written=len(result.written),
            failed=len(result.failed),
            assets=[
                r.name
                for r in result.written
                if r.kind not in ("section", "file", "secret", "access")
            ],
            sections=[r.name for r in result.written if r.kind == "section"],
            access=[r.name for r in result.written if r.kind == "access"] or None,
            source_map=plan.source_map or None,
            env_map=plan.env_map or None,
            exported_from=archive.manifest.get("exported_by"),
            exported_at=archive.manifest.get("exported_at"),
        )
    return result


def ensure_sections() -> None:
    """Register the built-in sections, so their loaders check what an import writes."""
    import panel_flowdash.admin.page  # noqa: F401
    from panel_flowdash.project import load_entry_points

    load_entry_points()
