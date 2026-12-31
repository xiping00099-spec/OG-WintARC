"""web_me.py - HTML for the participant login page and "My space" (profile photo + interactive checklist). Rendering only."""
from web_theme_base import q

NOTICES = {"photo": "Profile photo updated. It now shows everywhere.", "photo_removed": "Profile photo removed.",
           "tick": "Saved.", "loggedout_all": "You were logged out everywhere."}


def avatar_html(token, name, size=64, cls="avatar"):
    initials = "".join(w[0] for w in name.split()[:2]).upper() or "?"
    if token:
        return (f'<img class="{cls}" src="/avatar/{q(token)}.jpg" loading="lazy" decoding="async" width="{size}" height="{size}" alt="Profile photo of {q(name)}" '
                f'style="width:{size}px;height:{size}px">')
    return f'<span class="{cls} {cls}-initials" style="width:{size}px;height:{size}px;font-size:{size * 0.38:.0f}px" aria-hidden="true">{q(initials)}</span>'


def login_page(state, token="", message=""):
    """state: 'ok' (show the button), 'none' (no token: explain), 'bad' (used / expired / unknown)."""
    if state == "ok":
        inner = ('<p class="muted">You asked to log in to WINTER ARC. Press the button to continue.</p>'
                 f'<form method="post" action="/login"><input type="hidden" name="t" value="{q(token)}">'
                 '<button class="btn" type="submit">Log in</button></form>'
                 '<p class="muted small" style="margin-top:14px">This link works once and expires soon. Never forward it: whoever opens it can act as you.</p>')
    else:
        why = message or ("This login link has expired or was already used." if state == "bad" else "Participants log in with a one-time link from the bot.")
        inner = (f'<div class="notice{" bad" if state == "bad" else ""}" role="alert">{q(why)}</div>'
                 '<p class="muted">Open the WINTER ARC bot in Telegram and send <b>/weblogin</b>. It replies with a fresh link.</p>')
    return f'<div class="login reveal"><div class="eyebrow">Participant login</div><h1 class="h1" style="margin:6px 0 18px">Welcome back</h1>{inner}</div>'


def _tick_form(csrf, item, can_tick):
    mark = "✓" if item["done"] else ""
    text = q(item["text"])
    if not can_tick:
        return f'<li class="ck {"done" if item["done"] else "todo"} ro"><span class="ck-box" aria-hidden="true">{mark}</span><span>{text}</span></li>'
    return (f'<li class="ck {"done" if item["done"] else "todo"}"><form method="post" action="/me/tick" class="ck-form">'
            f'<input type="hidden" name="csrf" value="{q(csrf)}"><input type="hidden" name="item" value="{int(item["id"])}">'
            f'<button type="submit" class="ck-btn" aria-pressed="{"true" if item["done"] else "false"}">'
            f'<span class="ck-box" aria-hidden="true">{mark}</span><span class="ck-text">{text}</span></button></form></li>')


def checklist_block(view, title, csrf, can_tick, note=""):
    if view is None:
        return (f'<div class="card soft"><div class="eyebrow">{q(title)}</div><p class="muted">No targets set yet. Create them in the bot with '
                '<b>/target</b>.</p></div>')
    items = "".join(_tick_form(csrf, i, can_tick) for i in view["items"])
    body = f'<ul class="ck-list">{items}</ul>' if view["total"] else '<p class="muted small">Picture only: no tasks were listed.</p>'
    img = ""
    m = view["media"]
    if m is not None and m["data"]:
        img = f'<a class="ck-img" href="/media/{q(m["token"])}.jpg" target="_blank" rel="noopener"><img src="/media/{q(m["token"])}.jpg" loading="lazy" alt="Target image"></a>'
    return (f'<div class="card ck-card"><div class="eyebrow">{q(title)}</div><h3 class="h2" style="margin:2px 0 10px">{view["done"]} of {view["total"]} done · {view["pct"]}%</h3>'
            f'{body}{img}<p class="muted small">{q(note)}</p></div>')


def me_body(user, csrf, photo_token, blocks, public_url, notice="", error="", mascot=""):
    flash = (f'<div class="notice" role="status">{q(notice)}</div>' if notice else "") + (f'<div class="notice bad" role="alert">{q(error)}</div>' if error else "")
    remove = (f'<form method="post" action="/me/photo/remove" style="display:inline"><input type="hidden" name="csrf" value="{q(csrf)}">'
              '<button class="btn ghost" type="submit">Remove photo</button></form>') if photo_token else ""
    photo = (f'<section class="section"><div class="head"><h2 class="h2">Profile photo</h2></div><div class="card me-photo">{avatar_html(photo_token, user["display_name"], 96)}'
             f'<div class="grow"><form method="post" action="/me/photo" enctype="multipart/form-data" class="form-row">'
             f'<input type="hidden" name="csrf" value="{q(csrf)}"><label class="sr-only" for="photo">Choose a picture</label>'
             '<input id="photo" type="file" name="photo" accept="image/jpeg,image/png,image/webp" required>'
             '<button class="btn" type="submit">Upload</button></form>'
             f'<p class="muted small">JPEG, PNG or WebP, up to 5 MB. It is cropped to a square and shown publicly on the website and in group announcements. {remove}</p></div></div></section>')
    targets = f'<section class="section" id="targets"><div class="head"><h2 class="h2">My targets</h2></div><div class="ck-grid">{blocks}</div></section>'
    out = (f'<div class="page-head reveal"><div class="person">{avatar_html(photo_token, user["display_name"], 72)}<div class="meta"><div class="eyebrow">My space</div>'
           f'<h1 class="h1" style="margin-top:4px">{q(user["display_name"])}</h1></div></div>{mascot}'
           f'<div class="btn-row"><a class="btn ghost" href="{q(public_url)}">My public profile</a>'
           f'<form method="post" action="/logout" style="display:inline"><input type="hidden" name="csrf" value="{q(csrf)}"><button class="btn ghost" type="submit">Log out</button></form>'
           f'<form method="post" action="/me/logout-all" style="display:inline"><input type="hidden" name="csrf" value="{q(csrf)}"><button class="btn ghost" type="submit">Log out everywhere</button></form></div></div>')
    return out + flash + targets + photo
