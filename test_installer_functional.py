#!/usr/bin/python3
"""Exercise the real CLI inside Bubblewrap; never use real package/service commands."""

import errno
import fcntl
import json
import os
from pathlib import Path
import pty
import select
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import termios
import time
import tomllib
import unittest
import uuid


REPOSITORY = Path(__file__).resolve().parent
VIRTUAL = Path("/tmp/hyprnew-functional")
COMMANDS = ("sudo", "pacman", "paru", "dconf", "systemctl", "udevadm",
            "Hyprland", "noctalia", "pgrep")


def fake_command(name, args):
    token = os.environ.get("HYPRNEW_FUNCTIONAL_TOKEN")
    if not token or Path("/etc/hyprnew-functional-test").read_text() != token:
        raise RuntimeError("Test commands refuse to run outside their disposable filesystem")
    state_path = VIRTUAL / "system-state.json"
    state = json.loads(state_path.read_text())
    with (VIRTUAL / "calls.jsonl").open("a") as stream:
        stream.write(json.dumps({"name": name, "args": args, "uid": os.geteuid()}) + "\n")
    if state.get("fail") == [name, args[0] if args else ""]:
        print("Deliberate functional-test failure", file=sys.stderr)
        return 42

    def save():
        state_path.write_text(json.dumps(state))

    if name == "sudo":
        if args and args[0] == "-A":
            args = args[1:]
        command, *args = args
        if command in {"pacman", "systemctl", "udevadm"}:
            return fake_command(command, args)
        if command == "/usr/bin/python3" and len(args) == 3 and args[0] == "-c" \
                and args[1].startswith("\nimport hashlib, json, os, stat, sys\n"):
            return subprocess.run([command, *args], check=False).returncode
        if command == "install":
            if len(args) != 9 or args[0:2] != ["-D", "-o"] or args[3] != "-g" or args[5] != "-m":
                raise RuntimeError(f"Unexpected privileged install arguments: {args}")
            if args[2] not in ("root", str(os.getuid())) or args[4] not in ("root", str(os.getgid())):
                raise RuntimeError(f"Unexpected privileged install arguments: {args}")
            destination = Path(args[-1])
            if not any(destination.is_relative_to(prefix) for prefix in (
                Path("/etc/udev/rules.d"), Path("/usr/local"),
                Path("/var/lib/noctalia-greeter"),
            )):
                raise RuntimeError(f"Unexpected privileged destination: {destination}")
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(Path(args[-2]).read_bytes())
            destination.chmod(int(args[6], 8))
            return 0
        if command == "rm" and args[:1] == ["--"] and len(args) == 2:
            destination = Path(args[1])
            if not any(destination.is_relative_to(prefix) for prefix in (
                Path("/etc/udev/rules.d"), Path("/usr/local"),
                Path("/var/lib/noctalia-greeter"),
            )):
                raise RuntimeError(f"Unexpected privileged deletion: {destination}")
            destination.unlink()
            return 0
        if command == "realpath" and args[:2] == ["-e", "--"]:
            print(Path(args[-1]).resolve(strict=True))
            return 0
        if command == "stat" and args[:3] == ["-c", "%f", "--"]:
            print(f"{Path(args[-1]).stat().st_mode:x}")
            return 0
        if command == "cat" and args[0] == "--":
            sys.stdout.buffer.write(Path(args[-1]).read_bytes())
            return 0
    elif name in {"pacman", "paru"}:
        if args == ["-Qq"]:
            print("\n".join(sorted(state["packages"])))
            return 0
        if args[:2] == ["-S", "--needed"]:
            packages = [arg for arg in args[2:] if not arg.startswith("--")]
            state["packages"] = sorted(set(state["packages"]) | set(packages))
            save()
            return 0
    elif name == "dconf":
        if args[0] == "read":
            print(state["dconf"].get(args[1], ""))
            return 0
        if args[0] == "write":
            state["dconf"][args[1]] = args[2]
            save()
            return 0
        if args[0] == "reset":
            state["dconf"].pop(args[1], None)
            save()
            return 0
    elif name == "Hyprland" and args == ["--version"]:
        print("Hyprland 0.57.2 (simulated baseline)")
        return 0
    elif name == "noctalia" and args == ["--version"]:
        print("noctalia v5.8.0 (simulated baseline)")
        return 0
    elif name == "pgrep" and args[-1] == "noctalia":
        return 1
    elif name == "systemctl" and args in (
        ["--user", "daemon-reload"], ["enable", "input-remapper.service"],
    ):
        return 0
    elif name == "udevadm" and args == ["control", "--reload-rules"]:
        return 0
    raise RuntimeError(f"Unmodelled command; refusing to run it: {name} {args}")


