local plugin = "noctalia/plugins/sorted_workspaces/"
local state = {}
local watchers = {}
local pending = {}
local subscription
local messages = {}
local jsonValues = {}
local written = {}

noctalia = {
    setUpdateInterval = function() end,
    log = function(message) table.insert(messages, message) end,
    notifyError = function(title, message) table.insert(messages, title .. ": " .. message) end,
    getColor = function(role)
        return ({
            primary = "#b07cd8",
            secondary = "#d4679a",
            tertiary = "#6b9dd4",
        })[role]
    end,
    pluginDataDir = function() return "/mock/state" end,
    writeFile = function(path, contents) written[path] = contents; return true end,
    compositor = {
        name = function() return "hyprland" end,
        subscribe = function(_, callback) subscription = callback; return 1 end,
    },
    state = {
        set = function(key, value)
            state[key] = value
            if watchers[key] then watchers[key](value) end
        end,
        get = function(key) return state[key] end,
        watch = function(key, callback) watchers[key] = callback end,
    },
    json = {
        decode = function(value) return jsonValues[value], "invalid JSON" end,
    },
    runAsync = function(args, callback)
        table.insert(pending, { args = args, callback = callback })
        return true
    end,
}

local rendered
barWidget = {
    render = function(tree) rendered = tree end,
    outputName = function() return "DP-1" end,
}
ui = {
    row = function(props, children) return { props = props, children = children } end,
    label = function(props) return { props = props } end,
    image = function(props) return { props = props } end,
}

local function answer(index, payload)
    local request = table.remove(pending, index)
    request.callback({ exitCode = 0, stdout = payload, stderr = "" })
end

jsonValues.workspaces = {
    { id = 6, windows = 1 },
    { id = 1, windows = 1 },
    { id = 2, windows = 0 },
    { id = 4, windows = 0 },
    { id = 10, windows = 0 },
    { id = -99, windows = 1 },
}
jsonValues.monitors = {
    { focused = true, activeWorkspace = { id = 4 } },
    { focused = false, activeWorkspace = { id = 10 } },
}

