#!/usr/bin/env python3
import argparse
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import syslog


DETECTORS = {"ASRock Polychrome USB", "Corsair DRAM"}


def discover_devices(sysfs=Path("/sys"), dev=Path("/dev")):
    if (sysfs / "class/dmi/id/board_name").read_text().strip() != "X870 Pro RS":
        raise RuntimeError("The saved lighting configuration requires an ASRock X870 Pro RS")
    hid = [
        dev / entry.name
        for entry in (sysfs / "class/hidraw").glob("hidraw*")
        if "HID_ID=0003:000026CE:000001A2" in (entry / "device/uevent").read_text().splitlines()
    ]
    buses = []
    devices = sysfs / "bus/i2c/devices"
    for entry in devices.glob("i2c-*"):
        number = entry.name.removeprefix("i2c-")
        if not number.isdigit():
            continue
        if not (entry / "name").read_text().startswith("SMBus PIIX4 adapter port 0 at "):
            continue
        clients = [devices / f"{number}-{address}/name" for address in ("0051", "0053")]
        if all(client.exists() and client.read_text().strip() == "spd5118" for client in clients):
            buses.append(entry)
    if len(hid) != 1 or len(buses) != 1:
        raise RuntimeError("Expected exactly one ASRock USB controller and one RAM bus with both SPD drivers")
    bus = dev / buses[0].name
    for node in (hid[0], bus):
        if not os.access(node, os.R_OK | os.W_OK):
            raise PermissionError(f"No normal-user read/write access to {node}")
    return hid[0], bus, buses[0].resolve()


def controller_key(controller):
    location = controller["location"]
    address = location.rsplit(", address ", 1)[1] if location.startswith("I2C: ") else "HID"
    return controller["name"], controller["version"], controller["serial"], address


def verify_applied(expected, actual):
    wanted = {controller_key(c): c for c in expected["controllers"]}
    found = {controller_key(c): c for c in actual["controllers"]}
    if len(wanted) != 3 or len(found) != len(actual["controllers"]) or wanted.keys() != found.keys():
        raise RuntimeError("OpenRGB did not restore all three expected lighting controllers")
    for key, reference in wanted.items():
        applied = found[key]
        mode = lambda c: c["modes"][c["active_mode"]]["name"]
        zones = lambda c: [(z["name"], z["leds_count"]) for z in c["zones"]]
        if applied["colors"] != reference["colors"] or mode(applied) != mode(reference) or zones(applied) != zones(reference):
            raise RuntimeError(f"OpenRGB did not fully restore the saved colors for {reference['name']}")


def validate_settings(config):
    settings = json.loads((config / "OpenRGB.json").read_text())
    enabled = {name for name, value in settings["Detectors"]["detectors"].items() if value is True}
    if enabled != DETECTORS or settings["Detectors"]["hid_safe_mode"] is not True:
        raise RuntimeError("Only the reviewed ASRock USB and Corsair DRAM detectors may be enabled")
    if settings["ASRock Polychrome USB"]["RGSwap"]["PCB"] is not False:
        raise RuntimeError("The M.2 strip requires PCB RGSwap=false")
    profile = json.loads((config / "profiles/BI.json").read_text())
    layout = sorted((c["name"], len(c["colors"])) for c in profile["controllers"])
    if layout != [("ASRock X870 Pro RS", 247), ("Corsair Vengeance RGB DDR5", 10), ("Corsair Vengeance RGB DDR5", 10)]:
        raise RuntimeError("BI.json does not describe the three reviewed lighting controllers")
    return profile


def command(config, hid, bus, adapter, apply, snapshot):
    args = [
        "/usr/bin/bwrap", "--unshare-all", "--die-with-parent", "--new-session",
        "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
        "--dev-bind", str(hid), str(hid), "--dev-bind", str(bus), str(bus),
        "--bind", str(config), str(config), "--tmpfs", "/tmp",
        "--setenv", "XDG_CONFIG_HOME", str(config.parent),
        "--setenv", "XDG_CACHE_HOME", "/tmp/cache",
        "--setenv", "QT_X11_NO_MITSHM", "1",
        # Match bus metadata to the exposed device, avoiding failed opens of hidden buses.
        "--tmpfs", "/sys/bus/i2c/devices",
        "--symlink", str(adapter), f"/sys/bus/i2c/devices/{bus.name}",
        "--remount-ro", "/sys/bus/i2c/devices",
    ]
    if Path("/tmp/.X11-unix").exists():
        args += ["--ro-bind", "/tmp/.X11-unix", "/tmp/.X11-unix"]
    args += [
        "/usr/bin/openrgb", "--noautoconnect", "--config", str(config),
        "--profile", "BI",
    ]
    args += ["--save-profile", snapshot] if apply else ["--gui"]
    return args


def main():
    parser = argparse.ArgumentParser(description="Load the reviewed three-controller RGB configuration")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--apply", action="store_true", help="Apply in two fresh processes, check saved state, and exit")
    modes.add_argument("--gui", action="store_true", help="Open the GUI with the saved profile loaded")
    arguments = parser.parse_args()
    if os.geteuid() == 0:
        raise RuntimeError("Run the lighting launcher as the desktop user, not root")
    config = (Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "OpenRGB").resolve()
    expected = validate_settings(config)
    runtime = Path(os.environ["XDG_RUNTIME_DIR"])
    with (runtime / "hyprnew-openrgb.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError("Another lighting apply or OpenRGB GUI is already running") from error
        hid, bus, adapter = discover_devices()
        snapshot = f"hyprnew-verify-{os.getpid()}"
        result = config / "profiles" / f"{snapshot}.json"
        try:
            if arguments.apply:
                # Direct mode clears hardware channel swaps; a fresh process rereads them.
                for pass_number in (1, 2):
                    subprocess.run(command(config, hid, bus, adapter, True, snapshot), check=True)
                    verify_applied(expected, json.loads(result.read_text()))
                    result.unlink()
                    print(f"BI pass {pass_number}/2: saved state matches all 267 RGB values", flush=True)
                print("Two-pass application complete; physical LED colours require visual confirmation")
            else:
                subprocess.run(command(config, hid, bus, adapter, False, snapshot), check=True)
        finally:
            if result.exists():
                result.unlink()


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, IndexError, RuntimeError, subprocess.SubprocessError) as error:
        message = str(error)
        print(f"hyprnew-openrgb: {message}", file=sys.stderr)
        syslog.syslog(syslog.LOG_ERR, f"hyprnew-openrgb: {message}")
        try:
            subprocess.run(
                ["/usr/bin/notify-send", "--app-name=OpenRGB", "--urgency=critical", "Lighting setup failed", message],
                check=True,
            )
        except (OSError, subprocess.SubprocessError) as notification_error:
            print(f"hyprnew-openrgb: notification failed: {notification_error}", file=sys.stderr)
        sys.exit(1)
