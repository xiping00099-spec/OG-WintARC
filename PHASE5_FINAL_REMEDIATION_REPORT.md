# /chart header artwork update (latest)

Nothing was deployed; GitHub, Render and the production database were not touched.

* Following the supplied reference image: gold line-art students (tie; side ponytail with crossed arms), a centred caduceus and corner brackets.
  The characters are original drawings. The reference's unreadable small labels were replaced by "Day N of M".
* The table, legend and footer are pixel-identical to the previous version on the demo chart.
* Files: `chart.py` (header only), `tools/render_chart_characters.py`, `chart_assets/strategist.png`, `chart_assets/tactician.png`,
  new `chart_assets/emblem.png`, `tests/test_holidays_health_chart.py` (no text or box may overlap the emblem).
* Tests: SQLite 507 passed. libSQL 506 passed, 1 failed (known `iterdump` gap).
* Very short sessions or wide header text can leave no room; the artwork is then left out. Not tried in real Telegram.

---

# Final /chart redesign (latest)

Nothing was deployed. GitHub was only read (to recover the old chart); Render and the production database were not touched.
This section replaces the `/chart` notes in the reports below.

## What changed
* Restored the original compact table from the Phase 3/4 code (GitHub `OG-WintARC`, commit `c20918c`): one row per participant, all dates,
  HOURS / GROSS / PENALTY / NET / STREAK, 22 per page by default (`chart_page_size`), same ordering, `/chart file` unchanged.
* Removed the card layout, and with it BEST, REPORTS, CONSISTENCY, rank numbers, team totals and leaders (not in the original).
* Textured boxes: green veins, red hellfire, blue icy waves (white cross kept), silver-grey brushed holiday, amber ripples for pending,
  veined diagonal for partial, dark glass for no record.
* Streak Freeze: a snowflake seal on the corner of that date's box; the box keeps its own colour and mark.
* Two original students (drawn as vector art for this project) replace phoenix, owl and fox, in the free header space only.
  They are omitted if a very short session leaves no room.
* Legend now includes Holiday and Streak Freeze.
* A page is limited to 60 rows so a large admin setting cannot exceed Telegram's photo limits.

## Files
* Added: `chart_tiles.py`, `chart_assets/strategist.png`, `chart_assets/tactician.png`
* Rewritten: `chart.py`, `tools/render_chart_characters.py`
* Removed: `chart_assets/phoenix.png`, `owl.png`, `fox.png`
* Modified: `tests/test_holidays_health_chart.py` (character names; new tests for 22 per page, tile colours, page limit), this report
* No change to scoring, streaks, holidays, health excuses, database schema, website or dependencies.

## Test results
| Run | Passed | Failed |
|---|---|---|
| Before this change, SQLite | 498 | 0 |
| After, SQLite | 507 | 0 |
| After, libSQL layer | 506 | 1 |

The one failure, `test_website_never_modifies_the_database`, is the known `iterdump` gap in the libSQL wrapper.

Visual check: a 12-person, 31-day demo chart viewed at full size and scaled to 1280 px wide.
**Not tested:** real Telegram or a real phone, real Turso, Render, production data.

## Limits
* The chart is wide, as the original was. On a phone, names and colours read in the preview; fine texture and small text need a tap and zoom.
* The characters are clean vector anime art, not painted illustrations. To swap in other artwork, replace the two PNGs
  (transparent background, about 480x520) under the same names.

## Deploy and rollback
Upload the whole project including `chart_tiles.py` and `chart_assets/`. To roll back, redeploy the previous release; no database step.

---

# WINTER ARC: final three additions

Nothing was deployed. No live service or production database was touched.

## 1. What changed

### Global holidays
* Admin commands (private chat, each change needs Confirm): `/holiday 2026-11-12 Festival`, `/holiday remove 2026-11-12`, `/holiday` to list.
* Applies to every participant and session: grey mark, no penalty, neutral for session and lifetime streaks (also between sessions). Past or future dates.
* Reports can be submitted, approved or rejected. Approved reports earn points and hours as usual; the day stays grey.
* Declaring a past date reverses every active penalty on it, including manual and health penalties. Removing the holiday restores them if the report on that date still justifies them.
* Dates in a finalised session cannot be changed. No "missing report" reminders are sent on a holiday.
* A neutral day adds nothing to a streak, even with an approved report.
* Stored as `holiday:YYYY-MM-DD` rows in `bot_settings`. **No schema migration** (still v6).

