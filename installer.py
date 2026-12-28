#!/usr/bin/env python3
"""CachyOS Hyprland setup: preview first, then explicitly apply."""

import argparse
import ast
import configparser
import curses
from dataclasses import dataclass, field
from datetime import date, datetime, time
import difflib
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib


ROOT = Path(__file__).resolve().parent
BUNDLED_WALLPAPER = ROOT / "assets/wallpaper.jpg"
GROUPS = {
    "desktop": ("Desktop style, Nemo, terminal and screenshots", {
        "7zip", "alacritty", "fastfetch", "gnome-disk-utility", "nemo",
        "nemo-fileroller", "papirus-icon-theme", "qview", "swash",
    }),
    "apps": ("Zen, Discord, Spotify, VLC, VS Code and Krita", {
        "zen-browser-bin", "discord", "spotify-launcher", "vlc",
        "visual-studio-code-bin", "krita", "krita-plugin-gmic", "kseexpr",
        "libheif", "libmypaint", "python-pyqt6",
    }),
    "machine": ("This desktop's German layout and four displays", set()),
    "tablet": ("Huion Kamvas Pro 22 pad repair and drawing shortcuts", {
        "input-remapper", "xorg-xmodmap",
    }),
    "rgb": ("This desktop's ASRock/Corsair lighting", {
        "openrgb", "bubblewrap", "i2c-tools", "libnotify",
    }),
    "greeter": ("Existing Noctalia Greeter appearance only", {
        "greetd", "noctalia-greeter",
    }),
}
AUR = {"input-remapper", "zen-browser-bin", "visual-studio-code-bin"}


class SetupError(Exception):
    pass


def run(args, *, capture=False):
    return subprocess.run(
        [str(arg) for arg in args], check=True, text=True,
        stdout=subprocess.PIPE if capture else None,
    )


def privileged_command(*args):
    flags = ["-A"] if os.environ.get("SUDO_ASKPASS") else []
    return ["sudo", *flags, *map(str, args)]


def save_json(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as staging:
        temporary = Path(staging.name)
        try:
            staging.write((json.dumps(value, indent=2) + "\n").encode())
            staging.flush()
            os.fchmod(staging.fileno(), 0o600)
            os.fsync(staging.fileno())
            staging.close()
            os.replace(temporary, path)
        finally:
            if temporary.exists():
                temporary.unlink()


ROOT_FILE_STATE = r"""
import hashlib, json, os, stat, sys
path = sys.argv[1]
for parent in [path, *list(__import__('pathlib').Path(path).parents)]:
    try:
        info = os.lstat(parent)
    except FileNotFoundError:
        continue
    if stat.S_ISLNK(info.st_mode):
        raise ValueError(f"Refusing a symlink destination or parent: {parent}")
try:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
except FileNotFoundError:
    print("null")
    sys.exit(0)
with os.fdopen(fd, "rb") as stream:
    info = os.fstat(stream.fileno())
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Expected a regular file: {path}")
    print(json.dumps({"sha256": hashlib.sha256(stream.read()).hexdigest(),
                      "mode": stat.S_IMODE(info.st_mode), "uid": info.st_uid, "gid": info.st_gid}))
"""


def file_state(path, *, privileged=False):
    if privileged:
        result = run(privileged_command(sys.executable, "-c", ROOT_FILE_STATE, path), capture=True)
        return json.loads(result.stdout)
    regular_path(path)
    try:
        with path.open("rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                raise SetupError(f"Expected a regular file owned by the desktop user: {path}")
            return {"sha256": hashlib.sha256(stream.read()).hexdigest(),
                    "mode": stat.S_IMODE(info.st_mode), "uid": info.st_uid, "gid": info.st_gid}
    except FileNotFoundError:
        return None


def toml_value(value):
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, (str, int, float)):
        if isinstance(value, float) and not (-float("inf") < value < float("inf")):
            return str(value).lower()
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, list):
        return "[" + ", ".join(toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{json.dumps(k, ensure_ascii=False)} = {toml_value(v)}" for k, v in value.items()) + " }"
    raise SetupError(f"Unsupported TOML value: {type(value).__name__}")


def dump_toml(data):
    lines = []

    def table(values, prefix):
        if prefix:
            lines.append("[" + ".".join(json.dumps(key, ensure_ascii=False) for key in prefix) + "]\n")
        for key, value in values.items():
            if not isinstance(value, dict):
                lines.append(f"{json.dumps(key, ensure_ascii=False)} = {toml_value(value)}\n")
        for key, value in values.items():
            if isinstance(value, dict):
                lines.append("\n")
                table(value, (*prefix, key))

    table(data, ())
    text = "".join(lines)
    tomllib.loads(text)
    return text


def merge(base, patch):
    for key, value in patch.items():
        if isinstance(value, dict):
            if not isinstance(base.get(key), dict):
                base[key] = {}
            merge(base[key], value)
        else:
            base[key] = value
    return base


def read_toml(path):
    return tomllib.loads(path.read_text()) if path.exists() else {}


def ini_patch(before, patch):
    parser = configparser.ConfigParser(interpolation=None, delimiters=("=",), strict=True)
    parser.optionxform = str
    parser.read_string(before)
    for section, values in patch.items():
        if not parser.has_section(section):
            parser.add_section(section)
        for key, value in values.items():
            parser.set(section, key, value)
    output = io.StringIO()
    parser.write(output, space_around_delimiters=False)
    return output.getvalue()


def regular_path(path):
    for item in (path, *path.parents):
        if item.is_symlink():
            raise SetupError(f"Refusing a symlink destination or parent: {item}")
    if path.exists() and not path.is_file():
        raise SetupError(f"Expected a regular file: {path}")


