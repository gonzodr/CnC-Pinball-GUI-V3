"""A szerviz menu hangjai.

Miert kell hang: a kabinet gombjain a firmware 140-220 ms debounce-t tart,
es a kepernyon csak egy sornyi kiemeles mozdul. Visszajelzes nelkul az
ember erosebben es ujra nyom - ami pont dupla leptetest ad.

Amit ez a fajl vedeni akar:
- a menu akkor sem allhat meg, ha nincs hangeszkoz (a pinceben allo gepnel
  a szerviz menu az utolso ut a gephez);
- minden esemenyhez tartozzon fajl, es minden fajl legyen a helyen;
- a navigacios hangok ne kezzel legyenek minden kepernyore kiszorva, mert
  azt uj kepernyonel elfelejteni konnyu;
- a hosszu hangok (1,2-2,0 s) ne csuszkaljanak egymasra.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

import pygame

import service_sound
from service_menu import ServiceMenuController
from service_sound import (EVENTS, TICK_CHANNEL, VOICE_CHANNEL,
                           NullSounds, ServiceSounds)


class FakeEvent(object):
    def __init__(self, key, cabinet=True):
        self.type = pygame.KEYDOWN
        self.key = key
        self.unicode = ""
        self.cabinet = cabinet


class Jegyzo(object):
    """Hang helyett naplot ir - igy a vezerlo bekotese vizsgalhato."""

    enabled = True
    failure = ""

    def __init__(self):
        self.played = []
        self.released = 0

    def play(self, event, now=None):
        self.played.append(event)
        return True

    def stop(self):
        pass

    def release(self):
        self.released += 1


class AssetTests(unittest.TestCase):
    def test_every_event_has_a_file_that_exists(self):
        for esemeny, (fajl, _csoport) in EVENTS.items():
            utvonal = os.path.join(service_sound.SOUND_DIR, fajl)
            self.assertTrue(os.path.isfile(utvonal),
                            "%s -> %s nincs meg" % (esemeny, fajl))

    def test_every_file_actually_decodes_and_is_not_silent(self):
        pygame.mixer.init(44100, -16, 2, 512)
        try:
            for fajl in sorted({f for f, _c in EVENTS.values()}):
                hang = pygame.mixer.Sound(
                    os.path.join(service_sound.SOUND_DIR, fajl))
                self.assertGreater(hang.get_length(), 0.01, fajl)
                nyers = hang.get_raw()
                self.assertTrue(any(nyers), "%s csak csendet tartalmaz" % fajl)
        finally:
            pygame.mixer.quit()

    def test_the_click_is_short_enough_to_be_a_click(self):
        # Egy sorlepes visszajelzese nem lehet fel masodperc: a gyors
        # navigacio alatt egymasba ernenek.
        pygame.mixer.init(44100, -16, 2, 512)
        try:
            klikk = pygame.mixer.Sound(
                os.path.join(service_sound.SOUND_DIR, EVENTS["move"][0]))
            self.assertLess(klikk.get_length(), 0.25)
        finally:
            pygame.mixer.quit()

    def test_the_click_and_the_tick_share_one_file(self):
        # Ket nevuk van (sorlepes / ertekallitas), de ugyanaz a koppanas -
        # igy a ritkitas is egy helyen hat.
        self.assertEqual(EVENTS["move"][0], EVENTS["tick"][0])


class SilenceOnFailureTests(unittest.TestCase):
    def test_a_missing_file_does_not_raise(self):
        hangok = ServiceSounds(sound_dir="ez/nincs/ilyen/mappa")
        self.assertFalse(hangok.play("move"))
        self.assertFalse(hangok.play("confirm"))

    def test_an_unknown_event_is_ignored(self):
        hangok = ServiceSounds()
        self.assertFalse(hangok.play("nincs_ilyen_esemeny"))

    def test_a_broken_mixer_switches_to_silence_and_stays_there(self):
        hangok = ServiceSounds()
        eredeti = pygame.mixer.init

        def hasal(*args, **kw):
            raise pygame.error("nincs hangeszkoz")

        pygame.mixer.quit()
        pygame.mixer.init = hasal
        try:
            self.assertFalse(hangok.play("confirm"))
            self.assertFalse(hangok.enabled)
            self.assertIn("hangeszkoz", hangok.failure)
            # Masodszor mar meg se probalja.
            self.assertFalse(hangok.play("confirm"))
        finally:
            pygame.mixer.init = eredeti

    def test_release_is_harmless_before_anything_played(self):
        ServiceSounds().release()
        NullSounds().release()


class PlaybackTests(unittest.TestCase):
    def setUp(self):
        self.hangok = ServiceSounds()

    def tearDown(self):
        self.hangok.release()

    def test_a_sound_really_plays(self):
        self.assertTrue(self.hangok.play("confirm", now=0.0))

    def test_the_very_first_tick_is_never_swallowed(self):
        # A ritkitas a motor INDITASA ELOTT fut le, es a "legutobbi
        # koppanas" kezdoerteke korabban 0.0 volt - igy az elso koppanas
        # elnyelodott, amig az ora kozel nullan allt. Ez dummy driver
        # alatt nem derult ki, csak igazi hangeszkozon.
        self.assertTrue(self.hangok.play("tick", now=0.0))

    def test_the_tick_is_thinned_out_in_time(self):
        # A kerek egy nyomasra negyet is leptet, es a billentyuzet
        # auto-repeatje is sur: ritkitas nelkul kattogo gepfegyver lenne.
        self.assertTrue(self.hangok.play("tick", now=10.0))
        self.assertFalse(self.hangok.play("tick", now=10.0 + 0.01))
        self.assertTrue(self.hangok.play("tick", now=10.0 + 0.5))

    def test_the_thinning_never_blocks_a_cabinet_press(self):
        # A firmware leggyorsabb gombja 140 ms-onkent kuld.
        self.assertLess(service_sound.TICK_MIN_GAP_SEC, 0.14)

    def test_a_long_sound_is_not_thinned_out(self):
        self.assertTrue(self.hangok.play("confirm", now=20.0))
        self.assertTrue(self.hangok.play("error", now=20.0 + 0.01))

    def test_ticks_and_long_sounds_use_different_channels(self):
        # Kulonben egy koppanas elvagna egy folyamatban levo "kesz" hangot.
        # A Channel objektumok kulon peldanyok akkor is, ha ugyanarra az
        # indexre mutatnak, ezert az indexet kell osszehasonlitani.
        self.assertNotEqual(TICK_CHANNEL, VOICE_CHANNEL)
        self.hangok.play("confirm", now=30.0)
        self.hangok.play("tick", now=30.0)
        self.assertNotEqual(self.hangok._channels["tick"].id,
                            self.hangok._channels["voice"].id)

    def test_release_frees_the_device_and_a_later_play_restarts_it(self):
        self.hangok.play("confirm", now=40.0)
        self.assertIsNotNone(pygame.mixer.get_init())
        self.hangok.release()
        self.assertIsNone(pygame.mixer.get_init())
        # A kovetkezo belepes ujra elinditja.
        self.assertTrue(self.hangok.play("confirm", now=41.0))
        self.assertIsNotNone(pygame.mixer.get_init())

    def test_release_drops_the_cached_sounds(self):
        # A mixer.quit() utan a betoltott Sound objektumok egy masik
        # mixer-peldanyhoz tartoznak; megtartva oket a kovetkezo belepes
        # elavult objektumokkal probalna lejatszani.
        self.hangok.play("confirm", now=50.0)
        self.assertTrue(self.hangok._sounds)
        self.hangok.release()
        self.assertEqual(self.hangok._sounds, {})


def menu(screen="main"):
    c = object.__new__(ServiceMenuController)
    c.screen = screen
    c.cursor = 0
    c.status_message = ""
    c.should_exit = False
    c.should_launch_firmware_update = False
    c.should_launch_light_editor = False
    c.should_launch_guitar_chart_editor = False
    c.should_launch_raspi_config = False
    c.sounds = Jegyzo()
    return c


class WiringTests(unittest.TestCase):
    """A vezerlo bekotese: mi szolal meg, mikor."""

    def test_moving_the_cursor_clicks(self):
        c = menu()
        c.handle_pygame_events([FakeEvent(pygame.K_DOWN)])
        self.assertEqual(c.sounds.played, ["move"])

    def test_a_press_that_changes_nothing_stays_silent(self):
        c = menu()
        c.handle_pygame_events([FakeEvent(pygame.K_F24 if hasattr(pygame, "K_F24")
                                          else pygame.K_TAB)])
        self.assertEqual(c.sounds.played, [])

    def test_going_deeper_and_coming_back_sound_different(self):
        c = menu()
        c.cursor = next(i for i, (cel, _c) in enumerate(c.MAIN_ITEMS)
                        if cel == "version_info")
        c.handle_pygame_events([FakeEvent(pygame.K_RETURN)])
        self.assertEqual(c.sounds.played[-1], "submenu_open")
        c.handle_pygame_events([FakeEvent(pygame.K_ESCAPE)])
        self.assertEqual(c.sounds.played[-1], "submenu_close")

    def test_the_depth_map_covers_every_screen_the_menu_can_show(self):
        # Hianyzo bejegyzes eseten a hang iranya (be/ki) talalgatas lenne.
        import re
        forras = open(os.path.join(os.path.dirname(__file__), "..", "src",
                                   "score_gui.py"), encoding="utf-8").read()
        reszlet = forras[forras.index("title_map = {"):]
        reszlet = reszlet[:reszlet.index("}")]
        for kepernyo in re.findall(r'"(\w+)":', reszlet):
            self.assertIn(kepernyo, ServiceMenuController.SCREEN_DEPTH)

    def test_the_confirmation_is_the_deepest_screen(self):
        melysegek = ServiceMenuController.SCREEN_DEPTH
        self.assertEqual(melysegek["confirm"], max(melysegek.values()))

    def test_entering_the_menu_announces_itself(self):
        c = menu()
        c._leave_analog_test_if_needed = lambda: None
        c.reset()
        self.assertIn("open", c.sounds.played)

    def test_a_refusal_sounds_like_a_refusal(self):
        c = menu()
        c._refuse("Nem megy.")
        self.assertEqual(c.sounds.played, ["error"])
        self.assertEqual(c.status_message, "Nem megy.")

    def test_one_event_makes_one_sound(self):
        # A megerositest ne vagja el a kepernyovaltas hangja: a
        # vegrehajtas EGYUTT jar egy szint visszalepessel, tehat ket hang
        # kerulne egy esemenyre, es a masodik elvagna az elsot.
        c = menu()
        c.screen = "confirm"
        c.confirm_action = "elvegzett"
        c.confirm_cursor = 1
        c.confirm_back = "main"
        c.confirm_back_cursor = 0
        elvegezve = []
        c.CONFIRM_ACTIONS = {"elvegzett": "_teszt_muvelet"}
        c._teszt_muvelet = lambda: elvegezve.append(True)
        c.handle_pygame_events([FakeEvent(pygame.K_RETURN)])
        self.assertEqual(elvegezve, [True], "a muvelet nem futott le")
        self.assertEqual(c.sounds.played, ["confirm"])

    def test_handing_the_machine_over_releases_the_audio_device(self):
        # Az mpv es a kulso appok sajat hangkimenettel indulnak; ha a
        # mixer nyitva tartja az eszkozt, lehet, hogy nem jutnak hozza.
        for cel in ("exit", "light_editor", "guitar_chart_editor",
                    "raspi_config"):
            c = menu()
            c.cursor = next(i for i, (t, _c) in enumerate(c.MAIN_ITEMS)
                            if t == cel)
            c._activate_main_item()
            self.assertEqual(c.sounds.released, 1,
                             "%s nem engedte el a hangeszkozt" % cel)

    def test_a_plain_submenu_keeps_the_audio_device(self):
        c = menu()
        c.cursor = next(i for i, (t, _c) in enumerate(c.MAIN_ITEMS)
                        if t == "diagnostics")
        c._activate_main_item()
        self.assertEqual(c.sounds.released, 0)

    def test_escape_from_the_main_menu_releases_the_device_too(self):
        c = menu()
        c.handle_pygame_events([FakeEvent(pygame.K_ESCAPE)])
        self.assertTrue(c.should_exit)
        self.assertEqual(c.sounds.released, 1)

    def test_a_controller_without_sound_still_works(self):
        # Osztalyszinten None: a tesztek tobbsege igy keszit peldanyt, es a
        # gepen is futnia kell, ha a hang nem indul el.
        c = menu()
        c.sounds = None
        c.handle_pygame_events([FakeEvent(pygame.K_DOWN)])
        self.assertEqual(c.cursor, 1)
        c._refuse("Nem megy.")
        c._release_sound_device()


if __name__ == "__main__":
    unittest.main()
