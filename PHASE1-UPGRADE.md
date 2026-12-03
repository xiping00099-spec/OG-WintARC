# WINTER ARC — Phase 1 upgrade guide

Phase 1 covers the rules that run every day and touch data: **report deadline, automatic RED, the single −5 penalty path,
Half-Green streaks, effective-dated daily target, 9:30 reminder, and migration v2**. Later phases (milestones, announcements,
photos, archive, podium, badges, characters) are *not* in this package.

## 1. What changed (behaviour)

| Rule | Before | Now |
|---|---|---|
| Report window | today + yesterday (2 days, any time) | day D is accepted **until 10:00:00 IST on D+1** (closed from 10:00:00). Today is open all day. |
| Missing report | nothing happened (day stayed EMPTY) | at the deadline: **RED + −5**, once, audited, marked automatic. |
| Report pending approval | n/a | counts as **submitted**; never penalised as missing. |
| Rejecting a report | status stayed EMPTY, no penalty | **RED + exactly one −5**. If the report is later approved, the RED/−5 are undone (audited). |
| Manual RED (`/status … RED`) | status only | also **exactly one −5**; never stacked on an existing −5; replaces the automatic partial −2 on that date. |
| Correcting a RED | two manual steps | changing/clearing the RED status or reversing the penalty undoes the other half (audited). |
| Streak | GREEN only | **GREEN or HALF** keep it alive; RED, HEALTH (existing policy) and missing days break it. |
| Daily target | one value for the whole session (changing it re-graded history) | **effective-dated** (`target_schedule`); old days keep their target. |
| 9:30 reminder | — | sent once to people still missing *yesterday's* report, only while the deadline is ahead. |

Unchanged: scoring formulas, tolerance, partial-day −2 (still applied automatically to approved HALF days), registration logic, permissions.

## 2. Admin usage
* **Change the target:** `/settarget 4h` (from today) or `/settarget 4h 2026-11-25`; or `/admin → Challenge settings → Threshold`.
  You see old → new, the effective date and a note that earlier days are not recalculated, then press **Confirm**. A start date in the past is refused
  (that would re-grade history).
* **Report deadline / reminder time / automatic-RED start date:** `/admin → Challenge settings` (stored in the database, so they survive restarts).
* **Correct a mistake:** `/status <id> <date> CLEAR <reason>` (or set another status) or reverse the penalty from the participant's profile. Both undo the RED mark and its −5 together, and are audited.

## 3. Migration v2 and your existing Turso database
Migration v2 runs automatically at start-up, **only if the database is at v1**. It is additive and safe to re-run:
* creates `target_schedule` and seeds one baseline row per existing session = the target that session already uses (so history keeps its target);
* adds a nullable column `penalties.trigger_action` (existing rows stay NULL);
* inserts new settings: `report_deadline_time=10:00`, `rem_deadline_enabled=1`, `rem_deadline_time=09:30`, and **`autored_from` = the day of the upgrade**.
Nothing is deleted or rewritten. A safety backup (`arc-pre-migration-v1-….db`) is written before the migration touches existing data.

**`autored_from` matters:** automatic RED applies only to report dates on/after it. Days that already passed under the old rules are never penalised retroactively.
Moving it earlier does not re-run days already processed (progress is stored per session in `autored_done:<session id>`).

### Connect the upgraded code to your existing Turso database
1. Take a manual backup first (`/backup`), keep it.
2. In Render → your service → Environment: keep `TURSO_DATABASE_URL` / `TURSO_AUTH_TOKEN` **exactly as they are** (same database). Do not create a new database.
3. Replace the code (GitHub push). On start-up the bot connects to the existing Turso database and migrates v1 → v2 in one transaction.
4. Check the log for `Database migrated to schema v2` and the website Admin page; then `/admin → Challenge settings` should show the report deadline and `automatic RED from <today>`.
**Dry run on your real data first (recommended, changes nothing):** download your latest backup (`/backup`, or a file from the backup group) and run
`python tools/preview_migration.py path/to/backup.db` (also accepts `.db.gz`). It migrates a *copy* and prints, per table, the row counts and whether every original row is identical.
It must end with `SAFE - every original row is unchanged.`; otherwise do not deploy.

Never run `tools/restore_backup.py` over a populated database unless you intend to (it refuses without `--force` and snapshots first).

## 4. Rollback
* Code: redeploy the previous commit. The old code refuses a database newer than itself (`schema v2 is newer than this bot`) — so first restore the pre-migration copy
  (`arc-pre-migration-v1-….db` or your `/backup` file) into an **empty** Turso database with `tools/restore_backup.py`, and point `TURSO_DATABASE_URL` at it, or simply stay on the new code.
* Data written by v2 (automatic penalties) would be lost on such a rollback; that is the cost of going back.

## 5. Hosting reality — read this
The 09:30 reminder and the 10:00 deadline run **inside the bot process**. **Render Free sleeps after ~15 idle minutes and the bot is offline while asleep.**
* The deadline job is **catch-up safe**: when the service wakes (a website visit, or a monitor ping), it penalises every missed report whose deadline has passed, once, using stored progress. So a sleep delays the penalty, it never duplicates or loses it.
* The 09:30 reminder is **not recoverable**: if the service sleeps through 09:30–10:00 nobody is reminded (a reminder after the deadline would be wrong).
* To make both on time you need the service awake around 09:30–10:00: use an external monitor (e.g. UptimeRobot, free) pinging `https://<service>.onrender.com/healthz` every 5 minutes, or a paid always-on Render instance. **I have not tested this against your Render service**; whether Render Free's monthly hours cover a 24/7 pinged service depends on Render's current policy — check it.

## 6. Verification — what was and was not tested
* Run in the build sandbox: `pytest` → all pass on SQLite, and on the libSQL compatibility layer (a local libSQL file, the Turso code path **without the network**) all pass except `test_website_never_modifies_the_database`, which fails identically on the previous release (the test uses `iterdump`, unsupported by the wrapper).
* Covered by new tests: deadline boundaries (09:59:59 / 10:00:00, month and year ends), restart/repeat safety, pending ≠ missing, not-enrolled, no retroactive penalties, correction paths, one −5 per day across auto/reject/manual, streak examples from your spec, target change/back/retroactive refusal, audit, 9:30 reminder (once, only while open), and **v1→v2 migration keeping every existing row identical**.
* The new admin screens run through the real Telegram dispatcher with the network call faked.
* **Not tested:** real Telegram delivery, your real Turso database (you must run `python tools/turso_check.py` and look at the first start-up log), Render, a browser.
* **Not migrated for you:** I never saw your production database. The migration is tested on a synthetic v1 database. Before deploying, copy your real backup, run the app against the copy locally, and compare counts.

## 7. Known limits of Phase 1
* `report_window_days` remains in the database but is no longer used for participants (admins can still enter any past day with `/logreport`).
* An admin who logs a report for a day that already has an automatic RED must reverse that penalty (it is not auto-reversed).
* Export (`/export`) still shows the session's base threshold; per-day targets are visible in the calendar details and reports, not yet as an extra export sheet.