### Health excuse
* Set as before (admin day status HEALTH). It now neither counts towards nor breaks the session or lifetime streak, and uses no Streak Freeze.
* Blue mark, points and health-penalty setting are unchanged.

### `/chart`
* Portrait layout for phones: gradient background, gold frame, summary panel, one card per participant, large day marks.
* Keeps hours, gross, penalty, net and streak. Adds rank, best streak, approved reports, consistency, team totals and leaders.
* Grey = holiday, blue = health. A Streak Freeze keeps the day's own mark with a snowflake on the exact date.
* Phoenix, Study Owl and Arc Fox are PNGs made from the website's own drawings, placed in areas with no data.
* **More images than before:** 5 participants per page for a 30-31 day session, so 20 people make 4 images. A smaller `chart_page_size` still applies.

## 2. Check before deploying
* **The health rule applies to past records too.** Streaks across existing HEALTH days can get longer, and freezes spent on them are returned. If milestones are on, this can award new streak milestones and bonus points on the first run. Awards are permanent. Finalised session results do not change.
* Upload the new `chart_assets` folder with the code. Without it the chart still draws, but with no characters.
* The bot's holiday emoji is a grey heart. Very old phones may not display it.
* Removing a holiday does not penalise people who sent no report for it, but that empty day can then break their streak. A report rejected during the holiday stays without a penalty.
* Submission deadlines are unchanged. For a holiday declared after the deadline, an admin enters the report with `/logreport`.
* Admin point adjustments are not touched by holidays.

## 3. Files (compared with the supplied release)
**Added:** `holidays.py`, `chart_assets/` (3 PNGs, serif font, font licence), `tools/render_chart_characters.py` (developer use only), `tests/test_holidays_health_chart.py`

**Rewritten:** `chart.py`

**Modified, code:** `achievements.py`, `admin.py`, `deadlines.py`, `export.py`, `imaging.py`, `participant.py`, `reports.py`, `scheduler.py`, `scoring.py`, `web.py`, `web_static/app.css`

**Modified, tests** (three asserted that health breaks a streak): `tests/test_scoring.py`, `tests/test_phase2_freeze.py`, `tests/test_phase5_final.py`

**Modified, documents:** `KNOWN_LIMITATIONS.md`, this report

No new runtime dependencies or environment variables.

## 4. Test results

| Run | Passed | Failed |
|---|---|---|
| Supplied release, SQLite | 483 | 0 |
| Final, SQLite | 498 | 0 |
| Final, libSQL layer | 497 | 1 |

The libSQL failure is `test_website_never_modifies_the_database` (the wrapper has no `iterdump`), listed as pre-existing in the earlier report below.

| Your scenario | Covered by (`tests/test_holidays_health_chart.py`) |
|---|---|
| 1-3 holiday: none, approved, rejected | three `test_holiday_...` tests |
| 4 across sessions and lifetime | `..._across_session_and_lifetime_streaks` |
| 5-6 health, others unaffected | `test_health_excuse_protects_...` |
| 7-8 snowflake date, all marks | `test_snowflake_only_on_the_frozen_date_...`, layout tests |
| 9 points, penalties, achievements | health-penalty and restore tests, existing suite |
| 10 Phase 5 regression | full suite |

**Visual checks:** sample charts viewed; website calendar at 360 px showed the grey day, no script errors, no sideways scrolling.

**Not run:** the `e2e.js` and `creator_e2e.js` browser scripts, real Telegram, real Turso, Render, your production data.

## 5. Rollback
Redeploy the previous release; no restore is needed. It ignores holidays (penalties already reversed stay reversed) and health days break streaks again. Permanent awards stay.

---

# Earlier report (previous release, kept for reference)
Its statements that there is no holiday feature and that HEALTH breaks a streak are superseded by the above.