@dataclass
class FileChange:
    path: Path
    data: bytes
    privileged: bool = False
    mode: int | None = None
    before: bytes | None = field(init=False)
    before_mode: int | None = field(init=False)

    def __post_init__(self):
        regular_path(self.path)
        self.before = self.path.read_bytes() if self.path.exists() else None
        self.before_mode = self.path.stat().st_mode & 0o777 if self.path.exists() else None
        if not self.privileged and self.path.exists() and self.path.stat().st_uid != os.getuid():
            raise SetupError(f"Destination is not owned by the desktop user: {self.path}")
        if self.mode is None:
            self.mode = self.before_mode if self.before_mode is not None else 0o644

    @property
    def changed(self):
        return self.before != self.data or self.before_mode != self.mode

    def current(self):
        regular_path(self.path)
        now = self.path.read_bytes() if self.path.exists() else None
        mode = self.path.stat().st_mode & 0o777 if self.path.exists() else None
        return now, mode

    def check_unchanged(self):
        now, mode = self.current()
        if now != self.before or mode != self.before_mode:
            raise SetupError(f"File changed since preview; rerun the installer: {self.path}")


@dataclass
class RootTomlChange(FileChange):
    privileged: bool = True

    def __post_init__(self):
        # A greeter's private directory must not require authentication just to preview.
        self.before = None
        self.before_mode = None

    def current(self):
        canonical = run(privileged_command("realpath", "-e", "--", self.path), capture=True).stdout.strip()
        if canonical != str(self.path):
            raise SetupError(f"Refusing a privileged symlink destination: {self.path}")
        mode = int(run(privileged_command("stat", "-c", "%f", "--", self.path), capture=True).stdout.strip(), 16)
        if not stat.S_ISREG(mode):
            raise SetupError(f"Expected a regular privileged file: {self.path}")
        data = run(privileged_command("cat", "--", self.path), capture=True).stdout.encode()
        return data, mode & 0o777

    def materialize(self):
        patch = tomllib.loads(self.data.decode())
        self.before, self.before_mode = self.current()
        self.mode = self.before_mode
        current = tomllib.loads(self.before.decode())
        self.data = dump_toml(merge(current, patch)).encode()


@dataclass
class Plan:
    files: list[FileChange] = field(default_factory=list)
    settings: list[tuple[str, str, str]] = field(default_factory=list)
    commands: list[list[str]] = field(default_factory=list)
    snapshots: list[Path] = field(default_factory=list)
    packages: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def put(self, path, data, *, privileged=False, mode=None):
        if any(change.path == path for change in self.files):
            raise SetupError(f"Duplicate destination: {path}")
        if isinstance(data, str):
            data = data.encode()
        self.files.append(FileChange(path, data, privileged, mode))

    def copy(self, source, destination, **kwargs):
        self.put(destination, (ROOT / source).read_bytes(), **kwargs)

    def command(self, *args):
        self.commands.append([str(arg) for arg in args])


@dataclass
class Context:
    config: Path
    data: Path
    state: Path

    @classmethod
    def current(cls):
        home = Path.home()
        paths = [
            Path(os.environ.get(name, str(home / default)))
            for name, default in (
                ("XDG_CONFIG_HOME", ".config"),
                ("XDG_DATA_HOME", ".local/share"),
                ("XDG_STATE_HOME", ".local/state"),
            )
        ]
        if not all(path.is_absolute() for path in paths):
            raise SetupError("XDG directories must be absolute")
        return cls(*paths)


def base_check(config, os_release=Path("/etc/os-release")):
    if not re.search(r'^ID=["\']?cachyos["\']?$', os_release.read_text(), re.M):
        raise SetupError("This version supports CachyOS only")
    entry = config / "hypr/hyprland.lua"
    if not entry.is_file():
        raise SetupError("Expected CachyOS Hyprland Lua configuration; legacy .conf is unsupported")
    text = entry.read_text()
    if 'require("config.variables")' not in text or 'require("config.binds")' not in text:
        raise SetupError("Unrecognized Hyprland entrypoint; refusing to guess where hooks belong")
    if text.index('require("config.variables")') > text.index('require("config.binds")'):
        raise SetupError("Variables must load before bindings in the supported CachyOS entrypoint")


def hardware_check(selected, sysfs=Path("/sys")):
    if "machine" in selected or "tablet" in selected:
        names = [
            path.read_text().strip()
            for path in (sysfs / "class/input").glob("event*/device/name")
        ]
        if "HUION Huion Monitor Pad" not in names:
            raise SetupError("The drawing-desktop profile requires the connected Huion monitor pad")
    if "rgb" in selected:
        if (sysfs / "class/dmi/id/board_name").read_text().strip() != "X870 Pro RS":
            raise SetupError("RGB profile requires the reviewed ASRock X870 Pro RS")
        ids = [
            path.read_text()
            for path in (sysfs / "class/hidraw").glob("hidraw*/device/uevent")
        ]
        if sum("HID_ID=0003:000026CE:000001A2\n" in value for value in ids) != 1:
            raise SetupError("Expected exactly one reviewed ASRock RGB USB device")
        devices = sysfs / "bus/i2c/devices"
        buses = [
            path for path in devices.glob("i2c-*")
            if (path / "name").read_text().startswith("SMBus PIIX4 adapter port 0 at ")
            and all((devices / f"{path.name[4:]}-{addr}/name").is_file()
                    and (devices / f"{path.name[4:]}-{addr}/name").read_text().strip() == "spd5118"
                    for addr in ("0051", "0053"))
        ]
        if len(buses) != 1:
            raise SetupError("RGB profile requires the reviewed RAM bus with both SPD drivers bound")


def remove_gaming_workspace_routing(text):
    if "gamingWorkspace" not in text:
        if "name:gaming" in text:
            raise SetupError("Unrecognized gaming workspace rules; review them before installing")
        return text
    replacements = (
        ('local gamingWorkspace = "name:gaming"\n', ""),
        ('hl.window_rule({ match = { content = "game" }, workspace = gamingWorkspace })\n', ""),
        ('hl.window_rule({ match = { class = gamingApps }, workspace = gamingWorkspace })\n', ""),
        (', workspace = gamingWorkspace', ""),
        ('    workspace        = gamingWorkspace,\n', ""),
    )
    for before, after in replacements:
        text = text.replace(before, after)
    if "gamingWorkspace" in text or "name:gaming" in text:
        raise SetupError("Unrecognized gaming workspace rules; review them before installing")
    return text


