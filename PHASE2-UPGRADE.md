# WINTER ARC — Phase 2 upgrade guide

Builds on Phase 1 (nothing was rebuilt). Phase 2 = **dark violet/gold website, streak freeze, milestones, ranks, badges, session finalisation + archive,
audited late resubmission**. Phase 3 (announcements, images, photos) and Phase 4 (podium, glow, characters, gallery, rank history, dashboards, monitoring) are **not** in this package.

## 1. What changed

### Website theme (request 1)
Dark is now the **only** theme: black and deep violet, violet primary accent, restrained gold for ranks/badges/milestones. Lime is gone from the site, the Excel export and the Telegram chart images.
The light/dark switch and its Settings row were removed; a stale "light" preference in a browser is ignored. Motion preferences and the opening scene are unchanged.

### Late resubmission (request 2)
After the deadline, **only a report an admin explicitly returned for correction** can be resubmitted. Checked twice (a friendly check, then again inside the database transaction so it cannot race).
Pending, approved, rejected and never-submitted days stay closed. Every late resubmission writes an audit entry `report_late_resubmit` (who, when, the deadline, which admin returned it, their note) and a history note.
The bot's date picker now offers those dates (marked ✏️ correction). A report returned for correction is never auto-penalised as missing.

### Streak Freeze (request 3, with your integration requirement)
Deterministic simulation in `scoring.simulate_streaks`, used by the bot, website, milestones and badges, so they cannot disagree.

| Situation | Result |
|---|---|
| GREEN or HALF day | streak +1 |
| Streak reaches every 7th eligible day (configurable, 0 = off) | +1 freeze earned (only from `freeze_from` on) |
| Missed day (no report after the deadline, RED incl. rejected/manual/automatic, or HEALTH) with a freeze in stock and a live streak | one freeze is used, streak kept; the frozen day adds **nothing** to the count |
| Frozen day's own status and penalty | **unchanged**: still RED/HEALTH/missing, the −5 stays |
| Two missed days in a row | the second breaks the streak (a freeze never covers consecutive days), even with freezes left |
| Missed day with no streak alive (or no freeze) | breaks the streak as before |
| HEALTH day | keeps its existing meaning (it breaks a streak); a freeze may protect it like any missed day |
| Report PENDING approval, today, or yesterday while still inside the 10:00 deadline | undecided: neither counts nor breaks, nothing is consumed |
| Admin later supplies the missing report / corrects a status | recomputed; the freeze is refunded |
| New session | freezes and streaks start from zero (per session); lifetime records keep the best streak |

A persistent ledger (`streak_freeze_ledger`) records every earn/use once; events later made untrue by a correction are **voided, never deleted**. First run per session records history silently (no announcement of past events).
Shown in: `/profile`, `/achievements`, `/history` (🧊), website profile (Streak Freezes card), calendar (❄ + legend), streak chart. **Intentional change:** a past day whose report is merely pending no longer breaks a streak while it waits for approval.

### Milestones
Session (bonus points, reset each session) and Lifetime (permanent badges, no points). Definitions live in the database, seeded with your table:
hours 25/50/100/150/200/300/500 → +2/3/5/7/10/15/25; streak 3/7/14/21/30/50/100 → +1/3/5/7/10/15/25; lifetime hours 50/100/250/500/1000/2000 and lifetime streak 7/14/30/60/100 (my proposal: edit freely).
Only **verified (approved)** hours count; Half Green days count toward streaks. Several can unlock at once; each is awarded once per scope (database-enforced); the award stores the points it granted.
Net points = gross + milestone bonus − penalties. Telegram notification, website profile (unlocked + locked tiles with dates), `/achievements`.

### Ranks
Initiate 0 · Disciplined 40 · Warrior 100 · Elite 180 · Legend 260 · Arcane 340 session points (**my proposed numbers**; change with `/setrank`). Based on **current-session points only**; insignia and explanation on `/ranks` (bot and website).

### Badges, finalisation, archive
When a session ends and its last deadline has passed (and the Phase 1 deadline job processed that day), it is **finalised once**: final ranks and per-participant results stored, permanent badges awarded:
`OG ACHIEVER — SESSION N` (rank 1), `TOP 3/5/10 FINISHER` (highest tier only), `STREAK CHAMPION`, `MOST CONSISTENT`, `STUDY HOURS CHAMPION`, `MILESTONE COLLECTOR`, `COMEBACK`.
**Tie policy (same as the leaderboard):** equal points share a rank, so co-champions are possible; streak/hours/consistency/collector badges are shared by everyone tied at the top.
Thresholds: streak ≥3, consistency ≥5 eligible days, collector ≥3 milestones (database settings); nobody without a verified report is ranked for badges.
**Comeback** (transparent, configurable in settings): ≥3 missed/RED days in a row followed later by ≥5 eligible days in a row.
Website: `/sessions` (archive), `/session?s=ID` (final leaderboard, stats, awards), badge chips beside names on every leaderboard (never affect ranking), session switcher links to the archive. Past sessions are read-only (the website has no write endpoints).
The site already followed the active session in the database; a test now proves that creating Session 3 switches the default and keeps Session 2 reachable.

