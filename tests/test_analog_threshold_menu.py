"""Az analog kuszob-kepernyo kabinet-hasznalata.

A kabinetnek negy gombja van, mind foglalt: bal/jobb a kuszobot allitja, a
zold a kovetkezo sorra lep, a piros kilep. Emiatt ket dolog hianyzott:

1. Nem volt durva lepes, tehat 90-rol 30-ra hatvan nyomas kellett
   SZENZORONKENT.
2. Nem volt mentes: az "S" csak billentyuzetrol erheto el, vagyis a kabinet
   gombjaival be lehetett allitani egy kuszobot, de elmenteni nem - a
   kovetkezo bootkor az egesz munka elveszett.

A ServiceMenuController-t object.__new__-val keltjuk eletre, ahogy a tobbi
menuteszt is teszi; a teljes __init__ pygame-ablakot es firmware-kapcsolatot
kerne.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

import pygame

import service_menu
from service_menu import ServiceMenuController
from score_gui import ScoreGUI


class FakeEvent(object):
    def __init__(self, key, cabinet=False):
        self.type = pygame.KEYDOWN
        self.key = key
        self.cabinet = cabinet


class FakeReader(object):
    def __init__(self):
        self.sent = []

    def send_raw(self, text):
        self.sent.append(text)
        return True


def menu(thresholds=(90, 90, 90, 90, 90, 70)):
    c = object.__new__(ServiceMenuController)
    c.screen = "analog_test"
    c.cursor = 0
    c.status_message = ""
    c.analog_names = ["Ballstack 1", "Ballstack 2", "Ballstack 3",
                      "Ballstack 4", "Ballstack 5", "VUK1"][:len(thresholds)]
    c.analog_values = [0] * len(thresholds)
    c.analog_thresholds = list(thresholds)
    c.analog_thresholds_saved = list(thresholds)
    c.analog_dirty = False
    c.analog_save_pending = False
    c.analog_save_snapshot = None
    c.analog_save_attempts = 0
    c.analog_save_next_retry = 0.0
    c.analog_save_deadline = 0.0
    c.analog_last_update = 0.0
    c.analog_streaming = True
    c.serial_reader = FakeReader()
    c._reset_analog_accel()
    return c


class SaveRowTests(unittest.TestCase):
    def test_the_save_row_sits_after_the_last_sensor(self):
        c = menu()
        self.assertEqual(c.analog_save_row(), 6)

    def test_there_is_no_save_row_before_the_firmware_answers(self):
        # Ures listan egy "MENTES" sor ures adatot mentene.
        c = menu(thresholds=())
        self.assertIsNone(c.analog_save_row())
        c.cursor = 0
        c.handle_pygame_events([FakeEvent(pygame.K_RETURN, cabinet=True)])
        self.assertEqual(c.serial_reader.sent, [])

    def test_the_cursor_cycles_through_the_save_row(self):
        c = menu()
        c.cursor = 5
        c.handle_pygame_events([FakeEvent(pygame.K_DOWN)])
        self.assertEqual(c.cursor, 6)          # a MENTES sor
        c.handle_pygame_events([FakeEvent(pygame.K_DOWN)])
        self.assertEqual(c.cursor, 0)          # korbefordul

    def test_the_green_button_saves_on_the_save_row(self):
        c = menu()
        c.cursor = 6
        c.handle_pygame_events([FakeEvent(pygame.K_RETURN, cabinet=True)])
        self.assertEqual(c.serial_reader.sent, ["AT,SAVE,90,90,90,90,90,70\n"])
        self.assertTrue(c.analog_save_pending)

    def test_the_green_button_still_advances_on_a_sensor_row(self):
        c = menu()
        c.cursor = 2
        c.handle_pygame_events([FakeEvent(pygame.K_RETURN, cabinet=True)])
        self.assertEqual(c.cursor, 3)
        self.assertEqual(c.serial_reader.sent, [])

    def test_the_save_row_never_changes_a_threshold(self):
        # A kurzor a MENTES soron all: a bal/jobb nem nyulhat a VUK-hoz (az
        # utolso szenzorhoz), mert az csendben elallitana egy hangolast.
        c = menu()
        c.cursor = 6
        c.handle_pygame_events([FakeEvent(pygame.K_LEFT)] * 5)
        c.handle_pygame_events([FakeEvent(pygame.K_RIGHT)] * 5)
        self.assertEqual(c.analog_thresholds, [90, 90, 90, 90, 90, 70])
        self.assertFalse(c.analog_dirty)


class AccelerationTests(unittest.TestCase):
    def setUp(self):
        # Sajat ora a monotonic helyett, hogy a teszt ne a gep sebessegetol
        # fuggjon: a gyorsitas ido-ablakos, nem szamlalo-alapu.
        self.now = 1000.0
        self._real_monotonic = service_menu.time.monotonic
        service_menu.time.monotonic = lambda: self.now

    def tearDown(self):
        service_menu.time.monotonic = self._real_monotonic

    def press(self, c, key, times=1, gap=0.1):
        """Koppintasok a gyorsitasi ablakon BELUL."""
        for _ in range(times):
            self.now += gap
            c.handle_pygame_events([FakeEvent(key)])

    def test_the_first_presses_stay_fine(self):
        # Egyetlen leutes legyen pontosan +-1, kulonben nem lehet beallni egy
        # ertekre; a gyorsitas csak a kitartott sorozatban indul.
        c = menu()
        self.press(c, pygame.K_LEFT)
        self.assertEqual(c.analog_thresholds[0], 89)
        self.press(c, pygame.K_LEFT, times=2)
        self.assertEqual(c.analog_thresholds[0], 87)

    def test_a_sustained_series_gets_coarse_and_lands_on_the_grid(self):
        c = menu()
        self.press(c, pygame.K_LEFT, times=3)       # 1-es lepesek
        self.assertEqual(c.analog_thresholds[0], 87)
        self.press(c, pygame.K_LEFT)                # 5-os lepes, racra igazit
        self.assertEqual(c.analog_thresholds[0], 85)
        self.press(c, pygame.K_LEFT, times=2)
        self.assertEqual(c.analog_thresholds[0], 75)
        self.press(c, pygame.K_LEFT)                # innentol 10-es
        self.assertEqual(c.analog_thresholds[0], 70)

    def test_ninety_to_thirty_takes_about_a_dozen_presses(self):
        # Ez a tenyleges ok: korabban hatvan nyomas volt szenzoronkent.
        c = menu()
        nyomasok = 0
        while c.analog_thresholds[0] > 30 and nyomasok < 40:
            self.press(c, pygame.K_LEFT)
            nyomasok += 1
        self.assertEqual(c.analog_thresholds[0], 30,
                         "a 30 pontosan elerheto kell legyen, nem atlepve")
        self.assertLessEqual(nyomasok, 12)

    def test_a_pause_returns_to_fine_steps(self):
        c = menu()
        self.press(c, pygame.K_LEFT, times=8)
        coarse = c.analog_thresholds[0]
        self.now += ServiceMenuController.ANALOG_ACCEL_WINDOW_SEC + 0.2
        c.handle_pygame_events([FakeEvent(pygame.K_LEFT)])
        self.assertEqual(c.analog_thresholds[0], coarse - 1)

    def test_changing_direction_returns_to_fine_steps(self):
        # Tulfutas utan azonnal finomra kell visszaallni, kulonben a
        # visszalepes ugyanolyan nagyot ugrik, es sosem all meg a celon.
        c = menu()
        self.press(c, pygame.K_LEFT, times=8)
        coarse = c.analog_thresholds[0]
        self.press(c, pygame.K_RIGHT)
        self.assertEqual(c.analog_thresholds[0], coarse + 1)

    def test_moving_the_cursor_returns_to_fine_steps(self):
        # Mindket iranyban: egy szenzorrol a masikra lepve a durva lepes nem
        # vihetok at, kulonben az elso leutes az uj szenzoron tizet ugrik.
        # A 0-rol felfele a MENTES sor (6) jon elobb, ezert ott ket lepes kell
        # ahhoz, hogy megint szenzoron alljunk.
        for lepteto, lepesek, kurzor in ((pygame.K_DOWN, 1, 1),
                                         (pygame.K_UP, 2, 5)):
            c = menu()
            self.press(c, pygame.K_LEFT, times=8)
            c.handle_pygame_events([FakeEvent(lepteto)] * lepesek)
            self.assertEqual(c.cursor, kurzor)
            # Az 5. szenzor a VUK, annak 70 a kezdoerteke, nem 90.
            eredeti = menu().analog_thresholds[kurzor]
            self.press(c, pygame.K_LEFT)
            self.assertEqual(c.analog_thresholds[kurzor], eredeti - 1)

    def test_the_accel_window_is_above_the_firmware_debounce(self):
        # A firmware 220 ms-nal gyakrabban nem kuld SERVICE_LEFT-et. Ha az
        # ablak ez alatt lenne, a leggyorsabb kopogtatas sem gyorsitana.
        self.assertGreater(ServiceMenuController.ANALOG_ACCEL_WINDOW_SEC, 0.22)

    def test_the_keyboard_page_step_stays_exactly_ten(self):
        c = menu()
        c.handle_pygame_events([FakeEvent(pygame.K_PAGEDOWN)] * 3)
        self.assertEqual(c.analog_thresholds[0], 60)

    def test_a_threshold_cannot_be_driven_below_zero(self):
        c = menu(thresholds=(4, 90, 90, 90, 90, 70))
        self.press(c, pygame.K_LEFT, times=20)
        self.assertEqual(c.analog_thresholds[0], 0)


class BabuGUI(object):
    """Annyi a ScoreGUI-bol, amennyit a render_service_menu hasznal."""

    SCREEN_W = 640
    SCREEN_H = 480
    SERVICE_MENU_BG_COLOR = (10, 10, 14)

    def __init__(self):
        self.active = True
        self.screen = pygame.Surface((self.SCREEN_W, self.SCREEN_H))
        betu = pygame.font.Font(None, 18)
        self.font_service_title = betu
        self.font_service_item = betu
        self.font_service_hint = betu
        self.sorok = []

    def _draw_service_line(self, text, y, kijelolt=False):
        self.sorok.append((text, y, kijelolt))
        felulet = self.font_service_item.render(str(text), True, (220, 220, 220))
        self.screen.blit(felulet, (30, y))


class RenderTests(unittest.TestCase):
    """A MENTES sort latni is kell: egy ki nem rajzolt sor a kabineten
    lathatatlan menupont, amire a kurzor rall - pontosan az a fajta hiba,
    amit ez a valtozas megszuntetni akar."""

    @classmethod
    def setUpClass(cls):
        pygame.init()
        pygame.font.init()

    @classmethod
    def tearDownClass(cls):
        pygame.quit()

    def rajzol(self, vezerlo):
        gui = BabuGUI()
        ScoreGUI.render_service_menu(gui, vezerlo)
        return gui

    def szoveg(self, vezerlo):
        return " | ".join(str(s) for s, _y, _k in self.rajzol(vezerlo).sorok)

    def test_the_save_row_is_drawn_after_the_sensors(self):
        c = menu()
        gui = self.rajzol(c)
        egyben = " | ".join(str(s) for s, _y, _k in gui.sorok)
        self.assertIn("MENTES", egyben)
        self.assertIn("Ballstack 1", egyben)
        self.assertIn("VUK1", egyben)
        y_vuk = next(y for s, y, _k in gui.sorok if "VUK1" in str(s))
        y_mentes = next(y for s, y, _k in gui.sorok if "MENTES" in str(s))
        self.assertGreater(y_mentes, y_vuk)

    def test_the_save_row_shows_whether_there_is_anything_to_save(self):
        c = menu()
        self.assertIn("elmentve", self.szoveg(c))
        c.cursor = 0
        c.handle_pygame_events([FakeEvent(pygame.K_LEFT)])
        self.assertTrue(c.analog_dirty)
        self.assertIn("NINCS MENTVE", self.szoveg(c))

    def test_the_save_row_is_highlighted_when_selected(self):
        c = menu()
        c.cursor = 6
        gui = self.rajzol(c)
        kijelolt = [str(s) for s, _y, k in gui.sorok if k]
        self.assertEqual(len(kijelolt), 1)
        self.assertIn("MENTES", kijelolt[0])

    def test_nothing_is_drawn_before_the_firmware_answers(self):
        c = menu(thresholds=())
        self.assertNotIn("MENTES", self.szoveg(c))

    def test_the_hint_describes_repeating_not_holding_and_fits_on_screen(self):
        # A kabinet gombjai el-vezereltek: a lenyomva tartas EGY esemenyt ad.
        # Ha a sugo "kitartva"-t irna, a szerelo hiaba tartana a gombot.
        # A sugo 30 px-rol indul; ha tullog, a kabineten csak a fele latszik.
        forras = open(os.path.join(os.path.dirname(__file__), "..", "src",
                                   "score_gui.py"), encoding="utf-8").read()
        sugo = ("Bal/Jobb: allit (ismetelve +-5/10)  Zold: kov.sor / MENTES  "
                "Enter: auto  S: mentes  Esc: vissza")
        self.assertIn("Bal/Jobb: allit (ismetelve +-5/10)", forras)
        self.assertNotIn("kitartva gyorsul", forras)
        betu = pygame.font.Font(None, 18)
        self.assertLess(30 + betu.size(sugo)[0], BabuGUI.SCREEN_W)


if __name__ == "__main__":
    unittest.main()
