-- Bookshelf: gets a book from the server, draws its cover point by point, then goes back over the points to
-- fill in the shading. Runs from the koreader folder, whose screen and network code it borrows.
-- arg[1] is this script's folder.
local ffi = require("ffi")
local HERE = arg[1]
local LISTEN_EVERY = 5 -- seconds between check-ins while drawing
local BATTERY_EVERY = 2 * 60 * 60 -- seconds between battery reports

-- From point i, how far to the next one. Nothing if point i is a gap, and no distance if there is a gap after it.
local function stroke(line, i)
    local x, y, nx, ny = line[2 * i - 2], line[2 * i - 1], line[2 * i], line[2 * i + 1]
    if x < 0 then return end
    if nx < 0 then nx, ny = x, y end
    return x, y, nx - x, ny - y, math.max(math.abs(nx - x), math.abs(ny - y), 1)
end

-- Every pixel belongs to the nearest bit of line. Returns the pixels grouped by line point, and where each group starts.
local function claim(line, count, W, H)
    local owner, queue = ffi.new("int32_t[?]", W * H), ffi.new("int32_t[?]", W * H)
    ffi.fill(owner, W * H * 4, 0xff) -- all -1: not taken yet
    local head, tail = 0, 0
    local function take(x, y, i)
        if x >= 0 and y >= 0 and x < W and y < H and owner[y * W + x] < 0 then
            owner[y * W + x] = i
            queue[tail] = y * W + x
            tail = tail + 1
        end
    end
    for i = 1, count - 1 do
        local x, y, dx, dy, n = stroke(line, i)
        for k = 0, (n or 0) - 1 do take(math.floor(x + dx * k / n), math.floor(y + dy * k / n), i) end
    end
    while head < tail do
        local p = queue[head]
        head = head + 1
        local x, y, i = p % W, math.floor(p / W), owner[p]
        take(x + 1, y, i) take(x - 1, y, i) take(x, y + 1, i) take(x, y - 1, i)
    end
    local starts = ffi.new("int32_t[?]", count + 1)
    for p = 0, W * H - 1 do starts[owner[p] + 1] = starts[owner[p] + 1] + 1 end
    for i = 1, count do starts[i] = starts[i] + starts[i - 1] end
    local at = ffi.new("int32_t[?]", count)
    ffi.copy(at, starts, count * 4)
    for p = 0, W * H - 1 do
        queue[at[owner[p]]] = p
        at[owner[p]] = at[owner[p]] + 1
    end
    return queue, starts
end

