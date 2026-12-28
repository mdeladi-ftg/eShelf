"""Runs the real server against a stand-in Audiobookshelf. python test_server.py"""
import io
import json
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

import etch
import server


def book(id, cover="/c.jpg", missing=False, title=None):
    return {"id": id, "isMissing": missing, "updatedAt": 5,
            "media": {"coverPath": cover, "metadata": {"title": title or f"<{id}> & co"}}}


LIBRARIES = {"E": [book("a"), book("b"), book("c"), book("nocover", cover=None), book("missing", missing=True), book("gone"),
                   book("broken")],
             "A": [book("d"), book("e", title="<A> &  Co")]}  # e is the audiobook of a


class FakeAudiobookshelf(BaseHTTPRequestHandler):
    def do_GET(self):
        path, status, body = self.path.split("?")[0], 200, b""
        if self.headers["Authorization"] != "Bearer s3cret":
            status = 401
        elif path == "/api/libraries":
            body = json.dumps({"libraries": [{"id": "E", "name": "Ebooks", "mediaType": "book"}, {"id": "A", "name": "Audio <books>", "mediaType": "book"},
                                             {"id": "P", "name": "Pods", "mediaType": "podcast"}]}).encode()
        elif path in ("/api/libraries/E/items", "/api/libraries/A/items"):
            body = json.dumps({"results": LIBRARIES[path[15]]}).encode()
        elif "height=" in self.path:  # the real one distorts the cover
            status = 400
        elif path == "/api/items/broken/cover":
            body = b"not an image"
        elif path[:11] == "/api/items/" and path[11:] in ("a/cover", "b/cover", "c/cover", "d/cover", "e/cover") or path[11:14] == "big":
            out = io.BytesIO()
            shape = (300, 300 if "/b/" in path else 450)
            cover = Image.linear_gradient("L").rotate(90 * "abcde".index(path[11])).resize(shape)
            ImageOps.colorize(cover, "navy", "gold").save(out, "JPEG")
            body = out.getvalue()
        else:
            status = 404
        self.send_response(status)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def start(handler):
    s = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=s.serve_forever, args=(0.05,), daemon=True).start()
    return s, f"http://127.0.0.1:{s.server_port}"


