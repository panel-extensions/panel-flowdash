"""The pages someone signing in sees before the app: "not invited" and an invite link's welcome.

Neither loads any part of the app (rail, top bar, search): the sign-in gate
(see :mod:`panel_flowdash.users`) sends whoever it refuses to the first, and
an invite link opens the second, which explains the invite and sends the
person on to sign in. Neither changes anything: the gate uses an invite up
at the person's first sign-in to the app.
"""

from __future__ import annotations

import base64
import html
import mimetypes
import typing as t
from dataclasses import dataclass
from pathlib import Path

import panel as pn
import panel_material_ui as pmui

from panel_flowdash import users

if t.TYPE_CHECKING:
    from panel_flowdash.users import AccessGate, AccessSettings, Decision

PROVIDERS = {
    "google": "Google",
    "github": "GitHub",
    "azure": "Microsoft",
    "entra": "Microsoft",
    "okta": "Okta",
    "auth0": "Auth0",
    "gitlab": "GitLab",
}

_CARD_CSS = """
:host(.fd-access) { box-sizing: border-box; width: min(560px, 100%); margin: 0 auto; padding: 48px 32px 32px;
  border: 1px solid var(--mui-palette-divider, #e0e0e0); border-radius: 8px;
  background: var(--mui-palette-background-paper, #fff); }
"""

_CSS = """
:host { color: var(--mui-palette-text-primary, #1f1f1f);
  font-family: var(--mui-typography-fontFamily, Roboto, sans-serif); }
.brand { display: flex; align-items: center; gap: 16px; font-size: 1.25rem; font-weight: 600; }
.brand img { height: 40px; width: auto; }
h1 { font-size: 1.75rem; font-weight: 400; margin: 32px 0 12px; line-height: 36px; }
p { font-size: 1rem; line-height: 1.6; margin: 0 0 16px; color: var(--mui-palette-text-secondary, #5f6368); }
p.ask { color: var(--mui-palette-text-primary, #1f1f1f); margin-top: 24px; }
a { color: var(--mui-palette-primary-main, #00796b); text-decoration: none; }
.who { display: flex; align-items: center; gap: 16px; margin: 24px 0 0; padding: 12px 16px;
  border: 1px solid var(--mui-palette-divider, #e0e0e0); border-radius: 4px; }
.avatar { width: 40px; height: 40px; border-radius: 50%; display: flex; align-items: center;
  justify-content: center; color: #fff; background: #78909c; font-size: 1rem; flex: none; }
.who .name { font-size: 1rem; }
.who .email { font-size: 0.875rem; color: var(--mui-palette-text-secondary, #5f6368); }
.note { border-left: 3px solid var(--mui-palette-divider, #e0e0e0); padding-left: 12px; font-style: italic; }
"""

_PAGE_CSS = """
body { margin: 0; background: var(--mui-palette-background-default, #f5f7f6); }
"""


@dataclass(frozen=True)
class Branding:
    """The app's title and logo, as its theme sets them."""

    title: str = "FlowDash"
    logo: str | None = None
    primary: str | None = None


def provider_name(provider: str | None = None) -> str:
    """Return how the page names the sign-in provider, e.g. "Google"."""
    provider = provider if provider is not None else (pn.config.oauth_provider or "")
    provider = str(provider).lower()
    return PROVIDERS.get(provider, provider.capitalize() or "your account")


def _contact_html(settings: AccessSettings, fallback: str | None) -> str:
    contact = (settings.contact or fallback or "").strip()
    if not contact:
        return "an admin of this app"
    name, _, rest = contact.partition("<")
    email = rest.rstrip(">").strip() if rest else (contact if users.is_email(contact) else "")
    name = name.strip() if rest else ("" if email else contact)
    if name and email:
        return (
            f"<strong>{html.escape(name)}</strong> "
            f'(<a href="mailto:{html.escape(email)}">{html.escape(email)}</a>)'
        )
    if email:
        return f'<a href="mailto:{html.escape(email)}">{html.escape(email)}</a>'
    return f"<strong>{html.escape(name)}</strong>"


