# Phase 3 upgrade (announcements, participant login, profile photos)

Schema **v5** (additive). Nothing existing is changed: participants, IDs, reports, points, penalties, achievements, badges, checklists and
session history are untouched. A backup copy is taken automatically before the migration runs (`arc-pre-migration-v4-*.db`).

## What is new
| Area | Files | Summary |
|---|---|---|
| Rank history engine | `rankhistory.py` | Points and rank as of any past day. Tested to equal `Summary.net_points` / the leaderboard exactly. Reused by Phase 4 charts. |
| Announcements | `announcements.py`, `announce_images.py`, `phase3_bot.py` | Daily Top 5, weekly Top 5, session report, achievements card, posted as pictures to one group. |
| Profile photos | `photos.py`, `media.py` | `/photo` in Telegram, upload on the website; one service, so both stay in sync. Shown on the website and in announcements. |
| Participant login | `webauth.py`, `web_me.py`, `web.py` | `/weblogin` in the bot -> one-time link -> **My space**: photo upload, **tick your checklist on the website**. |

New bot commands: `/photo`, `/removephoto`, `/weblogin`, admin `/announce` (status, here, on/off, preview, redo, retry, set, time).

## Turning announcements on (nothing is posted until you do this)
1. Add the bot to the announcement group and make sure it may post.
2. In the group (as an admin): `/announce here`
3. In a private chat with the bot: `/announce status`, optionally `/announce preview daily`, then `/announce on`
Only results from `announce_from` (the day the upgrade was installed) onward are ever announced; nothing older is posted.

## Decisions to review
1. **Daily Top 5 = overall standing at the end of that day** (net points), with that day's gain and the rank movement arrow. The **weekly Top 5 ranks points earned during the Mon-Sun week** (overall movement shown as the arrow). Tell me if you want daily to rank "points earned that day" instead.
2. **Timing:** a day is announced at 10:15 IST the next day, i.e. after the 10:00 report deadline, so approvals made before the deadline are included. Weekly: Monday 10:30. Changeable with `/announce time`, never earlier than the deadline. Numbers are frozen when planned; `/announce redo daily 2026-11-09` regenerates after late approvals.
3. **Catch-up:** after downtime only the latest due day/week is posted; older ones are stored as `skipped` (never spammed).
4. **Delivery is at-least-once** with retries (5 min, 15 min, 1 h, 3 h, 6 h). In the worst case (a crash between Telegram accepting a picture and the database recording it) one announcement could appear twice; it can not be lost silently. After 6 failures admins get one alert and `/announce retry` requeues.
5. **Photos are public by design** (website + group announcements), because a participant uploaded them. They can remove them any time; admins can too (`/removephoto <participant id>`). A replaced/removed photo's bytes are erased; only its history row remains.
6. **Backups always include profile photos** (small, unrecreatable) even though large target pictures are still left out by default.
7. **Login is Telegram-proven and passwordless.** Links are single-use, expire in 10 minutes, at most 5 per hour, only hashes are stored, restoring a backup wipes all logins. The website now has one small write path (login, photo, tick); it uses the same domain functions as the bot, so the rules are identical (own tasks only, from the target day until that day's report deadline).
8. `Origin: null` is accepted on form posts because the site sets `Referrer-Policy: no-referrer` (keeps the login token out of Referer headers); protection is `SameSite=Strict` + a per-session CSRF token. (A real browser run found this; Python tests alone had missed it.)

## Settings (bot_settings, all editable through `/announce`)
`announce_enabled` (0), `announce_chat_id`, `announce_from`, `announce_{daily,weekly,session,achievements}_enabled`, `announce_daily_time` 10:15,
`announce_weekly_time` 10:30, `web_login_minutes` 10, `web_session_days` 14. `PUBLIC_URL` (or Render's own URL) must be set for `/weblogin`.

## Rollback
Code: redeploy the previous release. The v5 tables are simply unused by the old code (it refuses a newer schema, so restore the
`arc-pre-migration-v4-*.db` copy or a backup if you go back; see BACKUP-RESTORE.md).

## Verification (honest)
* Automated: 52 new tests (rank history, photos, announcements, auth, website over real HTTP, Telegram dispatcher). Full suite passes on SQLite;
  on the Turso-compatible libSQL backend everything passes except `test_website_never_modifies_the_database`, which **also fails on the
  Phase 2.5 baseline** (a missing `iterdump` in the libSQL wrapper): not a regression.
* Real headless Chromium: login button, redirect, tick, photo display, no JavaScript errors, no sideways scroll at 1280 px and 390 px.
* **Not verified:** real Telegram (image delivery, group permissions, how the cards look inside the Telegram app), real Turso, Render. Images were
  inspected as files only. Names with emoji or non-Latin letters may draw as boxes (bundled font), as in the existing charts.