def hypr_hooks(plan, context, selected):
    entry = context.config / "hypr/hyprland.lua"
    text = entry.read_text()
    if "desktop" in selected:
        if 'require("config.windowrules")' in text:
            rules = context.config / "hypr/config/windowrules.lua"
            original_rules = rules.read_text()
            plan.put(rules, remove_gaming_workspace_routing(original_rules))
        hook = 'require("hyprnew.apps")'
        if hook not in text:
            anchor = 'require("config.variables")'
            text = text.replace(anchor, anchor + "\n" + hook, 1)
        plan.copy("hypr/apps-draft.lua", context.config / "hypr/hyprnew/apps.lua")
        bindings = context.config / "hypr/config/binds.lua"
        original = bindings.read_text()
        pattern = r'^hl\.bind\((?:mainMod \.\. " \+ A"|"SUPER \+ A"),.*$'
        if len(re.findall(pattern, original, re.M)) != 1:
            raise SetupError("Expected one standard Super+A binding; refusing to create duplicate shortcuts")
        replacement = (ROOT / "hypr/binds-draft.lua").read_text().strip().splitlines()[-1]
        plan.put(bindings, re.sub(pattern, lambda _: replacement, original, flags=re.M),
                 mode=bindings.stat().st_mode & 0o777)
    modules = []
    if "desktop" in selected:
        for name in ("appearance", "windowrules"):
            modules.append((name, f"hypr/{name}-draft.lua"))
    if "machine" in selected:
        modules.append(("machine", "hypr/machine.lua"))
    if "tablet" in selected:
        modules.extend([("tablet", "hypr/tablet-draft.lua"), ("tablet-buttons", "hypr/tablet-buttons.lua")])
    if "rgb" in selected:
        modules.append(("openrgb", "hypr/openrgb.lua"))
    for name, source in modules:
        plan.copy(source, context.config / f"hypr/hyprnew/{name}.lua")
        existing = f'require("config.{name}")'
        if name in {"tablet-buttons", "openrgb"} and existing in text:
            if (context.config / f"hypr/config/{name}.lua").read_bytes() != (ROOT / source).read_bytes():
                raise SetupError(f"Existing {name} hook differs; review it before installing")
            continue
        hook = f'require("hyprnew.{name}")'
        if hook not in text:
            text = text.rstrip() + "\n" + hook + "\n"
    if modules:
        plan.put(entry, text, mode=entry.stat().st_mode & 0o777)


def desktop(plan, context, wallpaper, online):
    config, data = context.config, context.data
    noctalia = {}
    for name in ("appearance", "bar", "launcher", "notifications"):
        merge(noctalia, read_toml(ROOT / f"noctalia/{name}-draft.toml"))
    # Preserve enabled third-party plugins and their sources.
    effective = {}
    for path in sorted((config / "noctalia").glob("*.toml")):
        if path.name != "zzzz-hyprnew.toml":
            merge(effective, read_toml(path))
    plugins = effective.get("plugins", {})
    enabled = list(dict.fromkeys([*plugins.get("enabled", []), "hyprnew/sorted_workspaces"]))
    sources = [source for source in plugins.get("source", [])
               if source.get("name") not in {"hyprnew", "hyprnew-preview"}]
    sources.append({"name": "hyprnew", "kind": "path",
                    "location": str(data / "hyprnew/plugins"), "enabled": True})
    merge(noctalia, {
        "plugins": {"enabled": enabled, "source": sources},
        "bar": {"default": {"center": ["hyprnew_workspaces"]}},
        "widget": {"hyprnew_workspaces": {"type": "hyprnew/sorted_workspaces:workspaces"}},
        "theme": {"source": "custom", "custom_palette": "bisexual", "mode": "dark",
                  "templates": {"builtin_ids": list(dict.fromkeys([
                      *effective.get("theme", {}).get("templates", {}).get("builtin_ids", []),
                      "gtk3", "gtk4", "qt", "alacritty",
                  ]))}},
        "shell": {"screenshot": {
            "pipe_to_command": True, "copy_to_clipboard": False, "save_to_file": False,
            "pipe_command": 'swash --stdin --name "swash-$(date +\'%Y-%m-%d_%H:%M:%S\').png"',
        }},
    })
    plan.put(config / "noctalia/zzzz-hyprnew.toml", dump_toml(noctalia))
    plan.copy("noctalia/palettes/bisexual.json", config / "noctalia/palettes/bisexual.json")
    for name in ("plugin.toml", "monitor.luau", "workspaces.luau"):
        plan.copy(f"noctalia/plugins/sorted_workspaces/{name}",
                  data / f"hyprnew/plugins/sorted_workspaces/{name}")

    settings_path = context.state / "noctalia/settings.toml"
    if online:
        plan.snapshots.append(settings_path)
        plan.command("noctalia", "msg", "config-reload")
        plan.command("noctalia", "msg", "color-scheme-set", "custom", "bisexual")
        plan.command("noctalia", "msg", "theme-mode-set", "dark")
        if wallpaper:
            plan.command("noctalia", "msg", "wallpaper-set", wallpaper)
        plan.command("noctalia", "msg", "templates-apply")
    else:
        settings = read_toml(settings_path)
        merge(settings, {"theme": {"source": "custom", "custom_palette": "bisexual", "mode": "dark"}})
        if wallpaper:
            paths = settings.setdefault("wallpaper", {})
            paths["default"] = {"path": str(wallpaper)}
            paths["last"] = {"path": str(wallpaper)}
            for monitor in paths.get("monitors", {}).values():
                monitor["path"] = str(wallpaper)
        plan.put(settings_path, dump_toml(settings), mode=0o600)
        plan.notes.append("Noctalia is offline: theme templates will be generated on its next start.")

    terminal = config / "alacritty/alacritty.toml"
    alacritty = read_toml(terminal)
    alacritty.pop("colors", None)
    imports = alacritty.setdefault("general", {}).setdefault("import", [])
    theme_path = str(config / "alacritty/themes/noctalia.toml")
    if theme_path not in imports and "~/.config/alacritty/themes/noctalia.toml" not in imports:
        imports.append(theme_path)
    merge(alacritty, {"window": {"opacity": 1.0, "padding": {"x": 8, "y": 8}}})
    plan.put(terminal, dump_toml(alacritty))
    for name in ("config.jsonc", "arch-bi.txt"):
        content = (ROOT / f"fastfetch/{name}").read_text().replace(
            "~/.config/fastfetch/arch-bi.txt", str(config / "fastfetch/arch-bi.txt"))
        plan.put(config / f"fastfetch/{name}", content)
    plan.copy("gtk-3.0/nemo.css", config / "gtk-3.0/nemo.css")
    css = config / "gtk-3.0/gtk.css"
    content = css.read_text() if css.exists() else ""
    for line in (ROOT / "gtk-3.0/gtk.css").read_text().splitlines():
        if line not in content.splitlines():
            content = content.rstrip() + "\n" + line + "\n"
    plan.put(css, content)
    gtk = config / "gtk-3.0/settings.ini"
    plan.put(gtk, ini_patch(gtk.read_text() if gtk.exists() else "",
                           {"Settings": {"gtk-icon-theme-name": "Papirus-Dark-Violet"}}))
    mime = config / "mimeapps.list"
    desired = configparser.ConfigParser(interpolation=None)
    desired.optionxform = str
    desired.read(ROOT / "mimeapps.list")
    plan.put(mime, ini_patch(mime.read_text() if mime.exists() else "",
                            {"Default Applications": dict(desired["Default Applications"])}))
    for source, prefix in (
        ("nemo/settings.dconf", "/org/nemo/"),
        ("nemo/terminal.dconf", "/org/cinnamon/desktop/applications/terminal/"),
    ):
        parser = configparser.ConfigParser(interpolation=None)
        parser.read(ROOT / source)
        for section in parser.sections():
            for key, value in parser[section].items():
                path = prefix + (section + "/" if section != "/" else "") + key
                before = run(["dconf", "read", path], capture=True).stdout.strip()
                if key == "disabled-actions":
                    existing = ast.literal_eval(before.removeprefix("@as ")) if before else []
                    value = repr(list(dict.fromkeys([*existing, *ast.literal_eval(value)])))
                if before != value:
                    plan.settings.append((path, before, value))
    plan.command(sys.executable, ROOT / "icons/apply-papirus-violet.py")


