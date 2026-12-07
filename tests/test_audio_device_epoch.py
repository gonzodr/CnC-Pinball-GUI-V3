"""A hangeszkoz bezarasa utan egyetlen gyorsitotar sem jatszhat halott hangot.

2026-12-07, elesben: a szerviz menubol kilepve az ELSO Puff inditas azonnal
megolte a folyamatot (SIGSEGV, status=11), a kovetkezo - mar menu nelkuli -
inditas viszont hibatlanul futott. A menu kilepeskor visszaadja a
hangeszkozt (pygame.mixer.quit()), a GUI viszont tovabb hasznalta az
INDULASKOR betoltott START.wav-jat: a Sound es a Channel akkor mar
felszabaditott memoriara mutatott.

Ez nem kivetel, hanem szegmentacios hiba - nincs traceback, nincs uzenet.
Ezert ezek a tesztek nem a lejatszast probaljak ki, hanem azt, hogy a
bezaras UTAN minden gyorsitotar ujratolt: ez az egyetlen megfoghato jele
annak, hogy nem a regi mutatot hasznaljuk.
"""

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

import pygame

import audio_device
import score_gui
from harleycaster_lobby import HarleycasterLobbyAudio


class EpochTests(unittest.TestCase):
    def setUp(self):
        self.kezdet = audio_device.epoch()

    def test_the_counter_only_moves_when_the_device_is_closed(self):
        self.assertFalse(audio_device.stale(self.kezdet))
        self.assertEqual(audio_device.epoch(), self.kezdet)
        audio_device.closed()
        self.assertTrue(audio_device.stale(self.kezdet))
        self.assertFalse(audio_device.stale(audio_device.epoch()))

    def test_every_close_is_counted_separately(self):
        elso = audio_device.closed()
        masodik = audio_device.closed()
        self.assertNotEqual(elso, masodik)
        self.assertTrue(audio_device.stale(elso))


class ServiceSoundTests(unittest.TestCase):
    def test_releasing_the_device_announces_the_close(self):
        import service_sound
        hangok = object.__new__(service_sound.ServiceSounds)
        hangok.enabled = True
        hangok.failure = ""
        hangok._sounds = {"a": object()}
        hangok._channels = {"tick": object()}
        hangok._ready = True
        elotte = audio_device.epoch()
        with patch.object(service_sound.pygame.mixer, "get_init",
                          return_value=(48000, -16, 2)), \
                patch.object(service_sound.pygame.mixer, "quit") as quit_fn, \
                patch.object(hangok, "stop"):
            hangok.release()
        quit_fn.assert_called_once()
        self.assertTrue(audio_device.stale(elotte))
        self.assertEqual(hangok._sounds, {})

    def test_a_device_that_was_not_open_is_not_announced(self):
        import service_sound
        hangok = object.__new__(service_sound.ServiceSounds)
        hangok.enabled = True
        hangok.failure = ""
        hangok._sounds = {}
        hangok._channels = {}
        hangok._ready = False
        elotte = audio_device.epoch()
        with patch.object(service_sound.pygame.mixer, "get_init",
                          return_value=None), \
                patch.object(service_sound.pygame.mixer, "quit") as quit_fn, \
                patch.object(hangok, "stop"):
            hangok.release()
        quit_fn.assert_not_called()
        self.assertFalse(audio_device.stale(elotte))


class PuffTitleSoundTests(unittest.TestCase):
    """Ez a konkret hang olte meg a folyamatot a kabinetben."""

    def gui(self):
        g = object.__new__(score_gui.ScoreGUI)
        g._puff_loading_title_path = "/nincs/ilyen/START.wav"
        g._puff_loading_title_sound = None
        g._puff_loading_title_channel = None
        g._puff_loading_title_epoch = audio_device.epoch()
        return g

    def test_a_close_forces_a_reload_before_the_sound_is_played(self):
        g = self.gui()
        g._puff_loading_title_sound = "REGI"
        g._puff_loading_title_channel = "REGI_CSATORNA"
        audio_device.closed()
        with patch.object(score_gui.ScoreGUI, "_load_puff_loading_title_sound",
                          autospec=True) as betolt:
            score_gui.ScoreGUI._refresh_puff_loading_title_audio(g)
        betolt.assert_called_once()

    def test_without_a_close_nothing_is_reloaded(self):
        g = self.gui()
        with patch.object(score_gui.ScoreGUI, "_load_puff_loading_title_sound",
                          autospec=True) as betolt:
            score_gui.ScoreGUI._refresh_puff_loading_title_audio(g)
        betolt.assert_not_called()

    def test_the_stale_channel_is_dropped_too_not_only_the_sound(self):
        # A lejatszas ELOSZOR a regi csatorna stop()-jat hivja; ha az marad
        # halott, a hang ujratoltese onmagaban nem ment meg semmit.
        g = self.gui()
        g._puff_loading_title_channel = "REGI_CSATORNA"
        audio_device.closed()
        score_gui.ScoreGUI._load_puff_loading_title_sound(g)
        self.assertIsNone(g._puff_loading_title_channel)
        self.assertFalse(audio_device.stale(g._puff_loading_title_epoch))

    def test_both_entry_points_refresh_first(self):
        for nev in ("play_puff_loading_title_sound",
                    "puff_loading_title_sound_busy"):
            g = self.gui()
            audio_device.closed()
            with patch.object(score_gui.ScoreGUI,
                              "_load_puff_loading_title_sound",
                              autospec=True) as betolt:
                getattr(score_gui.ScoreGUI, nev)(g)
            betolt.assert_called_once_with(g)

    def test_a_missing_file_leaves_a_usable_object_not_a_crash(self):
        g = self.gui()
        score_gui.ScoreGUI._load_puff_loading_title_sound(g)
        self.assertIsNone(g._puff_loading_title_sound)
        self.assertFalse(
            score_gui.ScoreGUI.puff_loading_title_sound_busy(g))


