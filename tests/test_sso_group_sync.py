"""Tests for enterprise SSO group sync: mapping, Entra ID overage, trusted headers and YAML."""

from __future__ import annotations

import argparse
import asyncio
import http.server
import io
import json
import logging
import socket
import sys
import threading
import urllib.error
from contextlib import contextmanager
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import PropertyMock, patch

import panel as pn
import pytest
from bokeh.document import Document
from bokeh.server.contexts import _RequestProxy
from bokeh.util.token import generate_jwt_token
from panel.command.serve import Serve as PanelServe
from panel.io.state import set_curdoc

from panel_flowdash import (
    AuthConfig,
    EntraGraphConfig,
    auth as auth_module,
    project as project_module,
)
from panel_flowdash.admin.permission_editor import known_principals
from panel_flowdash.admin.permissions import PermissionsForm
from panel_flowdash.app import FlowDashApp
from panel_flowdash.asset_store import MemoryAssetStore
from panel_flowdash.auth import (
    _fetch_entra_groups_async,
    _http_json,
    clear_entra_graph_cache,
    make_authorize_callback,
    prefetch_entra_groups,
    resolve_identity,
    wrap_auth_provider,
)
from panel_flowdash.command.serve import Serve
from panel_flowdash.permissions import effective_auth_config
from panel_flowdash.project import PROJECT_FILE, Project, ProjectError, load_project, parse_project
from panel_flowdash.project_archive import apply_import, export_project, plan_import, strip_secrets
from panel_flowdash.registry import PanelAppMetadata, RegistryEntry
from panel_flowdash.secret_store import KEY_ENV, encrypt_secret, fernet_key


@pytest.fixture(autouse=True)
def _clean_graph_cache(monkeypatch):
    # The project file may only name these because the operator allows them.
    monkeypatch.setenv("FLOWDASH_ENTRA_ENV_VARS", "ENTRA_SECRET ENTRA_YAML_SECRET ENTRA_PROD")
    clear_entra_graph_cache()
    auth_module._clear_auth_warnings()
    yield
    clear_entra_graph_cache()
    auth_module._clear_auth_warnings()


@contextmanager
def panel_session(user, user_info):
    """Patch Panel's read-only user and user_info session properties."""
    state_cls = type(pn.state)
    with (
        patch.object(state_cls, "user", PropertyMock(return_value=user)),
        patch.object(state_cls, "user_info", PropertyMock(return_value=user_info)),
    ):
        yield


def _page_entry(app_id: str, *, allow_groups=()):
    section, name = app_id.split("/")
    return RegistryEntry(
        app_id=app_id,
        section=section,
        name=name,
        page_path=f"/{app_id}",
        module_name=app_id.replace("/", "."),
        metadata=PanelAppMetadata(page=True, component=False, allow_groups=list(allow_groups)),
    )


def _http_request(peer: str | None, headers=None, family=socket.AF_INET):
    context = SimpleNamespace(
        address=(peer, 50000) if peer else "/tmp/flowdash.sock",
        address_family=family if peer else getattr(socket, "AF_UNIX", -1),
    )
    return SimpleNamespace(
        arguments={},
        cookies={},
        headers=dict(headers or {}),
        connection=SimpleNamespace(context=context),
        protocol="http",
        host="127.0.0.1:5006",
        path="/",
        uri="/",
    )


def _doc(peer: str | None, headers=None, payload_headers=None):
    doc = Document()
    request = _http_request(peer, headers)
    if payload_headers is not None:
        request = _RequestProxy(request, arguments={}, cookies={}, headers=payload_headers)
    session_context = SimpleNamespace(id="session", request=request, server_context=None)
    doc._session_context = lambda: session_context
    return doc


class _FakeHTTPResponse:
    def __init__(self, payload: dict):
        self._body = json.dumps(payload).encode("utf-8")

    def read(self, limit: int = -1) -> bytes:
        return self._body if limit < 0 else self._body[:limit]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class TestGroupMapping:
    def test_defaults_keep_existing_claim_behavior(self):
        with panel_session("alice@example.com", {"groups": ["analysts", "finance"]}):
            ident = resolve_identity(AuthConfig())
        assert ident.groups == frozenset({"analysts", "finance"})

    def test_entra_guid_mapping_pass_and_drop(self):
        guid_analysts = "8b3c1c1a-4f9e-4c0d-9b2a-111111111111"
        guid_admins = "9c4d2d2b-5a0f-4d1e-8c3b-222222222222"
        guid_unmapped = "00000000-0000-0000-0000-999999999999"
        claims = {"groups": [guid_analysts, guid_admins, guid_unmapped]}

        cfg_pass = AuthConfig(
            group_map={
                guid_analysts: "analysts",
                guid_admins: ["analysts", "admins"],
            },
            unmapped_groups="pass",
        )
        with panel_session("alice@contoso.com", claims):
            ident_pass = resolve_identity(cfg_pass)
        assert ident_pass.groups == frozenset({"analysts", "admins", guid_unmapped})

        cfg_drop = AuthConfig(
            group_map={
                guid_analysts: "analysts",
                guid_admins: ["analysts", "admins"],
            },
            unmapped_groups="drop",
        )
        with panel_session("alice@contoso.com", claims):
            ident_drop = resolve_identity(cfg_drop)
        assert ident_drop.groups == frozenset({"analysts", "admins"})

    def test_okta_names_with_spaces_and_explicit_suppression(self):
        claims = {"groups": ["Okta - Data Analysts", "Everyone", "Okta - Finance"]}
        cfg = AuthConfig(
            group_map={
                "Okta - Data Analysts": "analysts",
                "Everyone": [],
            },
            unmapped_groups="pass",
        )
        with panel_session("alice@okta.example", claims):
            ident = resolve_identity(cfg)
        assert ident.groups == frozenset({"analysts", "Okta - Finance"})

    def test_drop_mode_does_not_drop_static_user_groups_or_callback(self):
        cfg = AuthConfig(
            group_map={"guid-1": "analysts"},
            unmapped_groups="drop",
            user_groups={"alice@contoso.com": frozenset({"static-team"})},
            resolve_groups=lambda ident: ["dynamic-team"],
        )
        with panel_session("alice@contoso.com", {"groups": ["guid-1", "guid-ignored"]}):
            ident = resolve_identity(cfg)
        assert ident.groups == frozenset({"analysts", "static-team", "dynamic-team"})

    def test_drop_mode_with_empty_map_drops_all_claim_groups(self):
        cfg = AuthConfig(unmapped_groups="drop")
        with panel_session("alice@contoso.com", {"groups": ["guid-1"]}):
            ident = resolve_identity(cfg)
        assert ident.groups == frozenset()

    def test_mapping_applies_at_http_authorize_callback(self):
        registry = {"Sec/report": _page_entry("Sec/report", allow_groups=["finance"])}
        cfg = AuthConfig(
            group_map={"guid-finance": "finance"},
            unmapped_groups="drop",
        )
        cb = make_authorize_callback(registry, cfg)
        with panel_session("alice@contoso.com", {"groups": ["guid-finance"]}):
            assert cb({}, "/Sec/report") is True
        with panel_session("bob@contoso.com", {"groups": ["finance"]}):
            assert cb({}, "/Sec/report") is False

    def test_mapping_rejects_invalid_unmapped_mode(self):
        with pytest.raises(ValueError, match="unmapped_groups"):
            AuthConfig(unmapped_groups="ignore")  # type: ignore[arg-type]

    def test_mapping_rejects_whitespace_and_non_string_targets(self):
        with pytest.raises(ValueError, match="non-empty group name"):
            AuthConfig(group_map={"guid-1": "   "})
        with pytest.raises(TypeError, match="non-empty strings"):
            AuthConfig(group_map={"guid-1": [123]})  # type: ignore[dict-item]
        with pytest.raises(TypeError, match="non-empty strings"):
            AuthConfig(group_map={"guid-1": ["analysts", "  "]})

    def test_from_module_reads_sso_group_fields(self):
        class Mod:
            group_claims: ClassVar = ["groups", "roles"]
            group_map: ClassVar = {"guid-1": "analysts", "guid-2": ["analysts", "admins"]}
            unmapped_groups = "drop"
            entra_graph: ClassVar = {
                "tenant_id": "contoso.onmicrosoft.com",
                "client_id": "app-id",
                "client_secret": "${ENTRA_SECRET}",
                "timeout": 3.5,
                "cache_ttl": 600,
            }
            group_header = "X-Forwarded-Groups"

        cfg = AuthConfig.from_module(Mod)
        assert cfg.group_map == {
            "guid-1": frozenset({"analysts"}),
            "guid-2": frozenset({"analysts", "admins"}),
        }
        assert cfg.unmapped_groups == "drop"
        assert cfg.entra_graph is not None
        assert cfg.entra_graph.tenant_id == "contoso.onmicrosoft.com"
        assert cfg.entra_graph.timeout == 3.5
        assert cfg.entra_graph.cache_ttl == 600.0
        assert cfg.group_header == "X-Forwarded-Groups"

    def test_known_groups_includes_mapped_group_targets(self, tmp_path):
        cfg = AuthConfig(
            group_map={"guid-1": "analysts", "guid-2": ["finance", "admins"]},
            unmapped_groups="drop",
        )
        with panel_session("alice@contoso.com", {"groups": []}):
            app = FlowDashApp(
                registry={},
                project_dir=tmp_path,
                store=MemoryAssetStore(),
                auth_config=cfg,
                notifications=False,
                include_builtin_components=False,
            )
        assert {"analysts", "finance", "admins"} <= set(app._known_groups())

    def test_known_principals_from_project_includes_group_map_targets(self, tmp_path):
        path = tmp_path / PROJECT_FILE
        path.write_text(
            "permissions:\n"
            "  admin_groups: [admins]\n"
            "  group_map:\n"
            "    guid-1: analysts\n"
            "    guid-2: [finance, ops]\n",
            encoding="utf-8",
        )
        project = load_project(path)
        _, groups = known_principals(project=project)
        assert {"admins", "analysts", "finance", "ops"} <= set(groups)

    def test_group_map_targeting_admin_groups_under_pass_warns_once(self, caplog):
        with caplog.at_level(logging.WARNING, logger="panel_flowdash"):
            AuthConfig(
                group_map={"Okta - Admins": "admins"},
                admin_groups=frozenset({"admins"}),
                unmapped_groups="pass",
            )
            AuthConfig(
                group_map={"Okta - Admins": "admins"},
                admin_groups=frozenset({"admins"}),
                unmapped_groups="pass",
            )
        warnings = [r for r in caplog.records if "unmapped_groups='drop'" in r.getMessage()]
        assert len(warnings) == 1
        assert "admins" in warnings[0].getMessage()

        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="panel_flowdash"):
            AuthConfig(
                group_map={"Okta - Admins": "admins"},
                admin_groups=frozenset({"admins"}),
                unmapped_groups="drop",
            )
        assert caplog.records == []


