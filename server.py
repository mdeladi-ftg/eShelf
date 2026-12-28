"""Bookshelf: old Kindles and tablets that draw the covers of your Audiobookshelf books.

GET /                         the control page: every screen in the group, and its settings
GET /screen                   turns any browser into a screen
GET /cover/...                a small cover, for the control page
GET /source                   the code this server is running, which the license asks for
GET /next?id=...&w=...&h=...  a screen checking in. When its book is due it gets a new one, in its own size:
                              how many points there are (4 bytes, negative to skip
                              the drawing and go straight to the shading), the points to draw in order (x and y, 2 bytes
                              each, -1 for a gap in the line), then the cover (1 byte a pixel in gray, or
                              3 in color).
                              Otherwise it gets 204, nothing new. Refresh says when to check in again, in seconds,
                              and Draw-Seconds how long to take from a blank screen to the finished cover.
      &new=1                  it wants a book right away
      &drawing=1              it is still drawing, so only the Next book button or a change of libraries matters
      &battery=87             its battery, in percent
      &gaps=1                 it understands gaps in the line
      &color=1                it can show color. With 0 it starts in gray, but can be switched on the control page
GET /bye?id=...               a screen closing
POST /settings                saves one screen's settings, from the control page
POST /skip                    gives one screen its next book early, from the control page
POST /remove                  drops a screen that has gone quiet, from the control page

There is no login, so keep it on your home network.
"""
import configparser
import html
import io
import json
import math
import os
import random
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

import etch

HERE = Path(__file__).parent
STATE = Path(os.environ.get("STATE_DIRECTORY", HERE))  # systemd sets this
PORT = 8400
SOURCE = "server.py", "etch.py", "screen.html", "requirements.txt", "LICENSE"  # never settings.ini, which has the API key
CHECK_IN = 5  # seconds
DRAW_SECONDS = 60  # until changed on the control page
DRAWN = set(etch.STYLES) - set(etch.REVEALS) - {"picture", "random"}  # the styles that need a drawing made ahead of time
GAP = 65535  # stands for a gap in a saved drawing
QUIET = 120  # a screen not heard from for this many seconds is shown as not answering
AHEAD = 10  # drawings to have ready for a screen, on top of one for every other screen
KEEP = 500  # drawings to keep, at about 180 KB each
GONE = 600  # a screen not heard from for this many seconds has left


class Shelf:
    def __init__(self, address, api_key):
        self.address, self.api_key = address.rstrip("/"), api_key

    def get(self, path):
        request = urllib.request.Request(self.address + path, headers={"Authorization": "Bearer " + self.api_key})
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.read()

    def books(self):
        """The names of the libraries, and every book with a cover. A book's version changes when it is edited."""
        libraries, books = {}, {}
        for library in json.loads(self.get("/api/libraries"))["libraries"]:
            if library["mediaType"] == "book":
                libraries[library["id"]] = library["name"]
                for i in json.loads(self.get(f"/api/libraries/{library['id']}/items?minified=1"))["results"]:
                    if i["media"]["coverPath"] and not i["isMissing"]:
                        books[i["id"]] = {"library": library["id"], "title": i["media"]["metadata"]["title"] or "Untitled",
                                          "version": i["updatedAt"]}
        return libraries, books

    def cover(self, book_id, width, color=False):
        """The cover image, or None if it is gone or unreadable."""
        try:
            # Ask by width: given only a height, Audiobookshelf squeezes the cover to 400 wide.
            data = self.get(f"/api/items/{book_id}/cover?width={width}&format=jpeg")
            return Image.open(io.BytesIO(data)).convert("RGB" if color else "L")
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
        except (Image.UnidentifiedImageError, Image.DecompressionBombError):
            pass


