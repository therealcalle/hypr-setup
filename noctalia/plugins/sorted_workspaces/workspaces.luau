local images = {}
local lastImageError

local function workspaceColor(index, count)
    local position = count > 1 and (index - 1) / (count - 1) or 0.5
    local firstRole = position <= 0.5 and "secondary" or "primary"
    local secondRole = position <= 0.5 and "primary" or "tertiary"
    local first = noctalia.getColor(firstRole)
    local second = noctalia.getColor(secondRole)
    for _, role in ipairs({ firstRole, secondRole }) do
        local color = role == firstRole and first or second
        if color == nil or not color:match("^#%x%x%x%x%x%x$") then
            return nil, "The " .. role .. " theme color is unavailable"
        end
    end
    local amount = position <= 0.5 and position * 2 or (position - 0.5) * 2
    local channels = {}
    for offset = 2, 6, 2 do
        local a = tonumber(first:sub(offset, offset + 1), 16)
        local b = tonumber(second:sub(offset, offset + 1), 16)
        table.insert(channels, string.format("%02x", math.floor(a + (b - a) * amount + 0.5)))
    end
    return "#" .. table.concat(channels)
end

local function workspaceImage(id, width, active, index, count)
    local color, colorError = workspaceColor(index, count)
    if color == nil then
        return nil, colorError
    end
    local directory, err = noctalia.pluginDataDir()
    if directory == nil then
        return nil, "Cannot access plugin data directory: " .. tostring(err)
    end

    local output = (barWidget.outputName() or "unknown"):gsub("[^%w_-]", "_")
    local label = tostring(id)
    local role = active and "active" or "inactive"
    local key = output .. "-" .. label .. "-" .. role .. "-" .. color:sub(2) .. "-w" .. width .. "-v4"
    if images[key] == nil then
        local path = directory .. "/workspace-" .. key .. ".svg"
        local highlight = ""
        if active then
            highlight = string.format([[
  <defs>
    <linearGradient id="glow" x1="0" y1="1" x2="0" y2="0">
      <stop offset="0" stop-color="%s" stop-opacity="0.3"/>
      <stop offset="1" stop-color="%s" stop-opacity="0"/>
    </linearGradient>
  </defs>
  <rect width="%d" height="24" fill="url(#glow)"/>
  <path d="M 0.5 7 V 23.5 M %g 7 V 23.5" fill="none" stroke="%s" stroke-opacity="0.55"/>
]], color, color, width, width - 0.5, color)
        end
        local svg = string.format([[
<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="24" viewBox="0 0 %d 24">
%s
  <text x="%g" y="12" text-anchor="middle" dominant-baseline="central" font-family="sans-serif" font-size="13" fill="%s" opacity="%g">%s</text>
</svg>
]], width, width, highlight, width / 2, color, active and 1 or 0.6, label)
        local ok, writeError = noctalia.writeFile(path, svg)
        if not ok then
            return nil, "Cannot create workspace image: " .. tostring(writeError)
        end
        images[key] = path
    end
    return images[key]
end

local function switchWorkspace(id)
    local command = "hl.dispatch(hl.dsp.focus({ workspace = " .. id .. " }))"
    local accepted = noctalia.runAsync({ "hyprctl", "eval", command }, function(result)
        if result.exitCode ~= 0 or result.timedOut then
            noctalia.notifyError("Workspace switch failed", result.stderr)
        end
    end)
    if not accepted then
        noctalia.notifyError("Workspace switch failed", "Could not start hyprctl")
    end
end

local function render(snapshot)
    if snapshot == nil or snapshot.error ~= nil then
        local message = snapshot and snapshot.error or "Waiting for workspace data"
        barWidget.render(ui.row({ tooltip = message }, {
            ui.label({ text = "WS !", color = "error" }),
        }))
        return
    end

    local width = 24
    for _, workspace in ipairs(snapshot.workspaces) do
        width = math.max(width, 24 + math.max(0, #tostring(workspace) - 2) * 8)
    end

    local items = {}
    for index, workspace in ipairs(snapshot.workspaces) do
        local id = workspace
        local content
        local active = id == snapshot.focused
        local path, err = workspaceImage(id, width, active, index, #snapshot.workspaces)
        if path ~= nil then
            lastImageError = nil
            content = ui.image({ path = path, width = width, height = 24, fit = "contain" })
        else
            if err ~= lastImageError then
                noctalia.notifyError("Workspace image failed", err)
                lastImageError = err
            end
            content = ui.label({ text = tostring(id), color = active and "primary" or "outline_variant" })
        end
        table.insert(items, ui.row({
            width = width,
            height = 24,
            align = "center",
            justify = "center",
            onClick = function() switchWorkspace(id) end,
        }, { content }))
    end
    barWidget.render(ui.row({ gap = 6, align = "center" }, items))
end

noctalia.state.watch("snapshot", render)

function update()
    render(noctalia.state.get("snapshot"))
end