class TestEntraGroupOverage:
    TENANT_GUID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"

    def _graph_cfg(self, **overrides):
        params = dict(
            tenant_id=self.TENANT_GUID,
            client_id="client-123",
            client_secret="top-secret-value",
            timeout=4.0,
            cache_ttl=3600.0,
        )
        params.update(overrides)
        return EntraGraphConfig(**params)

    def test_secret_is_never_in_repr(self):
        graph = self._graph_cfg(client_secret="super-sensitive-secret-999")
        cfg = AuthConfig(entra_graph=graph)
        assert "super-sensitive-secret-999" not in repr(graph)
        assert "super-sensitive-secret-999" not in repr(cfg)

    @pytest.mark.parametrize("bad_tenant", [".", "..", "a..b", ".contoso.com", "contoso.com."])
    def test_rejects_dot_segment_and_malformed_tenants(self, bad_tenant):
        with pytest.raises(ValueError, match="tenant_id"):
            self._graph_cfg(tenant_id=bad_tenant)

    @pytest.mark.parametrize("bad_value", [float("nan"), float("inf"), float("-inf")])
    def test_rejects_non_finite_timeout_and_cache_ttl(self, bad_value):
        with pytest.raises(ValueError, match="timeout"):
            self._graph_cfg(timeout=bad_value)
        with pytest.raises(ValueError, match="cache_ttl"):
            self._graph_cfg(cache_ttl=bad_value)

    def test_normal_token_never_calls_graph(self):
        cfg = AuthConfig(entra_graph=self._graph_cfg())
        with (
            panel_session("alice@contoso.com", {"oid": "user-1", "groups": ["guid-1"]}),
            patch.object(auth_module._GRAPH_HTTP_OPENER, "open") as mock_open,
        ):
            ident = resolve_identity(cfg)
        assert ident.groups == frozenset({"guid-1"})
        mock_open.assert_not_called()

    def test_hasgroups_with_present_groups_does_not_call_graph(self):
        cfg = AuthConfig(entra_graph=self._graph_cfg())
        claims = {"oid": "user-1", "groups": ["guid-1"], "hasgroups": True}
        with (
            panel_session("alice@contoso.com", claims),
            patch.object(auth_module._GRAPH_HTTP_OPENER, "open") as mock_open,
        ):
            ident = resolve_identity(cfg)
        assert ident.groups == frozenset({"guid-1"})
        mock_open.assert_not_called()

    @pytest.mark.parametrize(
        "overage_claims",
        [
            {
                "oid": "user-1",
                "_claim_names": {"groups": "src1"},
                "_claim_sources": {
                    "src1": {
                        "endpoint": "https://graph.microsoft.com/v1.0/users/user-1/getMemberObjects"
                    }
                },
            },
            {"oid": "user-1", "hasgroups": True},
        ],
    )
    def test_overage_without_graph_config_warns_and_does_not_block(self, overage_claims, caplog):
        cfg = AuthConfig(user_groups={"alice@contoso.com": frozenset({"local-team"})})
        login_1 = {**overage_claims, "uti": "login-1"}
        login_2 = {**overage_claims, "uti": "login-2"}
        with caplog.at_level(logging.WARNING, logger="panel_flowdash"):
            with panel_session("alice@contoso.com", login_1):
                ident = resolve_identity(cfg)
                resolve_identity(cfg)
            assert ident.user == "alice@contoso.com"
            assert ident.groups == frozenset({"local-team"})
            assert sum("overage" in r.getMessage().lower() for r in caplog.records) == 1

            with panel_session("alice@contoso.com", login_2):
                resolve_identity(cfg)
            assert sum("overage" in r.getMessage().lower() for r in caplog.records) == 2

    def test_overage_ignored_when_groups_claim_is_not_configured(self, caplog):
        cfg = AuthConfig(group_claims=("roles",), entra_graph=self._graph_cfg())
        claims = {"oid": "user-1", "roles": ["App.Reader"], "hasgroups": True}
        with (
            caplog.at_level(logging.WARNING, logger="panel_flowdash"),
            panel_session("alice@contoso.com", claims),
            patch.object(auth_module._GRAPH_HTTP_OPENER, "open") as mock_open,
        ):
            ident = resolve_identity(cfg)
        assert ident.groups == frozenset({"App.Reader"})
        mock_open.assert_not_called()
        assert caplog.text == ""

    def test_overage_fetches_paginated_groups_maps_and_caches_per_login(self, monkeypatch):
        monkeypatch.setenv("ENTRA_TEST_SECRET", "env-secret-value")
        cfg = AuthConfig(
            group_map={"guid-1": "analysts", "guid-2": "finance"},
            unmapped_groups="drop",
            entra_graph=self._graph_cfg(client_secret="${ENTRA_TEST_SECRET}"),
        )
        calls = []

        def fake_urlopen(req, timeout=None):
            calls.append((req.full_url, req.get_method(), dict(req.header_items()), timeout))
            if "login.microsoftonline.com" in req.full_url:
                assert b"client_secret=env-secret-value" in req.data
                return _FakeHTTPResponse({"access_token": "graph-tok-1", "expires_in": 3600})
            if "skiptoken=page2" in req.full_url:
                return _FakeHTTPResponse({"value": [{"id": "guid-2"}, {"id": "guid-unmapped"}]})
            return _FakeHTTPResponse(
                {
                    "value": [{"id": "guid-1"}],
                    "@odata.nextLink": "https://graph.microsoft.com/v1.0/users/user-1/transitiveMemberOf/microsoft.graph.group?$skiptoken=page2",
                }
            )

        login_1 = {
            "oid": "user-1",
            "tid": self.TENANT_GUID,
            "uti": "login-token-1",
            "iat": 1700000000,
            "_claim_names": {"groups": "src1"},
        }
        with patch.object(auth_module._GRAPH_HTTP_OPENER, "open", side_effect=fake_urlopen):
            with panel_session("alice@contoso.com", login_1):
                first = resolve_identity(cfg)
                second = resolve_identity(cfg)
            assert first.groups == frozenset({"analysts", "finance"})
            assert second.groups == frozenset({"analysts", "finance"})
            # 1 token request + 2 paginated group pages, NOT repeated on second call.
            assert len(calls) == 3
            assert all(0 < c[3] <= 4.0 for c in calls)
            assert calls[1][2]["Authorization"] == "Bearer graph-tok-1"

            # A new login (new uti/iat) queries Graph again while reusing the cached app token.
            login_2 = {**login_1, "uti": "login-token-2", "iat": 1700000500}
            with panel_session("alice@contoso.com", login_2):
                third = resolve_identity(cfg)
            assert third.groups == frozenset({"analysts", "finance"})
            # Only 2 more group page calls (app token stayed cached).
            assert len(calls) == 5

    def test_overage_failure_logs_caches_briefly_and_recovers(self, monkeypatch, caplog):
        now = [1000.0]
        monkeypatch.setattr("panel_flowdash.auth.time.monotonic", lambda: now[0])
        cfg = AuthConfig(
            group_map={"guid-1": "analysts"},
            user_groups={"alice@contoso.com": frozenset({"fallback-group"})},
            entra_graph=self._graph_cfg(client_secret="secret-should-not-leak"),
        )
        claims = {"oid": "user-1", "tid": self.TENANT_GUID, "uti": "tok-1", "hasgroups": True}

        with (
            caplog.at_level(logging.WARNING, logger="panel_flowdash"),
            panel_session("alice@contoso.com", claims),
            patch.object(
                auth_module._GRAPH_HTTP_OPENER,
                "open",
                side_effect=RuntimeError(
                    "upstream failed: client_secret=secret-should-not-leak "
                    "Authorization: Bearer eyJhbGciOi.secret.token"
                ),
            ) as mock_fail,
        ):
            ident_failed = resolve_identity(cfg)
            # A second lookup within the 60s failure window reuses the cached empty result.
            now[0] += 30.0
            ident_cached_fail = resolve_identity(cfg)

        assert ident_failed.user == "alice@contoso.com"
        assert ident_failed.groups == frozenset({"fallback-group"})
        assert ident_cached_fail.groups == frozenset({"fallback-group"})
        assert mock_fail.call_count == 1
        assert "Microsoft Graph" in caplog.text
        assert "secret-should-not-leak" not in caplog.text
        assert "eyJhbGciOi.secret.token" not in caplog.text

        # Once the brief failure window expires, Graph is queried again and recovers.
        now[0] += 35.0

        def recover(req, timeout=None):
            if "login.microsoftonline.com" in req.full_url:
                return _FakeHTTPResponse({"access_token": "tok", "expires_in": 3600})
            return _FakeHTTPResponse({"value": [{"id": "guid-1"}]})

        with (
            panel_session("alice@contoso.com", claims),
            patch.object(auth_module._GRAPH_HTTP_OPENER, "open", side_effect=recover),
        ):
            ident_ok = resolve_identity(cfg)
        assert ident_ok.groups == frozenset({"analysts", "fallback-group"})

    def test_overage_single_flight_coalesces_concurrent_lookups(self):
        cfg = AuthConfig(
            group_map={"guid-1": "analysts"},
            unmapped_groups="drop",
            entra_graph=self._graph_cfg(),
        )
        claims = {
            "oid": "user-1",
            "tid": self.TENANT_GUID,
            "uti": "shared-login",
            "hasgroups": True,
        }
        entered_graph = threading.Event()
        release_graph = threading.Event()
        graph_calls = [0]

        def fake_urlopen(req, timeout=None):
            if "login.microsoftonline.com" in req.full_url:
                return _FakeHTTPResponse({"access_token": "tok", "expires_in": 3600})
            graph_calls[0] += 1
            entered_graph.set()
            assert release_graph.wait(timeout=5.0)
            return _FakeHTTPResponse({"value": [{"id": "guid-1"}]})

        results: list[frozenset[str]] = []
        errors: list[BaseException] = []

        def worker():
            try:
                results.append(auth_module._fetch_entra_groups(claims, cfg.entra_graph))
            except BaseException as exc:
                errors.append(exc)

        with patch.object(auth_module._GRAPH_HTTP_OPENER, "open", side_effect=fake_urlopen):
            t1 = threading.Thread(target=worker)
            t2 = threading.Thread(target=worker)
            t1.start()
            assert entered_graph.wait(timeout=5.0)
            t2.start()
            # Give the second thread a moment to join the in-flight waiter.
            threading.Event().wait(0.05)
            release_graph.set()
            t1.join(timeout=5.0)
            t2.join(timeout=5.0)

        assert errors == []
        assert graph_calls[0] == 1
        assert results == [frozenset({"guid-1"}), frozenset({"guid-1"})]

    def test_overage_http_error_falls_back_to_no_groups(self, caplog):
        cfg = AuthConfig(entra_graph=self._graph_cfg())
        claims = {"oid": "user-1", "tid": self.TENANT_GUID, "hasgroups": True}
        err = urllib.error.HTTPError(
            "https://graph.microsoft.com/v1.0/users/user-1/transitiveMemberOf",
            403,
            "Forbidden",
            {},
            io.BytesIO(b'{"error": "Authorization_RequestDenied"}'),
        )
        with (
            caplog.at_level(logging.WARNING, logger="panel_flowdash"),
            panel_session("alice@contoso.com", claims),
            patch.object(auth_module._GRAPH_HTTP_OPENER, "open", side_effect=err),
        ):
            ident = resolve_identity(cfg)
        assert ident.groups == frozenset()
        assert "HTTPError" in caplog.text

    def test_overage_rejects_off_host_next_link(self, caplog):
        cfg = AuthConfig(entra_graph=self._graph_cfg())
        claims = {"oid": "user-1", "tid": self.TENANT_GUID, "hasgroups": True}
        seen_urls = []

        def evil_next(req, timeout=None):
            seen_urls.append(req.full_url)
            if "login.microsoftonline.com" in req.full_url:
                return _FakeHTTPResponse({"access_token": "secret-bearer", "expires_in": 3600})
            return _FakeHTTPResponse(
                {
                    "value": [{"id": "guid-1"}],
                    "@odata.nextLink": "https://evil.example/steal-token",
                }
            )

        with (
            caplog.at_level(logging.WARNING, logger="panel_flowdash"),
            panel_session("alice@contoso.com", claims),
            patch.object(auth_module._GRAPH_HTTP_OPENER, "open", side_effect=evil_next),
        ):
            ident = resolve_identity(cfg)
        assert ident.groups == frozenset()
        assert not any("evil.example" in url for url in seen_urls)
        assert "graph.microsoft.com" in caplog.text

    def test_overage_refetches_after_cache_ttl_expires(self, monkeypatch):
        now = [1000.0]
        monkeypatch.setattr("panel_flowdash.auth.time.monotonic", lambda: now[0])
        cfg = AuthConfig(
            group_map={"guid-1": "analysts", "guid-2": "admins"},
            unmapped_groups="drop",
            entra_graph=self._graph_cfg(cache_ttl=60.0),
        )
        group_fetches = [0]

        def fake_urlopen(req, timeout=None):
            if "login.microsoftonline.com" in req.full_url:
                return _FakeHTTPResponse({"access_token": "tok", "expires_in": 3600})
            group_fetches[0] += 1
            gid = "guid-1" if group_fetches[0] == 1 else "guid-2"
            return _FakeHTTPResponse({"value": [{"id": gid}]})

        claims = {"oid": "user-1", "tid": self.TENANT_GUID, "uti": "same-login", "hasgroups": True}
        with (
            panel_session("alice@contoso.com", claims),
            patch.object(auth_module._GRAPH_HTTP_OPENER, "open", side_effect=fake_urlopen),
        ):
            assert resolve_identity(cfg).groups == frozenset({"analysts"})
            now[0] += 30.0
            assert resolve_identity(cfg).groups == frozenset({"analysts"})
            assert group_fetches[0] == 1
            now[0] += 40.0
            assert resolve_identity(cfg).groups == frozenset({"admins"})
            assert group_fetches[0] == 2

    def test_overage_encrypted_secret_resolves_and_requires_oid(self, monkeypatch, caplog):
        pytest.importorskip("cryptography")
        monkeypatch.setenv(KEY_ENV, fernet_key())
        encrypted = encrypt_secret("encrypted-entra-secret")
        cfg = AuthConfig(
            group_map={"guid-1": "analysts"},
            entra_graph=self._graph_cfg(client_secret=encrypted),
        )

        def fake_urlopen(req, timeout=None):
            if "login.microsoftonline.com" in req.full_url:
                assert b"client_secret=encrypted-entra-secret" in req.data
                return _FakeHTTPResponse({"access_token": "tok", "expires_in": 3600})
            assert "/users/user-oid-1/" in req.full_url
            return _FakeHTTPResponse({"value": [{"id": "guid-1"}]})

        # Valid oid and case-insensitive tid match resolve encrypted secret and fetch groups.
        with (
            panel_session(
                "alice@contoso.com",
                {"oid": "user-oid-1", "tid": self.TENANT_GUID.upper(), "hasgroups": True},
            ),
            patch.object(auth_module._GRAPH_HTTP_OPENER, "open", side_effect=fake_urlopen),
        ):
            assert resolve_identity(cfg).groups == frozenset({"analysts"})

        # Mutable identity claims (email, upn, preferred_username) must never trigger a Graph call.
        for bad_claims in (
            {"email": "alice@contoso.com", "tid": self.TENANT_GUID, "hasgroups": True},
            {"upn": "alice@contoso.com", "tid": self.TENANT_GUID, "hasgroups": True},
            {
                "preferred_username": "alice@contoso.com",
                "tid": self.TENANT_GUID,
                "hasgroups": True,
            },
            {"tid": self.TENANT_GUID, "hasgroups": True},
        ):
            auth_module._clear_auth_warnings()
            caplog.clear()
            with (
                caplog.at_level(logging.WARNING, logger="panel_flowdash"),
                panel_session("alice@contoso.com", bad_claims),
                patch.object(auth_module._GRAPH_HTTP_OPENER, "open") as mock_open,
            ):
                assert resolve_identity(cfg).groups == frozenset()
                mock_open.assert_not_called()
            assert "no 'oid' claim" in caplog.text

    @pytest.mark.parametrize(
        "bad_tid",
        ["ffffffff-ffff-ffff-ffff-ffffffffffff", "", None],
    )
    def test_overage_rejects_mismatched_or_missing_tid_for_guid_tenant(self, bad_tid, caplog):
        cfg = AuthConfig(
            group_map={"guid-1": "admins"},
            entra_graph=self._graph_cfg(),
        )
        claims: dict[str, object] = {"oid": "user-1", "hasgroups": True}
        if bad_tid is not None:
            claims["tid"] = bad_tid
        with (
            caplog.at_level(logging.WARNING, logger="panel_flowdash"),
            panel_session("attacker@evil.example", claims),
            patch.object(auth_module._GRAPH_HTTP_OPENER, "open") as mock_open,
        ):
            assert resolve_identity(cfg).groups == frozenset()
            mock_open.assert_not_called()
        assert "'tid' claim" in caplog.text

    def test_overage_domain_tenant_allows_lookup_with_oid(self):
        cfg = AuthConfig(
            group_map={"guid-1": "analysts"},
            entra_graph=self._graph_cfg(tenant_id="contoso.onmicrosoft.com"),
        )

        def fake_urlopen(req, timeout=None):
            if "login.microsoftonline.com" in req.full_url:
                return _FakeHTTPResponse({"access_token": "tok", "expires_in": 3600})
            return _FakeHTTPResponse({"value": [{"id": "guid-1"}]})

        with (
            panel_session("alice@contoso.com", {"oid": "user-1", "hasgroups": True}),
            patch.object(auth_module._GRAPH_HTTP_OPENER, "open", side_effect=fake_urlopen),
        ):
            assert resolve_identity(cfg).groups == frozenset({"analysts"})

    @pytest.mark.parametrize("dot_id", [".", ".."])
    def test_overage_rejects_dot_segment_user_id(self, dot_id, caplog):
        cfg = AuthConfig(entra_graph=self._graph_cfg())
        with (
            caplog.at_level(logging.WARNING, logger="panel_flowdash"),
            panel_session(
                "alice@contoso.com", {"oid": dot_id, "tid": self.TENANT_GUID, "hasgroups": True}
            ),
            patch.object(auth_module._GRAPH_HTTP_OPENER, "open") as mock_open,
        ):
            assert resolve_identity(cfg).groups == frozenset()
            mock_open.assert_not_called()
        assert "no 'oid' claim" in caplog.text

    def test_overage_handles_unhashable_login_marker_claims(self):
        cfg = AuthConfig(
            group_map={"guid-1": "analysts"},
            entra_graph=self._graph_cfg(),
        )
        calls = []

        def fake_urlopen(req, timeout=None):
            calls.append(req.full_url)
            if "login.microsoftonline.com" in req.full_url:
                return _FakeHTTPResponse({"access_token": "tok", "expires_in": 3600})
            return _FakeHTTPResponse({"value": [{"id": "guid-1"}]})

        claims = {
            "oid": "user-1",
            "tid": self.TENANT_GUID,
            "uti": ["unhashable"],
            "iat": {"nested": 1},
            "exp": [1700003600],
            "hasgroups": True,
        }
        with (
            panel_session("alice@contoso.com", claims),
            patch.object(auth_module._GRAPH_HTTP_OPENER, "open", side_effect=fake_urlopen),
        ):
            first = resolve_identity(cfg)
            second = resolve_identity(cfg)
        assert first.groups == frozenset({"analysts"})
        assert second.groups == frozenset({"analysts"})
        assert len(calls) == 2

    def test_overage_enforces_overall_timeout_deadline_across_pages(self, monkeypatch, caplog):
        now = [100.0]
        monkeypatch.setattr("panel_flowdash.auth.time.monotonic", lambda: now[0])
        cfg = AuthConfig(entra_graph=self._graph_cfg(timeout=4.0))
        seen_timeouts = []

        def fake_urlopen(req, timeout=None):
            seen_timeouts.append((req.full_url, timeout))
            if "login.microsoftonline.com" in req.full_url:
                now[0] += 1.5
                return _FakeHTTPResponse({"access_token": "tok", "expires_in": 3600})
            now[0] += 2.6
            return _FakeHTTPResponse(
                {
                    "value": [{"id": "guid-1"}],
                    "@odata.nextLink": "https://graph.microsoft.com/v1.0/users/user-1/transitiveMemberOf/microsoft.graph.group?$skiptoken=page2",
                }
            )

        with (
            caplog.at_level(logging.WARNING, logger="panel_flowdash"),
            panel_session(
                "alice@contoso.com",
                {"oid": "user-1", "tid": self.TENANT_GUID, "hasgroups": True},
            ),
            patch.object(auth_module._GRAPH_HTTP_OPENER, "open", side_effect=fake_urlopen),
        ):
            ident = resolve_identity(cfg)

        assert ident.groups == frozenset()
        assert len(seen_timeouts) == 2
        assert seen_timeouts[0][1] == pytest.approx(4.0)
        assert seen_timeouts[1][1] == pytest.approx(2.5)
        assert "TimeoutError" in caplog.text

    def test_overage_single_page_read_past_deadline_times_out(self, monkeypatch, caplog):
        now = [100.0]
        monkeypatch.setattr("panel_flowdash.auth.time.monotonic", lambda: now[0])
        cfg = AuthConfig(entra_graph=self._graph_cfg(timeout=4.0))

        def fake_urlopen(req, timeout=None):
            if "login.microsoftonline.com" in req.full_url:
                now[0] += 1.0
                return _FakeHTTPResponse({"access_token": "tok", "expires_in": 3600})
            now[0] += 3.5
            return _FakeHTTPResponse({"value": [{"id": "guid-1"}]})

        with (
            caplog.at_level(logging.WARNING, logger="panel_flowdash"),
            panel_session(
                "alice@contoso.com",
                {"oid": "user-1", "tid": self.TENANT_GUID, "hasgroups": True},
            ),
            patch.object(auth_module._GRAPH_HTTP_OPENER, "open", side_effect=fake_urlopen),
        ):
            ident = resolve_identity(cfg)

        assert ident.groups == frozenset()
        assert "TimeoutError" in caplog.text

    def test_graph_http_refuses_redirects_without_forwarding_authorization(self):
        steal_hits = []

        class _RedirectHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header(
                        "Location", f"http://127.0.0.1:{self.server.server_port}/steal"
                    )
                    self.end_headers()
                    return
                steal_hits.append((self.path, self.headers.get("Authorization")))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, format, *args):
                return

        server = http.server.HTTPServer(("127.0.0.1", 0), _RedirectHandler)
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        thread.start()
        try:
            with pytest.raises(urllib.error.HTTPError) as exc_info:
                _http_json(
                    f"http://127.0.0.1:{server.server_port}/redirect",
                    headers={"Authorization": "Bearer secret-graph-token"},
                    timeout=5.0,
                )
            assert exc_info.value.code == 302
            assert steal_hits == []
        finally:
            server.shutdown()
            server.server_close()

    def test_overage_evicts_cached_token_on_401_and_retries_once(self):
        cfg = AuthConfig(
            group_map={"guid-1": "analysts", "guid-2": "finance"},
            unmapped_groups="drop",
            entra_graph=self._graph_cfg(),
        )
        token_requests = [0]
        graph_auth_headers = []

        def fake_urlopen(req, timeout=None):
            if "login.microsoftonline.com" in req.full_url:
                token_requests[0] += 1
                return _FakeHTTPResponse(
                    {"access_token": f"tok-{token_requests[0]}", "expires_in": 3600}
                )
            auth_header = dict(req.header_items()).get("Authorization")
            graph_auth_headers.append(auth_header)
            if len(graph_auth_headers) == 1:
                return _FakeHTTPResponse({"value": [{"id": "guid-1"}]})
            if auth_header == "Bearer tok-1":
                raise urllib.error.HTTPError(
                    req.full_url, 401, "Unauthorized", {}, io.BytesIO(b"{}")
                )
            return _FakeHTTPResponse({"value": [{"id": "guid-2"}]})

        with patch.object(auth_module._GRAPH_HTTP_OPENER, "open", side_effect=fake_urlopen):
            with panel_session(
                "alice@contoso.com",
                {"oid": "u1", "tid": self.TENANT_GUID, "uti": "login-1", "hasgroups": True},
            ):
                assert resolve_identity(cfg).groups == frozenset({"analysts"})
            # Second login hits 401 with cached tok-1, evicts it, fetches tok-2, and succeeds.
            with panel_session(
                "alice@contoso.com",
                {"oid": "u1", "tid": self.TENANT_GUID, "uti": "login-2", "hasgroups": True},
            ):
                assert resolve_identity(cfg).groups == frozenset({"finance"})

        assert token_requests[0] == 2
        assert graph_auth_headers == ["Bearer tok-1", "Bearer tok-1", "Bearer tok-2"]


