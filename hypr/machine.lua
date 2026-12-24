hl.config({ input = { kb_layout = "de" } })

local outputs = { "HDMI-A-1", "DP-1", "DP-2", "DP-3" }
for index, output in ipairs(outputs) do
    hl.monitor({
        output = output,
        mode = "1920x1080@60",
        position = ((index - 1) * 1920) .. "x0",
        scale = "1",
    })
end
for workspace = 1, 9 do
    hl.workspace_rule({
        workspace = tostring(workspace),
        monitor = "DP-" .. (((workspace - 1) % 3) + 1),
        default = workspace <= 3,
    })
end
hl.workspace_rule({ workspace = "10", monitor = "HDMI-A-1", default = true })
