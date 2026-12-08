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
from unittest.mock import Mock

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


class AutoExitTests(unittest.TestCase):
    """A kabinetben nincs billentyuzet, es a cabinet gombjai sem jutnak el
    ebbe a kulon programba, ezert a befejezes utan magatol kell kilepnie."""

    def test_the_countdown_counts_three_two_one_and_then_runs_out(self):
        self.assertEqual(firmware_update.EXIT_COUNTDOWN_SEC, 3.0)
        lathato = [firmware_update.hatralevo_mp(0, ms)
                   for ms in (0, 500, 999, 1000, 1999, 2000, 2999)]
        self.assertEqual(lathato, [3, 3, 3, 2, 2, 1, 1])
        self.assertEqual(firmware_update.hatralevo_mp(0, 3000), 0)
        self.assertEqual(firmware_update.hatralevo_mp(0, 99999), 0)

    def test_there_is_no_countdown_while_the_work_is_still_running(self):
        self.assertIsNone(firmware_update.hatralevo_mp(None, 50000))
        self.assertFalse(firmware_update.ideje_kilepni(None, 10 ** 9))
        felirat, _ = firmware_update.visszaszamlalas_felirat(None, None)
        self.assertIsNone(felirat)

    def test_it_exits_by_itself_exactly_when_the_countdown_runs_out(self):
        self.assertFalse(firmware_update.ideje_kilepni(1000, 1000 + 2999))
        self.assertTrue(firmware_update.ideje_kilepni(1000, 1000 + 3000))
        self.assertTrue(firmware_update.ideje_kilepni(1000, 1000 + 60000))

    def test_the_countdown_also_says_how_it_went(self):
        # 3 masodperc mulva eltunik a log; a vegeredmeny egy pillantasbol
        # is lathato kell legyen, kulonben a jatekos nem tudja, mi tortent.
        ok_text, ok_color = firmware_update.visszaszamlalas_felirat(True, 3)
        bad_text, bad_color = firmware_update.visszaszamlalas_felirat(False, 1)
        self.assertIn("KESZ", ok_text)
        self.assertIn("3", ok_text)
        self.assertEqual(ok_color, firmware_update.OK_COLOR)
        self.assertIn("HIBA", bad_text)
        self.assertIn("1", bad_text)
        self.assertEqual(bad_color, firmware_update.ERR_COLOR)

    def test_the_counter_fits_next_to_the_title_without_overlapping_it(self):
        pygame.init()
        pygame.font.init()
        self.addCleanup(pygame.font.quit)
        betu = pygame.font.Font(None, 30)
        cim_vege = 20 + betu.size("FIRMWARE UPDATE")[0]
        for success in (True, False):
            for hatra in (3, 2, 1):
                felirat, _ = firmware_update.visszaszamlalas_felirat(
                    success, hatra)
                bal = firmware_update.SCREEN_W - 20 - betu.size(felirat)[0]
                self.assertGreater(bal, cim_vege, felirat)

    def test_a_crashed_worker_thread_still_finishes_and_releases_the_screen(self):
        munkas = firmware_update.Worker()
        munkas.run = lambda: (_ for _ in ()).throw(RuntimeError("szandekos"))
        munkas.run_safely()
        self.assertTrue(munkas.done)
        self.assertFalse(munkas.success)
        naplo = " ".join(text for text, _ in munkas.get_lines())
        self.assertIn("VARATLAN HIBA", naplo)

    def test_the_loop_asks_for_the_auto_exit_and_draws_the_counter(self):
        utvonal = os.path.join(os.path.dirname(__file__), "..", "src",
                               "firmware_update.py")
        with open(utvonal, encoding="utf-8") as f:
            forras = f.read()
        self.assertIn("if ideje_kilepni(kesz_ota, most):", forras)
        self.assertIn("visszaszamlalas_felirat(", forras)
        self.assertIn("target=worker.run_safely", forras)
        # A regi szoveg mar hazudna: nincs mire varni.
        self.assertNotIn("Enter vagy Esc a visszatereshez", forras)


class MenuFeedbackTests(unittest.TestCase):
    """A kulon kepernyo 3 masodperc utan eltunik, ezert az eredmenynek a
    menuben is latszania kell."""

    def menu(self):
        import service_menu
        vezerlo = object.__new__(service_menu.ServiceMenuController)
        vezerlo.status_message = ""
        return vezerlo

    def test_a_successful_flash_is_reported(self):
        vezerlo = self.menu()
        vezerlo.report_firmware_update(0)
        self.assertIn("KESZ", vezerlo.status_message)
        self.assertNotIn("SIKERTELEN", vezerlo.status_message)

    def test_failed_pull_never_compiles_or_uploads(self):
        worker = firmware_update.Worker()
        worker.detect_port = Mock(return_value="/dev/ttyACM0")
        worker.run_cmd = Mock(return_value=1)
        worker.run_safely()
        worker.run_cmd.assert_called_once_with(
            ["git", "pull", "--ff-only"], cwd=firmware_update.FIRMWARE_DIR)
        self.assertTrue(worker.done)
        self.assertFalse(worker.success)

    def test_every_failure_code_is_reported_as_a_failure(self):
        for kod in (1, 2, 255, -9, None):
            vezerlo = self.menu()
            vezerlo.report_firmware_update(kod)
            self.assertIn("SIKERTELEN", vezerlo.status_message, repr(kod))

    def test_main_hands_the_exit_code_to_the_menu(self):
        utvonal = os.path.join(os.path.dirname(__file__), "..", "src", "main.py")
        with open(utvonal, encoding="utf-8") as f:
            forras = f.read()
        self.assertIn("report_firmware_update(", forras)
        self.assertIn(").returncode", forras)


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
