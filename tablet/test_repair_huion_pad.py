from dataclasses import replace
import errno
import unittest
from unittest.mock import patch

import repair_huion_pad as repair


def broken_keymap():
    pairs = [
        (0xD0042, 330),
        (0xD0044, 331),
        (0xD0046, 332),
        (0xD0032, 320),
        (0xD0044, 331),
    ]
    pairs += list(zip(range(0x90001, 0x9000B), list(range(256, 265)) + [273]))
    pairs += [(usage, 0) for usage in range(0x90001, 0x9000B)]
    pairs += [(0x90001, 256), (0x90001, 256)]
    return [repair.KeymapEntry(index, usage, code) for index, (usage, code) in enumerate(pairs)]


class RepairTests(unittest.TestCase):
    def test_repairs_only_the_disabled_right_bank(self):
        before = broken_keymap()
        current = before.copy()

        def write_entry(fd, entry):
            current[entry.index] = entry

        changes = repair.plan_repair(before)
        with patch.object(repair, "read_keymap", side_effect=lambda fd: current.copy()), patch.object(
            repair, "set_keymap_entry", side_effect=write_entry
        ):
            repair.apply_repair(0, before, changes)
        self.assertEqual(current[:15], before[:15])
        self.assertEqual(current[25:], before[25:])
        self.assertEqual([entry.code for entry in current[15:25]], list(range(304, 314)))

    def test_preserves_an_already_working_native_keymap(self):
        entries = broken_keymap()
        entries[14] = replace(entries[14], code=265)
        for offset in range(10):
            entries[15 + offset] = replace(entries[15 + offset], code=304 + offset)
        self.assertEqual(repair.plan_repair(entries), [])

    def test_rejects_unexpected_or_partially_mapped_banks(self):
        for index, code in ((15, 304), (5, 266), (0, 304)):
            with self.subTest(index=index):
                entries = broken_keymap()
                entries[index] = replace(entries[index], code=code)
                with self.assertRaises(repair.RepairError):
                    repair.plan_repair(entries)
        with self.assertRaises(repair.RepairError):
            repair.plan_repair(broken_keymap()[:20])

    def test_rolls_back_after_a_partial_write_failure(self):
        before = broken_keymap()
        current = before.copy()

        def write_entry(fd, entry):
            if entry.code == 306:
                raise OSError(errno.EIO, "simulated write failure")
            current[entry.index] = entry

        with patch.object(repair, "read_keymap", side_effect=lambda fd: current.copy()), patch.object(
            repair, "set_keymap_entry", side_effect=write_entry
        ):
            with self.assertRaisesRegex(repair.RepairError, "original keymap restored"):
                repair.apply_repair(0, before, repair.plan_repair(before))
        self.assertEqual(current, before)

    def test_rolls_back_when_written_codes_fail_verification(self):
        before = broken_keymap()
        current = before.copy()

        def write_entry(fd, entry):
            current[entry.index] = replace(entry, code=305) if entry.code == 304 else entry

        with patch.object(repair, "read_keymap", side_effect=lambda fd: current.copy()), patch.object(
            repair, "set_keymap_entry", side_effect=write_entry
        ):
            with self.assertRaisesRegex(repair.RepairError, "original keymap restored"):
                repair.apply_repair(0, before, repair.plan_repair(before))
        self.assertEqual(current, before)


if __name__ == "__main__":
    unittest.main()
