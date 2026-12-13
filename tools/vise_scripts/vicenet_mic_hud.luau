-- Pure ViceNet Minimal Mic Status Pill for VISE (GTA VI 1.0.2.1)
-- Mirrors controller_ptt.py's double-tap D-Pad Left Push-to-Talk state on-screen
-- with zero button overrides and zero gameplay side effects.

local INPUT_FRONTEND_LEFT = 189
local DOUBLE_TAP_WINDOW_S = 0.42

local ptt_active = false
local ptt_busy_until = 0.0
local last_dleft_t = -10.0

local function draw_pill(label, r, g, b)
    if not hud or not hud.draw_text then return end
    if hud.draw_rect then
        hud.draw_rect(0.50, 0.030, 0.072, 0.028, 12, 14, 18, 175)
    end
    hud.draw_text(label, 0.50, 0.020, 0.30, r, g, b, 245, true)
end

vise.on_tick(function()
    local now = os.clock()
    if controls and controls.is_just_pressed and controls.is_just_pressed(0, INPUT_FRONTEND_LEFT) then
        if (now - last_dleft_t) <= DOUBLE_TAP_WINDOW_S then
            last_dleft_t = -10.0
            if not ptt_active then
                ptt_active = true
                ptt_busy_until = 0.0
            else
                ptt_active = false
                ptt_busy_until = now + 2.0
            end
        else
            last_dleft_t = now
        end
    end

    if ptt_active then
        draw_pill("MIC", 255, 78, 78)
    elseif now < ptt_busy_until then
        draw_pill("...", 245, 200, 70)
    end
end)
