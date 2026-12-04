"""A szervizmenu WiFi kepernyoinek viselkedese - igazi halozat nelkul.

A ServiceMenuController-t object.__new__-val keltjuk eletre, ahogy a tobbi
menuteszt is teszi: a teljes __init__ pygame-ablakot es firmware-kapcsolatot
kerne. A WifiManager helyere egy naplozo duplikat kerul, a WifiWorker helyere
pedig egy szinkron valtozat, igy a hatterszal nem tesz nemdeterminisztikussa
a teszteket.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import pygame

from service_menu import ServiceMenuController
from text_entry import TextEntryController


class FakeEvent(object):
    def __init__(self, key, unicode="", cabinet=False):
        self.key = key
        self.unicode = unicode
        self.cabinet = cabinet


class FakeWifi(object):
    """Minden hivast feljegyez, es az elore beallitott valaszt adja."""

    def __init__(self):
        self.calls = []
        self.status_value = ({"kapcsolat": "otthon"}, "")
        self.profiles_value = ([], "")
        self.scan_value = ([], "")
        self.result = (True, "")

    def status(self):
        self.calls.append(("status",))
        return self.status_value

    def profiles(self):
        self.calls.append(("profiles",))
        return self.profiles_value

    def scan(self):
        self.calls.append(("scan",))
        return self.scan_value

    def connect(self, nev):
        self.calls.append(("connect", nev))
        return self.result

    def prefer(self, nev):
        self.calls.append(("prefer", nev))
        return self.result

    def unprefer(self, nev):
        self.calls.append(("unprefer", nev))
        return self.result

    def add(self, ssid, jelszo):
        self.calls.append(("add", ssid, jelszo))
        return self.result

    def forget(self, nev):
        self.calls.append(("forget", nev))
        return self.result


class SyncWorker(object):
    """A munkat azonnal lefuttatja, az eredmenyt a poll() adja vissza egyszer."""

    def __init__(self):
        self.started = []
        self.pending = None
        self.busy = False

    def start(self, cimke, fuggveny):
        if self.busy:
            return False
        self.started.append(cimke)
        try:
            self.pending = (fuggveny(), "")
        except Exception as exc:  # pragma: no cover
            self.pending = (None, str(exc))
        return True

    def poll(self):
        eredmeny = self.pending
        self.pending = None
        return eredmeny


def menu(profiles=None, networks=None):
    vezerlo = object.__new__(ServiceMenuController)
    vezerlo.screen = "wifi"
    vezerlo.cursor = 0
    vezerlo.status_message = ""
    vezerlo.should_exit = False
    vezerlo.wifi = FakeWifi()
    vezerlo.wifi_worker = SyncWorker()
    vezerlo.wifi_status = {}
    vezerlo.wifi_profiles = list(profiles or [])
    vezerlo.wifi_networks = list(networks or [])
    vezerlo.wifi_error = ""
    vezerlo.wifi_busy_label = ""
    vezerlo.wifi_add_ssid = ""
    vezerlo.wifi_add_psk = ""
    vezerlo._wifi_forget_confirm_until = 0.0
    # A kerek rampajat a menu maga keszili el elso hasznalatkor.
    vezerlo.text_entry = TextEntryController()
    return vezerlo


def kerek_pozicio(vezerlo, karakter):
    """A kerek indexe egy adott karakterre - a teszt ne a kerek belso
    sorrendjere epuljen."""
    for i, (fajta, ertek) in enumerate(vezerlo.text_entry.wheel):
        if fajta == "char" and ertek == karakter:
            return i
    raise AssertionError("nincs ilyen karakter a kerekben: %r" % karakter)


def kerek_token(vezerlo, fajta):
    for i, (f, _ertek) in enumerate(vezerlo.text_entry.wheel):
        if f == fajta:
            return i
    raise AssertionError("nincs ilyen token a kerekben: %r" % fajta)


def gombbal_beir(vezerlo, szoveg):
    """Szoveg beirasa CSAK a kabinet negy gombjaval (zold = kijelolt token)."""
    for ch in szoveg:
        vezerlo.text_entry.upper = not ch.islower()
        vezerlo.text_entry.index = kerek_pozicio(vezerlo, ch.upper())
        vezerlo.handle_pygame_events(
            [FakeEvent(pygame.K_RETURN, cabinet=True)])


def profil(nev, aktiv=False, prioritas=1, tartos=True, autoconnect=True):
    return {"nev": nev, "aktiv": aktiv, "prioritas": prioritas,
            "tartos": tartos, "autoconnect": autoconnect}


class WifiMenuEntryTests(unittest.TestCase):
    def test_diagnostics_menu_offers_the_wifi_screen(self):
        celok = [cel for cel, _cimke in ServiceMenuController.DIAGNOSTIC_ITEMS]
        self.assertIn("wifi", celok)

    def test_opening_the_screen_queries_status_and_profiles(self):
        vezerlo = menu()
        vezerlo.screen = "diagnostics"
        vezerlo._go_wifi()
        self.assertEqual(vezerlo.screen, "wifi")
        self.assertEqual(vezerlo.wifi.calls, [("status",), ("profiles",)])

    def test_item_list_puts_profiles_before_actions(self):
        vezerlo = menu([profil("otthon"), profil("hotspot")])
        fajtak = [fajta for fajta, _cimke, _adat in vezerlo.get_wifi_items()]
        self.assertEqual(fajtak, ["profile", "profile", "action", "action", "action"])

    def test_labels_mark_active_preferred_and_generated_profiles(self):
        vezerlo = menu([
            profil("otthon", aktiv=True, prioritas=200),
            profil("netplan-wlan0", tartos=False, autoconnect=False),
        ])
        elemek = vezerlo.get_wifi_items()
        self.assertIn("AKTIV", elemek[0][1])
        self.assertIn("PREFERALT", elemek[0][1])
        self.assertIn("nem tartos", elemek[1][1])
        self.assertIn("auto ki", elemek[1][1])

    def test_cursor_wraps_around_the_whole_list(self):
        vezerlo = menu([profil("otthon")])
        hossz = len(vezerlo.get_wifi_items())
        vezerlo._handle_wifi(FakeEvent(pygame.K_UP))
        self.assertEqual(vezerlo.cursor, hossz - 1)
        vezerlo._handle_wifi(FakeEvent(pygame.K_DOWN))
        self.assertEqual(vezerlo.cursor, 0)

    def test_escape_returns_to_the_diagnostics_menu(self):
        vezerlo = menu()
        vezerlo._go_diagnostics = lambda: setattr(vezerlo, "screen", "diagnostics")
        vezerlo._handle_wifi(FakeEvent(pygame.K_ESCAPE))
        self.assertEqual(vezerlo.screen, "diagnostics")


class WifiConnectTests(unittest.TestCase):
    def test_enter_connects_to_the_selected_profile(self):
        vezerlo = menu([profil("hotspot")])
        vezerlo._handle_wifi(FakeEvent(pygame.K_RETURN))
        self.assertIn(("connect", "hotspot"), vezerlo.wifi.calls)

    def test_enter_on_the_active_profile_does_not_reconnect(self):
        vezerlo = menu([profil("otthon", aktiv=True)])
        vezerlo._handle_wifi(FakeEvent(pygame.K_RETURN))
        self.assertNotIn(("connect", "otthon"), vezerlo.wifi.calls)
        self.assertIn("Mar ezen", vezerlo.status_message)

    def test_a_second_operation_is_refused_while_one_runs(self):
        vezerlo = menu([profil("hotspot")])
        vezerlo.wifi_worker.busy = True
        vezerlo.wifi_busy_label = "Halozatok keresese"
        vezerlo._handle_wifi(FakeEvent(pygame.K_RETURN))
        self.assertEqual(vezerlo.wifi.calls, [])
        self.assertIn("Mar fut", vezerlo.status_message)

    def test_a_successful_connect_reports_and_refreshes(self):
        vezerlo = menu([profil("hotspot")])
        vezerlo._handle_wifi(FakeEvent(pygame.K_RETURN))
        vezerlo._poll_wifi()
        self.assertEqual(vezerlo.status_message, "Kapcsolodva: hotspot")
        self.assertIn(("status",), vezerlo.wifi.calls)

    def test_an_error_from_the_helper_lands_on_the_screen(self):
        vezerlo = menu([profil("hotspot")])
        vezerlo.wifi.result = (False, "A kapcsolodas nem sikerult.")
        vezerlo._handle_wifi(FakeEvent(pygame.K_RETURN))
        vezerlo._poll_wifi()
        self.assertEqual(vezerlo.wifi_error, "A kapcsolodas nem sikerult.")
        self.assertEqual(vezerlo.status_message, "")

    def test_poll_without_a_worker_is_harmless(self):
        vezerlo = menu()
        vezerlo.wifi_worker = None
        vezerlo._poll_wifi()

    def test_poll_keeps_the_cursor_inside_the_shortened_list(self):
        vezerlo = menu([profil("a"), profil("b"), profil("c")])
        vezerlo.cursor = len(vezerlo.get_wifi_items()) - 1
        vezerlo.wifi.profiles_value = ([profil("a")], "")
        vezerlo._wifi_refresh()
        vezerlo._poll_wifi()
        self.assertLess(vezerlo.cursor, len(vezerlo.get_wifi_items()))


class WifiPreferTests(unittest.TestCase):
    def test_p_marks_an_ordinary_profile_as_preferred(self):
        vezerlo = menu([profil("hotspot", prioritas=1)])
        vezerlo._handle_wifi(FakeEvent(pygame.K_p))
        self.assertIn(("prefer", "hotspot"), vezerlo.wifi.calls)

    def test_p_clears_the_mark_on_an_already_preferred_profile(self):
        vezerlo = menu([profil("hotspot", prioritas=200)])
        vezerlo._handle_wifi(FakeEvent(pygame.K_p))
        self.assertIn(("unprefer", "hotspot"), vezerlo.wifi.calls)

    def test_a_generated_profile_cannot_be_preferred(self):
        vezerlo = menu([profil("netplan-wlan0", tartos=False)])
        vezerlo._handle_wifi(FakeEvent(pygame.K_p))
        self.assertEqual(vezerlo.wifi.calls, [])
        self.assertIn("netplan", vezerlo.status_message)

    def test_p_on_an_action_row_does_nothing(self):
        vezerlo = menu()
        vezerlo._handle_wifi(FakeEvent(pygame.K_p))
        self.assertEqual(vezerlo.wifi.calls, [])


class WifiForgetTests(unittest.TestCase):
    def test_the_first_press_only_asks_for_confirmation(self):
        vezerlo = menu([profil("hotspot")])
        vezerlo._handle_wifi(FakeEvent(pygame.K_DELETE))
        self.assertEqual(vezerlo.wifi.calls, [])
        self.assertIn("Biztos", vezerlo.status_message)

    def test_the_second_press_deletes_the_profile(self):
        vezerlo = menu([profil("hotspot")])
        vezerlo._handle_wifi(FakeEvent(pygame.K_DELETE))
        vezerlo._handle_wifi(FakeEvent(pygame.K_DELETE))
        self.assertIn(("forget", "hotspot"), vezerlo.wifi.calls)

    def test_the_confirmation_expires(self):
        vezerlo = menu([profil("hotspot")])
        vezerlo._handle_wifi(FakeEvent(pygame.K_DELETE))
        vezerlo._wifi_forget_confirm_until = 0.0
        vezerlo._handle_wifi(FakeEvent(pygame.K_DELETE))
        self.assertEqual(vezerlo.wifi.calls, [])

    def test_the_active_profile_is_never_deleted(self):
        vezerlo = menu([profil("otthon", aktiv=True)])
        vezerlo._handle_wifi(FakeEvent(pygame.K_DELETE))
        vezerlo._handle_wifi(FakeEvent(pygame.K_DELETE))
        self.assertEqual(vezerlo.wifi.calls, [])
        self.assertIn("eppen hasznalt", vezerlo.status_message)

    def test_a_generated_profile_is_never_deleted(self):
        vezerlo = menu([profil("netplan-wlan0", tartos=False)])
        vezerlo._handle_wifi(FakeEvent(pygame.K_DELETE))
        vezerlo._handle_wifi(FakeEvent(pygame.K_DELETE))
        self.assertEqual(vezerlo.wifi.calls, [])


class WifiScanTests(unittest.TestCase):
    def test_the_scan_action_opens_the_scan_screen(self):
        vezerlo = menu()
        vezerlo.cursor = len(vezerlo.wifi_profiles)  # elso muvelet: "scan"
        vezerlo._handle_wifi(FakeEvent(pygame.K_RETURN))
        self.assertEqual(vezerlo.screen, "wifi_scan")
        self.assertIn(("scan",), vezerlo.wifi.calls)

    def test_the_found_networks_reach_the_screen(self):
        vezerlo = menu()
        vezerlo.wifi.scan_value = ([{"ssid": "hotspot", "jel": 70, "biztonsag": "WPA2"}], "")
        vezerlo.cursor = 0
        vezerlo._wifi_scan()
        vezerlo._poll_wifi()
        self.assertEqual(vezerlo.wifi_networks[0]["ssid"], "hotspot")

    def test_picking_a_network_prefills_the_ssid_and_asks_for_the_password(self):
        vezerlo = menu(networks=[{"ssid": "hotspot", "jel": 70, "biztonsag": "WPA2"}])
        vezerlo.screen = "wifi_scan"
        vezerlo._handle_wifi_scan(FakeEvent(pygame.K_RETURN))
        self.assertEqual(vezerlo.wifi_add_ssid, "hotspot")
        self.assertEqual(vezerlo.wifi_add_psk, "")
        self.assertEqual(vezerlo.screen, "wifi_add_psk")

    def test_enter_on_an_empty_scan_list_does_nothing(self):
        vezerlo = menu()
        vezerlo.screen = "wifi_scan"
        vezerlo._handle_wifi_scan(FakeEvent(pygame.K_RETURN))
        self.assertEqual(vezerlo.screen, "wifi_scan")

    def test_escape_returns_from_the_scan_screen(self):
        vezerlo = menu()
        vezerlo.screen = "wifi_scan"
        vezerlo._handle_wifi_scan(FakeEvent(pygame.K_ESCAPE))
        self.assertEqual(vezerlo.screen, "wifi")


class WifiAddTests(unittest.TestCase):
    def test_the_add_action_opens_an_empty_ssid_screen(self):
        vezerlo = menu()
        vezerlo.wifi_add_ssid = "maradek"
        vezerlo.cursor = 1  # masodik muvelet: "add"
        vezerlo._handle_wifi(FakeEvent(pygame.K_RETURN))
        self.assertEqual(vezerlo.screen, "wifi_add_ssid")
        self.assertEqual(vezerlo.wifi_add_ssid, "")

    def test_typing_builds_the_ssid_and_backspace_shortens_it(self):
        vezerlo = menu()
        vezerlo._begin_text_entry("wifi_add_ssid")
        for betu in "abc":
            vezerlo._handle_wifi_add_ssid(FakeEvent(pygame.K_a, betu))
        vezerlo._handle_wifi_add_ssid(FakeEvent(pygame.K_BACKSPACE))
        # A szoveg a szerkesztoben all, es csak az Enterre kerul at.
        self.assertEqual(vezerlo.text_entry.text, "ab")
        vezerlo._handle_wifi_add_ssid(FakeEvent(pygame.K_RETURN))
        self.assertEqual(vezerlo.wifi_add_ssid, "ab")

    def test_non_printable_keys_do_not_enter_the_ssid(self):
        vezerlo = menu()
        vezerlo._begin_text_entry("wifi_add_ssid")
        vezerlo._handle_wifi_add_ssid(FakeEvent(pygame.K_F5, ""))
        vezerlo._handle_wifi_add_ssid(FakeEvent(pygame.K_TAB, "\t"))
        self.assertEqual(vezerlo.text_entry.text, "")

    def test_the_ssid_length_is_capped_at_32(self):
        vezerlo = menu()
        vezerlo._begin_text_entry("wifi_add_ssid")
        for _ in range(40):
            vezerlo._handle_wifi_add_ssid(FakeEvent(pygame.K_a, "a"))
        self.assertEqual(len(vezerlo.text_entry.text), 32)

    def test_an_empty_ssid_is_refused(self):
        vezerlo = menu()
        vezerlo._begin_text_entry("wifi_add_ssid")
        vezerlo._handle_wifi_add_ssid(FakeEvent(pygame.K_RETURN))
        self.assertEqual(vezerlo.screen, "wifi_add_ssid")
        self.assertIn("SSID", vezerlo.status_message)
        # Az elutasitas utan a szerkesztes folytathato kell legyen.
        self.assertFalse(vezerlo.text_entry.done)

    def test_a_short_wpa_password_is_refused_before_nmcli_sees_it(self):
        vezerlo = menu()
        vezerlo.wifi_add_ssid = "hotspot"
        vezerlo.wifi_add_psk = "1234"
        vezerlo._wifi_add_network()
        self.assertEqual(vezerlo.wifi.calls, [])
        self.assertIn("8 karakter", vezerlo.status_message)

    def test_an_open_network_may_be_added_without_a_password(self):
        vezerlo = menu()
        vezerlo.wifi_add_ssid = "vendeg"
        vezerlo.wifi_add_psk = ""
        vezerlo._wifi_add_network()
        self.assertIn(("add", "vendeg", ""), vezerlo.wifi.calls)

    def test_adding_a_network_clears_the_password_and_returns_to_the_list(self):
        vezerlo = menu()
        vezerlo.wifi_add_ssid = "hotspot"
        vezerlo.wifi_add_psk = "123456789"
        vezerlo._wifi_add_network()
        self.assertIn(("add", "hotspot", "123456789"), vezerlo.wifi.calls)
        self.assertEqual(vezerlo.wifi_add_psk, "")
        self.assertEqual(vezerlo.screen, "wifi")

    def test_escape_from_the_password_screen_goes_back_to_the_ssid(self):
        vezerlo = menu()
        vezerlo.wifi_add_ssid = "hotspot"
        vezerlo._begin_text_entry("wifi_add_psk")
        vezerlo._handle_wifi_add_psk(FakeEvent(pygame.K_ESCAPE))
        self.assertEqual(vezerlo.screen, "wifi_add_ssid")
        # A mar beirt nevet ne kelljen ujra beirni.
        self.assertEqual(vezerlo.text_entry.text, "hotspot")


if __name__ == "__main__":
    unittest.main()
