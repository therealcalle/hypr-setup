import configparser
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

import installer


class InstallerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.context = installer.Context(self.root / "config", self.root / "data", self.root / "state")
        self.write("hypr/hyprland.lua",
                   'require("config.variables")\nrequire("config.binds")\n')
        self.write("hypr/config/binds.lua",
                   'hl.bind(mainMod .. " + A", hl.dsp.exec_cmd("noctalia msg notifications"))\n')
        self.write("alacritty/alacritty.toml",
                   '[font]\nsize=13\n[window]\ntitle="Keep me"\n[colors.primary]\nbackground="#000000"\n')
        self.write("mimeapps.list", "[Default Applications]\ntext/html=browser.desktop;\n")
        self.write("noctalia/config.toml",
                   '[plugins]\nenabled=["other/plugin"]\n'
                   '[[plugins.source]]\nname="other"\nkind="path"\nlocation="/other"\nenabled=true\n')

    def write(self, name, text):
        path = self.context.config / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def mocked_read(self, args, *, capture=False):
        self.assertEqual(args[:2], ["dconf", "read"])
        value = "['some-other.nemo_action']\n" if args[-1].endswith("disabled-actions") else ""
        return subprocess.CompletedProcess(args, 0, stdout=value)

    def desktop_plan(self):
        with patch.object(installer, "run", side_effect=self.mocked_read):
            return installer.build_plan(self.context, {"desktop"}, online=False)

    def test_desktop_removes_only_known_gaming_workspace_routes(self):
        self.write("hypr/hyprland.lua",
                   'require("config.variables")\nrequire("config.binds")\nrequire("config.windowrules")\n')
        rules = self.write("hypr/config/windowrules.lua", '''\
local gamingApps = "^(steam_app.*|gamescope)$"
local gamingWorkspace = "name:gaming"
hl.window_rule({ match = { content = "game" }, workspace = gamingWorkspace })
hl.window_rule({ match = { xdg_tag = "^(.*game.*)$" }, workspace = gamingWorkspace, fullscreen_state = 2, content = "game", sync_fullscreen = true })
hl.window_rule({ match = { class = gamingApps }, workspace = gamingWorkspace })
hl.window_rule({ match = { class = "steam" }, float = true, center = true, workspace = gamingWorkspace })
hl.window_rule({
    match = { class = gamingApps },
    float = true,
    workspace        = gamingWorkspace,
})
''')
        plan = self.desktop_plan()
        change = next(change for change in plan.files if change.path == rules)
        result = change.data.decode()
        self.assertNotIn("gamingWorkspace", result)
        self.assertNotIn('content = "game" }, workspace', result)
        self.assertIn('fullscreen_state = 2, content = "game", sync_fullscreen = true', result)
        self.assertIn('float = true, center = true', result)
        self.assertEqual(installer.remove_gaming_workspace_routing(result), result)
        with self.assertRaisesRegex(installer.SetupError, "Unrecognized gaming workspace"):
            installer.remove_gaming_workspace_routing('local target = "name:gaming"')

    @unittest.skipUnless(shutil.which("lua"), "requires Lua to inspect Hyprland rules")
    def test_prism_main_window_tiles_without_tiling_dialogs(self):
        plan = self.desktop_plan()
        rule_file = self.context.config / "hypr/hyprnew/windowrules.lua"
        change = next(change for change in plan.files if change.path == rule_file)
        rule_file.parent.mkdir(parents=True, exist_ok=True)
        rule_file.write_bytes(change.data)
        script = """
hl = { window_rule = function(rule)
    if rule.tile then print(rule.match.class .. "\\t" .. rule.match.initial_title) end
end }
"""
        output = subprocess.run(["lua", "-e", script, "--", str(rule_file)],
                                check=True, capture_output=True, text=True).stdout.splitlines()
        rules = [line.split("\t") for line in output]
        def tiles(window_class, title):
            return any(re.fullmatch(class_pattern, window_class) and re.fullmatch(title_pattern, title)
                       for class_pattern, title_pattern in rules)
        self.assertTrue(tiles("org.prismlauncher.PrismLauncher", "Prism Launcher 12.0.0"))
        self.assertFalse(tiles("org.prismlauncher.PrismLauncher", "Add Instance"))
        self.assertFalse(tiles("another.Launcher", "Prism Launcher 12.0.0"))

    def test_apps_plan_includes_missing_krita_features_only(self):
        extras = {"krita-plugin-gmic", "kseexpr", "libheif", "libmypaint", "python-pyqt6"}
        installed = installer.GROUPS["apps"][1] - extras | {"libheif"}
        plan = installer.build_plan(self.context, {"apps"}, installed=installed)
        self.assertEqual(set(plan.packages), extras - {"libheif"})

    def test_apps_krita_language_preserves_other_overrides_and_is_repeatable(self):
        language_file = self.write("klanguageoverridesrc", "[Language]\nkrita=de\nother-app=fr\n")
        plan = installer.build_plan(self.context, {"apps"})
        self.assertEqual(len(plan.files), 1)
        change = plan.files[0]
        self.assertEqual(change.path, language_file)
        parsed = configparser.ConfigParser(interpolation=None)
        parsed.read_string(change.data.decode())
        self.assertEqual(dict(parsed["Language"]), {"krita": "en_US", "other-app": "fr"})
        installer.install_file(change)
        repeat = installer.build_plan(self.context, {"apps"})
        self.assertFalse(repeat.files[0].changed)

    def test_bundled_wallpaper_is_copied_for_desktop_and_greeter(self):
        system = self.root / "system"
        with patch.object(installer, "run", side_effect=self.mocked_read):
            plan = installer.build_plan(self.context, {"desktop", "greeter"}, system=system)
        desktop_image = self.context.data / "hyprnew/wallpapers/wallpaper.jpg"
        greeter_image = system / "usr/local/share/backgrounds/hyprnew/wallpaper.jpg"
        changes = {change.path: change for change in plan.files}
        self.assertEqual(changes[desktop_image].data, installer.BUNDLED_WALLPAPER.read_bytes())
        self.assertEqual(changes[greeter_image].data, installer.BUNDLED_WALLPAPER.read_bytes())
        state = tomllib.loads(changes[self.context.state / "noctalia/settings.toml"].data.decode())
        self.assertEqual(state["wallpaper"]["default"]["path"], str(desktop_image))
        patch_data = tomllib.loads(changes[system / "var/lib/noctalia-greeter/greeter.toml"].data.decode())
        self.assertEqual(patch_data["appearance"]["wallpaper"]["path"], str(greeter_image))
        self.assertFalse(desktop_image.exists())

    def test_explicit_wallpaper_overrides_bundled_default(self):
        wallpaper = self.root / "custom.png"
        wallpaper.write_bytes(b"\x89PNG\r\n\x1a\n")
        with patch.object(installer, "run", side_effect=self.mocked_read):
            plan = installer.build_plan(self.context, {"desktop"}, wallpaper=wallpaper, online=True)
        self.assertIn(["noctalia", "msg", "wallpaper-set", str(wallpaper)], plan.commands)
        self.assertNotIn(self.context.data / "hyprnew/wallpapers/wallpaper.jpg",
                         [change.path for change in plan.files])

    def test_preview_has_no_writes_and_preserves_unrelated_preferences(self):
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        plan = self.desktop_plan()
        after = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(before, after)
        files = {str(c.path.relative_to(self.context.config)): c for c in plan.files
                 if c.path.is_relative_to(self.context.config)}
        terminal = tomllib.loads(files["alacritty/alacritty.toml"].data.decode())
        self.assertEqual(terminal["font"]["size"], 13)
        self.assertEqual(terminal["window"]["title"], "Keep me")
        self.assertNotIn("colors", terminal)
        mime = configparser.ConfigParser()
        mime.read_string(files["mimeapps.list"].data.decode())
        self.assertEqual(mime["Default Applications"]["text/html"], "browser.desktop;")
        noctalia = tomllib.loads(files["noctalia/zzzz-hyprnew.toml"].data.decode())
        self.assertEqual(noctalia["plugins"]["enabled"], ["other/plugin", "hyprnew/sorted_workspaces"])
        self.assertEqual(noctalia["plugins"]["source"][0]["location"], "/other")
        disabled = next(value for path, _, value in plan.settings if path.endswith("disabled-actions"))
        self.assertIn("some-other.nemo_action", disabled)
        self.assertIn("mount-archive.nemo_action", disabled)

    def test_second_plan_has_no_file_changes_or_duplicate_hooks(self):
        first = self.desktop_plan()
        for change in first.files:
            installer.install_file(change)
        second = self.desktop_plan()
        self.assertTrue(all(not change.changed for change in second.files))
        entry = (self.context.config / "hypr/hyprland.lua").read_text()
        self.assertEqual(entry.count('require("hyprnew.apps")'), 1)
        self.assertLess(entry.index('require("hyprnew.apps")'), entry.index('require("config.binds")'))
        self.assertEqual((self.context.config / "hypr/config/binds.lua").read_text().count('hl.bind('), 1)

    @unittest.skipUnless(
        Path("/usr/share/glib-2.0/schemas/org.cinnamon.desktop.default-applications.gschema.xml").is_file(),
        "requires the installed Cinnamon terminal schema",
    )
    def test_terminal_settings_use_the_real_schema_storage_path(self):
        schema = ET.parse("/usr/share/glib-2.0/schemas/org.cinnamon.desktop.default-applications.gschema.xml")
        terminal = schema.find(".//schema[@id='org.cinnamon.desktop.default-applications.terminal']")
        self.assertIsNotNone(terminal)
        expected = {terminal.attrib["path"] + key.attrib["name"] for key in terminal.findall("key")}
        settings = self.desktop_plan().settings
        actual = {path for path, _, _ in settings if path.startswith("/org/cinnamon/")}
        self.assertEqual(actual, expected)

    def test_online_preview_reports_ipc_backup_without_creating_it(self):
        with patch.object(installer, "run", side_effect=self.mocked_read):
            plan = installer.build_plan(self.context, {"desktop"}, online=True)
        with redirect_stdout(io.StringIO()) as output:
            installer.show(plan)
        self.assertIn("BACKUP before IPC", output.getvalue())
        self.assertFalse(self.context.state.exists())

    def test_read_only_wizard_cannot_reach_apply_or_confirmation(self):
        packages = "\n".join(installer.GROUPS["apps"][1])

        def commands(args, *, capture=False):
            output = {"Hyprland": "Hyprland 0.57.2", "noctalia": "noctalia v5.8.0",
                      "pacman": packages}[args[0]]
            return subprocess.CompletedProcess(args, 0, stdout=output)

        with (
            patch("sys.argv", ["install", "--plan", "--wizard"]),
            patch.object(installer.Context, "current", return_value=self.context),
            patch.object(installer, "base_check"),
            patch.object(installer, "run", side_effect=commands),
            patch.object(installer, "wizard", return_value=({"apps"}, None, None)) as wizard,
            patch.object(installer.shutil, "which", return_value="/usr/bin/tool"),
            patch.object(installer.subprocess, "run", return_value=subprocess.CompletedProcess([], 1)),
            patch("sys.stdin.isatty", return_value=True),
            patch("builtins.input", side_effect=AssertionError("Must not ask to apply")),
            patch.object(installer, "apply") as apply,
            redirect_stdout(io.StringIO()) as output,
        ):
            installer.main()
        wizard.assert_called_once_with(read_only=True)
        apply.assert_not_called()
        self.assertIn("Read-only preview complete. Nothing changed.", output.getvalue())

    def test_hardware_never_selected_without_explicit_profile(self):
        for component in ("machine", "tablet", "rgb"):
            with self.subTest(component=component), self.assertRaises(installer.SetupError):
                installer.build_plan(self.context, {component})
        sysfs = self.root / "sys"
        (sysfs / "class/dmi/id").mkdir(parents=True)
        (sysfs / "class/dmi/id/board_name").write_text("another board")
        with self.assertRaises(installer.SetupError):
            installer.hardware_check({"rgb"}, sysfs)

    def test_symlink_and_concurrent_edit_are_rejected(self):
        target = self.write("target", "original")
        link = self.context.config / "link"
        link.symlink_to(target)
        with self.assertRaises(installer.SetupError):
            installer.FileChange(link, b"new")
        change = installer.FileChange(target, b"new")
        target.write_text("changed after preview")
        with self.assertRaises(installer.SetupError):
            change.check_unchanged()
        self.assertEqual(target.read_text(), "changed after preview")

    def test_existing_private_permissions_are_preserved(self):
        target = self.write("private.toml", "value=1\n")
        target.chmod(0o600)
        change = installer.FileChange(target, b"value=2\n")
        installer.install_file(change)
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)

    def test_apps_apply_never_copies_desktop_or_installs_as_root_aur(self):
        plan = installer.build_plan(self.context, {"apps"})
        self.assertEqual([change.path for change in plan.files],
                         [self.context.config / "klanguageoverridesrc"])
        commands = []

        def execute(args, *, capture=False):
            commands.append(args)
            return subprocess.CompletedProcess(args, 0, stdout="\n".join(plan.packages))

        with patch.object(installer, "run", side_effect=execute):
            installer.apply(plan, self.context)
        aur = next(args for args in commands if args[0] == "paru")
        if os.environ.get("SUDO_ASKPASS"):
            self.assertIn("--sudoflags=-A", aur)
        else:
            self.assertNotIn("--sudoflags=-A", aur)
        self.assertNotIn("sudo", aur)
        self.assertFalse(any("-Syu" in args for args in commands))
        journal, = (self.context.state / "hyprnew/backups").glob("*/journal.json")
        self.assertEqual(json.loads(journal.read_text())["status"], "complete")

    def test_apply_backups_and_verifies_actual_fixture_files(self):
        target = self.write("existing.conf", "original")
        plan = installer.Plan()
        plan.put(target, "new")
        new = self.context.config / "new.conf"
        plan.put(new, "created")
        with patch.object(installer, "run", return_value=subprocess.CompletedProcess([], 0, stdout="")):
            installer.apply(plan, self.context)
        self.assertEqual(target.read_text(), "new")
        self.assertEqual(new.read_text(), "created")
        journal, = (self.context.state / "hyprnew/backups").glob("*/journal.json")
        data = json.loads(journal.read_text())
        self.assertEqual((journal.parent / data["files"][0]["backup"]).read_text(), "original")
        self.assertIsNone(data["files"][1]["backup"])
        self.assertEqual(journal.stat().st_mode & 0o777, 0o600)

    def rollback_fixture(self):
        existing = self.write("existing.conf", "original")
        existing.chmod(0o640)
        created = self.context.config / "created.conf"
        plan = installer.Plan()
        plan.put(existing, "installed")
        plan.put(created, "created")
        with patch.object(installer, "run", return_value=subprocess.CompletedProcess([], 0, stdout="")):
            installer.apply(plan, self.context)
        journal, = (self.context.state / "hyprnew/backups").glob("*/journal.json")
        return existing, created, journal

    def test_rollback_restores_mode_and_resumes_after_partial_failure(self):
        existing, created, journal = self.rollback_fixture()
        real_restore = installer.restore_file
        calls = []

        def interrupted(*args, **kwargs):
            calls.append(args[0])
            if len(calls) == 2:
                raise OSError("fixture failure")
            real_restore(*args, **kwargs)

        with patch("builtins.input", return_value="ROLLBACK"), \
                patch.object(installer, "restore_file", side_effect=interrupted):
            with self.assertRaisesRegex(installer.SetupError, "some items may already be restored"):
                installer.rollback(self.context, journal.parent.name)
        self.assertFalse(created.exists())
        self.assertEqual(existing.read_text(), "installed")
        self.assertEqual(json.loads(journal.read_text())["rollback"]["status"], "failed")
        with patch("builtins.input", return_value="ROLLBACK"):
            installer.rollback(self.context, journal.parent.name)
        self.assertEqual(existing.read_text(), "original")
        self.assertEqual(existing.stat().st_mode & 0o777, 0o640)
        self.assertEqual(existing.stat().st_uid, os.getuid())
        self.assertFalse(created.exists())
        with self.assertRaisesRegex(installer.SetupError, "already been processed"):
            installer.rollback(self.context, journal.parent.name, preview=True)

    def test_rollback_rejects_later_edits_before_restoring_any_file(self):
        existing, created, journal = self.rollback_fixture()
        existing.write_text("later edit")
        with self.assertRaisesRegex(installer.SetupError, "changed since installation"):
            installer.rollback(self.context, journal.parent.name, preview=True)
        self.assertEqual(existing.read_text(), "later edit")
        self.assertEqual(created.read_text(), "created")
        self.assertNotIn("rollback", json.loads(journal.read_text()))

    def test_rollback_rejects_tampered_backup_and_unsafe_journals(self):
        existing, created, journal = self.rollback_fixture()
        data = json.loads(journal.read_text())
        saved = journal.parent / data["files"][0]["backup"]
        saved.write_text("tampered")
        with self.assertRaisesRegex(installer.SetupError, "modified backup"):
            installer.rollback(self.context, journal.parent.name, preview=True)
        saved.write_text("original")
        for replacement in ("../../outside", str(self.root / "outside")):
            bad = json.loads(json.dumps(data))
            bad["files"][0]["path"] = replacement
            journal.write_text(json.dumps(bad))
            with self.subTest(path=replacement), self.assertRaises(installer.SetupError):
                installer.rollback(self.context, journal.parent.name, preview=True)
        data["version"] = 1
        journal.write_text(json.dumps(data))
        with self.assertRaisesRegex(installer.SetupError, "older backup"):
            installer.rollback(self.context, journal.parent.name, preview=True)
        journal.write_text("[]")
        with self.assertRaisesRegex(installer.SetupError, "Invalid backup journal"):
            installer.rollback(self.context, journal.parent.name, preview=True)
        self.assertEqual(existing.read_text(), "installed")
        self.assertEqual(created.read_text(), "created")

    def test_pending_operation_is_reported_for_manual_review(self):
        existing, created, journal = self.rollback_fixture()
        data = json.loads(journal.read_text())
        data["status"] = "failed"
        data["files"][0]["progress"] = "pending"
        installer.save_json(journal, data)
        with patch("builtins.input", return_value="ROLLBACK"), redirect_stdout(io.StringIO()) as output:
            installer.rollback(self.context, journal.parent.name)
        self.assertIn(f"MANUAL REVIEW REQUIRED: {existing}", output.getvalue())
        self.assertEqual(existing.read_text(), "installed")
        self.assertFalse(created.exists())
        self.assertEqual(json.loads(journal.read_text())["rollback"]["status"], "partial")

    def test_rollback_rejects_symlink_destination(self):
        existing, created, journal = self.rollback_fixture()
        created.unlink()
        created.symlink_to(existing)
        with self.assertRaisesRegex(installer.SetupError, "symlink"):
            installer.rollback(self.context, journal.parent.name, preview=True)
        self.assertEqual(existing.read_text(), "installed")

    def test_complete_desktop_fixture_apply_is_rerunnable(self):
        settings = {}

        def execute(args, *, capture=False):
            output = ""
            if args[:2] == ["dconf", "read"]:
                output = settings.get(args[-1], "")
            elif args[:2] == ["dconf", "write"]:
                settings[args[-2]] = args[-1]
            elif args == ["pacman", "-Qq"]:
                output = "\n".join(installer.GROUPS["desktop"][1])
            return subprocess.CompletedProcess(args, 0, stdout=output)

        with patch.object(installer, "run", side_effect=execute):
            plan = installer.build_plan(self.context, {"desktop"})
            installer.apply(plan, self.context)
            second = installer.build_plan(self.context, {"desktop"}, installed=plan.packages)
        self.assertFalse(second.packages)
        self.assertFalse(second.settings)
        self.assertTrue(all(not change.changed for change in second.files))
        for change in plan.files:
            self.assertEqual(change.path.read_bytes(), change.data)

    def test_greeter_preserves_auth_session_and_uses_supplied_artwork(self):
        system = self.root / "system"
        greeter = system / "var/lib/noctalia-greeter/greeter.toml"
        greeter.parent.mkdir(parents=True)
        greeter.write_text('[auth]\nallow_empty_password=false\n'
                           '[session]\ndefault="Preserve me"\n[other]\nvalue=7\n')
        wallpaper = self.root / "wallpaper.png"
        wallpaper.write_bytes(b"\x89PNG\r\n\x1a\n")
        plan = installer.build_plan(self.context, {"greeter"}, wallpaper=wallpaper, system=system)
        installed = next(change for change in plan.files if change.path == greeter)
        def root_read(args, *, capture=False):
            if "realpath" in args:
                output = str(greeter)
            elif "stat" in args:
                output = "81a4"
            else:
                self.assertIn("cat", args)
                output = greeter.read_text()
            return subprocess.CompletedProcess(args, 0, stdout=output)
        with patch.object(installer, "run", side_effect=root_read):
            installed.materialize()
        values = tomllib.loads(installed.data.decode())
        self.assertFalse(values["auth"]["allow_empty_password"])
        self.assertEqual(values["session"]["default"], "Preserve me")
        self.assertEqual(values["other"]["value"], 7)
        self.assertTrue(all(change.privileged for change in plan.files))
        self.assertFalse(any("restart" in command for command in plan.commands))
        self.assertEqual(greeter.read_text().count("Preserve me"), 1)

    def test_hardware_plan_never_starts_rgb_or_grabs_input(self):
        system = self.root / "system"
        plan = installer.build_plan(
            self.context, {"machine", "tablet", "rgb"},
            machine="drawing-desktop", system=system,
        )
        self.assertFalse(any("start" in args or "--now" in args or "--apply" in args
                             for args in plan.commands))
        root_paths = [change.path for change in plan.files if change.privileged]
        self.assertTrue(root_paths)
        self.assertTrue(all(path.is_relative_to(system) for path in root_paths))

    def test_tablet_plan_installs_pen_mapping_and_preserves_krita_shortcuts(self):
        shortcut = self.write("kritashortcutsrc", "[Shortcuts]\nother_action=Ctrl+Q\n")
        plan = installer.build_plan(self.context, {"tablet"}, machine="drawing-desktop",
                                    system=self.root / "system")
        files = {change.path: change for change in plan.files}
        parser = configparser.ConfigParser(interpolation=None)
        parser.optionxform = str
        parser.read_string(files[shortcut].data.decode())
        self.assertEqual(dict(parser["Shortcuts"]),
                         {"other_action": "Ctrl+Q", "view_toggle_reference_images": "F12"})
        preset = self.context.config / "input-remapper-2/presets/HUION Huion Monitor Pen/Drawing pad.json"
        mappings = json.loads(files[preset].data)
        self.assertEqual(len(mappings), 13)
        lower = next(mapping for mapping in mappings if mapping["input_combination"][0]["code"] == 332)
        self.assertEqual((lower["target_uinput"], lower["output_type"], lower["output_code"]),
                         ("keyboard", 1, 88))
        self.assertEqual(len([mapping for mapping in mappings
                              if mapping["input_combination"][0]["origin_hash"] !=
                              lower["input_combination"][0]["origin_hash"]]), 12)
        shortcut.write_text("[Shortcuts]\nview_toggle_reference_images=F12\n")
        repeat = installer.build_plan(self.context, {"tablet"}, machine="drawing-desktop",
                                      system=self.root / "system")
        self.assertFalse(next(change for change in repeat.files if change.path == shortcut).changed)

    def test_tablet_plan_rejects_existing_f12_shortcut_conflict(self):
        self.write("kritashortcutsrc", "[Shortcuts]\nother_action=Ctrl+Q; F12\n")
        with self.assertRaisesRegex(installer.SetupError, "F12 is already assigned to other_action"):
            installer.build_plan(self.context, {"tablet"}, machine="drawing-desktop",
                                 system=self.root / "system")

    def test_toml_preserves_unicode_dates_and_nested_source_arrays(self):
        original = tomllib.loads(
            'title="Cat \U0001f431"\nwhen=2026-12-24T18:00:00Z\n'
            '[[plugins.source]]\nname="one"\n'
            '[[plugins.source]]\nname="two"\n'
        )
        self.assertEqual(tomllib.loads(installer.dump_toml(original)), original)

    def test_sudo_uses_os_terminal_or_external_askpass_not_installer_password_handling(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(installer.privileged_command("pacman", "-S", "nemo"),
                             ["sudo", "pacman", "-S", "nemo"])
        with patch.dict(os.environ, {"SUDO_ASKPASS": "/external/provider"}, clear=True):
            self.assertEqual(installer.privileged_command("pacman", "-S", "nemo"),
                             ["sudo", "-A", "pacman", "-S", "nemo"])

    def test_failed_command_is_not_reported_as_success(self):
        plan = installer.Plan(commands=[["failing-command"]])
        with patch.object(installer, "run", side_effect=subprocess.CalledProcessError(1, "failing-command")):
            with self.assertRaises(installer.SetupError):
                installer.apply(plan, self.context)
        journal, = (self.context.state / "hyprnew/backups").glob("*/journal.json")
        self.assertEqual(json.loads(journal.read_text())["status"], "failed")

    def test_interrupt_during_apply_reports_partial_state_and_keeps_journal(self):
        plan = installer.Plan(commands=[["interrupted-command"]])
        with patch.object(installer, "run", side_effect=KeyboardInterrupt):
            with self.assertRaisesRegex(installer.SetupError, "partially applied"):
                installer.apply(plan, self.context)
        journal, = (self.context.state / "hyprnew/backups").glob("*/journal.json")
        self.assertEqual(json.loads(journal.read_text())["error"], "Interrupted by user")

    def test_unsupported_layout_and_distro_are_rejected(self):
        release = self.root / "os-release"
        release.write_text('ID="cachyos"\n')
        installer.base_check(self.context.config, release)
        release.write_text("ID=arch\n")
        with self.assertRaises(installer.SetupError):
            installer.base_check(self.context.config, release)
        release.write_text("ID=cachyos\n")
        self.write("hypr/hyprland.lua", 'require("something-else")\n')
        with self.assertRaises(installer.SetupError):
            installer.base_check(self.context.config, release)


if __name__ == "__main__":
    unittest.main()
