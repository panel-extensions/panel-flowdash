# Import Web Tables

Use **Web table** to keep a copy of a public table in a dashboard. A saved
dashboard opens without contacting the site, even if an admin has since
turned web access off.

## Pick a table

1. In Dataflow, add **Web table** (`Sources/WebTable`) and select the node.
2. In the inspector, paste a public page or data file URL. If your project
   has a search provider, you can instead enter search terms such as
   `annual streamflow by basin`. Choose **Find tables**.
3. Compare the first five rows, source URL and dimensions of the results,
   then choose **Use table**. Connect the **Table** output to a view or
   transform and save the dashboard.

You can also ask the assistant to find a table while editing a dashboard or
report. It can add a result from the current request without fetching the
page again. The step shows which table it chose and where it came from. For
nodes it added, **How was this made?** includes the URL and retrieval time.
Check the site's licence before sharing the data. A licence hint from a page
isn't permission to redistribute its downloads.

To update a snapshot, choose **Refresh from the web**. Check the preview and
row counts or column changes before choosing **Replace snapshot**. A changed
row counts as one removal and one addition. If the original table's position
or caption changed, find it again rather than refreshing. The dashboard's
regular refresh doesn't visit the site.

## Enable web access

Install `python -m pip install 'panel-flowdash[web]'` on the server. In
**Admin > AI > Web tables**, choose a provider and save the settings. The
default is `off`. Choose `url` for direct links without a search API. For
Brave or Tavily, set `BRAVE_SEARCH_API_KEY` or `TAVILY_API_KEY` in the server
environment. Admin shows only whether a key is set. Never put keys in URLs,
queries or `flowdash.yaml`.

For example, to search with Brave but import only from one domain and its
subdomains, put this in `flowdash.yaml`:

```yaml
ai:
  web_tables:
    provider: brave
    monthly_limit: 100
    allow: [example.org]
    deny: [private.example.org]
```

An empty `allow` permits all public hosts except those in `deny`. The lists
apply to downloads, including linked files and redirects. Search terms go to
the configured provider. Each search and each direct URL, including a failed
attempt, counts toward the project's monthly limit in the usage ledger (UTC).
Refreshing a saved table doesn't. To use your own search function,
set `provider: custom` and pass `web_table_search` to `FlowDashApp`: the
callable takes `(query, count)` and returns an iterable of URLs.

Only editors allowed to place `Sources/WebTable` can search. The assistant
asks before each search, showing the search terms or URL it would send, since
a request can carry what it read out to another site. Include `Sources/WebTable`
in `agent_sensitive_components` to require approval for its imports too.
Restrict outbound access at the network level as well.

## Supported data

FlowDash reads static HTML tables with headers and follows links to CSV,
TSV, XLSX (first sheet), flat JSON and Parquet data. It skips navigation and
layout tables, doesn't run JavaScript and doesn't read PDFs. Results rank by
matches in headings, captions and column names, table size and numeric
content. Review inferred dates, numbers and units before using them.

Downloads use HTTP or HTTPS on standard ports, respect `robots.txt` and
must fit in 4 MB uncompressed. Each snapshot holds at most 250,000 cells
and 256 columns. A site that requires sign-in or only serves compressed
responses won't work.