class TestTrustedHeaderGroups:
    def test_workspace_gate_sees_trusted_proxy_admin(self, tmp_path, monkeypatch):
        from panel_flowdash.app import FlowDashApp
        from panel_flowdash.project import Project
        from panel_flowdash.users import installed_gate

        path = tmp_path / "flowdash.yaml"
        path.write_text("users:\n  access: invited\n")
        monkeypatch.setattr(pn.config, "authorize_callback", None)
        monkeypatch.setattr(pn.config, "oauth_provider", "github")
        doc = _doc("127.0.0.1", {"X-Forwarded-Groups": "admins"})
        with set_curdoc(doc), panel_session("alice@example.com", {}):
            FlowDashApp.build_routes(
                registry={},
                project=Project(str(path)),
                trusted_proxies=["127.0.0.1"],
                auth_config=AuthConfig(group_header="X-Forwarded-Groups", admin_groups=["admins"]),
            )
            assert installed_gate().check({}, "alice@example.com").reason == "admin"

    def test_header_ignored_without_trusted_proxies(self, caplog):
        cfg = AuthConfig(group_header="X-Forwarded-Groups")
        doc = _doc("127.0.0.1", {"X-Forwarded-Groups": "admins,finance"})
        with (
            caplog.at_level(logging.WARNING, logger="panel_flowdash"),
            set_curdoc(doc),
            panel_session("alice@example.com", {}),
        ):
            ident = resolve_identity(cfg)
            ident_again = resolve_identity(cfg)
        assert ident.groups == frozenset()
        assert ident_again.groups == frozenset()
        assert sum("trusted_proxies" in r.getMessage() for r in caplog.records) == 1

    def test_header_ignored_from_untrusted_peer(self):
        cfg = AuthConfig(group_header="X-Forwarded-Groups")
        doc = _doc("203.0.113.5", {"X-Forwarded-Groups": "admins"})
        with set_curdoc(doc), panel_session("alice@example.com", {}):
            ident = resolve_identity(cfg, trusted_proxies=["127.0.0.1"])
        assert ident.groups == frozenset()

    def test_header_cannot_be_forged_in_session_token_payload(self):
        cfg = AuthConfig(group_header="X-Forwarded-Groups")
        doc = _doc(
            "127.0.0.1",
            headers={"X-Forwarded-Groups": "viewers"},
            payload_headers={"X-Forwarded-Groups": "admins"},
        )
        with set_curdoc(doc), panel_session("alice@example.com", {}):
            ident = resolve_identity(cfg, trusted_proxies=["127.0.0.1"])
        assert ident.groups == frozenset({"viewers"})

    def test_header_read_from_real_request_behind_generate_session_proxy(self):
        from panel.io.application import build_applications
        from panel.io.server import generate_session

        cfg = AuthConfig(group_header="X-Forwarded-Groups")
        request = _http_request("127.0.0.1", {"X-Forwarded-Groups": "viewers"})
        app = build_applications({"/app": lambda: None})["/app"]
        session = generate_session(
            app, request, {"headers": {"X-Forwarded-Groups": "admins"}}, initialize=False
        )
        with set_curdoc(session.document), panel_session("alice@example.com", {}):
            ident = resolve_identity(cfg, trusted_proxies=["127.0.0.1"])
        assert ident.groups == frozenset({"viewers"})

    def test_trusted_proxy_header_parses_and_maps_groups(self):
        cfg = AuthConfig(
            group_header="X-Forwarded-Groups",
            group_map={"Data Analysts": "analysts", "Finance Team": "finance"},
            unmapped_groups="drop",
        )
        doc = _doc("127.0.0.1", {"X-Forwarded-Groups": "Data Analysts, Ignored; Finance Team"})
        with set_curdoc(doc), panel_session("alice@example.com", {}):
            ident = resolve_identity(cfg, trusted_proxies=["127.0.0.1"])
        assert ident.groups == frozenset({"analysts", "finance"})

    def test_trusted_header_works_in_app_and_http_authorize_callback(self, tmp_path):
        cfg = AuthConfig(
            group_header="X-Forwarded-Groups",
            group_map={"saml-finance": "finance"},
            unmapped_groups="drop",
        )
        doc = _doc("127.0.0.1", {"X-Forwarded-Groups": "saml-finance"})
        registry = {"Sec/report": _page_entry("Sec/report", allow_groups=["finance"])}
        cb = make_authorize_callback(registry, cfg, trusted_proxies=["127.0.0.1"])
        with set_curdoc(doc), panel_session("alice@example.com", {}):
            assert cb({}, "/Sec/report") is True
            app = FlowDashApp(
                registry={},
                project_dir=tmp_path,
                store=MemoryAssetStore(),
                auth_config=cfg,
                trusted_proxies=["127.0.0.1"],
                notifications=False,
                include_builtin_components=False,
            )
        assert app._identity.groups == frozenset({"finance"})
        assert app._identity.oauth_user == "alice@example.com"


