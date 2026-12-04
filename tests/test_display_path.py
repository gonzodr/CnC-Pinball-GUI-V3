"""Egyetlen kijelzo-nyitasi ut az egesz GUI-ban.

A 2026-12-04-i kabinet-hiba gyoekere az volt, hogy ket parhuzamos
display-ut letezett: a ScoreGUI sajat GL-kodja es a gl_present.py. Amikor a
firmware-frissito kulon processze megjelent, senki nem gondolt arra, hogy az
is sajat display-t nyit - ezert vakon futott a kabineten. A javitas utan
minden kepernyo a gl_present.py-n megy at, es ezt a teszt tartja is:
masutt nem keletkezhet ujabb OPENGL set_mode().
"""

import os
import re
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

import pygame

import gl_present
import score_gui

SRC = os.path.join(os.path.dirname(__file__), "..", "src")


class EgyetlenDisplayUtTests(unittest.TestCase):
    """Forrasszintu kordon: ne nyilhasson ujabb parhuzamos display-ut."""

    def _src_files(self):
        for name in sorted(os.listdir(SRC)):
            if name.endswith(".py"):
                with open(os.path.join(SRC, name), encoding="utf-8") as fh:
                    yield name, fh.read()

    def test_only_gl_present_opens_an_opengl_display(self):
        hits = [name for name, text in self._src_files() if "pygame.OPENGL" in text]
        self.assertEqual(hits, ["gl_present.py"])

    def test_score_gui_no_longer_duplicates_the_gl_setup(self):
        text = dict(self._src_files())["score_gui.py"]
        self.assertNotIn("GLPresenter(", text)
        self.assertNotIn("_native_display_size", text)
        self.assertIn("open_gl_display(", text)

    def test_cabinet_screens_that_run_as_their_own_process_use_the_shared_path(self):
        # Ezek a main.py-bol sys.executable-lel indulnak: sajat pygame
        # display-t nyitnak, tehat a GUI megoldasa nem ovja oket.
        files = dict(self._src_files())
        for name in ("firmware_update.py", "guitar_chart_editor.py"):
            self.assertIn("from gl_present import open_display", files[name], name)


class GlPathNeededTests(unittest.TestCase):
    def setUp(self):
        self._driver = gl_present.pygame.display.get_driver

    def tearDown(self):
        gl_present.pygame.display.get_driver = self._driver

    def test_true_only_for_kmsdrm(self):
        gl_present.pygame.display.get_driver = lambda: "KMSDRM"
        self.assertTrue(gl_present.gl_path_needed())
        gl_present.pygame.display.get_driver = lambda: "x11"
        self.assertFalse(gl_present.gl_path_needed())

    def test_a_failing_driver_query_is_not_fatal(self):
        # Display nelkul a get_driver() hibat dob. Ilyenkor a sima ut a
        # helyes valasz, nem egy kivetel a kepernyo-nyitas kozepen.
        def boom():
            raise pygame.error("no video device")
        gl_present.pygame.display.get_driver = boom
        self.assertFalse(gl_present.gl_path_needed())


class NativeDisplaySizeTests(unittest.TestCase):
    def setUp(self):
        self._sizes = gl_present.pygame.display.get_desktop_sizes
        self._info = gl_present.pygame.display.Info

    def tearDown(self):
        gl_present.pygame.display.get_desktop_sizes = self._sizes
        gl_present.pygame.display.Info = self._info

    def test_zero_height_is_rejected(self):
        # Egy 0 magassagu valasz ervenytelen display-modot adna, es a hiba
        # csak kesobb, a set_mode()-ban derulne ki.
        gl_present.pygame.display.get_desktop_sizes = lambda: [(1280, 0)]
        gl_present.pygame.display.Info = lambda: _Info(1280, 1024)
        self.assertEqual(gl_present.native_display_size((640, 480)), (1280, 1024))

    def test_fallback_when_nothing_can_be_queried(self):
        def boom(*a):
            raise pygame.error("no display")
        gl_present.pygame.display.get_desktop_sizes = boom
        gl_present.pygame.display.Info = boom
        self.assertEqual(gl_present.native_display_size((640, 480)), (640, 480))

    def test_desktop_size_wins_and_is_integer(self):
        gl_present.pygame.display.get_desktop_sizes = lambda: [(1280.0, 1024.0)]
        self.assertEqual(gl_present.native_display_size((640, 480)), (1280, 1024))


