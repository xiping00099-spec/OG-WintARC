# Phase 5, part 1: four themes
- Tokens and per-theme styling: `web_static/themes.css`. Choice is stored in this browser (`localStorage wa.skin`); `boot.js` applies it before first paint. Selector with previews: Settings.
- No database, scoring or bot changes. No new dependencies or environment variables.
- Deploy: commit these files to the repository Render already builds, after your approval (see DEPLOY-RENDER.md).
- Added: web_static/themes.css, tests/test_phase5_themes.py, PHASE5-UPGRADE.md
- Modified: web.py, web_theme.py, web_static/boot.js, web_static/app.js. Removed: none.
- Not yet done: particles and characters (part 2), podium (part 3), rank colour sets per theme (part 4). The opening scene keeps its night styling.

# Phase 5, part 2: character animation engine
- `web_companions.py` picks the cast per page; `web_static/companions.css` animates (transform/opacity only); `companions.js` places, pauses off-screen, toggles and celebrates. No animation loops.
- Each character sits in reserved space, so it cannot cover content. One per page on phones. About, Settings and Admin get none.
- Settings > Characters: Show / Hide (`localStorage wa.companions`). Reduced motion stops all movement.
- Arc Bot is new artwork (none existed). Owl celebrates when a profile gains badges.
- Added: web_companions.py, web_static/companions.css, web_static/companions.js, tests/test_phase5_companions.py. Modified: web_theme.py, web.py. Removed: none.
- No database, bot, scoring, dependency or environment changes. Deploy after approval: see DEPLOY-RENDER.md.
- Deferred: podium orbit (part 3); Phoenix rank-up trigger (part 4, via the `wa:celebrate` event); study-hour milestone reactions.

# Phase 5, part 3: podium and leaderboard
- Gold, silver and bronze platforms, rotating rings, name glow, particles, two orbiting characters per place; redesigned lower rows.
- Entrance plays once per browser tab (`sessionStorage wa.podium`); podium motion pauses off-screen; reduced motion is respected.
- Added: web_static/podium.css, web_static/podium.js, tests/test_phase5_podium.py. Modified: web.py, web_theme.py, PHASE5-UPGRADE.md. Removed: none.
- Database, scoring, ranking, bot, dependencies and environment variables: unchanged.
- Tests: 431 passed. Podium screenshots checked at 1100px and 360px (dark theme, demo data with initials, no photos).
- Known: the leaderboard page scrolls sideways at 1100px (1183px wide); this also happens without part 3.
- Deploy only after approval: commit these files to the repository Render builds (see DEPLOY-RENDER.md).

# Phase 5, part 4: twelve-tier ranks
**Data.** Migration v6 inserts Ascendant 650, Vanguard 850, Sovereign 1100, Mythic 1400, Eternal 1750, Transcendent 2150. It changes no existing threshold and no score. A brand-new database gets the full specified ladder.