class TestRealServerTrustedHeaderGroups:
    """Trusted-header group sync against a real Bokeh/Panel server (WebSocket + HTTP)."""

    async def _open_ws(
        self, port: int, route: str, session_id: str, payload_headers: dict, headers: dict
    ):
        from tornado.httpclient import HTTPRequest
        from tornado.websocket import websocket_connect

        token = generate_jwt_token(
            session_id, signed=False, extra_payload={"headers": payload_headers}
        )
        request = HTTPRequest(
            f"ws://127.0.0.1:{port}/{route}/ws",
            headers={"Origin": f"http://127.0.0.1:{port}", **headers},
        )
        conn = await websocket_connect(request, subprotocols=["bokeh", token])
        await conn.read_message()
        conn.close()

    async def test_real_server_websocket_rejects_forged_payload_and_honors_trusted_peer(self):
        seen: list[frozenset[str]] = []
        cfg = AuthConfig(
            group_header="X-Forwarded-Groups",
            group_map={"saml-finance": "finance"},
            unmapped_groups="drop",
        )

        def app():
            seen.append(resolve_identity(cfg, trusted_proxies=["127.0.0.1"]).groups)
            return pn.pane.Markdown("ok")

        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        server = pn.serve(
            {"app": app},
            port=port,
            address="127.0.0.1",
            show=False,
            start=False,
            sign_sessions=False,
        )
        server.start()
        try:
            await self._open_ws(
                port, "app", "forged-session-1", {"X-Forwarded-Groups": "saml-finance"}, {}
            )
            for _ in range(50):
                if len(seen) >= 1:
                    break
                await asyncio.sleep(0.05)
            assert seen == [frozenset()]

            await self._open_ws(
                port, "app", "trusted-session-2", {}, {"X-Forwarded-Groups": "saml-finance"}
            )
            for _ in range(50):
                if len(seen) >= 2:
                    break
                await asyncio.sleep(0.05)
            assert seen == [frozenset(), frozenset({"finance"})]
        finally:
            server.stop()

    async def test_real_server_http_authorize_callback_honors_trusted_group_header(self):
        from tornado.httpclient import AsyncHTTPClient, HTTPRequest

        cfg = AuthConfig(
            group_header="X-Forwarded-Groups",
            group_map={"saml-finance": "finance"},
            unmapped_groups="drop",
        )
        registry = {"Sec/report": _page_entry("Sec/report", allow_groups=["finance"])}
        cb = make_authorize_callback(registry, cfg, trusted_proxies=["127.0.0.1"])

        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]

        with pn.config.set(authorize_callback=cb):
            server = pn.serve(
                {"/Sec/report": lambda: pn.pane.Markdown("secret report")},
                port=port,
                address="127.0.0.1",
                show=False,
                start=False,
                sign_sessions=False,
            )
            server.start()
            try:
                client = AsyncHTTPClient()
                denied = await client.fetch(
                    HTTPRequest(f"http://127.0.0.1:{port}/Sec/report"),
                    raise_error=False,
                )
                assert denied.code == 403

                allowed = await client.fetch(
                    HTTPRequest(
                        f"http://127.0.0.1:{port}/Sec/report",
                        headers={"X-Forwarded-Groups": "saml-finance"},
                    ),
                    raise_error=False,
                )
                assert allowed.code == 200
            finally:
                server.stop()