@unittest.skipUnless(shutil.which("bwrap"), "functional tests require existing Bubblewrap; no tools are installed")
class FunctionalInstallerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="hyprnew-functional-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / "home"
        self.config = self.home / ".config"
        self.backups = self.home / ".local/state/hyprnew/backups"
        for directory in ("bin", "home", "etc", "usr-local", "var", "sys", "papirus/64x64/places"):
            (self.root / directory).mkdir(parents=True, exist_ok=True)
        self.token = str(uuid.uuid4())
        self.put("etc/hyprnew-functional-test", self.token)
        self.put("etc/os-release", 'ID="cachyos"\n')
        self.put("home/.config/hypr/hyprland.lua",
                 'require("config.variables")\nrequire("config.binds")\n')
        self.put("home/.config/hypr/config/variables.lua", 'TERMINAL="kitty"\n')
        self.put("home/.config/hypr/config/binds.lua",
                 'hl.bind(mainMod .. " + A", hl.dsp.exec_cmd("old-notifications"))\n')
        self.put("home/.config/alacritty/alacritty.toml",
                 '[font]\nsize=13\n[window]\ntitle="Retain this"\n')
        self.put("home/.config/mimeapps.list",
                 "[Default Applications]\ntext/html=existing-browser.desktop;\n")
        self.put("home/.config/noctalia/config.toml",
                 '[plugins]\nenabled=["other/plugin"]\n')
        self.put("var/lib/noctalia-greeter/greeter.toml",
                 '[auth]\nallow_empty_password=false\n'
                 '[session]\ndefault="Preserve session"\n')
        self.put("sys/class/input/event0/device/name", "HUION Huion Monitor Pad\n")
        self.put("sys/class/dmi/id/board_name", "X870 Pro RS\n")
        self.put("sys/class/hidraw/hidraw0/device/uevent",
                 "HID_ID=0003:000026CE:000001A2\n")
        self.put("sys/bus/i2c/devices/i2c-2/name", "SMBus PIIX4 adapter port 0 at 0b00\n")
        for address in ("0051", "0053"):
            self.put(f"sys/bus/i2c/devices/2-{address}/name", "spd5118\n")
        for name in ("folder-blue", "folder-violet", "user-blue-home", "user-violet-home"):
            self.put(f"papirus/64x64/places/{name}.svg", '<svg xmlns="http://www.w3.org/2000/svg"/>')
        for alias, target in (("folder.svg", "folder-blue.svg"), ("user-home.svg", "user-blue-home.svg")):
            (self.root / f"papirus/64x64/places/{alias}").symlink_to(target)
        self.put("wallpaper.png", bytes.fromhex(
            "89504e470d0a1a0a0000000d4948445200000001000000010804000000b51c0c02"
            "0000000b4944415478da6364f80f00010501012718e3660000000049454e44ae426082"))
        for name in COMMANDS:
            self.put(f"bin/{name}", Path(__file__).read_bytes())
            (self.root / f"bin/{name}").chmod(0o755)
        self.save_state({"packages": [], "dconf": {
            "/org/nemo/plugins/disabled-actions": "['preserve-other.nemo_action']",
        }})

    def put(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data.encode() if isinstance(data, str) else data)

    def state(self):
        return json.loads((self.root / "system-state.json").read_text())

    def save_state(self, state):
        self.put("system-state.json", json.dumps(state))

    def filesystem(self):
        result = {}
        for path in self.root.rglob("*"):
            if path.name == "calls.jsonl" or path.is_dir():
                continue
            result[str(path.relative_to(self.root))] = (
                os.readlink(path) if path.is_symlink() else path.read_bytes(),
                path.lstat().st_mode,
            )
        return result

    def isolation_command(self):
        args = [
            "bwrap", "--unshare-all", "--die-with-parent", "--new-session",
            "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
            "--tmpfs", "/tmp", "--tmpfs", "/home", "--tmpfs", "/run", "--tmpfs", "/opt",
            "--ro-bind", str(REPOSITORY), "/opt/hyprnew",
            "--bind", str(self.root), str(VIRTUAL),
        ]
        for source, target in (("etc", "/etc"), ("usr-local", "/usr/local"), ("var", "/var")):
            args += ["--bind", str(self.root / source), target]
        args += ["--ro-bind", str(self.root / "sys"), "/sys",
                 "--tmpfs", "/usr/share/icons",
                 "--ro-bind", str(self.root / "papirus"), "/usr/share/icons/Papirus",
                 "--clearenv"]
        for name, value in {
            "HOME": str(VIRTUAL / "home"),
            "XDG_CONFIG_HOME": str(VIRTUAL / "home/.config"),
            "XDG_DATA_HOME": str(VIRTUAL / "home/.local/share"),
            "XDG_STATE_HOME": str(VIRTUAL / "home/.local/state"),
            "PATH": f"{VIRTUAL}/bin:/usr/bin",
            "LANG": "C.UTF-8", "TERM": "xterm-256color",
            "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1",
            "HYPRNEW_FUNCTIONAL_TOKEN": self.token,
        }.items():
            args += ["--setenv", name, value]
        return args + ["--chdir", "/opt/hyprnew"]

    def command(self, *, bundled=False):
        args = self.isolation_command() + [
            "/opt/hyprnew/install",
            "--components", "desktop,apps,machine,tablet,rgb,greeter",
            "--machine", "drawing-desktop",
        ]
        return args if bundled else args + ["--wallpaper", str(VIRTUAL / "wallpaper.png")]

    def execute(self, *, plan=False, response="APPLY", bundled=False, rollback=None):
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 120, 0, 0))
        command = (self.isolation_command() + ["/opt/hyprnew/install", "--rollback", rollback]
                   if rollback is not None else self.command(bundled=bundled))
        process = subprocess.Popen(command + (["--plan"] if plan else []),
                                   stdin=slave, stdout=slave, stderr=slave)
        os.close(slave)
        output = bytearray()
        sent = False

        def read():
            try:
                output.extend(os.read(master, 65536))
            except OSError as error:
                if error.errno != errno.EIO:
                    raise

        try:
            deadline = time.monotonic() + 40
            while process.poll() is None and time.monotonic() < deadline:
                if select.select([master], [], [], 0.1)[0]:
                    read()
                if not sent and (b"Type APPLY" in output or b"Type ROLLBACK" in output):
                    os.write(master, (response + "\n").encode())
                    sent = True
            if process.poll() is None:
                self.fail("Installer timed out:\n" + output.decode(errors="replace")[-4000:])
            while select.select([master], [], [], 0)[0]:
                length = len(output)
                read()
                if len(output) == length:
                    break
            text = output.decode(errors="replace")
            self.assertNotIn("Traceback", text, text[-4000:])
            return process.returncode, text
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            os.close(master)

    def test_isolation_blocks_source_writes_host_home_services_and_hardware(self):
        probe = """
import errno
import os
from pathlib import Path
import socket

try:
    fd = os.open('/opt/hyprnew/packages.txt', os.O_WRONLY | os.O_APPEND)
except OSError as error:
    assert error.errno in (errno.EROFS, errno.EACCES), error
else:
    os.close(fd)
    raise AssertionError('Repository is writable inside the test')
assert not list(Path('/home').iterdir()), 'Host homes are exposed'
assert not list(Path('/run').iterdir()), 'Host service sockets are exposed'
assert not list(Path('/dev').glob('hidraw*')), 'Real HID nodes are exposed'
assert not list(Path('/dev').glob('i2c-*')), 'Real I2C nodes are exposed'
assert {name for _, name in socket.if_nameindex()} <= {'lo'}, 'Host network is exposed'
"""
        result = subprocess.run(
            self.isolation_command() + ["/usr/bin/python3", "-c", probe],
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_preview_and_cancel_make_no_configuration_or_package_changes(self):
        before = self.filesystem()
        code, output = self.execute(plan=True)
        self.assertEqual(code, 0, output[-4000:])
        self.assertIn("Read-only preview complete.", output)
        self.assertNotIn("Type APPLY", output)
        self.assertEqual(self.filesystem(), before)
        code, output = self.execute(response="CANCEL")
        self.assertEqual(code, 0, output[-4000:])
        self.assertIn("Cancelled. Nothing changed.", output)
        self.assertEqual(self.filesystem(), before)

    def test_real_cli_applies_all_components_and_reruns_without_rewriting(self):
        code, output = self.execute()
        self.assertEqual(code, 0, output[-4000:])
        journals = sorted(self.backups.glob("*/journal.json"))
        self.assertEqual(len(journals), 1)
        journal = json.loads(journals[0].read_text())
        self.assertEqual(journal["status"], "complete")
        saved = [
            (journals[0].parent / item["backup"]).read_bytes()
            for item in journal["files"] if item["backup"]
        ]
        self.assertIn(b"[Default Applications]\ntext/html=existing-browser.desktop;\n", saved)
        terminal = tomllib.loads((self.config / "alacritty/alacritty.toml").read_text())
        self.assertEqual(terminal["font"]["size"], 13)
        self.assertEqual(terminal["window"]["title"], "Retain this")
        greeter = tomllib.loads((self.root / "var/lib/noctalia-greeter/greeter.toml").read_text())
        self.assertFalse(greeter["auth"]["allow_empty_password"])
        self.assertEqual(greeter["session"]["default"], "Preserve session")
        self.assertTrue((self.config / "hypr/hyprnew/machine.lua").is_file())
        self.assertTrue((self.config / "OpenRGB/profiles/BI.json").is_file())
        self.assertEqual((self.root / "usr-local/bin/hyprnew-openrgb").stat().st_mode & 0o777, 0o755)
        self.assertTrue(stat.S_ISLNK((self.home / ".local/share/icons/Papirus-Dark-Violet/scalable/places/folder.svg").lstat().st_mode))
        self.assertIn("preserve-other.nemo_action", self.state()["dconf"]["/org/nemo/plugins/disabled-actions"])
        calls = [json.loads(line) for line in (self.root / "calls.jsonl").read_text().splitlines()]
        self.assertTrue(any(call["name"] == "paru" and call["uid"] != 0 for call in calls))
        self.assertFalse(any(call["name"] == "systemctl" and "start" in call["args"] for call in calls))
        first_journals = set(journals)
        code, output = self.execute()
        self.assertEqual(code, 0, output[-4000:])
        journals = set(self.backups.glob("*/journal.json"))
        self.assertEqual(len(journals), 2)
        second_path, = journals - first_journals
        second = json.loads(second_path.read_text())
        self.assertEqual(second["status"], "complete")
        self.assertEqual(second["packages"], [])
        self.assertEqual(second["files"], [])
        self.assertEqual(second["dconf"], [])

    def test_failed_external_step_reports_partial_apply_and_rerun_recovers(self):
        state = self.state()
        state["fail"] = ["dconf", "write"]
        self.save_state(state)
        code, output = self.execute()
        self.assertNotEqual(code, 0, output)
        self.assertIn("partially applied", output)
        journal, = self.backups.glob("*/journal.json")
        self.assertEqual(json.loads(journal.read_text())["status"], "failed")
        state = self.state()
        del state["fail"]
        self.save_state(state)
        code, output = self.execute()
        self.assertEqual(code, 0, output[-4000:])
        statuses = [json.loads(path.read_text())["status"] for path in self.backups.glob("*/journal.json")]
        self.assertCountEqual(statuses, ["failed", "complete"])

    def test_bundled_wallpaper_installs_for_desktop_and_greeter(self):
        code, output = self.execute(bundled=True)
        self.assertEqual(code, 0, output[-4000:])
        bundled = (REPOSITORY / "assets/wallpaper.jpg").read_bytes()
        desktop_image = self.home / ".local/share/hyprnew/wallpapers/wallpaper.jpg"
        greeter_image = self.root / "usr-local/share/backgrounds/hyprnew/wallpaper.jpg"
        self.assertEqual(desktop_image.read_bytes(), bundled)
        self.assertEqual(greeter_image.read_bytes(), bundled)
        state = tomllib.loads((self.home / ".local/state/noctalia/settings.toml").read_text())
        self.assertEqual(state["wallpaper"]["default"]["path"],
                         str(VIRTUAL / "home/.local/share/hyprnew/wallpapers/wallpaper.jpg"))
        greeter = tomllib.loads((self.root / "var/lib/noctalia-greeter/greeter.toml").read_text())
        self.assertEqual(greeter["appearance"]["wallpaper"]["path"],
                         "/usr/local/share/backgrounds/hyprnew/wallpaper.jpg")

    def test_rollback_restores_files_and_dconf_but_keeps_packages(self):
        original_greeter = (self.root / "var/lib/noctalia-greeter/greeter.toml").read_bytes()
        original_bindings = (self.config / "hypr/config/binds.lua").read_bytes()
        code, output = self.execute()
        self.assertEqual(code, 0, output[-4000:])
        journal, = self.backups.glob("*/journal.json")
        packages = self.state()["packages"]
        self.put("etc/os-release", 'ID="unsupported"\n')
        before = self.filesystem()
        code, output = self.execute(plan=True, rollback=journal.parent.name)
        self.assertEqual(code, 0, output[-4000:])
        self.assertIn("Read-only rollback preview complete", output)
        self.assertEqual(self.filesystem(), before)
        code, output = self.execute(rollback=journal.parent.name, response="CANCEL")
        self.assertEqual(code, 0, output[-4000:])
        self.assertIn("Cancelled. Nothing changed.", output)
        self.assertEqual(self.filesystem(), before)
        code, output = self.execute(rollback=journal.parent.name, response="ROLLBACK")
        self.assertEqual(code, 0, output[-4000:])
        self.assertIn("Rollback finished.", output)
        self.assertEqual((self.root / "var/lib/noctalia-greeter/greeter.toml").read_bytes(), original_greeter)
        self.assertEqual((self.config / "hypr/config/binds.lua").read_bytes(), original_bindings)
        self.assertFalse((self.config / "hypr/hyprnew/machine.lua").exists())
        self.assertEqual(self.state()["dconf"], {"/org/nemo/plugins/disabled-actions": "['preserve-other.nemo_action']"})
        self.assertEqual(self.state()["packages"], packages)
        self.assertEqual(json.loads(journal.read_text())["rollback"]["status"], "complete")

    def test_failed_install_rollback_reports_uncertain_setting(self):
        state = self.state()
        state["fail"] = ["dconf", "write"]
        self.save_state(state)
        code, output = self.execute()
        self.assertNotEqual(code, 0, output)
        journal, = self.backups.glob("*/journal.json")
        state = self.state()
        del state["fail"]
        self.save_state(state)
        code, output = self.execute(rollback=journal.parent.name, response="ROLLBACK")
        self.assertEqual(code, 0, output[-4000:])
        self.assertIn("MANUAL REVIEW REQUIRED:", output)
        self.assertIn("Rollback partially finished", output)
        self.assertFalse((self.config / "hypr/hyprnew/machine.lua").exists())
        self.assertEqual(json.loads(journal.read_text())["rollback"]["status"], "partial")

    def test_changed_dconf_prevents_any_rollback(self):
        code, output = self.execute()
        self.assertEqual(code, 0, output[-4000:])
        journal, = self.backups.glob("*/journal.json")
        state = self.state()
        state["dconf"]["/org/nemo/plugins/disabled-actions"] = "['user-change']"
        self.save_state(state)
        before = self.filesystem()
        code, output = self.execute(plan=True, rollback=journal.parent.name)
        self.assertNotEqual(code, 0, output)
        self.assertIn("Setting changed since installation", output)
        self.assertEqual(self.filesystem(), before)


if __name__ == "__main__":
    command = Path(sys.argv[0]).name
    if command in COMMANDS:
        sys.exit(fake_command(command, sys.argv[1:]))
    unittest.main()