def mask_email(email: str) -> str:
    """Show *email* the way a page for someone else may: ``a•••@karolinska.se``."""
    local, _, domain = email.partition("@")
    return f"{local[:1]}•••@{domain}" if domain else "•••"


def _who(user_info: t.Mapping[str, t.Any] | None, email: str | None) -> str:
    info = user_info or {}
    name = str(info.get("name") or info.get("given_name") or email or pn.state.user or "")
    initial = (name[:1] or "?").upper()
    secondary = " · ".join(
        p for p in (email, f"signed in with {provider_name()}") if p and p != name
    )
    return (
        f'<div class="who"><div class="avatar">{html.escape(initial)}</div><div>'
        f'<div class="name">{html.escape(name)}</div>'
        f'<div class="email">{html.escape(secondary)}</div></div></div>'
    )


def refusal_text(
    decision: Decision, settings: AccessSettings, title: str
) -> tuple[str, str, bool]:
    """Return the heading, the explanation and whether to say whom to ask, for a refusal."""
    title_html = html.escape(title)
    if decision.reason == "revoked":
        return "Your access was removed", f"Your access to {title_html} was removed.", True
    if decision.reason == "disabled":
        return "Your account is disabled", f"Your account can't sign in to {title_html}.", True
    if decision.reason == "no_email":
        return (
            "We couldn't confirm your email",
            f"{title_html} lets people in by their verified email address, and "
            f"{provider_name()} didn't give one for this account.",
            True,
        )
    if decision.reason == "unavailable":
        return (
            "Sign-in isn't available right now",
            f"The list of people {title_html} lets in can't be read. Try again in a moment.",
            False,
        )
    if settings.mode == users.DOMAINS and settings.domains:
        domains = [html.escape(d) for d in settings.domains]
        listed = (
            domains[0] if len(domains) == 1 else ", ".join(domains[:-1]) + f" and {domains[-1]}"
        )
        return (
            "You haven't been invited yet",
            f"{title_html} is open to accounts at {listed}, and to people who were invited.",
            True,
        )
    return (
        "You haven't been invited yet",
        f"{title_html} only lets in people who were invited.",
        True,
    )


def _logo_src(logo: str) -> str | None:
    """Return an ``<img>`` source for *logo*: its URL, or a local file embedded as a data URL."""
    if "://" in logo:
        return logo
    path = Path(logo)
    try:
        data = path.read_bytes()
    except OSError:
        return None
    mime = mimetypes.guess_type(path.name)[0] or "image/png"
    return f"data:{mime};base64,{base64.b64encode(data).decode()}"


def _brand(branding: Branding) -> str:
    src = _logo_src(branding.logo) if branding.logo else None
    logo = f'<img src="{html.escape(src)}" alt="">' if src else ""
    return f'<div class="brand">{logo}<span>{html.escape(branding.title)}</span></div>'


def _buttons(*buttons: t.Any) -> pn.Row:
    return pn.Row(*buttons, margin=(24, 0, 0, 0), styles={"gap": "16px"})


def _page(body: str, buttons: list, branding: Branding, css_class: str) -> pn.viewable.Viewable:
    card = pn.Column(
        pn.pane.HTML(body, margin=0, sizing_mode="stretch_width", stylesheets=[_CSS]),
        _buttons(*buttons) if buttons else None,
        css_classes=["fd-access", css_class],
        stylesheets=[_CARD_CSS],
        margin=0,
    )
    theme = {"palette": {"primary": {"main": branding.primary}}} if branding.primary else {}
    return pmui.Container(
        card,
        theme_config=theme,
        stylesheets=[_PAGE_CSS],
        styles={"padding": "15vh 16px 48px"},
        sizing_mode="stretch_width",
    )


def _button(
    label: str, href: str, *, primary: bool = True, icon: str | None = None
) -> pmui.Button:
    return pmui.Button(
        label=label,
        href=href,
        icon=icon,
        variant="contained" if primary else "text",
        margin=0,
        target="_self",
    )


