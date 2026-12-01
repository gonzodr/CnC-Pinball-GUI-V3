import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch


SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

from game_modes import GAME_MULTIBALL_MAYHEM
from protocol import GameEvent, parse_line
from state_machine import AppState, StateMachine


class MayhemProtocolTests(unittest.TestCase):
    def test_valid_messages(self):
        self.assertEqual(parse_line("MAYHEM_READY,2,5"), GameEvent("MAYHEM_READY", (2, 5)))
        self.assertEqual(
            parse_line("MAYHEM_STAGE,2,3,29,5"),
            GameEvent("MAYHEM_STAGE", (2, 3, 29, 5)),
        )
        self.assertEqual(
            parse_line("MAYHEM_PROGRESS,3,6,5,1"),
            GameEvent("MAYHEM_PROGRESS", (3, 6, 5, True)),
        )
        self.assertEqual(
            parse_line("MAYHEM_STAGE_END,3,8,3"),
            GameEvent("MAYHEM_STAGE_END", (3, 8, 3)),
        )
        self.assertEqual(parse_line("MAYHEM_RESULT,2,123456"), GameEvent("MAYHEM_RESULT", (2, 123456)))
        self.assertEqual(parse_line("MAYHEM_FINISH,2"), GameEvent("MAYHEM_FINISH", (2,)))
        self.assertEqual(parse_line("MAYHEM_STAGE,1,1,180,3").args, (1, 1, 180, 3))
        self.assertEqual(parse_line("MAYHEM_TRANSITION,42,JACKPOT,1,1,30000").args,
                         (42, "JACKPOT", 1, 1, 30000))
        self.assertEqual(parse_line("MAYHEM_ACK,42").args, (42,))
        self.assertEqual(parse_line("MAYHEM_STAGE_END,1,2,0,TIMEOUT").args,
                         (1, 2, 0, "TIMEOUT"))

    def test_invalid_ranges_are_rejected(self):
        for line in (
            "MAYHEM_READY,0,5", "MAYHEM_READY,1,6",
            "MAYHEM_STAGE,1,5,25,3", "MAYHEM_PROGRESS,1,2,3,2",
            "MAYHEM_STAGE_END,2,5,11", "MAYHEM_FINISH,5",
            "MAYHEM_STAGE,1,1,181,3", "MAYHEM_TRANSITION,0,INTRO,1,1,0",
            "MAYHEM_TRANSITION,42,BAD,1,1,0", "MAYHEM_ACK,65536",
            "MAYHEM_STAGE_END,1,2,0,NEXT",
        ):
            self.assertIsNone(parse_line(line), line)


class MayhemStateTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        patches = [
            patch("score_manager.ScoreManager.FILE_PATH", os.path.join(self.tempdir.name, "normal.json")),
            patch("score_manager.ScoreManager.TEAM_FILE_PATH", os.path.join(self.tempdir.name, "team.json")),
            patch("score_manager.ScoreManager.QUICK_FILE_PATH", os.path.join(self.tempdir.name, "quick.json")),
            patch("score_manager.ScoreManager.MAYHEM_FILE_PATH", os.path.join(self.tempdir.name, "mayhem.json")),
        ]
        self.patchers = patches
        for item in patches:
            item.start()
        self.state = StateMachine()

    def tearDown(self):
        for item in reversed(self.patchers):
            item.stop()
        self.tempdir.cleanup()

    def test_full_run_uses_winner_only_and_separate_leaderboard(self):
        self.state.handle_event(GameEvent("GAME_START", (GAME_MULTIBALL_MAYHEM, 2)))
        self.assertIs(self.state.highscore_manager, self.state.mayhem_score_manager)
        self.state.handle_event(GameEvent("MAYHEM_READY", (1, 5)))
        self.state.handle_event(GameEvent("MAYHEM_STAGE", (1, 1, 25, 3)))
        self.state.handle_event(GameEvent("MAYHEM_PROGRESS", (1, 3, 3, True)))
        self.assertTrue(self.state.mayhem_super_lit)
        self.state.handle_event(GameEvent("MAYHEM_RESULT", (1, 10000)))
        self.state.handle_event(GameEvent("MAYHEM_RESULT", (2, 20000)))
        self.state.handle_event(GameEvent("MAYHEM_FINISH", (2,)))
        self.assertEqual(self.state.state, AppState.FINAL_SCORES)
        self.assertEqual(self.state.final_scores_title, "MULTIBALL MAYHEM RESULTS")
        self.assertEqual(self.state._pending_highscore_check, 20000)
        self.assertEqual(self.state.pending_highscore_player, 2)

    def start_run(self):
        self.state.serial_reader = SerialCapture()
        self.state.handle_event(GameEvent("GAME_START", (GAME_MULTIBALL_MAYHEM, 1)))

    def test_intro_completion_releases_once_and_retries_until_ack(self):
        self.start_run()
        player = FakePngPlayer()
        self.state.png_video_player = player
        event = parse_line("MAYHEM_TRANSITION,42,INTRO,1,1,0")
        self.state.handle_event(event)
        self.state.handle_event(event)
        self.assertEqual(player.started, ["ACAPULCO_GOLD_MULTIBALL_640x480"])
        self.assertEqual(self.state.serial_reader.sent, [])
        self.state.handle_event(GameEvent("VIDEO", ("Jackpot_10000",)))
        self.assertEqual(len(player.started), 1)
        player.finished = True
        self.state.tick()
        self.assertEqual(self.state.serial_reader.sent, ["MAYHEM_DONE,42"])
        self.assertEqual(self.state.state, AppState.SCORE)
        self.state.handle_event(event)
        self.assertEqual(len(player.started), 1)
        self.assertEqual(self.state.serial_reader.sent[-1], "MAYHEM_DONE,42")
        self.state.handle_event(parse_line("MAYHEM_ACK,41"))
        self.assertIsNotNone(self.state._mayhem_done_pending)
        self.state.handle_event(parse_line("MAYHEM_ACK,42"))
        self.assertIsNone(self.state._mayhem_done_pending)

    def test_text_jackpot_holds_three_seconds_then_allows_next_intro(self):
        self.start_run()
        event = parse_line("MAYHEM_TRANSITION,50,JACKPOT,1,1,60000")
        with patch("state_machine.time.monotonic", return_value=100):
            self.state.handle_event(event)
        self.assertEqual(self.state.mayhem_jackpot_points, 60000)
        self.assertEqual(self.state.mayhem_phase, "JACKPOT")
        self.state._service_mayhem_protocol(102.99)
        self.assertEqual(self.state.serial_reader.sent, [])
        with patch("state_machine.time.monotonic", return_value=103):
            self.state._service_mayhem_protocol(103)
        self.assertEqual(self.state.serial_reader.sent, ["MAYHEM_DONE,50"])

    def test_missing_intro_releases_without_a_deadlock(self):
        self.start_run()
        self.state.handle_event(parse_line("MAYHEM_TRANSITION,51,INTRO,1,2,0"))
        self.assertEqual(self.state.state, AppState.SCORE)
        self.assertEqual(self.state.serial_reader.sent, ["MAYHEM_DONE,51"])

    def test_stage_clock_starts_on_firmware_stage_not_intro(self):
        self.start_run()
        self.state.handle_event(parse_line("MAYHEM_TRANSITION,52,INTRO,1,3,0"))
        with patch("state_machine.time.monotonic", return_value=200):
            self.state.handle_event(parse_line("MAYHEM_STAGE,1,3,180,5"))
        self.assertEqual(self.state.mayhem_stage_ends_at, 380)
        self.assertEqual(self.state.mayhem_phase, "STAGE")

    def test_timeout_and_win_are_distinct_and_cancel_pending_intro(self):
        self.start_run()
        self.state.png_video_player = FakePngPlayer()
        self.state.handle_event(parse_line("MAYHEM_TRANSITION,53,INTRO,1,1,0"))
        self.state.handle_event(parse_line("MAYHEM_STAGE_END,1,2,0,TIMEOUT"))
        self.assertEqual(self.state.mayhem_outcome, "TIMEOUT")
        self.assertIsNone(self.state._mayhem_pending)
        self.assertEqual(self.state.state, AppState.SCORE)
        self.state.handle_event(parse_line("MAYHEM_TRANSITION,54,VICTORY,1,4,60000"))
        self.assertEqual(self.state.mayhem_phase, "VICTORY")
        self.state.handle_event(parse_line("MAYHEM_STAGE_END,4,6,0,WIN"))
        self.assertEqual(self.state.mayhem_outcome, "WIN")

    def test_service_abort_cancels_intro_and_done_retries(self):
        self.start_run()
        self.state.png_video_player = FakePngPlayer()
        self.state.handle_event(parse_line("MAYHEM_TRANSITION,55,INTRO,1,1,0"))
        self.state.handle_event(GameEvent("SERVICE_MENU_ENTER"))
        self.assertEqual(self.state.state, AppState.SERVICE_MENU)
        self.assertFalse(self.state.mayhem_active)
        self.assertIsNone(self.state._mayhem_pending)
        self.assertIsNone(self.state._mayhem_done_pending)


class SerialCapture:
    def __init__(self):
        self.sent = []

    def send_line(self, text):
        self.sent.append(text)
        return True


class FakePngPlayer:
    clip_names = ("ACAPULCO_GOLD_MULTIBALL_640x480",)

    def __init__(self):
        self.started = []
        self.finished = False

    def start(self, name):
        self.started.append(name)
        self.finished = False
        return True

    def stop(self):
        self.finished = False

    def update(self):
        pass


class MayhemRenderTests(unittest.TestCase):
    def test_all_phases_fit_the_actual_modak_overlay(self):
        import pygame
        import score_gui
        pygame.font.init()
        gui = object.__new__(score_gui.ScoreGUI)
        gui.active = True
        gui.screen = pygame.Surface((640, 480))
        gui.font_small = pygame.font.Font(str(SRC / "assets" / "Modak.ttf"), 18)
        original = score_gui.build_outlined_text_surface
        rendered = []

        def capture(font, text, *args, **kwargs):
            surface = original(font, text, *args, **kwargs)
            rendered.append((text, surface.get_width()))
            return surface

        state = SimpleNamespace(
            current_player=1, mayhem_countdown=5, mayhem_stage=4,
            mayhem_stage_ends_at=280, mayhem_super_lit=True,
            mayhem_jackpots=5, mayhem_required=6, mayhem_jackpot_points=100000,
            mayhem_outcome="TIMEOUT",
        )
        with patch("score_gui.build_outlined_text_surface", side_effect=capture), \
                patch("score_gui.time.monotonic", return_value=100):
            for phase in ("READY", "STAGE", "JACKPOT", "INTRO", "VICTORY", "BALLS RETURNING"):
                state.mayhem_phase = phase
                gui.render_mayhem_overlay(state)
        for text, width in rendered:
            self.assertLessEqual(width, 430, text)
        self.assertIn("LABRADOR  •  3:00", [text for text, _ in rendered])
        self.assertIn("100,000 POINTS", [text for text, _ in rendered])


if __name__ == "__main__":
    unittest.main()
