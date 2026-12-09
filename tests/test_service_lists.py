"""Ablakozott listak: 640x480-on a hosszu listak kifutottak a kepernyorol.

A konkret baj a WiFi szkennel volt: a renderer csak az elso 14 halozatot
rajzolta ki, a kurzor viszont a TELJES listan jart. Egy panelhazban egy
szken 20+ halozatot talal, tehat a kurzor elsetalt olyan sorra, amit nem is
latni, es a zold gomb egy lathatatlan halozatot valasztott ki. Raadasul mar
a 14 sor sem fert el: a lista 108-tol indult 28-as sortavval, vagyis a 11.
sortol atrajzolt a statuszsorra (398), a hintre (428) es a gomb-legendara
(460).

A fomenu 12 eleme is epp a hatarra ert: egy 14. menupont ugyanebbe futott
volna bele.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

import pygame

from score_gui import ScoreGUI
from service_menu import ServiceMenuController

sys.path.insert(0, os.path.dirname(__file__))
from test_wifi_render import BabuGUI  # noqa: E402
from test_wifi_menu import menu, profil  # noqa: E402


class PygameTeszt(unittest.TestCase):
    """A babu GUI igazi betutipust ker, ahhoz inditott pygame kell."""

    @classmethod
    def setUpClass(cls):
        pygame.init()
        pygame.font.init()

    @classmethod
    def tearDownClass(cls):
        pygame.quit()

    def elfer_es_nem_fed(self, gui):
        """A ket allitas, ami a 640x480-as vaszonon tenyleg szamit.

        A sor TETEJE nem eleg: egy 388-nal kezdodo sor meg "388 < 398", de
        a betu magassaga mar belefut a statuszsorba. Ezert a sor aljaval
        szamolunk, es azt is megkerjuk, hogy ket sor ne fedje egymast.
        """
        hatar = gui.SCREEN_H - 82          # statuszsor; alatta hint, legenda
        for szoveg, y, _kij in gui.sorok:
            self.assertLessEqual(
                y + ScoreGUI.LIST_LINE_H, hatar,
                "a %r sor a statuszsavba er (y=%d)" % (szoveg, y))
        rendezve = sorted((y, szoveg) for szoveg, y, _k in gui.sorok)
        for (y1, sz1), (y2, sz2) in zip(rendezve, rendezve[1:]):
            self.assertGreaterEqual(
                y2 - y1, ScoreGUI.LIST_LINE_H,
                "a %r (y=%d) es a %r (y=%d) sor egymasra ir"
                % (sz1, y1, sz2, y2))


class WindowMathTests(unittest.TestCase):
    def ablak(self, count, cursor, rows):
        return ScoreGUI.list_window(count, cursor, rows)

    def test_a_short_list_never_scrolls(self):
        for kurzor in range(5):
            self.assertEqual(self.ablak(5, kurzor, 11), 0)

    def test_the_cursor_is_kept_in_the_middle(self):
        self.assertEqual(self.ablak(30, 15, 11), 10)

    def test_the_top_of_the_list_is_not_pushed_down(self):
        # A legelso elem a sajat helyen alljon, ne a kepernyo kozepere
        # kuszva - kulonben a lista teteje ures savnak latszik.
        self.assertEqual(self.ablak(30, 0, 11), 0)
        self.assertEqual(self.ablak(30, 3, 11), 0)

    def test_the_bottom_of_the_list_is_not_pushed_up(self):
        self.assertEqual(self.ablak(30, 29, 11), 19)
        self.assertEqual(self.ablak(30, 27, 11), 19)

    def test_the_cursor_is_always_inside_the_window(self):
        # Ez a lenyeg: barhol all a kurzor, latszodnia kell.
        for darab in (1, 2, 11, 12, 25, 60):
            for sorok in (1, 3, 11):
                for kurzor in range(darab):
                    kezdet = self.ablak(darab, kurzor, sorok)
                    self.assertTrue(
                        kezdet <= kurzor < kezdet + sorok,
                        "darab=%d sorok=%d kurzor=%d -> kezdet=%d"
                        % (darab, sorok, kurzor, kezdet))

    def test_the_window_never_starts_before_the_list(self):
        self.assertEqual(self.ablak(3, 0, 11), 0)
        self.assertGreaterEqual(self.ablak(60, 0, 11), 0)


class RowBudgetTests(PygameTeszt):
    def test_the_rows_stop_above_the_status_hint_and_legend(self):
        # 398 statusz, 428 hint, 460 legenda - a lista ezek fole kell.
        gui = BabuGUI()
        sorok = ScoreGUI._list_rows(gui, ScoreGUI.LIST_TOP_Y,
                                   ScoreGUI.LIST_LINE_H)
        utolso_teteje = (ScoreGUI.LIST_TOP_Y
                         + (sorok - 1) * ScoreGUI.LIST_LINE_H)
        self.assertLess(utolso_teteje + ScoreGUI.LIST_LINE_H,
                        gui.SCREEN_H - 82)

    def test_a_later_start_leaves_fewer_rows(self):
        gui = BabuGUI()
        teljes = ScoreGUI._list_rows(gui, 80, 28)
        kesobb = ScoreGUI._list_rows(gui, 80 + 4 * 28, 28)
        self.assertLess(kesobb, teljes)
        self.assertGreaterEqual(kesobb, 1)

    def test_at_least_one_row_is_always_offered(self):
        gui = BabuGUI()
        self.assertGreaterEqual(ScoreGUI._list_rows(gui, 1000, 28), 1)


def rajzol(vezerlo):
    gui = BabuGUI()
    ScoreGUI.render_service_menu(gui, vezerlo)
    return gui


class ScanScreenTests(PygameTeszt):
    """A tenyleges hiba helye."""

    def halozatok(self, darab):
        return [{"ssid": "halo%02d" % i, "jel": 50 + i % 40,
                 "biztonsag": "WPA2"} for i in range(darab)]

    def test_nothing_is_drawn_over_the_status_hint_or_legend(self):
        vezerlo = menu(networks=self.halozatok(25))
        vezerlo.screen = "wifi_scan"
        vezerlo.cursor = 12
        self.elfer_es_nem_fed(rajzol(vezerlo))

    def test_the_selected_network_is_always_visible(self):
        halok = self.halozatok(25)
        for kurzor in (0, 5, 13, 20, 24):
            vezerlo = menu(networks=halok)
            vezerlo.screen = "wifi_scan"
            vezerlo.cursor = kurzor
            gui = rajzol(vezerlo)
            kiirt = "\n".join(str(sz) for sz, _y, _k in gui.sorok)
            self.assertIn(halok[kurzor]["ssid"], kiirt,
                          "a %d. halozat nem latszik" % kurzor)

    def test_the_cursor_marks_exactly_one_visible_row(self):
        vezerlo = menu(networks=self.halozatok(25))
        vezerlo.screen = "wifi_scan"
        vezerlo.cursor = 20
        gui = rajzol(vezerlo)
        kijelolt = [sz for sz, _y, k in gui.sorok if k]
        self.assertEqual(len(kijelolt), 1)
        self.assertIn("halo20", str(kijelolt[0]))

    def test_a_long_list_says_where_you_are(self):
        vezerlo = menu(networks=self.halozatok(25))
        vezerlo.screen = "wifi_scan"
        vezerlo.cursor = 20
        kiirt = "\n".join(str(sz) for sz, _y, _k in rajzol(vezerlo).sorok)
        self.assertIn("21 / 25", kiirt)

    def test_a_short_list_has_no_position_indicator(self):
        # Rovid listan a jelzo csak zaj lenne.
        vezerlo = menu(networks=self.halozatok(3))
        vezerlo.screen = "wifi_scan"
        kiirt = "\n".join(str(sz) for sz, _y, _k in rajzol(vezerlo).sorok)
        self.assertNotIn("/ 3 --", kiirt)

    def test_walking_the_whole_list_with_the_cabinet_stays_visible(self):
        # Vegigmegyunk a listan a flipperrel, es minden lepesnel latszania
        # kell a kijelolt sornak.
        halok = self.halozatok(25)
        vezerlo = menu(networks=halok)
        vezerlo.screen = "wifi_scan"
        for _ in range(30):
            vezerlo.handle_cabinet_input("SERVICE_RIGHT")
            gui = rajzol(vezerlo)
            kijelolt = [sz for sz, _y, k in gui.sorok if k]
            self.assertEqual(len(kijelolt), 1,
                             "kurzor=%d" % vezerlo.cursor)


class EveryListScreenTests(PygameTeszt):
    """Egyik lista se irjon a statuszsavba, barmilyen hosszu."""

    def test_the_main_menu_fits_even_if_it_grows(self):
        vezerlo = menu()
        vezerlo.screen = "main"
        vezerlo.serial_reader = None
        vezerlo.cursor = len(ServiceMenuController.MAIN_ITEMS) - 1
        gui = rajzol(vezerlo)
        self.elfer_es_nem_fed(gui)
        gold = (255, 207, 121)
        highlighted = [y for y in range(85, 387)
                       if tuple(gui.screen.get_at((35, y)))[:3] == gold]
        self.assertTrue(highlighted)
        self.assertGreater(min(highlighted), 330)
        self.assertLess(max(highlighted), 387)

    def test_a_long_profile_list_fits(self):
        vezerlo = menu([profil("halo%02d" % i) for i in range(20)])
        vezerlo.cursor = 19
        gui = rajzol(vezerlo)
        self.elfer_es_nem_fed(gui)
        kiirt = "\n".join(str(sz) for sz, _y, _k in gui.sorok)
        self.assertIn("halo19", kiirt)

    def test_an_error_line_does_not_collide_with_a_long_profile_list(self):
        vezerlo = menu([profil("halo%02d" % i) for i in range(20)])
        vezerlo.wifi_error = "sudo: a jelszo kell"
        gui = rajzol(vezerlo)
        hibasorok = [sz for sz, _y, _k in gui.sorok if "sudo" in str(sz)]
        self.assertEqual(len(hibasorok), 1)
        # A hibasornak kulon hely kell: nem eleg, hogy nem pont ugyanazon
        # az y-on all, mint egy listasor - egy 2 px-es elteres is fedes.
        self.elfer_es_nem_fed(gui)

    def test_a_long_effect_table_fits(self):
        vezerlo = menu()
        vezerlo.screen = "light_test"
        vezerlo.light_effects = [(i, "EFFEKT %02d" % i) for i in range(32)]
        vezerlo.cursor = 31
        gui = rajzol(vezerlo)
        self.elfer_es_nem_fed(gui)
        kiirt = "\n".join(str(sz) for sz, _y, _k in gui.sorok)
        self.assertIn("EFFEKT 31", kiirt)

    def test_a_long_thanks_list_keeps_the_add_row_reachable(self):
        # A felvetel-sor a lista resze: legorgetve is latszania kell.
        vezerlo = menu()
        vezerlo.screen = "thanks_edit"
        vezerlo.thanks_manager = Nevek(["NEV%02d" % i for i in range(20)])
        vezerlo.cursor = vezerlo.thanks_rows() - 1
        gui = rajzol(vezerlo)
        kiirt = "\n".join(str(sz) for sz, _y, _k in gui.sorok)
        self.assertIn("UJ NEV FELVETELE", kiirt)
        self.elfer_es_nem_fed(gui)

    def test_a_long_hiscore_table_keeps_the_reset_row_reachable(self):
        vezerlo = menu()
        vezerlo.screen = "hiscore_edit"
        vezerlo.score_manager = Pontok(20)
        vezerlo.cursor = 20  # a torles-sor
        gui = rajzol(vezerlo)
        kijelolt = [sz for sz, _y, k in gui.sorok if k]
        self.assertEqual(len(kijelolt), 1)
        self.assertIn("TORLESE", str(kijelolt[0]))


class Nevek(object):
    def __init__(self, names):
        self.names = list(names)

    def add(self, name):
        self.names.append(name)

    def remove_at(self, index):
        del self.names[index]


class Pontok(object):
    def __init__(self, count):
        self.scores = [{"name": "A%02d" % i, "score": 1000 * i}
                       for i in range(count)]

    def remove_at(self, index):
        del self.scores[index]

    def reset(self):
        self.scores = []


if __name__ == "__main__":
    unittest.main()
