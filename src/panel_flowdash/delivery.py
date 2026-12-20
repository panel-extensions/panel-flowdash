"""Sending a rendered report somewhere: email over SMTP, a webhook, or a channel the host app adds.

A scheduled report (see :mod:`panel_flowdash.schedules`) is rendered and
handed to a *channel* as a :class:`DeliveryMessage`. FlowDash ships two:

- ``"email"`` sends one message per recipient through the SMTP server in the
  project file's ``delivery.smtp`` settings, the report as the HTML body;
- ``"webhook:<name>"`` posts the message as JSON to the URL of webhook
  ``<name>`` in ``delivery.webhooks``.

``FlowDashApp.deliveries`` adds channels by name, e.g. a Slack or Teams
poster: each is a callable taking the :class:`DeliveryMessage`, sync or
async, which raises to report a failure.

The project file holds the settings, their secrets as ``${ENV}`` references
or encrypted as the admin view stores them (see
:mod:`panel_flowdash.secret_store`)::

    delivery:
      base_url: https://flowdash.example.com
      smtp:
        host: smtp.example.com
        port: 587
        security: starttls      # starttls, ssl or none
        username: reports
        password: ${SMTP_PASSWORD}
        sender: FlowDash <reports@example.com>
      webhooks:
        ops: {url: '${FLOWDASH_WEBHOOK_OPS}'}
"""

from __future__ import annotations

import asyncio
import http.client
import inspect
import json
import logging
import smtplib
import ssl
import typing as t
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from urllib.parse import urlsplit

from panel_flowdash.netguard import (
    EndpointBlocked,
    GuardedSMTPMixin,
    host_problem,
    http_connection,
    url_problem,
)
from panel_flowdash.project import Project, SectionError, current_section, register_section
from panel_flowdash.secret_store import (
    SecretError,
    check_scope,
    is_secret,
    resolve_secret,
    valid_endpoint,
)

if t.TYPE_CHECKING:
    from panel_flowdash.export import ExportFile

logger = logging.getLogger(__name__)

#: The project file section holding the delivery settings.
DELIVERY_SECTION = "delivery"

#: The channel sending email.
EMAIL = "email"

#: Channels posting to a configured webhook start with this.
WEBHOOK_PREFIX = "webhook:"

SECURITY = ("starttls", "ssl", "none")

#: How long a send may take, in seconds.
TIMEOUT = 30

DeliveryHook = Callable[["DeliveryMessage"], t.Any]


class DeliveryError(RuntimeError):
    """A message could not be sent; the text says why, without secrets."""


@dataclass(frozen=True)
class Recipient:
    """A person a message goes to: their user name and the address it is sent to.

    *groups* are the subscribed groups they were found in, empty when they
    are also subscribed by name.
    """

    user: str
    email: str | None = None
    groups: frozenset[str] = frozenset()


@dataclass
class DeliveryMessage:
    """A rendered report on its way to a channel.

    *html* is the report as a standalone page and *text* a plain summary
    with the link; *attachment* is the export the schedule attaches, if
    any. *reason* is ``"schedule"``, ``"alert"`` or ``"manual"``, and
    *alert* describes the threshold crossed for an alert.
    """

    schedule_id: str
    asset: dict[str, t.Any]
    subject: str
    text: str
    html: str | None
    recipients: list[Recipient]
    reason: str = "schedule"
    url: str | None = None
    attachment: ExportFile | None = None
    alert: dict[str, t.Any] | None = None
    sent_at: str = ""
    extra: dict[str, t.Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, t.Any]:
        """Return the message as a webhook posts it: everything but the attachment's bytes."""
        payload = {
            "event": "flowdash.report",
            "schedule": self.schedule_id,
            "asset": dict(self.asset),
            "subject": self.subject,
            "text": self.text,
            "url": self.url,
            "reason": self.reason,
            "alert": self.alert,
            "recipients": [r.user for r in self.recipients],
            "sent_at": self.sent_at,
        }
        if self.attachment is not None:
            payload["attachment"] = {
                "filename": self.attachment.filename,
                "mime": self.attachment.mime,
                "size": len(self.attachment.data),
            }
        return payload


@dataclass(frozen=True)
class SMTPSettings:
    """The SMTP server email is sent through; the password stays a reference or encrypted."""

    host: str
    port: int = 587
    security: str = "starttls"
    username: str | None = None
    password: t.Any = None
    sender: str = "FlowDash <flowdash@localhost>"