Nothing was deployed. No live repository, Render service or production database was touched.

## 1. Issues
**Fixed**
* The Gallery and `/achievements` now list all 10 study-hour and 10 streak titles, locked and unlocked, with progress, description and badge.
* A lifetime consecutive-day streak now lets titles above 30 days be earned across sessions.
* Private Telegram notices for rank upgrades, study-hour titles and streak titles.
* Deployment documents: wrong schema version, unsafe "edit the schema version" rollback, outdated restore statements.
* Found while working: the achievement job crashed when no session was active (session finalisation was then skipped). A non-Telegram error while sending could abort a job.

**Remaining** (see section 9): your production thresholds may still be the old ones until you run the commands; nothing was verified against real Telegram, real Turso, Render or your real data.

## 2. Files (compared with the supplied release)
**Added:** `notices.py`, `tests/test_phase5_final.py`, `PHASE5_FINAL_REMEDIATION_REPORT.md`

**Modified, code:** `achievements.py`, `gallery.py`, `participant.py`, `reports.py`, `scheduler.py`, `scoring.py`, `streak_badges.py`, `study_hours.py`, `web.py`, `web_hours.py`, `web_streaks.py`, `web_static/finish.js`

**Modified, tests:** `tests/test_phase5_streaks.py` (three tests assumed a streak could never cross a session; rewritten for the new rule)

**Modified, documents:** `BACKUP-RESTORE.md`, `DEPLOY-RENDER.md`, `KNOWN_LIMITATIONS.md`, `PHASE5-UPGRADE.md`, `README.md`, `RELEASE-PHASE5.md`, `TURSO-SETUP.md`

**Removed:** none. No new dependencies, environment variables or database migration.

## 3. Lifetime streak
* One calculation (`scoring.chain_streak`, fed by `reports.lifetime_streaks`), used by titles, lifetime milestones, the Gallery and `/achievements`. Nothing is stored for it.
* Each day is judged by its own session (targets, admin overrides, Streak Freezes). GREEN and HALF count. Missed, RED and HEALTH days break it unless that session protected the day with a freeze. Pending days, today, and yesterday before the deadline neither count nor break.
* **A date that no session of yours covers breaks the streak.** There is no record for it, so continuity is not assumed. A session you did not join is the same. Profiles and `/achievements` say when this applies.
* Session streaks, session milestones, points and finalised results are calculated as before.
* The code has **no holiday or exemption feature**. The only exemptions are admin GREEN/HALF overrides and Streak Freezes.

Two consequences of keeping the existing rules:
* Freezes reset each session, so a miss on the first day of a new session always breaks the streak.
* A pending day bridges the streak. A permanent lifetime milestone could be awarded across a day that is later rejected.

## 4. Achievements and notices
* Titles stay derived from current records (no award rows, so no duplicate awards). Correcting a report can lock a title again.
* Lifetime bonus-point milestones (`milestone_awards`) keep their unique key, so each is awarded once. Session and lifetime are shown separately in the Gallery.
* **Expect this after deploying:** if milestones are on, anyone whose records already form a longer cross-session streak gets the matching lifetime milestone on the first run, with the existing Telegram message. These awards are permanent. Returning web visitors may also see unlock pop-ups.
* The new rank and title notices are **silent for everything already true** at the first run.
* Each new notice is recorded in `reminders_sent` before sending: at most once, **no retry** if delivery fails. Blocked chats are recorded as `refused`.
* A rank lost and regained is not announced again. Changing thresholds with `/setrank` sends nothing and does not hide later real rank-ups.
* A title and a lifetime milestone can mark the same event (for example 50 hours), giving two messages.
* Website notices are unchanged.

## 5. Rank verification
The default configuration already matches your table exactly (0, 120, 210, 320, 450, 500, 650, 850, 1100, 1400, 1750, 2150). The single source is the `rank_defs` table, read by `/ranks` (bot and web), profiles and leaderboard. Tests cover each boundary (one point below and exactly on it).

**Your production database is unverified.** A database seeded before Phase 5 keeps 0/40/100/180/260/340 for the first six. If `/ranks` shows those, send in this order, pressing Confirm after each:

    /setrank arcane 500
    /setrank legend 450
    /setrank elite 320
    /setrank warrior 210
    /setrank disciplined 120

