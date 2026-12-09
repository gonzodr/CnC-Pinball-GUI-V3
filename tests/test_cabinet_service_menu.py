"""Cabinet-button service-menu protocol contracts."""

import os
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import pygame

from protocol import GameEvent, parse_line
from service_menu import ServiceMenuController
from state_machine import AppState, StateMachine


class CabinetServiceMenuTests(unittest.TestCase):
    def test_protocol_preserves_cabinet_service_events(self):
        for command in (
            "SERVICE_MENU_ENTER", "SERVICE_LEFT", "SERVICE_RIGHT",
            "SERVICE_CONFIRM", "SERVICE_BACK", "SERVICE_RESUMED",
        ):
            event = parse_line(command)
            self.assertIsNotNone(event)
            self.assertEqual(event.kind, command)

    def test_firmware_can_open_service_from_play_or_selector(self):
        for state in (AppState.PLAYER_SELECT, AppState.SUMMARY, AppState.PNG_VIDEO):
            app = StateMachine.__new__(StateMachine)
            app.state = state
            app._service_resume_next_send = None
            app._cancel_mayhem_presentation = Mock()
            app._mock_mode_audio = Mock()
            app.service_menu = Mock()
            app.handle_event(GameEvent("LOCAL_SERVICE_MENU_ENTER"))
            self.assertEqual(app.state, state)
            app.handle_event(parse_line("SERVICE_MENU_ENTER"))
            self.assertEqual(app.state, AppState.SERVICE_MENU)

    def test_update_reclaims_controls_after_delayed_serial_reconnect(self):
        app = StateMachine.__new__(StateMachine)
        app.state = AppState.SERVICE_MENU
        app.serial_reader = Mock()
        app.serial_reader.send_line.side_effect = [False, True]
        app.resume_cabinet_service()
        app._service_resume_protocol(10.0)
        app.handle_event(parse_line("GAME_MODE,0,31"))
        self.assertEqual(app.state, AppState.SERVICE_MENU)
        app._service_resume_protocol(10.5)
        app.handle_event(parse_line("SERVICE_RESUMED"))
        app._service_resume_protocol(11.0)
        self.assertEqual([("SERVICE_RESUME",), ("SERVICE_RESUME",)],
                         [call.args for call in app.serial_reader.send_line.call_args_list])

    def test_left_and_right_navigate_existing_main_menu(self):
        menu = object.__new__(ServiceMenuController)
        menu.screen = "main"
        menu.cursor = 0
        menu.status_message = ""
        menu.should_exit = False

        menu.handle_cabinet_input("SERVICE_RIGHT")
        self.assertEqual(menu.cursor, 1)
        menu.handle_cabinet_input("SERVICE_LEFT")
        self.assertEqual(menu.cursor, 0)

    def test_mapping_is_explicit(self):
        source = ServiceMenuController.handle_cabinet_input.__doc__ or ""
        self.assertIn("Bal/Jobb", source)
        self.assertIn("Zold Shoot = Enter", source)
        self.assertIn("piros Start = Esc", source)

    def test_adjustable_submenu_uses_flippers_horizontally_and_green_for_next_row(self):
        menu = object.__new__(ServiceMenuController)
        menu.screen = "minigame_difficulty"
        captured = []
        menu.handle_pygame_events = lambda events: captured.extend(events)

        menu.handle_cabinet_input("SERVICE_LEFT")
        menu.handle_cabinet_input("SERVICE_RIGHT")
        menu.handle_cabinet_input("SERVICE_BACK")

        self.assertEqual(
            [event.key for event in captured],
            [pygame.K_LEFT, pygame.K_RIGHT, pygame.K_RETURN],
        )
        self.assertTrue(all(getattr(event, "cabinet", False) for event in captured))

    def test_guitar_chart_editor_sets_external_launch_flag(self):
        menu = object.__new__(ServiceMenuController)
        menu.screen = "editors"
        menu.cursor = next(
            index for index, (target, _label) in enumerate(menu.GROUP_ITEMS["editors"])
            if target == "guitar_chart_editor"
        )
        menu.should_launch_guitar_chart_editor = False
        menu.should_launch_firmware_update = False
        menu.should_launch_light_editor = False
        menu.should_exit = False
        menu.handle_cabinet_input("SERVICE_BACK")
        self.assertTrue(menu.should_launch_guitar_chart_editor)


if __name__ == "__main__":
    unittest.main()