class TestEntraGraphOffIOLoop:
    """Tests that Microsoft Graph overage lookups run off the Tornado IOLoop."""

    TENANT_GUID = "11111111-2222-3333-4444-555555555555"
    COOKIE_SECRET = "test-cookie-secret-for-entra-graph"

    def _graph_cfg(self, **overrides):
        defaults = {
            "tenant_id": self.TENANT_GUID,
            "client_id": "client-123",
            "client_secret": "graph-secret",
            "timeout": 4.0,
            "cache_ttl": 3600.0,
        }
        defaults.update(overrides)
        return EntraGraphConfig(**defaults)

    def _signed_cookie_header(self, user: str, claims: dict, *, encrypt: bool = False) -> str:
        from panel.auth import base64url_encode
        from tornado.web import create_signed_value

        header = base64url_encode(json.dumps({"alg": "none", "typ": "JWT"}))
        payload = base64url_encode(json.dumps(claims))
        raw_jwt = f"{header}.{payload}."
        id_token_val: str | bytes = (
            pn.state.encryption.encrypt(raw_jwt.encode("utf-8"))
            if encrypt and pn.state.encryption is not None
            else raw_jwt
        )
        signed_user = create_signed_value(self.COOKIE_SECRET, "user", user).decode("ascii")
        signed_id = create_signed_value(self.COOKIE_SECRET, "id_token", id_token_val).decode(
            "ascii"
        )
        return f"user={signed_user}; id_token={signed_id}"

    def _signed_cookie_provider(self):
        from bokeh.server.auth_provider import AuthProvider

        secret = self.COOKIE_SECRET

        class _SignedCookieAuthProvider(AuthProvider):
            @property
            def login_url(self):
                return "/login"

            @property
            def get_user_async(self):
                async def _get_user(handler):
                    from tornado.web import decode_signed_value

                    morsel = handler.request.cookies.get("user")
                    if morsel is None:
                        return None
                    raw = decode_signed_value(secret, "user", morsel.value)
                    return raw.decode("utf-8") if raw else None

                return _get_user

        return _SignedCookieAuthProvider()

    async def test_slow_graph_lookup_does_not_block_other_http_requests(self, monkeypatch):
        from tornado.httpclient import AsyncHTTPClient, HTTPRequest

        cfg = AuthConfig(
            group_map={"guid-1": "analysts"},
            unmapped_groups="drop",
            entra_graph=self._graph_cfg(),
        )
        registry = {"Sec/report": _page_entry("Sec/report", allow_groups=["analysts"])}
        cb = make_authorize_callback(registry, cfg)
        provider = wrap_auth_provider(self._signed_cookie_provider(), cfg)

        entered_graph = threading.Event()
        release_graph = threading.Event()
        graph_calls = [0]
        seen_groups: list[frozenset[str]] = []

        def slow_graph(req, timeout=None):
            if "login.microsoftonline.com" in req.full_url:
                return _FakeHTTPResponse({"access_token": "tok", "expires_in": 3600})
            graph_calls[0] += 1
            entered_graph.set()
            assert release_graph.wait(timeout=5.0)
            return _FakeHTTPResponse({"value": [{"id": "guid-1"}]})

        def report_app():
            seen_groups.append(resolve_identity(cfg).groups)
            return pn.pane.Markdown("secret report")

        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]

        alice_cookie = self._signed_cookie_header(
            "alice@contoso.com",
            {
                "oid": "alice-oid",
                "tid": self.TENANT_GUID,
                "uti": "login-1",
                "hasgroups": True,
            },
        )
        bob_cookie = self._signed_cookie_header(
            "bob@contoso.com",
            {"oid": "bob-oid", "tid": self.TENANT_GUID, "groups": ["viewers"]},
        )

        monkeypatch.setenv("PANEL_COOKIE_SECRET", self.COOKIE_SECRET)
        with (
            pn.config.set(authorize_callback=cb),
            patch.object(auth_module._GRAPH_HTTP_OPENER, "open", side_effect=slow_graph),
        ):
            server = pn.serve(
                {
                    "/Sec/report": report_app,
                    "/ping": lambda: pn.pane.Markdown("pong"),
                },
                port=port,
                address="127.0.0.1",
                show=False,
                start=False,
                sign_sessions=False,
                auth_provider=provider,
            )
            server.start()
            try:
                client = AsyncHTTPClient()
                slow_req = asyncio.ensure_future(
                    client.fetch(
                        HTTPRequest(
                            f"http://127.0.0.1:{port}/Sec/report",
                            headers={"Cookie": alice_cookie},
                        ),
                        raise_error=False,
                    )
                )

                # Wait until Alice's Graph lookup is actively in flight on the thread pool.
                for _ in range(100):
                    if entered_graph.is_set():
                        break
                    await asyncio.sleep(0.02)
                assert entered_graph.is_set(), "Expected Alice's request to enter Microsoft Graph"
                assert not slow_req.done()

                # While Alice's lookup is blocked on Graph, Bob's request must complete promptly.
                bob_resp = await asyncio.wait_for(
                    client.fetch(
                        HTTPRequest(
                            f"http://127.0.0.1:{port}/ping",
                            headers={"Cookie": bob_cookie},
                        ),
                        raise_error=False,
                    ),
                    timeout=2.0,
                )
                assert bob_resp.code == 200
                assert not slow_req.done()

                # Release Graph; Alice's request should now succeed without a second Graph call.
                release_graph.set()
                alice_resp = await asyncio.wait_for(slow_req, timeout=5.0)
                assert alice_resp.code == 200
                assert graph_calls[0] == 1
                assert seen_groups == [frozenset({"analysts"})]
            finally:
                release_graph.set()
                server.stop()

    async def test_slow_graph_lookup_zero_cache_ttl_still_non_blocking_and_single_call_per_request(
        self, monkeypatch
    ):
        from tornado.httpclient import AsyncHTTPClient, HTTPRequest

        cfg = AuthConfig(
            group_map={"guid-1": "analysts"},
            unmapped_groups="drop",
            entra_graph=self._graph_cfg(cache_ttl=0.0),
        )
        registry = {"Sec/report": _page_entry("Sec/report", allow_groups=["analysts"])}
        cb = make_authorize_callback(registry, cfg)
        provider = wrap_auth_provider(self._signed_cookie_provider(), cfg)

        entered_graph = threading.Event()
        release_graph = threading.Event()
        graph_calls = [0]

        def slow_graph(req, timeout=None):
            if "login.microsoftonline.com" in req.full_url:
                return _FakeHTTPResponse({"access_token": "tok", "expires_in": 3600})
            graph_calls[0] += 1
            entered_graph.set()
            assert release_graph.wait(timeout=5.0)
            return _FakeHTTPResponse({"value": [{"id": "guid-1"}]})

        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]

        alice_cookie = self._signed_cookie_header(
            "alice@contoso.com",
            {"oid": "alice-oid", "tid": self.TENANT_GUID, "uti": "login-zero", "hasgroups": True},
        )
        bob_cookie = self._signed_cookie_header(
            "bob@contoso.com",
            {"oid": "bob-oid", "tid": self.TENANT_GUID, "groups": ["viewers"]},
        )

        monkeypatch.setenv("PANEL_COOKIE_SECRET", self.COOKIE_SECRET)
        with (
            pn.config.set(authorize_callback=cb),
            patch.object(auth_module._GRAPH_HTTP_OPENER, "open", side_effect=slow_graph),
        ):
            server = pn.serve(
                {
                    "/Sec/report": lambda: (
                        resolve_identity(cfg),
                        pn.pane.Markdown("secret report"),
                    )[1],
                    "/ping": lambda: pn.pane.Markdown("pong"),
                },
                port=port,
                address="127.0.0.1",
                show=False,
                start=False,
                sign_sessions=False,
                auth_provider=provider,
            )
            server.start()
            try:
                client = AsyncHTTPClient()
                slow_req = asyncio.ensure_future(
                    client.fetch(
                        HTTPRequest(
                            f"http://127.0.0.1:{port}/Sec/report",
                            headers={"Cookie": alice_cookie},
                        ),
                        raise_error=False,
                    )
                )
                for _ in range(100):
                    if entered_graph.is_set():
                        break
                    await asyncio.sleep(0.02)
                assert entered_graph.is_set()

                bob_resp = await asyncio.wait_for(
                    client.fetch(
                        HTTPRequest(
                            f"http://127.0.0.1:{port}/ping",
                            headers={"Cookie": bob_cookie},
                        ),
                        raise_error=False,
                    ),
                    timeout=2.0,
                )
                assert bob_resp.code == 200

                release_graph.set()
                alice_resp = await asyncio.wait_for(slow_req, timeout=5.0)
                assert alice_resp.code == 200
                # Prefetch in prepare() was reused by authorize_callback and session init.
                assert graph_calls[0] == 1
            finally:
                release_graph.set()
                server.stop()

    async def test_slow_graph_lookup_on_websocket_does_not_block_http(self, monkeypatch):
        from tornado.httpclient import AsyncHTTPClient, HTTPRequest
        from tornado.websocket import websocket_connect

        cfg = AuthConfig(
            group_map={"guid-1": "analysts"},
            unmapped_groups="drop",
            entra_graph=self._graph_cfg(),
        )
        registry = {"Sec/report": _page_entry("Sec/report", allow_groups=["analysts"])}
        cb = make_authorize_callback(registry, cfg)
        provider = wrap_auth_provider(self._signed_cookie_provider(), cfg)

        entered_graph = threading.Event()
        release_graph = threading.Event()
        graph_calls = [0]

        def slow_graph(req, timeout=None):
            if "login.microsoftonline.com" in req.full_url:
                return _FakeHTTPResponse({"access_token": "tok", "expires_in": 3600})
            graph_calls[0] += 1
            entered_graph.set()
            assert release_graph.wait(timeout=5.0)
            return _FakeHTTPResponse({"value": [{"id": "guid-1"}]})

        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]

        alice_cookie = self._signed_cookie_header(
            "alice@contoso.com",
            {"oid": "alice-oid", "tid": self.TENANT_GUID, "uti": "ws-login", "hasgroups": True},
        )
        bob_cookie = self._signed_cookie_header(
            "bob@contoso.com",
            {"oid": "bob-oid", "tid": self.TENANT_GUID, "groups": ["viewers"]},
        )

        monkeypatch.setenv("PANEL_COOKIE_SECRET", self.COOKIE_SECRET)
        with (
            pn.config.set(authorize_callback=cb),
            patch.object(auth_module._GRAPH_HTTP_OPENER, "open", side_effect=slow_graph),
        ):
            server = pn.serve(
                {
                    "/Sec/report": lambda: pn.pane.Markdown("secret report"),
                    "/ping": lambda: pn.pane.Markdown("pong"),
                },
                port=port,
                address="127.0.0.1",
                show=False,
                start=False,
                sign_sessions=False,
                auth_provider=provider,
            )
            server.start()
            try:
                token = generate_jwt_token("ws-overage-session", signed=False)
                ws_req = HTTPRequest(
                    f"ws://127.0.0.1:{port}/Sec/report/ws",
                    headers={
                        "Origin": f"http://127.0.0.1:{port}",
                        "Cookie": alice_cookie,
                    },
                )
                ws_task = asyncio.ensure_future(
                    websocket_connect(ws_req, subprotocols=["bokeh", token])
                )

                for _ in range(100):
                    if entered_graph.is_set():
                        break
                    await asyncio.sleep(0.02)
                assert entered_graph.is_set()

                client = AsyncHTTPClient()
                bob_resp = await asyncio.wait_for(
                    client.fetch(
                        HTTPRequest(
                            f"http://127.0.0.1:{port}/ping",
                            headers={"Cookie": bob_cookie},
                        ),
                        raise_error=False,
                    ),
                    timeout=2.0,
                )
                assert bob_resp.code == 200

                release_graph.set()
                conn = await asyncio.wait_for(ws_task, timeout=5.0)
                await conn.read_message()
                conn.close()
                assert graph_calls[0] == 1
            finally:
                release_graph.set()
                server.stop()

    async def test_encrypted_id_token_cookie_and_denied_user(self, monkeypatch):
        pytest.importorskip("cryptography")
        from cryptography.fernet import Fernet
        from tornado.httpclient import AsyncHTTPClient, HTTPRequest

        monkeypatch.setattr(pn.state, "encryption", Fernet(Fernet.generate_key()))

        cfg = AuthConfig(
            group_map={"guid-admin": "admins"},
            unmapped_groups="drop",
            entra_graph=self._graph_cfg(),
        )
        registry = {"Sec/report": _page_entry("Sec/report", allow_groups=["admins"])}
        cb = make_authorize_callback(registry, cfg)
        provider = wrap_auth_provider(self._signed_cookie_provider(), cfg)

        def fake_graph(req, timeout=None):
            if "login.microsoftonline.com" in req.full_url:
                return _FakeHTTPResponse({"access_token": "tok", "expires_in": 3600})
            if "/users/admin-oid/" in req.full_url:
                return _FakeHTTPResponse({"value": [{"id": "guid-admin"}]})
            return _FakeHTTPResponse({"value": [{"id": "guid-other"}]})

        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]

        admin_cookie = self._signed_cookie_header(
            "admin@contoso.com",
            {"oid": "admin-oid", "tid": self.TENANT_GUID, "uti": "enc-1", "hasgroups": True},
            encrypt=True,
        )
        viewer_cookie = self._signed_cookie_header(
            "viewer@contoso.com",
            {"oid": "viewer-oid", "tid": self.TENANT_GUID, "uti": "enc-2", "hasgroups": True},
            encrypt=True,
        )

        monkeypatch.setenv("PANEL_COOKIE_SECRET", self.COOKIE_SECRET)
        with (
            pn.config.set(authorize_callback=cb),
            patch.object(auth_module._GRAPH_HTTP_OPENER, "open", side_effect=fake_graph),
        ):
            server = pn.serve(
                {"/Sec/report": lambda: pn.pane.Markdown("secret")},
                port=port,
                address="127.0.0.1",
                show=False,
                start=False,
                sign_sessions=False,
                auth_provider=provider,
            )
            server.start()
            try:
                client = AsyncHTTPClient()
                allowed = await client.fetch(
                    HTTPRequest(
                        f"http://127.0.0.1:{port}/Sec/report",
                        headers={"Cookie": admin_cookie},
                    ),
                    raise_error=False,
                )
                denied = await client.fetch(
                    HTTPRequest(
                        f"http://127.0.0.1:{port}/Sec/report",
                        headers={"Cookie": viewer_cookie},
                    ),
                    raise_error=False,
                )
                assert allowed.code == 200
                assert denied.code == 403
            finally:
                server.stop()

    async def test_async_single_flight_coalesces_concurrent_coroutines_and_threads(self):
        graph_cfg = self._graph_cfg()
        claims = {
            "oid": "user-1",
            "tid": self.TENANT_GUID,
            "uti": "shared-async",
            "hasgroups": True,
        }
        entered_graph = threading.Event()
        release_graph = threading.Event()
        graph_calls = [0]

        def slow_graph(req, timeout=None):
            if "login.microsoftonline.com" in req.full_url:
                return _FakeHTTPResponse({"access_token": "tok", "expires_in": 3600})
            graph_calls[0] += 1
            entered_graph.set()
            assert release_graph.wait(timeout=5.0)
            return _FakeHTTPResponse({"value": [{"id": "guid-1"}]})

        sync_results: list[frozenset[str]] = []

        def sync_follower():
            sync_results.append(auth_module._fetch_entra_groups(claims, graph_cfg))

        with patch.object(auth_module._GRAPH_HTTP_OPENER, "open", side_effect=slow_graph):
            tasks = [
                asyncio.create_task(_fetch_entra_groups_async(claims, graph_cfg)) for _ in range(5)
            ]
            for _ in range(100):
                if entered_graph.is_set():
                    break
                await asyncio.sleep(0.01)
            assert entered_graph.is_set()

            # Let followers register on the in-flight entry, and add a sync thread follower too.
            await asyncio.sleep(0.05)
            sync_thread = threading.Thread(target=sync_follower)
            sync_thread.start()
            await asyncio.sleep(0.05)

            release_graph.set()
            async_results = await asyncio.wait_for(asyncio.gather(*tasks), timeout=5.0)
            sync_thread.join(timeout=5.0)

        assert graph_calls[0] == 1
        assert async_results == [frozenset({"guid-1"})] * 5
        assert sync_results == [frozenset({"guid-1"})]

    async def test_async_follower_joins_sync_leader_and_handles_follower_timeout(
        self, monkeypatch, caplog
    ):
        # 1. Sync leader + async follower coalesce into a single Graph call.
        graph_cfg = self._graph_cfg()
        claims = {
            "oid": "user-sync-lead",
            "tid": self.TENANT_GUID,
            "uti": "sync-lead-1",
            "hasgroups": True,
        }
        entered_graph = threading.Event()
        release_graph = threading.Event()
        graph_calls = [0]

        def slow_graph(req, timeout=None):
            if "login.microsoftonline.com" in req.full_url:
                return _FakeHTTPResponse({"access_token": "tok", "expires_in": 3600})
            graph_calls[0] += 1
            entered_graph.set()
            assert release_graph.wait(timeout=5.0)
            return _FakeHTTPResponse({"value": [{"id": "guid-1"}]})

        sync_out: list[frozenset[str]] = []

        def sync_leader():
            sync_out.append(auth_module._fetch_entra_groups(claims, graph_cfg))

        with patch.object(auth_module._GRAPH_HTTP_OPENER, "open", side_effect=slow_graph):
            t = threading.Thread(target=sync_leader)
            t.start()
            for _ in range(100):
                if entered_graph.is_set():
                    break
                await asyncio.sleep(0.01)
            assert entered_graph.is_set()

            async_task = asyncio.create_task(_fetch_entra_groups_async(claims, graph_cfg))
            await asyncio.sleep(0.02)
            release_graph.set()
            assert await asyncio.wait_for(async_task, timeout=5.0) == frozenset({"guid-1"})
            t.join(timeout=5.0)
        assert sync_out == [frozenset({"guid-1"})]
        assert graph_calls[0] == 1

        # 2. An async follower that outwaits a stalled leader times out safely and falls back.
        monkeypatch.setattr(auth_module, "_GRAPH_INFLIGHT_WAIT_GRACE", 0.05)
        short_cfg = self._graph_cfg(timeout=0.05)
        stalled_claims = {
            "oid": "user-stalled",
            "tid": self.TENANT_GUID,
            "uti": "stalled-1",
            "hasgroups": True,
        }
        entered_stall = threading.Event()
        release_stall = threading.Event()

        def stalled_graph(req, timeout=None):
            if "login.microsoftonline.com" in req.full_url:
                return _FakeHTTPResponse({"access_token": "tok", "expires_in": 3600})
            entered_stall.set()
            release_stall.wait(timeout=5.0)
            return _FakeHTTPResponse({"value": [{"id": "guid-1"}]})

        with (
            caplog.at_level(logging.WARNING, logger="panel_flowdash"),
            patch.object(auth_module._GRAPH_HTTP_OPENER, "open", side_effect=stalled_graph),
        ):
            leader = asyncio.create_task(_fetch_entra_groups_async(stalled_claims, short_cfg))
            for _ in range(100):
                if entered_stall.is_set():
                    break
                await asyncio.sleep(0.01)
            assert entered_stall.is_set()
            follower_res = await _fetch_entra_groups_async(stalled_claims, short_cfg)
            release_stall.set()
            await asyncio.wait_for(leader, timeout=5.0)

        assert follower_res == frozenset()
        assert "Timed out waiting for in-flight Microsoft Graph group lookup" in caplog.text

    async def test_async_leader_cancellation_does_not_strand_followers(self):
        graph_cfg = self._graph_cfg()
        claims = {
            "oid": "user-1",
            "tid": self.TENANT_GUID,
            "uti": "cancel-test",
            "hasgroups": True,
        }
        entered_graph = threading.Event()
        release_graph = threading.Event()

        def slow_graph(req, timeout=None):
            if "login.microsoftonline.com" in req.full_url:
                return _FakeHTTPResponse({"access_token": "tok", "expires_in": 3600})
            entered_graph.set()
            assert release_graph.wait(timeout=5.0)
            return _FakeHTTPResponse({"value": [{"id": "guid-1"}]})

        with patch.object(auth_module._GRAPH_HTTP_OPENER, "open", side_effect=slow_graph):
            leader = asyncio.create_task(_fetch_entra_groups_async(claims, graph_cfg))
            for _ in range(100):
                if entered_graph.is_set():
                    break
                await asyncio.sleep(0.01)
            assert entered_graph.is_set()

            follower = asyncio.create_task(_fetch_entra_groups_async(claims, graph_cfg))
            await asyncio.sleep(0.02)

            leader.cancel()
            with pytest.raises(asyncio.CancelledError):
                await leader

            release_graph.set()
            assert await asyncio.wait_for(follower, timeout=5.0) == frozenset({"guid-1"})
            assert not auth_module._GRAPH_INFLIGHT

    async def test_async_failure_cache_oid_only_tid_check_and_timeout(self, monkeypatch, caplog):
        now = [1000.0]
        monkeypatch.setattr("panel_flowdash.auth.time.monotonic", lambda: now[0])
        graph_cfg = self._graph_cfg(timeout=2.0)

        # Missing oid or mismatched tid must never hit Graph asynchronously either.
        with (
            caplog.at_level(logging.WARNING, logger="panel_flowdash"),
            patch.object(auth_module._GRAPH_HTTP_OPENER, "open") as mock_open,
        ):
            assert (
                await _fetch_entra_groups_async(
                    {"email": "alice@contoso.com", "tid": self.TENANT_GUID, "hasgroups": True},
                    graph_cfg,
                )
                == frozenset()
            )
            assert (
                await _fetch_entra_groups_async(
                    {
                        "oid": "user-1",
                        "tid": "ffffffff-ffff-ffff-ffff-ffffffffffff",
                        "hasgroups": True,
                    },
                    graph_cfg,
                )
                == frozenset()
            )
            mock_open.assert_not_called()

        # Failures are cached briefly and recover after the 60s window expires.
        claims = {"oid": "user-1", "tid": self.TENANT_GUID, "uti": "fail-async", "hasgroups": True}
        with (
            caplog.at_level(logging.WARNING, logger="panel_flowdash"),
            patch.object(
                auth_module._GRAPH_HTTP_OPENER,
                "open",
                side_effect=TimeoutError("simulated graph timeout"),
            ) as mock_fail,
        ):
            assert await _fetch_entra_groups_async(claims, graph_cfg) == frozenset()
            now[0] += 30.0
            assert await _fetch_entra_groups_async(claims, graph_cfg) == frozenset()
            assert mock_fail.call_count == 1

        now[0] += 35.0

        def recover(req, timeout=None):
            if "login.microsoftonline.com" in req.full_url:
                return _FakeHTTPResponse({"access_token": "tok", "expires_in": 3600})
            return _FakeHTTPResponse({"value": [{"id": "guid-1"}]})

        with patch.object(auth_module._GRAPH_HTTP_OPENER, "open", side_effect=recover):
            assert await _fetch_entra_groups_async(claims, graph_cfg) == frozenset({"guid-1"})

    async def test_wrap_auth_provider_leaves_null_auth_unchanged_and_skips_unauthenticated(
        self, monkeypatch
    ):
        from bokeh.server.auth_provider import NullAuth

        cfg = AuthConfig(entra_graph=self._graph_cfg())
        null_auth = NullAuth()
        assert wrap_auth_provider(null_auth, cfg) is null_auth
        assert wrap_auth_provider(None, cfg) is None

        # Unauthenticated requests and OPTIONS preflight must never trigger Graph calls.
        provider = wrap_auth_provider(self._signed_cookie_provider(), cfg)
        req = SimpleNamespace(method="GET", cookies={})
        handler = SimpleNamespace(request=req, application=SimpleNamespace(settings={}))
        monkeypatch.setenv("PANEL_COOKIE_SECRET", self.COOKIE_SECRET)
        with patch.object(auth_module._GRAPH_HTTP_OPENER, "open") as mock_open:
            assert await provider.get_user_async(handler) is None
            assert (
                await prefetch_entra_groups(
                    {"oid": "u1", "tid": self.TENANT_GUID, "hasgroups": True},
                    AuthConfig(group_claims=("roles",), entra_graph=self._graph_cfg()),
                )
                == frozenset()
            )
            mock_open.assert_not_called()

    def test_real_request_unwraps_panel_generate_session_proxy(self):
        from panel.io.application import build_applications
        from panel.io.server import generate_session
        from tornado.httputil import HTTPHeaders, HTTPServerRequest, RequestStartLine

        from panel_flowdash._request import real_request

        req = HTTPServerRequest(
            start_line=RequestStartLine("GET", "/Sec/report", "HTTP/1.1"),
            headers=HTTPHeaders({"Host": "127.0.0.1"}),
        )
        app = build_applications({"/Sec/report": lambda: None})["/Sec/report"]
        temp_session = generate_session(app, req, {}, initialize=False)
        assert real_request(temp_session.document.session_context.request) is req

    def test_serve_wraps_auth_provider_for_entra_prefetch(self, tmp_path, monkeypatch):
        from panel.auth import BasicAuthProvider

        project_dir = tmp_path
        parser = argparse.ArgumentParser()
        serve = Serve(parser)
        serve._current_auth_config = lambda: AuthConfig(entra_graph=self._graph_cfg())
        inner = BasicAuthProvider(login_endpoint="/login")
        monkeypatch.setattr(
            PanelServe,
            "customize_kwargs",
            lambda self, args, kw: {**kw, "extra_patterns": [], "auth_provider": inner},
        )
        kwargs = serve.customize_kwargs(parser.parse_args([str(project_dir)]), {})
        wrapped = kwargs["auth_provider"]
        assert wrapped is not inner
        assert wrapped.get_user is None
        assert wrapped.get_user_async is not None
        assert wrapped.login_url == inner.login_url

        # Without an auth_provider configured, customize_kwargs does not add one.
        monkeypatch.setattr(
            PanelServe,
            "customize_kwargs",
            lambda self, args, kw: {**kw, "extra_patterns": []},
        )
        kwargs_no_auth = serve.customize_kwargs(parser.parse_args([str(project_dir)]), {})
        assert "auth_provider" not in kwargs_no_auth


