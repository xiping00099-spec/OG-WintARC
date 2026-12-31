import re
from pathlib import Path
import pytest
S = Path(__file__).resolve().parent.parent / "web_static"
CSS = (S / "themes.css").read_text()
NAMES = ("arcane", "ivory", "frost", "emerald")

def tokens(n):
    return dict(re.findall(r"--([\w-]+):([^;}]+)", re.search(r"^\[data-skin=%s\][^{]*\{(.*)\}$" % n, CSS, re.M).group(1)))

def lum(h):
    c = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    c = [x / 12.92 if x <= .04045 else ((x + .055) / 1.055) ** 2.4 for x in c]
    return .2126 * c[0] + .7152 * c[1] + .0722 * c[2]

@pytest.mark.parametrize("name", NAMES)
def test_text_contrast_meets_aa(name):
    t = tokens(name)
    pairs = [(f, b) for f in ("ink", "ink-2", "muted", "accent-text") for b in ("bg", "surface", "soft")] + [("accent-ink", "accent")]
    for f, b in pairs:
        hi, lo = sorted((lum(t[f]), lum(t[b])), reverse=True)
        assert (hi + .05) / (lo + .05) >= 4.5, (name, f, b)

def test_persistence_is_wired():
    boot, app = (S / "boot.js").read_text(), (S / "app.js").read_text()
    assert "get('wa.skin')" in boot and "store.set('wa.skin'" in app
    assert all(f"'{n}'" in boot for n in NAMES)
