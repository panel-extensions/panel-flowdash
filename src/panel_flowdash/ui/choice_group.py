"""A single-choice list of options with a title and a description each, as an ARIA radio group."""

from __future__ import annotations

import param
from panel.custom import JSComponent


class ChoiceGroup(JSComponent):
    """Pick one of ``items``, each ``{"label": ..., "description": ..., "icon": ...}``.

    It is a ``radiogroup`` labelled ``label`` whose options are ``radio``
    elements with ``aria-checked``, reached with one Tab stop: the arrow keys
    move between the options and choose, Home and End go to the first and the
    last, and Enter or Space chooses the focused option.
    """

    items = param.List(
        default=[], doc="The options: dicts with a label, a description and an icon."
    )

    index = param.Integer(default=0, bounds=(0, None), doc="The index of the chosen option.")

    label = param.String(default="", doc="The accessible name of the group.")

    _esm = "choice_group.js"

    _stylesheets = [  # noqa: RUF012
        """
:host { display: block; width: 100%; }
.mi {
  font-family: 'Material Icons'; font-weight: normal; font-style: normal; font-size: 1.25rem;
  line-height: 1; letter-spacing: normal; text-transform: none; white-space: nowrap;
  -webkit-font-smoothing: antialiased; font-feature-settings: 'liga';
}
.group { display: flex; flex-direction: column; gap: 2px; }
.option {
  display: flex; gap: var(--fd-space-4, 12px); align-items: flex-start; cursor: pointer;
  padding: var(--fd-space-4, 12px); border-radius: var(--fd-radius-sm, 4px); border-left: 3px solid transparent;
  color: var(--mui-palette-text-primary);
}
.option:hover { background: var(--mui-palette-action-hover); }
.option.checked {
  background: var(--mui-palette-action-selected, rgba(0, 114, 181, 0.12));
  border-left-color: var(--mui-palette-primary-main);
}
.option:focus { outline: none; }
.option:focus-visible {
  outline: 2px solid var(--mui-palette-primary-main);
  outline-offset: -2px;
}
.option .mi { margin-top: var(--fd-space-1, 2px); color: var(--mui-palette-text-secondary); }
.option.checked .mi { color: var(--mui-palette-primary-main); }
.text { display: flex; flex-direction: column; min-width: 0; }
.title {
  font-size: var(--fd-title-sm, 1rem); line-height: var(--fd-title-sm-line, 24px); font-weight: 500;
}
.description {
  font-size: var(--fd-text-md, 0.8125rem); line-height: var(--fd-text-md-line, 20px);
  color: var(--mui-palette-text-secondary);
}
"""
    ]