class _Info(object):
    def __init__(self, w, h):
        self.current_w = w
        self.current_h = h


class OpenGlDisplayTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self._set_mode = gl_present.pygame.display.set_mode
        self._sizes = gl_present.pygame.display.get_desktop_sizes
        self._presenter = gl_present.GLPresenter
        gl_present.pygame.display.set_mode = lambda size, flags=0: self.calls.append((size, flags))
        gl_present.pygame.display.get_desktop_sizes = lambda: [(1280, 1024)]
        gl_present.GLPresenter = lambda size, smooth=False: ("presenter", size, smooth)

    def tearDown(self):
        gl_present.pygame.display.set_mode = self._set_mode
        gl_present.pygame.display.get_desktop_sizes = self._sizes
        gl_present.GLPresenter = self._presenter

    def test_opens_fullscreen_opengl_at_the_native_size(self):
        vaszon, kikuldo = gl_present.open_gl_display((640, 480), smooth=True)
        self.assertEqual(self.calls, [
            ((1280, 1024),
             pygame.OPENGL | pygame.DOUBLEBUF | pygame.FULLSCREEN),
        ])
        self.assertEqual(kikuldo, ("presenter", (640, 480), True))

    def test_the_canvas_is_an_offscreen_surface_of_the_canvas_size(self):
        # OPENGL modban a set_mode() felszinere nem szabad rajzolni; ha az
        # jonne vissza, a rajzolas vagy hibat dob, vagy csendben eltunik.
        vaszon, _ = gl_present.open_gl_display((640, 480))
        self.assertIsInstance(vaszon, pygame.Surface)
        self.assertEqual(vaszon.get_size(), (640, 480))

    def test_a_failing_set_mode_is_not_swallowed(self):
        def boom(*a, **k):
            raise pygame.error("drm master busy")
        gl_present.pygame.display.set_mode = boom
        with self.assertRaises(pygame.error):
            gl_present.open_gl_display((640, 480))

    def test_a_failing_presenter_is_not_swallowed_either(self):
        # Ez a rosszabb eset: a display MEGNYILT OPENGL modban, csak a
        # kikuldo nincs meg. Ha ezt elnyelnenk es None-t adnank vissza, a
        # ScoreGUI a sima pygame.display.flip()-re valtana egy OPENGL
        # display-en, kozben pedig offscreen vaszonra rajzol - vagyis fekete
        # kep, hibauzenet es ujraprobalkozas nelkul.
        def boom(*a, **k):
            raise RuntimeError("libGLESv2.so.2 nincs meg")
        gl_present.GLPresenter = boom
        with self.assertRaises(RuntimeError):
            gl_present.open_gl_display((640, 480))


class OpenDisplayFallbackTests(unittest.TestCase):
    """A kulon processzes kepernyok utja: ott a visszaeses a szandek."""

    def setUp(self):
        self.calls = []
        self._set_mode = gl_present.pygame.display.set_mode
        self._needed = gl_present.gl_path_needed
        self._open_gl = gl_present.open_gl_display

        def fake_set_mode(size, flags=0):
            self.calls.append((size, flags))
            return pygame.Surface(size)
        gl_present.pygame.display.set_mode = fake_set_mode

    def tearDown(self):
        gl_present.pygame.display.set_mode = self._set_mode
        gl_present.gl_path_needed = self._needed
        gl_present.open_gl_display = self._open_gl

    def test_gl_failure_falls_back_to_plain_set_mode(self):
        gl_present.gl_path_needed = lambda: True

        def boom(*a, **k):
            raise pygame.error("drm master busy")
        gl_present.open_gl_display = boom
        vaszon, kikuldo = gl_present.open_display((640, 480), fallback_flags=7)
        self.assertEqual(self.calls, [((640, 480), 7)])
        self.assertEqual(kikuldo, pygame.display.flip)

    def test_non_kmsdrm_takes_the_plain_path_without_touching_gl(self):
        gl_present.gl_path_needed = lambda: False

        def must_not_run(*a, **k):
            raise AssertionError("a GL utat nem szabad erinteni")
        gl_present.open_gl_display = must_not_run
        gl_present.open_display((640, 480))
        self.assertEqual(self.calls, [((640, 480), 0)])


