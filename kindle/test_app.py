"""Runs the Kindle app on a pretend screen against the real server. Needs lupa (LuaJIT for Python).

Run it once for each drawing style: python kindle/test_app.py line"""
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

import lupa.luajit21 as lupa

sys.path.insert(0, str(Path(__file__).parent.parent))
import etch
import server
import test_server as ts

W, H, STRIDE = 1236, 1648, 1248
folder = tempfile.TemporaryDirectory()
server.STATE = Path(folder.name)
server.Handler.log_message = lambda *a: None
draw = etch.draw
etch.draw = lambda cover, style: draw(cover, style, 3000, 3)
fake, address = ts.start(ts.FakeAudiobookshelf)
app, url = ts.start(server.Handler)
app.group = server.Group(server.Shelf(address, "s3cret"), "Ebooks", 2)
app.group.refresh()
app.group.screens["k1"] = {"name": "", "minutes": 2, "libraries": [], "shown": [], "here": False, "book": None, "before": None, "since": 0,
                           "style": sys.argv[1], "gaps": True, "seen": 0,
                           "seconds": 30 if sys.argv[1] in etch.REVEALS else 60}
app.group.refresh()

lua = lupa.LuaRuntime(encoding=None, unpack_returned_tuples=True)
covers, answers = [], ["down", "ok", "", "ok", "down", "ok"]  # what each request meets
server.CHECK_IN = 70


def get(size):
    size = size.decode()
    assert ("&battery=87" in size) == (len(answers) in (6, 5)), "report the battery on opening, once it gets through"
    size, new = size.replace("&battery=87", "").replace("&new=1", ""), "&new=1" in size
    answer = answers.pop(0)
    assert new == (len(answers) in (5, 4, 0)), "should ask for a new one only at the start and after trouble"
    if answer == "down":
        return None, b"no answer"
    if answer == "":
        return b"", 50
    app.group.screens.get("k1", {})["since"] = 0  # make it due
    with urllib.request.urlopen(f"{url}/next?gaps=1&id=k1{size}{'&new=1' * new}", timeout=10) as r:
        body = r.read()
        covers.append(body[-W * H:])
        return body, int(r.headers["Refresh"]), float(r.headers["Draw-Seconds"])


