# I14Y Harvester - Municipalities

Publishes the Swiss municipalities as two code list concepts on I14Y (publisher `CH1`), from the BFS "Applikation der Schweizer Gemeinden" REST API. Part of the metadata.swiss projects. It runs via GitHub Actions on DEV, ABN and PROD.

- `DV_GDE_SNAP`: one version (`YYYY.Q.0`) per quarter with changes since 01.01.2000. Entry code is the BFS number. Only the newest version is `Recorded`; older ones are `Superseded`.
- `DV_GDE_HIST`: one version `1.0.0` with every historical municipality code (5 digits) since 2000 and its validity.

Municipalities only. The BFS answers and the open points for the business review are in [docs/agent/bfs-provisional-assumptions.md](docs/agent/bfs-provisional-assumptions.md).

**Gates:** DEV publishes. ABN does a dry run until the repository variable `ABN_PUBLISH_ENABLED` is `true`. PROD does a dry run until `PROD_PUBLISH_ENABLED` is `true`.

## Layout

```
.github/workflows/   municipalities_DEV.yml, municipalities_ABN.yml, municipalities_PROD.yml
src/
  config.py          URLs, identifiers, env flags, provisional values
  common.py          I14Y token handling and concept API calls
  source.py          fetch and parse the BFS snapshots and mutations (the only source-specific module)
  schedule.py        snapshot dates, versions, date parsing
  mappings.py        source records -> I14Y concept payloads and entries
  series.py          which snapshot versions to create, and how to finalise older ones
  harvester.py       run flow
tests/               pytest suite
docs/agent/          background for agents and maintainers
```

## Run flow

1. List the versions of both concepts on I14Y.
2. Fetch the quarterly snapshots (1 Jan, 1 Apr, 1 Jul, 1 Oct) from 01.01.2000 up to today. `UNTIL_DATE` limits only which snapshot versions are created.
3. Snapshot concept: a quarter has changes if its municipality list differs from the previous quarter's (the first quarter always counts). For each such quarter without a public version, oldest first: create the concept, add the entries, set `Recorded` and `Public`. Every new version is validated before the first write. The run stops without writing a version if a quarter has a non-public version, if a new version would follow a locked one, or if the municipality count changes by more than 10% from the previous quarter.
4. Reconcile (also after a failure): each public version that has a successor gets `validTo` = the day before the successor's date and status `Superseded`, then is locked. The newest version stays open, `Recorded` and unlocked.
5. Historical concept: create it if missing; if its entries differ from the source, delete them all and post the full list. Always built from all snapshots up to today, never locked. Not synced if any quarter's municipality count changes by more than 10%.
6. Log created, skipped and failed; exit 1 on any failure.

The pipeline never unlocks a concept (our client is not allowed to). Existing `DV_KT_BEZ_GDE_SNAP` concepts are never touched.

A dry run reads from I14Y but does not write. It writes to `output/`:

- `<version>.json`: payload and entries of each new snapshot version.
- `reconcile.json`: planned actions (`actions`) and problems (`problems`).
- `DV_GDE_HIST.json`: the historical concept, its entries and whether a rebuild would happen.

`harvest_log.txt` and `output/` are uploaded as workflow artifacts.

## Triggers

- Quarterly on the 1st of Jan, Apr, Jul and Oct (03:00 UTC).
- Manually via `workflow_dispatch` with `until_date` (`DD.MM.YYYY`; empty means catch up to today) and `dry_run`. `until_date` limits only the snapshot series, which is useful to load the history in stages.
- A monthly keep-alive run only re-enables the workflow, since GitHub disables scheduled workflows after 60 days without repository activity.

## Configuration

Repository variables:

- `I14Y_RESPONSIBLE_EMAIL_DEV`, `I14Y_RESPONSIBLE_EMAIL_ABN`, `I14Y_RESPONSIBLE_EMAIL_PROD`: responsible person set on each concept in that environment, passed to the harvester as `I14Y_RESPONSIBLE_EMAIL`. The person must be registered in that environment. Required unless the run is a dry run.
- `ABN_PUBLISH_ENABLED`, `PROD_PUBLISH_ENABLED`: set to `true` to let that environment publish.

Secrets: `CLIENT_ID_DEV`, `CLIENT_SECRET_DEV`, `CLIENT_ID_ABN`, `CLIENT_SECRET_ABN`, `CLIENT_ID_PROD`, `CLIENT_SECRET_PROD`.

## Local run and tests

```
pip install -r requirements.txt
CLIENT_KEY=... CLIENT_SECRET=... GET_TOKEN_URL=... API_BASE_URL=... I14Y_RESPONSIBLE_EMAIL=... python src/harvester.py
```

Optional: `DRY_RUN=true`, `UNTIL_DATE=DD.MM.YYYY`, `I14Y_SEND_TENANT=true` (DEV only; its API expects a `tenant` on concepts, ABN and PROD do not).

```
pip install -r requirements-dev.txt
pytest
```
