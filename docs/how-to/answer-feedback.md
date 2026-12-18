# Review Feedback on Answers

People rate the answers they get in a chat, and admins review the ratings
and turn the reviewed ones into eval cases. Nothing needs turning on: every
chat's answer cards have the rating buttons, and Admin lists the ratings.

---

## 1. Rating an answer

Each answer card in a chat has three buttons in its footer:

| Button | Rating | Stored as |
|---|---|---|
| Thumbs up | Helpful | `up` |
| Thumbs down | Not helpful | `down` |
| Flag, "This was wrong" | Wrong, with an optional note on what was wrong | `wrong` |

Helpful and Not helpful are stored at once; "This was wrong" asks for the
note first. Pressing the chosen rating again takes it back, and rating an
answer again replaces its rating. Only the chat's owner can rate its
answers: chats are private, and a chat open read-only shows no buttons.
Answers in Explore beside a dashboard are not kept after the session, so
they have no rating buttons.

A rating is stored on the chat itself, in its settings under
`answer_feedback`, by run and answer node. With it go the question, the
answer's title, its caption ("13 rows · from turbines · line chart") and
its SQL, so an admin can review it without opening the chat, which only its
owner can. Older chats have no such setting; the stored format does not
change.

## 2. Reviewing the ratings

Admin, Feedback lists every chat's ratings, newest first: when, the question
and the answer, the rating, the note, who gave it and the chat with its
owner. The Status filter shows the ratings still to review by default; the
Rating filter keeps one kind. Turning on a row's Reviewed switch marks it
reviewed and records who did and when. An admin who owns the chat can open
it from the row.

Rating, reviewing and exporting are each a Feedback entry in the audit log
(Admin, Audit), with the rating and the note.

## 3. Exporting eval cases

Export reviewed as eval cases downloads `flowdash_feedback.yaml`, a dataset
in the file format `pydantic_evals.Dataset.from_file` reads, with one case
per reviewed rating:

```yaml
# 2 answers reviewed in FlowDash, exported 2026-12-06T17:16:32+00:00.
name: flowdash_feedback
cases:
# Helpful, by ada on 2026-12-05, in chat Sales
# No fixture: set inputs.fixture to the data this chat used.
- name: what_is_the_total_amount_overall_9f9e62
  inputs:
    prompts:
    - What is the total amount overall?
  metadata:
    gold_sql: SELECT SUM(amount) FROM sales
# Wrong, by ada on 2026-12-05, in chat Sales
# Note: B is missing
# Write the expected answer from the note before running this case.
# No fixture: set inputs.fixture to the data this chat used.
- name: by_category_1a82cc
  inputs:
    prompts:
    - By category?
```

The `inputs` and `metadata` keys are those of Lumen's eval suite (its
`Inputs` and `Expected`), so the file loads as
`Dataset[Inputs, Output, Expected].from_file("flowdash_feedback.yaml")`. A
helpful answer's SQL becomes its `gold_sql`, whose rows a run must give. A
wrong answer has no expectations of its own: write them from the note, the
rating and the note being comments above the case. Without a host hook
naming the fixture (see below), Lumen would run a case on its default
`sales` fixture, so each case without one says so in a comment.

## 4. Attaching the host's context

`FlowDashApp.feedback_context` is called as each rating is stored, with the
rating, the note, the question, the answer's title, summary and SQL, and the
chat, run and node. The mapping it returns is stored with the rating, and
its `inputs` and `expected` mappings are merged into the exported case, so a
host can name the fixture to run on or what the answer should contain:

```python
from panel_flowdash import AssetStore
from panel_flowdash.app import FlowDashApp


def feedback_context(rating):
    return {
        "inputs": {"fixture": "sales"},
        "expected": {"sql_contains": ["SUM(amount)"]} if rating["rating"] == "up" else {},
        "tables": ["sales"],
    }

app = FlowDashApp(
    project_dir="my_project", store=AssetStore("my_project/assets.db"), feedback_context=feedback_context
)
```

It runs as the rating is stored, so keep it quick. A hook that fails is
logged, and the rating is stored without its context.
