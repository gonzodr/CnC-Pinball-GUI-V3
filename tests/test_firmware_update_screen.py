"""A firmware-frissito kepernyoje: lathatosag es a vak flash elleni vedelem.

2026-12-04-en elesben kiderult, hogy ez a kulon processz a kabinet Pi 4-en
vakon futott (sotet kepernyo), a jatekos pedig a lassu lepesek alatt
nyomkodott - az utolso leutes azonnal visszadobta a menube, ahol ugyanaz az
Enter mar a kovetkezo flasht inditotta. Majdnem egy bricked Arduino lett
belole, ezert mindket oldalra teszt kerul.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

import pygame

import firmware_update
from gl_present import open_display


class FakeEvent(object):
    def __init__(self, type, key=None):
        self.type = type
        if key is not None:
            self.key = key


class ExitGuardTests(unittest.TestCase):
    def test_no_key_exits_before_the_guard_time_is_up(self):
        for kulcs in firmware_update.EXIT_KEYS:
            self.assertFalse(
                firmware_update.kilepteto_leutes(
                    FakeEvent(pygame.KEYDOWN, kulcs), False))

    def test_the_intentional_keys_exit_after_the_guard(self):
        for kulcs in firmware_update.EXIT_KEYS:
            self.assertTrue(
                firmware_update.kilepteto_leutes(
                    FakeEvent(pygame.KEYDOWN, kulcs), True))

    def test_an_arbitrary_key_does_not_exit(self):
        for kulcs in (pygame.K_a, pygame.K_F7, pygame.K_UP, pygame.K_LSHIFT):
            self.assertFalse(
                firmware_update.kilepteto_leutes(
                    FakeEvent(pygame.KEYDOWN, kulcs), True))

    def test_a_key_release_does_not_exit(self):
        self.assertFalse(
            firmware_update.kilepteto_leutes(
                FakeEvent(pygame.KEYUP, pygame.K_RETURN), True))

    def test_the_guard_is_long_enough_to_notice(self):
        self.assertGreaterEqual(firmware_update.EXIT_GUARD_SEC, 1.0)


class DisplayPathTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pygame.init()

    @classmethod
    def tearDownClass(cls):
        pygame.quit()

    def test_open_display_hands_back_a_canvas_and_a_sender(self):
        vaszon, kikuldo = open_display((320, 240))
        self.assertIsInstance(vaszon, pygame.Surface)
        self.assertEqual(vaszon.get_size(), (320, 240))
        self.assertTrue(callable(kikuldo))
        vaszon.fill((10, 20, 30))
        kikuldo()  # nem dobhat

    def test_the_firmware_screen_does_not_flip_the_display_itself(self):
        # A sima pygame.display.flip() a Pi 4-en nem jut ki a kepernyore:
        # a kulon processzeknek a kikuldon kell atmenniuk.
        for modul in ("firmware_update.py", "guitar_chart_editor.py"):
            utvonal = os.path.join(os.path.dirname(__file__), "..", "src", modul)
            with open(utvonal, encoding="utf-8") as f:
                forras = f.read()
            self.assertNotIn("pygame.display.flip()", forras, modul)

    def test_returning_from_a_subprocess_clears_the_event_queue(self):
        utvonal = os.path.join(os.path.dirname(__file__), "..", "src", "main.py")
        with open(utvonal, encoding="utf-8") as f:
            sorok = f.read().split("\n")
        visszaveteiek = [i for i, s in enumerate(sorok)
                         if s.strip() == "gui.acquire_display()"]
        self.assertGreaterEqual(len(visszaveteiek), 3)
        for i in visszaveteiek[:3]:
            kovetkezok = "\n".join(sorok[i:i + 6])
            self.assertIn("pygame.event.clear()", kovetkezok)


if __name__ == "__main__":
    unittest.main()