dofile(plugin .. "monitor.luau")
update()
assert(#pending == 2)
answer(2, "monitors")
answer(1, "workspaces")
assert(table.concat(state.snapshot.workspaces, ",") == "1,4,6,10")
assert(state.snapshot.focused == 4)

subscription("workspace", "5")
assert(#pending == 2, "workspace events must start a refresh immediately")
update()
subscription("focusedmon", "DP-2")
answer(1, "workspaces")
answer(1, "monitors")
assert(state.snapshot.focused == 4)
assert(#pending == 2, "a stale snapshot must be refreshed immediately")
update()
assert(#pending == 2)
answer(1, "workspaces")
answer(1, "monitors")
assert(table.concat(state.snapshot.workspaces, ",") == "1,4,6,10")

subscription("openwindow", "")
update()
answer(1, "invalid")
answer(1, "monitors")
assert(state.snapshot.error:find("Invalid hyprctl workspaces JSON", 1, true))
assert(#messages > 0)
update()
answer(1, "workspaces")
answer(1, "monitors")
assert(state.snapshot.error == nil)

jsonValues.workspaces[#jsonValues.workspaces + 1] = { type = "normal", name = "gaming", windows = 1 }
subscription("createworkspace", "gaming")
answer(1, "workspaces")
answer(1, "monitors")
assert(table.concat(state.snapshot.workspaces, ",") == "1,4,6,10", "named workspaces must not break numbered workspaces")
jsonValues.monitors[1].activeWorkspace = { type = "normal", name = "gaming" }
subscription("workspace", "gaming")
answer(1, "workspaces")
answer(1, "monitors")
assert(state.snapshot.focused == "gaming" and table.concat(state.snapshot.workspaces, ",") == "1,6,10")
jsonValues.monitors[1].activeWorkspace = { id = 4 }
jsonValues.workspaces[#jsonValues.workspaces] = { type = "normal", name = "gaming" }
subscription("workspace", "4")
answer(1, "workspaces")
answer(1, "monitors")
assert(state.snapshot.error:find("window count", 1, true), "malformed named workspaces must still report errors")
table.remove(jsonValues.workspaces)
update()
answer(1, "workspaces")
answer(1, "monitors")
assert(state.snapshot.error == nil)

dofile(plugin .. "workspaces.luau")
update()
assert(#rendered.children == 4)
local image = rendered.children[2].children[1].props
assert(image.path == "/mock/state/workspace-DP-1-4-active-bc75c3-w24-v4.svg")
assert(written[image.path]:find("<linearGradient", 1, true))
assert(written[image.path]:find('M 0.5 7 V 23.5 M 23.5 7 V 23.5', 1, true))
assert(written[image.path]:find(">4</text>", 1, true))
local function textLayout(item)
    local props = item.children[1].props
    assert(props.width == item.props.width and props.height == 24)
    local text = assert(written[props.path]:match("<text .-</text>"))
    return (text:gsub('fill="#%x+"', 'fill="color"'):gsub('opacity="[%d.]+"', 'opacity="alpha"'))
end
local function textColor(item)
    return assert(written[item.children[1].props.path]:match('<text .-fill="(#[%x]+)"'))
end
local activeLayout = textLayout(rendered.children[2])
local inactiveSvg = written[rendered.children[1].children[1].props.path]
assert(not inactiveSvg:find("<linearGradient", 1, true))
assert(inactiveSvg:find('fill="#d4679a" opacity="0.6"', 1, true))
local colorsBeforeFocus = {}
for index, item in ipairs(rendered.children) do
    colorsBeforeFocus[index] = textColor(item)
end
rendered.children[2].props.onClick()
assert(pending[1].args[1] == "hyprctl")
assert(pending[1].args[2] == "eval")
assert(pending[1].args[3] == "hl.dispatch(hl.dsp.focus({ workspace = 4 }))")
for _, item in ipairs(rendered.children) do
    assert(item.props.width == 24 and item.props.height == 24)
end
noctalia.state.set("snapshot", { workspaces = { 1, 4, 6, 10 }, focused = 6 })
for index, item in ipairs(rendered.children) do
    assert(textColor(item) == colorsBeforeFocus[index], "focus must not redistribute the gradient")
end
assert(textLayout(rendered.children[2]) == activeLayout,
    "a workspace must keep identical text geometry when losing focus")
local inactiveLayout = textLayout(rendered.children[2])
noctalia.state.set("snapshot", { workspaces = { 1, 4, 6, 10 }, focused = 4 })
assert(textLayout(rendered.children[2]) == inactiveLayout,
    "a workspace must keep identical text geometry when gaining focus")
for _, item in ipairs(rendered.children) do
    assert(item.props.width == 24 and item.props.height == 24)
end
noctalia.state.set("snapshot", { workspaces = { 1, 100 }, focused = 1 })
for _, item in ipairs(rendered.children) do
    assert(item.props.width == 32)
end
assert(textColor(rendered.children[1]) == "#d4679a")
assert(textColor(rendered.children[2]) == "#6b9dd4")
noctalia.state.set("snapshot", { workspaces = { 1, 4, 10 }, focused = 4 })
assert(textColor(rendered.children[1]) == "#d4679a")
assert(textColor(rendered.children[2]) == "#b07cd8",
    "the middle visible workspace must be purple regardless of numbering gaps")
assert(textColor(rendered.children[3]) == "#6b9dd4")
noctalia.state.set("snapshot", { workspaces = { 1, 4, 6, 9, 10 }, focused = 4 })
assert(textColor(rendered.children[2]) == "#c272b9",
    "adding visible workspaces must redistribute intermediate colours")
assert(textColor(rendered.children[3]) == "#b07cd8")
assert(textColor(rendered.children[4]) == "#8e8dd6")
noctalia.state.set("snapshot", { workspaces = { 4 }, focused = 4 })
assert(textColor(rendered.children[1]) == "#b07cd8", "a single workspace must use the centre colour")
noctalia.state.set("snapshot", { workspaces = {}, focused = nil })
assert(#rendered.children == 0)
local getColor = noctalia.getColor
noctalia.getColor = function() return nil end
noctalia.state.set("snapshot", { workspaces = { 4 }, focused = 4 })
assert(rendered.children[1].children[1].props.text == "4")
assert(messages[#messages]:find("theme color is unavailable", 1, true))
noctalia.getColor = getColor
print("Sorted workspaces, focus, refresh races, errors, clicks, stable widths, text alignment and dynamic gradient: OK")
