"""Declining a record must never persist the default or partially edited name."""
import sys
from pathlib import Path
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from name_entry import NameEntryController
from protocol import GameEvent
from state_machine import AppState, StateMachine


class NameEntrySkipTests(unittest.TestCase):
    def test_skip_marks_cancelled_and_reset_clears_it(self):
        entry = NameEntryController()
        entry.next_char()
        entry.skip()
        self.assertTrue(entry.done)
        self.assertTrue(entry.skipped)
        entry.reset()
        self.assertFalse(entry.done)
        self.assertFalse(entry.skipped)

    def test_start_does_not_save_any_highscore_profile_even_after_editing(self):
        for profile in ("score_manager", "team_score_manager", "quick_score_manager",
                        "mayhem_score_manager", "munchies_score_manager",
                        "puff_score_manager"):
            with self.subTest(profile=profile):
                state = StateMachine()
                manager = getattr(state, profile)
                manager.add_score = Mock()
                state.highscore_manager = manager
                state.name_entry.reset(length=8 if profile == "team_score_manager" else 3)
                state.name_entry.next_char()
                state.state = AppState.NAME_ENTRY
                state._pending_game_over = True
                state._pending_highscore_check = 123456
                state.handle_event(GameEvent("START"))
                state.tick()
                manager.add_score.assert_not_called()
                self.assertIsNone(state._pending_highscore_check)
                self.assertNotEqual(state.state, AppState.HIGHSCORE)
                self.assertTrue(state._in_attract_loop)

    def test_player_confirm_saves_once_and_shows_same_table(self):
        state = StateMachine()
        manager = state.puff_score_manager
        manager.add_score = Mock()
        state.highscore_manager = manager
        state.state = AppState.NAME_ENTRY
        state._pending_highscore_check = 123456
        state.name_entry.next_char()
        for _ in range(3):
            state.handle_event(GameEvent("PLAYER_PRESS"))
        state.tick()
        manager.add_score.assert_called_once_with("BAA", 123456)
        self.assertEqual(state.state, AppState.HIGHSCORE)
        self.assertIs(state.highscore_manager, manager)

    def test_new_record_highlight_uses_inserted_rank_after_existing_ties(self):
        state = StateMachine()
        manager = state.puff_score_manager
        manager.scores = [{"name": "AAA", "score": value} for value in
                          (180000, 123456, 123456, 99000, 80000, 70000,
                           60000, 50000, 40000, 30000)]
        manager.save = Mock()
        state.highscore_manager = manager
        state.state = AppState.NAME_ENTRY
        state._pending_highscore_check = 123456
        state.name_entry.next_char()
        for _ in range(3):
            state.handle_event(GameEvent("PLAYER_PRESS"))
        state.tick()
        self.assertEqual(state.highscore_new_index, 3)
        self.assertEqual(manager.scores[3], {"name": "BAA", "score": 123456})
        self.assertEqual(len(manager.scores), 10)


if __name__ == "__main__":
    unittest.main()
