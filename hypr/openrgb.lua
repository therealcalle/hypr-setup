hl.on("hyprland.start", function()
    hl.exec_cmd("systemctl --user start --no-block hyprnew-openrgb.service")
end)