### Admin commands (all confirm-then-audit)
`/milestones` (list, `on|off` with a preview of what would be awarded) · `/setmilestone <key> <bonus> [threshold]` / `on|off` · `/setrank <key> <points>` · `/finalize [session id]` · settings screen: freeze interval, freeze start date, comeback criteria.
Participants: `/achievements`, `/ranks`.

## 2. Decisions that protect your live data (please review)
1. **Milestones are OFF after the upgrade** on a database that already has participants. Turning them on awards bonus points for hours/streaks already reached this session and changes the standings. Run `/milestones on` (shows count and total points first) when you are ready.
2. **Streak freezes are earned only from the upgrade day** (`freeze_from`); nobody gets freezes for the past and no past streak is rewritten. Change `freeze_from` in settings if you want it earlier.
3. **Only sessions that end after the upgrade finalise automatically** (`finalize_from`). Session 1 is untouched; run `/finalize 1` if you want results/badges for it.
4. A pending report no longer breaks a streak while waiting (see above).

## 3. Migration v3 and your Turso database
Additive and re-runnable: new tables (`milestone_defs`, `milestone_awards`, `rank_defs`, `badges`, `session_results`, `session_finalized`, `streak_freeze_ledger`) and settings only; no existing row is changed. A safety copy is written first.
Order: `/backup` → `python tools/preview_migration.py <backup>` (must end `SAFE`) → deploy → log shows `schema v3` → review `/milestones`, `/ranks` → decide on `/milestones on`.
Backups/restores include the new tables automatically; restoring an older backup into a newer database clears the derived Phase 1/2 tables and the next start re-seeds them.
**Rollback:** redeploy the previous code only after restoring the pre-migration backup into an empty database (older code refuses a newer schema). Awards/badges/results written after the upgrade would be lost.

## 4. Session 2 ends 30 Nov — what happens
After 10:00 IST on 1 Dec, once the deadline job has processed 30 Nov, the bot finalises Session 2: stores results, awards badges, DMs each badge owner, DMs admins the top 10 and totals.
**Not yet built (Phase 3):** the automatic **group announcement with the generated image**, daily/weekly Top-5 posts and the downloadable session report. Until then the results are stored permanently and visible on the website archive.
The bot must be awake at that time (Render Free sleeps; see PHASE1-UPGRADE.md §5): the job catches up when it wakes.

## 5. Verification — what was and was not tested
* 243 tests pass on SQLite; on the libSQL compatibility layer (Turso code path, no network) 242 pass and 1 fails: `test_website_never_modifies_the_database`, which fails identically on the original release (wrapper lacks `iterdump`).
* New tests cover: late-resubmission rules and audit; freeze scenarios (G/H/R/health/pending/open-yesterday/two-in-a-row/refund/threshold/off/session reset); milestones (multi-unlock, no duplicates, dates, session reset, cross-session lifetime, configurable rewards); ranks; badges (tiers, ties, special badges, comeback, idempotent finalisation, timing); scheduler (announce-once, silent first run, no-op when unchanged); the admin commands through the real Telegram dispatcher; the website over real HTTP (session switching, archive, badges beside names, profile, frozen calendar, escaping, read-only, no private data).
* I reviewed real-browser screenshots (desktop and mobile) of the new theme and pages with made-up data and fixed what they showed (invisible badge symbols, unclear chips, spacing). The project's automated browser suite was updated for the dark theme; it was first run in Phase 2.5 (see PHASE2_5-UPGRADE.md §6).
* **Not tested:** real Telegram delivery, your real Turso data, Render, real devices. The migration is tested on synthetic v1/v2 databases only: run `tools/preview_migration.py` on your real backup first.

## 6. Limits / not in Phase 2
* Awards are permanent once unlocked: if an admin later lowers a report, the milestone stays (adjust with a manual penalty if needed).
* No in-chat undo of a finalised session; badges are permanent by design.
* Rank history chart, podium, glow, characters, milestone gallery page, personal dashboard, weekly cards, announcements, photos, integrity/backup monitoring: later phases.