def build_plan(context, selected, *, machine=None, wallpaper=None, installed=(), online=False,
               system=Path("/")):
    unknown = selected - GROUPS.keys()
    if unknown:
        raise SetupError(f"Unknown components: {', '.join(repr(name) for name in sorted(unknown))}")
    if not selected:
        raise SetupError("Select at least one component")
    if selected & {"machine", "tablet", "rgb"} and machine != "drawing-desktop":
        raise SetupError("Hardware components require --machine drawing-desktop; never autodetected for installation")
    if machine and not selected & {"machine", "tablet", "rgb"}:
        raise SetupError("--machine requires an explicitly selected hardware component")
    if wallpaper and not selected & {"desktop", "greeter"}:
        raise SetupError("--wallpaper requires desktop or greeter")
    bundled_wallpaper = wallpaper is None and bool(selected & {"desktop", "greeter"})
    if bundled_wallpaper:
        wallpaper = BUNDLED_WALLPAPER
    if wallpaper:
        wallpaper = wallpaper.expanduser().resolve(strict=True)
        if not wallpaper.is_file() or wallpaper.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
            raise SetupError("Wallpaper must be a readable JPEG, PNG or WebP file you supply")
        if not os.access(wallpaper, os.R_OK):
            raise SetupError("Wallpaper is not readable")
    plan = Plan()
    manifest = {
        line.strip() for line in (ROOT / "packages.txt").read_text().splitlines()
        if line.strip() and not line.startswith("#")
    }
    if manifest != set().union(*(value[1] for value in GROUPS.values())):
        raise SetupError("Component package selections and packages.txt disagree")
    packages = set().union(*(GROUPS[name][1] for name in selected))
    plan.packages = sorted(packages - set(installed))
    if "desktop" in selected:
        desktop_wallpaper = wallpaper
        if bundled_wallpaper:
            desktop_wallpaper = context.data / "hyprnew/wallpapers/wallpaper.jpg"
            plan.copy("assets/wallpaper.jpg", desktop_wallpaper)
        desktop(plan, context, desktop_wallpaper, online)
    if "apps" in selected:
        languages = context.config / "klanguageoverridesrc"
        plan.put(languages, ini_patch(languages.read_text() if languages.exists() else "",
                                      {"Language": {"krita": "en_US"}}))
        plan.notes.append("Krita uses English on its next start; other applications keep their language settings.")
    hypr_hooks(plan, context, selected)
    if "tablet" in selected:
        remapper = context.config / "input-remapper-2"
        current = json.loads((remapper / "config.json").read_text()) if (remapper / "config.json").exists() else {}
        merge(current, json.loads((ROOT / "tablet/input-remapper-config.json").read_text()))
        plan.put(remapper / "config.json", json.dumps(current, indent=2) + "\n")
        plan.copy("tablet/Drawing pad.json",
                  remapper / "presets/HUION Huion Monitor Pen/Drawing pad.json")
        shortcuts = context.config / "kritashortcutsrc"
        before_shortcuts = shortcuts.read_text() if shortcuts.exists() else ""
        parsed_shortcuts = configparser.ConfigParser(interpolation=None)
        parsed_shortcuts.optionxform = str
        parsed_shortcuts.read_string(before_shortcuts)
        if parsed_shortcuts.has_section("Shortcuts"):
            for action, keys in parsed_shortcuts["Shortcuts"].items():
                if action != "view_toggle_reference_images" and any(
                    key.strip().casefold() == "f12" for key in re.split(r"[;,]", keys)
                ):
                    raise SetupError(f"Krita shortcut F12 is already assigned to {action}; review shortcuts before installing")
        existing_toggle = parsed_shortcuts.get("Shortcuts", "view_toggle_reference_images", fallback="")
        updated_shortcuts = before_shortcuts if existing_toggle == "F12" else ini_patch(
            before_shortcuts, {"Shortcuts": {"view_toggle_reference_images": "F12"}}
        )
        plan.put(shortcuts, updated_shortcuts)
        plan.copy("tablet/input-remapper-autoload.desktop",
                  context.config / "autostart/input-remapper-autoload.desktop")
        plan.copy("tablet/repair_huion_pad.py", system / "usr/local/libexec/hyprnew-repair-huion-pad",
                  privileged=True, mode=0o755)
        plan.copy("tablet/71-hyprnew-huion-pad.rules",
                  system / "etc/udev/rules.d/71-hyprnew-huion-pad.rules", privileged=True)
        plan.commands.append(privileged_command("udevadm", "control", "--reload-rules"))
        plan.commands.append(privileged_command("systemctl", "enable", "input-remapper.service"))
        plan.notes.append("Tablet: service enabled for NEXT BOOT, not started now. Reboot when convenient and reconnect USB.")
        plan.notes.append("The lower pen button sends F12 globally; Krita uses F12 to toggle reference images.")
        plan.notes.append("Magma Delete layer requires its account shortcut Shift+Delete; browser account data is not installed.")
    if "rgb" in selected:
        for source in ("OpenRGB.json", "Configuration.json", "profiles/BI.json"):
            plan.copy(f"openrgb/{source}", context.config / f"OpenRGB/{source}")
        plan.copy("openrgb/hyprnew_openrgb.py", system / "usr/local/bin/hyprnew-openrgb",
                  privileged=True, mode=0o755)
        plan.copy("openrgb/hyprnew-openrgb.service",
                  context.config / "systemd/user/hyprnew-openrgb.service")
        plan.copy("openrgb/org.openrgb.OpenRGB.desktop",
                  context.data / "applications/org.openrgb.OpenRGB.desktop")
        plan.command("systemctl", "--user", "daemon-reload")
        plan.notes.append("RGB is applied only at next Hyprland login; no hardware probing or color writes during installation.")
    if "greeter" in selected:
        destination = system / "usr/local/share/backgrounds/hyprnew" / ("wallpaper" + wallpaper.suffix.lower())
        plan.put(destination, wallpaper.read_bytes(), privileged=True, mode=0o644)
        greeter = system / "var/lib/noctalia-greeter/greeter.toml"
        patch = read_toml(ROOT / "greeter/greeter-draft.toml")
        patch["appearance"]["wallpaper"]["path"] = str(destination)
        plan.files.append(RootTomlChange(greeter, dump_toml(patch).encode()))
        plan.notes.append("Greeter: root-only config inspected AFTER approval, BEFORE changes. Only the displayed appearance/clock patch is merged.")
        plan.notes.append("Greeter authentication/session settings are preserved. No display-manager restart.")
    plan.notes.append("No full system upgrade, application removal, logout, reboot or Hyprland reload is performed.")
    return plan


