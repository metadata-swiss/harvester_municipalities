# BFS answers and open points

BFS answered the open questions on 2026-12-04. The answers are quick ones, to be validated by the business on DEV. Read this file before changing the identifiers, the versioning or the locking, or when the business review comes back.

The provisional values are in `src/config.py` (the block marked `Provisional`) and the texts in `src/mappings.py`.

## Answers

Answered 2026-12-04, validated by the business on DEV (pending).

| Q | Answer | In the pipeline |
|---|---|---|
| 1 | Only municipalities | Flat list, no root, no parents. |
| 2 | One name in DE/FR/IT | Source `Name` in `de`, `fr`, `it`. The source has no translated names. |
| 3 | Keep CODE_HISTORY, EXT_RESOURCE | Snapshot entries carry exactly these two. |
| 4 | No code formatting | Code is the BFS number as given. |
| 5 | Quarterly | 1 Jan, 1 Apr, 1 Jul, 1 Oct (`SNAPSHOT_MONTHS`). |
| 6 | Back to 2000; no version without mutations | `CATCH_UP_START` is 01.01.2000. A quarter whose municipality list equals the previous quarter's gets no version. |
| 7 | Do not change existing published objects | New identifiers. The old `DV_KT_BEZ_GDE_SNAP` series is never listed or touched. |
| 8 | Only the last is Recorded, the others "Replaced" | I14Y has no "Replaced". Older versions get `Superseded`. |
| - | Historical list | Concept `DV_GDE_HIST`, version `1.0.0`, one entry per historical code (5 digits) since 2000 with its validity. |

The snapshot concept is `DV_GDE_SNAP`, versions `YYYY.Q.0`.

## Locking

Only final versions are locked. A snapshot version is final once its `validTo` is set and its status is `Superseded`. The newest snapshot version and the historical concept stay unlocked.

Why: our client cannot unlock (403 "No authorization to unlock the resource"; tested on DEV 2026-12-07). A locked concept refuses entry changes and deletion, but still accepts a status change. An unlocked Public concept accepts the `validTo` update, deleting and re-adding entries, and `Superseded`. Re-posting an existing code gives 400, and the JSON import gives 405 unless the concept is empty, so the historical list is rebuilt by deleting all entries and posting them again. A Public concept can only be deleted after it is set to Internal.

The pipeline never unlocks. Cost: anyone with CH1 edit rights on I14Y can edit the newest snapshot and the historical list.

## Manual repair

If a locked version has a wrong `validTo` or status, the run logs an error with the concept id. Every following run fails (exit 1) until the version is repaired in I14Y:

- Wrong status only: set it to `Superseded`. A locked concept accepts a status change (tested on DEV), so no unlock is needed.
- Wrong `validTo`: someone with unlock rights unlocks the version and corrects `validTo`. Locking it again is optional; the next run locks it.

The historical concept, if locked by hand, is also logged as a failure when it differs from the source. If its entries still differ after a rebuild, the run logs an error and fails.

## Records valid only between two quarters

A record whose whole validity falls between two quarter dates appears in no quarterly snapshot. Such records exist: Verzasca, historical code 16072, was valid only on 17.10.2020. The snapshot series leaves them out by design. The historical concept includes them. Each run fetches the BFS mutations list (its `mutations` endpoint) up to the newest quarter. For each code that a mutation created and no quarterly snapshot shows, the run also fetches the snapshot on that mutation's date. The mutation date is the code's first valid day, which held for every mutation since 2000 when checked on 2026-12-07. If a created code is still missing after that, the historical concept is not synced and the run exits 1.

## Failures that stop the snapshot run

Nothing is created in such a run, and it exits 1. Versions that are already public are still finalised.

- A non-public version for a quarter (for example from a half-finished run). Clean it up in I14Y; the next run continues.
- `LockedGapError`: a missing quarter would be created after a locked version, which would then keep a wrong `validTo`. Resolve it manually: someone with unlock rights unlocks the earlier version, and the next run fills the gap and locks it again.
- A snapshot that fails validation, including a municipality count that changes by more than 10% (`MAX_LIST_CHANGE_RATIO`) from the previous quarter. Check the source; the historical concept is not synced in this case either. The historical concept is also skipped, with exit 1, when a quarter outside the run's new versions (beyond `UNTIL_DATE`, or already public) fails the 10% check.

## Open points for the business review

- Identifiers `DV_GDE_SNAP` and `DV_GDE_HIST`, names and descriptions (provisional texts).
- The `CODE_BFS` annotation on the historical concept. It links the historical codes to today's BFS numbers.
- Records that exist only between two quarter dates. They are in the historical concept but in no snapshot version.
- `Superseded` as the I14Y value for "Replaced".
- The newest snapshot and the historical list stay unlocked.

## Gates

| Env | Publishes when |
|---|---|
| DEV | Always, unless the manual `dry_run` input is set. Sends `tenant` (`I14Y_SEND_TENANT=true`). |
| ABN | Repository variable `ABN_PUBLISH_ENABLED` is `true`. |
| PROD | Repository variable `PROD_PUBLISH_ENABLED` is `true`. |

The gates apply to scheduled and manual runs alike. A gated run is a dry run: it reads from I14Y but writes only to `output/`.

DEV needs the secrets `CLIENT_ID_DEV` and `CLIENT_SECRET_DEV` and the variable `I14Y_RESPONSIBLE_EMAIL_DEV`. The person must be registered on DEV.

The DEV web UI, for checking or cleaning up concepts by hand, is `https://public.i14y.d.c.bfs.admin.ch`.

To switch ABN or PROD on:

1. Wait for the business to validate the DEV result and settle the open points above.
2. Make sure `I14Y_RESPONSIBLE_EMAIL_ABN` (or `I14Y_RESPONSIBLE_EMAIL_PROD`) is set and the client credentials exist for that environment.
3. Run the workflow as a dry run and check the `output` artifact (`<version>.json`, `reconcile.json`, `DV_GDE_HIST.json`).
4. Set `ABN_PUBLISH_ENABLED` (or `PROD_PUBLISH_ENABLED`) to `true` under Settings, Secrets and variables, Actions, Variables. Switch ABN on before PROD.
5. The next run catches up all missing quarters. To load the history in stages, start manually with `until_date`.

## First live load

1. Run DEV manually with `until_date=01.04.2000` and check the result on I14Y.
2. Run DEV again without `until_date` to load all quarters.
3. Run it once more. It must report `history=unchanged` and no reconcile actions (no `Finalising` lines in the log). Only then switch ABN on.
