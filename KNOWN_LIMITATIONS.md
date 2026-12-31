# Known limitations (nothing hidden)

**Hosting and data**
* Free Render plan: database erased on restart/redeploy; service sleeps after ~15 idle minutes; bot offline while asleep (see `PERSISTENCE.md`).
* Restoring needs a computer with the project installed (`tools/restore_backup.py`); there is no restore button in the bot or website.
* The website's Admin page is read-only by design. Approvals, rejections, corrections, penalties and settings stay in Telegram.

**What could not be verified here**
* The bot has never been connected to real Telegram from this environment. Bot behaviour is tested through the real python-telegram-bot dispatcher with the network call replaced by a recorder.
* Nothing was deployed to Render, so the build on Render with the new files is untested. No new Python packages were added; the existing `requirements.txt` is unchanged.
* Browser tests ran only in headless Chromium with software rendering at 1280×800 and 390×844. Safari, Firefox, real iPhones/Android phones, and animation smoothness on mid-range Android were **not** tested. Animations use only opacity/transform and no blur filters to be cheap, but frame rates are unmeasured.
* The website uses modern CSS (`color-mix`, `<dialog>`, `inert`, view transitions). Very old browsers will lose some styling or the page-transition effect; the content stays usable.
* The arrow character "→" appears in two small places; in the test browser (very few fonts) it showed as a blank. Normal phones/computers have it.

**Turso**
* **Real Turso connectivity is unverified.** The build environment cannot reach Turso. All Turso-layer tests run on a local libSQL file through the same code; that proves the compatibility layer, NOT the network behaviour (latency, remote transactions, reconnects). Run `tools/turso_check.py` (see `TURSO-SETUP.md`).
* Every query becomes a network call: expect bot replies to be slower than with the local file. A slow Turso call blocks the bot while it runs.
* If Turso is down the website shows a 503 page and the bot says the database is unavailable; the app never switches to a local file. A failed write is never retried automatically; the participant is told whether it was saved and can press Try again.
* Turso free-plan limits (storage, rows read/written per month) apply; check turso.tech/pricing. Exceeding them requires upgrading.
* Off-site backups are sent as files to a Telegram group; Telegram keeps them until you delete them. The 30-day retention of local copies is temporary on Render Free.
* Backups and restore are only as good as the last successful backup; the website Admin page shows when it last succeeded.

**Design/behaviour notes**
* The creator name uses small-capital letters ("Aʀcᴀɴᴇ"); they are drawn from a bundled 3 KB font so they look the same everywhere, as larger capitals rather than tiny ones.
* Preferences (opening scene, reduced motion) are stored in the visitor's browser. In private-browsing mode the opening scene may show again on each visit.
* Public pages are cached for 5 seconds, so a freshly approved report can take a few seconds to appear.
* Dr. Arc only reflects study progress; it gives no medical advice.
* Reminders and the nightly backup only run while the service is awake.
* Milestone awards, badges and finalised results are permanent once written; correcting a report later does not revoke them.
* A session's automatic finalisation, badge messages and the admin summary need the bot to be awake after 10:00 IST on the day after the session ends (it catches up when it wakes). Group announcements and the session image report are Phase 3 (see PHASE3-UPGRADE.md).
* Streak Freezes and milestones are computed from the stored reports; a participant can see a streak change if an admin corrects an old report (the freeze ledger voids, never deletes, events that stop being true).
* Target checklists are ticked in Telegram; the public website shows them read-only; a logged-in participant can tick their own tasks on the website (`/me`). Pictures are stored in the database and left out of backups by default (`backup_include_media`).
* The Creator page animation was measured only in a software-rendered desktop browser, not on real phones; with reduced motion, JavaScript off or the opening scene set to "never" it is a still page.

**Phase 3**
* Telegram delivery of announcement pictures, group permissions and how the cards look inside the Telegram app were not tested against real Telegram.
* Announcement delivery is at-least-once (a crash at the worst moment could duplicate one, never lose it). After a long outage only the latest day/week is posted.
* Profile photos are public (website, announcements) once uploaded; only the current photo is served. Names with emoji/non-Latin letters may show as boxes in the pictures.
* Website logins need `PUBLIC_URL` for `/weblogin`. A participant's website session ends when they log out, after 14 days, or when they are deactivated.

**Phase 4**
* Effects and charts were checked in Chromium only (not Safari/Firefox) and not with a screen reader.
* The data-loss watch compares with the previous run (every 6 hours); a loss and a restore inside one interval can be missed. Use `/health ack` after intended deletions.
* On Turso, `quick_check` / `foreign_key_check` may not be supported by the driver; the monitor then shows a warning ("not available") instead of a result.
* Rank history for past days orders ties by verified minutes, then name (the leaderboard also uses longest streak). Rank *numbers* are always identical to the leaderboard.

**Phase 5 final fixes**
* The lifetime streak only counts days recorded in sessions the person belonged to. A date covered by none of them breaks it; nothing is assumed. Admin-declared holidays and health-excused days are neutral: they neither count nor break.
* Telegram rank and title notices are sent at most once and are not retried after a failed delivery. They have not been tested against real Telegram.
* Titles are calculated from current records, so correcting a report can lock a title again. A notice already sent is not withdrawn or repeated.
* A title and a lifetime bonus-free milestone can mark the same event (for example 50 hours), so a person may get both messages.
* Recording pre-existing ranks and titles is silent, including anything first reached between the deploy and the bot's first check.