def show(plan, *, diff=False):
    print("\n  HYPRNEW / CHANGE PREVIEW\n")
    print("Missing packages:", ", ".join(plan.packages) or "none")
    for change in plan.files:
        action = "WRITE" if change.changed else "KEEP "
        if isinstance(change, RootTomlChange):
            action = "MERGE"
        print(f"  {action} {'[root] ' if change.privileged else ''}{change.path}")
        if diff and change.changed:
            before = (change.before or b"").decode(errors="replace").splitlines(True)
            after = change.data.decode(errors="replace").splitlines(True)
            if b"\0" in change.data or len(change.data) > 20000:
                print(f"    {len(change.data)} bytes (large/binary content omitted)")
            else:
                print("".join(difflib.unified_diff(before, after, fromfile="before", tofile="after")), end="")
    for path, before, value in plan.settings:
        print(f"  DCONF {path}: {before or '(unset)'} -> {value}")
    for path in plan.snapshots:
        print(f"  BACKUP before IPC: {path}")
    for args in plan.commands:
        print("  RUN  ", shlex.join(args))
    for note in plan.notes:
        print("  NOTE ", note)


def install_file(change):
    if change.privileged:
        with tempfile.NamedTemporaryFile() as staging:
            staging.write(change.data)
            staging.flush()
            run(privileged_command("install", "-D", "-o", "root", "-g", "root",
                                   "-m", f"{change.mode:o}", staging.name, change.path))
    else:
        change.path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=change.path.parent, delete=False) as staging:
            temporary = Path(staging.name)
            try:
                staging.write(change.data)
                staging.flush()
                os.fchmod(staging.fileno(), change.mode)
                os.fsync(staging.fileno())
                staging.close()
                os.replace(temporary, change.path)
            finally:
                if temporary.exists():
                    temporary.unlink()
    if change.current() != (change.data, change.mode):
        raise SetupError(f"Installed file verification failed: {change.path}")