@dataclass(frozen=True)
class DeliverySettings:
    """The project file's ``delivery`` section."""

    base_url: str | None = None
    smtp: SMTPSettings | None = None
    webhooks: dict[str, dict[str, t.Any]] = field(default_factory=dict)


def _text(value: t.Any, key: tuple, required: bool = False) -> str | None:
    if value is None or value == "":
        if required:
            raise SectionError("is required.", key)
        return None
    if not isinstance(value, str):
        raise SectionError("is text.", key)
    return value


def _resolve(value, scope):
    if problem := check_scope(value, scope, ("SMTP_PASSWORD",) if scope == "SMTP" else ()):
        raise DeliveryError(problem)
    try:
        return resolve_secret(value)
    except SecretError as exc:
        raise DeliveryError(str(exc)) from None


def _secret(value: t.Any, key: tuple) -> t.Any:
    if problem := check_scope(value, "SMTP", ("SMTP_PASSWORD",)):
        raise SectionError(problem, key)
    if value is None or value == "" or is_secret(value):
        return value or None
    raise SectionError(
        "is a secret: write `${ENV_VAR}` or store it encrypted from the admin view.", key
    )


LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")


def plaintext_login_refusal(smtp: SMTPSettings) -> str | None:
    """Return why *smtp* may not be used, if it would send the password unencrypted.

    Signing in with ``security: none`` sends the password in the clear, which
    is only allowed to a server on this machine.
    """
    if smtp.security != "none" or not smtp.username:
        return None
    if smtp.host.strip("[]").lower() in LOOPBACK_HOSTS:
        return None
    return (
        "Signing in to the SMTP server needs starttls or ssl, as `none` would send "
        "the password unencrypted; `none` with a user name is only for a server on "
        "this machine."
    )


def load_delivery(section) -> DeliverySettings:
    """Read the ``delivery`` section; secrets must be ``${ENV}`` references or encrypted."""
    value = section.value
    if value is None:
        return DeliverySettings()
    if not isinstance(value, Mapping):
        raise SectionError("`delivery` is a mapping with `smtp`, `webhooks` and `base_url`.")
    unknown = set(value) - {"base_url", "smtp", "webhooks"}
    if unknown:
        key = sorted(unknown)[0]
        raise SectionError(
            f"Unknown setting {key!r}; known: `base_url`, `smtp`, `webhooks`.", (key,), True
        )
    smtp = None
    raw = value.get("smtp")
    if raw is not None:
        if not isinstance(raw, Mapping):
            raise SectionError("is a mapping with `host`, `port`, `sender`...", ("smtp",))
        port = raw.get("port", 587)
        if not isinstance(port, int) or isinstance(port, bool) or not 0 < port < 65536:
            raise SectionError("is a port number.", ("smtp", "port"))
        security = raw.get("security", "starttls")
        if security not in SECURITY:
            raise SectionError(f"is one of {', '.join(SECURITY)}.", ("smtp", "security"))
        smtp = SMTPSettings(
            host=_text(raw.get("host"), ("smtp", "host"), required=True),
            port=port,
            security=security,
            username=_text(raw.get("username"), ("smtp", "username")),
            password=_secret(raw.get("password"), ("smtp", "password")),
            sender=_text(raw.get("sender"), ("smtp", "sender")) or SMTPSettings.sender,
        )
        refusal = plaintext_login_refusal(smtp)
        if refusal:
            raise SectionError(refusal, ("smtp", "security"))
        if problem := host_problem(smtp.host):
            raise SectionError(problem, ("smtp", "host"))
    webhooks: dict[str, dict[str, t.Any]] = {}
    raw_hooks = value.get("webhooks") or {}
    if not isinstance(raw_hooks, Mapping):
        raise SectionError("is a mapping of names to `{url: ...}`.", ("webhooks",))
    for name, hook in raw_hooks.items():
        if isinstance(hook, str) or is_secret(hook):
            hook = {"url": hook}
        if not isinstance(hook, Mapping) or not hook.get("url"):
            raise SectionError("needs a `url`.", ("webhooks", name))
        url = hook["url"]
        if isinstance(url, str) and not url.startswith("${"):
            if not valid_endpoint(url):
                raise SectionError("is an http(s) URL.", ("webhooks", name, "url"))
            if problem := url_problem(url):
                raise SectionError(problem, ("webhooks", name, "url"))
        elif problem := check_scope(url, "WEBHOOK"):
            raise SectionError(problem, ("webhooks", name, "url"))
        elif not is_secret(url):
            raise SectionError("is an http(s) URL or a secret.", ("webhooks", name, "url"))
        webhooks[str(name)] = {"url": url}
    return DeliverySettings(
        base_url=_text(value.get("base_url"), ("base_url",)),
        smtp=smtp,
        webhooks=webhooks,
    )