class Test(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        server.STATE = Path(folder.name)
        server.Handler.log_message = lambda *args: None
        draw, clock = etch.draw, time.time
        self.addCleanup(setattr, etch, "draw", draw)
        self.addCleanup(setattr, server.time, "time", clock)
        etch.draw = lambda cover, style: draw(cover, style, 500, 2)  # quick lines are enough here
        fake, address = start(FakeAudiobookshelf)
        self.app, self.url = start(server.Handler)
        self.group = self.app.group = server.Group(server.Shelf(address + "/", "s3cret"), "ebooks", 2)
        self.group.refresh()
        self.later = 0
        server.time.time = lambda: clock() + self.later
        for s in (fake, self.app):
            self.addCleanup(s.server_close)
            self.addCleanup(s.shutdown)

    def get(self, path):
        with urllib.request.urlopen(self.url + path, timeout=5) as r:
            self.wait = r.headers["Refresh"]
            return r.read()

    def fails(self, path, data=None):
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(self.url + path, data, timeout=5)
        e.exception.close()
        return e.exception.code

    def ask(self, kindle="k1", new=False):
        """Check in, and return the new book if there is one."""
        if self.get(f"/next?id={kindle}&w=600&h=800" + "&new=1" * new):
            return self.group.screens[kindle]["book"]

    def set(self, kindle, **changes):
        k = self.group.screens[kindle]
        form = {"id": kindle, "name": k["name"], "minutes": k["minutes"], "seconds": k.get("seconds", 60), "library": k["libraries"] or "E", "style": "line", **changes}
        with urllib.request.urlopen(self.url + "/settings", urllib.parse.urlencode(form, True).encode(), timeout=5) as r:
            return r.read().decode()  # follows the redirect back to the page

    def files(self):
        return {f.name for f in server.STATE.glob("*.line")}

    def test_drawings_are_made_when_needed_and_tidied(self):
        ebooks = {f"{b}-5-line.line" for b in "abc"}
        self.assertEqual(self.files(), ebooks)
        (server.STATE / "old-1-line.line").write_bytes(b"")
        draw, etch.draw = etch.draw, None  # would fail if any were made again
        self.group.refresh()
        self.assertEqual(self.files(), ebooks)
        etch.draw = draw
        self.get("/next?id=k1&w=600&h=800&new=1&gaps=1")
        self.assertFalse(self.group.changed.is_set())
        self.set("k1", library="A", style="dots")
        self.assertTrue(self.group.changed.is_set())
        self.group.refresh()
        self.assertEqual(self.files(), ebooks | {"d-5-dots.line", "e-5-dots.line"})

    def test_big_library(self):
        books = LIBRARIES["E"]
        self.addCleanup(LIBRARIES.update, E=books)
        LIBRARIES["E"] = [book(f"big{n}") for n in range(40)] + [book("broken")]
        etch.draw = lambda cover, style: np.zeros((9, 2))
        self.addCleanup(setattr, server, "KEEP", server.KEEP)
        server.KEEP = 25  # more than are needed soon
        self.group.refresh()
        self.assertTrue(server.AHEAD <= len(self.files()) <= server.AHEAD + 1, self.files())  # not all 40
        seen = []
        for _ in range(40):
            data = self.get("/next?id=k1&w=600&h=800&new=1&gaps=1")
            self.assertEqual(int.from_bytes(data[:4], "little"), 9)  # always one with a drawing
            seen.append(self.group.screens["k1"]["book"])
            self.group.refresh()
            self.assertLessEqual(len(self.files()), 25)
        self.assertEqual(len(set(seen)), 40)  # every book had its turn

    def test_other_websites_cannot_change_settings(self):
        mine = self.ask("k1", True)
        def press(origin):
            data = urllib.parse.urlencode({"id": "k1", "book": mine}).encode()
            with urllib.request.urlopen(urllib.request.Request(self.url + "/skip", data, {"Origin": origin}), timeout=5) as r:
                return r.status
        for origin in ("http://bad.example", "null", "http://127.0.0.1:1"):
            with self.assertRaises(urllib.error.HTTPError) as e:
                press(origin)
            e.exception.close()
            self.assertEqual(e.exception.code, 403)
        self.assertFalse(self.group.screens["k1"].get("skip"))
        self.assertEqual(press(self.url), 200)
        self.assertTrue(self.group.screens["k1"]["skip"])

    def test_source_code(self):
        self.assertIn('href="/source"', self.get("/").decode())
        with zipfile.ZipFile(io.BytesIO(self.get("/source"))) as z:
            self.assertEqual({Path(n).name for n in z.namelist()}, set(server.SOURCE))
            self.assertEqual(z.read("bookshelf/server.py"), Path(server.__file__).read_bytes())

    def test_drawing_styles(self):
        def points(options="&gaps=1"):
            data = self.get(f"/next?id=k1&w=600&h=800&new=1{options}")
            count = int.from_bytes(data[:4], "little", signed=True)
            self.assertEqual(count < 0, style in etch.REVEALS and options != "")
            count = abs(count)
            line = np.frombuffer(data[4:4 + 4 * count], "<i2").reshape(-1, 2)
            self.assertEqual(len(data), 4 + 4 * count + 600 * 800)
            self.assertTrue(((line[:, 0] == -1) == (line[:, 1] == -1)).all())
            self.assertTrue((line >= -1).all() and (line < (600, 800)).all())
            return count, int((line[:, 0] == -1).sum())
        style = "line"
        count, gaps = points()
        self.assertTrue(count > 300 and gaps == 0)
        for style in ("sketch", "dots"):
            self.set("k1", style=style)
            self.assertEqual(points(), (2, 0))  # shows the picture until the drawings are ready
            self.group.refresh()
            count, gaps = points()
            self.assertTrue(count > 50 and gaps >= 1, (style, count, gaps))
            if style == "dots":
                self.assertEqual(gaps * 2, count)
            self.assertEqual(points("")[1], 0)  # an older app doesn't know about gaps
        for style in etch.REVEALS:
            self.set("k1", style=style)
            self.assertGreater(points()[0], 1000)  # ready right away
        self.assertEqual(etch.curtain(9, 4)[[0, 3, 6, 9], 1].tolist(), [1, 2, 0, 3])  # the shading goes backwards
        points("")
        style = "picture"
        self.set("k1", style=style)
        self.assertEqual(points(), (2, 0))

    def test_random_styles(self):
        self.get("/next?id=k1&w=600&h=800&new=1&gaps=1")
        self.set("k1", style="random")

        def drew(n):
            styles = []
            for _ in range(n):
                self.get("/next?id=k1&w=600&h=800&new=1&gaps=1")
                styles.append(self.group.screens["k1"]["drew"])
            for last, style in zip(styles, styles[1:]):
                self.assertNotEqual(last, style)
            return set(styles)
        self.assertLessEqual(drew(12), {"line", *etch.REVEALS})  # only what is ready
        self.group.refresh()
        self.assertEqual(drew(60), set(etch.STYLES) - {"picture", "random"})
        self.ask("k1", True)
        self.assertEqual(self.group.screens["k1"]["drew"], "line")  # an older app

    def test_drawing_time(self):
        def told():
            with urllib.request.urlopen(self.url + "/next?id=k1&w=600&h=800&new=1", timeout=5) as r:
                return r.headers["Draw-Seconds"]
        self.assertEqual(told(), "60")
        self.assertIn('name="seconds" type="number" min="5" max="86400" step="any" value="90"', self.set("k1", seconds=90))
        self.assertEqual(told(), "90")
        for self.later, state in ((90, "Drawing now"), (100, "Showing the finished cover")):
            self.assertIn(state, self.get("/").decode())

    def test_color(self):
        def pixels(options="&color=1"):
            data = self.get(f"/next?id=k1&w=600&h=800&new=1{options}")
            count = int.from_bytes(data[:4], "little")
            return np.frombuffer(data[4 + 4 * count:], np.uint8)
        page = lambda: self.get("/").decode()
        shown = pixels()
        self.assertEqual(len(shown), 600 * 800 * 3)
        shown = shown.reshape(800, 600, 3).astype(int)
        self.assertGreater(np.ptp(shown, axis=2).max(), 80)  # really in color
        self.assertEqual(shown[0, 0].tolist(), [255] * 3)  # white around it
        self.assertIn('name="color" checked', page())
        self.set("k1")  # the box is not ticked
        self.assertEqual(len(pixels()), 600 * 800)
        self.assertIn('name="color">', page())
        self.set("k1", color="on")
        self.assertEqual(len(pixels()), 600 * 800 * 3)
        self.assertEqual(len(pixels("")), 600 * 800)  # a screen that can't
        self.assertNotIn('name="color"', page())
        self.set("k1")
        self.assertEqual(len(pixels()), 600 * 800 * 3)  # keeps its setting while it wasn't asked
        self.get("/bye?id=k1")
        gray = lambda: self.get("/next?id=k2&w=600&h=800&new=1&color=0")
        self.assertLess(len(gray()), 600 * 800 * 2)  # a black and white display starts in gray
        self.assertIn('name="color">', page())
        self.set("k2", color="on")
        self.assertGreater(len(gray()), 600 * 800 * 3)  # but can be switched

    def test_plain_covers_can_be_drawn(self):
        for gray in (0, 128, 255):
            for style in ("line", "sketch", "dots"):
                self.assertGreater(len(etch.draw(Image.new("L", (300, 400), gray), style)), 100)

    def test_covers_and_screen_page(self):
        with urllib.request.urlopen(self.url + "/cover/a?5", timeout=5) as r:
            self.assertEqual(r.headers["Content-Type"], "image/jpeg")
            Image.open(io.BytesIO(r.read())).verify()
        for path in ("/cover/nocover", "/cover/../../libraries", "/cover/"):
            self.assertEqual(self.fails(path), 404)
        self.assertIn("<canvas>", self.get("/screen").decode())

    def test_book_fits_the_screen_that_asked(self):
        for w, h in ((1236, 1648), (1072, 1448), (600, 800)):
            data = self.get(f"/next?id=k&w={w}&h={h}&new=1")
            count = int.from_bytes(data[:4], "little")
            self.assertEqual(len(data), 4 + 4 * count + w * h)
            line = np.frombuffer(data[4:4 + 4 * count], "<i2").reshape(-1, 2)
            self.assertGreater(count, 300)
            self.assertTrue((line >= 0).all() and (line < (w, h)).all())
            self.assertGreater(np.ptp(line[:, 0]), w * 0.5)
            self.assertTrue((np.frombuffer(data[4 + 4 * count:], np.uint8) % 17 == 0).all())

    def test_each_kindle_has_its_own_timing(self):
        self.ask("k1", True), self.ask("k2", True)
        self.assertEqual(self.wait, "5")
        self.set("k2", minutes=10)
        for self.later, k1, k2 in ((30, 0, 0), (100, 0, 0), (121, 1, 0), (239, 0, 0), (242, 1, 0), (601, 1, 0), (640, 0, 1)):  # at 601 the free book is still on k1
            self.assertEqual((bool(self.ask("k1")), bool(self.ask("k2"))), (bool(k1), bool(k2)), self.later)
        self.later = 601 + 115
        self.ask("k1")
        self.assertLessEqual(int(self.wait), 6)  # checks in right when the next one is due
        self.set("k2", minutes=1)
        self.assertTrue(self.ask("k2"))  # a change counts from the next check-in

    def test_every_book_has_a_turn_before_repeats(self):
        seen = []
        for n in range(9):
            self.later = n * 121
            seen.append(self.ask())
        for n in range(0, 9, 3):
            self.assertEqual(set(seen[n:n + 3]), set("abc"), seen)

    def test_never_the_same_book_twice(self):
        kindles = ["k1", "k2", "k3", "k4"]
        got = [self.ask(k, True) for k in kindles[:3]]
        self.assertEqual(set(got), set("abc"))
        self.assertEqual(self.fails("/next?id=k4&w=600&h=800&new=1"), 503)
        self.assertIn("Waiting", self.get("/").decode())
        self.later = 121  # all due, but there is nothing to change to
        self.assertEqual([self.ask(k) for k in kindles[:3]], [None] * 3)
        self.set("k4", library="A")
        self.assertEqual(self.ask("k4", True), "d")  # e is a book another Kindle has, as an audiobook
        self.later = 250
        self.assertIsNone(self.ask("k4"))
        self.get("/bye?id=k1"), self.get("/bye?id=k2"), self.get("/bye?id=k3")
        self.assertEqual(self.ask("k4"), "e")
        self.assertIn(self.ask("k1", True), "bc")

    def test_a_book_is_held_until_it_is_off_the_screen(self):
        old = self.ask("k1", True)
        self.later = 121
        new = self.ask("k1")
        third = self.ask("k2", True)
        self.assertEqual({old, new, third}, set("abc"))
        self.assertEqual(self.fails("/next?id=k3&w=600&h=800&new=1"), 503)
        self.ask("k1")  # has drawn the new one
        self.assertEqual(self.ask("k3", True), old)

    def test_changing_library_changes_the_book(self):
        self.ask("k1", True)
        self.set("k1", library="A")
        self.assertIn(self.ask("k1"), "de")

    def test_next_book_button(self):
        def skip(kindle, book=None):
            book = book or self.group.screens[kindle]["book"]
            with urllib.request.urlopen(self.url + "/skip", f"id={kindle}&book={book}".encode(), timeout=5) as r:
                return r.read().decode()
        first = self.ask("k1", True)
        self.later = 121  # due, but a drawing is only cut short by the button
        self.assertEqual(self.get("/next?id=k1&w=600&h=800&drawing=1"), b"")
        skip("k1")
        self.assertNotEqual(self.get("/next?id=k1&w=600&h=800&drawing=1"), b"")
        first = self.group.screens["k1"]["book"]
        self.assertIsNone(self.ask("k1"))
        page = skip("k1")
        self.assertIn("Getting a different book", page)
        self.assertIn('class="skip" disabled>Switching…', page)
        second = self.ask("k1")
        self.assertNotIn(second, (None, first))
        self.assertIsNone(self.ask("k1"))  # only once
        self.assertNotIn("Switching", skip("k1", first))  # an extra press, meant for the book that is already gone
        self.assertIsNone(self.ask("k1"))
        self.ask("k2", True), self.ask("k3", True)
        skip("k1")
        self.assertIsNone(self.ask("k1"))  # every book is taken, so it keeps its own
        self.assertIn("No other book is free", self.get("/").decode())
        self.assertIsNone(self.ask("k1"))
        self.assertEqual(self.fails("/skip", b"id=stranger&book=a"), 400)

    def test_battery_is_shown(self):
        self.ask("k1", True)
        self.assertNotIn("Battery", self.get("/").decode())
        for level in ("100", "87", "101", "-5", "<b>", ""):  # the last four are ignored
            self.get(f"/next?id=k1&w=600&h=800&battery={urllib.parse.quote(level)}")
        self.assertIn("Battery 87% <span>just now", self.get("/").decode())
        for self.later, ago in ((1800, "30 min ago"), (7200, "2 hours ago")):
            self.ask("k1")
            self.assertIn(f"Battery 87% <span>{ago}", self.get("/").decode())

    def test_several_libraries_take_turns(self):
        self.ask("k1", True)
        page = self.set("k1", library=["E", "A"])
        self.group.refresh()
        self.assertEqual(page.count('name="library" value="E" checked') + page.count('name="library" value="A" checked'), 2)
        seen = [self.group.screens["k1"]["book"]]
        for n in range(1, 5):
            self.later = n * 121
            seen.append(self.ask())
        self.assertEqual(set(seen), set("abcde"))  # every book in both, before any repeats

    def test_settings_and_books_survive_a_restart(self):
        mine = self.ask("k1", True)
        page = self.set("k1", name=' Top  <shelf> "é" ' + "x" * 60, minutes=7.5, library="E")
        again = server.Group(self.group.shelf, "ebooks", 2)
        k = again.screens["k1"]
        self.assertEqual((k["name"], k["minutes"], k["book"], k["here"]), ('Top <shelf> "é" ' + "x" * 24, 7.5, mine, True))
        self.assertIn('value="Top &lt;shelf&gt; &quot;é&quot; xxx', page)
        self.assertIn('value="7.5"', page)
        self.get("/bye?id=k1")
        self.ask("k1", True)
        self.assertEqual(self.group.screens["k1"]["minutes"], 7.5)

    def test_bad_settings_are_refused(self):
        self.ask("k1", True)
        good = {"id": "k1", "name": "x", "minutes": "2", "seconds": "60", "library": "E", "style": "line"}
        for bad in ({"id": "stranger"}, {"minutes": "0"}, {"minutes": "nan"}, {"minutes": "x"}, {"minutes": "9999"},
                    {"seconds": "4"}, {"seconds": "nan"}, {"seconds": "x"}, {"seconds": "121"},
                    {"style": "x"}, {"library": "P"}, {"library": ""}, {"library": ["E", "P"]}, {"name": "x" * 9999}):
            self.assertEqual(self.fails("/settings", urllib.parse.urlencode({**good, **bad}, True).encode()), 400, bad)
        self.assertEqual(self.group.screens["k1"]["name"], "")

    def test_remove_button(self):
        def remove(id):
            with urllib.request.urlopen(self.url + "/remove", f"id={id}".encode(), timeout=5) as r:
                return r.read().decode()
        self.ask("k1", True), self.ask("k2", True), self.ask("k3", True)  # all 3 ebooks are taken
        self.set("k1", name="Phone")
        held = self.group.screens["k1"]["book"]
        self.later = 121
        self.ask("k2")
        page = self.get("/").decode()
        self.assertEqual((page.count('action="/remove"'), page.count('action="/skip"')), (2, 1))  # k1 and k3 are quiet
        self.assertIn("3 screens", remove("k2"))  # it's back, so it stays
        self.assertIn("3 screens", remove("stranger"))
        self.assertIn("2 screens", remove("k1"))
        self.assertEqual(self.ask("k2"), held)  # its book is free
        self.group.remove("k3")
        self.assertTrue(self.ask("k1"))  # wakes up without having closed
        self.assertTrue(self.group.screens["k1"]["here"])
        self.assertEqual(self.group.screens["k1"]["name"], "Phone")

    def test_control_page(self):
        self.ask("k1", True), self.ask("k2", True), self.ask("k3", True)
        self.later = 90
        self.ask("k2")
        self.later = 121
        page = self.get("/").decode()
        self.assertIn("3 screens connected", page)
        one, two, three = page.split("<li>")[1:]
        self.assertIn("Not answering", one)
        self.assertIn("Showing the finished cover</p><p class=\"next\">Next book in under a minute", two)
        self.assertIn("&gt; &amp; co", two)
        self.assertIn('value="E" checked>Ebooks</label><label><input type="checkbox" name="library" value="A">Audio &lt;books&gt;</label>', two)
        self.assertNotIn("s3cret", page)  # never the API key
        self.get("/bye?id=k1")
        self.later = 9999
        self.assertIn("0 screens connected", self.get("/").decode())

    def test_refused_by_audiobookshelf_says_try_later(self):
        self.group.shelf.api_key = "wrong"
        self.assertEqual(self.fails("/next?id=k&w=600&h=800"), 503)
        self.assertIsNone(self.group.screens["k"]["book"])

    def test_bad_requests_are_refused(self):
        for query in ("", "?id=k&w=600", "?id=k&w=9999&h=800", "?id=k&w=-600&h=800", "?id=%3Cb%3E&w=600&h=800"):
            self.assertEqual(self.fails("/next" + query), 400)
        self.assertEqual(self.fails("/settings.ini"), 404)

    def test_an_idle_connection_does_not_block_others(self):
        # Browsers open spare connections and leave them idle.
        with socket.create_connection(("127.0.0.1", self.app.server_port)):
            time.sleep(0.3)
            self.get("/")


if __name__ == "__main__":
    unittest.main()
