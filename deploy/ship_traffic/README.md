# Deploying the ship traffic example

The Cloud Run service `ships` in the GCP project `lumen-517700` (region europe-west4,
https://ships-337882402729.europe-west4.run.app) serves `examples/ship_traffic` with the full
March 2024 month (231,990,842 AIS positions), Google sign-in for invited people only, Ask on
OpenRouter, and its state in SQLite, which Litestream replicates to a Cloud Storage bucket.
`~/handoff/flowdash-wave3/deploy-ships.sh` creates what is missing, builds the image on Cloud
Build and deploys it.

The image runs `flowdash serve` on the example as `entrypoint.sh` sets it up. panel-flowdash and
the example's code, dashboards and committed tables come from the panel-flowdash commit in
`sources.env`; the 78 packages from PyPI (Panel 1.12.0, panel-material-ui 0.18.0, Param 2.6.0,
Bokeh 3.10.2, panel-reactflow 0.6.3, datashader-rs 0.2.0, DuckDB 2.0.1 among them) are pinned
with hashes in `requirements.lock`. The map's DatashaderLayer loads the datashader-js deck.gl
bundle with the WASM backend (`datashader-deckgl-wasm.min.mjs`), built from datashader-web's
main (`DATASHADER_SHA`) in the image's `bundle` stage; nothing of datashader-web is published.
Litestream 0.5.20 comes from its official image, pinned by digest. No key or secret is baked
in: everything comes from the environment.

The month of positions (30 Parquet files, 1.3 GB) is baked into the image rather than read from
a Cloud Storage volume: DuckDB reads the files' row groups at random while people brush the
map, which is fast on the container's disk and slow over Cloud Storage FUSE, and an image of
this size still starts in reasonable time (see Measurements). The Dockerfile checks the files
against `data.sha256`.

## Measurements

Measured on 22 December 2026 with image `20082993` on Cloud Run (8 vCPU, 32 GiB):

| | |
|---|---|
| Image | 1.70 GB compressed in Artifact Registry; 2.32 GB unpacked (Python environment 750 MB, the month's Parquet 1.4 GB, the DatashaderLayer bundle 0.9 MB) |
| Cloud Build | about 4 minutes on `E2_HIGHCPU_8`, plus uploading the 1.4 GB source (1 to 13 minutes, depending on the uplink) |
| Cold start | 19 to 30 s from instance start to `/liveness` (Cloud Storage mount about 3 s, restoring the replica and `init_state.py` most of the rest) |
| National map | 45 to 60 s to the first frame of the month (231,990,842 positions) in each new session, which loads its own copy of the columns and spatial index; 6 s locally for four days (30.7M) |
| Memory | about 0.3 GiB idle; about 23 GiB (72 %) with two sessions loading the national map at once, so roughly 11 GiB a session. Two such sessions killed a 16 GiB instance, and a third at once would not fit in 32 GiB |

## Build

The month isn't in git. Copy (or clone) the files `examples/ship_traffic/_data/fetch_data.py`
writes into `examples/ship_traffic/_data/full/` first, then from the repository root:

```bash
docker build -f deploy/ship_traffic/Dockerfile -t ships .     # this machine's arch
```

Cloud Run runs linux/amd64 only, and building that on an Apple Silicon Mac goes through QEMU,
so the image for it is built on Cloud Build, which uploads the deploy files and the month
(about 1.3 GB, `.gcloudignore`) and pushes to Artifact Registry:

```bash
gcloud builds submit --project lumen-517700 --region europe-west4 \
    --config deploy/ship_traffic/cloudbuild.yaml --ignore-file deploy/ship_traffic/.gcloudignore \
    --substitutions _REGION=europe-west4,_REPOSITORY=ships,_TAG=$(git rev-parse --short HEAD) .
```

To move to newer commits or releases, edit `sources.env` or `requirements.in` and run
`deploy/ship_traffic/lock.sh` (needs uv and git): it resolves panel-flowdash's dependencies at
that commit with its `points`, `agent`, `sql` and `secrets` extras, each at its newest release
within `requirements.in`, and rewrites both lock files.

## Run locally

```bash
docker run --rm -p 8091:8080 -e SHIPS_ALLOW_WEBSOCKET_ORIGIN=localhost:8091 -e OPENROUTER_API_KEY ships
```

and open http://localhost:8091. `SHIPS_ALLOW_WEBSOCKET_ORIGIN` names the host[:port] the
browser opens the app on (comma-separated for several); Bokeh refuses websockets from any other
origin. `-e NAME` without a value passes the variable through from your shell without writing
it anywhere. Without further settings there is no sign-in and the state lives in the container.
The full month needs about 7 GB of memory with one visitor; a Docker VM with less can run on a
few of the days by mounting them over the month and setting `SHIPS_EXPECT_POSITIONS` for the
smoke test:

```bash
docker run --rm -p 8091:8080 -e SHIPS_ALLOW_WEBSOCKET_ORIGIN=localhost:8091 \
    -v $PWD/some-days:/days:ro -e SHIP_TRAFFIC_DATA=/days ships
```

With Google sign-in and the state replicated to a local directory, as on Cloud Run but with a
`file://` replica, reading the secrets from Secret Manager into the shell only (the OAuth
client lists http://localhost:8091/login as a redirect):

```bash
sec() { gcloud secrets versions access latest --secret="$1" --project lumen-517700; }
export PANEL_OAUTH_KEY=$(sec ships-oauth-client-id) PANEL_OAUTH_SECRET=$(sec ships-oauth-client-secret) \
    PANEL_COOKIE_SECRET=$(sec ships-cookie-secret) PANEL_OAUTH_ENCRYPTION=$(sec ships-oauth-encryption-key)
mkdir -p /tmp/ships/replica && chmod 777 /tmp/ships/replica
docker run --rm -p 8091:8080 -e SHIPS_ALLOW_WEBSOCKET_ORIGIN=localhost:8091 -e OPENROUTER_API_KEY \
    -e PANEL_OAUTH_KEY -e PANEL_OAUTH_SECRET -e PANEL_COOKIE_SECRET -e PANEL_OAUTH_ENCRYPTION \
    -e PANEL_OAUTH_PROVIDER=google -e PANEL_OAUTH_REDIRECT_URI=http://localhost:8091/login \
    -e FLOWDASH_ADMINS=philipp.jfr@gmail.com -e SHIPS_SEED_OWNER=philipp.jfr@gmail.com \
    -e SHIPS_STATE_DIR=/state -e LITESTREAM_REPLICA_URL=file:///replica -v /tmp/ships/replica:/replica \
    ships
```

`test_smoke.py` checks a running container in Chromium: `/liveness`, the redirect to Google's
sign-in when sign-in is on, the home page, the national map with the month's position count and
the DatashaderLayer's canvas (which only appears once the browser has loaded the bundle), the
Baltimore report and one Ask question (`SHIPS_SKIP_ASK=1` leaves it out):

```bash
SHIPS_URL=http://localhost:8091 pytest deploy/ship_traffic/test_smoke.py --timeout 900
```

Behind sign-in it can't go through Google. Set `SHIPS_SIGNED_IN_AS` to an admin's email with
`PANEL_COOKIE_SECRET` and `PANEL_OAUTH_ENCRYPTION` in the environment (as above) and it signs
the browser's session cookies itself, as Panel does after a sign-in.

## Configuration

| Variable | Default in the image | What |
| --- | --- | --- |
| `PORT` | `8080` | Port to listen on (Cloud Run sets it) |
| `SHIPS_ALLOW_WEBSOCKET_ORIGIN` | unset (`localhost:$PORT`) | Hosts browsers may open the app from |
| `SHIPS_STATE_DIR` | unset (the project directory) | Where the SQLite databases go, see State |
| `SHIPS_FILES_DIR` | `$SHIPS_STATE_DIR` | Where the project file and `.flowdash/` go, see State |
| `LITESTREAM_REPLICA_URL` | unset | Restore and replicate the databases there (`gs://...`, `file://...`) |
| `OPENROUTER_API_KEY` | unset | Ask and the assistant; without it everything else works |
| `PANEL_OAUTH_PROVIDER` | unset | `google` turns on sign-in |
| `PANEL_OAUTH_REDIRECT_URI` | unset | `https://<host>/login`, as listed in the OAuth client |
| `PANEL_OAUTH_KEY`, `PANEL_OAUTH_SECRET` | unset | The OAuth client's ID and secret |
| `PANEL_COOKIE_SECRET` | unset | Signs the login cookies |
| `PANEL_OAUTH_ENCRYPTION` | unset | Fernet key encrypting the tokens in the cookies |
| `FLOWDASH_ADMINS` | unset | Comma-separated emails of admins who always get in, whatever the project file says |
| `SHIPS_SEED_OWNER` | unset (the container's user) | Who owns the four dashboards seeded into a new `assets.db` |
| `SHIP_TRAFFIC_DATA` | the baked-in month | Directory of `positions-*.parquet` files the maps read |
| `FLOWDASH_DATASHADER_BUNDLE` | the baked-in bundle | The DatashaderLayer's browser module |
| `FLOWDASH_DATASHADER_MAX_BYTES` | `20e9` | The memory cap for all point maps together; sessions with the same map share one copy of the month (about 10 GB), so this leaves room for a second, differently filtered one |

The server trusts Cloud Run's `X-Forwarded-*` headers (`--use-xheaders`) and answers
`/liveness` once it is up. The sign-in secrets are read from the environment only.

## State

The app writes two SQLite databases: `assets.db` (the dashboards, reports and chats, seeded
with the example's four dashboards) and `flowdash.db` (FlowDash's usage ledger, which enforces
the monthly model limits, its audit log, the user directory with the invites, and OAuth tokens
for MCP servers). With `SHIPS_STATE_DIR` set both go there, in WAL mode. The plain files go to
`SHIPS_FILES_DIR`: the project file `flowdash.yaml` (seeded from this directory's copy; the
admin view edits it) and `.flowdash/` (scheduled reports).

When `LITESTREAM_REPLICA_URL` is set, every instance replicates to a directory of its own under
it, `<start time>-<random>/` (`replica.py`). On start the entrypoint restores both databases
from the newest directory, falling back to older ones if a restore fails, then `init_state.py`
moves aside any database that fails `PRAGMA integrity_check` (as `<name>.bad-<time>`), seeds
and creates whatever is missing, and the app runs under `litestream replicate`, which ships
every change within a second. On SIGTERM Litestream stops the app and syncs before it exits.
`replica.py prune` keeps the four newest directories and any written to in the last week.

Litestream 0.5 has no generations: two instances writing one replica interleave their
transaction ids and leave it unrestorable. That happened on 22 December, when a deploy
started the new revision while the old one still served open tabs, both replicating to the
same path; the next instance restored a malformed `flowdash.db` and crash-looped. A kill -9
alone leaves the replica restorable (tested locally, five kills mid-writes), and
`init_state.py` runs before Litestream starts, never next to it.

On Cloud Run the databases live on the instance's in-memory disk and are replicated to
`gs://lumen-517700-ships-state/replicas/`; the plain files live in `files/` of the same bucket,
mounted with Cloud Storage FUSE. SQLite never goes on the FUSE mount: its locking and
write-ahead log don't work there.

- Keep to one instance. During a deploy the old revision's instance can keep serving open
  tabs while the new one starts; what people change there after the new one has restored is
  not carried over.
- `flowdash.yaml` is seeded into the bucket the first time and edited there afterwards, so later
  changes to this directory's copy only reach the deployment after deleting
  `gs://lumen-517700-ships-state/files/flowdash.yaml` (or editing it in the admin view).

## Access

Visitors sign in with Google and FlowDash knows them as `auth:<email>`. `flowdash.yaml` makes
`auth:philipp.jfr@gmail.com` an admin and Cloud Run sets `FLOWDASH_ADMINS` to the same address
so an edit in the admin view can't lock him out. Its `users` section sets `access: invited`:
only admins and the people an admin invites in Admin > Users get in; anyone else sees a "not
invited" page. The OAuth client (`ships-oauth-client-id` and `ships-oauth-client-secret`) lists
https://ships-337882402729.europe-west4.run.app/login and http://localhost:8091/login as its
redirect URIs; a custom domain later means adding its `https://<domain>/login` to the client and
changing `PANEL_OAUTH_REDIRECT_URI` and `SHIPS_ALLOW_WEBSOCKET_ORIGIN`.

With sign-in on, a person edits and asks about only the dashboards they own, so Cloud Run
sets `SHIPS_SEED_OWNER=philipp.jfr@gmail.com` and the seeded dashboards are his; everyone else
views them. The Dockerfile adds `home = "explore"` to the example's `__init__.py`, so Home opens
on Ask (with Browse a click away) and everyone who gets in can ask questions in chats of their
own. Remove that line to open Home on Browse.

Ask and the assistant offer Luna (the default, `openrouter:openai/gpt-6-luna`, $10 a month) and
Sol (`openrouter:openai/gpt-6.2-sol`, $2 a month). The OpenRouter key is LUAD's
(`luad-openrouter-api-key`), so its credit limit caps both deployments together.

## Cloud Run

`deploy-ships.sh` runs, idempotently: the Artifact Registry repository `ships`; the bucket
`gs://lumen-517700-ships-state` (uniform access, public access prevention, versioning, old
versions deleted after 30 days); the service account `ships-run` with
`roles/secretmanager.secretAccessor` on the four `ships-*` secrets and `luad-openrouter-api-key`
and `roles/storage.objectAdmin` on the bucket, nothing else; the Cloud Build; then

```bash
gcloud run deploy ships --project lumen-517700 --region europe-west4 \
    --image europe-west4-docker.pkg.dev/lumen-517700/ships/ships:TAG \
    --service-account ships-run@lumen-517700.iam.gserviceaccount.com --execution-environment gen2 \
    --cpu 8 --memory 32Gi --no-cpu-throttling --cpu-boost \
    --startup-probe httpGet.path=/liveness,httpGet.port=8080,initialDelaySeconds=0,periodSeconds=2,timeoutSeconds=2,failureThreshold=90 \
    --min-instances 0 --max-instances 1 --concurrency 80 --session-affinity --timeout 3600 \
    --allow-unauthenticated \
    --set-secrets PANEL_OAUTH_KEY=ships-oauth-client-id:latest,PANEL_OAUTH_SECRET=ships-oauth-client-secret:latest,PANEL_COOKIE_SECRET=ships-cookie-secret:latest,PANEL_OAUTH_ENCRYPTION=ships-oauth-encryption-key:latest,OPENROUTER_API_KEY=luad-openrouter-api-key:latest \
    --set-env-vars '^;^PANEL_OAUTH_PROVIDER=google;PANEL_OAUTH_REDIRECT_URI=https://ships-337882402729.europe-west4.run.app/login;SHIPS_ALLOW_WEBSOCKET_ORIGIN=ships-337882402729.europe-west4.run.app;FLOWDASH_ADMINS=philipp.jfr@gmail.com;SHIPS_SEED_OWNER=philipp.jfr@gmail.com;SHIPS_STATE_DIR=/state;SHIPS_FILES_DIR=/mnt/files;LITESTREAM_REPLICA_URL=gs://lumen-517700-ships-state/replicas' \
    --add-volume 'name=files,type=cloud-storage,bucket=lumen-517700-ships-state,mount-options=only-dir=files;uid=1000;gid=1000' \
    --add-volume-mount volume=files,mount-path=/mnt/files
gcloud run services update-traffic ships --project lumen-517700 --region europe-west4 --to-revisions REVISION=100
```

Traffic is pinned to a named revision, so `NO_TRAFFIC=1 deploy-ships.sh` deploys a revision
tagged `next` (https://next---ships-337882402729.europe-west4.run.app) to try before moving
traffic to it. It restores from the live revision's replica and then writes its own, so what
people change in either one is not seen by the other.

- `--allow-unauthenticated` lets browsers reach the app, which then asks them to sign in with
  Google; Cloud Run's own IAM check would need a Google identity token no browser sends.
- `--min-instances 0` scales to zero when nobody is connected. An open tab holds a websocket,
  which keeps the instance up; Cloud Run stops it about 15 minutes after the last one closes.
  For a demo, `gcloud run services update ships --min-instances 1` keeps it warm, and
  `--min-instances 0` afterwards.
- `--max-instances 1`: the state is one instance's SQLite databases, see State.
- 32 GiB, and so 8 vCPU, Cloud Run's minimum for it: every session that opens a national map
  loads its own copy of the month's columns and spatial index, see Measurements. Two such
  sessions at once killed a 16 GiB instance.
- The startup probe holds traffic until `/liveness` answers, so a request never reaches a
  starting instance.
- `--no-cpu-throttling` (instance-based billing) keeps CPU for Bokeh and the aggregation
  between requests and for Litestream's syncs after the last tab closes.
- `--timeout 3600`: Cloud Run closes a websocket after at most 60 minutes. The browser then
  reconnects to a new session and the page reloads.
- `gen2` for the Cloud Storage volume; `uid=1000;gid=1000` lets the app's user write to it.

## Costs

Cloud Run bills the instance (instance-based billing, `--no-cpu-throttling`) while it is up:
from the first visit until about 15 minutes after the last tab closes. In europe-west4 (tier 1)
8 vCPU and 32 GiB cost 8 × $0.0648 + 32 × $0.0072 = **about $0.75 an hour**, so an hour-long
demo costs about $0.95 with the idle tail. With nobody connected it scales to zero and costs
nothing. `--min-instances 1` would cost about $540 a month.

Besides that: Artifact Registry about $0.17 a month per 1.7 GB image (delete old tags), Cloud
Build about $0.07 a build, the bucket a few cents. Ask spends OpenRouter credit on LUAD's key,
capped by the model limits in `flowdash.yaml` ($10 a month on Luna, $2 on Sol).