def no_access_page(
    gate: AccessGate | None,
    branding: Branding,
    *,
    contact: str | None = None,
    url_prefix: str = "",
) -> pn.viewable.Viewable:
    """Build the page someone the gate refuses sees: why, whom to ask and how to switch accounts."""
    info = pn.state.user_info or {}
    email = users.signed_in_email(info, pn.state.user, gate.oauth_provider() if gate else None)
    if gate is None or not pn.config.oauth_provider:
        decision = users.Decision(True, "signed_in")
        settings = users.AccessSettings()
    else:
        decision = gate.decide(info, pn.state.user, consume=False)
        try:
            settings = gate.settings(gate.directory())
        except Exception:
            settings = users.AccessSettings(mode=users.INVITED)
    prefix = url_prefix.rstrip("/")
    if decision.allowed:
        body = (
            f"{_brand(branding)}<h1>You're in</h1>"
            f"<p>You can open {html.escape(branding.title)}.</p>"
        )
        return _page(
            body,
            [_button(f"Open {branding.title}", f"{prefix}/", icon="arrow_forward")],
            branding,
            "fd-access-in",
        )
    heading, text, ask = refusal_text(decision, settings, branding.title)
    body = f"{_brand(branding)}<h1>{heading}</h1><p>{text}</p>{_who(info, email)}"
    if ask:
        body += (
            f'<p class="ask">Ask {_contact_html(settings, contact)} for an invite. If you were '
            "invited at another address, sign in with that account.</p>"
        )
    buttons = [
        _button("Use another account", f"{prefix}/logout", icon="switch_account"),
        _button("Sign out", f"{prefix}/logout", primary=False),
    ]
    return _page(body, buttons, branding, f"fd-access-{decision.reason}")


def invite_page(
    gate: AccessGate | None,
    branding: Branding,
    invite_id: str | None,
    *,
    contact: str | None = None,
    url_prefix: str = "",
) -> pn.viewable.Viewable:
    """Build the page an invite link opens.

    The page changes nothing: the invite is used up when the person opens
    the app, once the gate and the host's own check let them in.
    """
    info = pn.state.user_info or {}
    # The same verified address the gate goes by.
    email = users.signed_in_email(info, pn.state.user, gate.oauth_provider() if gate else None)
    prefix = url_prefix.rstrip("/")
    try:
        directory = gate.directory() if gate is not None else None
    except Exception:
        directory = None
    invite = None
    if directory is not None and invite_id:
        try:
            invite = directory.get_invite(invite_id)
        except Exception:
            invite = None
    if gate is None or not pn.config.oauth_provider:
        decision = users.Decision(True, "signed_in")
    else:
        decision = gate.decide(info, pn.state.user, consume=False)
    title = html.escape(branding.title)
    if invite is not None and invite.email != email:
        # Who invited them, as what and the note are shown only to the invited address.
        body = (
            f"{_brand(branding)}<h1>This invite is for another address</h1>"
            f"<p>The invite is for {html.escape(mask_email(invite.email))}, and you're signed in "
            f"with another account.</p>{_who(info, email)}"
            '<p class="ask">Sign in with the address the invite was sent to.</p>'
        )
        buttons = [_button("Use another account", f"{prefix}/logout", icon="switch_account")]
        if decision.allowed:
            buttons.append(_button(f"Open {branding.title}", f"{prefix}/", primary=False))
        return _page(body, buttons, branding, "fd-access-other-address")
    if not decision.allowed:
        return no_access_page(gate, branding, contact=contact, url_prefix=url_prefix)
    welcome = f"<p>Welcome to {title}.</p>"
    if invite is not None:
        by = html.escape(invite.invited_by or "An admin")
        role = "an admin" if invite.role == users.ADMIN else "a member"
        welcome = f"<p>{by} invited you to {title} as {role}.</p>"
        if invite.note:
            welcome += f'<p class="note">{html.escape(invite.note)}</p>'
    body = f"{_brand(branding)}<h1>Welcome</h1>{welcome}{_who(info, email)}"
    return _page(
        body,
        [_button(f"Open {branding.title}", f"{prefix}/", icon="arrow_forward")],
        branding,
        "fd-access-welcome",
    )


__all__ = ["Branding", "invite_page", "mask_email", "no_access_page", "refusal_text"]
