# Release notes

## Phase 4 (advanced website, dashboards, gallery, monitoring)
Details, decisions and verification: **`PHASE4-UPGRADE.md`**. No schema change.
**New:** `perf.py`, `bests.py`, `gallery.py`, `integrity.py`, `phase4_bot.py`; website: personal dashboard (rank history, points vs average, weekly gains, personal bests), `/gallery`, animated podium + Top 5, talking Dr. Arc, Health section on the Admin page; bot: `/health`.

## Phase 3 (announcements, participant login, profile photos)
Full details, decisions to review and rollback: **`PHASE3-UPGRADE.md`**.
**New:** `rankhistory.py`, `announcements.py`, `announce_images.py`, `photos.py`, `webauth.py`, `web_me.py`, `phase3_bot.py`, schema **v5** (additive), commands `/photo /removephoto /weblogin /announce`, website `/login` and `/me`, `tests/test_phase3_*.py`.
**Changed:** website shows profile photos and (after login) lets a participant tick their checklist and upload a photo; backups always keep profile photos; restore wipes web logins.
**Safe defaults:** announcements OFF until `/announce here` + `/announce on`; never retroactive.

## Phase 2.5 (target checklists, admin points, report date correction, Creator page)
Full details, decisions to review, backup note and verification: **`PHASE2_5-UPGRADE.md`**.
**New:** `targets.py`, `media.py`, `adjustments.py`, `checklist_flow.py`, `web_characters.py`, `web_static/creator.{css,js}`, schema **v4** (additive), commands `/mytargets /targethistory /adjust /adjustments /revokeadjust /movereport /hidetarget /unhidetarget`, `tests/test_phase25_*.py`, `tests/browser/creator_e2e.js`.
**Changed:** the planned-hours/questions target flow is replaced by the personal checklist (old targets kept in history); net points include admin adjustments; Excel has *Milestone bonus*, *Admin adjustments* and three new sheets; the Creator page is redesigned (all creator details preserved); backups leave out picture bytes by default.

## Phase 2 upgrade (dark violet/gold site, streak freeze, milestones, ranks, badges, archive)
Full details, decisions to review, migration and rollback: **`PHASE2-UPGRADE.md`**.
**New:** `achievements.py`, `web_badges.py`, schema **v3** (additive), pages `/sessions` `/session` `/ranks`, bot commands `/achievements /ranks /milestones /setmilestone /setrank /finalize`, `tests/test_phase2_*.py`.
**Changed:** website is dark-only (violet + gold; lime removed everywhere incl. Excel and chart images); streaks use `scoring.simulate_streaks`; net points include the milestone bonus; late resubmission only for admin-returned reports, audited; restore handles v3.
**Safe defaults on upgrade:** milestones OFF until `/milestones on`; freezes earned from the upgrade day; only sessions ending after the upgrade finalise automatically.

## Phase 1 upgrade (deadline, automatic RED, centralized penalty, Half-Green streaks, effective-dated targets)
Full details, migration steps, rollback and limits: **`PHASE1-UPGRADE.md`**.
**New:** `deadlines.py`, `tests/test_phase1.py`, `PHASE1-UPGRADE.md`; schema **v2** (additive: `target_schedule`, `penalties.trigger_action`, new settings).
**Changed:** `reports.py`, `scoring.py`, `scheduler.py`, `admin.py`, `participant.py`, `database.py`, `dbconn.py` (restore follows the current schema version and accepts older backups), `config.py`, `web.py` + `web_static/app.js` (streak rule, daily target in calendar details).
**Intentional rule changes:** report deadline 10:00 IST next day; missing report -> automatic RED -5; reject / manual RED -> exactly one -5; HALF keeps streaks; the daily target is effective-dated.
**Not in this release (later phases):** milestones, streak freeze, rank names, daily/weekly/session announcements, photo upload, session archive, podium, badges, characters.


## Turso integration release (on top of the premium redesign)
**New:** `dbconn.py`, `tools/turso_check.py`, `tools/restore_backup.py`, `tests/test_dbconn.py`, `TURSO-SETUP.md`, `BACKUP-RESTORE.md`.
**Changed:** `database.py` (backend selection, locked transactions, snapshots, schema-version fallback), `web.py` (shared read-only connection, 503 page, healthz, Admin storage panel), `config.py`, `run.py`, `bot.py`, `participant.py` (honest failed-save messages + Try again), `admin.py` (`/chatid`, `/backup group`), `scheduler.py` (off-site backups), `tg.py` ("Query is too old" fix), `utils.py`, `requirements.txt` (+libsql), `.env.example`, docs, `tests/conftest.py`.
**Unchanged:** schema, scoring, penalties, streaks, permissions, all page designs, bot identity and command menu.

# Premium redesign release

## Unchanged (byte-for-byte identical to the previous release)
`admin.py bot.py participant.py participants.py scoring.py reports.py database.py scheduler.py leaderboard.py chart.py dashboard.py
export.py imaging.py tg.py utils.py run.py` — the Telegram bot, scoring, penalties, streaks, permissions, reminders, backups and the database schema.
(`run.py` only had a comment changed.) No migration, reset or schema change.

## Changed
* `web.py` — all pages redesigned; new routes `/participants`, `/about`, `/settings`, `/static/…`; stricter Content-Security-Policy; gzip for static files.
* `web_theme.py` — new page frame (header, navigation, opening scene, footer) and building blocks.
* `config.py` — creator credit in one place (`CREATOR`), Render detection (`RENDER`, `RENDER_EXTERNAL_URL`), warning when the database is on Render's temporary disk; old Railway detection removed.
* `README.md`, `.env.example` — rewritten for the current code and Render.
* `tests/test_web.py` — updated for the new markup; Railway tests replaced by Render ones.

## New
`web_static/app.css, app.js, boot.js, arc-latin.woff` · `web_doctor.py` (study doctor) · `web_charts.py` (SVG charts) · `web_theme_base.py` ·
`tools/make_creator_font.py` · `tests/test_web_design.py` · `tests/browser/` (real-browser tests) ·
`DEPLOY-RENDER.md, PERSISTENCE.md, KNOWN_LIMITATIONS.md, CHANGES.md, FINAL_CHECKLIST.md`.

## Removed
`railway.json`, `Procfile`, `DEPLOY.md` (old hosting) and the Railway code in `config.py`.

## Design summary
Apple-inspired light theme (optional dark) with a restrained electric-lime accent; "The Study Sanctuary" lamp opening scene; Dr. Arc the study doctor
(9 states); redesigned Home, Calendar (interactive day details), Leaderboard (with today's target progress), Streaks, Statistics (daily, weekly,
points-over-time, streak-history, consistency, progress), Participants, Profiles, About the Creator, Settings, Admin; responsive mobile menu;
scroll reveals, counters, tooltips, confirmation dialogs, toasts, page transitions; keyboard, focus and reduced-motion support.
