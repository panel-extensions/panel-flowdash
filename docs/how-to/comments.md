# Comment on Dashboards, Reports and Answers

People can discuss a dashboard, its report and the answers asked about it in
threads kept with the dashboard. A comment is on the dashboard as a whole, or
on one thing in it: a tile (the same node's block in the report shares its
comments) or an answer in Ask. Threads have replies, `@mentions` and can be
resolved and reopened.

## Read and post comments

In view mode the dashboard bar has a **Comments** button with the
number of open threads. It opens a side drawer listing them, newest first, with
what each is on ("On Revenue by month"). The composer at the bottom posts a
comment on the dashboard. In a window narrower than 800 px, **Comments** is in
the bar's **More actions** menu instead.

To comment on a tile, choose **Comment** in the tile's ⋮ menu. The drawer then
lists only that tile's threads and new comments go there; **Show all** lists
every thread again. A tile with open threads shows a comment icon with their
count in its corner, and the report shows "2 open comments" under the node's
block; both open the tile's threads. An answer card in Ask has **Comment** in
its ⋮ menu.

**Reply** answers in the thread, **Resolve** closes it and **Reopen** opens it
again. Resolved threads are hidden until **Show resolved** is on, and no longer
count on the button, the tile or the report. You can **Edit** and **Delete**
your own comments; deleting the first comment of a thread with replies leaves
"Comment deleted" in its place so the replies keep their context.

Comments are written in Markdown: `**bold**`, `*italic*`, lists, links,
`` `code` `` and code blocks show formatted, while raw HTML is shown as typed
and images are not shown. A comment typed as plain text keeps its line breaks.
**Ctrl+Enter** (**Cmd+Enter** on macOS) posts the comment and **Esc** cancels
a reply or an edit.

Type `@name` to mention someone, or pick them in **Mention**, which offers the
people and groups the app knows from `AuthConfig.user_groups` and the project
file's `permissions.people`. Mentioning a group (`@analysts`) mentions its
members.

## Who may comment

Comments follow the dashboard's sharing:

| | Read | Comment, reply, resolve | Edit and delete | Allow viewers to comment |
| --- | --- | --- | --- | --- |
| Owner and `admin_groups` | Yes | Yes | Own; delete any | Yes |
| People who may edit | Yes | Yes | Own | |
| People who may view | Yes | Only when allowed | Own | |
| Anyone else | | | | |

People who may only view a dashboard read its comments. To let them comment
too, its owner (or an admin) turns on **Viewers can comment** in the drawer.
`FlowDashApp(comment_viewers=True)` makes that the default for every dashboard
whose owner has not chosen. A chat is private to its owner, so only they see
its comments. `FlowDashApp(comments=False)` turns comments off.

## Where comments are kept

Comments are stored by the asset store beside each asset, never inside the
saved dashboard, so saving a dashboard never conflicts with someone commenting
on it, and exporting a dashboard leaves its comments out. `AssetStore` keeps
them in an `asset_comments` table it adds to existing databases on open,
`JSONFolderAssetStore` keeps one JSON file per dashboard in a `.comments` folder
inside the dashboards folder, and `MemoryAssetStore` in memory. Deleting a
dashboard deletes its comments. A custom store keeps them by implementing
`load_comments`, `update_comments` (one atomic read and write) and
`delete_comments`, see [Persist Dashboards](persist-dashboards.md); without them
comments last as long as the server process. A read-only store, such as
`JSONFolderAssetStore(path, read_only=True)`, shows the comments already there
but takes no new ones.

## Audit and notifications

Each comment posted, replied, edited, deleted, resolved or reopened, and each
change to **Viewers can comment**, is a `"comment"` entry in the
[audit log](../trust/audit-log.md): the person, the dashboard, the action, the
comment and thread ids, the tile or answer it is on and whom it mentions. The
log never holds a comment's text.

FlowDash sends no email or chat messages itself. Set
[`comment_hook`](../reference/generated/app-parameters.md#comment_hook) to be
told of each change. In this example, supply your own `send_mail` function:

```python
import threading

from panel_flowdash import AssetStore
from panel_flowdash.app import FlowDashApp


def notify(event):
    # event["action"]: "add", "reply", "edit", "resolve" or "reopen"
    # event["asset"]: {"id", "title", "kind"}; event["comment"]: the comment as a dict
    # event["person"]: who acted; event["recipients"]: whom to tell
    threading.Thread(target=send_mail, args=(event,), daemon=True).start()

app = FlowDashApp(
    project_dir="my_project", store=AssetStore("my_project/assets.db"), comment_hook=notify
)
```

The recipients are the people mentioned (and the members of mentioned groups),
the thread's participants for a reply, the dashboard's owner for a new thread
and the thread's author when it is resolved or reopened. The person who acted
is left out, and so is anyone who may not open the dashboard as far as
`user_groups` tells; people whose groups come only from sign-in claims are
checked without them. Editing a comment tells only the people it newly
mentions. The hook runs in the session that made the change, so hand slow work
to a thread or queue; an exception in it is logged and the comment is kept.

From Python, `panel_flowdash.comments.Comments` does the same for one person
without the UI:

```python
from panel_flowdash import MemoryAssetStore
from panel_flowdash.auth import Identity
from panel_flowdash.comments import Comments, Rights

store = MemoryAssetStore()
asset_id = store.create_asset("ana", "Sales").asset_id
comments = Comments(store, Identity(user="ana"), rights=lambda model: Rights(view=True, edit=True))
thread = comments.add(asset_id, "Is Q3 net of returns?")
comments.add(asset_id, "Yes", reply_to=thread.id)
comments.resolve(asset_id, thread.id)
```
