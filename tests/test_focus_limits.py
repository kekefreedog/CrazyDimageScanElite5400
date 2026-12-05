import io
import sys
import unittest
from array import array
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Scanner Files"))
import scan_presets
from minolta_sane import Scanner


class SpotScanner(Scanner):
    """Generate a center crop whose contrast peaks at a chosen lens position."""

    def __init__(self, peak, mode="Color", flat=False):
        super().__init__(Mock(), None)
        self.peak, self.flat = peak, flat
        self.positions = []
        self.samples = []
        self.settings = {"mode": mode, "resolution": 675, "infra-red": 1, "exposure": 400,
                         "tl-x": 0, "tl-y": 0, "br-x": 24 << 16, "br-y": 36 << 16}

    def option_value(self, name):
        return self.settings[name]

    def set_option(self, name, value, **kwargs):
        if name == "focus-position":
            self.positions.append(value)
        else:
            self.settings[name] = value
        return True

    def read_capture(self, raw, *, limit):
        position = self.positions[-1]
        self.samples.append((position, self.settings.copy()))
        contrast = 0 if self.flat else max(2, 100 - abs(position - self.peak))
        value = [10 + contrast * ((x // 4 + y // 4) % 2)
                 for y in range(32) for x in range(32) for _ in range(3)]
        if self.settings["mode"] == "16bit Color":
            raw.write(array("H", (v * v for v in value)).tobytes())
            return ("rgb48le" if sys.byteorder == "little" else "rgb48be"), 32, 32
        raw.write(bytes(value))
        return "rgb24", 32, 32


class FocusLimitsTest(unittest.TestCase):
    def test_search_and_capture_settings(self):
        for peak in (-170, -16, -9, 0, 14, 32, 170):
            for mode in ("Color", "16bit Color"):
                with self.subTest(peak=peak, mode=mode):
                    scanner = SpotScanner(peak, mode)
                    initial = scanner.settings.copy()
                    result = scanner.autofocus()
                    self.assertTrue(all(-32 <= p <= 32 for p in scanner.positions))
                    self.assertEqual(scanner.positions[0], 0)
                    self.assertLessEqual(len(scanner.samples), 4)
                    if abs(peak) <= 32:
                        self.assertAlmostEqual(result, peak, delta=4)
                    for _, settings in scanner.samples:
                        self.assertEqual(settings["infra-red"], 0)
                        self.assertEqual(settings["exposure"], 400)
                        self.assertEqual(settings["mode"], mode)
                        self.assertEqual(settings["br-x"] - settings["tl-x"], 2 << 16)
                    self.assertEqual(scanner.settings, initial)

    def test_flat_and_transport_fault_stop_at_first_sample(self):
        scanner = SpotScanner(0, flat=True)
        self.assertIsNone(scanner.autofocus())
        self.assertEqual(scanner.positions, [0])
        scanner = SpotScanner(0)
        with patch.object(scanner, "read_capture", side_effect=OSError("USB")), self.assertRaises(OSError):
            scanner.autofocus()
        self.assertEqual(scanner.positions, [0])

    def test_cached_targets_are_checked_before_conversion_to_native_int(self):
        driver = Mock()
        scanner = Scanner(driver, None)
        scanner.focus_frame = 1
        for position in (-170, -33, 33, 170, 2**32, 3.5, True):
            with self.subTest(position=position), self.assertRaises(ValueError):
                scanner.set_option("focus-position", position)
        driver.sane_avision_minolta_set_frame_focus.assert_not_called()

    def test_production_remeasures_old_focus_and_reuses_in_range_focus(self):
        scanner = Mock()
        scanner.autofocus.return_value = -9
        scanner.holder_capacity.return_value = 4
        cached = {1: 170, 2: -11}
        with patch.object(scan_presets, "scan_frame"), redirect_stdout(io.StringIO()):
            scan_presets.scan_slots(scanner, None, [1, 2], "everyday", "Everyday", 2700,
                                    "16bit Color", None, [], {1: 0, 2: 0}, {}, True, preview_focus=cached)
        scanner.autofocus.assert_called_once()
        applied = [c.args[1] for c in scanner.set_option.call_args_list if c.args[0] == "focus-position"]
        self.assertEqual(applied, [-11])
        self.assertEqual(cached, {1: -9, 2: -11})


if __name__ == "__main__":
    unittest.main()
