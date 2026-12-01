import os
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from state_machine import AppState, StateMachine
from protocol import GameEvent, parse_line
from serial_reader import SerialReader
from game_modes import GAME_ARCADE, ARCADE_MUNCHIES, ARCADE_PUFF_N_RIFF


class _SerialCapture:
    def __init__(self):
        self.sent = []

    def send_raw(self, text):
        self.sent.append(text)
        return True


class FirmwareExitProtocolTests(unittest.TestCase):
    def test_hiscore_exit_commands_are_newline_terminated(self):
        machine = object.__new__(StateMachine)
        machine.serial_reader = _SerialCapture()

        machine._send_exit_to_firmware("Exit")
        machine._send_exit_to_firmware("Exit1")

        self.assertEqual(machine.serial_reader.sent, ["Exit\n", "Exit1\n"])

    def test_failed_write_retries_until_attract_even_after_long_disconnect(self):
        machine = StateMachine()
        reader = Mock()
        reader.send_line.return_value = False
        machine.serial_reader = reader
        with patch("state_machine.time.monotonic", return_value=10.0):
            machine._send_exit_to_firmware("Exit1")
        machine._service_gameover_exit_protocol(10.1)
        self.assertEqual(reader.send_line.call_count, 1)
        machine._service_gameover_exit_protocol(10.5)
        machine._service_gameover_exit_protocol(1000.0)
        self.assertEqual(reader.send_line.call_args_list, [(("Exit1",),)] * 3)
        self.assertEqual(machine._gameover_exit_pending, "Exit1")
        # A successful OS write still does not confirm firmware state.
        reader.send_line.return_value = True
        machine._service_gameover_exit_protocol(1001.0)
        self.assertIsNotNone(machine._gameover_exit_pending)
        machine.handle_event(parse_line("Attract"))
        self.assertIsNone(machine._gameover_exit_pending)
        machine._service_gameover_exit_protocol(1002.0)
        self.assertEqual(reader.send_line.call_count, 4)

    def test_name_entry_buttons_cannot_start_next_game_before_ack(self):
        machine = StateMachine(serial_reader=_SerialCapture())
        machine._send_exit_to_firmware("Exit")
        machine._enter_attract_loop(machine.ATTRACT_INDEX_AFTER_GAMEOVER)
        for kind in ("START", "FLIPPER_LEFT", "FLIPPER_RIGHT", "PLAYER_PRESS"):
            machine.handle_event(GameEvent(kind))
            self.assertEqual(machine.state, AppState.PRESS_START)
        machine.handle_event(parse_line("Attract"))
        machine.handle_event(GameEvent("START"))
        self.assertEqual(machine.state, AppState.PLAYER_SELECT)

    def test_authoritative_new_game_cancels_stale_exit(self):
        machine = StateMachine(serial_reader=_SerialCapture())
        machine._send_exit_to_firmware("Exit")
        machine.handle_event(GameEvent("GAME_START", (0, 1)))
        self.assertIsNone(machine._gameover_exit_pending)
        sent = list(machine.serial_reader.sent)
        machine._service_gameover_exit_protocol(100000.0)
        self.assertEqual(machine.serial_reader.sent, sent)

    def test_mock_exit_does_not_wait_for_nonexistent_firmware(self):
        machine = StateMachine()
        machine._send_exit_to_firmware("Exit")
        self.assertIsNone(machine._gameover_exit_pending)

    def test_keyboard_only_reader_does_not_wait_but_disconnected_hardware_does(self):
        reader = SerialReader("unused-test-port")
        machine = StateMachine(serial_reader=reader)
        machine._send_exit_to_firmware("Exit")
        self.assertIsNone(machine._gameover_exit_pending)
        # Once the board has been seen, a missing port is a disconnect,
        # not mock mode: preserve the exit for the next successful connection.
        reader.has_connected = True
        machine._send_exit_to_firmware("Exit")
        self.assertEqual(machine._gameover_exit_pending, "Exit")

    def test_all_game_endings_use_acknowledged_exit(self):
        for mode in ("normal", ARCADE_MUNCHIES, ARCADE_PUFF_N_RIFF):
            for ending in ("no_record", "skip", "record"):
                with self.subTest(mode=mode, ending=ending):
                    machine = StateMachine(serial_reader=_SerialCapture())
                    if mode == "normal":
                        machine.handle_event(GameEvent("GAME_START", (0, 1)))
                        machine.handle_event(GameEvent("GAMEOVER"))
                    else:
                        machine.selected_arcade_game = mode
                        machine.handle_event(GameEvent("GAME_START", (GAME_ARCADE, 1)))
                        machine.handle_event(GameEvent("MUNCHIES_RESULT", (1, 12345)))
                        machine.handle_event(GameEvent("MUNCHIES_FINISH", (1,)))
                    manager = machine.highscore_manager
                    manager.is_highscore = Mock(return_value=ending != "no_record")
                    manager.add_score = Mock()
                    machine._resolve_after_summary()
                    if ending == "skip":
                        machine.handle_event(GameEvent("START"))
                        machine.tick()
                    elif ending == "record":
                        # Do not write real leaderboards while testing the exit.
                        for _ in range(3):
                            machine.handle_event(GameEvent("PLAYER_PRESS"))
                        machine.tick()
                        self.assertEqual(machine.state, AppState.HIGHSCORE)
                        manager.add_score.assert_called_once()
                        machine._highscore_end_time = 0
                        machine.tick()
                    else:
                        manager.add_score.assert_not_called()
                    command = "Exit1" if ending == "record" else "Exit"
                    self.assertTrue(machine._in_attract_loop)
                    self.assertEqual(machine._gameover_exit_pending, command)
                    self.assertEqual(machine.serial_reader.sent[-1], command + "\n")
                    # The normal tick loop must keep retrying while attract runs.
                    machine._gameover_exit_next_send = 0
                    machine.tick()
                    self.assertEqual(machine.serial_reader.sent[-2:], [command + "\n"] * 2)
                    machine.handle_event(parse_line("Attract"))
                    self.assertIsNone(machine._gameover_exit_pending)


if __name__ == "__main__":
    unittest.main()
