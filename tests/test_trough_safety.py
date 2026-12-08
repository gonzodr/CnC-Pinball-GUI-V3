"""A firmware accounting pause is persistent and never becomes a video cue."""
import csv
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from protocol import GameEvent, parse_line
from serial_reader import SerialReader
from state_machine import StateMachine
from score_gui import ScoreGUI
import pygame


class TroughSafetyTests(unittest.TestCase):
    def test_fault_and_explicit_recovery_parse(self):
        self.assertEqual(parse_line("TROUGH_SAFETY,FAULT,2,4,2,17"),
                         GameEvent("TROUGH_SAFETY_FAULT", (2, 4, 2, 17)))
        self.assertEqual(parse_line("TROUGH_SAFETY,FAULT,4,4,5,65535"),
                         GameEvent("TROUGH_SAFETY_FAULT", (4, 4, 5, 65535)))
        self.assertEqual(parse_line("TROUGH_SAFETY,OK"), GameEvent("TROUGH_SAFETY_OK"))

    def test_malformed_status_is_ignored(self):
        for line in ("TROUGH_SAFETY", "TROUGH_SAFETY,UNKNOWN", "TROUGH_SAFETY,OK,extra",
                     "TROUGH_SAFETY,FAULT,0,4,2,17", "TROUGH_SAFETY,FAULT,2,6,2,17",
                     "TROUGH_SAFETY,FAULT,2,4,-1,17", "TROUGH_SAFETY,FAULT,2,4,2,65536",
                     "TROUGH_SAFETY,FAULT,2,4,2,nope", "TROUGH_SAFETY,FAULT,2,4,2"):
            self.assertIsNone(parse_line(line), line)

    def test_reader_delivers_fault_without_enabling_sensor_log(self):
        reader = SerialReader("unused-test-port")
        reader._process_line("TROUGH_SAFETY,FAULT,2,4,2,17")
        self.assertEqual(reader.event_queue.get_nowait(),
                         GameEvent("TROUGH_SAFETY_FAULT", (2, 4, 2, 17)))

    def test_fault_persists_until_firmware_explicitly_recovers(self):
        state = StateMachine()
        fault = parse_line("TROUGH_SAFETY,FAULT,2,4,2,17")
        state.handle_event(fault)
        state.tick()
        state.handle_event(GameEvent("GAME_START", (0, 1)))
        state.party_message = "OTHER MESSAGE"
        state.party_message_until = 0
        state.tick()
        self.assertEqual(state.trough_safety_fault, fault.args)
        state.handle_event(fault)  # Periodic resend does not change game state.
        self.assertEqual(state.trough_safety_fault, fault.args)
        state.handle_event(parse_line("TROUGH_SAFETY,OK"))
        self.assertIsNone(state.trough_safety_fault)

    def test_new_sensor_flags_are_named_for_csv_export(self):
        self.assertEqual(SerialReader.SENSOR_LOG_FLAG_NAMES[8:],
                         ("trough_safety_latched", "feed_baseline_pending"))

    def test_warning_can_overlay_any_screen_without_a_game_transition(self):
        pygame.font.init()
        gui = ScoreGUI.__new__(ScoreGUI)
        gui.active = True
        gui.SCREEN_W, gui.SCREEN_H = 640, 480
        gui.screen = pygame.Surface((640, 480))
        gui.font_small = pygame.font.Font(None, 18)
        state = SimpleNamespace(trough_safety_fault=None)
        gui.render_trough_safety_fault(state)
        self.assertEqual(gui.screen.get_at((15, 455))[:3], (0, 0, 0))
        state.trough_safety_fault = (2, 4, 2, 17)
        gui.render_trough_safety_fault(state)
        self.assertEqual(gui.screen.get_at((15, 455))[:3], (55, 10, 10))
        state.trough_safety_fault = (6, 3, 3, 18)
        with patch("score_gui.build_outlined_text_surface", return_value=pygame.Surface((1, 1))) as render:
            gui.render_trough_safety_fault(state)
            self.assertEqual(render.call_args.args[1], "BALL DELIVERY UNCERTAIN - CHECKING STOCK")

    def test_csv_decodes_new_bits_without_shifting_inventory_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            reader = SerialReader("unused-test-port", diagnostic_log_dir=directory)
            path = reader.start_sensor_logging()
            reader._process_line("SENSOR_DATA,123,0,1,2,3,4,5,15,4,4,768,1,0,0,0,0,2,3,17,2")
            reader.stop_sensor_logging()
            with open(path, encoding="utf-8", newline="") as handle:
                row = next(csv.DictReader(handle))
            self.assertEqual(row["trough_safety_latched"], "1")
            self.assertEqual(row["feed_baseline_pending"], "1")
            self.assertEqual(row["bip"], "1")
            self.assertEqual(row["faultCode"], "2")
            self.assertEqual(row["observedCount"], "3")
            self.assertEqual(row["feedSeq"], "17")


if __name__ == "__main__":
    unittest.main()
