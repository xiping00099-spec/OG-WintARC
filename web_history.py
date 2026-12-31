"""Phase 5 part 7 - rank progression timeline. Read-only, derived from rankhistory on each view."""
import achievements
import rankhistory
import web_badges as wb
from web_theme_base import q


def rank_timeline(ctx, pid) -> str:
    h = rankhistory.build(ctx.conn, ctx.session, ctx.summaries, ctx.today)
    ranks = achievements.list_ranks(ctx.conn)
    if not h.dates or pid not in h.cum or not ranks:
        return ""
    steps, last = [], None
    for d, pts in zip(h.dates, h.cum[pid]):
        r = achievements.rank_for(ranks, pts)
        if r["key"] != last:
            steps.append((d, pts, r))
            last = r["key"]
    items = "".join(
        f'<li style="--rk:{q(wb.color_of(r["color"]))}"><i aria-hidden="true">{wb.tier(r["key"])}</i><div><b>{q(r["name"])}</b>'
        f'<span>{d.day} {d:%b %Y}, {pts} points</span></div></li>' for d, pts, r in reversed(steps))
    return ('<section class="section"><div class="head"><h2 class="h2">Rank history</h2></div>'
            f'<ol class="timeline card">{items}</ol><p class="muted small">Every rank change this session, newest first, '
            'using today’s rank thresholds.</p></section>')
