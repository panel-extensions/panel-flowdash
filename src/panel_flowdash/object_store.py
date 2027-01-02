"""JSON assets on fsspec filesystems with conditional object writes."""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import logging
import random
import time
from datetime import UTC, datetime
from functools import wraps
from glob import has_magic
from pathlib import Path
from urllib.request import url2pathname

from panel_flowdash.asset_store import (
    MALFORMED_ERRORS,
    AssetConflictError,
    AssetModel,
    AssetStoreError,
    BaseAssetStore,
    _decode_comments,
    check_model_version,
    check_revision,
)
from panel_flowdash.json_store import (
    _COMMENTS_DIR,
    _HISTORY_DIR,
    _SAFE_ID,
    _decode_history,
    _decode_model,
    _history_line,
    _model_json,
)

log = logging.getLogger(__name__)

_EXTRAS = {"s3": "s3", "gs": "gcs", "az": "azure", "file": "object", "memory": "object"}


def _retry_conflicts(operation):
    """Only replay changes that can be applied to a newer document, never a save."""

    @wraps(operation)
    def retry(*args, **kwargs):
        for attempt in range(4):
            try:
                return operation(*args, **kwargs)
            except AssetConflictError:
                time.sleep(random.uniform(0, 0.005 * 2**attempt))
        return operation(*args, **kwargs)

    return retry


def _file_path(url: str) -> Path:
    return Path(url2pathname(url.removeprefix("file://")))


def _filesystem(url, last_writer_wins, options):
    protocol, _, location = url.partition("://")
    if protocol not in _EXTRAS or not location.strip("/") or "::" in url:
        raise ValueError("Use an s3://, gs://, az://, file:// or memory:// asset URL.")
    if protocol in ("memory", "file") and last_writer_wins is not True:
        raise ValueError(
            f"{protocol}:// has no conditional updates. Set last_writer_wins: true "
            "only if there is a single writer."
        )
    try:
        from fsspec.core import url_to_fs

        conflicts = (FileExistsError,)
        missing = (FileNotFoundError,)
        if protocol == "gs":
            # Older gcsfs accepts but silently ignores if_generation_match.
            from gcsfs.retry import GenerationMismatchError

            conflicts = (FileExistsError, GenerationMismatchError)
        elif protocol == "az":
            from azure.core.exceptions import ResourceModifiedError, ResourceNotFoundError

            conflicts = (FileExistsError, ResourceModifiedError)
            missing = (FileNotFoundError, ResourceNotFoundError)
        elif protocol == "s3":
            # Avoid a HEAD per object when planning multipart reads. s3fs < 2026.3
            # accepts max_concurrency on the filesystem but not on cat.
            options = {"max_concurrency": 1, **options}
        elif protocol == "file":
            path = _file_path(url)
            if not path.is_absolute():
                raise ValueError("Use an absolute file:// URL for a local object store.")
            url = str(path.resolve())
        fs, root = url_to_fs(url, **{**options, "use_listings_cache": False})
    except ImportError as exc:
        raise ImportError(
            f"Install 'panel-flowdash[{_EXTRAS[protocol]}]' for {protocol}:// assets."
        ) from exc
    if protocol == "s3":
        # s3fs silently filters out parameters unknown to botocore.
        from botocore.session import get_session

        service = get_session().get_service_model("s3")
        put = service.operation_model("PutObject").input_shape.members
        delete = service.operation_model("DeleteObject").input_shape.members
        if not {"IfMatch", "IfNoneMatch"} <= put.keys() or "IfMatch" not in delete:
            raise ImportError("Upgrade botocore for conditional S3 writes.")
    return fs, root.rstrip("/"), protocol, conflicts, missing


async def _read_blob(fs, path):
    container, blob, _ = fs.split_path(path)
    async with fs.service_client.get_blob_client(container, blob) as client:
        stream = await client.download_blob()
        return await stream.readall(), stream.properties.etag


async def _delete_blob(fs, path, conditions):
    # adlfs.rm_file doesn't forward the ETag condition to delete_blob.
    container, blob, _ = fs.split_path(path)
    async with fs.service_client.get_blob_client(container, blob) as client:
        await client.delete_blob(**conditions)