Consequences: current ranks can drop and the rank history timeline is redrawn. Points, reports, awards and ranks stored in finalised sessions do not change.

## 6. Migration, backup and rollback
Schema stays **v6**. The only new data is rows in `reminders_sent` and `bot_settings`.

Rehearsed on **synthetic** databases (two sessions, old thresholds), not on your data:

| Check | Result |
|---|---|
| `tools/preview_migration.py`, v5 to v6 | SAFE, all original rows unchanged, source file unchanged |
| Restore of the automatic pre-migration backup with `tools/restore_backup.py` | v5 restored, 32 of 32 tables identical |
| Original release code opening a database the new code had written | Opens, achievement job runs, six sampled pages return 200 |
| libSQL layer on a local file: migrate, backup, restore | History unchanged after migration and equal after restore |

**Rollback to the supplied Phase 5 release:** redeploy code only; no data is lost. Awarded lifetime milestones stay.

**Rollback to schema v5 or lower:** restore a pre-upgrade backup first. Everything recorded after that backup is lost, including reports, approvals, penalties, awards and settings. That older code was not supplied, so running it was not tested. Do not edit the schema version by hand.

## 7. Test results
**Python suite (pytest)**

| Run | Passed | Failed | Skipped |
|---|---|---|---|
| Supplied release, SQLite | 452 | 0 | 0 |
| Supplied release, libSQL layer | 451 | 1 | 0 |
| Final, SQLite | 483 | 0 | 0 |
| Final, libSQL layer | 482 | 1 | 0 |

The one failure is the same before and after: `test_website_never_modifies_the_database` calls `iterdump`, which the libSQL wrapper does not have. 31 tests are new.

**Browser scripts (headless Chromium, screenshots off)**
* `creator_e2e.js`, final code: 24 passed, 0 failed. Not completed on the supplied release.
* `e2e.js` does not finish within this environment's time limit, so it ran in two overlapping parts (the counts should not be added):

| Part | Final code | Supplied release |
|---|---|---|
| Main run, cut off by the time limit in the phone section | 123 passed, 2 failed | 116 passed, 3 failed |
| Remaining phone checks, run separately | 12 passed, 1 failed | 12 passed, 1 failed |

Failures on both: "scroll reveals all completed" on `/participant/2` (the hidden count varied between runs), and a menu check that expects 10 links where there are 11. The supplied release also failed "toast appears" once. No single uninterrupted `e2e.js` run completed.

**Extra visual check:** Gallery and a profile in all four themes at 360 px and 1100 px showed no script errors or sideways scrolling, and the Locked filter worked. A last small change (no "100%" under unlocked Gallery hour cards) came after it.

**Not run:** real phones, Safari, Firefox, Telegram's in-app browser, signed-in Gallery view in a browser.

**Externally unverified:** live Telegram delivery, a real Turso server, Render build and runtime, your production data and thresholds.

## 8. Deployment (only after your approval)
1. Send `/backup` and keep the file on your own device.
2. `pip install -r requirements.txt`, then `python tools/preview_migration.py <backup file>`. Continue only on SAFE.
3. Confirm Render has Turso or a persistent disk, otherwise a redeploy erases data.
4. Set Auto-Deploy to Off, upload the contents of `winter_arc` to the repository (never `.env`, `*.db`, `venv`), then Manual Deploy.
5. Log shows `Database ready (schema v6)`. Check the website, Gallery, `/achievements` and `/ranks`.
6. Set thresholds if needed (section 5).

Full detail: `DEPLOY-RENDER.md` and `BACKUP-RESTORE.md`.

## 9. Remaining limitations
* Everything listed as not run or externally unverified above.
* The Gallery, `/achievements` and the notice job now read every session. The extra load on Turso was not measured and grows with each session.
* Failed Telegram notices are not retried.
* The two pre-existing browser-check failures and the libSQL test failure were left alone, as they are outside this scope.
* Pre-upgrade backups made automatically on Render Free are lost on restart; rely on `/backup`.
