# Phase 4 upgrade (advanced website, dashboards, gallery, effects, monitoring)

**No schema change** (stays v5). Phase 4 only reads existing data, plus a few `bot_settings` keys for monitoring. Nothing existing is modified.

## What is new
| Feature | Files | Where you see it |
|---|---|---|
| Personal dashboard: rank history, points vs cohort average, weekly gains, "points to pass the next person", momentum | `perf.py`, `web_charts.py` (`rank_chart`, `compare_chart`), `web.py` | Every participant profile, and **My space** after login |
| Personal bests (best day, longest study day, best week, longest full-green run, longest streak, best rank; **NEW** flag for records set in the last 3 days) | `bests.py` | Same pages |
| Achievement gallery: recent unlocks, how rare each milestone is, hall of badges with holders | `gallery.py`, `/gallery` | New "Gallery" tab |
| Podium (animated steps, glowing leader, crown), Top 5 row emphasis, **tap the winner to celebrate** | `web.py` (`podium_html`), `app.css`, `app.js` | Leaderboard |
| Talking Dr. Arc: tap for a message built from real data (tasks left today, places climbed, points to pass someone, streak) | `talking_doctor`, `doctor_lines_*` | Profiles and My space |
| Integrity and backup monitoring | `integrity.py`, `phase4_bot.py`, `scheduler.py` | `/health` (admins), **Health & backups** section on the website's Admin page, automatic alerts |

## Monitoring: what is checked (all read-only)
Database integrity (quick_check), foreign keys, schema version, **data-loss watch** (record counts that suddenly shrink: the signature of a wiped
disk; the baseline does *not* move until you run `/health ack`), **scoring consistency** (the rank engine must equal the leaderboard for every
participant), orphaned records / lost images, off-site backup freshness, **newest backup opened and proven restorable**, announcement queue,
and a **scheduler heartbeat** (detects a stalled bot). Runs every 6 hours, on `/health`, and live on the Admin page. Admins get a message only
when the *set of problems changes*, never the same alert twice; it is cleared when everything is healthy again.
A check that crashes is reported as a failed check; it can never crash the bot.

## Decisions to review
1. **Reduced motion:** every effect is CSS-driven so the existing "reduce animations" setting and the device preference switch it all off; confetti is skipped entirely (a toast is shown instead).
2. **The podium avatar is a button, the name is the profile link** (an earlier version had the avatar inside the link, so tapping the winner navigated away; found in a real browser).
3. **Ties** share a rank and the Top 5 emphasis follows the *displayed* rank, so a tie for 5th highlights everybody tied.
4. **Data-loss alerts compare with the previous run** (every 6 h). An intended deletion needs `/health ack`.
5. **Heartbeat** adds one tiny settings write every ~4 minutes from the scheduler (on Turso that is one extra small request).
6. The website's Admin page now runs the checks live on each view (read-only; a few small queries plus opening the newest local backup).

## Rollback
Redeploy Phase 3. Nothing in the database depends on Phase 4 (the extra `bot_settings` keys are ignored).

## Verification (honest)
* 31 new automated tests (data vs leaderboard, charts, bests, gallery, podium markup, reduced-motion contract, every monitoring check in healthy and failing form, alert de-duplication, `/health`, the Admin panel). Full suite: **422 pass on SQLite**; on libSQL everything passes except `test_website_never_modifies_the_database`, which also fails on the Phase 2.5 baseline.
* Real headless Chromium: dashboard, gallery, podium animation, confetti (36 pieces; **0 with reduced-motion**), talking doctor, admin Health panel at 1280 px and 390 px; no JavaScript errors and no sideways scrolling.
* The monitor was run on a populated database upgraded from the Phase 2.5 code: it reported the genuine facts (no off-site backup yet, no scheduler yet) and no false alarms.
* **Not verified:** real Telegram (alerts, `/health` in the app), real Turso (`quick_check` / `foreign_key_check` may be unsupported there; the monitor then reports "not available" as a warning instead of failing), real Render, Safari/Firefox (only Chromium was used), screen-reader behaviour (markup follows ARIA practice but was not tested with a reader).