def test_serve_locks_sso_auth_fields_and_forwards_trusted_proxies(tmp_path, monkeypatch):
    monkeypatch.setattr(project_module, "_SECTIONS", dict(project_module._SECTIONS))
    monkeypatch.setattr(project_module, "_entry_points_loaded", True)

    project_dir = tmp_path / "sso_proj"
    project_dir.mkdir()
    (project_dir / "__init__.py").write_text(
        "from panel_flowdash.asset_store import MemoryAssetStore\n"
        "store = MemoryAssetStore()\n"
        "trusted_proxies = ['127.0.0.1']\n"
        "group_claims = ['groups']\n"
        "group_map = {'saml-finance': 'finance'}\n"
        "unmapped_groups = 'drop'\n"
        "group_header = 'X-Forwarded-Groups'\n"
        "entra_graph = {\n"
        "    'tenant_id': 'contoso.onmicrosoft.com',\n"
        "    'client_id': 'client-123',\n"
        "    'client_secret': '${ENTRA_CODE_SECRET}',\n"
        "}\n",
        encoding="utf-8",
    )
    (project_dir / "sec").mkdir()
    (project_dir / "sec" / "report.py").write_text(
        "import panel as pn\n"
        "from panel_flowdash import register\n"
        "@register(page=True, component=False, allow_groups=['finance'])\n"
        "def page():\n"
        "    return pn.pane.Markdown('ok')\n",
        encoding="utf-8",
    )
    (project_dir / PROJECT_FILE).write_text(
        "permissions:\n"
        "  group_claims: [roles]\n"
        "  group_map:\n"
        "    yaml-only: admins\n"
        "  unmapped_groups: pass\n"
        "  group_header: X-Other-Groups\n"
        "  entra_graph:\n"
        "    tenant_id: other.onmicrosoft.com\n"
        "    client_id: other-client\n"
        "    client_secret: ${ENTRA_YAML_SECRET}\n",
        encoding="utf-8",
    )

    built = {}
    build_routes = FlowDashApp.build_routes

    def record(**kwargs):
        built["kwargs"] = kwargs
        built["routes"] = build_routes(**kwargs)
        return built["routes"]

    monkeypatch.setattr(FlowDashApp, "build_routes", record)
    monkeypatch.setattr(PanelServe, "invoke", lambda self, args: None)
    monkeypatch.setattr(pn.config, "authorize_callback", None)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.chdir(tmp_path)

    parser = argparse.ArgumentParser()
    serve = Serve(parser)
    serve.invoke(parser.parse_args([str(project_dir)]))

    sources = built["kwargs"]["settings_sources"]
    for field_name in (
        "group_claims",
        "group_map",
        "unmapped_groups",
        "entra_graph",
        "group_header",
    ):
        assert sources[f"auth_config.{field_name}"] == "__init__.py"

    # __init__.py settings stay locked over flowdash.yaml.
    app = built["routes"]["/"]()
    assert app.auth_config.group_claims == ("groups",)
    assert app.auth_config.group_map == {"saml-finance": frozenset({"finance"})}
    assert app.auth_config.unmapped_groups == "drop"
    assert app.auth_config.group_header == "X-Forwarded-Groups"
    assert app.auth_config.entra_graph is not None
    assert app.auth_config.entra_graph.tenant_id == "contoso.onmicrosoft.com"

    # authorize_callback received trusted_proxies from Serve and enforces group_header.
    cb = pn.config.authorize_callback
    assert cb is not None
    trusted_doc = _doc("127.0.0.1", {"X-Forwarded-Groups": "saml-finance"})
    untrusted_doc = _doc("203.0.113.5", {"X-Forwarded-Groups": "saml-finance"})
    with set_curdoc(trusted_doc), panel_session("alice@example.com", {}):
        assert cb({}, "/sec/report") is True
    with set_curdoc(untrusted_doc), panel_session("alice@example.com", {}):
        assert cb({}, "/sec/report") != True