def apply(plan, context):
    directory = context.state / "hyprnew"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (directory / "installer.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise SetupError("Another installer is already applying changes") from error
        for change in plan.files:
            if isinstance(change, RootTomlChange):
                change.materialize()
            change.check_unchanged()
        for path, before, _ in plan.settings:
            if run(["dconf", "read", path], capture=True).stdout.strip() != before:
                raise SetupError(f"Setting changed since preview: {path}")
        backups = directory / "backups"
        backups.mkdir(parents=True, exist_ok=True, mode=0o700)
        backup = Path(tempfile.mkdtemp(prefix=datetime.now().strftime("%Y%m%d-%H%M%S-"), dir=backups))
        journal = {"version": 2, "files": [], "dconf": plan.settings,
                   "dconf_progress": ["not_started"] * len(plan.settings), "commands": plan.commands,
                   "packages": plan.packages, "status": "in_progress"}

        def save_journal():
            save_json(backup / "journal.json", journal)

        def snapshot(path, before, mode, *, privileged=False, manual=False):
            index = len(journal["files"])
            name = f"{index:03d}.before" if before is not None else None
            current = file_state(path, privileged=privileged)
            expected_hash = hashlib.sha256(before).hexdigest() if before is not None else None
            if (current and (current["sha256"] != expected_hash or current["mode"] != mode)) or (
                current is None and before is not None
            ) or (current is not None and before is None):
                raise SetupError(f"File changed before backup: {path}")
            if name:
                saved = backup / name
                saved.write_bytes(before)
                saved.chmod(0o600)
            record = {"path": str(path), "backup": name, "mode": mode,
                      "privileged": privileged, "before_state": current,
                      "after_state": None, "progress": "manual" if manual else "pending"}
            journal["files"].append(record)
            save_journal()
            return record

        print(f"\nBackups and operation journal: {backup}", flush=True)
        save_journal()
        try:
            for path in plan.snapshots:
                regular_path(path)
                snapshot(path, path.read_bytes() if path.exists() else None,
                         path.stat().st_mode & 0o777 if path.exists() else None, manual=True)
            repo = [package for package in plan.packages if package not in AUR]
            aur = [package for package in plan.packages if package in AUR]
            if repo:
                run(privileged_command("pacman", "-S", "--needed", *repo))
            if aur:
                flags = ["--sudoflags=-A"] if os.environ.get("SUDO_ASKPASS") else []
                run(["paru", "-S", "--needed", *flags, *aur])
            for change in plan.files:
                change.check_unchanged()
                if change.changed:
                    record = snapshot(change.path, change.before, change.before_mode,
                                      privileged=change.privileged)
                    install_file(change)
                    record["after_state"] = file_state(change.path, privileged=change.privileged)
                    record["progress"] = "applied"
                    save_journal()
            for index, (path, before, value) in enumerate(plan.settings):
                if run(["dconf", "read", path], capture=True).stdout.strip() != before:
                    raise SetupError(f"Setting changed during installation: {path}")
                journal["dconf_progress"][index] = "pending"
                save_journal()
                run(["dconf", "write", path, value])
                actual = run(["dconf", "read", path], capture=True).stdout.strip()
                if actual != value:
                    raise SetupError(f"Setting verification failed: {path}")
                journal["dconf_progress"][index] = "applied"
                save_journal()
            for args in plan.commands:
                run(args)
            missing = set(plan.packages) - set(run(["pacman", "-Qq"], capture=True).stdout.splitlines())
            if missing:
                raise SetupError(f"Package verification failed: {', '.join(sorted(missing))}")
            journal["status"] = "complete"
            save_journal()
        except (OSError, ValueError, SetupError, subprocess.SubprocessError, KeyboardInterrupt) as error:
            journal["status"] = "failed"
            journal["error"] = str(error) or "Interrupted by user"
            save_journal()
            raise SetupError(f"Stopped after an error; changes may be partially applied. Backups: {backup}\n"
                             f"Preview recovery: ./install --plan --rollback {backup.name}\n{error}") from error
    print("\nInstallation verified. Log out/in when convenient; selected tablet setup requires the next boot.")


def backup_directory(context, name):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", name):
        raise SetupError("Select a backup by its listed directory name")
    directory = context.state / "hyprnew/backups" / name
    regular_path(directory / "journal.json")
    info = directory.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise SetupError(f"Backup directory must be private and owned by the desktop user: {directory}")
    return directory


def read_journal(backup):
    path = backup / "journal.json"
    state = file_state(path)
    if state is None or state["mode"] != 0o600:
        raise SetupError(f"Backup journal must be a private regular file: {path}")
    journal = json.loads(path.read_text())
    if not isinstance(journal, dict):
        raise SetupError(f"Invalid backup journal: {path}")
    return journal


def list_backups(context):
    directory = context.state / "hyprnew/backups"
    if not directory.exists():
        print("No installer backups found.")
        return
    for path in sorted(directory.iterdir(), reverse=True):
        backup = backup_directory(context, path.name)
        journal = read_journal(backup)
        support = "automatic rollback" if journal.get("version") == 2 else "manual recovery only"
        print(f"{path.name}  {journal.get('status', 'unknown')}  {support}")


def rollback_path(context, value, privileged):
    if not isinstance(value, str):
        raise SetupError("Invalid destination in backup journal")
    path = Path(value)
    if not path.is_absolute() or str(path) != os.path.normpath(value):
        raise SetupError(f"Invalid destination in backup journal: {value}")
    if privileged:
        exact = {
            "/usr/local/bin/hyprnew-openrgb",
            "/usr/local/libexec/hyprnew-repair-huion-pad",
            "/etc/udev/rules.d/71-hyprnew-huion-pad.rules",
            "/var/lib/noctalia-greeter/greeter.toml",
        }
        wallpaper = r"/usr/local/share/backgrounds/hyprnew/wallpaper\.(jpg|jpeg|png|webp)"
        if value not in exact and not re.fullmatch(wallpaper, value):
            raise SetupError(f"Unrecognized privileged rollback destination: {value}")
    elif not any(path.is_relative_to(base) for base in (context.config, context.data, context.state)) \
            or path.is_relative_to(context.state / "hyprnew"):
        raise SetupError(f"Unrecognized user rollback destination: {value}")
    return path


def valid_file_state(value):
    return (isinstance(value, dict) and set(value) == {"sha256", "mode", "uid", "gid"}
            and isinstance(value["sha256"], str)
            and re.fullmatch(r"[0-9a-f]{64}", value["sha256"]) is not None
            and all(type(value[key]) is int and value[key] >= 0 for key in ("mode", "uid", "gid"))
            and value["mode"] <= 0o777)


def restore_file(path, data, state, *, privileged):
    if data is None:
        if privileged:
            run(privileged_command("rm", "--", path))
        else:
            path.unlink()
    else:
        with tempfile.NamedTemporaryFile(dir=None if privileged else path.parent, delete=False) as staging:
            temporary = Path(staging.name)
            try:
                staging.write(data)
                staging.flush()
                os.fchmod(staging.fileno(), state["mode"])
                if not privileged:
                    if state["uid"] != os.getuid():
                        raise SetupError(f"Cannot restore a file owned by another user: {path}")
                    if os.fstat(staging.fileno()).st_gid != state["gid"]:
                        os.fchown(staging.fileno(), -1, state["gid"])
                os.fsync(staging.fileno())
                staging.close()
                if privileged:
                    run(privileged_command("install", "-D", "-o", str(state["uid"]), "-g",
                                           str(state["gid"]), "-m", f"{state['mode']:o}", temporary, path))
                else:
                    os.replace(temporary, path)
            finally:
                if temporary.exists():
                    temporary.unlink()
    if file_state(path, privileged=privileged) != state:
        raise SetupError(f"Rollback verification failed: {path}")


def rollback(context, name, *, preview=False):
    backup = backup_directory(context, name)
    lock_path = context.state / "hyprnew/installer.lock"
    regular_path(lock_path)
    with lock_path.open("r+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise SetupError("Another installer or rollback is running") from error
        journal_path = backup / "journal.json"
        journal = read_journal(backup)
        if journal.get("version") != 2:
            raise SetupError(f"This older backup lacks safe rollback metadata; recover manually: {backup}")
        rollback_state = journal.get("rollback", {})
        if not isinstance(rollback_state, dict):
            raise SetupError("Invalid rollback status in backup journal")
        rollback_status = rollback_state.get("status")
        if rollback_status is not None and not isinstance(rollback_status, str):
            raise SetupError("Invalid rollback status in backup journal")
        if rollback_status in {"complete", "partial"}:
            raise SetupError(f"This backup has already been processed; inspect the journal: {backup}")
        records = journal.get("files")
        settings = journal.get("dconf")
        progress = journal.get("dconf_progress")
        if not isinstance(records, list) or not isinstance(settings, list) or not isinstance(progress, list) \
                or len(settings) != len(progress):
            raise SetupError("Invalid rollback journal")
        actions, manual = [], []
        seen = set()
        for index in reversed(range(len(records))):
            record = records[index]
            if not isinstance(record, dict) or type(record.get("privileged")) is not bool:
                raise SetupError("Invalid file record in rollback journal")
            path = rollback_path(context, record.get("path"), record["privileged"])
            if path in seen:
                raise SetupError(f"Duplicate rollback destination: {path}")
            seen.add(path)
            before, after = record.get("before_state"), record.get("after_state")
            saved = record.get("backup")
            if before is None:
                if saved is not None:
                    raise SetupError(f"Invalid backup record: {path}")
                data = None
            else:
                if not valid_file_state(before) or saved != f"{index:03d}.before":
                    raise SetupError(f"Invalid backup record: {path}")
                saved_path = backup / saved
                saved_state = file_state(saved_path)
                if saved_state is None or saved_state["mode"] != 0o600:
                    raise SetupError(f"Missing or modified backup: {saved_path}")
                data = saved_path.read_bytes()
                if hashlib.sha256(data).hexdigest() != before["sha256"]:
                    raise SetupError(f"Missing or modified backup: {saved_path}")
            status = record.get("progress")
            if not isinstance(status, str):
                raise SetupError(f"Invalid rollback status for {path}")
            if status in {"manual", "pending"}:
                manual.append(str(path))
                continue
            if status != "applied" or not valid_file_state(after):
                raise SetupError(f"Invalid rollback status for {path}")
            current = file_state(path, privileged=record["privileged"])
            if current == before:
                continue
            if current != after:
                raise SetupError(f"File changed since installation; refusing rollback: {path}")
            actions.append(("file", path, before, after, data, record["privileged"]))
        seen_settings = set()
        for index in reversed(range(len(settings))):
            entry = settings[index]
            if not isinstance(entry, list) or len(entry) != 3 or not all(isinstance(item, str) for item in entry):
                raise SetupError("Invalid dconf record in rollback journal")
            path, before, after = entry
            if not path.startswith(("/org/nemo/", "/org/cinnamon/desktop/applications/terminal/")):
                raise SetupError(f"Unrecognized dconf rollback key: {path}")
            if path in seen_settings:
                raise SetupError(f"Duplicate rollback setting: {path}")
            seen_settings.add(path)
            status = progress[index]
            if not isinstance(status, str):
                raise SetupError(f"Invalid dconf rollback status: {path}")
            if status == "not_started":
                continue
            if status == "pending":
                manual.append(path)
                continue
            if status != "applied":
                raise SetupError(f"Invalid dconf rollback status: {path}")
            current = run(["dconf", "read", path], capture=True).stdout.strip()
            if current == before:
                continue
            if current != after:
                raise SetupError(f"Setting changed since installation; refusing rollback: {path}")
            actions.append(("dconf", path, before, after, None, False))
        print(f"\n  HYPRNEW / ROLLBACK PREVIEW: {name}\n")
        for kind, path, before, _, _, _ in actions:
            operation = "RESET" if kind == "dconf" and not before else "REMOVE" if kind == "file" and before is None else "RESTORE"
            print(f"  {operation} {path}")
        for path in manual:
            print(f"  MANUAL REVIEW REQUIRED: {path}")
        print("  Packages, generated files, service state and runtime effects are not rolled back.")
        if preview:
            print("\nRead-only rollback preview complete. Nothing changed.")
            return
        if input("\nType ROLLBACK to restore exactly the reviewed items (anything else cancels): ").strip() != "ROLLBACK":
            print("Cancelled. Nothing changed.")
            return
        journal["rollback"] = {"status": "in_progress"}
        save_json(journal_path, journal)
        try:
            for kind, path, before, after, data, privileged in actions:
                if kind == "file":
                    if file_state(path, privileged=privileged) != after:
                        raise SetupError(f"File changed after rollback preview: {path}")
                    restore_file(path, data, before, privileged=privileged)
                else:
                    if run(["dconf", "read", path], capture=True).stdout.strip() != after:
                        raise SetupError(f"Setting changed after rollback preview: {path}")
                    run(["dconf", "write", path, before] if before else ["dconf", "reset", path])
                    if run(["dconf", "read", path], capture=True).stdout.strip() != before:
                        raise SetupError(f"Rollback verification failed: {path}")
            journal["rollback"]["status"] = "partial" if manual else "complete"
            save_json(journal_path, journal)
        except (OSError, ValueError, SetupError, subprocess.SubprocessError, KeyboardInterrupt) as error:
            journal["rollback"] = {"status": "failed", "error": str(error) or "Interrupted by user"}
            save_json(journal_path, journal)
            raise SetupError(f"Rollback stopped; some items may already be restored. Rerun its preview: {error}") from error
        print("\nRollback finished." if not manual else "\nRollback partially finished; listed items need manual review.")
        print("Packages, generated files, service state and runtime effects still require separate review.")


def choose_components(screen, read_only=False):
    selected = {"desktop", "apps"}
    names = list(GROUPS)
    position = 0
    screen.keypad(True)
    curses.curs_set(0)
    if curses.has_colors():
        curses.start_color()
        curses.use_default_colors()
        curses.init_pair(1, curses.COLOR_MAGENTA, -1)
        curses.init_pair(2, curses.COLOR_CYAN, -1)
    while True:
        screen.erase()
        height, width = screen.getmaxyx()

        def line(row, text, attribute=0):
            if row < height - 1 and width > 4:
                screen.addnstr(row, 2, text, width - 4, attribute)

        title = "HYPRNEW / READ-ONLY PREVIEW" if read_only else "HYPRNEW / CachyOS Hyprland setup"
        line(1, title, curses.A_BOLD | curses.color_pair(1))
        line(3, "Choose components. Hardware and greeter are OFF by default.")
        if height < 17 or width < 50:
            line(5, "Resize to at least 50 columns x 17 rows, or Q to cancel.")
        else:
            for index, name in enumerate(names):
                mark = "[x]" if name in selected else "[ ]"
                attribute = curses.A_REVERSE if index == position else curses.color_pair(2)
                line(5 + index, f"{mark} {name:8} {GROUPS[name][0]}", attribute)
            line(13, "Up/Down: move   Space: select   Enter: preview   Q/Esc: cancel")
            message = "Preview only: changes cannot be applied." if read_only else "Nothing changes without the final APPLY confirmation."
            line(15, message)
        screen.refresh()
        key = screen.getch()
        if key in (ord("q"), ord("Q"), 27):
            raise KeyboardInterrupt
        if height < 17 or width < 50:
            continue
        if key in (curses.KEY_UP, ord("k")):
            position = (position - 1) % len(names)
        elif key in (curses.KEY_DOWN, ord("j")):
            position = (position + 1) % len(names)
        elif key == ord(" "):
            name = names[position]
            if name in selected:
                selected.remove(name)
            else:
                selected.add(name)
        elif key in (10, 13, curses.KEY_ENTER):
            return selected


def wizard(*, read_only=False):
    selected = curses.wrapper(choose_components, read_only)
    machine = None
    if selected & {"machine", "tablet", "rgb"}:
        print("\nHardware profile: four 1080p displays, Huion Kamvas Pro 22, ASRock X870 Pro RS")
        print("RGB additionally requires the tested 2x32 GiB Corsair CMH64GX5M2B5200C40 kit.")
        if input("Type drawing-desktop to select that exact profile: ").strip() != "drawing-desktop":
            raise SetupError("Hardware profile not confirmed")
        machine = "drawing-desktop"
    wallpaper = None
    if selected & {"desktop", "greeter"}:
        path = input("Wallpaper path (blank uses the bundled forest wallpaper): ").strip()
        wallpaper = Path(path) if path else None
    return selected, machine, wallpaper


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", action="store_true", help="Read-only preview; never apply")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--wizard", action="store_true", help="Show component picker, including with --plan")
    selection.add_argument("--components", help="Comma-separated: " + ",".join(GROUPS))
    parser.add_argument("--machine", choices=["drawing-desktop"])
    parser.add_argument("--wallpaper", type=Path, help="Use a local image instead of the bundled forest wallpaper")
    parser.add_argument("--diff", action="store_true", help="Include text diffs in preview")
    recovery = parser.add_mutually_exclusive_group()
    recovery.add_argument("--list-backups", action="store_true", help="List recorded installer runs")
    recovery.add_argument("--rollback", metavar="BACKUP", help="Review or roll back a recorded installer run")
    args = parser.parse_args()
    if os.geteuid() == 0:
        raise SetupError("Run as your desktop user, not root; individual operations request sudo")
    context = Context.current()
    if args.list_backups or args.rollback:
        if args.wizard or args.components is not None or args.machine or args.wallpaper or args.diff:
            raise SetupError("Backup recovery cannot be combined with component or wallpaper options")
        if args.list_backups:
            list_backups(context)
            return
        if not args.plan and not sys.stdin.isatty():
            raise SetupError("Rollback requires an interactive terminal; use --plan for a read-only preview")
        rollback(context, args.rollback, preview=args.plan)
        return
    base_check(context.config)
    if args.wizard and not sys.stdin.isatty():
        raise SetupError("The wizard requires an interactive terminal; omit --wizard for a text-only plan")
    if not args.plan and not sys.stdin.isatty():
        raise SetupError("Applying requires an interactive terminal; use --plan for read-only automation")
    if args.components is not None:
        selected = {name.strip() for name in args.components.split(",")}
        machine, wallpaper = args.machine, args.wallpaper
    elif args.plan and not args.wizard:
        selected, machine, wallpaper = {"desktop", "apps"}, args.machine, args.wallpaper
    else:
        selected, machine, wallpaper = wizard(read_only=args.plan)
    hardware_check(selected)
    for executable in ("pacman", "sudo", "Hyprland", "noctalia", "pgrep"):
        if not shutil.which(executable):
            raise SetupError(f"Required CachyOS baseline tool missing: {executable}")
    if "desktop" in selected and not shutil.which("dconf"):
        raise SetupError("Required desktop baseline tool missing: dconf")
    # The Lua and plugin APIs are version-sensitive: don't silently upgrade or guess.
    version = run(["Hyprland", "--version"], capture=True).stdout
    if not re.search(r"\bv?0\.57\.", version):
        raise SetupError("First release supports the reviewed Hyprland 0.57 Lua API only")
    version = run(["noctalia", "--version"], capture=True).stdout
    if not re.search(r"\bv?5\.8\.", version):
        raise SetupError("First release supports the reviewed Noctalia 5.8 API only")
    installed = run(["pacman", "-Qq"], capture=True).stdout.splitlines()
    online = subprocess.run(["pgrep", "-u", str(os.getuid()), "-x", "noctalia"],
                            stdout=subprocess.DEVNULL, check=False)
    if online.returncode not in (0, 1):
        raise SetupError("Cannot determine whether Noctalia is running")
    if "desktop" in selected and online.returncode == 0:
        run(["noctalia", "msg", "status"], capture=True)
    plan = build_plan(context, selected, machine=machine, wallpaper=wallpaper,
                      installed=installed, online=online.returncode == 0)
    if set(plan.packages) & AUR and not shutil.which("paru"):
        raise SetupError("Selected AUR packages require paru (normally included with CachyOS)")
    show(plan, diff=args.diff)
    if args.plan:
        print("\nRead-only preview complete. Nothing changed.")
        return
    if input("\nType APPLY to perform exactly this plan (anything else cancels): ").strip() != "APPLY":
        print("Cancelled. Nothing changed.")
        return
    apply(plan, context)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, SetupError, configparser.Error, curses.error, subprocess.SubprocessError) as error:
        print(f"\nhyprnew: {error}", file=sys.stderr)
        sys.exit(1)
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled.", file=sys.stderr)
        sys.exit(130)
