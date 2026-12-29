-- Uses the eShelf plugin inside a real KOReader, the way a person would. koreader/test_plugin.sh starts it.
local Device = require("device")
local Event = require("ui/event")
local Geom = require("ui/geometry")
local InfoMessage = require("ui/widget/infomessage")
local UIManager = require("ui/uimanager")
local http = require("socket.http")
local Screen = Device.screen
local PORT, OUT = os.getenv("ESHELF_PORT"), os.getenv("ESHELF_OUT")

local Test = require("ui/widget/container/widgetcontainer"):extend{ name = "eshelftest" }
local started

function Test:init()
    if started or not self.ui.eshelf then return end
    started = true
    local requests, books, body = {}, 0, nil
    local request = http.request
    http.request = function(r)
        local got, sink = {}, r.sink
        r.sink = function(chunk, err) got[#got + 1] = chunk return sink(chunk, err) end
        local ok, status, headers = request(r)
        requests[#requests + 1] = r.url:match("//[^/]+(/[^?]*)")
        if status == 200 and r.url:find("/next", 1, true) then books, body = books + 1, table.concat(got) end
        return ok, status, headers
    end
    local function wait(seconds) UIManager:scheduleIn(seconds, self.resume) coroutine.yield() end
    local function top() return UIManager:getTopmostVisibleWidget() end
    local function menu(n)
        local items = {}
        self.ui.eshelf:addToMainMenu(items)
        items.eshelf.sub_item_table[n].callback()
    end
    local function is_cover() -- what is really on the screen against what the server sent
        local W, H = Screen:getWidth(), Screen:getHeight()
        local at, wrong = #body - W * H, 0
        for y = 0, H - 1, 3 do for x = 0, W - 1, 3 do
            if Screen.bb:getPixel(x, y):getColor8().a ~= body:byte(at + y * W + x + 1) then wrong = wrong + 1 end
        end end
        return wrong
    end
    local function tap() UIManager:sendEvent(Event:new("Gesture", { ges = "tap", pos = Geom:new{ x = 90, y = 90, w = 0, h = 0 } })) end
    local task = coroutine.create(function()
        local rotation = tonumber(os.getenv("ESHELF_ROTATION") or "0")
        if rotation ~= 0 then Screen:setRotationMode(rotation) end
        Screen:toggleNightMode()
        local night = Screen.night_mode
        wait(1)
        while top().text do UIManager:close(top()) end -- KOReader's own messages on its first start
        local home = top()
        menu(1) -- asks for the address the first time
        wait(1)
        local dialog -- under the keyboard
        for _, window in ipairs(UIManager._window_stack) do
            if window.widget.title == "eShelf server address" then dialog = window.widget end
        end
        assert(dialog, "should ask for the address")
        dialog:setInputText(" 127.0.0.1:" .. PORT .. "/screen ")
        dialog.buttons[1][2].callback()
        wait(5)
        assert(top().name == "eshelf_cover", "should show the covers")
        assert(Screen.night_mode ~= night, "night mode should be off")
        assert(body, "should have a book")
        assert(is_cover() > 1000, "should still be drawing")
        Screen:shot(OUT .. "-drawing.png")
        local popup = InfoMessage:new{ text = "Something from KOReader" }
        UIManager:show(popup)
        wait(2)
        assert(top() == popup, "should leave other messages alone")
        UIManager:close(popup)
        wait(9)
        assert(is_cover() == 0, "the finished cover is wrong in " .. is_cover() .. " places")
        Screen:shot(OUT .. "-finished.png")
        for _ = 1, 40 do wait(1) if books > 1 then break end end
        assert(books > 1, "should get another book")
        wait(1)
        tap()
        wait(1)
        assert(top() == home, "a tap should go back to KOReader")
        assert(Screen.night_mode == night, "night mode should be back")
        assert(not require("pluginshare").pause_auto_suspend, "should be allowed to sleep again")
        assert(requests[#requests] == "/bye", "should tell the server")
        local count = #requests
        wait(7)
        assert(#requests == count, "should leave the server alone after closing")
        G_reader_settings:saveSetting("eshelf_server", "http://127.0.0.1:1") -- nobody there
        menu(1)
        wait(2)
        assert(top().text and top().text:find("No answer from the eShelf server", 1, true), "should say there is no answer")
        tap() -- away with the message
        wait(1)
        UIManager:broadcastEvent(Event:new("Suspend")) -- the power button
        wait(1)
        assert(top() == home, "should close when the device goes to sleep")
    end)
    self.resume = function()
        local ok, why = coroutine.resume(task)
        if ok and coroutine.status(task) ~= "dead" then return end
        local file = io.open(OUT .. ".txt", "w")
        file:write(ok and "ok" or debug.traceback(task, why), "\n")
        for _, window in ipairs(ok and {} or UIManager._window_stack) do
            file:write("on screen: ", tostring(window.widget.name or window.widget.title or window.widget.text), "\n")
        end
        file:close()
        os.exit(ok and 0 or 1)
    end
    UIManager:scheduleIn(1, self.resume)
end

return Test
