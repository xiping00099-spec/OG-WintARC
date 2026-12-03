# WINTER ARC — Phase 2.5 upgrade guide

Builds on Phase 1 and Phase 2 (nothing rebuilt). Phase 2.5 adds your five requirements:
**(1) personal target checklists, (2) admin custom points, (3) report-date correction, (4) integration/safety, (5) the Creator page redesign.**
Phase 3 (daily/weekly/session announcements, website participant login + profile photos) and Phase 4 (podium, glow, gallery, dashboards, monitoring) are still to come and will reuse what is built here (`media.py`, `targets.py`, `adjustments.py`, `web_characters.py`).

## 1. Personal daily target checklist
* **Removed:** the questions about planned study hours and planned questions. Old targets are **kept** and still readable in the history (bot and website); nothing was deleted.
* **Telegram `/target`:** pick today or tomorrow → send tasks one by one (one message = one task) → after each task the buttons **Add another · Finish · Cancel** (+ Remove last / Remove image) → **preview** → **Confirm**. You can send a **picture** (a photo, or an image file) instead of a checklist, or with it.
* **Edit** a day's list until that day's target deadline (session setting, default 09:00 IST): `/target` → *Edit this list* (ticks you already made are kept). A list created after the deadline is allowed but marked late and then cannot be edited. Every previous version is kept (`target_list_history`).
* **Tick tasks** with `/mytargets` (today; tomorrow's list is shown but locked until that day) until the report deadline; `/targethistory` lists recent days with completion %.
* **Website:** each profile shows today's (and tomorrow's) checklist as a card with a progress ring, "x of y tasks done", filter chips (All / Pending / Done), the image, plus an *Earlier days* history (old-style plans included). The leaderboard's "Today's target" column shows "3 of 5 tasks · 60%". Without JavaScript every task is simply visible.
* **Separation (hard requirement):** completion never feeds points, penalties, daily status or streaks. Proven two ways: `targets.py` does not import `scoring` and no scoring/penalty/streak code reads the checklist tables (a test inspects the source), and a test ticks 0% → 100% → 0% and compares every number.
* **Images:** validated by decoding (JPEG/PNG/WebP only), refused: SVG/GIF/HTML/animated/corrupt files, >5 MB uploads, >36 megapixels (decompression bombs, checked before decoding). Re-encoded as a clean JPEG (EXIF/GPS dropped), ≤150 KB, stored **in the database** (base64 text) so they survive Render restarts and work identically on SQLite and Turso. Served only through random 24-character tokens, only while the list is visible.
* **Moderation:** `/hidetarget <participant> <date> <reason>` / `/unhidetarget` (confirmed, audited, participant notified). Hidden content disappears from the bot and website but is kept for the record.
* **The morning reminder** no longer nags people who already made a checklist or attached a picture.
* **Not in this release:** ticking tasks **on the website**. The site is public and has no participant login, so anyone could tick someone else's tasks. Ticking happens in Telegram; the website shows it live. Participant login (a one-time link sent by the bot) arrives in Phase 3 together with profile-photo upload and can then add website ticking.

### Backups and pictures (please read)
Images live in the `media` table. A Telegram backup file is limited to 50 MB, so **by default backups keep every picture's row but not its bytes** (`bot_settings.backup_include_media = 0`). A restore never overwrites pictures the database still has. If Turso itself were lost, scores/reports/targets would be restored but pictures would show as missing. Set `backup_include_media` to `1` if you prefer complete backups and your data is small.

## 2. Admin custom points
`/adjust <participant id or name> <amount> <reason>` → review screen (amount, reason, **net points before → after**) → **Confirm** → stored permanently with admin id, participant, amount, reason and timestamp; the participant is told with the reason.
`/adjustments [participant]` shows the history; `/revokeadjust <id> <reason>` reverses one (audited; the row stays, marked reversed, and stops counting). Amount is a whole number, non-zero, within ±500 (`adjust_max` setting), reason required.
Kept **separate** from automatic scoring and from the `penalties` table, but **included** in net points everywhere (leaderboards, ranks, charts, Excel: new columns *Milestone bonus* and *Admin adjustments*, sheet *Point Adjustments*, admin web page section). Session-scoped; blocked once a session is finalised (its results are frozen).

