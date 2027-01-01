"""The models the assistant may use, from FlowDashApp options and the environment.

Needs nothing beyond panel-flowdash, so ``flowdash serve`` can read them without the agent extra.
"""

from __future__ import annotations

import typing as t

from panel_agents import ModelChoice

# Names the default agent's model, e.g. ``openai:gpt-5``.
MODEL_ENV = "FLOWDASH_AGENT_MODEL"

# Names the models a person may pick from, e.g. ``openai:gpt-5=GPT-5,anthropic:<model>``.
MODELS_ENV = "FLOWDASH_AGENT_MODELS"

# The tag on the project's default model in the model menus.
DEFAULT_TAG = "project default"


def default_model(environ: t.Mapping[str, str] | None = None) -> str | None:
    """Return the model the default agent uses, from ``FLOWDASH_AGENT_MODEL``, or None.

    Read from *environ*, by default the current app's environment
    (`panel_flowdash.project.environ_for`): in workspace mode only when its
    allowlist names the variable.
    """
    return _environ(environ).get(MODEL_ENV) or None


def _environ(environ: t.Mapping[str, str] | None) -> t.Mapping[str, str]:
    from panel_flowdash.project import environ_for

    return environ_for() if environ is None else environ


def parse_models(
    text: str | t.Iterable[str] | None, source: str = MODELS_ENV
) -> list[dict[str, str]]:
    """Read models written as ``id[=label]``, comma-separated, as ``ModelChoice`` dicts.

    *text* is one string or several, e.g. repeated command-line flags, each of
    which may list several models. An entry without an id raises a ValueError
    naming *source*.
    """
    if not text:
        return []
    texts = [text] if isinstance(text, str) else list(text)
    if any(not chunk.strip() for chunk in texts) and not isinstance(text, str):
        raise ValueError(f"{source}: an empty value names no model; write it as id or id=label.")
    models = []
    for item in (item for chunk in texts for item in chunk.split(",")):
        if not item.strip():
            continue
        model_id, _, label = item.partition("=")
        if not model_id.strip():
            raise ValueError(
                f"{source}: {item.strip()!r} names no model; write it as id or id=label."
            )
        choice = {"id": model_id.strip()}
        if label.strip():
            choice["label"] = label.strip()
        models.append(choice)
    return models


_FIELDS = {"id", "label", "description", "model"}


def validate_models(models: t.Sequence[t.Any], source: str = "agent_models") -> list[ModelChoice]:
    """Return *models* as ModelChoices, or raise a ValueError naming the first entry that is not one."""
    choices = []
    for i, entry in enumerate(models):
        where = f"{source}[{i}] ({entry!r})"
        if isinstance(entry, str):
            if not entry.strip():
                raise ValueError(f"{where} is an empty model id.")
            choices.append(ModelChoice(entry.strip()))
        elif isinstance(entry, dict):
            unknown = sorted(set(entry) - _FIELDS, key=str)
            if unknown:
                raise ValueError(
                    f"{where} has unknown keys {', '.join(map(repr, unknown))}; "
                    f"use {', '.join(sorted(_FIELDS))}."
                )
            if not isinstance(entry.get("id"), str) or not entry["id"].strip():
                raise ValueError(
                    f"{where} needs an 'id', the model's name, e.g. 'openai:<model>'."
                )
            for key in ("label", "description"):
                if entry.get(key) is not None and not isinstance(entry[key], str):
                    raise ValueError(f"{where}: {key!r} must be a string.")
            choices.append(ModelChoice(**{**entry, "id": entry["id"].strip()}))
        elif isinstance(entry, ModelChoice):
            choices.append(entry)
        else:
            raise ValueError(
                f"{where} must be a model id, a dict with an 'id' or a panel_agents.ModelChoice."
            )
    return choices


def configured_models(
    models: t.Sequence[t.Any] | None,
    model: str | None,
    environ: t.Mapping[str, str] | None = None,
) -> tuple[list[ModelChoice], str | None]:
    """Return the models a person may pick from, each id once, and the default one's id.

    Without *models* (None), they come from ``FLOWDASH_AGENT_MODELS`` and
    *model* defaults to ``FLOWDASH_AGENT_MODEL``, both read from *environ*
    (see `default_model`); models given, even none, are used as they are,
    with the first as the default. A default that is not among *models* is
    offered first. Raises a ValueError for an entry that is not a model.
    """
    env = _environ(environ)
    if models is not None:
        listed = validate_models(models)
    else:
        listed = validate_models(parse_models(env.get(MODELS_ENV)), MODELS_ENV)
    choices: dict[str, ModelChoice] = {}
    for choice in listed:
        choices.setdefault(choice.id, choice)
    if not model and models is None:
        model = default_model(env)
    model = model or next(iter(choices), None)
    if model is not None and model not in choices:
        choices = {model: ModelChoice(model), **choices}
    return list(choices.values()), model


def same_model(configured: str, own: str) -> bool:
    """Whether a configured model id names the model an agent runs, *own*.

    pydantic-ai names some models without a provider, e.g. ``test`` runs as
    ``test:test``, so a missing provider matches any.
    """
    provider, _, name = configured.partition(":") if ":" in configured else ("", "", configured)
    own_provider, _, own_name = own.partition(":") if ":" in own else ("", "", own)
    return name == own_name and (not provider or not own_provider or provider == own_provider)


def agent_model_choice(agent: t.Any, configured: ModelChoice | None = None) -> ModelChoice | None:
    """Return the model *agent* runs with as a ModelChoice, or None if it names none.

    The choice keeps the agent's own model object, so naming it changes
    nothing about how the agent runs. *configured* is the model the agent
    was made from, whose id, label and description it then shows; a
    ready-made agent's model is named by its ``system`` and ``model_name``,
    e.g. ``openrouter:openai/gpt-6-luna``, or by the model string it was given.
    """
    own = getattr(agent, "model", None)
    if configured is not None:
        return ModelChoice(configured.id, configured.label, configured.description, own)
    model_id = model_id_of(own)
    return None if model_id is None else ModelChoice(model_id, model=own)


def model_id_of(model: t.Any) -> str | None:
    """Return the id a model object or string is named by, e.g. ``openrouter:openai/gpt-6-luna``.

    None when it names none.
    """
    if isinstance(model, str):
        return model or None
    name = getattr(model, "model_name", None)
    if not isinstance(name, str) or not name:
        return None
    system = getattr(model, "system", None)
    prefix = system.split(":")[0] if isinstance(system, str) else ""
    # Some models, e.g. a FallbackModel, already name their system in model_name.
    return f"{prefix}:{name}" if prefix and not name.startswith(f"{prefix}:") else name