class TestPermissionsYamlAndSecrets:
    @pytest.fixture
    def sections(self, monkeypatch):
        monkeypatch.setattr(project_module, "_SECTIONS", dict(project_module._SECTIONS))
        monkeypatch.setattr(project_module, "_entry_points_loaded", True)
        return project_module._SECTIONS

    def test_the_project_file_may_name_only_entra_variables(self, sections, monkeypatch):
        monkeypatch.delenv("FLOWDASH_ENTRA_ENV_VARS")
        graph = "  entra_graph:\n    tenant_id: contoso.onmicrosoft.com\n    client_id: app\n"
        with pytest.raises(ProjectError, match="FLOWDASH_ENTRA_ENV_VARS"):
            parse_project(f"permissions:\n{graph}    client_secret: ${{FLOWDASH_SECRET_KEY}}\n")
        for allowed in (
            "FLOWDASH_ENTRA_SECRET",
            "ENTRA_GRAPH_CLIENT_SECRET",
            "ENTRA_CLIENT_SECRET",
        ):
            parse_project(f"permissions:\n{graph}    client_secret: ${{{allowed}}}\n")
        # Settings that skipped the check (an older file) leave group lookups off.
        permissions = {
            "entra_graph": {
                "tenant_id": "contoso.onmicrosoft.com",
                "client_id": "app",
                "client_secret": "${PANEL_COOKIE_SECRET}",
            }
        }
        assert effective_auth_config(None, permissions, ()).entra_graph is None
        monkeypatch.setenv("FLOWDASH_ENTRA_ENV_VARS", "PANEL_COOKIE_SECRET")
        assert effective_auth_config(None, permissions, ()).entra_graph is not None

    def test_permissions_yaml_loads_and_layers_under_code(self, sections):
        text = """
permissions:
  default_allow: false
  admin_groups: [admins]
  group_claims: [groups, roles]
  group_map:
    "8b3c1c1a-4f9e-4c0d-9b2a-111111111111": analysts
    "9c4d2d2b-5a0f-4d1e-8c3b-222222222222": [analysts, admins]
  unmapped_groups: drop
  entra_graph:
    tenant_id: aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee
    client_id: client-123
    client_secret: ${ENTRA_GRAPH_CLIENT_SECRET}
    timeout: 6
    cache_ttl: 1800
  group_header: X-Forwarded-Groups
"""
        project = parse_project(text, "flowdash.yaml")
        perms = project.get("permissions")
        cfg = effective_auth_config(AuthConfig(), perms, in_code=())
        assert cfg.default_allow is False
        assert cfg.admin_groups == frozenset({"admins"})
        assert cfg.group_claims == ("groups", "roles")
        assert cfg.group_map == {
            "8b3c1c1a-4f9e-4c0d-9b2a-111111111111": frozenset({"analysts"}),
            "9c4d2d2b-5a0f-4d1e-8c3b-222222222222": frozenset({"analysts", "admins"}),
        }
        assert cfg.unmapped_groups == "drop"
        assert cfg.entra_graph is not None
        assert cfg.entra_graph.timeout == 6.0
        assert cfg.entra_graph.cache_ttl == 1800.0
        assert cfg.group_header == "X-Forwarded-Groups"

        # Code wins for fields explicitly set in code.
        code_cfg = AuthConfig(unmapped_groups="pass", group_map={"code-guid": "code-group"})
        merged = effective_auth_config(code_cfg, perms, in_code=("unmapped_groups", "group_map"))
        assert merged.unmapped_groups == "pass"
        assert merged.group_map == {"code-guid": frozenset({"code-group"})}
        assert merged.entra_graph is not None

    def test_permissions_yaml_refuses_plaintext_entra_secret_and_bad_values(self, sections):
        bad_secret = """
permissions:
  entra_graph:
    tenant_id: contoso.onmicrosoft.com
    client_id: client-123
    client_secret: plain-text-not-allowed
"""
        with pytest.raises(ProjectError, match="client_secret"):
            parse_project(bad_secret, "flowdash.yaml")

        for bad_tenant_val in ('"../evil"', '".."', '"."'):
            bad_tenant = f"""
permissions:
  entra_graph:
    tenant_id: {bad_tenant_val}
    client_id: client-123
    client_secret: ${{ENTRA_SECRET}}
"""
            with pytest.raises(ProjectError, match="tenant_id"):
                parse_project(bad_tenant, "flowdash.yaml")

        for field_name, literal in (
            ("timeout", ".nan"),
            ("timeout", ".inf"),
            ("cache_ttl", ".nan"),
            ("cache_ttl", ".inf"),
        ):
            bad_num = f"""
permissions:
  entra_graph:
    tenant_id: contoso.onmicrosoft.com
    client_id: client-123
    client_secret: ${{ENTRA_SECRET}}
    {field_name}: {literal}
"""
            with pytest.raises(ProjectError, match=field_name):
                parse_project(bad_num, "flowdash.yaml")

        bad_unmapped = """
permissions:
  unmapped_groups: keep
"""
        with pytest.raises(ProjectError, match="unmapped_groups"):
            parse_project(bad_unmapped, "flowdash.yaml")

    def test_admin_permissions_form_preserves_sso_settings_on_save(self, tmp_path, sections):
        yaml_text = """
permissions:
  default_allow: true
  group_map:
    guid-1: analysts
  unmapped_groups: drop
  entra_graph:
    tenant_id: contoso.onmicrosoft.com
    client_id: client-123
    client_secret: ${ENTRA_SECRET}
  group_header: X-Forwarded-Groups
"""
        path = tmp_path / PROJECT_FILE
        path.write_text(yaml_text, encoding="utf-8")
        project = load_project(path)
        form = PermissionsForm(project, editable=True)
        form.add_person("alice")
        form.set_groups("alice", ["finance"])
        assert form.save() is True

        reloaded = load_project(path).get("permissions")
        assert reloaded["group_map"] == {"guid-1": "analysts"}
        assert reloaded["unmapped_groups"] == "drop"
        assert reloaded["entra_graph"]["client_secret"] == "${ENTRA_SECRET}"
        assert reloaded["group_header"] == "X-Forwarded-Groups"
        assert reloaded["people"]["alice"]["groups"] == ["finance"]

    def test_project_archive_strips_encrypted_entra_secret_and_keeps_env_ref(
        self, tmp_path, monkeypatch, sections
    ):
        pytest.importorskip("cryptography")
        monkeypatch.setenv(KEY_ENV, fernet_key())
        encrypted = encrypt_secret("real-entra-secret")
        data = {
            "permissions": {
                "entra_graph": {
                    "tenant_id": "contoso.onmicrosoft.com",
                    "client_id": "client-123",
                    "client_secret": encrypted,
                }
            }
        }
        cleaned, removed = strip_secrets(data)
        assert "client_secret" not in cleaned["permissions"]["entra_graph"]
        assert ("permissions", "entra_graph", "client_secret") in removed

        with_ref = {
            "permissions": {
                "entra_graph": {
                    "tenant_id": "contoso.onmicrosoft.com",
                    "client_id": "client-123",
                    "client_secret": "${ENTRA_SECRET}",
                }
            }
        }
        cleaned_ref, removed_ref = strip_secrets(with_ref)
        assert cleaned_ref["permissions"]["entra_graph"]["client_secret"] == "${ENTRA_SECRET}"
        assert removed_ref == []

        # Full export -> plan -> apply round-trip with an encrypted Entra client secret.
        src_dir = tmp_path / "src"
        src_dir.mkdir()
        src_project = Project(str(src_dir / PROJECT_FILE))
        src_project.set(
            "permissions",
            {
                "group_map": {"guid-1": "analysts"},
                "unmapped_groups": "drop",
                "entra_graph": {
                    "tenant_id": "contoso.onmicrosoft.com",
                    "client_id": "client-123",
                    "client_secret": encrypted,
                },
            },
        )
        archive_bytes = export_project(load_project(src_dir / PROJECT_FILE), MemoryAssetStore())

        # Empty target without secrets reports permissions.entra_graph.client_secret as needed.
        empty_dir = tmp_path / "empty"
        empty_dir.mkdir()
        empty_target = Project(str(empty_dir / PROJECT_FILE))
        plan_missing = plan_import(
            archive_bytes, empty_target, MemoryAssetStore(), include_access=True
        )
        assert plan_missing.secrets_needed() == ["permissions.entra_graph.client_secret"]

        # Supplying a ${VARIABLE} reference lets apply_import validate and write cleanly.
        plan_filled = plan_import(
            archive_bytes,
            empty_target,
            MemoryAssetStore(),
            include_access=True,
            secrets={"permissions.entra_graph.client_secret": "${ENTRA_PROD}"},
        )
        assert plan_filled.secrets_needed() == []
        result = apply_import(plan_filled, empty_target, MemoryAssetStore())
        assert result.ok, result.failed
        imported = load_project(empty_dir / PROJECT_FILE).get("permissions")
        assert imported["entra_graph"]["client_secret"] == "${ENTRA_PROD}"
        assert imported["group_map"] == {"guid-1": "analysts"}

        # Overwriting a target that already has its own secret keeps that secret without prompting.
        existing_dir = tmp_path / "existing"
        existing_dir.mkdir()
        existing_target = Project(str(existing_dir / PROJECT_FILE))
        existing_secret = encrypt_secret("prod-existing-secret")
        existing_target.set(
            "permissions",
            {
                "group_map": {"guid-old": "old"},
                "entra_graph": {
                    "tenant_id": "contoso.onmicrosoft.com",
                    "client_id": "client-123",
                    "client_secret": existing_secret,
                },
            },
        )
        plan_keep = plan_import(
            archive_bytes,
            load_project(existing_dir / PROJECT_FILE),
            MemoryAssetStore(),
            policy="overwrite",
            include_access=True,
        )
        assert plan_keep.secrets_needed() == []
        result_keep = apply_import(
            plan_keep, load_project(existing_dir / PROJECT_FILE), MemoryAssetStore()
        )
        assert result_keep.ok, result_keep.failed
        kept = load_project(existing_dir / PROJECT_FILE).get("permissions")
        assert kept["entra_graph"]["client_secret"] == existing_secret
        assert kept["group_map"] == {"guid-1": "analysts"}

        # Overwriting a target whose entra_graph names a different app must NOT reuse its secret.
        other_app_dir = tmp_path / "other_app"
        other_app_dir.mkdir()
        other_app_target = Project(str(other_app_dir / PROJECT_FILE))
        other_app_target.set(
            "permissions",
            {
                "entra_graph": {
                    "tenant_id": "contoso.onmicrosoft.com",
                    "client_id": "different-client-999",
                    "client_secret": existing_secret,
                },
            },
        )
        plan_changed_app = plan_import(
            archive_bytes,
            load_project(other_app_dir / PROJECT_FILE),
            MemoryAssetStore(),
            policy="overwrite",
            include_access=True,
        )
        assert plan_changed_app.secrets_needed() == ["permissions.entra_graph.client_secret"]
        secret_rows = [
            r for r in plan_changed_app.rows if r.name == "permissions.entra_graph.client_secret"
        ]
        assert len(secret_rows) == 1
        assert "tenant_id or client_id changed" in secret_rows[0].detail