test = lua.execute(b'''
return function(app, get, cover_of, id_file, instant, reveal)
    BOOKSHELF_TEST = true
    arg = { "unused" }
    local ffi = require("ffi")
    local run, is_press, kindle_id = dofile(app)
    local W, H, STRIDE, GUARD = 1236, 1648, 1248, 4096
    local memory = ffi.new("uint8_t[?]", STRIDE * H + 2 * GUARD)
    ffi.fill(memory, STRIDE * H + 2 * GUARD, 77)
    local data, seen = memory + GUARD, ffi.new("uint8_t[?]", STRIDE * H)
    local last, listened = nil, 0
    local clock, drawn, said, updates, asked, stop_at = 0, 0, 0, 0, {}, nil
    local screen = { w = W, h = H, stride = STRIDE, data = data, wait = function() end,
        update = function(mode, x, y, w, h)
            assert(mode == "full" or mode == "fast" or mode == "ui", mode)
            assert(x >= 0 and y >= 0 and w > 0 and h > 0 and x + w <= W and y + h <= H, "update outside the screen")
            updates = updates + 1
            for r = y, y + h - 1 do ffi.copy(seen + r * STRIDE + x, data + r * STRIDE + x, w) end
        end }
    local function fetch(size)
        if size:find("&drawing=1", 1, true) then listened = listened + 1 return "", 10 end
        asked[#asked + 1] = clock
        return get(size)
    end
    local function sleep(s)
        clock = clock + s
        if s >= 1 then -- between books
            local cover = cover_of()
            if cover then
                for y = 0, H - 1 do
                    assert(ffi.string(seen + y * STRIDE, W) == cover:sub(y * W + 1, y * W + W), "row " .. y .. " is not the cover")
                end
                if cover ~= last then drawn = drawn + 1 end
                last = cover
            end
        end
        if #asked == 6 and (s < 1 or instant) and clock > asked[6] + 10 then stop_at = updates error("closed by a tap", 0) end
    end
    local ok, err = pcall(run, screen, fetch, function() return clock end, sleep, function() said = said + 1 end, function() end, function() return "87" end)
    assert(not ok and err == "closed by a tap", err)
    assert(updates == stop_at, "kept drawing after the tap")
    assert(drawn == (instant and 3 or 2), "covers checked: " .. drawn)
    assert(instant and listened == 0 or reveal and listened >= 10 and listened <= 16 or listened >= 22 and listened <= 28, "should listen every 5 seconds while drawing: " .. listened)
    -- The Next book button, 12 seconds into a drawing, then the server going down during the next one.
    local function book(gray)
        local line = ffi.new("int16_t[6]", 10, 10, 600, 900, 1200, 1600)
        return "\\3\\0\\0\\0" .. ffi.string(line, 12) .. string.rep(string.char(gray), W * H)
    end
    local began, calls, log = clock, 0, {}
    local _, stop = pcall(run, screen, function(options)
        if options:find("&drawing=1", 1, true) then
            calls = calls + 1
            if calls == 3 then log.switched = clock - began return book(51), 10 end
            if calls == 4 then return nil, "down" end
            return "", 10
        end
        if options:find("&new=1", 1, true) and log.switched then
            assert(data[5] == 51, "the second drawing should have finished")
            error("asked again", 0)
        end
        return book(170), 10
    end, function() return clock end, function(s) clock = clock + s end, print, function() end, function() end)
    assert(stop == "asked again", stop)
    assert(log.switched > 14 and log.switched < 17 and calls == 4, "switched after " .. log.switched)
    assert(said == 1, "should only speak up while there is no cover to keep")
    for n, gap in ipairs({ 30, 70, 50, 70, 30 }) do assert(math.abs(asked[n + 1] - asked[n] - gap) < 1, "wrong wait") end
    for i = 0, GUARD - 1 do assert(memory[i] == 77 and memory[GUARD + STRIDE * H + i] == 77, "wrote outside the screen") end
    for y = 0, H - 1 do for x = W, STRIDE - 1 do assert(data[y * STRIDE + x] == 77, "wrote past a row") end end
    assert(is_press(3, 57, 4) and is_press(1, 330, 1) and is_press(1, 116, 1)) -- finger, touch, power button
    assert(not is_press(3, 57, -1) and not is_press(1, 330, 0) and not is_press(3, 53, 600)) -- lifting, moving
    local open, made = io.open, 0
    io.open = function(path, mode) -- this PC has no /dev/urandom
        if path ~= "/dev/urandom" then return open(path, mode) end
        made = made + 1
        return { read = function() return ("\\0\\255\\10%abc") .. string.char(made) end, close = function() end }
    end
    local id = kindle_id(id_file)
    assert(#id == 16 and id == "00ff0a2561626301" and kindle_id(id_file) == id and made == 1, "the ID should be kept: " .. id)
    local file = open(id_file, "w") file:write("00ff") file:close() -- cut short by a crash
    assert(kindle_id(id_file) == "00ff0a2561626302" and made == 2)
    io.open = open
    local reports, checks = {}, 0 -- 5 hours of check-ins, with a battery that can't be read the first time
    local reads = 0
    pcall(run, screen, function(options)
        checks = checks + 1
        if options:find("&battery=5", 1, true) then reports[#reports + 1] = clock end
        return "", 600
    end, function() return clock end, function(s) clock = clock + s if checks == 31 then error("done", 0) end end, print, print,
        function() reads = reads + 1 return reads > 1 and "5" or nil end)
    local a, b = (reports[2] or 0) - reports[1], (reports[3] or 0) - (reports[2] or 0)
    assert(#reports == 3 and a > 7199 and a < 7801 and b > 7199 and b < 7801, "every 2 hours: " .. #reports)
    local bad = pcall(run, screen, function() return "xx", 120 end, function() return clock end, sleep, print, print, function() end)
    assert(not bad, "a broken book should be refused")
end
''')
test(str(Path(__file__).parent / "bookshelf/bookshelf.lua").replace("\\", "/").encode(), get,
     lambda: covers[-1] if covers else None,
     str(Path(folder.name) / "id.txt").replace("\\", "/").encode(), sys.argv[1] == "picture", sys.argv[1] in etch.REVEALS)
print(f"{sys.argv[1]} ok: joins, draws exact covers, checks in on time, skips to the next book mid-drawing, reports its battery, keeps its ID, survives the server being down, and a tap closes it")
fake.shutdown(); app.shutdown(); fake.server_close(); app.server_close(); folder.cleanup()
