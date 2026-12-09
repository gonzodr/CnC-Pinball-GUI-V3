"""Titkos szerviz menu: Ctrl+M-mel erheto el, VALODI (a Pi-hez
csatlakoztatott) billentyuzettel navigalhato - nem a jatek GameEvent-
rendszeret hasznalja (mint a mock_input.py), hanem kozvetlenul a nyers
pygame billentyu-eventeket dolgozza fel, amig aktiv (lasd main.py).

Kepernyok (self.screen):
- "main": fomenu
- "hiscore_edit" / "hiscore_delete_confirm": hiscore bejegyzesek torlese
- "thanks_edit" / "thanks_add_input": Special Thanks nevlista szerkesztese
- "input_test": az utobbi soros/mock esemenyek naploja (kapcsolo-teszt)
- "serial_monitor": a soros porton beerkezo NYERS sorok (parse-olatlanul is)
- "reset_confirm": osszes hiscore torlese az F1-es szerkesztobol
- "minigame_difficulty": minijatekonkenti hetfokozatu nehezseg
- "version_info": szoftver/verzio info
"""

import os
import re
import subprocess
import sys
import threading
import time

import pygame

import arduino_port
from gui_update import GuiUpdateWorker
from press_ramp import PressRamp
from service_sound import ServiceSounds
from text_entry import PasswordEntryController, TextEntryController
from wifi_manager import WifiManager, WifiWorker

# A firmware effekt-tablaja innen olvasva (id + nev) - a Pi-n itt van a
# firmware repo, ebbol flashel az F6 almenubeli updater is.
LIGHT_EFFECTS_HEADER = os.path.expanduser("~/CnC_firmware4/effect_data.h")


