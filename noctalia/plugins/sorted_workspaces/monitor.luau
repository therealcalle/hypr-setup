local revision = 0
local dirty = true
local inFlight = false
local lastError
local refresh

local function reportError(message)
    if message ~= lastError then
        noctalia.log("Workspace monitor: " .. message)
        lastError = message
    end
    noctalia.state.set("snapshot", { error = message })
end

local function invalidate()
    revision = revision + 1
    dirty = true
    refresh()
end

local function buildSnapshot(workspaces, monitors)
    if type(workspaces) ~= "table" or type(monitors) ~= "table" then
        return nil, "Invalid workspace or monitor response"
    end

    local active = {}
    local focused
    for _, monitor in ipairs(monitors) do
        local workspace = monitor.activeWorkspace
        if type(workspace) ~= "table" or not (
            type(workspace.id) == "number" or
            (type(workspace.name) == "string" and workspace.name ~= "" and
             (workspace.type == "normal" or workspace.type == "special"))
        ) then
            return nil, "Monitor response is missing an active workspace"
        end
        local id = workspace.id
        if type(id) == "number" then
            active[id] = true
        end
        if monitor.focused then
            focused = id or workspace.name
        end
    end

    if focused == nil then
        return nil, "No focused monitor available"
    end

    local visible = {}
    for _, workspace in ipairs(workspaces) do
        local named = type(workspace.name) == "string" and workspace.name ~= "" and
            (workspace.type == "normal" or workspace.type == "special")
        if (type(workspace.id) ~= "number" and not named) or type(workspace.windows) ~= "number" then
            return nil, "Workspace response is missing an ID or window count"
        end
        if type(workspace.id) == "number" and workspace.id > 0 and
            (workspace.windows > 0 or active[workspace.id]) then
            table.insert(visible, workspace.id)
        end
    end
    table.sort(visible)
    return { workspaces = visible, focused = focused }
end

refresh = function()
    if inFlight or not dirty then
        return
    end

    inFlight = true
    dirty = false
    local startedAt = revision
    local remaining = 2
    local responses = {}
    local failure

    local function completed(key, result)
        if result == nil then
            failure = "Could not start hyprctl"
        elseif result.exitCode ~= 0 or result.timedOut or result.stdoutTruncated then
            failure = "hyprctl " .. key .. " failed: " .. (result.stderr or "")
        else
            local decoded, err = noctalia.json.decode(result.stdout)
            if decoded == nil then
                failure = "Invalid hyprctl " .. key .. " JSON: " .. tostring(err)
            else
                responses[key] = decoded
            end
        end
        remaining = remaining - 1
        if remaining ~= 0 then
            return
        end

        inFlight = false
        -- Discard a snapshot if the compositor changed while it was being read.
        if startedAt ~= revision then
            dirty = true
            refresh()
            return
        end
        if failure ~= nil then
            reportError(failure)
            dirty = true
            return
        end
        local snapshot, err = buildSnapshot(responses.workspaces, responses.monitors)
        if snapshot == nil then
            reportError(err)
            dirty = true
            return
        end
        lastError = nil
        noctalia.state.set("snapshot", snapshot)
    end

    for _, key in ipairs({ "workspaces", "monitors" }) do
        local accepted = noctalia.runAsync({ "hyprctl", "-j", key }, function(result)
            completed(key, result)
        end)
        if not accepted then
            completed(key, nil)
        end
    end
end

local events = {
    workspace = true, workspacev2 = true,
    focusedmon = true, focusedmonv2 = true,
    createworkspace = true, createworkspacev2 = true,
    destroyworkspace = true, destroyworkspacev2 = true,
    moveworkspace = true, moveworkspacev2 = true,
    renameworkspace = true,
    monitoradded = true, monitoraddedv2 = true,
    monitorremoved = true, monitorremovedv2 = true,
    openwindow = true, closewindow = true,
    movewindow = true, movewindowv2 = true,
    configreloaded = true,
}

if noctalia.compositor.name() ~= "hyprland" then
    reportError("This widget requires Hyprland")
    dirty = false
else
    local subscription = noctalia.compositor.subscribe({}, function(event)
        if event == "reset" then
            reportError("Hyprland event stream disconnected; reconnecting")
            invalidate()
        elseif events[event] then
            invalidate()
        end
    end)
    if subscription == nil then
        reportError("Could not subscribe to Hyprland events")
        dirty = false
    end
end

noctalia.setUpdateInterval(500)

function update()
    refresh()
end
