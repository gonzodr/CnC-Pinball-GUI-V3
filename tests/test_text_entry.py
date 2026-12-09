"""Szovegbevitel a kabinet negy gombjaval.

Miert van ez a fajl: a Special Thanks nev es a WiFi SSID/jelszo korabban
CSAK billentyuzetrol volt beirhato (event.unicode), vagyis a gep elott
allva ezek a kepernyok zsakutcak voltak. A WiFi-nel ez a legfajobb: uj
halozat felvetelehez billentyuzetet kellett a gephez vinni, pont akkor,
amikor a halozat - es igy a tavoli eleres - nem mukodik.

A lenti tesztek tobbsege ezert KIZAROLAG a negy kabinet-gombot hasznalja
(handle_cabinet_input), nem billentyuzet-eventeket: igy a "a gepnel is
megy" allitas tenyleg le van fedve, nem csak a belso logika.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

import pygame

from press_ramp import PressRamp
from service_menu import ServiceMenuController
from text_entry import (KIND_CASE, KIND_CHAR, KIND_DEL, KIND_OK,
                        TextEntryController, build_wheel)

sys.path.insert(0, os.path.dirname(__file__))
from test_wifi_menu import FakeWifi, SyncWorker, menu, profil  # noqa: E402


class PressRampTests(unittest.TestCase):
    def ramp(self):
        return PressRamp(((3, 1), (6, 5), (None, 10)), 0.45)

    def test_the_first_presses_stay_fine_then_it_accelerates(self):
        # Az elso harom koppintas egyes lepes: kulonben nem lehet pontos
        # ertekre beallni. A gyorsitas csak a kitartott sorozatban indul.
        r = self.ramp()
        most = 100.0
        lepesek = []
        for _ in range(10):
            most += 0.1
            lepesek.append(r.step(-1, most))
        self.assertEqual(lepesek, [1, 1, 1, 5, 5, 5, 10, 10, 10, 10])

    def test_a_pause_returns_to_fine_steps(self):
        r = self.ramp()
        most = 100.0
        for _ in range(8):
            most += 0.1
            r.step(-1, most)
        most += 1.0  # hosszabb szunet, mint az ablak
        self.assertEqual(r.step(-1, most), 1)

    def test_changing_direction_returns_to_fine_steps(self):
        r = self.ramp()
        most = 100.0
        for _ in range(8):
            most += 0.1
            r.step(-1, most)
        most += 0.1
        self.assertEqual(r.step(+1, most), 1)

    def test_an_explicit_reset_returns_to_fine_steps(self):
        r = self.ramp()
        most = 100.0
        for _ in range(8):
            most += 0.1
            r.step(-1, most)
        r.reset()
        most += 0.1
        self.assertEqual(r.step(-1, most), 1)

    def test_an_empty_step_table_is_refused(self):
        # Ures tablaval a step() csendben hibas erteket adna.
        with self.assertRaises(ValueError):
            PressRamp((), 0.45)


class WheelTests(unittest.TestCase):
    def test_the_wheel_holds_everything_an_ssid_needs(self):
        kerek = build_wheel(symbols=True)
        karakterek = {ertek for fajta, ertek in kerek if fajta == KIND_CHAR}
        for ch in "ABCXYZ0189":
            self.assertIn(ch, karakterek)
        self.assertIn(" ", karakterek, "szokoz nelkul sok SSID beirhatatlan")
        self.assertIn("-", karakterek)
        fajtak = [fajta for fajta, _ in kerek]
        for kell in (KIND_CASE, KIND_DEL, KIND_OK):
            self.assertIn(kell, fajtak)

    def test_a_name_wheel_has_no_symbols_or_case_switch(self):
        # Egy Special Thanks nevhez nem kell sem '$', sem kisbetu - minden
        # extra token egy lepessel hosszabbitja a kereket.
        kerek = build_wheel(symbols=False)
        fajtak = [fajta for fajta, _ in kerek]
        self.assertNotIn(KIND_CASE, fajtak)
        karakterek = {ertek for fajta, ertek in kerek if fajta == KIND_CHAR}
        self.assertNotIn("$", karakterek)
        self.assertIn(" ", karakterek)

    def test_kesz_is_a_single_step_left_from_the_start(self):
        # A kerek koruljar; ez teszi egy koppintassal elerhetove a KESZ-t,
        # kulonben az egesz abc-t vegig kellene lepni hozza.
        t = TextEntryController()
        t.reset()
        self.assertEqual(t.selected(), (KIND_CHAR, "A"))
        t.move(-1)
        self.assertEqual(t.selected()[0], KIND_OK)
        t.move(-1)
        self.assertEqual(t.selected()[0], KIND_DEL)

    def test_the_visible_window_is_centred_and_wraps(self):
        t = TextEntryController()
        t.reset()
        ablak = t.visible(7)
        self.assertEqual(len(ablak), 7)
        self.assertTrue(ablak[3][1], "a kijelolt token nem kozepen all")
        # A kezdopozicio elotti felet a kerek vegerol kell hoznia.
        cimkek = [cimke for cimke, _ in ablak]
        self.assertIn("KESZ", cimkek)

    def test_the_window_never_asks_for_more_than_the_wheel(self):
        t = TextEntryController()
        t.reset()
        self.assertEqual(len(t.visible(500)), len(t.wheel))


class TextEntryLogicTests(unittest.TestCase):
    def entry(self, **kw):
        t = TextEntryController()
        t.reset(**kw)
        return t

    def pozicio(self, t, karakter):
        for i, (fajta, ertek) in enumerate(t.wheel):
            if fajta == KIND_CHAR and ertek == karakter:
                return i
        raise AssertionError("nincs a kerekben: %r" % karakter)

    def token(self, t, fajta):
        for i, (f, _e) in enumerate(t.wheel):
            if f == fajta:
                return i
        raise AssertionError("nincs ilyen token: %r" % fajta)

    def test_selecting_characters_builds_the_text(self):
        t = self.entry()
        for ch in "PINBALL":
            t.index = self.pozicio(t, ch)
            self.assertEqual(t.activate(), KIND_CHAR)
        self.assertEqual(t.text, "PINBALL")

    def test_the_case_switch_gives_lowercase(self):
        # WPA jelszo kis-nagybetu erzekeny: kisbetu nelkul a legtobb
        # otthoni jelszo beirhatatlan lenne.
        t = self.entry()
        t.index = self.token(t, KIND_CASE)
        t.activate()
        t.index = self.pozicio(t, "K")
        t.activate()
        self.assertEqual(t.text, "k")

    def test_del_removes_the_last_character(self):
        t = self.entry(text="ABC")
        t.index = self.token(t, KIND_DEL)
        self.assertEqual(t.activate(), KIND_DEL)
        self.assertEqual(t.text, "AB")

    def test_del_on_empty_text_does_not_break(self):
        t = self.entry()
        t.index = self.token(t, KIND_DEL)
        t.activate()
        self.assertEqual(t.text, "")

    def test_the_maximum_length_is_enforced_and_says_so(self):
        t = self.entry(max_length=3)
        for _ in range(5):
            t.index = self.pozicio(t, "A")
            t.activate()
        self.assertEqual(t.text, "AAA")
        self.assertIn("Tele", t.message)

    def test_a_password_is_masked_but_its_length_shows(self):
        t = self.entry(text="titkos", masked=True)
        self.assertEqual(t.display_text(), "******")
        t_nyilt = self.entry(text="titkos")
        self.assertEqual(t_nyilt.display_text(), "titkos")

    def test_finish_refuses_a_text_below_the_minimum(self):
        t = self.entry(min_length=2)
        t.type_char("A")
        self.assertEqual(t.finish(), "short")
        self.assertFalse(t.done)
        t.type_char("B")
        self.assertEqual(t.finish(), KIND_OK)
        self.assertTrue(t.done)

    def test_reopen_takes_back_the_finished_state(self):
        t = self.entry()
        t.finish()
        self.assertTrue(t.done)
        t.reopen()
        self.assertFalse(t.done)
        self.assertTrue(t.type_char("X"))

    def test_a_finished_entry_ignores_further_editing(self):
        t = self.entry(text="AB")
        t.finish()
        t.type_char("C")
        t.backspace()
        t.move(5)
        self.assertEqual(t.text, "AB")

    def test_reset_clears_the_previous_text(self):
        # Egy peldany szolgalja mindharom kepernyot: ha a reset nem torol,
        # az elozo jelszo bennemaradna a kovetkezo kepernyon.
        t = self.entry(text="elozo")
        t.reset()
        self.assertEqual(t.text, "")
        self.assertFalse(t.done)
        self.assertTrue(t.upper)


def kerek_pozicio(vezerlo, karakter):
    for i, (fajta, ertek) in enumerate(vezerlo.text_entry.wheel):
        if fajta == KIND_CHAR and ertek == karakter:
            return i
    raise AssertionError("nincs a kerekben: %r" % karakter)


def kerek_token(vezerlo, fajta):
    for i, (f, _e) in enumerate(vezerlo.text_entry.wheel):
        if f == fajta:
            return i
    raise AssertionError("nincs ilyen token: %r" % fajta)


def gombbal_beir(vezerlo, szoveg):
    """Szoveget ir be CSAK a negy kabinet-gombbal.

    A kerek allasat kozvetlenul allitjuk (ez a bal/jobb flipper dolga, amit
    kulon teszt fed), a karaktert viszont a VALODI zold gombbal valasztjuk
    ki - az a lenyeges ut, ami korabban nem letezett.
    """
    for ch in szoveg:
        entry = vezerlo.text_entry
        if hasattr(entry, "GROUPS"):
            group = next(group for group, chars in entry.GROUPS.items() if ch in chars)
            if entry.group != group:
                if entry.group is not None:
                    entry.index = kerek_token(vezerlo, "groups")
                    vezerlo.handle_cabinet_input("SERVICE_BACK")
                entry.index = list(entry.GROUPS).index(group)
                vezerlo.handle_cabinet_input("SERVICE_BACK")
            entry.index = kerek_pozicio(vezerlo, ch)
        else:
            entry.upper = not ch.islower()
            entry.index = kerek_pozicio(vezerlo, ch.upper())
        vezerlo.handle_cabinet_input("SERVICE_BACK")


def gombbal_kesz(vezerlo):
    vezerlo.text_entry.index = kerek_token(vezerlo, KIND_OK)
    vezerlo.handle_cabinet_input("SERVICE_BACK")


class CabinetTextEntryTests(unittest.TestCase):
    """A negy gombos ut vegig, kepernyorol kepernyore."""

    def test_the_flippers_turn_the_wheel_on_a_text_screen(self):
        # Ha a szoveges kepernyo kimaradna a vizszintes halmazbol, a
        # flipper fel/le navigaciot kuldene, es a kerek allna.
        vezerlo = menu()
        vezerlo._begin_text_entry("wifi_add_ssid")
        kezdo = vezerlo.text_entry.index
        vezerlo.handle_cabinet_input("SERVICE_RIGHT")
        self.assertNotEqual(vezerlo.text_entry.index, kezdo)
        vezerlo.handle_cabinet_input("SERVICE_LEFT")
        self.assertEqual(vezerlo.text_entry.index, kezdo)

    def test_every_text_screen_counts_as_horizontal(self):
        for kepernyo in ServiceMenuController.TEXT_ENTRY_SCREENS:
            self.assertTrue(
                ServiceMenuController.uses_horizontal_input(kepernyo),
                "%s-en a flipper nem forgatna a kereket" % kepernyo)

    def test_a_wifi_network_can_be_added_with_the_four_buttons_only(self):
        # Ez a fajl leglenyegesebb teszje: korabban ez a muvelet a
        # kabinetbol EGYALTALAN nem volt elvegezheto.
        vezerlo = menu()
        vezerlo.wifi.scan_value = ([{"ssid": "Kabinet", "jel": 70, "biztonsag": "WPA2"}], "")
        vezerlo.handle_cabinet_input("SERVICE_BACK")
        self.assertEqual(vezerlo.screen, "wifi_scan")
        vezerlo._poll_wifi()
        vezerlo.handle_cabinet_input("SERVICE_BACK")
        self.assertEqual(vezerlo.screen, "wifi_add_psk")
        self.assertEqual(vezerlo.wifi_add_ssid, "Kabinet")

        gombbal_beir(vezerlo, "titkos123")
        gombbal_kesz(vezerlo)
        self.assertIn(("join", "Kabinet", "titkos123", False), vezerlo.wifi.calls)
        vezerlo._poll_wifi()
        self.assertEqual(vezerlo.screen, "wifi")

    def test_a_lowercase_password_survives_the_cabinet_path(self):
        vezerlo = menu()
        vezerlo.wifi_add_ssid = "Fingos"
        vezerlo._begin_text_entry("wifi_add_psk")
        gombbal_beir(vezerlo, "aLmaFa12")
        gombbal_kesz(vezerlo)
        self.assertIn(("join", "Fingos", "aLmaFa12", False), vezerlo.wifi.calls)

    def test_a_short_password_keeps_the_screen_and_stays_editable(self):
        vezerlo = menu()
        vezerlo.wifi_add_ssid = "Fingos"
        vezerlo._begin_text_entry("wifi_add_psk")
        gombbal_beir(vezerlo, "1234")
        gombbal_kesz(vezerlo)
        self.assertEqual(vezerlo.screen, "wifi_add_psk")
        self.assertEqual(vezerlo.wifi.calls, [])
        self.assertIn("8 karakter", vezerlo.status_message)
        # A lenyeg: a szerkesztes folytathato, nem fagy be a kepernyo.
        self.assertFalse(vezerlo.text_entry.done)
        gombbal_beir(vezerlo, "5678")
        gombbal_kesz(vezerlo)
        self.assertIn(("join", "Fingos", "12345678", False), vezerlo.wifi.calls)

    def test_the_red_button_goes_one_level_back_not_out_of_the_menu(self):
        vezerlo = menu()
        vezerlo._begin_text_entry("wifi_add_ssid")
        vezerlo.handle_cabinet_input("SERVICE_CONFIRM")
        self.assertEqual(vezerlo.screen, "wifi_scan")
        self.assertFalse(vezerlo.should_exit)

    def test_the_wheel_accelerates_when_tapped_repeatedly(self):
        vezerlo = menu()
        vezerlo._begin_text_entry("wifi_add_ssid")
        kezdo = vezerlo.text_entry.index
        for _ in range(3):
            vezerlo.handle_cabinet_input("SERVICE_RIGHT")
        self.assertEqual(vezerlo.text_entry.index, kezdo + 3)
        # A negyedik koppintas mar nagyobbat lep.
        vezerlo.handle_cabinet_input("SERVICE_RIGHT")
        self.assertGreater(vezerlo.text_entry.index, kezdo + 4)

    def test_the_wheel_step_stays_well_under_a_wheel_turn(self):
        # 59 token mellett egy tul nagy lepes atlone a kerek hatodan, es a
        # betu megtalalasa lehetetlenne valna.
        legnagyobb = max(lepes for _hatar, lepes
                         in ServiceMenuController.WHEEL_ACCEL_STEPS)
        t = TextEntryController()
        t.reset()
        self.assertLess(legnagyobb, len(t.wheel) // 8)


class CabinetThanksTests(unittest.TestCase):
    def controller(self):
        vezerlo = menu()
        vezerlo.screen = "thanks_edit"
        vezerlo.cursor = 0
        vezerlo.thanks_manager = FakeThanks()
        return vezerlo

    def test_a_thanks_name_can_be_added_with_the_four_buttons_only(self):
        vezerlo = self.controller()
        vezerlo._begin_text_entry("thanks_add_input")
        gombbal_beir(vezerlo, "MARCELL")
        gombbal_kesz(vezerlo)
        self.assertEqual(vezerlo.thanks_manager.names, ["MARCELL"])
        self.assertEqual(vezerlo.screen, "thanks_edit")

    def test_an_empty_name_is_not_added(self):
        vezerlo = self.controller()
        vezerlo._begin_text_entry("thanks_add_input")
        gombbal_kesz(vezerlo)
        self.assertEqual(vezerlo.thanks_manager.names, [])
        self.assertEqual(vezerlo.screen, "thanks_edit")


class FakeThanks(object):
    def __init__(self):
        self.names = []

    def add(self, name):
        self.names.append(name)

    def remove_at(self, index):
        del self.names[index]


if __name__ == "__main__":
    unittest.main()
