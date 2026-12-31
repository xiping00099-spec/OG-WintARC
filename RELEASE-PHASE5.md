# WINTER ARC Phase 5: release notes

Per-part detail is in PHASE5-UPGRADE.md. File lists compare with the Phase 4 files, identified by file dates and the handover notes (no separate Phase 4 ZIP was compared).

## Deployment (nothing deploys by itself)
1. **Back up first.** In Telegram send `/backup` as an admin and save the file on your own device. Do not rely on the automatic pre-migration backup: unless Render has a persistent disk, it is lost on restart.
2. **Preview the upgrade** on your computer, from the unzipped folder (Python 3.12):
   `pip install -r requirements.txt` then `python tools/preview_migration.py <backup file>`. Continue only if it finishes without reporting a difference (exit code 0).
3. **Check storage.** Render must have `TURSO_DATABASE_URL` and `TURSO_AUTH_TOKEN`, or a persistent disk with `DB_PATH`. Otherwise a redeploy ERASES your records.
4. Render > Settings > Build & Deploy > set **Auto-Deploy** to Off.
5. On GitHub, upload everything inside `winter_arc` (including hidden files) to the repository Render builds. Never upload `.env`, `*.db` or `venv`.
6. Render > **Manual Deploy > Deploy latest commit**. Build `pip install -r requirements.txt`, start `python run.py`, health check `/healthz`. No new environment variables or dependencies.
7. In the logs, look for `Database ready (schema v6)`.
8. Check: website loads, Settings changes theme, a profile opens, the Gallery shows the titles, `/achievements` and `/weblogin` work, a test report can be approved.
9. Set the rank thresholds if needed: DEPLOY-RENDER.md section F.

## Rollback
See DEPLOY-RENDER.md section G and BACKUP-RESTORE.md. Do not edit the schema version by hand.

## Themes
Four themes. Colour tokens and per-theme styling are in `web_static/themes.css`; the choice is made in Settings, stored in the browser (`wa.skin`) and applied by `boot.js` before first paint. It is per device, not per account.

## Animation engine
`web_companions.py` picks the characters for each page; `companions.css` animates with transform and opacity; `companions.js` places them, pauses off-screen ones and triggers celebrations (`wa:celebrate`). Podium, ranks, hours and streaks have their own CSS and script. Reduced motion is honoured.

## Ranks and milestones
- Twelve ranks: thresholds in `rank_defs` (editable with `/setrank`). Migration v6 adds Ascendant 650, Vanguard 850, Sovereign 1100, Mythic 1400, Eternal 1750, Transcendent 2150.
- Ten study-hour titles (10 to 1,500 h), from approved reports across all sessions.
- Ten streak badges (3 to 365 days), from the lifetime consecutive-day streak across sessions. Session streaks still restart each session.
- Hour and streak titles are calculated on each view and give no points; correcting a report can change them.

## Database compatibility
One migration (v5 to v6), additive: new rank rows and refreshed old rank descriptions. No existing threshold or score changes. Tested on a populated v5 test database, not on your real data.

## Test results and limitations
Current figures and limits are in `PHASE5_FINAL_REMEDIATION_REPORT.md`. The file lists below describe Phase 5 before the final fixes.

## Added files
- `PHASE5-UPGRADE.md`
- `RELEASE-PHASE5.md`
- `streak_badges.py`
- `study_hours.py`
- `tests/test_phase5_accessibility.py`
- `tests/test_phase5_companions.py`
- `tests/test_phase5_compat.py`
- `tests/test_phase5_finish.py`
- `tests/test_phase5_hours.py`
- `tests/test_phase5_mobile.py`
- `tests/test_phase5_podium.py`
- `tests/test_phase5_quality.py`
- `tests/test_phase5_ranks.py`
- `tests/test_phase5_streaks.py`
- `tests/test_phase5_themes.py`
- `web_companions.py`
- `web_history.py`
- `web_hours.py`
- `web_static/companions.css`
- `web_static/companions.js`
- `web_static/finish.css`
- `web_static/finish.js`
- `web_static/hours.css`
- `web_static/hours.js`
- `web_static/mobile.css`
- `web_static/podium.css`
- `web_static/podium.js`
- `web_static/quality.css`
- `web_static/ranks.css`
- `web_static/ranks.js`
- `web_static/streaks.css`
- `web_static/streaks.js`
- `web_static/themes.css`
- `web_streaks.py`

## Modified files
- `database.py`
- `tests/test_database.py`
- `tests/test_e2e_handlers.py`
- `tests/test_phase25_admin.py`
- `tests/test_phase2_achievements.py`
- `tests/test_phase2_web.py`
- `tools/preview_migration.py`
- `web.py`
- `web_badges.py`
- `web_charts.py`
- `web_me.py`
- `web_static/app.js`
- `web_static/boot.js`
- `web_theme.py`

## Removed files
None.
