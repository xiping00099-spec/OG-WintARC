"""Phase 5 (3): podium rings, orbiting characters and leaderboard rows."""
from pathlib import Path

from test_phase4_effects import call, fill, site  # noqa: F401

STATIC = Path(__file__).resolve().parent.parent / "web_static"


def test_each_place_gets_ring_orbit_and_particles(site, conn, session):
    fill(conn, session, [("Third", 600)])
    html = call(f"{site.base}/leaderboard")[1]
    assert html.count('class="pod-ring"') == 3 and html.count('class="orb"') == 6 and html.count('class="motes"') == 3
    assert "board-rest" in html and "/static/podium.css" in html and 'id="cg-night"' in html
    for name in ("podium.css", "podium.js"):
        assert call(f"{site.base}/static/{name}")[0] == 200


def test_entrance_plays_once_and_pauses_offscreen():
    js = (STATIC / "podium.js").read_text()
    assert "sessionStorage" in js and "IntersectionObserver" in js
