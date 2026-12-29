-- eShelf as a KOReader plugin. The drawing is eshelf.lua, a copy of the Kindle app. It runs as a coroutine here, so that
-- KOReader carries on in between: whenever the app would sleep, it hands back control for that long.
local Blitbuffer = require("ffi/blitbuffer")
local DataStorage = require("datastorage")
local Device = require("device")
local Geom = require("ui/geometry")
local GestureRange = require("ui/gesturerange")
local InfoMessage = require("ui/widget/infomessage")
local InputContainer = require("ui/widget/container/inputcontainer")
local InputDialog = require("ui/widget/inputdialog")
local NetworkMgr = require("ui/network/manager")
local PluginShare = require("pluginshare")
local UIManager = require("ui/uimanager")
local WidgetContainer = require("ui/widget/container/widgetcontainer")
local ffi = require("ffi")
local http = require("socket.http")
local logger = require("logger")
local ltn12 = require("ltn12")
local socketutil = require("socketutil")
local time = require("ui/time")
local Screen = Device.screen

local REFRESH = { full = "refreshFull", ui = "refreshUI", fast = "refreshFast" }

local Cover = InputContainer:extend{ name = "eshelf_cover", covers_fullscreen = true }

function Cover:init()
    self.dimen = Geom:new{ x = 0, y = 0, w = Screen:getWidth(), h = Screen:getHeight() }
    if Device:hasKeys() then self.key_events.Press = { { Device.input.group.Any } } end
    if Device:isTouchDevice() then self.ges_events.Tap = { GestureRange:new{ ges = "tap", range = self.dimen } } end
    -- Drawn here in gray, then copied to the screen, which can be in color or turned around.
    self.gray = Blitbuffer.new(self.dimen.w, self.dimen.h, Blitbuffer.TYPE_BB8)
    self.gray:fill(Blitbuffer.COLOR_WHITE)
    self.night = Screen.night_mode
    if self.night then Screen:toggleNightMode() end
    self:keepAwake(true)
end

function Cover:keepAwake(on)
    if on then
        self.paused = PluginShare.pause_auto_suspend
        UIManager:preventStandby()
    else
        UIManager:allowStandby()
    end
    PluginShare.pause_auto_suspend = on or self.paused
    if Device:isKindle() then os.execute("lipc-set-prop com.lab126.powerd preventScreenSaver " .. (on and 1 or 0)) end
end

function Cover:paintTo(bb, x, y)
    bb:blitFrom(self.gray, x, y, 0, 0, self.dimen.w, self.dimen.h)
end

function Cover:get(path, timeout)
    local parts = {}
    socketutil:set_timeout(timeout or 5, 20)
    local ok, status, headers = http.request{ url = self.server .. path, sink = ltn12.sink.table(parts) }
    socketutil:reset_timeout()
    if not ok then return nil, "No answer from the eShelf server. Is Wi-Fi on?" end
    if status == 204 then return "", tonumber(headers.refresh) or 30 end
    if status ~= 200 then return nil, table.concat(parts) end
    return table.concat(parts), tonumber(headers.refresh) or 30, tonumber(headers["draw-seconds"])
end

function Cover:hush()
    if self.message then UIManager:close(self.message) end
    self.message = nil
end

function Cover:onShow()
    local screen = { w = self.dimen.w, h = self.dimen.h, stride = tonumber(self.gray.stride),
        data = ffi.cast("uint8_t *", self.gray.data) }
    function screen.update(mode, x, y, w, h)
        self:hush()
        if UIManager:getTopmostVisibleWidget() ~= self then return end -- shows up when whatever is on top closes
        Screen.bb:blitFrom(self.gray, x, y, x, y, w, h)
        Screen[REFRESH[mode]](Screen, x, y, w, h)
    end
    function screen.wait() Screen:refreshWaitForLast() end
    local task = coroutine.create(function()
        self.run(screen, function(options) return self:get("/next?gaps=1&id=" .. self.id .. options) end,
            function() return time.to_s(time.now()) end, coroutine.yield, function(text)
                self:hush()
                self.message = InfoMessage:new{ text = text }
                UIManager:show(self.message)
            end, function(text) logger.info("eShelf:", text) end, function()
                return Device:hasBattery() and Device:getPowerDevice():getCapacity()
            end)
    end)
    self.step = function()
        local ok, wait = coroutine.resume(task)
        if ok then return UIManager:scheduleIn(wait, self.step) end
        logger.warn("eShelf:", debug.traceback(task, wait))
        UIManager:close(self)
        UIManager:show(InfoMessage:new{ text = "eShelf stopped: " .. tostring(wait) })
    end
    UIManager:setDirty(self, "full")
    UIManager:scheduleIn(0.1, self.step)
    return true
end

function Cover:onClose()
    UIManager:close(self)
    return true
end
Cover.onTap = Cover.onClose
Cover.onPress = Cover.onClose
function Cover:onSuspend() UIManager:close(self) end -- the power button
function Cover:onSetRotationMode() return true end -- the drawing is made for the way it was held

function Cover:onCloseWidget()
    UIManager:unschedule(self.step)
    self:hush()
    self:keepAwake(false)
    if self.night then Screen:toggleNightMode() end
    self:get("/bye?id=" .. self.id, 2) -- leaves the group
    UIManager:setDirty(nil, "full")
end

local EShelf = WidgetContainer:extend{ name = "eshelf" }

function EShelf:init()
    self.ui.menu:registerToMainMenu(self)
end

function EShelf:addToMainMenu(menu_items)
    menu_items.eshelf = {
        text = "eShelf",
        sorting_hint = "more_tools",
        sub_item_table = {
            { text = "Show book covers", callback = function() self:open() end },
            { text = "Server address", keep_menu_open = true, callback = function() self:askForServer() end },
        },
    }
end

function EShelf:open()
    local server = G_reader_settings:readSetting("eshelf_server")
    if not server then return self:askForServer(function() self:open() end) end
    ESHELF_TEST = true -- luacheck: ignore
    local run, _, make_id = dofile(self.path .. "/eshelf.lua")
    ESHELF_TEST = nil -- luacheck: ignore
    NetworkMgr:runWhenConnected(function()
        UIManager:show(Cover:new{ server = server, run = run, id = make_id(DataStorage:getSettingsDir() .. "/eshelf-id.txt") })
    end)
end

function EShelf:askForServer(done)
    local dialog
    dialog = InputDialog:new{
        title = "eShelf server address",
        input = G_reader_settings:readSetting("eshelf_server") or "",
        input_hint = "192.168.0.50:8400",
        buttons = { {
            { text = "Cancel", id = "close", callback = function() UIManager:close(dialog) end },
            { text = "Save", is_enter_default = true, callback = function()
                local server = dialog:getInputText():gsub("%s", ""):gsub("/+$", ""):gsub("/screen$", "")
                if not server:find("://", 1, true) then server = "http://" .. server end
                if not server:match("^https?://[^/:]+:?%d*$") then return end
                G_reader_settings:saveSetting("eshelf_server", server)
                UIManager:close(dialog)
                if done then done() end
            end },
        } },
    }
    UIManager:show(dialog)
    dialog:onShowKeyboard()
end

return EShelf