def dump_delivery(settings: DeliverySettings) -> dict[str, t.Any]:
    """Return *settings* as the project file writes them; plain data, e.g. from an import, as is."""
    if isinstance(settings, Mapping):
        return dict(settings)
    data: dict[str, t.Any] = {}
    if settings.base_url:
        data["base_url"] = settings.base_url
    if settings.smtp is not None:
        smtp = settings.smtp
        data["smtp"] = {
            k: v
            for k, v in {
                "host": smtp.host,
                "port": smtp.port,
                "security": smtp.security,
                "username": smtp.username,
                "password": smtp.password,
                "sender": smtp.sender,
            }.items()
            if v not in (None, "")
        }
    if settings.webhooks:
        data["webhooks"] = {name: dict(hook) for name, hook in settings.webhooks.items()}
    return data


register_section(
    DELIVERY_SECTION,
    load_delivery,
    title="Delivery",
    description="Where scheduled reports and alerts are sent: the SMTP server and webhooks.",
    group="App",
    dump=dump_delivery,
    schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "base_url": {
                "type": "string",
                "description": "The app's public URL, which links in messages start with.",
            },
            "smtp": {
                "type": "object",
                "description": "The SMTP server email is sent through.",
                "properties": {
                    "host": {"type": "string", "description": "The server's host name."},
                    "port": {"type": "integer", "default": 587, "description": "Its port."},
                    "security": {
                        "enum": list(SECURITY),
                        "default": "starttls",
                        "description": "STARTTLS, TLS from the start (ssl) or none.",
                    },
                    "username": {"type": "string", "description": "The user to log in as."},
                    "password": {
                        "description": "The password, as `${ENV_VAR}` or encrypted.",
                    },
                    "sender": {"type": "string", "description": "The From address."},
                },
            },
            "webhooks": {
                "type": "object",
                "description": "Webhooks by name, each `{url: ...}`; the URL may be a secret.",
            },
        },
    },
)


def delivery_settings(project: Project | None) -> DeliverySettings:
    """Return *project*'s delivery settings as its file has them now; none without a section."""
    if project is None:
        return DeliverySettings()
    try:
        found = current_section(project, DELIVERY_SECTION)
    except Exception as error:
        logger.warning("The delivery settings cannot be read: %s", error)
        return DeliverySettings()
    return found if isinstance(found, DeliverySettings) else DeliverySettings()


def _sender_address(sender: str) -> str:
    from email.utils import parseaddr

    return parseaddr(sender)[1] or sender


def email_message(message: DeliveryMessage, recipient: Recipient, sender: str) -> EmailMessage:
    """Return the email *message* is sent to *recipient* as."""
    email = EmailMessage()
    email["Subject"] = message.subject
    email["From"] = sender
    email["To"] = recipient.email or recipient.user
    email["Date"] = formatdate(localtime=False)
    email["Message-ID"] = make_msgid(domain=_sender_address(sender).rpartition("@")[2] or None)
    email["Auto-Submitted"] = "auto-generated"
    email.set_content(message.text)
    if message.html:
        email.add_alternative(message.html, subtype="html")
    if message.attachment is not None:
        maintype, _, subtype = message.attachment.mime.partition("/")
        email.add_attachment(
            message.attachment.data,
            maintype=maintype,
            subtype=subtype or "octet-stream",
            filename=message.attachment.filename,
        )
    return email


class SMTPDelivery:
    """Sends a message by email to each recipient with an address, through *settings*' server."""

    def __init__(self, settings: SMTPSettings):
        self.settings = settings

    def _connect(self) -> smtplib.SMTP:
        s = self.settings
        password = _resolve(s.password, "SMTP") if s.username else None
        if s.security == "ssl":
            server: smtplib.SMTP = _GuardedSMTPSSL(
                s.host, s.port, timeout=TIMEOUT, context=ssl.create_default_context()
            )
        else:
            server = _GuardedSMTP(s.host, s.port, timeout=TIMEOUT)
            if s.security == "starttls":
                server.starttls(context=ssl.create_default_context())
        if s.username:
            server.login(s.username, password or "")
        return server

    def __call__(self, message: DeliveryMessage) -> None:
        """Send *message*; raises :class:`DeliveryError` when the server refuses it."""
        recipients = [r for r in message.recipients if r.email]
        if not recipients:
            return
        try:
            with self._connect() as server:
                for recipient in recipients:
                    server.send_message(email_message(message, recipient, self.settings.sender))
        except DeliveryError:
            raise
        except EndpointBlocked as error:
            raise DeliveryError(f"The SMTP server is not allowed: {error}") from None
        except smtplib.SMTPException as error:
            raise DeliveryError(f"The SMTP server {self.settings.host} refused: {error}") from None
        except OSError:
            # The socket error says what answered on which port; keep that out of the history.
            raise DeliveryError(
                f"The SMTP server {self.settings.host} could not be reached."
            ) from None