class ServiceMenuController:
    NETWORK_REFRESH_SEC = 10.0
    ARDUINO_REFRESH_SEC = 5.0
    ANALOG_SAVE_RETRY_SEC = 0.35
    ANALOG_SAVE_TIMEOUT_SEC = 5.0
    # A kuszob-leptetes gyorsitasa. A kabinet gombjai EL-vezereltek: egy
    # leutes = egy soros esemeny, a felengedesrol semmi nem jon (lasd
    # ServiceButtonPressed() a firmware-ben). Ezert a "tartsd lenyomva" nem
    # megvalosithato a GUI-bol; amit fel lehet ismerni, az a surun ismetelt
    # koppintas. Az ablak a firmware sajat debounce-a (bal 220 ms, jobb
    # 140 ms) FELETT van, kulonben a leggyorsabb kopogtatas sem gyorsitana.
    ANALOG_ACCEL_WINDOW_SEC = 0.45
    # (hany koppintasig, mekkora leptekkel) - a None a "tovabb mindig" ag.
    ANALOG_ACCEL_STEPS = ((3, 1), (6, 5), (None, 10))
    # A szovegbeviteli kerek ugyanazt a gyorsitast kapja, csak kisebb
    # legnagyobb lepessel: 59 token mellett a 10-es lepes atlone a kerek
    # hatodan, ami mar nem kezelheto.
    WHEEL_ACCEL_STEPS = ((3, 1), (None, 4))

    MAIN_ITEMS = (
        ("diagnostics", "Diagnosztika"),
        ("logs", "Naplók"),
        ("game_content", "Játék és tartalom"),
        ("editors", "Szerkesztők"),
        ("system", "Rendszer"),
        ("exit", "Vissza az attractba"),
        ("shutdown_confirm", "Leállítás"),
    )

    UPDATE_ITEMS = [
        ("gui_update", "GUI frissítése"),
        ("firmware_update", "Arduino-frissítések keresése"),
        ("firmware_mega", "Csak a Mega frissítése"),
        ("firmware_uno", "Csak az Uno frissítése"),
        ("version_info", "Telepített verziók"),
    ]

    GROUP_ITEMS = {
        "diagnostics": (
            ("input_test", "Kapcsolók és gombok"),
            ("analog_test", "Analóg szenzorok és küszöbök"),
            ("serial_monitor", "Nyers soros monitor"),
            ("light_test", "Lámpateszt"),
        ),
        "logs": (
            ("sensor_auto", "Automatikus szenzornaplózás"),
            ("sensor_logging", "Kézi szenzornapló"),
            ("full_logging", "Teljes játéknapló"),
            ("log_upload", "Naplók feltöltése"),
            ("log_archive_clear", "Archívum törlése"),
        ),
        "game_content": (
            ("minigame_difficulty", "Minijáték-nehézség"),
            ("hiscore_edit", "Highscore-szerkesztés"),
            ("thanks_edit", "Special Thanks"),
        ),
        "editors": (
            ("light_editor", "Fényszerkesztő"),
            ("particle_editor", "Részecskeszerkesztő"),
            ("guitar_chart_editor", "Guitar Chart Editor"),
        ),
        "system": (
            ("updates", "Frissítések és verziók"),
            ("wifi", "Wi-Fi-beállítások"),
            ("find_arduino", "Arduino-portok"),
            ("raspi_config", "Raspberry Pi-beállítások"),
        ),
        "updates": UPDATE_ITEMS,
    }

    PARENT_SCREENS = {
        target: parent
        for parent, items in GROUP_ITEMS.items()
        for target, _ in items
    }
    FKEY_TARGETS = (
        "hiscore_edit", "thanks_edit", "diagnostics", "particle_editor",
        "raspi_config", "updates", "minigame_difficulty", "version_info",
        "light_editor", "guitar_chart_editor", "exit", "shutdown_confirm",
    )

    # A gyorsgombok a képernyőn látható sorrendtől függetlenek.
    # VAK hasznalatra: monitor nelkul (pl. powerbankos pince-frissiteskor)
    # eleg egyetlen F-gombot megnyomni - a main.py barmely nyugalmi
    # allapotbol megnyitja a szerviz menut ES vegrehajtja a menupontot.
    FKEYS = [
        pygame.K_F1, pygame.K_F2, pygame.K_F3, pygame.K_F4, pygame.K_F5,
        pygame.K_F6, pygame.K_F7, pygame.K_F8, pygame.K_F9, pygame.K_F10,
        pygame.K_F11, pygame.K_F12,
    ]

    def __init__(self, score_manager, thanks_manager, recent_events,
                 serial_reader=None, particle_settings=None,
                 minigame_settings=None):
        self.score_manager = score_manager
        self.thanks_manager = thanks_manager
        self.recent_events = recent_events  # deque, csak olvassuk (input_test kepernyohoz)
        self.serial_reader = serial_reader  # csak olvassuk (serial_monitor kepernyohoz)
        self.particle_settings = particle_settings  # ParticleSettingsManager (particle_editor kepernyohoz)
        self.minigame_settings = minigame_settings

        self.should_exit = False
        # main.py figyeli ezt a flaget - ha True, elengedi a kijelzot/soros
        # portot, elinditja a firmware_update.py-t kulon programkent, es
        # amikor az visszater, ujra magahoz veszi oket (lasd main.py).
        self.should_launch_firmware_update = False
        # Ugyanaz a minta, mint a firmware update-nel: main.py figyeli, es
        # ha True, elengedi a kijelzot/soros portot, elinditja a kulon
        # CnC Light Editor pygame-appot, majd visszaveszi oket.
        self.should_launch_light_editor = False
        # A repoban elo Guitar chart editor is kulon pygame-appkent fut.
        self.should_launch_guitar_chart_editor = False
        self.should_launch_raspi_config = False
        self.screen = "main"
        self.should_shutdown = False
        self.should_restart_gui = False
        self.gui_update_worker = None
        self.shutdown_cursor = 0  # Default: cancel.
        self.cursor = 0
        self.status_message = ""

        # Naplofeltoltes hatterszalon. A _upload_result-ot a szal irja, a
        # tick() olvassa; egyetlen referencia-csere, ezert nem kell zar.
        self._upload_thread = None
        self._upload_result = None
        # --- WiFi kepernyo allapota ---
        self.wifi = WifiManager()
        self.wifi_worker = WifiWorker(self.wifi)
        self.arduino_scan_enabled = True
        self.network_status_worker = WifiWorker(self.wifi)
        self.wifi_status = {}
        self.wifi_profiles = []
        self.wifi_networks = []
        self.wifi_error = ""
        self.wifi_busy_label = ""
        self.wifi_add_ssid = ""
        self.wifi_profile_name = ""

        self._pending_delete_index = None

        # Megerosito kepernyo allapota (lasd _ask_confirm).
        self.confirm_action = ""
        self.confirm_question = ""
        self.confirm_detail = ""
        self.confirm_yes = ""
        self.confirm_back = "main"
        self.confirm_back_cursor = 0
        self.confirm_cursor = 0

        # Mikor nyultak hozza utoljara, es mivel. Az elobbibol lesz a
        # magatol-kilepes, az utobbibol a legenda nyelve (gomb vagy
        # billentyu).
        self.last_input_at = 0.0
        self.last_input_was_cabinet = True

        # A menu hangjai a Pi sajat kimeneten (lasd service_sound.py).
        # Hiba eseten nemara valt, a menut nem allitja meg.
        self.sounds = ServiceSounds()

        # Szovegbevitel (Thanks nev, WiFi SSID/jelszo). Egyetlen peldany:
        # egyszerre csak egy szoveget irunk, es igy a kepernyo valtasakor
        # nem marad benne elozo allapot.
        self.text_entry = TextEntryController()

        # Light test kepernyo: (id, nev) parok az effect_data.h-bol.
        self.light_effects = []

        # Analog teszt kepernyo. A nevek/kuszobok a firmware-tol jonnek
        # (AT_INFO / AT_THR), az ertekek ~5 Hz-en frissulnek (AT_VAL) -
        # igy uj szenzor felvetelehez itt nem kell hozzanyulni semmihez.
        self.analog_names = []
        self.analog_values = []
        self.analog_thresholds = []
        self.analog_thresholds_saved = []
        self.analog_dirty = False
        self.analog_save_pending = False
        self.analog_save_snapshot = None
        self.analog_save_attempts = 0
        self.analog_save_next_retry = 0.0
        self.analog_save_deadline = 0.0
        self.analog_last_update = 0.0
        self.analog_streaming = False
    def reset(self):
        """Minden belepeskor (Ctrl+M) a fomenurol indulunk ujra."""
        self._leave_analog_test_if_needed()
        self._discard_wifi_password()
        self.should_exit = False
        self.should_launch_firmware_update = False
        self.should_launch_light_editor = False
        self.should_launch_guitar_chart_editor = False
        self.should_launch_raspi_config = False
        self.screen = "main"
        self.should_shutdown = False
        self.should_restart_gui = False
        self.gui_update_worker = None
        self.shutdown_cursor = 0
        self.cursor = 0
        self.status_message = ""
        self._pending_delete_index = None
        self.last_input_at = time.monotonic()
        self.network_status_next_at = 0.0
        self.arduino_scan_at = 0.0
        self._play("open")

    def _go_parent(self):
        child = self.screen
        self.screen = self.PARENT_SCREENS.get(child, "main")
        items = self.GROUP_ITEMS.get(self.screen, self.MAIN_ITEMS)
        self.cursor = next((index for index, (target, _) in enumerate(items)
                            if target == child), 0)

    # --- gomb-legenda -------------------------------------------------
    #
    # Az also sav korabban minden kepernyon ugyanazt irta ki, es a
    # billentyuzet szavaival ("ESC / VISSZA", "ENTER / OK"). A gep elott
    # allva nincs Esc es nincs Enter; ami van, az ket flipper, egy zold es
    # egy piros gomb. Ezert a legenda mostantol azt nevezi meg, amit az a
    # gomb EZEN a kepernyon tesz - es ahol nem tesz semmit, ott elhalvanyul.

    # (piros, zold, flipper). None = itt nincs funkcioja.
    BUTTON_LEGEND = {
        "main":                ("KILEPES", "KIVALASZT", "SOR"),
        "diagnostics":         ("VISSZA", "KIVALASZT", "SOR"),
        "logs":                ("VISSZA", "KIVALASZT", "SOR"),
        "game_content":        ("VISSZA", "KIVALASZT", "SOR"),
        "editors":             ("VISSZA", "KIVALASZT", "SOR"),
        "system":              ("VISSZA", "KIVALASZT", "SOR"),
        "updates":             ("VISSZA", "KIVALASZT", "SOR"),
        "arduino_ports":       ("VISSZA", "HOZZÁRENDELÉS", "SOR"),
        "arduino_bind":        ("MÉGSE", "MENTÉS", "SOR"),
        "gui_update":          ("VISSZA", "FRISSITES", None),
        "version_info":        ("VISSZA", None, None),
        "input_test":          ("VISSZA", None, None),
        "serial_monitor":      ("VISSZA", None, None),
        "hiscore_edit":        ("VISSZA", "TORLES", "SOR"),
        "thanks_edit":         ("VISSZA", "TORLES", "SOR"),
        "confirm":             ("MEGSE", "MEGEROSIT", "VALASZT"),
        "shutdown_confirm":    ("MEGSE", "MEGEROSIT", "VALASZT"),
        "particle_editor":     ("VISSZA", "KOV. SOR", "ERTEK"),
        "minigame_difficulty": ("VISSZA", "KOV. SOR", "ERTEK"),
        "analog_test":         ("VISSZA", "KOV. SOR", "ALLIT"),
        "light_test":          ("STOP + VISSZA", None, "EFFEKT"),
        "wifi":                ("VISSZA", "MUVELETEK", "SOR"),
        "wifi_profile":        ("VISSZA", "VEGREHAJTAS", "SOR"),
        "wifi_scan":           ("VISSZA", "KIVÁLASZT", "SOR"),
        "thanks_add_input":    ("MEGSE", None, "KEREK"),
        "wifi_add_ssid":       ("MEGSE", None, "KEREK"),
        "wifi_add_psk":        ("MEGSE", None, "KEREK"),
    }

    def button_legend(self):
        """(piros, zold, flipper) felirat a JELENLEGI allapothoz.

        Nem eleg kepernyonkent allandonak lennie: az akcio-sorokon a zold
        gomb mast tesz, mint a tobbi soron, es a szovegbeviteli kereken
        eppen azt, ami a kereken all.
        """
        piros, zold, flipper = self.BUTTON_LEGEND.get(
            self.screen, ("VISSZA", "OK", "SOR"))
        if self.screen == "wifi_add_psk" and self.wifi_joining:
            return (None, None, None)
        if self.screen in self.TEXT_ENTRY_SCREENS:
            if self.text_entry is not None:
                # A kereken allo token neve - igy nem kell a kerekre is
                # figyelni, hogy tudd, mit csinal a zold gomb.
                zold = self.text_entry.label_at(self.text_entry.index)
            return (piros, zold, flipper)
        muvelet_sor = self._action_row_label()
        if muvelet_sor is not None:
            # Az akcio-soron a bal/jobb szandekosan nem allit erteket.
            return (piros, muvelet_sor, None)
        if self.screen == "gui_update":
            munkas = self.gui_update_worker
            if munkas is None:
                zold = "FRISSITES"
            elif not munkas.done:
                zold = None
            elif munkas.success:
                zold = "GUI UJRAINDITAS"
            elif munkas.blocked:
                # Ez a kiut a piszkos munkafabol; a megerosites kovetkezik.
                zold = "ELDOBAS + FRISSITES"
            else:
                zold = None
        return (piros, zold, flipper)

    def _action_row_label(self):
        """Ha a kurzor egy muvelet-soron all, annak a neve - kulonben None."""
        if self.screen == "analog_test":
            mentes = self.analog_save_row()
            if mentes is not None and self.cursor == mentes:
                return "MENTES"
        elif self.screen == "particle_editor":
            if (self.particle_settings is not None
                    and self.cursor == self.particle_reset_row()):
                return "ALAPERTELMEZES"
        elif self.screen == "minigame_difficulty":
            if (self.minigame_settings is not None
                    and self.cursor == len(self.minigame_settings.GAMES)):
                return "MINDET NORMAL"
        elif self.screen == "thanks_edit":
            if self.cursor == self.thanks_rows() - 1:
                return "UJ NEV"
        elif self.screen == "hiscore_edit":
            if self.cursor == len(self.score_manager.scores):
                return "TELJES TABLA TORLESE"
        return None

    # --- magatol visszateres az attract-loopba -------------------------
    #
    # Eddig nem volt: ha a menuben hagytad a gepet, ott is maradt orokre -
    # a flipper nem jatszhato, es a nyito kepernyo helyett egy szerviz
    # lista all rajta. Negy perc tetlenseg utan visszater, az utolso husz
    # masodpercben visszaszamlalassal, hogy ne varatlanul tunjon el.
    #
    # Amig valami FUT vagy nincs elmentve, nem lep ki: az ora olyankor
    # ujraindul, kulonben a munka vegen azonnal kiugrana.

    IDLE_EXIT_SEC = 240.0
    IDLE_WARN_SEC = 20.0

    def idle_hold_reason(self):
        """Miert nem lephet ki magatol. Ures string = kilephet."""
        munkas = self.gui_update_worker
        if munkas is not None and not munkas.done:
            return "GUI frissites fut"
        if self.wifi_busy_label:
            return self.wifi_busy_label
        if self._upload_thread is not None and self._upload_thread.is_alive():
            return "naplo-feltoltes fut"
        if self.analog_dirty or self.analog_save_pending:
            return "nem mentett kuszob"
        if (self.screen in self.TEXT_ENTRY_SCREENS
                and self.text_entry is not None and self.text_entry.text):
            return "feleben levo szoveg"
        return ""

    def idle_seconds_left(self, now=None):
        """Hany masodperc a magatol-kilepesig, ha mar ki kell irni.
        None = nincs mit kiirni."""
        if not self.last_input_at or self.idle_hold_reason():
            return None
        now = time.monotonic() if now is None else now
        hatra = self.IDLE_EXIT_SEC - (now - self.last_input_at)
        return hatra if hatra <= self.IDLE_WARN_SEC else None

    def _service_idle_exit(self, now):
        if not self.last_input_at or self.should_exit:
            return
        if self.idle_hold_reason():
            self.last_input_at = now
            return
        if now - self.last_input_at >= self.IDLE_EXIT_SEC:
            self._discard_wifi_password()
            self._release_sound_device()
            self.should_exit = True

    # --- hangok -------------------------------------------------------
    #
    # A navigacios hangok NEM kezzel vannak minden kepernyore kiszorva:
    # a handle_pygame_events lenyomas elott/utan osszehasonlitja a menu
    # allapotat, es abbol derul ki, hogy melyebbre leptunk, visszajottunk,
    # vagy csak sort valtottunk. Igy minden uj kepernyo magatol megszolal,
    # es nem lehet elfelejteni bekotni.

    # Melyseg a hangokhoz: nagyobb szam = beljebb. A megerosites
    # szandekosan a legmelyebb, hogy a belepese/kilepese hallhato legyen.
    SCREEN_DEPTH = {
        "main": 0,
        "diagnostics": 1, "logs": 1, "game_content": 1, "editors": 1, "system": 1,
        "hiscore_edit": 2, "thanks_edit": 2,
        "particle_editor": 2, "minigame_difficulty": 2, "version_info": 3,
        "updates": 2, "shutdown_confirm": 1, "arduino_ports": 2, "arduino_bind": 3,
        "thanks_add_input": 3, "gui_update": 3, "input_test": 2,
        "serial_monitor": 2, "light_test": 2, "analog_test": 2, "wifi": 2,
        "wifi_profile": 3, "wifi_scan": 3, "wifi_add_ssid": 3,
        "wifi_add_psk": 4,
        "confirm": 9,
    }

    def _play(self, event):
        if self.sounds is not None:
            self.sounds.play(event)
        self._sound_played = True

    def _refuse(self, message):
        """A gep nemet mond: uzenet + hallhato elutasitas. Egy helyen, hogy
        minden zsakutca ugyanugy szoljon."""
        self.status_message = message
        self._play("error")

    def _sound_state(self):
        return (self.screen, self.cursor, self.confirm_cursor,
                self.shutdown_cursor)

    def _play_navigation(self, elotte, utana):
        if self._sound_played:
            # Egy esemenyre egy hang: ha a muvelet mar megszolalt
            # (megerosites, hiba, siker), azt ne vagja el a navigacio.
            return
        if elotte[0] != utana[0]:
            melyen_elott = self.SCREEN_DEPTH.get(elotte[0], 1)
            melyen_utan = self.SCREEN_DEPTH.get(utana[0], 1)
            self._play("submenu_close" if melyen_utan < melyen_elott
                       else "submenu_open")
        elif elotte != utana:
            self._play("move")

    # --- esemeny feldolgozas ---

    @classmethod
    def fkey_in_events(cls, pygame_events):
        """Az elso F1..F12 KEYDOWN a listaban, vagy None (main.py hasznalja
        a menun KIVULI, globalis F-gomb figyeleshez)."""
        for event in pygame_events:
            if event.type == pygame.KEYDOWN and event.key in cls.FKEYS:
                return event.key
        return None

    def handle_fkey(self, key):
        """F-billentyu: kurzor a menupontra + azonnali vegrehajtas.
        Barmelyik al-kepernyorol is hivjak, a fomenurol indul ujra."""
        # Ha a light-test kepernyorol lepunk ki egy F-gombbal, allitsuk le
        # a firmware loopjat (kulonben a gepen tovabb menne az effekt).
        self._discard_wifi_password()
        self._leave_light_test_if_needed()
        self._leave_analog_test_if_needed()
        self.screen = "main"
        self.cursor = 0
        self._activate_item(self.FKEY_TARGETS[self.FKEYS.index(key)])

    def _release_sound_device(self):
        """Visszaadja a hangeszkozt: a videokat az mpv jatssza, a kulso
        appok (firmware updater, light editor, guitar editor, raspi-config)
        pedig sajat folyamatkent indulnak. A kovetkezo belepes ujra elinditja."""
        if self.sounds is not None:
            self.sounds.release()

    # Azok a fomenu-pontok, amelyek atadjak a gepet valami masnak - ezek
    # elott el kell engedni a hangeszkozt.
    HANDS_OVER_THE_MACHINE = frozenset((
        "exit", "firmware_update", "light_editor", "guitar_chart_editor",
        "raspi_config", "shutdown_confirm", "firmware_mega", "firmware_uno",
    ))

    def _activate_main_item(self):
        self._activate_item(self.MAIN_ITEMS[self.cursor][0])

    def _activate_item(self, target):
        if target in self.HANDS_OVER_THE_MACHINE and target != "shutdown_confirm":
            self._release_sound_device()
        if target == "exit":
            self.should_exit = True
        elif target in ("firmware_update", "firmware_mega", "firmware_uno"):
            # Nem valt sub-screen-re - main.py meg ebben a korben eszreveszi
            # a flaget es atadja a vezerlest a kulon firmware_update.py-nak.
            self.should_launch_firmware_update = True
            self.firmware_target = {"firmware_update": "all",
                                    "firmware_mega": "mega", "firmware_uno": "uno"}[target]
        elif target == "light_editor":
            # Ugyanaz a mechanizmus, mint a firmware update-nel: main.py
            # inditja el a kulon szerkeszto-appot es adja vissza a kijelzot.
            self.should_launch_light_editor = True
        elif target == "guitar_chart_editor":
            self.should_launch_guitar_chart_editor = True
        elif target == "raspi_config":
            self.should_launch_raspi_config = True
        elif target == "find_arduino":
            self._handle_find_arduino()
        elif target == "gui_update":
            self.gui_update_worker = None
            self.screen = target
            self.cursor = 0
        elif target == "wifi":
            self._go_wifi()
        elif target == "light_test":
            self._enter_light_test()
        elif target == "analog_test":
            self._enter_analog_test()
        elif target == "sensor_auto":
            self._toggle_automatic_sensor_logging()
        elif target == "sensor_logging":
            self._toggle_sensor_logging()
        elif target == "full_logging":
            self._toggle_full_logging()
        elif target == "log_upload":
            self._start_log_upload()
        elif target == "log_archive_clear":
            self._clear_log_archive()
        else:
            self.screen = target
            self.cursor = 0
            if target == "shutdown_confirm":
                self.shutdown_cursor = 0

    def handle_pygame_events(self, pygame_events):
        for event in pygame_events:
            if event.type != pygame.KEYDOWN:
                continue
            if self.wifi_joining and self.screen in ("wifi_add_psk", "wifi_scan"):
                continue
            if (event.key != pygame.K_ESCAPE
                    and getattr(self, "gui_update_worker", None) is not None
                    and not self.gui_update_worker.done):
                # Ne induljon masik updater, amig a Git dolgozik - de a
                # piros gomb maradjon elo: egy lassu halozaton a fetch
                # percekig tarthat, es addig a menu nem lehet nema.
                continue
            self.status_message = ""
            # F-gombok a menu BARMELY kepernyojerol mukodnek
            if event.key in self.FKEYS:
                elotte = self._sound_state()
                self._sound_played = False
                self.handle_fkey(event.key)
                self._play_navigation(elotte, self._sound_state())
                continue
            self.last_input_at = time.monotonic()
            self.last_input_was_cabinet = bool(
                getattr(event, "cabinet", False))
            handler = (self._handle_group if self.screen in self.GROUP_ITEMS
                       else getattr(self, f"_handle_{self.screen}", None))
            if handler:
                elotte = self._sound_state()
                self._sound_played = False
                handler(event)
                self._play_navigation(elotte, self._sound_state())

    # Azok a kepernyok, ahol a flipperek BAL/JOBB-ot jelentenek - ertek
    # allitasat vagy kerek forgatasat -, nem fel/le navigaciot. Minden ilyen
    # uj kepernyot ide kell felvenni; a szovegbeviteli kepernyok maguktol
    # bekerulnek, mert azokat a TEXT_ENTRY_SCREENS mar felsorolja. Korabban
    # ez a halmaz a bemenet-fordito metodus belsejeben volt, ahol konnyu volt
    # elfelejteni - es a kifelejtett kepernyo csendben fel/le-t kapott.
    VALUE_SCREENS = frozenset((
        "particle_editor", "minigame_difficulty", "analog_test", "light_test",
    ))

    @classmethod
    def uses_horizontal_input(cls, screen):
        """Igaz, ha ezen a kepernyon a flipper bal/jobb, nem fel/le."""
        return screen in cls.VALUE_SCREENS or screen in cls.TEXT_ENTRY_SCREENS

    def handle_cabinet_input(self, command):
        """A negy fizikai cabinet-gombot a mar letezo menuvezerlesre forditja.

        Listakban Bal/Jobb = fel/le. Az allithato kepernyokon viszont tenyleges
        bal/jobb ertekmodositas kell; ott a zold gomb leptet a kovetkezo sorra.
        Zold Shoot = Enter/OK, piros Start = Esc/vissza.
        """
        vizszintes = self.uses_horizontal_input(self.screen)
        if command == "SERVICE_LEFT":
            key = pygame.K_LEFT if vizszintes else pygame.K_UP
        elif command == "SERVICE_RIGHT":
            key = pygame.K_RIGHT if vizszintes else pygame.K_DOWN
        elif command == "SERVICE_CONFIRM":
            key = pygame.K_ESCAPE
        elif command == "SERVICE_BACK":
            key = pygame.K_RETURN
        else:
            key = None
        if key is not None:
            self.handle_pygame_events([
                pygame.event.Event(pygame.KEYDOWN, key=key, cabinet=True)
            ])

    def _handle_main(self, event):
        if event.key == pygame.K_UP:
            self.cursor = (self.cursor - 1) % len(self.MAIN_ITEMS)
        elif event.key == pygame.K_DOWN:
            self.cursor = (self.cursor + 1) % len(self.MAIN_ITEMS)
        elif event.key == pygame.K_RETURN:
            self._activate_main_item()
        elif event.key == pygame.K_ESCAPE:
            self._release_sound_device()
            self.should_exit = True

    def _handle_group(self, event):
        items = self.GROUP_ITEMS[self.screen]
        count = len(items)
        if event.key == pygame.K_ESCAPE:
            self._go_parent()
        elif event.key == pygame.K_UP:
            self.cursor = (self.cursor - 1) % count
        elif event.key == pygame.K_DOWN:
            self.cursor = (self.cursor + 1) % count
        elif event.key == pygame.K_RETURN:
            self._activate_item(items[self.cursor][0])

    def report_firmware_update(self, exit_code):
        """A kulon updater eredmenye a menuben. A sajat kepernyoje 3
        masodperc utan magatol eltunik, ezert itt is latszania kell, mi
        tortent; a reszletes log a journalba megy."""
        if exit_code == 0:
            self.status_message = "Firmware frissites: KESZ"
        elif exit_code == 3:
            self.status_message = "RÉSZLEGES · az egyik panel frissítése függőben maradt"
        else:
            self.status_message = (
                "Firmware frissites: SIKERTELEN - reszletek a naploban")

    def _handle_gui_update(self, event):
        if event.key == pygame.K_ESCAPE:
            self._go_parent()
        elif event.key == pygame.K_RETURN:
            munkas = self.gui_update_worker
            if munkas is None:
                self._start_gui_update()
            elif not munkas.done:
                return
            elif munkas.success:
                self.should_restart_gui = True
            elif munkas.blocked:
                self._ask_gui_update_force()

    def _start_gui_update(self, force=False):
        self.gui_update_worker = GuiUpdateWorker(force=force)
        self.gui_update_worker.start()

    def _ask_gui_update_force(self):
        """A kiut a piszkos munkafabol, megerositessel.

        A gep elott allva eddig csak a piros gomb maradt, vagyis a GUI-t
        nem lehetett frissiteni anelkul, hogy valaki billentyuzettel
        odamenjen. Az eldobas visszafordithatatlan, ezert ugyanaz a
        megerosito forma, mint minden mas ilyennel - es a munkas ELOBB
        elmenti a fajlokat.
        """
        munkas = self.gui_update_worker
        darab = len(munkas.blockers) if munkas is not None else 0
        self._ask_confirm(
            "gui_update_force",
            "Eldobod a helyi modositasokat, es frissitesz?",
            "Igen, eldobas es frissites",
            "gui_update",
            detail="%d fajl. Eldobas elott mindet elmentjuk ide: %s"
                   % (darab, munkas.backup_root if munkas is not None else ""),
        )

    def _do_gui_update_force(self):
        self._start_gui_update(force=True)

    # --- Megerosito kepernyo -------------------------------------------
    #
    # Egyetlen forma minden visszafordithatatlan muveletre. Korabban ketto
    # volt: a leallitas kurzoros listat hasznalt "Megse" alapertekkel - ez a
    # helyes -, a hiscore-torles es az osszes-hiscore-torles viszont Y VAGY
    # ENTER hatasara azonnal torolt, es a kiirt "Y - Igen / N - Nem" olyan
    # gombokat nevez meg, amik a kabinetben nem leteznek. A zold Shoot gomb
    # Entert kuld, a hiscore listan pedig a zold gomb LEPTET: ket egymas
    # utani zold koppintas igy kitorolte a kijelolt eredmenyt - a teljes
    # tabla torlesenel az egesz tablat. Mostantol a kurzor mindig a
    # "Megse"-n all, es a torles kulon lepes.

    CONFIRM_ACTIONS = {
        "hiscore_delete": "_do_hiscore_delete",
        "hiscore_reset": "_do_hiscore_reset",
        "thanks_delete": "_do_thanks_delete",
        "wifi_forget": "_do_wifi_forget",
        "log_archive_clear": "_do_clear_log_archive",
        "gui_update_force": "_do_gui_update_force",
        "particle_reset": "_do_particle_reset",
        "minigame_reset": "_do_minigame_reset",
    }

    def _ask_confirm(self, action, question, yes_label, back_screen,
                     detail="", back_cursor=None):
        """Megerositest ker. A kurzor szandekosan a "Megse"-n indul."""
        self.confirm_action = action
        self.confirm_question = question
        self.confirm_yes = yes_label
        self.confirm_detail = detail
        self.confirm_back = back_screen
        self.confirm_back_cursor = (self.cursor if back_cursor is None
                                    else back_cursor)
        self.confirm_cursor = 0
        self.screen = "confirm"

    def _handle_confirm(self, event):
        if event.key in (pygame.K_ESCAPE, pygame.K_n):
            self._close_confirm()
        elif event.key in (pygame.K_UP, pygame.K_DOWN,
                           pygame.K_LEFT, pygame.K_RIGHT):
            self.confirm_cursor = 1 - self.confirm_cursor
        elif event.key == pygame.K_y:
            self._run_confirmed()
        elif event.key == pygame.K_RETURN:
            if self.confirm_cursor == 1:
                self._run_confirmed()
            else:
                self._close_confirm()

    def _run_confirmed(self):
        metodus = self.CONFIRM_ACTIONS.get(self.confirm_action)
        self._close_confirm()
        if metodus:
            self._play("confirm")
            getattr(self, metodus)()

    def _close_confirm(self):
        self.screen = self.confirm_back or "main"
        self.cursor = self.confirm_back_cursor
        self.confirm_action = ""
        self.confirm_cursor = 0

    def confirm_lines(self):
        """(szoveg, kijelolt-e) parok a rajzolashoz - a sorrend es az
        alapertek igy a vezerloben van, nem a rendererben."""
        sorok = [(self.confirm_question, False), ("", False),
                 ("Megse / vissza", self.confirm_cursor == 0),
                 (self.confirm_yes, self.confirm_cursor == 1)]
        if self.confirm_detail:
            sorok += [("", False), (self.confirm_detail, False)]
        return sorok

    def _handle_shutdown_confirm(self, event):
        if event.key == pygame.K_ESCAPE:
            self._go_parent()
        elif event.key in (pygame.K_UP, pygame.K_DOWN):
            self.shutdown_cursor = 1 - self.shutdown_cursor
        elif event.key == pygame.K_RETURN:
            if self.shutdown_cursor == 1:
                self.should_shutdown = True
            else:
                self._go_parent()

    # --- Halozat / WiFi -----------------------------------------------
    #
    # Minden muvelet a cnc-wifi root burkolon at megy (lasd wifi_manager.py),
    # mert a GUI felhasznaloja meg szkennelni sem jogosult. A lassu
    # muveletek - szkenneles, kapcsolodas - hatterszalon futnak, kulonben
    # a menu masodpercekre befagyna.

    # Egy profilon vegezheto muveletek. Korabban a "preferalt" a P, az
    # "elfelejtes" a Del billentyun volt - vagyis a kabinetbol egyik sem
    # volt elerheto. A zold gomb a listan a kapcsolodast jelentette, es
    # nem volt tobb szabad gomb, igy ezek kaptak sajat almenut. Igy a
    # kapcsolodas ket nyomas lett, de az almenu elso sora pont az, tehat
    # a megszokott "zold, zold" tovabbra is kapcsolodik.
    WIFI_PROFILE_ACTIONS = [
        ("connect", "Kapcsolodas erre a halozatra"),
        ("prefer", "Preferalt halozat: be / ki"),
        ("forget", "Halozat elfelejtese"),
    ]
    WIFI_ACTIONS = [
        ("scan", "Új hálózat"),
        ("refresh", "Allapot frissitese"),
    ]

    def _go_wifi(self):
        self.screen = "wifi"
        self.cursor = 0
        self.wifi_error = ""
        self._wifi_refresh()

    def _wifi_start(self, cimke, fuggveny):
        if self.wifi_worker is None:
            self.wifi_error = "A WiFi kezelo nem erheto el."
            return False
        if not self.wifi_worker.start(cimke, fuggveny):
            self._refuse("Mar fut egy WiFi muvelet: %s" % self.wifi_busy_label)
            return False
        self.wifi_busy_label = cimke
        return True

    def _wifi_refresh(self):
        def munka():
            allapot, hiba_a = self.wifi.status()
            profilok, hiba_p = self.wifi.profiles()
            return {"status": allapot, "profiles": profilok, "hiba": hiba_a or hiba_p}
        return self._wifi_start("Allapot lekerdezese", munka)

    def _wifi_scan(self):
        def munka():
            halozatok, hiba = self.wifi.scan()
            return {"networks": halozatok, "hiba": hiba}
        if self._wifi_start("Hálózatok keresése…", munka):
            self.screen = "wifi_scan"
            self.cursor = 0

    def network_indicator(self):
        """(Hálózatnév, jelerősség, felirat) a szerviz fejlécéhez."""
        status = self.network_status
        if status is None:
            return "", 0, "Wi-Fi ellenőrzése…"
        if not status:
            return "", 0, "Wi-Fi állapot nem elérhető"
        if status.get("state", "").split(" (", 1)[0].lower() != "connected":
            return "", 0, "Nincs Wi-Fi kapcsolat"
        name = status.get("ssid") or status.get("profile") or "Wi-Fi"
        signal = status.get("signal", "")
        strength = max(0, min(100, int(signal))) if signal.isdecimal() else 0
        return name, strength, "Csatlakozva"

    def _poll_network_indicator(self, now):
        worker = self.network_status_worker
        if worker is None:
            return
        result = worker.poll()
        if result is not None:
            value, error = result
            self.network_status = {} if error else value[0]
            self.network_status_next_at = now + self.NETWORK_REFRESH_SEC
        if (self.screen in ("main", "shutdown_confirm") or self.screen in self.GROUP_ITEMS):
            if (now >= self.network_status_next_at
                    and worker.start("Wi-Fi státusz", self.wifi.status)):
                self.network_status_next_at = now + self.NETWORK_REFRESH_SEC

    def _poll_wifi(self):
        """A tick() hivja minden kepkockaban."""
        if self.wifi_worker is None:
            return
        eredmeny = self.wifi_worker.poll()
        if eredmeny is None:
            return
        ertek, hiba = eredmeny
        self.wifi_busy_label = ""
        if hiba:
            self.wifi_error = "A csatlakozás váratlan hibával leállt." if self.wifi_joining else hiba
            if self.wifi_joining and self.screen == "wifi_add_psk":
                self.text_entry.reopen()
            self.wifi_joining = False
            self._play("error")
            return
        if not isinstance(ertek, dict):
            return
        self.wifi_error = ertek.get("hiba", "")
        if self.wifi_error:
            self._play("error")
        if "status" in ertek:
            self.wifi_status = ertek["status"]
        if "profiles" in ertek:
            self.wifi_profiles = ertek["profiles"]
            self.cursor = min(self.cursor, max(0, len(self.get_wifi_items()) - 1))
        if "networks" in ertek:
            self.wifi_networks = ertek["networks"]
            if self.screen == "wifi_scan":
                self.cursor = min(self.cursor, len(self.wifi_networks) + 1)
            if not self.wifi_error:
                self._play("wifi_scan_done")
        if "joined" in ertek:
            self.wifi_joining = False
            if ertek["joined"]:
                if self.screen in ("wifi_add_psk", "wifi_scan"):
                    self._discard_wifi_password()
                    self.screen = "wifi"
                    self.cursor = 0
                self.network_status_next_at = 0.0
            elif self.screen == "wifi_add_psk":
                self.text_entry.reopen()
                self.text_entry.reveal_until = 0.0
        if ertek.get("uzenet"):
            self.status_message = ertek["uzenet"]
            self._play("wifi_connected"
                       if ertek["uzenet"].startswith(("Kapcsolodva", "Csatlakozva"))
                       else "success")
        if ertek.get("frissits"):
            self._wifi_refresh()

    def get_wifi_items(self):
        """(fajta, cimke, adat) harmasok - elobb a profilok, aztan a muveletek."""
        elemek = []
        for profil in self.wifi_profiles:
            jelek = []
            if profil.get("aktiv"):
                jelek.append("AKTIV")
            if profil.get("prioritas", 0) >= 200:
                jelek.append("PREFERALT")
            if not profil.get("tartos"):
                jelek.append("nem tartos")
            if not profil.get("autoconnect"):
                jelek.append("auto ki")
            cimke = profil.get("nev", "?")
            if jelek:
                cimke += "   [" + ", ".join(jelek) + "]"
            cimke += "   prio %s" % profil.get("prioritas", 0)
            elemek.append(("profile", cimke, profil))
        for kulcs, cimke in self.WIFI_ACTIONS:
            elemek.append(("action", cimke, kulcs))
        return elemek

    def _wifi_cel_profil(self):
        """A muvelet celja: az almenuben a nevvel megjegyzett profil, a
        listan a kurzoron allo. Nev szerint keresunk, mert a lista a
        hatterbeli frissites utan ujrarendezodhet."""
        if self.screen in ("wifi_profile", "confirm") and self.wifi_profile_name:
            for profil in self.wifi_profiles:
                if profil.get("nev") == self.wifi_profile_name:
                    return profil
            return None
        kijelolt = self._wifi_kijelolt()
        if kijelolt is None or kijelolt[0] != "profile":
            return None
        return kijelolt[2]

    def get_wifi_profile_items(self):
        """Az almenu sorai - a preferalt sor kiirja a jelenlegi allast."""
        profil = self._wifi_cel_profil()
        elemek = []
        for kulcs, cimke in self.WIFI_PROFILE_ACTIONS:
            if kulcs == "prefer" and profil is not None:
                cimke = ("Preferalt halozat: BE -> ki"
                         if profil.get("prioritas", 0) >= 200
                         else "Preferalt halozat: ki -> BE")
            elemek.append((kulcs, cimke))
        return elemek

    def _handle_wifi_profile(self, event):
        elemek = self.get_wifi_profile_items()
        if event.key == pygame.K_ESCAPE:
            self.screen = "wifi"
            self.cursor = 0
        elif event.key == pygame.K_UP:
            self.cursor = (self.cursor - 1) % len(elemek)
        elif event.key == pygame.K_DOWN:
            self.cursor = (self.cursor + 1) % len(elemek)
        elif event.key == pygame.K_RETURN:
            kulcs, _cimke = elemek[self.cursor]
            if kulcs == "connect":
                self._wifi_connect_named()
            elif kulcs == "prefer":
                self._wifi_toggle_prefer()
            elif kulcs == "forget":
                self._wifi_forget()

    def _wifi_kijelolt(self):
        elemek = self.get_wifi_items()
        if not elemek:
            return None
        return elemek[min(self.cursor, len(elemek) - 1)]

    def _handle_wifi(self, event):
        elemek = self.get_wifi_items()
        count = max(1, len(elemek))
        if event.key == pygame.K_ESCAPE:
            self._go_parent()
        elif event.key == pygame.K_UP:
            self.cursor = (self.cursor - 1) % count
        elif event.key == pygame.K_DOWN:
            self.cursor = (self.cursor + 1) % count
        elif event.key == pygame.K_RETURN:
            self._activate_wifi_item()
        elif event.key == pygame.K_p:
            self._wifi_toggle_prefer()
        elif event.key in (pygame.K_DELETE, pygame.K_BACKSPACE):
            self._wifi_forget()

    def _activate_wifi_item(self):
        kijelolt = self._wifi_kijelolt()
        if kijelolt is None:
            return
        fajta, _, adat = kijelolt
        if fajta == "action":
            if adat == "scan":
                self._wifi_scan()
            elif adat == "refresh":
                self._wifi_refresh()
            return
        self.wifi_profile_name = adat.get("nev", "")
        self.screen = "wifi_profile"
        self.cursor = 0

    def _wifi_connect_named(self):
        adat = self._wifi_cel_profil()
        if adat is None:
            return
        if adat.get("aktiv"):
            self._refuse("Mar ezen a halozaton vagy.")
            return
        nev = adat.get("nev", "")

        def munka():
            ok, hiba = self.wifi.connect(nev)
            return {"hiba": hiba,
                    "uzenet": ("Kapcsolodva: %s" % nev) if ok else "",
                    "frissits": True}
        self._wifi_start("Kapcsolodas: %s" % nev, munka)

    def _wifi_toggle_prefer(self):
        adat = self._wifi_cel_profil()
        if adat is None:
            return
        if not adat.get("tartos"):
            self._refuse("Ezt a netplan generalja - a prioritasa nem mentheto.")
            return
        nev = adat.get("nev", "")
        preferalt = adat.get("prioritas", 0) >= 200

        def munka():
            if preferalt:
                ok, hiba = self.wifi.unprefer(nev)
                uzenet = "Mar nem preferalt: %s" % nev
            else:
                ok, hiba = self.wifi.prefer(nev)
                uzenet = "Preferalt halozat: %s" % nev
            return {"hiba": hiba, "uzenet": uzenet if ok else "", "frissits": True}
        self._wifi_start("Prioritas allitasa", munka)

    def _wifi_forget(self):
        """Megerositest ker. Korabban "nyomd meg megegyszer" volt, ami
        statuszsorban elrejtett masodik lepes; most ugyanaz a megerosito
        kepernyo jon, mint minden mas visszafordithatatlan muveletre."""
        adat = self._wifi_cel_profil()
        if adat is None:
            return
        if adat.get("aktiv"):
            self._refuse("Ez az eppen hasznalt halozat - elobb valts masikra.")
            return
        if not adat.get("tartos"):
            self._refuse("Ezt a netplan generalja, innen nem torolheto.")
            return
        nev = adat.get("nev", "")
        self.wifi_profile_name = nev
        self._ask_confirm("wifi_forget",
                          "Elfelejtsem ezt a halozatot: %s ?" % nev,
                          "Igen, elfelejtes",
                          self.screen,
                          detail="A jelszot ujra be kell majd irni.")

    def _do_wifi_forget(self):
        adat = self._wifi_cel_profil()
        if adat is None:
            return
        nev = adat.get("nev", "")

        def munka():
            ok, hiba = self.wifi.forget(nev)
            return {"hiba": hiba, "uzenet": ("Torolve: %s" % nev) if ok else "", "frissits": True}
        self._wifi_start("Torles: %s" % nev, munka)

    @staticmethod
    def wifi_security(network):
        value = network.get("biztonsag", "").casefold()
        if value in ("", "--", "nyilt", "nyílt", "open"):
            return "Nyílt"
        if ("802.1x" in value or "eap" in value or value == "wep"
                or "wpa3" in value and "wpa2" not in value):
            return "Külön beállítás"
        return "Védett"

    def wifi_scan_rows(self):
        rows = []
        for network in self.wifi_networks:
            ssid = network["ssid"]
            known = " · Mentve" if WifiManager.saved_profile(self.wifi_profiles, ssid) else ""
            security = self.wifi_security(network)
            detail = f"{network.get('jel', 0)}%{known}" if security == "Védett" else (
                f"{network.get('jel', 0)}% · {security}{known}")
            rows.append((ssid, detail, security != "Nyílt"))
        return rows + [("Lista frissítése", "", False),
                       ("Rejtett hálózat", "SSID megadása", False)]

    def _handle_wifi_scan(self, event):
        if self.wifi_joining:
            return
        count = len(self.wifi_networks) + 2
        if event.key == pygame.K_ESCAPE:
            self.screen = "wifi"
            self.cursor = 0
        elif event.key == pygame.K_UP:
            self.cursor = (self.cursor - 1) % count
        elif event.key == pygame.K_DOWN:
            self.cursor = (self.cursor + 1) % count
        elif event.key == pygame.K_RETURN and not self.wifi_busy_label:
            if self.cursor == len(self.wifi_networks):
                self._wifi_scan()
            elif self.cursor == len(self.wifi_networks) + 1:
                self.wifi_scan_cursor = self.cursor
                self.wifi_add_hidden = True
                self.wifi_add_ssid = ""
                self._begin_text_entry("wifi_add_ssid")
            else:
                network = self.wifi_networks[min(self.cursor, len(self.wifi_networks) - 1)]
                self.wifi_scan_cursor = self.cursor
                self.wifi_add_hidden = False
                self.wifi_add_ssid = network["ssid"]
                security = self.wifi_security(network)
                if WifiManager.saved_profile(self.wifi_profiles, self.wifi_add_ssid) or security == "Nyílt":
                    self._wifi_add_network("")
                elif security == "Védett":
                    self._begin_text_entry("wifi_add_psk")
                else:
                    self._refuse("Ehhez a hálózathoz külön Wi-Fi-profil kell.")

    def _wifi_add_network(self, password):
        ssid = self.wifi_add_ssid
        hidden = self.wifi_add_hidden
        if (password or not hidden and self.screen == "wifi_add_psk") and len(password) < 8:
            self._refuse("A Wi-Fi-jelszó legalább 8 karakter.")
            return False

        def munka():
            ok, hiba = self.wifi.join(ssid, password, hidden)
            return {"hiba": hiba, "uzenet": f"Csatlakozva: {ssid}" if ok else "",
                    "joined": ok, "frissits": ok}
        self.wifi_error = ""
        self.wifi_joining = self._wifi_start(f"Csatlakozás… {ssid}", munka)
        return self.wifi_joining

    # --- Hatterben futo szenzor-diagnosztikai naplozas -----------------

    def group_items(self, group):
        if group != "logs":
            return self.GROUP_ITEMS[group]
        reader = self.serial_reader
        active = getattr(reader, "sensor_logging_active", False)
        automatic = getattr(reader, "automatic_sensor_logging", False)
        full_on = getattr(reader, "full_logging_active", False)
        archived = self._archive_count()
        result = []
        for target, label in self.GROUP_ITEMS[group]:
            if target == "sensor_auto":
                label += " · BE" if automatic else " · KI"
            elif target == "sensor_logging":
                label = "Rögzítés leállítása" if active else "Kézi rögzítés indítása"
            elif target == "full_logging":
                label += " · BE" if full_on else " · KI"
            elif target == "log_upload":
                if self._upload_thread is not None and self._upload_thread.is_alive():
                    label += " · folyamatban"
                else:
                    waiting = self._pending_upload_count()
                    label += f" · {waiting} vár" if waiting else " · nincs új"
            elif target == "log_archive_clear":
                label += f" · {archived} db" if archived else " · üres"
            result.append((target, label))
        return result

    def sensor_logging_status(self):
        reader = self.serial_reader
        if getattr(reader, "sensor_logging_active", False):
            if getattr(reader, "sensor_logging_streaming", False):
                return "Rögzítés folyamatban", True
            return "Várakozás a firmware visszajelzésére", False
        if getattr(reader, "sensor_log_capture_error", ""):
            return "A rögzítés hibával leállt", False
        if getattr(reader, "automatic_sensor_logging", False):
            return "A következő játékindításra vár", False
        return "Automatikus rögzítés kikapcsolva", False

    # --- Teljes naplozas, feltoltes, archivum -------------------------
    #
    # A feltoltes kulso folyamat (tools/sync_diagnostic_logs.sh), ami halozat
    # fuggvenyeben 15+ masodpercig is futhat. Ezert SZALON fut: a kabinetben a
    # GUI megfagyasa ugy nezne ki, mintha lefagyott volna a gep. A tick()
    # szedi be az eredmenyt.

    # A szkript kilepesi kodjai magyarul. A kodokat a szkript feje dokumentalja.
    UPLOAD_EXIT_MESSAGES = {
        0:  "Feltoltes kesz",
        10: "Nincs beallitva a feltoltesi cel (/etc/default/cnc-logsync)",
        20: "A szerver most nem erheto el - a naplok megvannak, kesobb ujra",
        30: "A szerver nem enged be (SSH kulcs vagy gazdakulcs gond)",
        31: "Megszakadt a feltoltes - a naplok megmaradtak",
        32: "Nincs szabad hely a szerveren",
        40: "Feltoltve, de az archivalas nem sikerult",
        41: "Helyi hiba (tele a lemez vagy jogosultsag)",
    }
    UPLOAD_TIMEOUT_SEC = 180.0

    # Osztalyszintu alapertekek: a tesztek egy resze object.__new__()-val
    # kerüli meg a konstruktort, es a menu akkor sem hasalhat el, ha valaki
    # igy keszit peldanyt.
    _upload_thread = None
    _upload_result = None
    _file_count_cache = None
    # A tesztek object.__new__-val keszitenek peldanyt, igy az __init__
    # kimarad - ezeknek osztalyszinten is letezniuk kell.
    wifi = None
    wifi_worker = None
    network_status_worker = None
    network_status = None
    network_status_next_at = 0.0
    arduino_scan_enabled = False
    arduino_scan = None
    arduino_scan_at = 0.0
    arduino_ports = ()
    arduino_resolved = {}
    arduino_reconnect_pending = False
    firmware_target = "all"
    wifi_status = {}
    wifi_profiles = []
    wifi_networks = []
    wifi_error = ""
    wifi_busy_label = ""
    wifi_add_ssid = ""
    wifi_add_hidden = False
    wifi_scan_cursor = 0
    wifi_joining = False
    wifi_profile_name = ""
    # A szovegbeviteli kerek: a rampakkal ellentetben ez allapotmentes
    # inditasig, ezert osztalyszinten is adhato alapertek.
    text_entry = None
    # A tesztek object.__new__-val keszitenek peldanyt: hang nelkul is
    # mukodnie kell, ezert osztalyszinten None - a _play() ilyenkor nem
    # szolal meg, de nem is hibazik.
    sounds = None
    _sound_played = False
    # 0.0 = "meg nem nyult hozza senki": ilyenkor a magatol-kilepes nem
    # indul el. A tesztek object.__new__-val keszitenek peldanyt, azokban
    # ez igy soha nem lep ki varatlanul.
    last_input_at = 0.0
    last_input_was_cabinet = True
    # A magatol-kilepes ezeket vizsgalja meg minden kepkockan: ha valami
    # fut vagy nincs elmentve, nem lephet ki. Osztalyszinten is kellenek,
    # kulonben az object.__new__-val keszult peldanyokon elhasal.
    gui_update_worker = None
    analog_dirty = False
    analog_save_pending = False
    confirm_action = ""
    confirm_question = ""
    confirm_detail = ""
    confirm_yes = ""
    confirm_back = "main"
    confirm_back_cursor = 0
    confirm_cursor = 0
    # A hang-allapot ezt is olvassa minden esemenynel, ezert itt is kell.
    shutdown_cursor = 0
    _file_count_cache_at = 0.0

    # A menu minden kepkockan ujrarajzolodik, es a cimkekben benne van a
    # fajlok szama. Gyorsitotar nelkul ez masodpercenkent szaz feletti
    # listdir-t jelentene az SD-kartyan, puszta kozmetikaert.
    FILE_COUNT_CACHE_SEC = 1.0

    def _log_dir(self):
        reader = self.serial_reader
        if reader is not None and getattr(reader, "diagnostic_log_dir", None):
            return reader.diagnostic_log_dir
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        return os.path.join(root, "logs", "diagnostics")

    def _archive_dir(self):
        return os.path.join(self._log_dir(), "archive")

    def _active_log_names(self):
        """A naplozas eppen NYITOTT fajljainak neve.

        Ezeket nem szabad "varakozo" naplokent szamolni: a feltolto
        szkript szandekosan kihagyja oket (kor szerint szur, lasd
        tools/sync_diagnostic_logs.sh 1. lepes), ugyhogy a menu olyan
        fajlokat kinalt feltoltesre, amiket sosem vitt volna el. A
        naplozas elinditasa utan azonnal "2 var" allt a cimkeben.
        """
        reader = self.serial_reader
        if reader is None:
            return frozenset()
        nevek = set()
        utak = [getattr(reader, "sensor_log_path", None)]
        naplozo = getattr(reader, "session_logger", None)
        if naplozo is not None and getattr(naplozo, "active", False):
            utak.append(getattr(naplozo, "path", None))
        for ut in utak:
            if ut:
                nevek.add(os.path.basename(ut))
        return frozenset(nevek)

    @staticmethod
    def _count_files(directory, suffixes, exclude=()):
        try:
            return sum(1 for n in os.listdir(directory)
                       if n.endswith(suffixes) and n not in exclude and
                       os.path.isfile(os.path.join(directory, n)))
        except OSError:
            return 0

    def _file_counts(self):
        """(varakozo, archivalt) parost ad, masodpercenkent legfeljebb egyszer
        olvasva a lemezt."""
        now = time.monotonic()
        cached = self._file_count_cache
        if cached is not None and now - self._file_count_cache_at < self.FILE_COUNT_CACHE_SEC:
            return cached
        counts = (
            self._count_files(self._log_dir(), (".zip", ".gz", ".csv"),
                              exclude=self._active_log_names()),
            self._count_files(self._archive_dir(), (".zip", ".gz")),
        )
        self._file_count_cache = counts
        self._file_count_cache_at = now
        return counts

    def _invalidate_file_counts(self):
        """Feltoltes vagy torles utan ne egy masodpercig hazudjon a cimke."""
        self._file_count_cache = None

    def _archive_count(self):
        return self._file_counts()[1]

    def _pending_upload_count(self):
        return self._file_counts()[0]

    def _toggle_full_logging(self):
        reader = self.serial_reader
        if reader is None or not hasattr(reader, "start_full_logging"):
            self.status_message = "A teljes naplozas nem elerheto"
            return
        if getattr(reader, "full_logging_active", False):
            archive = reader.stop_full_logging()
            error = getattr(reader, "session_log_last_error", "")
            if archive is None:
                self.status_message = "Naplozas leallt (nem keletkezett fajl)"
            else:
                shown = self._display_sensor_log_path(archive)
                self.status_message = (f"Mentve: {shown}" if not error
                                       else f"Mentve: {shown} (figyelem: {error})")
            return
        path = reader.start_full_logging()
        if path is None:
            reason = getattr(reader, "session_log_last_error", "") or "ismeretlen hiba"
            self.status_message = f"Nem indult el: {reason}"
            return
        self.status_message = f"Teljes naplozas ON: {self._display_sensor_log_path(path)}"

    def _upload_env(self):
        """A systemd EnvironmentFile-t kezzel olvassuk be.

        A szkriptet a systemd timer rendesen az /etc/default/cnc-logsync-gel
        inditja, de a menubol mi hivjuk - ott nincs, aki betoltse. Ugyanazt a
        fajlt olvassuk, hogy ne legyen ket kulon igazsag a cel cimerol.
        """
        env = dict(os.environ)
        try:
            with open("/etc/default/cnc-logsync", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, _, value = line.partition("=")
                    env[key.strip()] = value.strip().strip('"').strip("'")
        except OSError:
            pass  # a szkript 10-es koddal fog panaszkodni, azt ki is irjuk
        return env

    def _start_log_upload(self):
        if self._upload_thread is not None and self._upload_thread.is_alive():
            self.status_message = "A feltoltes mar fut"
            return
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        script = os.path.join(root, "tools", "sync_diagnostic_logs.sh")
        if not os.path.isfile(script):
            self.status_message = "Hianyzik a feltolto szkript (tools/sync_diagnostic_logs.sh)"
            return
        self._upload_result = None
        self.status_message = "Feltoltes indul..."

        def run():
            try:
                proc = subprocess.run(
                    ["/bin/sh", script],          # /bin/sh-val hivjuk, igy a
                    capture_output=True,          # hianyzo +x bit sem allit meg
                    text=True,
                    timeout=self.UPLOAD_TIMEOUT_SEC,
                    env=self._upload_env(),
                )
                self._upload_result = (proc.returncode, proc.stdout, proc.stderr)
            except subprocess.TimeoutExpired:
                self._upload_result = (-1, "", "idotullepes")
            except OSError as exc:
                self._upload_result = (-2, "", str(exc))
            except Exception as exc:              # sosem olhet meg szalat nemán
                self._upload_result = (-3, "", str(exc))

        self._upload_thread = threading.Thread(target=run, daemon=True)
        self._upload_thread.start()

    def _poll_log_upload(self):
        result = self._upload_result
        if result is None:
            return
        self._upload_result = None
        self._invalidate_file_counts()
        code, out, err = result
        if code == -1:
            self.status_message = (f"A feltoltes {int(self.UPLOAD_TIMEOUT_SEC)} mp "
                                   "utan sem fejezodott be - megszakitva")
            return
        if code == -2:
            self.status_message = f"A feltolto szkript nem indithato: {err}"
            return
        if code == -3:
            self.status_message = f"Varatlan hiba a feltoltesnel: {err}"
            return
        base = self.UPLOAD_EXIT_MESSAGES.get(code)
        if base is None:
            detail = (err or out).strip().splitlines()
            self.status_message = (f"Ismeretlen hiba ({code})"
                                   + (f": {detail[-1]}" if detail else ""))
            return
        if code == 0:
            # A szkript utolso sora mondja meg, hany fajl ment at.
            tail = [l for l in out.strip().splitlines() if l.strip()]
            self.status_message = tail[-1] if tail else base
        else:
            self.status_message = base

    def _clear_log_archive(self):
        """Megerositest ker - ugyanazon a kepernyon, mint minden mas
        visszafordithatatlan muvelet. Korabban "nyomd meg megegyszer" volt,
        statuszsorban elrejtett masodik lepeskent."""
        count = self._archive_count()
        if count == 0:
            self._refuse("Az archivum ures")
            return
        self._ask_confirm("log_archive_clear",
                          "Torlod a %d archivalt naplot?" % count,
                          "Igen, torles", self.screen,
                          detail="Csak a MAR FELTOLTOTT naplok archivuma.")

    def _do_clear_log_archive(self):
        removed = 0
        failed = 0
        directory = self._archive_dir()
        try:
            names = os.listdir(directory)
        except OSError as exc:
            self.status_message = f"Az archivum nem olvashato: {exc}"
            return
        for name in names:
            path = os.path.join(directory, name)
            if not os.path.isfile(path):
                continue
            try:
                os.remove(path)
                removed += 1
            except OSError:
                failed += 1
        self._invalidate_file_counts()
        self.status_message = (f"Torolve: {removed} naplo"
                               + (f", {failed} nem torolheto" if failed else ""))

    @staticmethod
    def _display_sensor_log_path(path):
        if not path:
            return "?"
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        try:
            return os.path.relpath(path, project_root)
        except (OSError, ValueError):
            return path

    def _toggle_sensor_logging(self):
        reader = self.serial_reader
        if reader is None or not hasattr(reader, "start_sensor_logging"):
            self.status_message = "A szenzor naplozas nem elerheto"
            return

        if getattr(reader, "sensor_logging_active", False):
            path = reader.stop_sensor_logging()
            shown = self._display_sensor_log_path(path)
            error = getattr(reader, "sensor_log_last_error", "")
            self.status_message = (
                f"Mentve: {shown}" if not error
                else f"Mentve: {shown} (figyelem: {error})"
            )
            return

        path = reader.start_sensor_logging()
        if path:
            shown = self._display_sensor_log_path(path)
            waiting = getattr(reader, "sensor_log_last_error", "")
            self.status_message = (
                f"Naplozas ON: {shown}" if not waiting
                else f"Naplozas ON, kapcsolodasra var: {shown}"
            )
        else:
            reason = getattr(reader, "sensor_log_last_error", "ismeretlen hiba")
            self.status_message = f"Nem indult el: {reason}"

    def _toggle_automatic_sensor_logging(self):
        reader = self.serial_reader
        if reader is None:
            self._refuse("A szenzornaplózás nem érhető el.")
            return
        enabled = not reader.automatic_sensor_logging
        try:
            reader.set_automatic_sensor_logging(enabled)
        except OSError as exc:
            self._refuse(f"A beállítás nem menthető: {exc}")
            return
        self._play("confirm")
        self.status_message = ("Automatikus naplózás bekapcsolva." if enabled
                               else "Automatikus naplózás kikapcsolva.")

    def handle_sensor_log_event(self, event):
        """A firmware START/STOP nyugtazasainak menu-statusza."""
        if event.kind == "SENSOR_LOG_STARTED":
            if getattr(self.serial_reader, "sensor_logging_active", False):
                self.status_message = "Szenzor naplozas aktiv - jatek kozben is fut"
        elif event.kind == "SENSOR_LOG_STOPPED":
            path = getattr(self.serial_reader, "last_sensor_log_path", None)
            self.status_message = (
                f"Mentve: {self._display_sensor_log_path(path)}"
            )
        elif event.kind == "SENSOR_LOG_ERROR":
            reason = event.args[0] if event.args else "?"
            self.status_message = f"Szenzor naplozasi hiba: {reason}"

    # --- Analog bemenet-teszt -------------------------------------------
    # A firmware csak attractban engedi (AT_ERR,BUSY kulonben), es magatol
    # leall, ha a gep jatekba lep - lasd h_analog_test.ino.

    def _enter_analog_test(self):
        self.screen = "analog_test"
        self.cursor = 0
        self.analog_names = []
        self.analog_values = []
        self.analog_thresholds = []
        self.analog_thresholds_saved = []
        self.analog_dirty = False
        self.analog_save_pending = False
        self.analog_save_snapshot = None
        self.analog_save_attempts = 0
        self.analog_save_next_retry = 0.0
        self.analog_save_deadline = 0.0
        self.analog_last_update = 0.0
        self.analog_streaming = False
        self._reset_analog_accel()
        if self.serial_reader is None:
            self.status_message = "Nincs soros kapcsolat"
            return
        self._start_analog_stream()

    def _start_analog_stream(self):
        if self.serial_reader is None:
            self.status_message = "Nincs soros kapcsolat"
            self.analog_streaming = False
            return
        self.analog_streaming = self.serial_reader.send_raw("AT,START\n")
        self.status_message = (
            "Kapcsolodas a firmware-hez..."
            if self.analog_streaming
            else "A parancs nem ment ki - R: ujraprobalas"
        )

    def _leave_analog_test_if_needed(self):
        if self.screen == "analog_test" and self.analog_streaming:
            if self.serial_reader is not None:
                self.serial_reader.send_raw("AT,STOP\n")
            self.analog_streaming = False

    def handle_analog_event(self, event):
        """A firmware AT_* valaszai (a state_machine iranyitja ide)."""
        kind = event.kind
        if kind == "ANALOG_INFO":
            self.analog_names = list(event.args[0])
            self.status_message = f"{len(self.analog_names)} szenzor"
        elif kind == "ANALOG_VALUES":
            self.analog_values = list(event.args[0])
            self.analog_last_update = time.time()
        elif kind == "ANALOG_THRESHOLDS":
            self.analog_thresholds = list(event.args[0])
            self.analog_thresholds_saved = list(self.analog_thresholds)
            self.analog_dirty = False
        elif kind == "ANALOG_SAVED":
            saved = self.analog_save_snapshot or self.analog_thresholds
            self.analog_thresholds_saved = list(saved)
            self.analog_dirty = self.analog_thresholds != self.analog_thresholds_saved
            self.analog_save_pending = False
            self.analog_save_snapshot = None
            self.analog_save_attempts = 0
            self.analog_save_next_retry = 0.0
            self.analog_save_deadline = 0.0
            self.status_message = "Minden kuszob elmentve az EEPROM-ba"
        elif kind == "ANALOG_ERROR":
            self.analog_save_pending = False
            self.analog_save_snapshot = None
            self.analog_save_attempts = 0
            self.analog_save_next_retry = 0.0
            self.analog_save_deadline = 0.0
            reason = event.args[0] if event.args else "?"
            if reason == "BUSY":
                self.status_message = "A gep nem attractban van - eloszor fejezd be a jatekot"
            elif reason == "RANGE":
                self.status_message = "Ervenytelen ertek (0-1023)"
            else:
                self.status_message = f"Firmware hiba: {reason}"
        elif kind == "ANALOG_STOPPED":
            self.analog_streaming = False

    def _ramp(self, nev, lepesek):
        """A gyorsitas-szamolo peldanya, elso hasznalatkor letrehozva.

        Szandekosan kesleltetve: a menutesztek egy resze object.__new__-val
        keruli meg a konstruktort (lasd az osztalyszintu alapertekeket
        fentebb), es egy belso atszervezes ne kenyszeritse at mindet.
        Osztalyszintu peldany nem jo, mert azt minden menu megosztana.
        """
        rampa = self.__dict__.get(nev)
        if rampa is None:
            rampa = PressRamp(lepesek, self.ANALOG_ACCEL_WINDOW_SEC)
            setattr(self, nev, rampa)
        return rampa

    def _analog_ramp_obj(self):
        return self._ramp("_analog_ramp", self.ANALOG_ACCEL_STEPS)

    def _wheel_ramp_obj(self):
        return self._ramp("_wheel_ramp", self.WHEEL_ACCEL_STEPS)

    def _reset_analog_accel(self):
        self._analog_ramp_obj().reset()

    def _analog_accel_step(self, direction, now=None):
        """A koppintas-sorozat hosszabol ad lepteket: 1 -> 5 -> 10.

        Az elso nehany leutes szandekosan finom, hogy pontosan be lehessen
        allni egy ertekre; csak a kitartott kopogtatas valt durvara.
        Iranyvaltas vagy egy rovid szunet visszaallitja finomra, tehat a
        tulfutas utan azonnal van mibol visszalepni. A szamolas a kozos
        PressRamp-ban van (ugyanazt hasznalja a szovegbeviteli kerek is);
        az orat szandekosan innen adjuk at, nem ott kerdezzuk le.
        """
        now = time.monotonic() if now is None else now
        return self._analog_ramp_obj().step(direction, now)

    def _step_analog_threshold(self, direction):
        """Egy kabinet-leutes hatasa a kurzoron levo kuszobre.

        Durva lepesnel a leptek racara igazodunk (87 -> 85 -> 80 -> ...).
        Igy a kerek celertek - tipikusan epp az, amit a szerelo akar -
        pontosan elerheto, es nem kell a vegen egyesevel visszahangolni.
        """
        step = self._analog_accel_step(direction)
        idx = self.cursor
        if not self.analog_thresholds or not 0 <= idx < len(self.analog_thresholds):
            return
        self._play("tick")
        if step == 1:
            self._adjust_analog_threshold(direction)
            return
        current = self.analog_thresholds[idx]
        if direction < 0:
            target = ((current - 1) // step) * step
        else:
            target = ((current + step) // step) * step
        self._adjust_analog_threshold(target - current)

    def _adjust_analog_threshold(self, delta):
        if self.analog_save_pending:
            self.status_message = "Varj, amig a mentes befejezodik"
            return
        if not self.analog_thresholds:
            return
        idx = self.cursor
        if not 0 <= idx < len(self.analog_thresholds):
            return
        new_value = max(0, min(1023, self.analog_thresholds[idx] + delta))
        if new_value == self.analog_thresholds[idx]:
            return
        self.analog_thresholds[idx] = new_value
        self.analog_dirty = self.analog_thresholds != self.analog_thresholds_saved
        self.status_message = "Nincs mentve - S: osszes kuszob mentese"

    def _save_analog_thresholds(self):
        """Az osszes kuszobot egyetlen, atomi firmware-paranccsal menti.

        A nyilak csak a GUI helyi masolatat allitjak. Igy nincs billentyunkent
        EEPROM-iras, es kesve visszaerkezo nyugtazas sem tudja felulirni az
        eppen szerkesztett erteket.
        """
        if not self.analog_thresholds or self.serial_reader is None:
            self.status_message = "Nincs mentheto adat vagy soros kapcsolat"
            return
        if self.analog_save_pending:
            self.status_message = "A mentes mar folyamatban van"
            return
        self.analog_save_pending = True
        self.analog_save_snapshot = list(self.analog_thresholds)
        self.analog_save_attempts = 0
        now = time.monotonic()
        self.analog_save_next_retry = now
        self.analog_save_deadline = now + self.ANALOG_SAVE_TIMEOUT_SEC
        self._service_analog_save(now)

    def tick(self, now=None):
        """Ujrakuldi az EEPROM-parancsot, amig nyugtazas vagy timeout nem jon."""
        most = time.monotonic() if now is None else now
        self._poll_log_upload()
        self._poll_wifi()
        self._poll_network_indicator(most)
        if self.arduino_scan_enabled:
            self._poll_arduino_scan(most)
        self._service_idle_exit(most)
        if self.screen != "analog_test" or not self.analog_save_pending:
            return
        self._service_analog_save(most)

    def _service_analog_save(self, now):
        if now >= self.analog_save_deadline:
            self.analog_save_pending = False
            self.analog_save_snapshot = None
            self.status_message = "Nincs firmware nyugtazas - S: ujraprobalas"
            return
        if now < self.analog_save_next_retry:
            return
        if self.serial_reader is None or self.analog_save_snapshot is None:
            self.analog_save_next_retry = now + self.ANALOG_SAVE_RETRY_SEC
            self.status_message = "Varakozas a soros kapcsolatra..."
            return
        payload = ",".join(str(value) for value in self.analog_save_snapshot)
        self.analog_save_attempts += 1
        self.analog_save_next_retry = now + self.ANALOG_SAVE_RETRY_SEC
        sent = self.serial_reader.send_raw(f"AT,SAVE,{payload}\n")
        self.status_message = (
            f"Mentes az EEPROM-ba... ({self.analog_save_attempts}. proba)"
            if sent else "Varakozas a soros kapcsolatra..."
        )

    def analog_save_row(self):
        """A szenzorok utani MENTES sor indexe, vagy None, ha nincs adat.

        A kabinetnek nincs tobb szabad gombja: bal/jobb a kuszobot allitja, a
        zold a kovetkezo sorra lep, a piros kilep. Az "S" mentes igy csak
        billentyuzetrol volt elerheto - vagyis a kabinet gombjaival be lehetett
        allitani egy kuszobot, de elmenteni NEM, es a kovetkezo bootkor az
        egesz munka elveszett. Ezert a lista utolso sora maga a mentes akcio;
        ugyanazt a mintat hasznalja, mint a hiscore-tabla reset sora.
        """
        sensors = max(len(self.analog_names), len(self.analog_thresholds))
        return sensors if sensors else None

    def _handle_analog_test(self, event):
        save_row = self.analog_save_row()
        count = 0 if save_row is None else save_row + 1
        if event.key == pygame.K_ESCAPE:
            self._leave_analog_test_if_needed()
            self._go_parent()
        elif event.key == pygame.K_r:
            self._start_analog_stream()
        elif not count:
            return
        elif event.key == pygame.K_UP:
            self.cursor = (self.cursor - 1) % count
            self._reset_analog_accel()
        elif event.key == pygame.K_DOWN:
            self.cursor = (self.cursor + 1) % count
            self._reset_analog_accel()
        elif event.key == pygame.K_LEFT:
            if self.cursor != save_row:
                self._step_analog_threshold(-1)
        elif event.key == pygame.K_RIGHT:
            if self.cursor != save_row:
                self._step_analog_threshold(1)
        elif event.key == pygame.K_PAGEDOWN:
            self._reset_analog_accel()
            self._adjust_analog_threshold(-10)
        elif event.key == pygame.K_PAGEUP:
            self._reset_analog_accel()
            self._adjust_analog_threshold(10)
        elif event.key == pygame.K_s:
            self._save_analog_thresholds()
        elif event.key == pygame.K_RETURN:
            if self.cursor == save_row:
                self._save_analog_thresholds()
                return
            if getattr(event, "cabinet", False):
                self.cursor = (self.cursor + 1) % count
                return
            # A jelenlegi mert ertek koze allitas: gyors "tanitas" - a mert
            # ertek es a kuszob kozotti felezopontot veszi at.
            if self.cursor < len(self.analog_values) and self.cursor < len(self.analog_thresholds):
                measured = self.analog_values[self.cursor]
                target = max(0, min(1023, measured + 40))
                delta = target - self.analog_thresholds[self.cursor]
                self._adjust_analog_threshold(delta)

    def _handle_hiscore_edit(self, event):
        # The final row is the full-table reset action.  This replaces the old
        # dedicated F8 entry without hiding destructive behaviour behind a
        # single blind shortcut.
        score_count = len(self.score_manager.scores)
        count = score_count + 1
        if event.key == pygame.K_UP:
            self.cursor = (self.cursor - 1) % count
        elif event.key == pygame.K_DOWN:
            self.cursor = (self.cursor + 1) % count
        elif event.key in (pygame.K_DELETE, pygame.K_RETURN):
            if self.cursor == score_count:
                self._ask_confirm(
                    "hiscore_reset",
                    "Biztosan torlod az OSSZES hiscore-t?",
                    "Igen, mind a %d torlese" % score_count,
                    "hiscore_edit",
                    detail="Ez nem vonhato vissza.")
            elif score_count:
                self._pending_delete_index = self.cursor
                bejegyzes = self.score_manager.scores[self.cursor]
                self._ask_confirm(
                    "hiscore_delete",
                    "Torlod: %s  %s ?" % (bejegyzes["name"],
                                          f"{bejegyzes['score']:,}"),
                    "Igen, torles",
                    "hiscore_edit")
        elif event.key == pygame.K_ESCAPE:
            # Egy nyomas = egy szint vissza, mint minden mas kepernyon.
            # Korabban innen egyenesen az attract-loopba lepett ki, ami a
            # gep elott allva csapda volt: ugyanaz a piros gomb hol egy
            # szintet lepett, hol kivagott a menubol.
            self._go_parent()

    def _do_hiscore_delete(self):
        if self._pending_delete_index is not None:
            self.score_manager.remove_at(self._pending_delete_index)
            self.status_message = "Torolve!"
            self.cursor = max(0, min(self.cursor,
                                     len(self.score_manager.scores) - 1))
        self._pending_delete_index = None

    def _do_hiscore_reset(self):
        self.score_manager.reset()
        self.status_message = "Az osszes hiscore torolve!"
        self.cursor = len(self.score_manager.scores)

    def thanks_rows(self):
        """A nevek, es utanuk egy sorban maga az "uj nev" muvelet.

        Korabban az "A" (felvetel) es a "Del" (torles) csak billentyuzeten
        letezett, vagyis a kabinetbol ez a kepernyo csak olvashato volt.
        """
        return len(self.thanks_manager.names) + 1

    def _handle_thanks_edit(self, event):
        count = self.thanks_rows()
        add_row = count - 1
        if event.key == pygame.K_UP:
            self.cursor = (self.cursor - 1) % count
        elif event.key == pygame.K_DOWN:
            self.cursor = (self.cursor + 1) % count
        elif event.key == pygame.K_a:
            self._begin_text_entry("thanks_add_input")
        elif event.key == pygame.K_RETURN and self.cursor == add_row:
            self._begin_text_entry("thanks_add_input")
        elif (event.key in (pygame.K_RETURN, pygame.K_DELETE)
                and self.cursor != add_row):
            self._ask_confirm(
                "thanks_delete",
                "Torlod ezt a nevet: %s ?"
                % self.thanks_manager.names[self.cursor],
                "Igen, torles",
                "thanks_edit")
        elif event.key == pygame.K_ESCAPE:
            self._go_parent()

    def _do_thanks_delete(self):
        if 0 <= self.cursor < len(self.thanks_manager.names):
            self.thanks_manager.remove_at(self.cursor)
            self.status_message = "Torolve!"
            self.cursor = max(0, min(self.cursor, self.thanks_rows() - 1))

    # --- Szovegbevitel: Thanks nev, WiFi SSID, WiFi jelszo -------------
    #
    # Mind a harom ugyanezt az utat hasznalja. Korabban csak az
    # event.unicode-bol gyujtott buffer volt, vagyis a kabinetbol
    # (negy gomb, unicode nelkul) EGYIKET SEM lehetett kitolteni. A
    # text_entry.py kereke adja a gombos utat; a billentyuzetes gepeles
    # valtozatlanul megmarad, mert szerelokozben az gyorsabb.

    # kepernyo: (max hossz, legyenek-e jelek a kerekben, legrovidebb, csillagozva)
    TEXT_ENTRY_SCREENS = {
        "thanks_add_input": (24, False, 0, False),
        # Az SSID also hatarat szandekosan nem a kerek nezi: a
        # _commit_text_entry beszedesebb hibat ad ("Az SSID nem lehet ures").
        "wifi_add_ssid": (32, True, 0, False),
        "wifi_add_psk": (64, True, 0, True),
    }

    def _discard_wifi_password(self):
        if getattr(self, "screen", "") == "wifi_add_psk" and self.text_entry is not None:
            self.text_entry.reset(masked=True)
        reader = getattr(self, "serial_reader", None)
        if reader is not None:
            reader.private_service_input = False

    def _begin_text_entry(self, screen, text=""):
        hossz, jelek, minimum, maszk = self.TEXT_ENTRY_SCREENS[screen]
        self.text_entry = PasswordEntryController() if maszk else TextEntryController()
        reader = getattr(self, "serial_reader", None)
        if reader is not None:
            reader.private_service_input = maszk
        self.text_entry.reset(text=text, max_length=hossz, symbols=jelek,
                              min_length=minimum, masked=maszk)
        self._wheel_ramp_obj().reset()
        self.screen = screen
        self.cursor = 0

    def _handle_text_entry(self, event):
        """Kabinet-gombok ES billentyuzet egy helyen.

        Kabinetbol: bal/jobb forgatja a kereket, a zold gomb a kijelolt
        tokent hajtja vegre (betu, DEL, KESZ...). Billentyuzeten az Enter
        kozvetlenul a KESZ, kulonben a gepeles megallna a kerek allasan.
        """
        if event.key == pygame.K_ESCAPE:
            self._cancel_text_entry()
            return
        if event.key in (pygame.K_LEFT, pygame.K_RIGHT):
            irany = -1 if event.key == pygame.K_LEFT else 1
            lepes = self._wheel_ramp_obj().step(irany, time.monotonic())
            self.text_entry.move(irany * lepes)
            self._play("tick")
            return
        self._wheel_ramp_obj().reset()
        if event.key == pygame.K_RETURN:
            if getattr(event, "cabinet", False):
                eredmeny = self.text_entry.activate()
            else:
                eredmeny = self.text_entry.finish()
            if eredmeny == "ok":
                if not self._commit_text_entry():
                    self.text_entry.reopen()
            elif self.text_entry.message:
                self._refuse(self.text_entry.message)
            return
        if event.key == pygame.K_BACKSPACE:
            self.text_entry.backspace()
            return
        betu = getattr(event, "unicode", "")
        if betu and betu.isprintable():
            if not self.text_entry.type_char(betu):
                self._refuse(self.text_entry.message)

    _handle_thanks_add_input = _handle_text_entry
    _handle_wifi_add_ssid = _handle_text_entry
    _handle_wifi_add_psk = _handle_text_entry

    def _cancel_text_entry(self):
        """Piros gomb: egy szintet vissza (nem a fomenube)."""
        vissza = {
            "thanks_add_input": "thanks_edit",
            "wifi_add_ssid": "wifi_scan",
            "wifi_add_psk": "wifi_add_ssid" if self.wifi_add_hidden else "wifi_scan",
        }
        cel = vissza.get(self.screen, "main")
        self._discard_wifi_password()
        if cel == "wifi_add_ssid":
            self._begin_text_entry("wifi_add_ssid", text=self.wifi_add_ssid)
            return
        self.screen = cel
        self.cursor = self.wifi_scan_cursor if cel == "wifi_scan" else 0

    def _commit_text_entry(self):
        """A kesz szoveg atvetele. False = a szoveg nem jo, maradunk itt."""
        szoveg = self.text_entry.text
        if self.screen == "thanks_add_input":
            if szoveg.strip():
                self.thanks_manager.add(szoveg.strip())
                self.status_message = "Hozzaadva!"
            self.screen = "thanks_edit"
            self.cursor = 0
            return True
        if self.screen == "wifi_add_ssid":
            if not szoveg.strip():
                self._refuse("Az SSID nem lehet ures.")
                return False
            self.wifi_add_ssid = szoveg.strip()
            self._begin_text_entry("wifi_add_psk")
            return True
        if self.screen == "wifi_add_psk":
            if len(szoveg) == 64 and any(ch not in "0123456789abcdefABCDEF" for ch in szoveg):
                self._refuse("A 64 karakteres Wi-Fi-kulcs csak hexadecimális lehet.")
                return False
            self.text_entry.reveal_until = 0.0
            return self._wifi_add_network(szoveg)
        return True

    def _handle_input_test(self, event):
        if event.key == pygame.K_ESCAPE:
            self._go_parent()

    def _handle_find_arduino(self):
        self.screen = "arduino_ports"
        self.cursor = 0
        self.arduino_scan_at = 0.0

    def _poll_arduino_scan(self, now):
        if now < self.arduino_scan_at or (self.arduino_scan and self.arduino_scan.is_alive()):
            return
        self.arduino_scan_at = now + self.ARDUINO_REFRESH_SEC

        def scan():
            try:
                self.arduino_ports = tuple(arduino_port.list_boards())
                self.arduino_resolved = arduino_port.resolve_boards(self.arduino_ports)
            except (OSError, ValueError, subprocess.SubprocessError):
                self.arduino_ports = ()
                self.arduino_resolved = {}

        self.arduino_scan = threading.Thread(target=scan, daemon=True)
        self.arduino_scan.start()

    def arduino_labels(self):
        mega_live = getattr(getattr(self, "serial_reader", None), "connected", False)
        return [
            ("Mega", "Csatlakozva" if mega_live else
             "Elérhető" if "mega" in self.arduino_resolved else "Nincs kapcsolat",
             mega_live or "mega" in self.arduino_resolved),
            ("Uno", "Elérhető" if "uno" in self.arduino_resolved else "Nincs kapcsolat",
             "uno" in self.arduino_resolved),
        ]

    def arduino_port_rows(self):
        return [f"{label} · {self.arduino_resolved[role].address}" if role in self.arduino_resolved
                else f"{label} · nincs azonosított port"
                for role, label in arduino_port.BOARD_LABEL.items()]

    def arduino_binding_label(self):
        return arduino_port.BOARD_LABEL.get(getattr(self, "arduino_role", ""), "Arduino")

    def _handle_arduino_ports(self, event):
        if event.key == pygame.K_ESCAPE:
            self.screen = "system"
            self.cursor = next(i for i, item in enumerate(self.GROUP_ITEMS["system"])
                               if item[0] == "find_arduino")
        elif event.key in (pygame.K_UP, pygame.K_DOWN):
            self.cursor = 1 - self.cursor
        elif event.key == pygame.K_RETURN:
            self.arduino_role = tuple(arduino_port.BOARD_LABEL)[self.cursor]
            self.arduino_candidates = tuple(
                board for board in self.arduino_ports if board.identity
                and (not board.roles or self.arduino_role in board.roles)
            )
            if not self.arduino_candidates:
                self._refuse("Nincs kiválasztható USB-port.")
                return
            self.screen = "arduino_bind"
            self.cursor = 0

    def _handle_arduino_bind(self, event):
        if event.key == pygame.K_ESCAPE:
            self.screen = "arduino_ports"
            self.cursor = tuple(arduino_port.BOARD_LABEL).index(self.arduino_role)
        elif event.key in (pygame.K_UP, pygame.K_DOWN):
            direction = -1 if event.key == pygame.K_UP else 1
            self.cursor = (self.cursor + direction) % len(self.arduino_candidates)
        elif event.key == pygame.K_RETURN:
            board = self.arduino_candidates[self.cursor]
            if board not in self.arduino_ports:
                self._refuse("A kiválasztott panel már nem elérhető.")
                return
            try:
                arduino_port.bind_board(self.arduino_role, board)
            except (OSError, ValueError) as exc:
                self._refuse(str(exc))
                return
            self.arduino_resolved = arduino_port.resolve_boards(self.arduino_ports)
            self.arduino_reconnect_pending = self.arduino_role == "mega"
            self.status_message = f"{arduino_port.BOARD_LABEL[self.arduino_role]} portja mentve."
            self.screen = "arduino_ports"
            self.cursor = tuple(arduino_port.BOARD_LABEL).index(self.arduino_role)

    def _handle_serial_monitor(self, event):
        if event.key == pygame.K_ESCAPE:
            self._go_parent()

    def particle_reset_row(self):
        """Az utolso parameter utani sor maga a visszaallitas muvelete.
        Korabban csak az "R" billentyu volt, ami a kabinetben nem letezik."""
        return len(self.particle_settings.keys_in_order())

    def _handle_particle_editor(self, event):
        keys = self.particle_settings.keys_in_order()
        reset_row = self.particle_reset_row()
        count = reset_row + 1
        if event.key == pygame.K_UP:
            self.cursor = (self.cursor - 1) % count
        elif event.key == pygame.K_DOWN:
            self.cursor = (self.cursor + 1) % count
        elif event.key in (pygame.K_LEFT, pygame.K_RIGHT):
            # A muvelet-soron a bal/jobb ne alllitson erteket: kulonben az
            # egy sorral feljebbi parametert hangolna at eszrevetlenul.
            if self.cursor != reset_row:
                irany = -1 if event.key == pygame.K_LEFT else +1
                self.particle_settings.adjust(keys[self.cursor], irany)
                self._play("tick")
        elif event.key == pygame.K_RETURN and self.cursor == reset_row:
            self._ask_confirm(
                "particle_reset",
                "Visszaallitod az alapertelmezett reszecske-ertekeket?",
                "Igen, alapertelmezes", "particle_editor")
        elif event.key == pygame.K_RETURN and getattr(event, "cabinet", False):
            self.cursor = (self.cursor + 1) % count
        elif event.key == pygame.K_r:
            self._do_particle_reset()
        elif event.key == pygame.K_ESCAPE:
            self._go_parent()

    def _do_particle_reset(self):
        self.particle_settings.reset_defaults()
        self.status_message = "Alapertelmezesek visszaallitva!"

    def _handle_minigame_difficulty(self, event):
        if self.minigame_settings is None:
            if event.key == pygame.K_ESCAPE:
                self._go_parent()
            return
        games = self.minigame_settings.GAMES
        reset_row = len(games)
        count = reset_row + 1
        if event.key == pygame.K_UP:
            self.cursor = (self.cursor - 1) % count
        elif event.key == pygame.K_DOWN:
            self.cursor = (self.cursor + 1) % count
        elif event.key in (pygame.K_LEFT, pygame.K_RIGHT):
            if self.cursor != reset_row:
                game_id, _label = games[self.cursor]
                direction = -1 if event.key == pygame.K_LEFT else 1
                self.minigame_settings.adjust_difficulty(game_id, direction)
                self.status_message = (
                    f"{self.minigame_settings.difficulty_label(game_id)} elmentve"
                )
                self._play("tick")
        elif event.key == pygame.K_RETURN and self.cursor == reset_row:
            self._ask_confirm(
                "minigame_reset",
                "Minden minijatek NORMAL nehezsegre all?",
                "Igen, mind NORMAL", "minigame_difficulty")
        elif event.key == pygame.K_RETURN and getattr(event, "cabinet", False):
            self.cursor = (self.cursor + 1) % count
        elif event.key == pygame.K_r:
            game_id, _label = games[self.cursor]
            self.minigame_settings.reset_normal(game_id)
            self.status_message = "NORMAL visszaallitva"
        elif event.key == pygame.K_ESCAPE:
            self._go_parent()

    def _do_minigame_reset(self):
        for game_id, _label in self.minigame_settings.GAMES:
            self.minigame_settings.reset_normal(game_id)
        self.status_message = "Minden minijatek NORMAL"


    # --- Light test (fenyeffekt teszt a gepen, soros LT parancsokkal) ---

    def _load_effect_list(self):
        """(id, nev) parok az effect_data.h bakedEffects tablajabol.
        A 'fx_' adat-pointer teszi egyertelmuve, hogy tabla-sort matchelunk
        (nem a struct-definiciot vagy kommentet)."""
        effects = []
        try:
            with open(LIGHT_EFFECTS_HEADER, "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
            for m in re.finditer(r'\{\s*(\d+)\s*,\s*"([^"]*)"\s*,\s*fx_', text):
                effects.append((int(m.group(1)), m.group(2)))
        except OSError:
            pass
        return effects

    def _send_light_test(self, effect_id):
        """LT,<id> + sorvege - a firmware nem-blokkolo olvasoja \\n-ig gyujt."""
        if self.serial_reader is not None:
            self.serial_reader.send_raw(f"LT,{effect_id}\n")

    def _send_light_stop(self):
        if self.serial_reader is not None:
            self.serial_reader.send_raw("LT,S\n")

    def _enter_light_test(self):
        self.light_effects = self._load_effect_list()
        self.screen = "light_test"
        self.cursor = 0
        if self.light_effects:
            self._send_light_test(self.light_effects[0][0])
            eid, name = self.light_effects[0]
            self.status_message = f"Jatszik: {name} (ID {eid})"
        else:
            self.status_message = "Nincs effekt (effect_data.h nem talalhato/ures)"

    def _leave_light_test_if_needed(self):
        """Ha a light-test kepernyon vagyunk, allitsuk le a firmware loopjat."""
        if self.screen == "light_test":
            self._send_light_stop()

    def _handle_light_test(self, event):
        count = len(self.light_effects)
        if event.key == pygame.K_ESCAPE:
            self._send_light_stop()
            self._go_parent()
        elif count:
            if event.key in (pygame.K_LEFT, pygame.K_UP):
                self.cursor = (self.cursor - 1) % count
            elif event.key in (pygame.K_RIGHT, pygame.K_DOWN):
                self.cursor = (self.cursor + 1) % count
            else:
                return
            eid, name = self.light_effects[self.cursor]
            self._send_light_test(eid)
            self.status_message = f"Jatszik: {name} (ID {eid})"

    def _handle_version_info(self, event):
        if event.key == pygame.K_ESCAPE:
            self._go_parent()

    # --- tartalom-eloallitas a render_service_menu-hoz ---

    def get_version_info_lines(self):
        lines = [
            "CnC Pinball GUI V3",
            f"Python {sys.version.split()[0]}",
            f"pygame-ce {pygame.version.ver}",
        ]
        try:
            repo_dir = os.path.dirname(os.path.abspath(__file__))
            result = subprocess.run(
                ["git", "rev-parse", "--short", "HEAD"],
                cwd=repo_dir, capture_output=True, text=True, timeout=2
            )
            commit = result.stdout.strip()
            if commit:
                lines.append(f"git: {commit}")
        except Exception:
            pass
        return lines
