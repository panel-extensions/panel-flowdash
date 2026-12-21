"""What the Ask home page offers, and the data a chat started there is scoped to.

With ``FlowDashApp(home="explore")`` Home asks a question about the
project's data. The host lists that data as chips (`FlowDashApp.data_chips`),
may suggest questions for the chips picked (`FlowDashApp.suggest_questions`)
and may describe the data in a "Your data" card (`FlowDashApp.data_overview`). Asking makes a chat, a dashboard of kind
``"chat"``, which keeps the chips picked as its scope (see `chat_scope`) and
continues on the Explore view. FlowDash only passes the scope on to the
Explore agent; keeping the agent to it is the host's job, in its tools.
"""

from __future__ import annotations

import inspect
import itertools
import logging
import typing as t
from dataclasses import asdict, dataclass

if t.TYPE_CHECKING:
    from panel_flowdash.app import FlowDashApp
    from panel_flowdash.asset_store import AssetModel
    from panel_flowdash.editor import FlowDash

logger = logging.getLogger(__name__)

#: The key of a chat's settings that holds the data chips it is scoped to.
SCOPE_SETTING = "data_scope"

#: The key of a chat's settings that holds the dashboard it last added an answer to, by id.
ADD_TARGET_SETTING = "add_target"

#: The key of a chat's settings that lists the dashboards made from it, by id.
MADE_SETTING = "made_dashboards"

#: How many suggested questions the Ask home shows at most.
SUGGESTION_LIMIT = 4

#: How long a chat's title, taken from its first question, may be.
CHAT_TITLE_LENGTH = 80


@dataclass(frozen=True)
class DataChip:
    """A piece of the project's data the Ask home offers to scope a question to.

    Attributes
    ----------
    id
        What the host knows the data by, e.g. ``"duckdb:turbines"``. Stored on
        the chat and handed to the Explore agent.
    label
        What the chip reads, e.g. ``"turbines"``.
    group
        Chips of the same group are shown together under it, e.g. the source.
    detail
        A short note shown after the label, e.g. ``"72,357 rows"``.
    description
        A longer note shown on hover, e.g. what the table holds.
    kind
        Optional host-defined category, e.g. ``file`` or ``excerpt``.
    icon
        Optional Material icon name for the chip.
    """

    id: str
    label: str
    group: str | None = None
    detail: str | None = None
    description: str | None = None
    kind: str | None = None
    icon: str | None = None

    def __post_init__(self):  # noqa: D105
        if not isinstance(self.id, str) or not self.id.strip():
            raise ValueError("DataChip.id must be a non-empty string.")
        if not isinstance(self.label, str) or not self.label.strip():
            raise ValueError("DataChip.label must be a non-empty string.")

    def to_dict(self) -> dict[str, str]:
        """Return the chip as stored on a chat, omitting unset optional fields."""
        return {k: v for k, v in asdict(self).items() if v is not None}

    @classmethod
    def coerce(cls, value: DataChip | t.Mapping[str, t.Any]) -> DataChip:
        """Accept a chip or a mapping with an ``id`` and optional chip fields."""
        if isinstance(value, DataChip):
            return value
        if isinstance(value, t.Mapping):
            group, detail = value.get("group"), value.get("detail")
            description = value.get("description")
            kind, icon = value.get("kind"), value.get("icon")
            return cls(
                id=value.get("id"),
                label=value.get("label") or value.get("id"),
                group=group if isinstance(group, str) and group else None,
                detail=detail if isinstance(detail, str) and detail.strip() else None,
                description=(
                    description if isinstance(description, str) and description.strip() else None
                ),
                kind=kind if isinstance(kind, str) and kind.strip() else None,
                icon=icon if isinstance(icon, str) and icon.strip() else None,
            )
        raise TypeError(
            f"A data chip must be a DataChip or a mapping, got {type(value).__name__}."
        )


@dataclass(frozen=True)
class Suggestion:
    """A question the Ask home suggests, with the columns it is about.

    Attributes
    ----------
    text
        The question, e.g. ``"Which manufacturers built the most turbines?"``.
    columns
        The columns the question uses, shown below it, e.g. ``("t_manu",)``.
    icon
        Material icon name shown beside the question, e.g. ``"bar_chart"``.
    """

    text: str
    columns: tuple[str, ...] = ()
    icon: str | None = None

    def __post_init__(self):  # noqa: D105
        if not isinstance(self.text, str) or not self.text.strip():
            raise ValueError("Suggestion.text must be a non-empty string.")
        object.__setattr__(self, "text", self.text.strip())
        columns = (self.columns,) if isinstance(self.columns, str) else self.columns
        object.__setattr__(
            self,
            "columns",
            tuple(c.strip() for c in columns if isinstance(c, str) and c.strip()),
        )

    @classmethod
    def coerce(cls, value: Suggestion | str | t.Mapping[str, t.Any]) -> Suggestion:
        """Return *value*, a suggestion, a question or a mapping with ``text``, ``columns`` and ``icon``."""
        if isinstance(value, Suggestion):
            return value
        if isinstance(value, str):
            return cls(value)
        if isinstance(value, t.Mapping):
            columns = value.get("columns") or ()
            if not isinstance(columns, (str, t.Iterable)):
                columns = ()
            icon = value.get("icon")
            return cls(
                text=value.get("text"),
                columns=columns if isinstance(columns, str) else tuple(columns),
                icon=icon if isinstance(icon, str) and icon else None,
            )
        raise TypeError(
            f"A suggested question must be a string or a mapping, got {type(value).__name__}."
        )


