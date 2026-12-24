import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from hyprnew_openrgb import command, discover_devices, main, validate_settings, verify_applied


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.sysfs = self.root / "sys"
        self.dev = self.root / "dev"
        self.write(self.sysfs / "class/dmi/id/board_name", "X870 Pro RS\n")
        self.write(self.sysfs / "class/hidraw/hidraw7/device/uevent", "HID_ID=0003:000026CE:000001A2\n")
        self.write(self.dev / "hidraw7", "")
        self.write(self.dev / "i2c-9", "")
        self.write(self.sysfs / "bus/i2c/devices/i2c-9/name", "SMBus PIIX4 adapter port 0 at 0b00\n")
        for address in ("0051", "0053"):
            self.write(self.sysfs / f"bus/i2c/devices/9-{address}/name", "spd5118\n")
        self.profile = json.loads((Path(__file__).parent / "profiles/BI.json").read_text())

    @staticmethod
    def write(path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def test_device_renumbering_keeps_only_the_selected_nodes(self):
        hid, bus, adapter = discover_devices(self.sysfs, self.dev)
        self.assertEqual(hid, self.dev / "hidraw7")
        self.assertEqual(bus, self.dev / "i2c-9")
        args = command(self.root / "OpenRGB", hid, bus, adapter, True, "verify")
        exposed = [args[i + 1:i + 3] for i, value in enumerate(args) if value == "--dev-bind"]
        self.assertEqual(exposed, [[str(hid), str(hid)], [str(bus), str(bus)]])
        self.assertIn(f"/sys/bus/i2c/devices/{bus.name}", args)
        self.assertIn("--noautoconnect", args)

    def test_ambiguous_controller_and_missing_spd_are_rejected(self):
        duplicate = self.sysfs / "class/hidraw/hidraw8"
        self.write(duplicate / "device/uevent", "HID_ID=0003:000026CE:000001A2\n")
        with self.assertRaises(RuntimeError):
            discover_devices(self.sysfs, self.dev)
        (duplicate / "device/uevent").write_text("HID_ID=0003:00001234:00005678\n")
        (self.sysfs / "bus/i2c/devices/9-0053/name").unlink()
        with self.assertRaises(RuntimeError):
            discover_devices(self.sysfs, self.dev)

    def test_verification_tolerates_bus_renumbering_and_controller_order(self):
        actual = copy.deepcopy(self.profile)
        actual["controllers"].reverse()
        for controller in actual["controllers"]:
            controller["location"] = controller["location"].replace("i2c-2", "i2c-9").replace("hidraw0", "hidraw7")
        verify_applied(self.profile, actual)

    def test_missing_controller_and_wrong_colors_do_not_report_success(self):
        actual = copy.deepcopy(self.profile)
        actual["controllers"].pop()
        with self.assertRaises(RuntimeError):
            verify_applied(self.profile, actual)
        actual = copy.deepcopy(self.profile)
        actual["controllers"][1]["colors"][0] ^= 255
        with self.assertRaises(RuntimeError):
            verify_applied(self.profile, actual)

    def test_broader_detection_and_wrong_pcb_order_are_rejected(self):
        source = Path(__file__).parent
        settings = json.loads((source / "OpenRGB.json").read_text())
        config = self.root / "OpenRGB"
        self.write(config / "profiles/BI.json", json.dumps(self.profile))
        settings["Detectors"]["detectors"]["Unreviewed detector"] = True
        self.write(config / "OpenRGB.json", json.dumps(settings))
        with self.assertRaises(RuntimeError):
            validate_settings(config)
        settings["Detectors"]["detectors"].pop("Unreviewed detector")
        settings["ASRock Polychrome USB"]["RGSwap"]["PCB"] = True
        self.write(config / "OpenRGB.json", json.dumps(settings))
        with self.assertRaises(RuntimeError):
            validate_settings(config)

    def test_apply_uses_two_fresh_processes_with_independent_saved_state(self):
        config = self.root / "OpenRGB"
        (config / "profiles").mkdir(parents=True)
        snapshots = []

        def save_snapshot(args, *, check):
            self.assertTrue(check)
            self.assertIn("--noautoconnect", args)
            self.assertEqual(args[args.index("--profile") + 1], "BI")
            snapshot = config / "profiles" / (args[args.index("--save-profile") + 1] + ".json")
            self.assertFalse(snapshot.exists(), "Each pass must produce a new snapshot")
            snapshot.write_text(json.dumps(self.profile))
            snapshots.append(snapshot)

        with patch.dict(os.environ, XDG_CONFIG_HOME=str(self.root), XDG_RUNTIME_DIR=str(self.root)), \
                patch("sys.argv", ["hyprnew-openrgb", "--apply"]), \
                patch("hyprnew_openrgb.validate_settings", return_value=self.profile), \
                patch("hyprnew_openrgb.discover_devices", return_value=(self.dev / "hidraw7", self.dev / "i2c-9", self.sysfs)), \
                patch("hyprnew_openrgb.subprocess.run", side_effect=save_snapshot) as run:
            main()
        self.assertEqual(run.call_count, 2)
        self.assertEqual(len(snapshots), 2)
        self.assertTrue(all(not path.exists() for path in snapshots))

    def test_failed_first_pass_stops_and_removes_its_snapshot(self):
        config = self.root / "OpenRGB"
        (config / "profiles").mkdir(parents=True)
        snapshots = []

        def fail_after_snapshot(args, *, check):
            snapshot = config / "profiles" / (args[args.index("--save-profile") + 1] + ".json")
            snapshot.write_text(json.dumps(self.profile))
            snapshots.append(snapshot)
            raise subprocess.CalledProcessError(1, args)

        with patch.dict(os.environ, XDG_CONFIG_HOME=str(self.root), XDG_RUNTIME_DIR=str(self.root)), \
                patch("sys.argv", ["hyprnew-openrgb", "--apply"]), \
                patch("hyprnew_openrgb.validate_settings", return_value=self.profile), \
                patch("hyprnew_openrgb.discover_devices", return_value=(self.dev / "hidraw7", self.dev / "i2c-9", self.sysfs)), \
                patch("hyprnew_openrgb.subprocess.run", side_effect=fail_after_snapshot) as run:
            with self.assertRaises(subprocess.CalledProcessError):
                main()
        self.assertEqual(run.call_count, 1)
        self.assertFalse(snapshots[0].exists())


if __name__ == "__main__":
    unittest.main()
