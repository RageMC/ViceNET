-- ViceNet Minimal In-Game Mic HUD Pill (VISE 1.0.2.1)
-- Pure visual-only companion for tools/controller_ptt.py (ZERO game controls blocked).
-- Draws a tiny top-center "MIC" pill while 2x D-Pad Left hands-free talk is active,
-- briefly switches to "..." while Whisper transcribes, then vanishes cleanly.

local elapsed = 0.0
local mic_live = false
local mic_opened_at = 0.0
local mic_sending_until = 0.0
local last_left_tap = 0.0
local prev_left = false

local DOUBLE_TAP_WINDOW_SEC = 0.36
local MAX_MIC_OPEN_SEC = 15.0

local function pad_down(name: string): boolean
    if type(vise.input) ~= "table" or type(vise.input.pad_is_down) ~= "function" then
        return false
    end
    local ok, v = pcall(vise.input.pad_is_down, name)
    return ok and v == true
end

vise.on_tick(function(dt: number)
    local safe_dt = if type(dt) == "number" and dt > 0 and dt < 0.1 then dt else (1 / 60)
    elapsed += safe_dt

    local d_left = pad_down("DPAD_LEFT")
    if d_left and not prev_left then
        if (elapsed - last_left_tap) <= DOUBLE_TAP_WINDOW_SEC then
            last_left_tap = 0.0
            mic_live = not mic_live
            if mic_live then
                mic_opened_at = elapsed
                mic_sending_until = 0.0
            else
                mic_sending_until = elapsed + 0.55
            end
        else
            last_left_tap = elapsed
        end
    end
    prev_left = d_left

    if mic_live and (elapsed - mic_opened_at) >= MAX_MIC_OPEN_SEC then
        mic_live = false
        mic_sending_until = elapsed + 0.55
    end
end)

vise.ui.on_hud(function()
    local sw, _sh = vise.ui.viewport_size()
    if not sw or sw <= 0 then
        return
    end
    if mic_live then
        local w, h = 76, 22
        local x = math.floor((sw - w) * 0.5)
        vise.ui.draw_rect(x, 16, w, h, 14, 14, 18, 200, 11)
        vise.ui.draw_rect(x + 9, 22, 10, 10, 255, 55, 65, 255, 5)
        vise.ui.draw_text(x + 25, 20, "MIC", 245, 245, 248, 245)
    elseif elapsed < mic_sending_until then
        local w, h = 44, 22
        local x = math.floor((sw - w) * 0.5)
        vise.ui.draw_rect(x, 16, w, h, 14, 14, 18, 175, 11)
        vise.ui.draw_text(x + 12, 20, "...", 185, 215, 255, 230)
    end
end)

vise.log("vicenet_mic_hud: loaded (2x D-Pad Left passive MIC indicator)")
