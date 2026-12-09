"""Fenyezes: cim-lanc, beszelo gomb-legenda, tetlensegi visszaszamlalas.

Harom bajt orvosolnak ezek, mind a NEGY GOMBBOL kezelt gepen latszik:

1. A fejlec csak a jelenlegi kepernyo nevet irta ki, pedig a menu negy
   szintig megy. Ket flipperrel navigalva nem trivialis, hogy a piros gomb
   hova fog visszavinni.
2. Az also legenda minden kepernyon ugyanazt irta, a BILLENTYUZET szavaival
   ("ESC / VISSZA", "ENTER / OK"). A gep elott nincs Esc es nincs Enter; es
   olyan kepernyon is OK-t ajanlott, ahol a zold gomb nem tesz semmit.
3. A menuben hagyott gep orokre a menuben maradt: nem jatszhato, es a nyito
   kepernyo helyett egy szerviz lista all rajta.

A rajzolast igazi pygame-feluleten, IGAZI betumeretekkel (32/24/18, mint a
ScoreGUI.__init__-ben) ellenorizzuk, mert a "kifer-e a 640 px-be" kerdesre
csak igy lehet igaz valaszt kapni.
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
from text_entry import TextEntryController

sys.path.insert(0, os.path.dirname(__file__))
from test_wifi_render import BabuGUI  # noqa: E402


class RogzitoBetu(object):
    """Igazi betutipus, ami megjegyzi, melyik feluleten mi all.

    Igy a rajzolo kod valtozatlanul fut (tenyleg renderel, tenyleg blitel),
    de a teszt a kiirt SZOVEGET es a HELYET is latja.
    """

    def __init__(self, betu, szotar):
        self._betu = betu
        self._szotar = szotar

    def render(self, szoveg, aa, szin, *a, **kw):
        felulet = self._betu.render(szoveg, aa, szin, *a, **kw)
        # A feluletet is eltesszuk: amig el, az id()-je nem hasznosul ujra.
        self._szotar[id(felulet)] = (szoveg, szin, felulet)
        return felulet

    def __getattr__(self, nev):
        return getattr(self._betu, nev)


class RogzitoFelulet(pygame.Surface):
    """Surface, ami megjegyzi, mit hova blit-eltek.

    Azert igazi Surface-bol szarmazik, mert a legendat a pygame.draw
    rajzolja, az pedig nem fogad el helyettest.
    """

    def __init__(self, meret):
        super(RogzitoFelulet, self).__init__(meret)
        self.blitek = []

    def blit(self, mit, hova, *a, **kw):
        self.blitek.append((mit, hova))
        return super(RogzitoFelulet, self).blit(mit, hova, *a, **kw)


class FenyezoGUI(BabuGUI):
    """A babu GUI, de a kiirt szovegeket es a helyuket is rogziti."""

    def __init__(self):
        BabuGUI.__init__(self)
        self.szovegek = {}
        self.screen = RogzitoFelulet((self.SCREEN_W, self.SCREEN_H))
        self.font_service_title = RogzitoBetu(self.font_service_title,
                                             self.szovegek)
        self.font_service_item = RogzitoBetu(self.font_service_item,
                                             self.szovegek)
        self.font_service_hint = RogzitoBetu(self.font_service_hint,
                                             self.szovegek)

    def kiirt(self):
        """[(szoveg, szin, rect), ...] rajzolasi sorrendben."""
        ki = []
        for felulet, hova in self.screen.blitek:
            adat = self.szovegek.get(id(felulet))
            if adat is None:
                continue
            szoveg, szin, _f = adat
            if hasattr(hova, "topleft"):
                teglalap = pygame.Rect(hova)
                teglalap.size = felulet.get_size()
            else:
                teglalap = pygame.Rect(hova, felulet.get_size())
            ki.append((szoveg, szin, teglalap))
        return ki


class BabuTabla(object):
    scores = []


class BabuNevek(object):
    names = []


def vezerlo(kepernyo="main", **jellemzok):
    """Vezerlo a konstruktor nelkul - ahogy a tobbi szerviz-teszt is keri."""
    v = object.__new__(ServiceMenuController)
    v.screen = kepernyo
    v.cursor = 0
    v.status_message = ""
    v.should_exit = False
    v.score_manager = BabuTabla()
    v.thanks_manager = BabuNevek()
    v.serial_reader = None
    v.particle_settings = None
    v.minigame_settings = None
    v.light_effects = []
    v.analog_names = []
    v.analog_thresholds = []
    v.recent_events = []
    v.version_info_lines = []
    v.analog_values = []
    v.analog_dirty = False
    v.analog_save_pending = False
    for nev, ertek in jellemzok.items():
        setattr(v, nev, ertek)
    return v


class PygameTeszt(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pygame.init()
        pygame.font.init()

    @classmethod
    def tearDownClass(cls):
        pygame.quit()

    def fejlec(self, v, jobb_foglalt=0):
        gui = FenyezoGUI()
        ScoreGUI._draw_service_header(gui, v, jobb_foglalt)
        return gui

    def legenda(self, v):
        gui = FenyezoGUI()
        ScoreGUI._draw_button_legend(gui, v)
        return gui


# ---------------------------------------------------------------- cim-lanc

class BreadcrumbTests(PygameTeszt):
    def lanc(self, kepernyo, **jellemzok):
        gui = FenyezoGUI()
        return ScoreGUI.service_breadcrumb(gui, vezerlo(kepernyo, **jellemzok))

    def test_the_main_screen_is_the_whole_chain(self):
        self.assertEqual(self.lanc("main"), ["SZERVIZ"])

    def test_a_submenu_shows_its_parent(self):
        self.assertEqual(self.lanc("input_test"),
                         ["SZERVIZ", "DIAGNOSZTIKA", "INPUT TESZT"])

    def test_the_deepest_screen_shows_every_level(self):
        self.assertEqual(
            self.lanc("wifi_add_psk"),
            ["SZERVIZ", "RENDSZER", "HALOZAT", "LATHATO HALOZATOK",
             "JELSZO"])

    def test_the_confirmation_is_placed_where_it_was_asked_from(self):
        # A megerosites barhonnan johet; ha a fomenu lancat mutatna, a
        # piros gomb celja hamisan latszodna.
        self.assertEqual(
            self.lanc("confirm", confirm_back="wifi_profile"),
            ["SZERVIZ", "RENDSZER", "HALOZAT", "MUVELETEK",
             "MEGEROSITES"])

    def test_a_confirmation_without_a_caller_still_has_a_chain(self):
        self.assertEqual(self.lanc("confirm", confirm_back=""),
                         ["SZERVIZ", "MEGEROSITES"])

    def test_every_screen_reaches_the_main_menu(self):
        # Ha egy kepernyo kiesik a szulo-lancbol, a fejlece hazudni fog:
        # ugy nezne ki, mintha a fomenu lenne.
        for kepernyo in ScoreGUI.SERVICE_TITLES:
            if kepernyo == "confirm":
                continue
            lanc = self.lanc(kepernyo)
            self.assertEqual(lanc[0], "SZERVIZ",
                             "%s nem a fomenubol nyilik: %r"
                             % (kepernyo, lanc))
            self.assertEqual(lanc[-1], ScoreGUI.SERVICE_TITLES[kepernyo])

    def test_a_cycle_in_the_parents_cannot_hang_the_machine(self):
        # Vedohalo: egy elgepelt szulo-bejegyzes vegtelen ciklus lenne, es
        # a gep a rajzolasnal fagyna meg - a cellaban, menu nelkul.
        gui = FenyezoGUI()
        gui.SERVICE_PARENT = dict(ScoreGUI.SERVICE_PARENT)
        gui.SERVICE_PARENT["wifi"] = "wifi_scan"
        gui.SERVICE_PARENT["wifi_scan"] = "wifi"
        lanc = ScoreGUI.service_breadcrumb(gui, vezerlo("wifi_scan"))
        self.assertEqual(lanc[-1], "LATHATO HALOZATOK")


class HeaderDrawTests(PygameTeszt):
    def test_the_current_screen_is_the_bright_one(self):
        kiirt = self.fejlec(vezerlo("input_test")).kiirt()
        szovegek = [sz for sz, _szin, _r in kiirt]
        self.assertIn("INPUT TESZT", szovegek)
        szinek = dict((sz, szin) for sz, szin, _r in kiirt)
        self.assertEqual(szinek["INPUT TESZT"], (255, 255, 255))
        self.assertLess(sum(szinek["SZERVIZ"]), sum(szinek["INPUT TESZT"]))

    def test_the_levels_are_separated_and_do_not_overlap(self):
        kiirt = self.fejlec(vezerlo("wifi_scan")).kiirt()
        self.assertIn(">", [sz for sz, _szin, _r in kiirt])
        teglalapok = sorted((r.left, r) for _sz, _szin, r in kiirt)
        for (_x1, r1), (_x2, r2) in zip(teglalapok, teglalapok[1:]):
            self.assertLessEqual(r1.right, r2.left + 1,
                                 "a fejlec elemei egymasra irnak")

    def test_the_header_stays_above_the_list(self):
        # A lista 80-tol indul: a fejlec nem erhet bele.
        for kepernyo in ScoreGUI.SERVICE_TITLES:
            for _sz, _szin, r in self.fejlec(vezerlo(kepernyo)).kiirt():
                self.assertLessEqual(r.bottom, ScoreGUI.LIST_TOP_Y - 20,
                                     "%s fejlece a listaba er" % kepernyo)

    def test_no_header_runs_off_the_screen(self):
        for kepernyo in ScoreGUI.SERVICE_TITLES:
            gui = self.fejlec(vezerlo(kepernyo, confirm_back="wifi_add_psk"))
            for sz, _szin, r in gui.kiirt():
                self.assertLessEqual(
                    r.right, ScoreGUI.SCREEN_W - 10,
                    "%s fejlecebol kifut a %r (jobb szel %d)"
                    % (kepernyo, sz, r.right))

    def test_a_long_chain_drops_its_front_not_its_end(self):
        # A legmelyebb lanc + a visszaszamlalasnak foglalt hely: ilyenkor
        # rovidulnie KELL, de a jelenlegi kepernyo neve nem eshet le rola.
        gui = self.fejlec(vezerlo("wifi_add_psk"), jobb_foglalt=220)
        szovegek = [sz for sz, _szin, _r in gui.kiirt()]
        self.assertIn("JELSZO", szovegek)
        self.assertIn(ScoreGUI.HEADER_TRUNCATED, szovegek)
        self.assertNotIn("SZERVIZ", szovegek)
        for sz, _szin, r in gui.kiirt():
            self.assertLessEqual(r.right, ScoreGUI.SCREEN_W - 30 - 220 + 60,
                                 "a rovidites nem segitett: %r" % sz)

    def test_the_reserved_area_is_respected(self):
        # Ugyanaz a lanc, kevesebb hellyel: nem lehet szelesebb.
        szeles = self.fejlec(vezerlo("wifi_add_psk")).kiirt()
        szuk = self.fejlec(vezerlo("wifi_add_psk"), jobb_foglalt=260).kiirt()
        self.assertLess(max(r.right for _s, _c, r in szuk),
                        max(r.right for _s, _c, r in szeles))


# ----------------------------------------------------------- gomb-legenda

class LegendTextTests(unittest.TestCase):
    def cimkek(self, kepernyo, **jellemzok):
        return ServiceMenuController.button_legend(vezerlo(kepernyo,
                                                           **jellemzok))

    def test_the_main_menu_offers_exit_select_and_row(self):
        self.assertEqual(self.cimkek("main"),
                         ("KILEPES", "KIVALASZT", "SOR"))

    def test_a_submenu_says_back_instead_of_exit(self):
        # Ez a lenyeg: a piros gomb a fomenuben KILEP a menubol, lejjebb
        # viszont csak egy szintet lep vissza. Ha ugyanazt irna ki, az
        # ember vagy nem merne megnyomni, vagy veletlenul kilepne.
        self.assertEqual(self.cimkek("diagnostics")[0], "VISSZA")
        self.assertEqual(self.cimkek("main")[0], "KILEPES")

    def test_a_screen_without_a_green_action_greys_it_out(self):
        piros, zold, flipper = self.cimkek("version_info")
        self.assertEqual(piros, "VISSZA")
        self.assertIsNone(zold)
        self.assertIsNone(flipper)

    def test_the_confirmation_names_the_two_outcomes(self):
        self.assertEqual(self.cimkek("confirm"),
                         ("MEGSE", "MEGEROSIT", "VALASZT"))

    def test_an_action_row_renames_the_green_button(self):
        # A hiscore listan a zold gomb a kurzor alatti nevet torli, az
        # utolso soron viszont az EGESZ tablat. Ugyanaz a felirat ott
        # egyenesen megtevesztes lenne.
        class Babu(object):
            scores = [("AAA", 1), ("BBB", 2)]

        v = vezerlo("hiscore_edit", score_manager=Babu())
        v.cursor = 0
        self.assertEqual(ServiceMenuController.button_legend(v)[1], "TORLES")
        v.cursor = 2
        piros, zold, flipper = ServiceMenuController.button_legend(v)
        self.assertEqual(zold, "TELJES TABLA TORLESE")
        # Az akcio-soron a flipper szandekosan nem allit erteket.
        self.assertIsNone(flipper)

    def test_the_text_wheel_names_what_the_green_button_will_type(self):
        v = vezerlo("wifi_add_ssid")
        v.text_entry = TextEntryController()
        v.text_entry.reset(max_length=32)
        piros, zold, flipper = ServiceMenuController.button_legend(v)
        self.assertEqual(piros, "MEGSE")
        self.assertEqual(zold, "A")
        self.assertEqual(flipper, "KEREK")
        v.text_entry.move(1)
        self.assertEqual(ServiceMenuController.button_legend(v)[1], "B")

    def test_the_wheel_names_the_special_tokens_too(self):
        v = vezerlo("thanks_add_input")
        v.text_entry = TextEntryController()
        v.text_entry.reset(max_length=24, symbols=False)
        v.text_entry.index = len(v.text_entry.wheel) - 1
        self.assertEqual(ServiceMenuController.button_legend(v)[1], "KESZ")

    def test_the_gui_update_green_button_follows_the_worker(self):
        class Munkas(object):
            def __init__(self, done, success):
                self.done = done
                self.success = success

        v = vezerlo("gui_update", gui_update_worker=None)
        self.assertEqual(ServiceMenuController.button_legend(v)[1],
                         "FRISSITES")
        v.gui_update_worker = Munkas(False, False)
        self.assertIsNone(ServiceMenuController.button_legend(v)[1])
        v.gui_update_worker = Munkas(True, True)
        self.assertEqual(ServiceMenuController.button_legend(v)[1],
                         "GUI UJRAINDITAS")

    def test_every_screen_has_a_legend(self):
        # Egy kepernyo sem maradhat le: ott az ember nem tudna, mit tesz
        # a negy gomb.
        from score_gui import ScoreGUI as SG
        for kepernyo in SG.SERVICE_TITLES:
            cimkek = self.cimkek(kepernyo)
            self.assertEqual(len(cimkek), 3, kepernyo)
            self.assertTrue(cimkek[0],
                            "%s: a piros gombnak mindig van dolga" % kepernyo)
            self.assertIn(kepernyo, ServiceMenuController.BUTTON_LEGEND,
                          "%s nincs a legenda-tablaban" % kepernyo)


class LegendDrawTests(PygameTeszt):
    def test_a_missing_function_is_drawn_dim(self):
        kiirt = self.legenda(vezerlo("version_info")).kiirt()
        szovegek = [sz for sz, _szin, _r in kiirt]
        self.assertIn("VISSZA", szovegek)
        szinek = dict((sz, szin) for sz, szin, _r in kiirt)
        self.assertEqual(szinek["VISSZA"], ScoreGUI.LEGEND_RED)
        # A ket funkcio nelkuli gomb egy-egy halvany gondolatjel.
        self.assertEqual(szovegek.count("-"), 2)
        for sz, szin, _r in kiirt:
            if sz == "-":
                self.assertEqual(szin, ScoreGUI.LEGEND_DIM)

    def test_the_cabinet_sees_actions_not_keys(self):
        # A gep elott nincs Esc es nincs Enter.
        kiirt = self.legenda(vezerlo("main", last_input_was_cabinet=True))
        szovegek = [sz for sz, _szin, _r in kiirt.kiirt()]
        self.assertEqual(szovegek[:3], ["KILEPES", "KIVALASZT", "SOR"])
        for sz in szovegek:
            self.assertNotIn("Esc", sz)
            self.assertNotIn("Enter", sz)

    def test_the_keyboard_gets_the_key_names(self):
        kiirt = self.legenda(vezerlo("main", last_input_was_cabinet=False))
        szovegek = [sz for sz, _szin, _r in kiirt.kiirt()]
        self.assertIn("Esc: KILEPES", szovegek)
        self.assertIn("Enter: KIVALASZT", szovegek)
        self.assertIn("Bal/Jobb: SOR", szovegek)

    def test_no_legend_runs_off_the_screen(self):
        # 640 px-be harom feliratnak kell beferni, a leghosszabbakkal is.
        from score_gui import ScoreGUI as SG
        for kepernyo in SG.SERVICE_TITLES:
            for kabinet in (True, False):
                v = vezerlo(kepernyo, last_input_was_cabinet=kabinet)
                for sz, _szin, r in self.legenda(v).kiirt():
                    self.assertLessEqual(
                        r.right, SG.SCREEN_W - 4,
                        "%s legendajabol kifut a %r (kabinet=%s, jobb=%d)"
                        % (kepernyo, sz, kabinet, r.right))

    def test_the_legend_stays_on_its_own_row(self):
        kiirt = self.legenda(vezerlo("main")).kiirt()
        for sz, _szin, r in kiirt:
            self.assertGreater(r.top, ScoreGUI.SCREEN_H - 40,
                               "%r nem a legenda-savban van" % sz)
            self.assertLessEqual(r.bottom, ScoreGUI.SCREEN_H - 1,
                                 "%r kifut a kepernyo aljan" % sz)

    def test_the_labels_do_not_overlap_each_other(self):
        kiirt = self.legenda(vezerlo("light_test")).kiirt()
        teglalapok = sorted((r.left, r, sz) for sz, _szin, r in kiirt)
        for (_x1, r1, sz1), (_x2, r2, sz2) in zip(teglalapok,
                                                  teglalapok[1:]):
            self.assertLessEqual(r1.right, r2.left,
                                 "a %r es a %r legenda egymasra ir"
                                 % (sz1, sz2))


# ------------------------------------------------------- tetlensegi kilepes

class IdleTimeoutTests(unittest.TestCase):
    def menu(self, **jellemzok):
        v = vezerlo("main", **jellemzok)
        v.last_input_at = 1000.0
        return v

    def test_the_menu_stays_while_it_is_being_used(self):
        v = self.menu()
        ServiceMenuController._service_idle_exit(v, 1000.0 + 10.0)
        self.assertFalse(v.should_exit)

    def test_the_menu_returns_to_the_game_after_four_minutes(self):
        # Eddig nem volt ilyen: a menuben hagyott gep nem jatszhato, es a
        # nyito kepernyo helyett egy szerviz lista all rajta.
        v = self.menu()
        v.sounds = None
        ServiceMenuController._service_idle_exit(
            v, 1000.0 + ServiceMenuController.IDLE_EXIT_SEC)
        self.assertTrue(v.should_exit)

    def test_a_fresh_menu_without_any_input_never_times_out(self):
        # last_input_at = 0.0 azt jelenti, hogy meg nem nyult hozza senki.
        v = vezerlo("main")
        ServiceMenuController._service_idle_exit(v, 1e9)
        self.assertFalse(v.should_exit)

    def test_the_sound_device_is_released_before_leaving(self):
        # Kilepeskor a jatek vagy az mpv veszi at a hangot: ha a mixer
        # fogva tartja az eszkozt, a video elnemul.
        class Hang(object):
            def __init__(self):
                self.elengedve = False

            def release(self):
                self.elengedve = True

        v = self.menu()
        v.sounds = Hang()
        ServiceMenuController._service_idle_exit(v, 1e9)
        self.assertTrue(v.should_exit)
        self.assertTrue(v.sounds.elengedve)

    def test_a_running_job_keeps_the_menu_open(self):
        class Munkas(object):
            done = False
            success = False

        v = self.menu(gui_update_worker=Munkas())
        ServiceMenuController._service_idle_exit(v, 1e9)
        self.assertFalse(v.should_exit)

    def test_the_clock_restarts_while_a_job_runs(self):
        # Kulonben a munka vegen AZONNAL kiugrana, pont amikor az ember az
        # eredmenyt akarja elolvasni.
        class Munkas(object):
            done = False
            success = False

        v = self.menu(gui_update_worker=Munkas())
        ServiceMenuController._service_idle_exit(v, 1e9)
        self.assertEqual(v.last_input_at, 1e9)

    def test_an_unsaved_threshold_keeps_the_menu_open(self):
        v = self.menu(analog_dirty=True)
        self.assertTrue(ServiceMenuController.idle_hold_reason(v))
        ServiceMenuController._service_idle_exit(v, 1e9)
        self.assertFalse(v.should_exit)

    def test_half_typed_text_keeps_the_menu_open(self):
        v = vezerlo("wifi_add_psk")
        v.last_input_at = 1000.0
        v.text_entry = TextEntryController()
        v.text_entry.reset(max_length=63)
        v.text_entry.type_char("A")
        self.assertTrue(ServiceMenuController.idle_hold_reason(v))
        ServiceMenuController._service_idle_exit(v, 1e9)
        self.assertFalse(v.should_exit)

    def test_an_empty_text_screen_does_time_out(self):
        v = vezerlo("wifi_add_psk")
        v.last_input_at = 1000.0
        v.sounds = None
        v.text_entry = TextEntryController()
        v.text_entry.reset(max_length=63)
        self.assertEqual(ServiceMenuController.idle_hold_reason(v), "")
        ServiceMenuController._service_idle_exit(v, 1e9)
        self.assertTrue(v.should_exit)

    def test_a_wifi_job_keeps_the_menu_open(self):
        v = self.menu(wifi_busy_label="Kapcsolodas...")
        ServiceMenuController._service_idle_exit(v, 1e9)
        self.assertFalse(v.should_exit)

    def test_an_upload_keeps_the_menu_open(self):
        class Szal(object):
            def is_alive(self):
                return True

        v = self.menu(_upload_thread=Szal())
        ServiceMenuController._service_idle_exit(v, 1e9)
        self.assertFalse(v.should_exit)

    def test_the_countdown_is_quiet_until_the_last_twenty_seconds(self):
        v = self.menu()
        self.assertIsNone(ServiceMenuController.idle_seconds_left(v, 1000.0))
        kozel = 1000.0 + ServiceMenuController.IDLE_EXIT_SEC - 5.0
        self.assertAlmostEqual(
            ServiceMenuController.idle_seconds_left(v, kozel), 5.0)

    def test_the_countdown_is_quiet_while_something_is_held(self):
        v = self.menu(wifi_busy_label="Szken...")
        kozel = 1000.0 + ServiceMenuController.IDLE_EXIT_SEC - 5.0
        self.assertIsNone(ServiceMenuController.idle_seconds_left(v, kozel))


class CountdownDrawTests(PygameTeszt):
    def rajzol(self, v):
        gui = FenyezoGUI()
        szeles = ScoreGUI._draw_idle_countdown(gui, v)
        return gui, szeles

    def test_nothing_is_drawn_outside_the_warning_window(self):
        v = vezerlo("main", last_input_at=0.0)
        gui, szeles = self.rajzol(v)
        self.assertEqual(szeles, 0)
        self.assertEqual(gui.kiirt(), [])

    def test_the_remaining_seconds_are_shown(self):
        class Babu(object):
            @staticmethod
            def idle_seconds_left():
                return 7.4

        gui, szeles = self.rajzol(Babu())
        szovegek = [sz for sz, _szin, _r in gui.kiirt()]
        self.assertEqual(len(szovegek), 1)
        self.assertIn("7", szovegek[0])
        self.assertGreater(szeles, 0)

    def test_the_countdown_sits_in_the_top_right_corner(self):
        # NEM a hint-sorba: ott a leghosszabb segitsegsor szele mar
        # 600 px-nel van, a ketto egymasra irna.
        class Babu(object):
            @staticmethod
            def idle_seconds_left():
                return 3.0

        gui, _szeles = self.rajzol(Babu())
        (_sz, _szin, r), = gui.kiirt()
        self.assertLessEqual(r.right, ScoreGUI.SCREEN_W - 20)
        self.assertGreater(r.left, ScoreGUI.SCREEN_W // 2)
        self.assertLess(r.bottom, ScoreGUI.LIST_TOP_Y - 20)

    def test_the_reported_width_covers_the_text(self):
        class Babu(object):
            @staticmethod
            def idle_seconds_left():
                return 12.0

        gui, szeles = self.rajzol(Babu())
        (_sz, _szin, r), = gui.kiirt()
        self.assertGreaterEqual(szeles, r.width)

    def test_the_countdown_never_shows_a_negative_number(self):
        class Babu(object):
            @staticmethod
            def idle_seconds_left():
                return -3.0

        gui, _szeles = self.rajzol(Babu())
        (szoveg, _szin, _r), = gui.kiirt()
        self.assertNotIn("-", szoveg)


class WholeScreenTests(PygameTeszt):
    """A teljes kepernyo: a fejlec, a lista, a hint, a legenda es a
    visszaszamlalas egyszerre - ez az, amit a gepen latni."""

    # A particle szerkeszto elo reszecske-elonezetet rajzol, ahhoz a teljes
    # ScoreGUI kell (textura-cache, burst-allapot); ezt a ket vegigsoprest
    # kihagyja. A legendajat es a cim-lancat a tobbi teszt fedi.
    NEM_BABUZHATO = frozenset(("particle_editor",))

    def rajzol(self, v):
        gui = FenyezoGUI()
        ScoreGUI.render_service_menu(gui, v)
        return gui

    def teljes_menu(self, kepernyo="main"):
        v = vezerlo(kepernyo)
        if kepernyo in ServiceMenuController.TEXT_ENTRY_SCREENS:
            v.text_entry = TextEntryController()
            v.text_entry.reset(max_length=24)
        return v

    def minden_kepernyo(self):
        for kepernyo in ScoreGUI.SERVICE_TITLES:
            if kepernyo in self.NEM_BABUZHATO:
                continue
            yield kepernyo, self.teljes_menu(kepernyo)

    def test_the_header_and_the_legend_are_both_drawn(self):
        gui = self.rajzol(self.teljes_menu("diagnostics"))
        szovegek = [sz for sz, _szin, _r in gui.kiirt()]
        self.assertIn("Diagnosztika", szovegek)
        self.assertIn("Szervizmenü", szovegek)
        self.assertIn("VISSZA", szovegek)
        self.assertIn("KIVALASZT", szovegek)

    def test_a_long_wifi_name_stays_between_the_title_and_arduino(self):
        controller = self.teljes_menu("diagnostics")
        controller.network_status = {
            "state": "connected", "ssid": "TrumanDevices" * 4, "signal": "83",
        }
        rendered = self.rajzol(controller).kiirt()
        title = next(rect for text, _, rect in rendered if text == "Szervizmenü")
        name, network = next((text, rect) for text, _, rect in rendered
                             if text.startswith("TrumanDevices"))
        arduino = next(rect for text, _, rect in rendered if text.startswith("Mega"))
        self.assertTrue(name.endswith("…"))
        self.assertLess(title.right, network.left)
        self.assertLess(network.right, arduino.left)
        uno = next(rect for text, _, rect in rendered if text.startswith("Uno"))
        self.assertLessEqual(arduino.bottom, uno.top)
        self.assertIn("Csatlakozva", [text for text, _, _ in rendered])

    def test_no_hint_recites_the_buttons_any_more(self):
        """A sugo-sor nem mondhatja fel megegyszer a gombokat.

        A hiscore listan a sugo "Zold: torles"-t irt, az utolso soron
        viszont a zold gomb az EGESZ tablat torli: a ket sor ellentmondott
        egymasnak. A gombokrol mostantol a legenda beszel, soronkent - a
        sugo csak azt mondja, amit a legenda nem tud.
        """
        for kepernyo, v in self.minden_kepernyo():
            gui = self.rajzol(v)
            sugo = [sz for sz, _szin, r in gui.kiirt()
                    if r.top == ScoreGUI.SCREEN_H - 52]
            for szoveg in sugo:
                for tilos in ("Zold:", "Piros:", "Fel/Le:", "Bal/Jobb:",
                              "Enter:", "Esc:"):
                    self.assertNotIn(
                        tilos, szoveg,
                        "%s sugoja megegyszer felmondja a gombokat: %r"
                        % (kepernyo, szoveg))

    def test_every_screen_can_be_drawn_at_all(self):
        # Olcso, de sokat er: egy hianyzo attributum a gepen fekete
        # kepernyot jelentene, pont a szerviz menuben.
        for kepernyo, v in self.minden_kepernyo():
            gui = self.rajzol(v)
            self.assertTrue(gui.kiirt(), "%s ures" % kepernyo)

    def test_the_countdown_does_not_collide_with_the_header(self):
        v = self.teljes_menu("wifi_add_psk")
        v.text_entry = TextEntryController()
        v.text_entry.reset(max_length=63, masked=True)
        v.last_input_at = 1000.0
        ido = 1000.0 + ServiceMenuController.IDLE_EXIT_SEC - 3.0
        v.idle_seconds_left = lambda: ServiceMenuController.idle_seconds_left(
            v, ido)
        gui = self.rajzol(v)
        fejlec = [(sz, r) for sz, _szin, r in gui.kiirt()
                  if r.bottom <= ScoreGUI.LIST_TOP_Y - 20]
        self.assertTrue(any("Visszateres" in sz for sz, _r in fejlec))
        self.assertTrue(any(sz == "JELSZO" for sz, _r in fejlec))
        rendezve = sorted((r.left, r, sz) for sz, r in fejlec)
        for (_x1, r1, sz1), (_x2, r2, sz2) in zip(rendezve, rendezve[1:]):
            self.assertLessEqual(r1.right, r2.left + 1,
                                 "a %r es a %r egymasra ir a fejlecben"
                                 % (sz1, sz2))


if __name__ == "__main__":
    unittest.main()