-- What the server sent: the points, how many there are, the cover, and whether to skip to the shading.
local function unpack_book(body, W, H)
    assert(#body >= 4, "the server sent an empty book")
    local a, b, c, d = body:byte(1, 4)
    local count = bit.tobit(a + 256 * (b + 256 * (c + 256 * d)))
    local only_shading = count < 0
    count = math.abs(count)
    assert(count > 1 and #body == 4 + count * 4 + W * H, "the server sent a broken book")
    local line, cover = ffi.new("int16_t[?]", count * 2), ffi.new("uint8_t[?]", W * H)
    ffi.copy(line, ffi.cast("const char *", body) + 4, count * 4)
    ffi.copy(cover, ffi.cast("const char *", body) + 4 + count * 4, W * H)
    return line, count, cover, only_shading
end

-- Stops early, leaving the drawing unfinished, if interrupted() says so.
local function draw(screen, body, seconds, now, sleep, interrupted)
    local W, H = screen.w, screen.h
    local line, count, cover, only_shading = unpack_book(body, W, H)
    if not only_shading then seconds = seconds / 2 end -- half for the drawing, half for the shading
    local queue, starts = claim(line, count, W, H)

    -- What changed since the last screen update, apart for the top and bottom half: small updates are faster.
    local top, bottom = {}, {}
    local function clear(box) box.x0, box.y0, box.x1, box.y1 = W, H, -1, -1 end
    local function set(x, y, gray)
        screen.data[y * screen.stride + x] = gray
        local box = 2 * y < H and top or bottom
        box.x0, box.y0, box.x1, box.y1 = math.min(box.x0, x), math.min(box.y0, y), math.max(box.x1, x), math.max(box.y1, y)
    end
    -- Calls step(i) for each piece of line over `seconds`, updating the screen about 10 times a second.
    -- Returns true if it was interrupted.
    local listened = now()
    local function animate(mode, step)
        local start, i = now(), 1
        while i < count do
            if now() - listened >= LISTEN_EVERY then
                if interrupted() then return true end
                listened = now()
            end
            local tick = now()
            local target = math.min(count - 1, math.floor((tick - start) / seconds * (count - 1)) + 1)
            clear(top) clear(bottom)
            while i <= target do
                step(i)
                i = i + 1
            end
            for _, box in ipairs{ top, bottom } do
                if box.x1 >= 0 then screen.update(mode, box.x0, box.y0, box.x1 - box.x0 + 1, box.y1 - box.y0 + 1) end
            end
            sleep(math.max(0, 0.1 - (now() - tick))) -- even 0 checks for a tap
        end
        screen.wait()
    end

    for y = 0, H - 1 do ffi.fill(screen.data + y * screen.stride, W, 255) end
    screen.update("full", 0, 0, W, H)
    screen.wait()
    local stopped = not only_shading and animate("fast", function(i)
        local x, y, dx, dy, steps = stroke(line, i)
        for k = 0, steps or -1 do
            local px, py = math.floor(x + dx * k / steps), math.floor(y + dy * k / steps)
            for oy = 0, 1 do for ox = 0, 1 do
                if px + ox < W and py + oy < H then set(px + ox, py + oy, 0) end
            end end
        end
    end)
    if stopped then return end
    animate("ui", function(back)
        local i = count - back
        for q = starts[i], starts[i + 1] - 1 do
            local p = queue[q]
            set(p % W, math.floor(p / W), cover[p])
        end
    end)
end

-- Draws book after book until sleep() raises an error, which is how a tap closes the app.
-- get(options) returns a book ("" if there is nothing new) the seconds until the next check-in and the
-- seconds to draw for, or nil and what went wrong.
-- battery() returns the level in percent, or nil. It is reported on opening, then every BATTERY_EVERY.
local function run(screen, get, now, sleep, say, log, battery)
    local reported
    local showing, new = false, "&new=1" -- ask for a book right away, until one arrives
    while true do
        local asked = now()
        local level = (not reported or asked - reported >= BATTERY_EVERY) and battery()
        local body, wait, seconds = get("&w=" .. screen.w .. "&h=" .. screen.h .. new .. (level and "&battery=" .. level or ""))
        if body then
            if level then reported = asked end
            new = ""
            while body and body ~= "" do
                local following, listening, _ = nil, true
                draw(screen, body, seconds or 60, now, sleep, function()
                    if not listening then return false end
                    following, _, seconds = get("&w=" .. screen.w .. "&h=" .. screen.h .. "&drawing=1")
                    if not following then listening, new = false, "&new=1" end -- don't keep stalling the drawing
                    return following and following ~= ""
                end)
                showing, body = true, following
            end
        else
            log(wait)
            if not showing then say(wait) end -- once a cover is up, it stays up until the next one arrives
            wait, new = 30, "&new=1"
        end
        sleep(math.max(1, asked + wait - now()))
    end
end

-- A finger landing on the screen, or the power button going down (Linux input event numbers).
local function is_press(kind, code, value)
    return kind == 3 and code == 57 and value >= 0 or kind == 1 and (code == 330 or code == 116) and value == 1
end

-- This Kindle's ID, made up the first time and then kept, so the server remembers its name.
local function kindle_id(path)
    local file = io.open(path)
    local id = file and file:read("*l")
    if file then file:close() end
    if id and id:match("^%x+$") and #id == 16 then return id end
    local random = assert(io.open("/dev/urandom", "rb"))
    id = random:read(8):gsub(".", function(c) return string.format("%02x", c:byte()) end)
    random:close()
    file = assert(io.open(path, "w"))
    file:write(id, "\n")
    file:close()
    return id
end

if BOOKSHELF_TEST then return run, is_press, kindle_id end -- lets the PC test run it on a pretend screen

require("setupkoenv")
require("ffi/posix_h")
local C = ffi.C
local file = assert(io.open(HERE .. "/server.txt"))
local server = file:read("*l"):gsub("%s+$", "")
file:close()
local log_file = assert(io.open(HERE .. "/log.txt", "w"))
local function log(text)
    log_file:write(os.date("%H:%M:%S "), tostring(text), "\n")
    log_file:flush()
end

local device = require("device/kindle/device") -- KOReader works out which Kindle this is
log(device.model)
local fb = require("ffi/framebuffer_mxcfb"):new{ device = device, debug = function() end }
if device:isMTK() then fb:_MTK_ToggleFastMode(true) end
assert(fb.fb_bpp == 8, "only 8-bit gray screens work so far, and this one is " .. fb.fb_bpp)
local night = device:canHWInvert() and fb:getHWNightmode()
if night then fb:setHWNightmode(false) end
local modes = { full = "refreshFullImp", ui = "refreshUIImp", fast = "refreshFastImp" }

local time = ffi.new("struct timespec")
local function now()
    C.clock_gettime(C.CLOCK_MONOTONIC, time)
    return tonumber(time.tv_sec) + tonumber(time.tv_nsec) / 1e9
end
local inputs = {}
for n = 0, 9 do
    local fd = C.open("/dev/input/event" .. n, bit.bor(C.O_RDONLY, C.O_NONBLOCK, C.O_CLOEXEC))
    if fd >= 0 then inputs[#inputs + 1] = fd end
end
local event = ffi.new("struct { long sec, usec; uint16_t kind, code; int32_t value; }")
local function sleep(seconds)
    local finish = now() + seconds
    repeat
        for _, fd in ipairs(inputs) do
            while C.read(fd, event, ffi.sizeof(event)) == ffi.sizeof(event) do
                if is_press(event.kind, event.code, event.value) then error("closed by a tap", 0) end
            end
        end
        local left = finish - now()
        if left > 0 then C.usleep(math.min(left, 0.1) * 1e6) end
    until left <= 0
end

local http, ltn12 = require("socket.http"), require("ltn12")
http.TIMEOUT = 5
local id = kindle_id(HERE .. "/id.txt")
local function get(size)
    local parts = {}
    local ok, status, headers = http.request{ url = server .. "/next?gaps=1&id=" .. id .. size, sink = ltn12.sink.table(parts) }
    if not ok then return nil, "No answer from the bookshelf. Is Wi-Fi on?" end
    if status == 204 then return "", tonumber(headers.refresh) or 30 end
    if status ~= 200 then return nil, table.concat(parts) end
    return table.concat(parts), tonumber(headers.refresh) or 30, tonumber(headers["draw-seconds"])
end
local function say(text)
    os.execute("./fbink -q -c -m -M -S 3 '" .. text:gsub("[^%w%s.,?-]", "") .. "'")
end
local function battery()
    local pipe = io.popen("lipc-get-prop com.lab126.powerd battLevel 2>/dev/null || gasgauge-info -c 2>/dev/null")
    local level = pipe and pipe:read("*a"):match("%d+")
    if pipe then pipe:close() end
    if not level then log("couldn't read the battery") end
    return level
end

log(string.format("screen %dx%d, night mode was %s", fb._vinfo.xres, fb._vinfo.yres, night and "on" or "off"))
local _, why = xpcall(run, function(e) return e == "closed by a tap" and e or debug.traceback(e) end, {
    w = fb._vinfo.xres, h = fb._vinfo.yres, stride = fb._finfo.line_length, data = ffi.cast("uint8_t *", fb.data),
    update = function(mode, x, y, w, h) fb[modes[mode]](fb, x, y, w, h) end,
    wait = function() fb:refreshWaitForLastImp() end,
}, get, now, sleep, say, log, battery)
log(why)
http.TIMEOUT = 2
http.request(server .. "/bye?id=" .. id) -- leaves the group
if night then fb:setHWNightmode(true) end
fb:close()