**Action may be needed.** The previous code seeded the first six ranks at 0/40/100/180/260/340, not 0/120/210/320/450/500. Run `/ranks` after deploying. If it shows the old numbers and you want the specified ones, confirm each of these in this order (this can lower people's current rank):
`/setrank arcane 500`, `/setrank legend 450`, `/setrank elite 320`, `/setrank warrior 210`, `/setrank disciplined 120`

**Look.** Twelve emblems in four frame groups, name glow from rank 4 up, profile progress (points, next rank, needed, percentage, animated bar, Transcendent completion). Rank colours come from the database; Ivory darkens them for contrast.

**Unlock.** A toast, emblem animation and Phoenix cheer appear when a profile's rank is higher than the one this browser last saw. A private Telegram message is also sent (see "Final fixes").

**Deploy (only after your approval).** 1. Take a backup. 2. `python tools/preview_migration.py <backup>`. 3. Commit these files to the repository Render builds (DEPLOY-RENDER.md). No new dependencies or environment variables.

**Rollback.** Older code refuses a v6 database. Restore a pre-upgrade backup (BACKUP-RESTORE.md, "Rolling back the database"). Do not edit the schema version by hand.

**Files.** Added: web_static/ranks.css, web_static/ranks.js, tests/test_phase5_ranks.py. Modified: database.py, web.py, web_badges.py, web_theme.py, tools/preview_migration.py, PHASE5-UPGRADE.md, and tests test_database, test_e2e_handlers, test_phase25_admin, test_phase2_achievements, test_phase2_web (updated for the new ladder and schema version). Removed: none.

# Phase 5, part 5: study-hour achievements
**What.** Ten permanent titles at 10, 25, 50, 100, 200, 350, 500, 750, 1,000 and 1,500 verified hours, each with its own emblem, card, progress dial and hours remaining. Shown on every participant profile.

**Rules.** Lifetime verified minutes (approved reports, all sessions). Derived on each page view, so a corrected or rejected report corrects the ladder. No points. The older bonus-point and lifetime milestones are unchanged and still listed below.

**Unlock effect.** Plays when the count is higher than the one this browser last saw for that person (not on the first visit). "Replay" on an unlocked card shows it again. The Owl companion cheers. Reduced motion is respected. No Telegram message.

**Database.** No migration (stays v6), no writes, no new dependencies or environment variables.

**Deploy (only after your approval).** Commit these files to the repository Render builds (DEPLOY-RENDER.md). If part 4 is not deployed yet, follow its backup and preview steps first.

**Rollback.** Revert the part 5 commit; there is no data to undo.

**Files.** Added: study_hours.py, web_hours.py, web_static/hours.css, web_static/hours.js, tests/test_phase5_hours.py. Modified: web.py, web_theme.py, PHASE5-UPGRADE.md. Removed: none.

**Tests.** 438 passed. Through the libSQL (Turso) compatibility layer: 437 passed, 1 failed (`test_website_never_modifies_the_database` calls `iterdump`, which that wrapper lacks; same on part 4). Browser: all four themes, 1100px and 360px, no console errors.

**Known at the time.** Profile pages scrolled sideways at 1100px. Title listing in /achievements and the Gallery was added in "Final fixes".

# Phase 5, part 6: streak milestones
**What.** Ten achievements (3, 7, 14, 21, 30, 45, 60, 90, 120, 365 days), each with its own badge, colour and celebration, a progress bar, an on-page unlock notice and Replay. Shown on every participant profile.

**Rules.** Uses the existing streak calculation (Half-Green, Health, pending days, Streak Freezes). Unlocked for life by the lifetime cross-session streak (see "Final fixes"); sessions that reached it on their own are listed under History. Derived on each page view: no points, so a corrected report or a changed freeze setting can change the result. The bonus-point session milestones are unchanged.

**Session streaks** still restart with each session. The titles use the lifetime streak, which carries over only where sessions cover consecutive days.

**Notification.** On the website, and by private Telegram message (see "Final fixes").

**Database.** No migration (stays v6), no writes, no new dependencies or environment variables. Each profile view now also builds the summaries of the participant's other sessions once more (extra queries on Turso, growing with the number of sessions).

**Deploy (only after your approval).** Commit these files to the repository Render builds (DEPLOY-RENDER.md). If part 4 is not deployed yet, follow its backup and preview steps first.

**Rollback.** Revert the part 6 commit; there is no data to undo.

**Files.** Added: streak_badges.py, web_streaks.py, web_static/streaks.css, web_static/streaks.js, tests/test_phase5_streaks.py. Modified: web.py, web_theme.py, PHASE5-UPGRADE.md. Removed: none.

**Tests.** 443 passed. Through the libSQL (Turso) layer: 442 passed, 1 failed (`test_website_never_modifies_the_database`, the same known `iterdump` gap as part 5). Browser (headless Chromium): all four themes at 1100px and 360px, no console errors.

# Phase 5, part 7: website-wide visual finish
**Added.** web_history.py, web_static/finish.css, web_static/finish.js, tests/test_phase5_finish.py. **Modified.** web.py, web_theme.py, PHASE5-UPGRADE.md. **Removed.** none.

**What.** Shared finish on all pages (hero, headings, cards, tables, checklist, avatars, login, errors, empty states); rank history timeline on profiles and My space; locked/unlocked filter in the Gallery; initials when a photo fails to load; offline notice; header no longer overflows at 861-1320px.

**Architecture.** Themes: tokens in themes.css, chosen in Settings, applied by boot.js; finish.css uses the same tokens. Animation: CSS transform/opacity plus the per-feature scripts; reduced motion is honoured. Ranks: rank_defs thresholds (part 4). Milestones: derived from approved reports (parts 5, 6).

**Database.** No migration (stays v6), no writes, no new dependencies or environment variables. The timeline replays the session on each profile view.

**Limits.** Timeline covers the current session and uses today's thresholds. No dates before it. The Gallery lists the titles since "Final fixes". Analytics gained no new daily/weekly charts. Characters, charts and settings controls are as built earlier.

**Deploy (only after your approval).** Back up; if part 4 is not deployed, follow its preview steps; commit these files to the repository Render builds (DEPLOY-RENDER.md). Rollback: revert the commit.

# Phase 5, part 8: design quality
**Added.** web_static/quality.css, tests/test_phase5_quality.py. **Modified.** web_theme.py, PHASE5-UPGRADE.md. **Removed.** none.

**What.** Loaded after all other styles: line heights and line length, section heading size, a card/control radius hierarchy instead of pills, primary/secondary/ghost buttons, theme-coloured focus, navigation and filter states, consistent header icon strokes, larger small buttons on phones.

**Database, bot, scoring, dependencies, environment variables.** Unchanged (schema stays v6).

**Tests.** 446 passed. Headless Chromium: 13 pages, four themes, 360px and 1100px, no sideways scrolling or script errors. Screenshots reviewed for the leaderboard only (Arcane, Ivory, 360px). libSQL (Turso) layer not re-run for this part.

**Deploy (only after your approval).** Back up; if part 4 is not deployed, follow its preview steps; commit these files to the repository Render builds (DEPLOY-RENDER.md). **Rollback.** Revert the part 8 commit.

# Phase 5, part 9: mobile responsiveness
**Added.** web_static/mobile.css, tests/test_phase5_mobile.py. **Modified.** web_theme.py, PHASE5-UPGRADE.md. **Removed.** none.

**What.** Compact leaderboard cards; lighter, faster podium on phones; 44px touch targets; notch safe areas; two-column menu on tablets and landscape phones; page scroll locked behind the menu; wrapping tabs; larger chart labels; fixes for oversized rank chips, off-centre initials and 320px overflow.

**Telegram Mini App.** The project has no Mini App integration (no Telegram script, no web_app button), so none was added. It would need a Content-Security-Policy change and approval.

**Database, bot, scoring, dependencies, environment variables.** Unchanged (schema stays v6).

**Not tested.** Real iPhone/Android devices, Safari, Telegram's in-app browser, libSQL (Turso) layer.

**Deploy (only after your approval).** Back up; if part 4 is not deployed, follow its preview steps; commit these files to the repository Render builds (DEPLOY-RENDER.md). **Rollback.** Revert the part 9 commit.

# Phase 5, part 10: accessibility and performance
**Added.** tests/test_phase5_accessibility.py. **Modified.** web.py, web_charts.py, web_me.py, web_static/app.js, web_static/themes.css, web_static/finish.js, PHASE5-UPGRADE.md. **Removed.** none.

**What.** Named, focusable chart points; decorative tooltip hidden from screen readers; phone menu takes focus, returns it on Escape and closes when focus leaves the header; heading order, table header and landmark fixes; darker Ivory gold text; lazy avatars; gzip for public HTML (private pages are never compressed because they carry form tokens).

**Database, bot, scoring, dependencies, environment variables.** Unchanged (schema stays v6).

**Deploy (only after your approval).** Back up; if part 4 is not deployed, follow its preview steps; commit these files to the repository Render builds (DEPLOY-RENDER.md). **Rollback.** Revert the part 10 commit.

# Phase 5, part 11: backward compatibility
**Added.** tests/test_phase5_compat.py. **Modified.** PHASE5-UPGRADE.md. **Removed.** none. No application code changed.

**Checked.** A populated schema v5 database upgrades to v6 with every existing record unchanged and existing rank thresholds kept; a pre-migration backup is made; after switching sessions, older reports remain and older profiles open at `/participant/<id>?s=<session>`.

**Tests.** SQLite: 452 passed. libSQL (Turso) layer on a local file: 451 passed, 1 failed (`test_website_never_modifies_the_database`: the wrapper has no `iterdump`; known since part 5). Headless Chromium on demo data: 14 public pages, four themes, 360px and 1100px (112 loads): status 200, chosen theme kept, no script errors, no sideways scrolling. JavaScript and Python syntax checks passed.

**Not tested.** Live Telegram, a real Turso server, real phones, Safari, signed-in pages in a browser (covered by HTTP tests only).

**Deploy.** Nothing new beyond earlier parts. Back up; if part 4 is not deployed, follow its preview steps and check `/ranks`.

# Final fixes
The Gallery and `/achievements` list all study-hour and streak titles; a lifetime consecutive-day streak was added; private Telegram notices were added for rank upgrades and titles. Schema stays v6. Details, test results and limits: `PHASE5_FINAL_REMEDIATION_REPORT.md`.