class ObjectAssetStore(BaseAssetStore):
    """Store JSON assets, comments and edit history under a bucket prefix.

    Pass an ``s3://``, ``gs://`` or ``az://`` URL and optionally fsspec
    ``storage_options``. ``memory://`` and ``file://`` are for single writers
    and require ``last_writer_wins=True``. A model without a revision is a
    create, never permission to overwrite an existing object. Listings share
    cached models; use ``load_asset`` for a private copy before editing.
    """

    def __init__(self, url: str, *, last_writer_wins: bool = False, storage_options=None):
        self.fs, self.root, self._protocol, self._conflicts, self._missing = _filesystem(
            url, last_writer_wins, storage_options or {}
        )
        self._listing = {}
        self._warned = set()

    def _read(self, key):
        from fsspec.asyn import sync

        path = f"{self.root}/{key}"
        # Get the token and bytes from the same response. A separate stat
        # could pair stale content with the next writer's token.
        try:
            if self._protocol == "s3":
                bucket, name, _ = self.fs.split_path(path)
                response = self.fs.call_s3("get_object", Bucket=bucket, Key=name)
                body = response["Body"]
                try:
                    return sync(self.fs.loop, body.read), response["ETag"]
                finally:
                    body.close()
            if self._protocol == "gs":
                bucket, name, _ = self.fs.split_path(path)
                headers, data = self.fs.call("GET", "b/{}/o/{}", bucket, name, alt="media")
                return data, int(headers["x-goog-generation"])
            if self._protocol == "az":
                return sync(self.fs.loop, _read_blob, self.fs, path)
            return self.fs.cat_file(path), True
        except self._missing:
            return None, None

    def _commit(self, key, data, token):
        """Create if token is absent, otherwise replace or delete that exact version."""
        path = f"{self.root}/{key}"
        if self._protocol == "s3":
            # One PutObject even for large histories: s3fs can switch to
            # multipart and omit the condition on CompleteMultipartUpload.
            bucket, name, _ = self.fs.split_path(path)
            condition = {"IfNoneMatch": "*"} if token is None else {"IfMatch": token}
            if data is None:
                self.fs.call_s3("delete_object", Bucket=bucket, Key=name, **condition)
            else:
                self.fs.call_s3("put_object", Bucket=bucket, Key=name, Body=data, **condition)
        elif self._protocol == "gs":
            if data is None:
                bucket, name, _ = self.fs.split_path(path)
                self.fs.call("DELETE", "b/{}/o/{}", bucket, name, ifGenerationMatch=token)
            else:
                self.fs.pipe_file(path, data, if_generation_match=token or 0)
        elif self._protocol == "az":
            from azure.core import MatchConditions
            from fsspec.asyn import sync

            condition = {"etag": token, "match_condition": MatchConditions.IfNotModified}
            if data is None:
                sync(self.fs.loop, _delete_blob, self.fs, path, condition)
            elif token is None:
                self.fs.pipe_file(path, data, mode="create")
            else:
                self.fs.pipe_file(path, data, **condition)
        elif data is None:
            self.fs.rm_file(path)
        else:
            self.fs.makedirs(path.rsplit("/", 1)[0], exist_ok=True)
            with self.fs.open(path, "xb" if token is None else "wb") as stream:
                stream.write(data)

    def _write(self, aid, key, data, token, revision=None) -> bool:
        """Return False only when another writer already deleted the target."""
        try:
            self._commit(key, data, token)
        except (OSError, *self._conflicts, *self._missing) as exc:
            # A missing version fails If-Match, but a 404 on create can mean a missing bucket.
            if isinstance(exc, self._missing):
                if token is None:
                    raise
            elif not isinstance(exc, self._conflicts):
                # s3fs wraps botocore's ClientError in an OSError.
                response = getattr(exc.__cause__, "response", None)
                if not isinstance(response, dict):
                    raise
                if response.get("ResponseMetadata", {}).get("HTTPStatusCode") not in (409, 412):
                    raise
            if data is None and self._read(key)[1] is None:
                return False
            current = self._load_any(aid)
            raise AssetConflictError(aid, revision, current.revision if current else None) from exc
        return True

    def _model(self, aid):
        if not _SAFE_ID.match(aid):
            return None, None
        data, token = self._read(f"{aid}.json")
        if data is None:
            return None, None
        return self._parse_model(aid, data), token

    def _parse_model(self, aid, data):
        try:
            fields = json.loads(data)
            dropped = []
            model = _decode_model(fields, lambda name, exc: dropped.append((name, exc)))
            if model.asset_id != aid:
                raise ValueError("asset id does not match the object name")
            for name in ("created_at", "updated_at"):
                if fields.get(name):
                    value = datetime.fromisoformat(fields[name])
                    setattr(model, name, value if value.tzinfo else value.replace(tzinfo=UTC))
        except MALFORMED_ERRORS as exc:
            log.warning("Skipping malformed asset %s.json (%r)", aid, exc)
            return None
        if dropped:
            # Not every backend reports a version token, so warn once per content.
            digest = hashlib.blake2b(data, digest_size=16).digest()
            for name, exc in dropped:
                if (aid, digest, name) in self._warned:
                    continue
                self._warned.add((aid, digest, name))
                log.warning(
                    "Ignoring malformed %s in dashboard file %s (%s)",
                    name,
                    aid,
                    type(exc).__name__,
                )
        return model

    def _load_any(self, asset_id):
        return self._model(asset_id)[0]

    def _all_assets(self):
        try:
            entries = self.fs.ls(self.root, detail=True)
        except self._missing:
            entries = []
        previous = self._listing
        listing = {}
        missing = {}
        for entry in entries:
            path = entry["name"]
            name = path.rsplit("/", 1)[-1]
            if entry["type"] != "file" or not name.endswith(".json"):
                continue
            aid = name[:-5]
            if not _SAFE_ID.match(aid):
                continue
            token = entry.get("ETag") or entry.get("generation") or entry.get("etag")
            cached = previous.get(path)
            if token is not None and cached and cached[0] == token:
                listing[path] = cached
            elif has_magic(path):
                # cat expands globs even in a list of literal paths.
                listing[path] = (token, self._load_any(aid))
            else:
                missing[path] = (aid, token)

        if missing:
            objects = self.fs.cat(list(missing), on_error="return")
            for path, data in objects.items():
                if isinstance(data, FileNotFoundError):
                    continue  # Deleted since ls.
                if isinstance(data, Exception):
                    raise data
                aid, token = missing[path]
                listing[path] = (token, self._parse_model(aid, data))
        self._listing = listing
        return sorted(
            (model for _, model in listing.values() if model is not None),
            key=lambda m: m.updated_at or datetime.min.replace(tzinfo=UTC),
            reverse=True,
        )

    def _put_model(self, model, token, expected=None, *, restore=False):
        check_model_version(model)
        now = datetime.now(UTC)
        created = model.created_at or now
        updated = model.updated_at if restore and model.updated_at else now
        data = _model_json(model, created_at=created.isoformat(), updated_at=updated.isoformat())
        aid = model.asset_id
        self._write(aid, f"{aid}.json", data.encode(), token, expected)

    def save_asset(self, dashboard: AssetModel) -> None:
        aid = dashboard.asset_id
        if not _SAFE_ID.match(aid):
            raise ValueError(f"Invalid asset id {aid!r}.")
        stored, token = self._model(aid)
        dashboard._check_metadata(stored._metadata() if stored else None)
        if stored is not None and stored.user_id != dashboard.user_id:
            raise AssetStoreError(f"The dashboard id {aid!r} is already used by another user.")
        check_model_version(dashboard, stored.version if stored else None)
        if token is not None and (stored is None or dashboard.revision is None):
            raise AssetConflictError(aid, dashboard.revision, stored.revision if stored else None)
        revision = check_revision(dashboard, stored.revision if stored else None)
        incoming = dataclasses.replace(dashboard, revision=revision)
        if stored:
            incoming.created_at = stored.created_at
        self._put_model(incoming, token, dashboard.revision)
        if token is None:
            # Only after winning the conditional create, so a losing writer
            # cannot drop a racing creator's side documents.
            self._delete_sidecars(aid)
        dashboard.revision = revision

    def _restore_metadata(self, model):
        _, token = self._model(model.asset_id)
        self._put_model(model, token, restore=True)

    @_retry_conflicts
    def _change(self, aid, owner=None, **changes):
        model, token = self._model(aid)
        if model is None or (owner is not None and model.user_id != owner):
            return False
        self._put_model(dataclasses.replace(model, **changes), token, model.revision)
        return True

    def rename_asset(self, user_id, asset_id, new_title):
        return self._change(asset_id, user_id, title=new_title)

    def set_permission(self, asset_id, permission):
        return self._change(asset_id, permission=permission)

    def set_owner(self, asset_id, owner):
        return self._change(asset_id, user_id=owner)

    def delete_asset(self, user_id, asset_id):
        return self._delete(user_id, asset_id, False, None)

    def delete_asset_unless_discussed(self, user_id, asset_id, expected_revision=None):
        return self._delete(user_id, asset_id, True, expected_revision)

    def _delete(self, user_id, aid, check_comments, expected):
        model, token = self._model(aid)
        if model is None or model.user_id != user_id:
            return False
        if expected is not None and model.revision != expected:
            return False
        if check_comments:
            comments = self.load_comments(aid)
            if any(not c.get("thread") for c in comments.get("comments") or []):
                return False
        try:
            if not self._write(aid, f"{aid}.json", None, token, model.revision):
                return False
        except AssetConflictError:
            if check_comments:
                return False
            raise
        # Remove even a side document written just before the model disappeared.
        self._delete_sidecars(aid)
        return True

    def _delete_sidecars(self, aid):
        for key in (f"{_COMMENTS_DIR}/{aid}.json", f"{_HISTORY_DIR}/{aid}.jsonl"):
            with contextlib.suppress(*self._missing):
                self.fs.rm_file(f"{self.root}/{key}")

    def _comments(self, aid):
        if not _SAFE_ID.match(aid):
            return {}, None
        data, token = self._read(f"{_COMMENTS_DIR}/{aid}.json")
        return _decode_comments(data.decode()) if data else {}, token

    def load_comments(self, asset_id):
        return self._comments(asset_id)[0]

    @_retry_conflicts
    def update_comments(self, asset_id, change):
        if self._load_any(asset_id) is None:
            return None
        comments, token = self._comments(asset_id)
        document = change(comments)
        data = json.dumps(document, ensure_ascii=False, sort_keys=True, indent=1).encode()
        self._write(asset_id, f"{_COMMENTS_DIR}/{asset_id}.json", data, token)
        return document

    def delete_comments(self, asset_id):
        _, token = self._comments(asset_id)
        if token is not None:
            self._write(asset_id, f"{_COMMENTS_DIR}/{asset_id}.json", None, token)

    def _history(self, aid):
        if not _SAFE_ID.match(aid):
            return [], None
        data, token = self._read(f"{_HISTORY_DIR}/{aid}.jsonl")
        return _decode_history(data.decode()) if data else [], token

    def load_history(self, asset_id):
        return self._history(asset_id)[0]

    def append_history(self, asset_id, record):
        self.rewrite_history(asset_id, lambda records: [*records, record])

    def replace_history(self, asset_id, records):
        self.rewrite_history(asset_id, lambda _: records)

    @_retry_conflicts
    def rewrite_history(self, asset_id, rewrite):
        records, token = self._history(asset_id)
        kept = rewrite(records)
        if kept is not records and self._load_any(asset_id) is not None:
            data = "".join(map(_history_line, kept)).encode()
            self._write(asset_id, f"{_HISTORY_DIR}/{asset_id}.jsonl", data, token)
        return kept

    def delete_history(self, asset_id):
        _, token = self._history(asset_id)
        if token is not None:
            self._write(asset_id, f"{_HISTORY_DIR}/{asset_id}.jsonl", None, token)
