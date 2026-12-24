#!/usr/bin/python3
"""Repair the Huion pad's disabled right bank without replacing its driver.

The kernel's indexed keymap API distinguishes the two banks even though they
reuse HID scancodes. Only the exact known broken mapping is repaired. Existing
distinct mappings are preserved; unknown layouts are reported without changes.

Usage: hyprnew-repair-huion-pad [--check] /dev/input/eventN
--check returns 2 if a repair is needed, without writing anything.
Disabling the udev rule and reconnecting USB restores the driver's own mapping.
"""

import argparse
from dataclasses import dataclass, replace
import errno
import fcntl
import os
import re
import stat
import struct
import sys
import syslog

PAD_NAME = b"HUION Huion Monitor Pad"
PAD_ID = (0x256C, 0x006E)
BUTTON_USAGES = list(range(0x90001, 0x9000B))
LEFT_CODES = list(range(256, 265)) + [273]
RIGHT_CODES = list(range(304, 314))
KEYMAP_FORMAT = "=BBHI32s"
KEYMAP_SIZE = struct.calcsize(KEYMAP_FORMAT)
GET_KEYMAP = (2 << 30) | (KEYMAP_SIZE << 16) | (ord("E") << 8) | 4
SET_KEYMAP = (1 << 30) | (KEYMAP_SIZE << 16) | (ord("E") << 8) | 4


class RepairError(Exception):
    pass


@dataclass(frozen=True)
class KeymapEntry:
    index: int
    usage: int
    code: int


def verify_device(fd: int) -> None:
    if not stat.S_ISCHR(os.fstat(fd).st_mode):
        raise RepairError("Not an input character device")
    identity = bytearray(8)
    fcntl.ioctl(fd, (2 << 30) | (8 << 16) | (ord("E") << 8) | 2, identity, True)
    _, vendor, product, _ = struct.unpack("=HHHH", identity)
    name = bytearray(256)
    fcntl.ioctl(fd, (2 << 30) | (256 << 16) | (ord("E") << 8) | 6, name, True)
    if (vendor, product) != PAD_ID or name.split(b"\0", 1)[0] != PAD_NAME:
        raise RepairError("Device is not the expected Huion pad; no changes made")


def read_keymap(fd: int) -> list[KeymapEntry]:
    entries = []
    for index in range(256):
        data = bytearray(struct.pack(KEYMAP_FORMAT, 1, 0, index, 0, bytes(32)))
        try:
            fcntl.ioctl(fd, GET_KEYMAP, data, True)
        except OSError as error:
            if error.errno == errno.EINVAL:
                return entries
            raise
        _, length, actual_index, code, scancode = struct.unpack(KEYMAP_FORMAT, data)
        if actual_index != index or length != 4:
            raise RepairError("Unexpected HID keymap response")
        entries.append(KeymapEntry(index, int.from_bytes(scancode[:length], sys.byteorder), code))
    raise RepairError("Unexpectedly large HID keymap")


def plan_repair(entries: list[KeymapEntry]) -> list[KeymapEntry]:
    starts = [
        start
        for start in range(len(entries) - 19)
        if [entry.usage for entry in entries[start : start + 10]] == BUTTON_USAGES
        and [entry.usage for entry in entries[start + 10 : start + 20]] == BUTTON_USAGES
    ]
    if len(starts) != 1:
        raise RepairError("Unsupported button-bank layout; no changes made")
    start = starts[0]
    left = entries[start : start + 10]
    right = entries[start + 10 : start + 20]
    right_indices = {entry.index for entry in right}
    outside_codes = {entry.code for entry in entries if entry.index not in right_indices}
    right_codes = [entry.code for entry in right]
    if all(right_codes) and len(set(right_codes)) == 10 and not set(right_codes) & outside_codes:
        return []
    if [entry.code for entry in left] != LEFT_CODES or any(right_codes):
        raise RepairError("Keymap does not match the known disabled-bank bug; no changes made")
    if set(RIGHT_CODES) & outside_codes:
        raise RepairError("Replacement codes conflict with another mapping; no changes made")
    return [replace(entry, code=code) for entry, code in zip(right, RIGHT_CODES)]


def set_keymap_entry(fd: int, entry: KeymapEntry) -> None:
    # Scancode-only addressing would select the wrong bank.
    fcntl.ioctl(fd, SET_KEYMAP, struct.pack(KEYMAP_FORMAT, 1, 0, entry.index, entry.code, bytes(32)))


def apply_repair(fd: int, before: list[KeymapEntry], changes: list[KeymapEntry]) -> None:
    if read_keymap(fd) != before:
        raise RepairError("Keymap changed before repair; no changes made")
    expected = before.copy()
    changed = []
    try:
        for entry in changes:
            set_keymap_entry(fd, entry)
            changed.append(entry.index)
            expected[entry.index] = entry
        if read_keymap(fd) != expected:
            raise RepairError("Post-repair verification failed")
    except (OSError, RepairError) as error:
        try:
            for index in reversed(changed):
                set_keymap_entry(fd, before[index])
            if read_keymap(fd) != before:
                raise RepairError("Original keymap could not be verified after rollback")
        except (OSError, RepairError) as rollback_error:
            raise RepairError(f"Repair failed: {error}; rollback failed: {rollback_error}") from error
        raise RepairError(f"Repair failed; original keymap restored: {error}") from error


def report(message: str, *, error: bool = False) -> None:
    print(f"hyprnew-huion-pad: {message}", file=sys.stderr if error else sys.stdout, flush=True)
    syslog.syslog(syslog.LOG_ERR if error else syslog.LOG_NOTICE, message)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Inspect without changing the keymap")
    parser.add_argument("device", help="Huion pad's /dev/input/eventN node")
    args = parser.parse_args()
    syslog.openlog("hyprnew-huion-pad", syslog.LOG_PID, syslog.LOG_DAEMON)
    try:
        if not re.fullmatch(r"/dev/input/event[0-9]+", args.device):
            raise RepairError("Expected a direct /dev/input/eventN path")
        mode = os.O_RDONLY if args.check else os.O_RDWR
        fd = os.open(args.device, mode | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW)
        try:
            verify_device(fd)
            before = read_keymap(fd)
            changes = plan_repair(before)
            if not changes:
                report(f"{args.device}: distinct right-bank codes already present; no changes")
                return 0
            if args.check:
                report(f"{args.device}: known disabled right bank detected; check made no changes")
                return 2
            apply_repair(fd, before, changes)
            report(f"{args.device}: restored ten right-bank codes; all other keymap entries unchanged")
            return 0
        finally:
            os.close(fd)
    except (OSError, RepairError) as error:
        report(f"{args.device}: {error}", error=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
