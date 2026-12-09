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

    # A szovegbeviteli kerek az IGAZI ScoreGUI-metodusokkal rajzolodik:
    # igy ez a teszt akkor is elhasal, ha a kerek rajzolasa hianyos
    # attributumot ker - kulonben csak a kabinet gepen derulne ki.
    TEXT_WHEEL_SPAN = ScoreGUI.TEXT_WHEEL_SPAN
    _draw_text_wheel = ScoreGUI._draw_text_wheel
    _draw_text_entry_screen = ScoreGUI._draw_text_entry_screen

    # Az ablakozott listak is az IGAZI metodusokkal rajzolodnak.
    LIST_TOP_Y = ScoreGUI.LIST_TOP_Y
    LIST_LINE_H = ScoreGUI.LIST_LINE_H
    LIST_BOTTOM_Y = ScoreGUI.LIST_BOTTOM_Y
    _list_rows = ScoreGUI._list_rows
    # staticmethod-kent kell visszatenni: a sima fuggveny az
    # osztalytestben metodussa valna, es megkapna a self-et is.
    list_window = staticmethod(ScoreGUI.list_window)
    _draw_service_list = ScoreGUI._draw_service_list

    # A fejlec (cim-lanc), a gomb-legenda es a tetlensegi visszaszamlalas
    # szinten az IGAZI metodusokkal rajzolodik.
    SERVICE_TITLES = ScoreGUI.SERVICE_TITLES
    SERVICE_PARENT = ScoreGUI.SERVICE_PARENT
    HEADER_X = ScoreGUI.HEADER_X
    HEADER_GAP = ScoreGUI.HEADER_GAP
    HEADER_TRUNCATED = ScoreGUI.HEADER_TRUNCATED
    LEGEND_RED = ScoreGUI.LEGEND_RED
    LEGEND_GREEN = ScoreGUI.LEGEND_GREEN
    LEGEND_YELLOW = ScoreGUI.LEGEND_YELLOW
    LEGEND_DIM = ScoreGUI.LEGEND_DIM
    IDLE_COUNTDOWN_Y = ScoreGUI.IDLE_COUNTDOWN_Y
    service_breadcrumb = ScoreGUI.service_breadcrumb
    _header_parts = ScoreGUI._header_parts
    _draw_service_header = ScoreGUI._draw_service_header
    _draw_service_overview = ScoreGUI._draw_service_overview
    _draw_service_panel = ScoreGUI._draw_service_panel
    _draw_service_frame_header = ScoreGUI._draw_service_frame_header
    _draw_service_frame_footer = ScoreGUI._draw_service_frame_footer
    _draw_service_wifi = ScoreGUI._draw_service_wifi
    SERVICE_INK = ScoreGUI.SERVICE_INK
    SERVICE_MUTED = ScoreGUI.SERVICE_MUTED
    SERVICE_GOLD = ScoreGUI.SERVICE_GOLD
    SERVICE_MINT = ScoreGUI.SERVICE_MINT
    SERVICE_RED = ScoreGUI.SERVICE_RED
    SERVICE_BORDER = ScoreGUI.SERVICE_BORDER
    SERVICE_PANEL = ScoreGUI.SERVICE_PANEL
    _draw_button_legend = ScoreGUI._draw_button_legend
    _draw_idle_countdown = ScoreGUI._draw_idle_countdown

    def __init__(self):
        self.active = True
        self.screen = pygame.Surface((self.SCREEN_W, self.SCREEN_H))
        # Ugyanazok a betumeretek, mint a gepen (ScoreGUI.__init__):
        # kulonben a "kifer-e" jellegu allitasok hamis biztonsagot adnak.
        self.font_service_title = pygame.font.Font(None, 32)
        self.font_service_item = pygame.font.Font(None, 24)
        self.font_service_hint = pygame.font.Font(None, 18)
        self.sorok = []
        self.panel_text = []

    def _service_text(self, text, font, color, x, y, width):
        self.panel_text.append((text, x, y))
        ScoreGUI._service_text(self, text, font, color, x, y, width)

    def _draw_service_panel_row(self, label, x, y, width, active=False, *args, **kwargs):
        self.sorok.append((label, y, active))
        ScoreGUI._draw_service_panel_row(self, label, x, y, width, active, *args, **kwargs)

    def text_content(self):
        return "\n".join([text for text, _, _ in self.sorok]
                         + [text for text, _, _ in self.panel_text])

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
        szoveg = gui.text_content()
        self.assertIn("Fingos 2.4", szoveg)
        self.assertIn("97", szoveg)
        self.assertIn("192.168.1.37", szoveg)
        self.assertIn("otthon", szoveg)
        self.assertIn("hotspot-s23", szoveg)
        self.assertIn("Új hálózat", szoveg)

    def test_a_status_message_does_not_hide_the_profile_list(self):
        # A WiFi-agak egyszer a status_message if-jere akaszkodtak, igy
        # minden uzenet elnyomta a lista rajzolasat.
        vezerlo = menu([profil("hotspot-s23")])
        vezerlo.status_message = "Preferalt halozat: hotspot-s23"
        gui = self.rajzol(vezerlo)
        szoveg = gui.text_content()
        self.assertIn("hotspot-s23", szoveg)

    def test_the_metered_warning_appears_only_for_a_metered_link(self):
        vezerlo = menu()
        vezerlo.wifi_status = {"metered": "yes"}
        szoveg = self.rajzol(vezerlo).text_content()
        self.assertIn("mobiladat", szoveg)
        vezerlo.wifi_status = {"metered": "unknown"}
        szoveg = self.rajzol(vezerlo).text_content()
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
        szoveg = self.rajzol(vezerlo).text_content()
        self.assertIn("sudo", szoveg)

    def test_the_scan_screen_lists_the_networks(self):
        vezerlo = menu(networks=[{"ssid": "Fingos 5", "jel": 85, "biztonsag": "WPA2 WPA3"}])
        vezerlo.screen = "wifi_scan"
        szoveg = self.rajzol(vezerlo).text_content()
        self.assertIn("Fingos 5", szoveg)
        self.assertIn("85", szoveg)

    def test_the_empty_scan_screen_says_so(self):
        vezerlo = menu()
        vezerlo.screen = "wifi_scan"
        szoveg = self.rajzol(vezerlo).text_content()
        self.assertIn("Nem található", szoveg)

    def test_the_ssid_screen_shows_what_was_typed(self):
        vezerlo = menu()
        vezerlo._begin_text_entry("wifi_add_ssid", text="Fingos 5")
        szoveg = self.rajzol(vezerlo).text_content()
        self.assertIn("Fingos 5", szoveg)

    def test_the_password_is_masked_on_screen(self):
        vezerlo = menu()
        vezerlo.wifi_add_ssid = "Fingos 5"
        vezerlo._begin_text_entry("wifi_add_psk", text="titkos123")
        from test_service_polish import FenyezoGUI
        gui = FenyezoGUI()
        ScoreGUI.render_service_menu(gui, vezerlo)
        szoveg = "\n".join(text for text, _, _ in gui.kiirt())
        self.assertNotIn("titkos123", szoveg)
        self.assertIn("*" * 9, szoveg)
        self.assertIn("Fingos 5", szoveg)

    def test_the_wheel_is_drawn_on_a_text_screen(self):
        # Kerek nelkul a kepernyo a kabinetbol megint zsakutca lenne.
        vezerlo = menu()
        vezerlo._begin_text_entry("wifi_add_ssid")
        gui = self.rajzol(vezerlo)
        # A kerek nem a _draw_service_line-on megy at, ezert a felulet
        # pixeleit nezzuk: a kijelolt token hattere ott van.
        kiemelt = any(gui.screen.get_at((x, y))[:3] == (56, 44, 31)
                      for x in range(0, 640, 4) for y in range(150, 440, 4))
        self.assertTrue(kiemelt, "a kijelolt tokent nem rajzoltuk ki")

    def test_every_wifi_screen_has_its_own_title(self):
        import re
        forras = open(os.path.join(os.path.dirname(__file__), "..", "src",
                                   "score_gui.py"), encoding="utf-8").read()
        for kepernyo in ("wifi", "wifi_scan", "wifi_add_ssid", "wifi_add_psk"):
            self.assertRegex(forras, r'"%s":\s*"[A-Z]' % re.escape(kepernyo))


if __name__ == "__main__":
    unittest.main()