class _GuardedSMTP(GuardedSMTPMixin, smtplib.SMTP):
    pass


class _GuardedSMTPSSL(GuardedSMTPMixin, smtplib.SMTP_SSL):
    pass


class WebhookDelivery:
    """Posts a message as JSON (see :meth:`DeliveryMessage.to_json`) to a webhook's URL."""

    def __init__(self, url: t.Any, name: str = "webhook"):
        self.url = url
        self.name = name

    def __call__(self, message: DeliveryMessage) -> None:
        """Post *message*; raises :class:`DeliveryError` on an error status or no answer."""
        url = _resolve(self.url, "WEBHOOK") if is_secret(self.url) else self.url
        if not url:
            raise DeliveryError(f"The URL of webhook {self.name!r} cannot be read.")
        if not valid_endpoint(url):
            raise DeliveryError(f"The URL of webhook {self.name!r} is not an http(s) URL.")
        body = json.dumps(message.to_json()).encode("utf-8")
        parts = urlsplit(url)
        target = parts.path or "/"
        # Redirects are not followed and no proxy is used: the connection goes
        # straight to the checked address of the configured host.
        connection = http_connection(url, TIMEOUT)
        try:
            connection.request(
                "POST", target, body=body, headers={"Content-Type": "application/json"}
            )
            status = connection.getresponse().status
        except EndpointBlocked as error:
            raise DeliveryError(f"Webhook {self.name!r} is not allowed: {error}") from None
        except (OSError, http.client.HTTPException):
            raise DeliveryError(f"Webhook {self.name!r} could not be reached.") from None
        finally:
            connection.close()
        if status >= 300:
            raise DeliveryError(f"Webhook {self.name!r} answered {status}.")


def channels(
    settings: DeliverySettings, hooks: Mapping[str, DeliveryHook] | None = None
) -> dict[str, DeliveryHook]:
    """Return the channels a schedule can use, by name: email, the webhooks and the app's hooks."""
    found: dict[str, DeliveryHook] = {}
    if settings.smtp is not None:
        found[EMAIL] = SMTPDelivery(settings.smtp)
    for name, hook in settings.webhooks.items():
        found[f"{WEBHOOK_PREFIX}{name}"] = WebhookDelivery(hook["url"], name)
    found.update(hooks or {})
    return found


def channel_label(name: str) -> str:
    """Return how the admin view names channel *name*."""
    if name == EMAIL:
        return "Email"
    if name.startswith(WEBHOOK_PREFIX):
        return f"Webhook {name[len(WEBHOOK_PREFIX) :]}"
    return name.replace("_", " ").capitalize()


def is_personal(name: str) -> bool:
    """Whether channel *name* sends each recipient their own copy, rendered as they may see it.

    Email does; a webhook or a host's hook posts one message to wherever it
    points, rendered as the schedule's owner.
    """
    return name == EMAIL


async def send(hook: DeliveryHook, message: DeliveryMessage) -> None:
    """Hand *message* to *hook*, off the event loop for a plain function."""
    if inspect.iscoroutinefunction(hook) or inspect.iscoroutinefunction(type(hook).__call__):
        await hook(message)
        return
    result = await asyncio.to_thread(hook, message)
    if inspect.isawaitable(result):
        await result


__all__ = [
    "DELIVERY_SECTION",
    "EMAIL",
    "WEBHOOK_PREFIX",
    "DeliveryError",
    "DeliveryHook",
    "DeliveryMessage",
    "DeliverySettings",
    "Recipient",
    "SMTPDelivery",
    "SMTPSettings",
    "WebhookDelivery",
    "channel_label",
    "channels",
    "delivery_settings",
    "dump_delivery",
    "email_message",
    "is_personal",
    "load_delivery",
    "send",
]
