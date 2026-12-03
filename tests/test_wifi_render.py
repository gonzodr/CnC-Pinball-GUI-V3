"""A WiFi kepernyok rajzolasa - kijelzo nelkul, babu GUI-objektummal.

A ScoreGUI teljes felepitese videot es firmware-kapcsolatot kerne, ezert a
render_service_menu-t kotetlen metoduskent hivjuk meg egy babun, igazi
pygame-felulettel. Igy kiderul, ha egy kepernyo olyan attributumot ker,
ami nincs, vagy ha a WiFi-agak nem a kepernyo-lancban ulnek: ezt kulonben
csak a kabinet gepen lehetne eszrevenni.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

import pygame

from score_gui import ScoreGUI

sys.path.insert(0, os.path.dirname(__file__))
from test_wifi_menu import menu, profil  # noqa: E402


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


class WifiRenderTests(unittest.TestCase):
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

    def test_the_wifi_screen_shows_the_status_and_the_profiles(self):
        vezerlo = menu([profil("otthon", aktiv=True, prioritas=200),
                        profil("hotspot-s23")])
        vezerlo.wifi_status = {"ssid": "Fingos 2.4", "signal": "97",
                               "ip": "192.168.1.37/24", "state": "connected",
                               "tailscale_ip": "100.91.181.10",
                               "tailscale_state": "100.91.181.10 pinball linux -"}
        gui = self.rajzol(vezerlo)
        szoveg = "\n".join(str(s) for s, _y, _k in gui.sorok)
        self.assertIn("Fingos 2.4", szoveg)
        self.assertIn("97", szoveg)
        self.assertIn("192.168.1.37", szoveg)
        self.assertIn("otthon", szoveg)
        self.assertIn("hotspot-s23", szoveg)
        self.assertIn("Halozatok keresese", szoveg)

    def test_a_status_message_does_not_hide_the_profile_list(self):
        # A WiFi-agak egyszer a status_message if-jere akaszkodtak, igy
        # minden uzenet elnyomta a lista rajzolasat.
        vezerlo = menu([profil("hotspot-s23")])
        vezerlo.status_message = "Preferalt halozat: hotspot-s23"
        gui = self.rajzol(vezerlo)
        szoveg = "\n".join(str(s) for s, _y, _k in gui.sorok)
        self.assertIn("hotspot-s23", szoveg)

    def test_the_metered_warning_appears_only_for_a_metered_link(self):
        vezerlo = menu()
        vezerlo.wifi_status = {"metered": "yes"}
        szoveg = "\n".join(str(s) for s, _y, _k in self.rajzol(vezerlo).sorok)
        self.assertIn("mobiladat", szoveg)
        vezerlo.wifi_status = {"metered": "unknown"}
        szoveg = "\n".join(str(s) for s, _y, _k in self.rajzol(vezerlo).sorok)
        self.assertNotIn("mobiladat", szoveg)

    def test_the_cursor_is_drawn_on_the_selected_row(self):
        vezerlo = menu([profil("otthon"), profil("hotspot-s23")])
        vezerlo.cursor = 1
        gui = self.rajzol(vezerlo)
        kijelolt = [s for s, _y, k in gui.sorok if k]
        self.assertEqual(len(kijelolt), 1)
        self.assertIn("hotspot-s23", str(kijelolt[0]))

    def test_an_error_is_shown_on_the_wifi_screen(self):
        vezerlo = menu()
        vezerlo.wifi_error = "sudo: a jelszo kell"
        szoveg = "\n".join(str(s) for s, _y, _k in self.rajzol(vezerlo).sorok)
        self.assertIn("sudo", szoveg)

    def test_the_scan_screen_lists_the_networks(self):
        vezerlo = menu(networks=[{"ssid": "Fingos 5", "jel": 85, "biztonsag": "WPA2 WPA3"}])
        vezerlo.screen = "wifi_scan"
        szoveg = "\n".join(str(s) for s, _y, _k in self.rajzol(vezerlo).sorok)
        self.assertIn("Fingos 5", szoveg)
        self.assertIn("85", szoveg)

    def test_the_empty_scan_screen_says_so(self):
        vezerlo = menu()
        vezerlo.screen = "wifi_scan"
        szoveg = "\n".join(str(s) for s, _y, _k in self.rajzol(vezerlo).sorok)
        self.assertIn("nem talaltunk", szoveg)

    def test_the_ssid_screen_shows_what_was_typed(self):
        vezerlo = menu()
        vezerlo.screen = "wifi_add_ssid"
        vezerlo.wifi_add_ssid = "Fingos 5"
        szoveg = "\n".join(str(s) for s, _y, _k in self.rajzol(vezerlo).sorok)
        self.assertIn("Fingos 5", szoveg)

    def test_the_password_is_masked_on_screen(self):
        vezerlo = menu()
        vezerlo.screen = "wifi_add_psk"
        vezerlo.wifi_add_ssid = "Fingos 5"
        vezerlo.wifi_add_psk = "titkos123"
        szoveg = "\n".join(str(s) for s, _y, _k in self.rajzol(vezerlo).sorok)
        self.assertNotIn("titkos123", szoveg)
        self.assertIn("*" * 9, szoveg)
        self.assertIn("Fingos 5", szoveg)

    def test_every_wifi_screen_has_its_own_title(self):
        import re
        forras = open(os.path.join(os.path.dirname(__file__), "..", "src",
                                   "score_gui.py"), encoding="utf-8").read()
        for kepernyo in ("wifi", "wifi_scan", "wifi_add_ssid", "wifi_add_psk"):
            self.assertRegex(forras, r'"%s":\s*"[A-Z]' % re.escape(kepernyo))


if __name__ == "__main__":
    unittest.main()