class ScoreGuiAcquireDisplayTests(unittest.TestCase):
    """A ScoreGUI politikaja MAS, mint a kulon processzeke: itt a GL hibajat
    ujraprobaljuk, NEM esunk vissza a sima set_mode()-ra. Ez a kabineten
    fekete kepet adna, es egy mulo DRM-master verseny igy veglegesen a
    torott utra kenyszeritene a GUI-t."""

    def setUp(self):
        self.gui = object.__new__(score_gui.ScoreGUI)
        self.gui.active = False
        self.gui.screen = None
        self.gui._presenter = None
        self.gl_calls = []
        self.plain_calls = []

        self._saved = {
            "open_gl": score_gui.open_gl_display,
            "needed": score_gui.gl_path_needed,
            "init": score_gui.pygame.init,
            "d_init": score_gui.pygame.display.init,
            "d_quit": score_gui.pygame.display.quit,
            "set_mode": score_gui.pygame.display.set_mode,
            "sleep": score_gui.time.sleep,
        }
        score_gui.pygame.init = lambda: None
        score_gui.pygame.display.init = lambda: None
        score_gui.pygame.display.quit = lambda: None
        score_gui.time.sleep = lambda s: None

        def gl(size, smooth=False):
            self.gl_calls.append((size, smooth))
            raise pygame.error("drm master busy")

        def plain(size, flags=0):
            self.plain_calls.append((size, flags))
            raise pygame.error("drm master busy")
        score_gui.open_gl_display = gl
        score_gui.pygame.display.set_mode = plain

    def tearDown(self):
        score_gui.open_gl_display = self._saved["open_gl"]
        score_gui.gl_path_needed = self._saved["needed"]
        score_gui.pygame.init = self._saved["init"]
        score_gui.pygame.display.init = self._saved["d_init"]
        score_gui.pygame.display.quit = self._saved["d_quit"]
        score_gui.pygame.display.set_mode = self._saved["set_mode"]
        score_gui.time.sleep = self._saved["sleep"]

    def test_gl_failure_retries_and_never_falls_back(self):
        score_gui.gl_path_needed = lambda: True
        with self.assertRaises(RuntimeError):
            self.gui.acquire_display()
        self.assertEqual(len(self.gl_calls), 12)
        self.assertEqual(
            self.gl_calls[0],
            ((score_gui.ScoreGUI.SCREEN_W, score_gui.ScoreGUI.SCREEN_H), True),
        )
        self.assertEqual(self.plain_calls, [],
                         "a GUI-nak nem szabad a torott sima utra visszaesnie")

    def test_without_kmsdrm_only_the_plain_path_is_used(self):
        score_gui.gl_path_needed = lambda: False
        with self.assertRaises(RuntimeError):
            self.gui.acquire_display()
        self.assertEqual(self.gl_calls, [])
        self.assertEqual(len(self.plain_calls), 12)
        self.assertEqual(
            self.plain_calls[0][0],
            (score_gui.ScoreGUI.SCREEN_W, score_gui.ScoreGUI.SCREEN_H),
        )

    def test_an_already_active_display_is_not_reopened(self):
        self.gui.active = True
        score_gui.gl_path_needed = lambda: True
        self.gui.acquire_display()
        self.assertEqual(self.gl_calls, [])
        self.assertEqual(self.plain_calls, [])


if __name__ == "__main__":
    unittest.main()
