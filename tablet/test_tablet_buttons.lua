local binds, sent = {}, {}
local active_window, layers

hl = {
    on = function(event, callback)
        assert(event == "hyprland.start")
        assert(type(callback) == "function")
    end,
    bind = function(key, callback, options)
        binds[#binds + 1] = { key = key, callback = callback, options = options }
    end,
    get_active_window = function() return active_window end,
    get_layers = function() return layers end,
    dsp = {
        send_key_state = function(spec)
            return { mods = spec.mods, key = spec.key, window = spec.window, state = spec.state }
        end,
    },
    dispatch = function(spec)
        sent[#sent + 1] = spec
        return { success = true }
    end,
}

dofile("hypr/tablet-buttons.lua")

local magma_title = "Test board | Magma - Multiplayer art platform for Art Jams and creative workflows - Zen Browser"
for _, window in ipairs({
    false,
    { class = "zen" },
    { class = "zen", title = "A normal page - Zen Browser" },
    { class = "zen", title = "Magma - Multiplayer art platform for Art Jams and creative workflows - Zen Browser" },
    { class = "zen", title = "Magma help | Another website - Zen Browser" },
    { class = "com.microsoft.VSCode", title = magma_title },
}) do
    active_window, layers, sent = window or nil, {}, {}
    for _, bind in ipairs(binds) do bind.callback() end
    assert(#sent == 0, "Drawing shortcuts escaped the intended drawing windows")
end

for _, window in ipairs({
    { class = "krita", address = "0x1234" },
    { class = "zen", title = magma_title, address = "0x5678" },
}) do
    active_window = window
    for _, interactivity in ipairs({ 1, 2 }) do
        layers, sent = { { mapped = true, keyboard_interactivity = interactivity } }, {}
        for _, bind in ipairs(binds) do bind.callback() end
        assert(#sent == 0, "Drawing shortcut ran beneath an interactive shell layer")
    end
end

layers = {
    { mapped = true, keyboard_interactivity = 0 },
    { mapped = false, keyboard_interactivity = 1 },
}
local krita_actions = {
    { "CTRL", "z" }, { "", "e" }, { "", "plus" }, { "", "minus" },
    { "", "1" }, { "", "4" }, { "", "6" }, { "", "5" },
    { "", "Insert" }, { "SHIFT", "Delete" }, { "", "Prior" }, { "", "Next" },
}
local profiles = {
    {
        window = { class = "krita", address = "0x1234" },
        expected = krita_actions,
    },
    {
        window = { class = "org.kde.krita", address = "0x1234" },
        expected = krita_actions,
    },
    {
        window = { class = "zen", title = magma_title, address = "0x5678" },
        expected = {
            { "CTRL", "code:52" }, { "", "code:26" }, { "", "code:86" }, { "", "code:82" },
            { "", "code:115" }, { "ALT", "code:192" }, { "ALT", "code:191" }, { "ALT", "code:27" },
            { "SHIFT", "code:57" }, { "SHIFT", "code:119" }, { "ALT", "code:35" }, { "ALT", "code:34" },
        },
    },
}
for _, profile in ipairs(profiles) do
    active_window = profile.window
    assert(#binds == #profile.expected, "Missing requested tablet actions")
    for index, bind in ipairs(binds) do
        assert(bind.key == "code:" .. (190 + index), "Incorrect neutral-key routing")
        assert(bind.options.device.inclusive)
        assert(bind.options.device.list[1] == "input-remapper-keyboard")
        assert(not bind.options.locked, "Drawing bindings must not run while locked")
        sent = {}
        bind.callback()
        assert(#sent == 2, "A tablet press must produce a complete key tap")
        for state_index, state in ipairs({ "down", "up" }) do
            local event = sent[state_index]
            assert(event.state == state)
            assert(event.mods == profile.expected[index][1] and event.key == profile.expected[index][2])
            assert(event.window == "address:" .. profile.window.address, "Shortcut sent to another window")
        end
    end
end

print("Tablet routing tests passed: Krita/Magma actions, focus/layer guards and complete key taps")