@dataclass(frozen=True)
class DataAction:
    """The Ask home's "add data" action, shown after the data chips.

    Attributes
    ----------
    label
        What the action reads, e.g. ``"Add a file"``.
    action
        A route or URL to open, or a callable given the session's
        :class:`~panel_flowdash.app.FlowDashApp`, e.g. to open an upload dialog.
    icon
        Material icon name shown beside the label.
    """

    label: str
    action: t.Callable[[FlowDashApp], t.Any] | str
    icon: str = "add"

    def __post_init__(self):  # noqa: D105
        if not isinstance(self.label, str) or not self.label.strip():
            raise ValueError("DataAction.label must be a non-empty string.")
        if isinstance(self.action, str):
            if not self.action.strip():
                raise ValueError("DataAction.action route must be a non-empty string.")
        elif not callable(self.action):
            raise TypeError(
                "DataAction.action must be a callable or a route/URL string, "
                f"got {type(self.action).__name__}."
            )


def read_chips(found: t.Any) -> list[DataChip]:
    """Return the chips a `FlowDashApp.data_chips` hook returned, skipping and logging bad ones."""
    if found is None:
        return []
    if isinstance(found, (str, bytes, t.Mapping)) or not isinstance(found, t.Iterable):
        logger.error("The data chips hook returned %s, not a list of chips", type(found).__name__)
        return []
    chips: dict[str, DataChip] = {}
    for item in found:
        try:
            chip = DataChip.coerce(item)
        except (TypeError, ValueError) as exc:
            logger.error("The data chips hook returned a chip that is not valid: %s", exc)
            continue
        chips.setdefault(chip.id, chip)
    return list(chips.values())


def read_questions(found: t.Any, limit: int = SUGGESTION_LIMIT) -> list[Suggestion]:
    """Return at most *limit* questions a `FlowDashApp.suggest_questions` hook returned.

    Each may be a string, a mapping with ``text`` and optional ``columns`` and
    ``icon``, or a :class:`Suggestion`; ones that are none of these are skipped.
    """
    if found is None:
        return []
    if isinstance(found, (str, bytes, t.Mapping)) or not isinstance(found, t.Iterable):
        logger.error(
            "The suggested questions hook returned %s, not a list of questions",
            type(found).__name__,
        )
        return []
    questions: dict[str, Suggestion] = {}
    for item in itertools.islice(found, 50):
        try:
            suggestion = Suggestion.coerce(item)
        except (TypeError, ValueError):
            continue
        questions.setdefault(suggestion.text, suggestion)
        if len(questions) == limit:
            break
    return list(questions.values())


async def resolve(found: t.Any) -> t.Any:
    """Await *found* if a hook returned an awaitable."""
    if inspect.isawaitable(found):
        return await found
    return found


def chat_scope(dashboard: AssetModel | None) -> list[DataChip]:
    """Return the data chips *dashboard*, a chat, is scoped to; none means all of the project's data."""
    if dashboard is None:
        return []
    stored = (dashboard.settings or {}).get(SCOPE_SETTING)
    if not isinstance(stored, list):
        return []
    chips: list[DataChip] = []
    for item in stored:
        try:
            chips.append(DataChip.coerce(item))
        except (TypeError, ValueError):
            continue
    return chips


def set_chat_scope(dashboard: AssetModel, chips: t.Iterable[DataChip]) -> None:
    """Scope *dashboard*, a chat, to *chips*; no chips leaves it on all of the project's data."""
    stored = [DataChip.coerce(chip).to_dict() for chip in chips]
    settings = dict(dashboard.settings or {})
    if stored:
        settings[SCOPE_SETTING] = stored
    else:
        settings.pop(SCOPE_SETTING, None)
    dashboard.settings = settings


def note_on_chat(editor: FlowDash, key: str, value: t.Any) -> bool:
    """Set *key* of the settings of the chat open in *editor* to *value*, and store it at once.

    Only that key of the stored chat changes, and the open chat keeps the
    stored revision, so saving it later neither conflicts nor drops the key.
    Returns False when the store refused the save (it is logged).
    """
    current = editor.dashboard
    current.settings = {**(current.settings or {}), key: value}
    store = editor.store
    stored = store._load_any(current.asset_id) if store is not None else None
    if stored is None:
        return True
    revision = stored.revision
    stored.settings = {**(stored.settings or {}), key: value}
    try:
        store.save_asset(stored)
    except Exception:
        logger.exception("Could not store %s on chat %s", key, current.asset_id)
        return False
    if current.revision == revision:
        current.revision = stored.revision
    return True


def scope_instructions(chips: t.Sequence[DataChip]) -> str:
    """Tell the Explore agent which data the open chat is about, if it is scoped."""
    from panel_flowdash.agent.tools import _fenced

    if not chips:
        return ""
    names = ", ".join(
        f"{chip.label!r} (id {chip.id!r}{f', in {chip.group!r}' if chip.group else ''})"
        for chip in chips
    )
    # Labels can come from table names people uploaded.
    return (
        "This chat is about the data listed below only. Answer from it and no other data.\n"
        + _fenced("The list of data", names)
    )


def chat_title(question: str, limit: int = CHAT_TITLE_LENGTH) -> str:
    """Return a chat's title from its first *question*: its first line, cut at a word."""
    line = " ".join(question.strip().split())
    if len(line) <= limit:
        return line or "Untitled chat"
    cut = line[: limit - 1].rsplit(" ", 1)[0] or line[: limit - 1]
    return f"{cut.rstrip(' ,.;:')}…"