def fit(cover, w, h):
    """The cover at the biggest size that fits, and where its top left corner goes."""
    cover = ImageOps.autocontrast(ImageOps.contain(cover, (w, h), Image.Resampling.LANCZOS), cutoff=1, preserve_tone=True)
    return cover, ((w - cover.width) // 2, (h - cover.height) // 2)


def styles_of(k):
    """The styles this screen can get next."""
    style = k.get("style", "line")
    if not k.get("gaps"):
        return ["picture" if style == "picture" else "line"]
    return [s for s in etch.STYLES if s not in ("picture", "random")] if style == "random" else [style]


class Group:
    """Which screens are showing what, and how each one is set up."""

    def __init__(self, shelf, library, minutes):
        self.shelf, self.library, self.minutes = shelf, library, minutes  # the last two are for new screens
        self.lock = threading.Lock()
        self.libraries, self.books = {}, {}
        self.waiting = 0  # drawings that aren't ready yet
        self.unusable = set()  # drawings that can't be made, as the cover is broken
        self.changed = threading.Event()  # different drawings may be needed
        record = STATE / "screens.json"
        self.screens = json.loads(record.read_text()) if record.exists() else {}
        for k in self.screens.values():
            k["seen"] = time.time()  # after a restart, screens are still showing their books

    def save(self):
        draft = STATE / "screens.tmp"
        draft.write_text(json.dumps(self.screens))
        draft.replace(STATE / "screens.json")

    def here(self):
        """The screens in the group. Call with the lock held."""
        for k in self.screens.values():
            if k["here"] and time.time() - k["seen"] > GONE:
                self.leave(k)
        return {id: k for id, k in self.screens.items() if k["here"]}

    def leave(self, k):
        k.update(here=False, book=None, before=None)

    def file(self, book, style):
        return STATE / f"{book}-{self.books[book]['version']}-{style}.line"

    def refresh(self):
        """Look for new books and get the drawings ready. Slow, so it runs in the background."""
        self.changed.clear()
        self.libraries, self.books = self.shelf.books()
        with self.lock:
            setups = [(self.libraries_of(k), styles_of(k), {b: n for n, b in enumerate(k["shown"])})
                      for k in ({"libraries": [], "shown": []}, *self.screens.values())]
        # A drawing takes about 10 seconds, so only make them for the books each screen gets to next.
        drawn = set(STATE.glob("*.line"))
        soon = {}
        for libraries, styles, shown in setups:
            for style in DRAWN.intersection(styles):
                books = [b for b, about in self.books.items() if about["library"] in libraries and self.file(b, style) not in self.unusable]
                books.sort(key=lambda b: (shown.get(b, -1), self.file(b, style) not in drawn, random.random()))
                soon.update({self.file(b, style): (b, style) for b in books[:AHEAD + len(setups)]})
        missing = [soon[file] for file in soon if file not in drawn]
        self.waiting = len(missing)
        for book, style in missing:
            cover = self.shelf.cover(book, 600)
            if cover:
                cover = fit(cover, 600, 800)[0]
                points = etch.draw(cover, style) / cover.size * (GAP - 1)  # across the cover, to suit any screen
                draft = STATE / "draft"
                draft.write_bytes(np.nan_to_num(points, nan=GAP).round().astype("<u2").tobytes())
                draft.replace(self.file(book, style))
            else:
                self.unusable.add(self.file(book, style))
            self.waiting -= 1
        if not self.books:
            return
        current = {self.file(b, style) for b in self.books for style in DRAWN}
        files = sorted(STATE.glob("*.line"), key=lambda f: (f in soon, f in current, f.stat().st_mtime))
        for n, old in enumerate(files):
            if old not in current or old not in soon and len(files) - n > KEEP:
                old.unlink()

    def libraries_of(self, k):
        return ([id for id in k["libraries"] if id in self.libraries]
                or [id for id, name in self.libraries.items() if name.lower() == self.library.lower()])

    def check_in(self, id, new, drawing=False, battery=None, gaps=False, color=None):
        """The book this screen should draw now, its cover and how to draw it, or None if it should keep what it has."""
        with self.lock:
            now = time.time()
            k = self.screens.setdefault(id, {"name": "", "minutes": self.minutes, "libraries": [], "shown": [],
                                             "here": False, "book": None, "before": None, "since": 0})
            k.update(here=True, seen=now, gaps=gaps, can_color=color is not None)
            if color is not None:
                k.setdefault("color", color != "0")
            if battery is not None:
                k.update(battery=battery, battery_at=now)
            if not new:
                k["before"] = None  # it has drawn its book, so the one before is off the screen
            libraries = self.libraries_of(k)
            mine = self.books.get(k["book"], {"library": None})
            skip = k.get("skip") is True
            if not new and not skip and mine["library"] in libraries and (
                    drawing or now - k["since"] < k["minutes"] * 60):
                return None

            k["skip"] = False

            def same(book):  # the ebook and the audiobook of one book count as the same
                return re.sub(r"\W", "", self.books[book]["title"]).lower() or book
            taken = {same(b) for other_id, other in self.here().items() if other_id != id
                     for b in (other["book"], other["before"]) if b in self.books}
            free = [b for b, about in self.books.items() if about["library"] in libraries and b != k["book"]
                    and same(b) not in taken]
            drawn = set(STATE.glob("*.line"))
            ready = {s: {b for b in free if s not in DRAWN or self.file(b, s) in drawn} for s in styles_of(k)}
            # with several styles, one that has something ready, and not the one from last time
            style = max(ready, key=lambda s: (bool(ready[s]), s != k.get("drew"), random.random()))
            k["shown"] = [b for b in k["shown"] if b in self.books]
            shown = {b: n for n, b in enumerate(k["shown"])}
            free.sort(key=lambda b: (b not in ready[style], shown.get(b, -1), random.random()))  # longest ago first
            if new and mine["library"] in libraries:
                free.append(k["book"])
            for book in free:
                cover = self.shelf.cover(book, 1200, k["can_color"] and k["color"])
                if cover:
                    break
            else:
                if new:
                    raise LookupError("No free book yet. Trying again soon.")
                k["skip"] = "nothing free" if skip else False
                return None
            if book != k["book"]:
                k["before"] = k["before"] or k["book"]  # still on the screen until this one arrives
            k.update(book=book, since=now, drew=style, shown=[b for b in k["shown"] if b != book] + [book])
            self.save()
            return book, cover, style

    def next_check(self, id):
        k = self.screens[id]
        return max(1, min(CHECK_IN, math.ceil(k["since"] + k["minutes"] * 60 - time.time()) or 1))

    def bye(self, id):
        with self.lock:
            if id in self.screens:
                self.leave(self.screens[id])
                self.save()

    def remove(self, id):
        """Drop a quiet screen, freeing its book. Does nothing if it's back. It can rejoin, with the same settings."""
        with self.lock:
            if id in self.screens and time.time() - self.screens[id]["seen"] > QUIET:
                self.leave(self.screens[id])
                self.save()

    def skip(self, id, book):
        """Skip this book. Does nothing if the screen has already moved on, so extra presses don't skip more."""
        with self.lock:
            if id not in self.screens:
                raise ValueError("There's no such screen")
            if self.screens[id]["book"] == book:
                self.screens[id]["skip"] = True  # it finds out when it next checks in

    def set(self, id, name, minutes, seconds, libraries, style, color):
        with self.lock:
            minutes, seconds = float(minutes), float(seconds)
            if id not in self.screens or not libraries or not set(libraries) <= set(self.libraries) or style not in etch.STYLES or not 1 <= minutes <= 1440:
                raise ValueError("Those settings don't work. Pick at least one library, and 1 to 1440 minutes.")
            if not 5 <= seconds <= minutes * 60:
                raise ValueError("Drawing has to take at least 5 seconds, and no longer than the time each book is up.")
            self.screens[id].update(name=" ".join(name.split())[:40], minutes=minutes, seconds=seconds, libraries=libraries, style=style)
            if self.screens[id].get("can_color"):  # otherwise the page doesn't ask
                self.screens[id]["color"] = color
            self.save()
        self.changed.set()

    def drawing(self, book, cover, style, w, h):
        cover, corner = fit(cover, w, h)
        screen = Image.new(cover.mode, (w, h), "white")
        screen.paste(cover, corner)
        line = np.zeros((2, 2), "<i2")  # next to nothing to draw, so the picture comes up at once
        if style in etch.REVEALS:
            line = np.nan_to_num(etch.REVEALS[style](*cover.size) + corner, nan=-1).astype("<i2")
        elif style in DRAWN and self.file(book, style).exists():
            points = np.frombuffer(self.file(book, style).read_bytes(), "<u2").reshape(-1, 2)
            line = np.clip(points / (GAP - 1) * cover.size + corner, 0, (w - 1, h - 1)).astype("<i2")
            line[points[:, 0] == GAP] = -1
        pixels = np.asarray(screen)
        if screen.mode == "L":
            pixels = np.round(pixels / 17).astype(np.uint8) * 17  # the 16 grays that e-ink has
        return (-len(line) if style in etch.REVEALS else len(line)).to_bytes(4, "little", signed=True) + line.tobytes() + pixels.tobytes()


STYLE = """
:root { color-scheme: light dark; --page: #eceef0; --card: #fff; --ink: #17191c; --soft: #5b626b; --line: #d5d9de; --accent: #14694f; --on: #fff; --warn: #9a4a00 }
@media (prefers-color-scheme: dark) {
  :root { --page: #121416; --card: #1c1f22; --ink: #eef0f2; --soft: #a2aab3; --line: #363b41; --accent: #6fd0ae; --on: #10231c; --warn: #ffb067 }
  .reader { background: #40464c !important } }
* { box-sizing: border-box; margin: 0 }
body { background: var(--page); color: var(--ink); font: 16px/1.45 "Segoe UI Variable Text", system-ui, sans-serif }
main { max-width: 1200px; margin: auto; padding: clamp(20px, 5vw, 56px) clamp(16px, 4vw, 40px) }
header { margin-bottom: 32px }
h1 { font-size: clamp(32px, 5vw, 44px); line-height: 1.1; letter-spacing: -.03em; font-weight: 650 }
header p, .next, legend, .every { color: var(--soft) }
header p { margin-top: 8px }
ul { list-style: none; padding: 0; display: grid; gap: 24px; grid-template-columns: repeat(auto-fill, minmax(min(100%, 480px), 1fr)) }
li { background: var(--card); border-radius: 20px; padding: 24px; display: grid; grid-template-columns: 190px 1fr; gap: 24px; align-items: start }
.reader { background: #26292c; border-radius: 12px; padding: 11px 11px 26px; box-shadow: 0 10px 24px -12px #0009 }
.screen { background: #e4e4df; aspect-ratio: 3/4; border-radius: 2px; overflow: hidden }
img { display: block; width: 100%; height: 100%; object-fit: contain; filter: grayscale(1); mix-blend-mode: multiply }
.color img { filter: none; mix-blend-mode: normal }
form { min-width: 0 }
input, button { font: inherit; color: inherit }
.name { width: calc(100% + 16px); margin-left: -8px; padding: 2px 7px; font-size: 22px; font-weight: 650; letter-spacing: -.01em; background: none; border: 1px solid transparent; border-radius: 8px }
.name:hover, .every input { border-color: var(--line) }
.name::placeholder { color: inherit; opacity: 1 }
a { color: var(--accent) }
.state { margin-top: 10px; font-weight: 600; color: var(--accent) }
.state.trouble { color: var(--warn) }
.next { font-size: 14px }
.bar { height: 4px; border-radius: 2px; background: var(--line); overflow: hidden; margin: 10px 0 18px }
.bar i { display: block; height: 100%; background: var(--accent); transform-origin: left; animation: fill linear both }
@keyframes fill { from { transform: scaleX(0) } }
fieldset { border: 0; padding: 0; margin-bottom: 16px; min-width: 0; display: flex; flex-wrap: wrap; gap: 8px }
legend, .every { font-size: 14px } legend { margin-bottom: 6px; padding: 0 }
fieldset label { position: relative; padding: 5px 12px; border: 1px solid var(--line); border-radius: 99px; font-size: 14px; cursor: pointer }
fieldset input { position: absolute; inset: 0; opacity: 0; cursor: pointer }
fieldset label:has(:checked) { background: var(--accent); border-color: var(--accent); color: var(--on) }
.every { display: block }
.every input { width: 76px; margin: 0 4px; padding: 5px 8px; color: var(--ink); background: none; border: 1px solid var(--line); border-radius: 8px }
footer { margin-top: 32px; color: var(--soft); font-size: 14px }
footer a { color: inherit }
.save { display: flex; gap: 8px; margin-top: 18px; visibility: hidden }
.changed .save { visibility: visible }
button { padding: 8px 16px; border: 0; border-radius: 10px; font-weight: 600; background: none; cursor: pointer }
.skip { width: 100%; margin-top: 12px; border: 1px solid var(--line) }
.skip:hover { border-color: var(--accent) }
.skip:disabled { color: var(--soft); border-color: var(--line); cursor: default }
.battery { margin-top: 10px; text-align: center; font-size: 14px }
.battery span { color: var(--soft) }
button.main { background: var(--accent); color: var(--on) }
:focus-visible, fieldset label:has(:focus-visible) { outline: 2px solid var(--accent); outline-offset: 2px }
@media (max-width: 460px) { li { grid-template-columns: 1fr; padding: 20px } li > div { width: 190px; margin: auto } form:not(.changed) .save { display: none } }
"""
SCRIPT = """
// Keep the page fresh, but not while someone is changing settings.
let editing = false
document.oninput = e => { editing = true; e.target.form.classList.add("changed") }
document.onreset = e => { editing = false; e.target.classList.remove("changed") }
async function refresh() {
  if (editing || document.activeElement.form) return
  try {
    const page = new DOMParser().parseFromString(await (await fetch("/")).text(), "text/html")
    if (!editing && !document.activeElement.form) document.querySelector("main").replaceWith(page.querySelector("main"))
  } catch { document.querySelector("header p").textContent = "Can't reach the bookshelf server. Trying again." }
}
// Often while a screen is switching books, so the new one shows up right away.
(async function loop() {
  await new Promise(done => setTimeout(done, document.querySelector(".switching") ? 1500 : 15000))
  await refresh()
  loop()
})()
"""


def control_page(group):
    with group.lock:
        here = {id: dict(k) for id, k in group.here().items()}
    cards = ""
    for n, (id, k) in enumerate(here.items(), 1):
        now, period = time.time(), k["minutes"] * 60
        quiet, shown = now - k["seen"], now - k["since"]
        about = group.books.get(k["book"])
        trouble, next_book = "", ""
        switching = about and k.get("skip") is True and quiet < QUIET
        if switching:
            next_book = "Getting a different book"
        elif about and k.get("skip"):
            next_book = "No other book is free in these libraries"
        elif about and shown - period > CHECK_IN:
            next_book = "Keeping this one until another book is free"
        elif about:
            next_book = f"Next book in {(period - shown) / 60:.0f} min" if period - shown >= 60 else "Next book in under a minute"
        if quiet > QUIET:
            state, trouble, next_book = "Not answering", " trouble", f"Last heard from {quiet / 60:.0f} min ago"
        elif not about:
            state, trouble, next_book = "Waiting", " trouble", "No free book in these libraries"
        else:
            state = "Switching" if switching else "Drawing now" if shown < 5 + (k.get("drew") != "picture" and k.get("seconds", DRAW_SECONDS)) else "Showing the finished cover"
        button = f"""<form method="post" action="/skip"><input type="hidden" name="id" value="{id}"><input type="hidden" name="book" value="{k["book"] or ""}"><button class="skip"{" disabled" if switching or not about else ""}>{"Switching…" if switching else "Next book"}</button></form>"""
        if quiet > QUIET:
            button = f'<form method="post" action="/remove"><input type="hidden" name="id" value="{id}"><button class="skip">Remove</button></form>'
        battery = ""
        if "battery" in k:
            minutes = (now - k["battery_at"]) / 60
            ago = "just now" if minutes < 2 else f"{minutes:.0f} min ago" if minutes < 90 else f"{minutes / 60:.0f} hours ago"
            battery = f'<p class="battery">Battery {k["battery"]}% <span>{ago}</span></p>'
        cover = f'<img src="/cover/{k["book"]}?{about["version"]}" alt="">' if about else ""
        chosen = group.libraries_of(k)
        options = "".join(f'<label><input type="checkbox" name="library" value="{html.escape(i)}"{" checked" if i in chosen else ""}>{html.escape(name)}</label>'
                          for i, name in group.libraries.items())
        in_color = k.get("can_color") and k["color"]
        color = f"""<fieldset><legend>Color, from the next book</legend>
<label><input type="checkbox" name="color"{" checked" if in_color else ""}>In color</label></fieldset>""" if k.get("can_color") else ""
        styles = "".join(f'<label><input type="radio" name="style" value="{i}"{" checked" if i == k.get("style", "line") else ""}>{name}</label>'
                         for i, name in etch.STYLES.items())
        cards += f"""<li><div><div class="reader"><div class="screen{" color" if in_color else ""}">{cover}</div></div>
{button}{battery}</div>
<form method="post" action="/settings"><input type="hidden" name="id" value="{id}">
<input class="name" name="name" value="{html.escape(k["name"])}" placeholder="Screen {n}" aria-label="Name for screen {n}" maxlength="40" autocomplete="off">
<p>{html.escape(about["title"]) if about else ""}</p>
<p class="state{trouble}{" switching" if switching else ""}">{state}</p><p class="next">{next_book}</p>
<div class="bar"><i style="animation-duration:{period:.0f}s;animation-delay:-{shown:.0f}s"></i></div>
<fieldset><legend>Libraries</legend>{options}</fieldset>
<fieldset><legend>Drawing, from the next book</legend>{styles}</fieldset>{color}
<label class="every">New book every <input name="minutes" type="number" min="1" max="1440" step="any" value="{k["minutes"]:g}" required autocomplete="off"> minutes</label>
<label class="every">Finish drawing in <input name="seconds" type="number" min="5" max="86400" step="any" value="{k.get("seconds", DRAW_SECONDS):g}" required autocomplete="off"> seconds</label>
<div class="save"><button class="main">Save</button><button type="reset">Cancel</button></div></form></li>"""
    note = f"{len(here)} screen{'' if len(here) == 1 else 's'} connected."
    if not here:
        note += ' Open Bookshelf on a Kindle, or <a href="/screen">this page</a> on a tablet, and it will appear here.'
    if group.waiting:
        note += f" Getting {group.waiting} new drawing{'' if group.waiting == 1 else 's'} ready."
    return f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Bookshelf</title><style>{STYLE}</style>
<main><header><h1>Bookshelf</h1><p>{note}</p></header><ul>{cards}</ul><footer>Free software: <a href="/source" download="bookshelf.zip">get the source code</a> (AGPL 3.0)</footer></main><script>{SCRIPT}</script></html>"""


class Handler(BaseHTTPRequestHandler):
    timeout = 30

    def do_GET(self):
        group = self.server.group
        address = urllib.parse.urlsplit(self.path)
        if address.path == "/":
            return self.reply(200, "text/html; charset=utf-8", control_page(group).encode())
        if address.path == "/screen":
            return self.reply(200, "text/html; charset=utf-8", (HERE / "screen.html").read_bytes())
        if address.path.startswith("/cover/") and address.path[7:] in group.books:
            try:
                cover = group.shelf.get(f"/api/items/{address.path[7:]}/cover?width=400&format=jpeg")
                return self.reply(200, "image/jpeg", cover, cache="max-age=86400")
            except OSError as e:
                return self.reply(503, "text/plain", str(e).encode())
        if address.path == "/source":
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
                for name in SOURCE:
                    if (HERE / name).exists():
                        z.write(HERE / name, "bookshelf/" + name)
            return self.reply(200, "application/zip", out.getvalue())
        if address.path not in ("/next", "/bye"):
            return self.reply(404, "text/plain", b"Not found")
        asked = dict(urllib.parse.parse_qsl(address.query))
        id, w, h = asked.get("id", ""), asked.get("w", ""), asked.get("h", "")
        if not re.fullmatch(r"\w{1,40}", id, re.ASCII):
            return self.reply(400, "text/plain", b"Needs an id")
        if address.path == "/bye":
            group.bye(id)
            return self.reply(200, "text/plain", b"Bye")
        if not all(re.fullmatch(r"[0-9]{3,4}", n) and 300 <= int(n) <= 3000 for n in (w, h)):
            return self.reply(400, "text/plain", b"Needs w and h")
        try:
            battery = asked.get("battery", "")
            battery = int(battery) if re.fullmatch(r"[0-9]{1,2}|100", battery) else None
            found = group.check_in(id, "new" in asked, "drawing" in asked, battery, "gaps" in asked, asked.get("color"))
            if not found:
                return self.reply(204, None, b"", group.next_check(id))
            body = group.drawing(*found, int(w), int(h))
        except (OSError, LookupError, ValueError) as e:  # the screen keeps its cover on any error
            self.log_error("%s", e)
            return self.reply(503, "text/plain", str(e).encode(), CHECK_IN)
        self.reply(200, "application/octet-stream", body, group.next_check(id), seconds=group.screens[id].get("seconds", DRAW_SECONDS))

    def do_POST(self):
        length = self.headers["Content-Length"] or ""
        if self.path not in ("/settings", "/skip", "/remove") or not re.fullmatch(r"[0-9]{1,4}", length):
            return self.reply(400, "text/plain", b"Bad request")
        origin = self.headers["Origin"]  # browsers say which site a form is on
        if origin and urllib.parse.urlsplit(origin).netloc != self.headers["Host"]:
            return self.reply(403, "text/plain", b"Only the control page can do that")
        form = urllib.parse.parse_qs(self.rfile.read(int(length)).decode(errors="replace"))
        id, name, minutes, seconds, style = (form.get(field, [""])[0] for field in ("id", "name", "minutes", "seconds", "style"))
        try:
            if self.path == "/skip":
                self.server.group.skip(id, form.get("book", [""])[0])
            elif self.path == "/remove":
                self.server.group.remove(id)
            else:
                self.server.group.set(id, name, minutes, seconds, form.get("library", []), style, "color" in form)
        except ValueError as e:
            return self.reply(400, "text/plain", str(e).encode())
        self.send_response(303)
        self.send_header("Location", "/")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def reply(self, status, kind, body, wait=None, cache="no-store", seconds=None):
        self.send_response(status)
        if kind:
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        if wait:
            self.send_header("Refresh", str(wait))
        if seconds:
            self.send_header("Draw-Seconds", f"{seconds:g}")
        self.end_headers()
        self.wfile.write(body)


def main():
    settings = configparser.ConfigParser(interpolation=None)
    settings.read(HERE / "settings.ini", encoding="utf-8-sig")
    address = settings.get("audiobookshelf", "address", fallback="")
    api_key = settings.get("audiobookshelf", "api_key", fallback="")
    library = settings.get("audiobookshelf", "library", fallback="")
    if not address.startswith(("http://", "https://")) or not api_key or not library:
        sys.exit(f"Fill in address (starting with http://), api_key and library in {HERE / 'settings.ini'}")
    try:
        minutes = settings.getfloat("audiobookshelf", "minutes", fallback=2)
    except ValueError:
        minutes = 0
    if not 1 <= minutes <= 1440:
        sys.exit(f"minutes in {HERE / 'settings.ini'} must be a number from 1 to 1440 (a day)")
    server = ThreadingHTTPServer(("", PORT), Handler)
    server.group = Group(Shelf(address, api_key), library, minutes)

    def keep_refreshing():
        while True:
            try:
                server.group.refresh()
            except (OSError, ValueError, LookupError) as e:
                print("Couldn't get drawings ready:", e, file=sys.stderr)
            server.group.changed.wait(60)

    threading.Thread(target=keep_refreshing, daemon=True).start()
    print(f"Open http://localhost:{PORT}")
    server.serve_forever()


if __name__ == "__main__":
    main()
