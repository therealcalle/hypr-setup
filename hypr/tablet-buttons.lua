-- Input Remapper's Drawing pad preset emits neutral F13-F24 keycodes.
-- Only its virtual keyboard is consumed; the pen remains a separate device.
hl.on("hyprland.start", function()
    hl.exec_cmd("input-remapper-control --command autoload")
end)

-- Magma stores physical US key positions, even when its German UI relabels
-- Undo as Ctrl+Y. XKB codes avoid layout/AltGr ambiguity. Other shortcuts are
-- defaults; Delete layer requires the user's saved Shift+Delete assignment.
local actions = {
    {
        description = "Tablet left 1: Undo",
        krita = { mods = "CTRL", key = "z" },
        magma = { mods = "CTRL", key = "code:52" },
    },
    {
        description = "Tablet left 2: Eraser",
        krita = { mods = "", key = "e" },
        magma = { mods = "", key = "code:26" },
    },
    {
        description = "Tablet left 3: Zoom in",
        krita = { mods = "", key = "plus" },
        magma = { mods = "", key = "code:86" },
    },
    {
        description = "Tablet left 4: Zoom out",
        krita = { mods = "", key = "minus" },
        magma = { mods = "", key = "code:82" },
    },
    {
        description = "Tablet left 5: Zoom 100%",
        krita = { mods = "", key = "1" },
        magma = { mods = "", key = "code:115" },
    },
    {
        description = "Tablet left 6: Rotate left",
        krita = { mods = "", key = "4" },
        magma = { mods = "ALT", key = "code:192" },
    },
    {
        description = "Tablet left 7: Rotate right",
        krita = { mods = "", key = "6" },
        magma = { mods = "ALT", key = "code:191" },
    },
    {
        description = "Tablet left 8: Reset rotation",
        krita = { mods = "", key = "5" },
        magma = { mods = "ALT", key = "code:27" },
    },
    {
        description = "Tablet right 1: New paint layer",
        krita = { mods = "", key = "Insert" },
        magma = { mods = "SHIFT", key = "code:57" },
    },
    {
        description = "Tablet right 2: Delete layer",
        krita = { mods = "SHIFT", key = "Delete" },
        magma = { mods = "SHIFT", key = "code:119" },
    },
    {
        description = "Tablet right 3: Next layer",
        krita = { mods = "", key = "Prior" },
        magma = { mods = "ALT", key = "code:35" },
    },
    {
        description = "Tablet right 4: Previous layer",
        krita = { mods = "", key = "Next" },
        magma = { mods = "ALT", key = "code:34" },
    },
}

for index, action in ipairs(actions) do
    -- Hyprland uses XKB keycodes, eight above the preset's evdev codes.
    hl.bind("code:" .. (190 + index), function()
        local window = hl.get_active_window()
        local keys
        if window and (window.class == "krita" or window.class == "org.kde.krita") then
            keys = action.krita
        -- This is editor-title detection, not browser-origin verification.
        elseif window and window.class == "zen" and window.title
            and window.title:match("^.+ | Magma .+Multiplayer art platform for Art Jams and creative workflows .+Zen Browser$") then
            keys = action.magma
        else
            return
        end

        -- Shell layers can take keyboard focus while the last window stays active.
        for _, layer in ipairs(hl.get_layers()) do
            if layer.mapped and layer.keyboard_interactivity ~= 0 then
                return
            end
        end

        local shortcut = {
            mods = keys.mods,
            key = keys.key,
            window = "address:" .. window.address,
            state = "down",
        }
        local pressed = hl.dispatch(hl.dsp.send_key_state(shortcut))
        -- Complete each tap immediately, so focus changes cannot strand a held key.
        shortcut.state = "up"
        local released = hl.dispatch(hl.dsp.send_key_state(shortcut))
        if not pressed.success then
            return pressed
        end
        return released
    end, {
        description = action.description,
        device = { inclusive = true, list = { "input-remapper-keyboard" } },
        ignore_mods = true,
        locked = false,
    })
end