class LobbyAudioTests(unittest.TestCase):
    def test_a_close_makes_the_lobby_reload_its_menu_sounds(self):
        hang = HarleycasterLobbyAudio()
        hang._loaded = True
        hang._sounds = {"navigate": "REGI"}
        hang._preview_sounds = {"a": "REGI"}
        audio_device.closed()
        with patch.object(pygame.mixer, "get_init", return_value=None), \
                patch.object(pygame.mixer, "init"), \
                patch.object(pygame.mixer, "set_num_channels"), \
                patch.object(pygame.mixer, "Sound", return_value="UJ"):
            hang._ensure_loaded()
        self.assertNotIn("REGI", hang._sounds.values())
        self.assertEqual(hang._preview_sounds, {})
        self.assertFalse(audio_device.stale(hang._audio_epoch))

    def test_without_a_close_the_cache_is_kept(self):
        hang = HarleycasterLobbyAudio()
        hang._loaded = True
        hang._sounds = {"navigate": "REGI"}
        hang._ensure_loaded()
        self.assertEqual(hang._sounds, {"navigate": "REGI"})


class MinigameAudioTests(unittest.TestCase):
    """Mindket minijatek tulel ket menet kozott (eloretoltve tartjuk oket),
    ezert mindkettonek ujra kell toltenie egy menulatogatas utan."""

    def test_harleycaster_reloads_on_activate_after_a_close(self):
        import harleycaster_solo
        jatek = object.__new__(harleycaster_solo.HarleycasterSoloGame)
        jatek._audio_epoch = audio_device.epoch()
        jatek._countdown_sounds = {"normal": "REGI"}
        jatek._miss_sounds = {"a": "REGI"}
        jatek._pullout_sound = "REGI"
        audio_device.closed()
        with patch.object(harleycaster_solo.HarleycasterSoloGame,
                          "_load_countdown_sounds", autospec=True), \
                patch.object(harleycaster_solo.HarleycasterSoloGame,
                             "_load_miss_sounds", autospec=True), \
                patch.object(harleycaster_solo.HarleycasterSoloGame,
                             "_load_pullout_sound", autospec=True):
            harleycaster_solo.HarleycasterSoloGame._refresh_audio(jatek)
        self.assertEqual(jatek._countdown_sounds, {})
        self.assertEqual(jatek._miss_sounds, {})
        self.assertIsNone(jatek._pullout_sound)
        self.assertFalse(audio_device.stale(jatek._audio_epoch))

    def test_munchies_reloads_its_voices_after_a_close(self):
        import munchies_abduction
        jatek = object.__new__(munchies_abduction.MunchiesAbductionGame)
        jatek._audio_epoch = audio_device.epoch()
        jatek._intro_sounds = {"theremin": "REGI"}
        jatek._countdown_sounds = {3: "REGI"}
        jatek._time_up_sounds = {"a": "REGI"}
        jatek._beam_sound = "REGI"
        audio_device.closed()
        with patch.object(munchies_abduction.MunchiesAbductionGame,
                          "_load_intro_sounds", autospec=True), \
                patch.object(munchies_abduction.MunchiesAbductionGame,
                             "_load_countdown_sounds", autospec=True), \
                patch.object(munchies_abduction.MunchiesAbductionGame,
                             "_load_time_up_sounds", autospec=True), \
                patch.object(munchies_abduction.MunchiesAbductionGame,
                             "_load_beam_sound", autospec=True):
            munchies_abduction.MunchiesAbductionGame._refresh_audio(jatek)
        self.assertEqual(jatek._intro_sounds, {})
        self.assertIsNone(jatek._beam_sound)
        self.assertFalse(audio_device.stale(jatek._audio_epoch))

    def test_both_activate_methods_refresh_before_playing_anything(self):
        # A kabinetben pont ez a sorrend szamit: az activate() elso dolga
        # egy hang lejatszasa volt.
        for modul, nev in (("harleycaster_solo.py", "def activate(self):"),
                           ("munchies_abduction.py", "def activate(self):")):
            utvonal = os.path.join(os.path.dirname(__file__), "..", "src", modul)
            with open(utvonal, encoding="utf-8") as f:
                sorok = f.read().split("\n")
            kezdet = next(i for i, s in enumerate(sorok) if s.strip() == nev)
            torzs = "\n".join(sorok[kezdet:kezdet + 10])
            self.assertIn("self._refresh_audio()", torzs, modul)
            frissites = torzs.index("self._refresh_audio()")
            for hivas in ("_play_countdown_sound", "_play_intro_sound"):
                if hivas in torzs:
                    self.assertLess(frissites, torzs.index(hivas), modul)


if __name__ == "__main__":
    unittest.main()
