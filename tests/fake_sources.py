"""A source registry for tests: an in-memory "warehouse" kind that stores its password encrypted."""

from __future__ import annotations

import datetime as dt

from panel_flowdash.sources import (
    ConnectedSource,
    SourceCheck,
    SourceError,
    SourceKind,
    SourceRegistry,
    SourceRequest,
    public_values,
    resolve_values,
    store_values,
)

PASSWORD = "warehouse-password-typed-in-browser-4242"

SCHEMA = {
    "type": "object",
    "properties": {
        "host": {"type": "string", "title": "Host", "description": "e.g. db.example.com"},
        "port": {"type": "integer", "title": "Port", "default": 5432},
        "auth": {
            "type": "string",
            "title": "Sign in with",
            "oneOf": [
                {"const": "password", "title": "Password"},
                {"const": "token", "title": "Token"},
            ],
        },
        "password": {
            "type": "string",
            "title": "Password",
            "writeOnly": True,
            "x-when": {"auth": "password"},
        },
        "token": {
            "type": "string",
            "title": "Token",
            "writeOnly": True,
            "x-when": {"auth": "token"},
        },
    },
    "required": ["host", "password", "token"],
}


class FakeRegistry(SourceRegistry):
    def __init__(self, tables=("orders", "customers"), used=()):
        self.stored: dict[str, dict] = {}
        self.requests: list[SourceRequest] = []
        self.tables = tuple(tables)
        self.used = list(used)
        self.disconnected: list[tuple[str, str | None]] = []

    def kinds(self):
        return [
            SourceKind(
                "warehouse",
                "Warehouse",
                SCHEMA,
                test=self.test,
                connect=self.connect,
                description="A fake warehouse.",
            ),
            SourceKind(
                "snowflake",
                "Snowflake",
                {"properties": {}},
                test=self.test,
                connect=self.connect,
                missing="needs the snowflake-connector-python package",
            ),
        ]

    def _values(self, request: SourceRequest) -> dict:
        previous = self.stored.get(request.replaces or "", {}).get("values")
        stored = store_values(
            SCHEMA, request.values, signed_in=request.signed_in, previous=previous
        )
        return resolve_values(SCHEMA, stored)

    def test(self, request: SourceRequest) -> SourceCheck:
        self.requests.append(request)
        values = self._values(request)
        secret = values.get("password") or values.get("token")
        if secret != PASSWORD:
            return SourceCheck(False, "The password is wrong.")
        return SourceCheck(True, f"Connected to {values['host']}.", self.tables)

    def connect(self, request: SourceRequest) -> ConnectedSource:
        if not self.test(request).ok:
            raise SourceError("The password is wrong.")
        previous = self.stored.pop(request.replaces, None) if request.replaces else None
        self.stored[request.name] = {
            "kind": request.kind,
            "values": store_values(
                SCHEMA,
                request.values,
                signed_in=request.signed_in,
                previous=previous["values"] if previous else None,
            ),
            "added_by": previous["added_by"] if previous else request.person,
            "added_at": previous["added_at"] if previous else dt.datetime.now(dt.UTC).isoformat(),
        }
        return self._source(request.name)

    def _source(self, name: str) -> ConnectedSource:
        entry = self.stored[name]
        return ConnectedSource(
            name=name,
            kind=entry["kind"],
            tables=self.tables,
            location=f"warehouse://{entry['values']['host']}",
            added_by=entry["added_by"],
            added_at=entry["added_at"],
            checked_at=entry["added_at"],
            values=public_values(SCHEMA, entry["values"]),
        )

    def sources(self):
        return [self._source(name) for name in self.stored]

    def disconnect(self, name, person=None):
        self.stored.pop(name)
        self.disconnected.append((name, person))

    def used_by(self, name):
        return self.used

    def check(self, name):
        values = resolve_values(SCHEMA, self.stored[name]["values"])
        return SourceCheck(values.get("password") == PASSWORD, "Still connected.", self.tables)