## 3. Report date correction
`/movereport <participant> <current date> <new date> <reason>` → a review screen showing **old and new dates**, the original submission time, and exactly what will happen to both dates → **Confirm**.
* The report keeps its original submission timestamp, content and history; the move is recorded in `report_history`, `report_date_changes` (admin, reason, old/new date, timestamp) and the audit log.
* Only one report per participant and date; the target date must be inside the session and not in the future; rejected reports cannot be moved; finalised sessions are frozen.
* **Cannot bypass deadlines:** a participant-submitted report may only move to a date it could still have been submitted for *on time at its original submission moment* (and never to a date after the day it was submitted). Admin-entered reports follow the admin rules (any past day in the session).
* **Consequences are recalculated:** the old date, now without a report, gets the automatic RED −5 if the deadline job would have applied one (after `autored_from`, deadline passed, enrolled); an automatic missed-report RED on the new date is reversed; partial-day penalties follow the report; statuses, points and streaks are derived and update by themselves. The whole change is one transaction (a failure leaves nothing half-done).

## 4. Integration and safety
Migration **v4** is additive (new tables `media`, `target_lists`, `target_items`, `target_list_history`, `point_adjustments`, `report_date_changes`; new settings). Existing rows are untouched (a test migrates a realistic v3 database and compares every table). Restore handles old backups. `tools/preview_migration.py <backup>` proves it on **your** backup before you deploy. All new bot features have website/export counterparts (see above) and the same data feeds both.

## 5. Creator page
Rebuilt as a cinematic, premium page in the black/violet/gold identity. **All existing creator information is preserved verbatim**: the name (custom font), the `@TalkToArcane` link, both paragraphs, the four principles, Dr. Arc, the contact line and the footer credit. **No creator details were invented**: new sections describe only the *project* and show **live database numbers** (sessions, participants, approved reports, verified hours, milestones, badges earned); a test forbids invented-credential wording and any external link other than the Telegram one.
* **Opening:** a gate with an *Awaken the Phoenix* button (and *Skip*). On click an original Phoenix emerges, **flies across the whole screen with a violet/gold particle ribbon**, lands in the designated spot above the creator's name with a spark burst, and the content fades in. Plays once per browser tab; *Replay the Phoenix* at the bottom; Escape or Skip ends it.
* **Characters:** original Phoenix, Study Owl and Arc Fox (inline SVG, `web_characters.py`), floating subtly beside sections with gentle parallax and small reactions when hovered/tapped. On narrow screens they sit between sections and can never cover text (verified).
* **Sections:** introduction, the belief and four principles, project showcase (bot, website, sessions & archive, ranks & badges), live numbers, contact.
* **Accessibility & robustness:** the gate is a labelled dialog with focus handling; art is hidden from screen readers; with **reduced motion** (or the opening scene set to "never") there is no film and a still, complete page; with JavaScript disabled or if `creator.js` fails to load the page is fully visible (a CSS fail-safe releases it); the content is never hidden in the HTML itself.
* **Lightweight:** no libraries, images or fonts: ~11 KB script + ~12 KB CSS (own files, loaded only on this page), one canvas, capped particle counts and pixel ratio, paused when the tab is hidden; animated blur/filters were deliberately avoided after measurement.

## 6. Verification — what was and was not tested
* **339 tests pass on SQLite; 338 pass on the libSQL (Turso) code path** — the 1 failure (`test_website_never_modifies_the_database`) fails identically on your original release (the wrapper lacks `iterdump`).
* **The project's real-browser suite was run (finally): 132/132 checks pass**, plus a new **24-check Creator-page browser test** (gate, full film, once-per-tab, replay, Skip/Escape, reduced motion, "never", JavaScript off, script blocked, no overlap of characters over text on desktop and a 360 px phone, poke reactions). Run them with `tests/browser/README.md`.
* I reviewed screenshots of the animation frame by frame (deterministic stepped clock) on desktop and a phone-sized screen and fixed what they showed (a dotted trail, a fox covering a heading, an owl covering text on phones, expensive animated blur/filters).
* **Performance (honest numbers):** in this software-rendered headless browser the flight ran at ~55 fps desktop and ~50 fps phone emulation, 16.8 ms p95 frame time, with single short stalls at start and landing. **Real devices (especially low-end Android phones) were NOT tested**; the budget decisions above are the mitigation.
* **Not tested:** real Telegram (photo uploads were exercised with a faked download), your real Turso data, Render, real devices.

## 7. Limits and decisions to review
1. Participants tick tasks in **Telegram**, not on the website (reason above).
2. Pictures are excluded from backups by default (reason above).
3. Public content: checklist text and pictures are public on profiles like the rest of the site; use `/hidetarget` if something is inappropriate.
4. A target list can only be created for **today or tomorrow**.
5. Rejected reports cannot have their date moved (they carry their own RED/−5): approve or correct first.
6. After a session is finalised, point adjustments and report moves are blocked (frozen results).
7. Unsaved checklist drafts live in memory (lost on a restart); saved lists are in the database.
