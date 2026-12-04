"""Egy megerosito forma, es akcio-sorok a rejtett billentyuk helyett.

Ket baj volt a megerositesekkel. A leallitas kurzoros listat hasznalt
"Megse" alapertekkel - ez a helyes forma -, de a hiscore-torles es az
osszes-hiscore-torles Y VAGY ENTER hatasara azonnal torolt, es a kiirt
"Y - Igen / N - Nem" olyan gombokat nevezett meg, amik a kabinetben nem
leteznek. Mivel a zold Shoot gomb Entert kuld, a hiscore listan pedig a
zold gomb LEPTET, ket egymas utani zold koppintas kitorolte a kijelolt
eredmenyt - a tabla aljan allva az egesz tablat.

A masik baj, hogy tobb muvelet csak billentyun letezett (A, Del, P, R),
vagyis a gep elott allva elerhetetlen volt. Ezek most sorok.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

import pygame

from service_menu import ServiceMenuController
from text_entry import TextEntryController


class FakeEvent(object):
    """Annyi egy pygame KEYDOWN-bol, amennyit a menu olvas."""

    def __init__(self, key, cabinet=True):
        self.type = pygame.KEYDOWN
        self.key = key
        self.unicode = ""
        self.cabinet = cabinet


class FakeScores(object):
    def __init__(self, count=3):
        self.scores = [{"name": "AA%d" % i, "score": 1000 * (count - i)}
                       for i in range(count)]
        self.reset_calls = 0

    def remove_at(self, index):
        del self.scores[index]

    def reset(self):
        self.reset_calls += 1
        self.scores = []


class FakeThanks(object):
    def __init__(self, names=("ANNA", "BELA")):
        self.names = list(names)

    def add(self, name):
        self.names.append(name)

    def remove_at(self, index):
        del self.names[index]


class FakeParticles(object):
    DEFAULTS = {"count_mult": 1.0, "size_mult": 1.0}
    RANGES = {"count_mult": (0.1, 3.0, 0.1), "size_mult": (0.1, 3.0, 0.1)}
    LABELS = {"count_mult": "Darab", "size_mult": "Meret"}

    def __init__(self):
        self.values = dict(self.DEFAULTS)
        self.reset_calls = 0
        self.adjusts = []

    def keys_in_order(self):
        return ["count_mult", "size_mult"]

    def adjust(self, key, direction):
        self.adjusts.append((key, direction))
        self.values[key] = round(self.values[key] + direction * 0.1, 2)

    def reset_defaults(self):
        self.reset_calls += 1
        self.values = dict(self.DEFAULTS)


class FakeMinigames(object):
    GAMES = (("munchies_abduction", "MUNCHIES ABDUCTION"),
             ("harleycaster_solo", "HARLEYCASTER SOLO"))
    MIN_DIFFICULTY = -3
    MAX_DIFFICULTY = 3

    def __init__(self):
        self.levels = {gid: 0 for gid, _l in self.GAMES}
        self.resets = []

    def get_difficulty(self, game_id):
        return self.levels[game_id]

    def difficulty_label(self, game_id):
        return "NORMAL"

    def adjust_difficulty(self, game_id, direction):
        self.levels[game_id] += direction

    def reset_normal(self, game_id):
        self.resets.append(game_id)
        self.levels[game_id] = 0


def menu(screen="main", scores=3):
    c = object.__new__(ServiceMenuController)
    c.screen = screen
    c.cursor = 0
    c.status_message = ""
    c.should_exit = False
    c.score_manager = FakeScores(scores)
    c.thanks_manager = FakeThanks()
    c.particle_settings = FakeParticles()
    c.minigame_settings = FakeMinigames()
    c._pending_delete_index = None
    c.confirm_action = ""
    c.confirm_question = ""
    c.confirm_detail = ""
    c.confirm_yes = ""
    c.confirm_back = "main"
    c.confirm_back_cursor = 0
    c.confirm_cursor = 0
    c.text_entry = TextEntryController()
    return c


def zold(c, szor=1):
    for _ in range(szor):
        c.handle_pygame_events([FakeEvent(pygame.K_RETURN)])


def piros(c):
    c.handle_pygame_events([FakeEvent(pygame.K_ESCAPE)])


def le(c, szor=1):
    for _ in range(szor):
        c.handle_pygame_events([FakeEvent(pygame.K_DOWN)])


class ConfirmShapeTests(unittest.TestCase):
    def test_every_confirm_action_names_a_method_that_exists(self):
        for kulcs, metodus in ServiceMenuController.CONFIRM_ACTIONS.items():
            self.assertTrue(hasattr(ServiceMenuController, metodus),
                            "%s -> %s nem letezik" % (kulcs, metodus))

    def test_cancel_is_always_the_first_row_and_the_default(self):
        c = menu()
        c._ask_confirm("hiscore_reset", "Torlunk?", "Igen", "main")
        sorok = c.confirm_lines()
        self.assertEqual(c.confirm_cursor, 0)
        kijelolt = [szoveg for szoveg, kij in sorok if kij]
        self.assertEqual(kijelolt, ["Megse / vissza"])

    def test_the_question_and_the_yes_label_reach_the_screen(self):
        c = menu()
        c._ask_confirm("hiscore_reset", "Torlunk mindent?", "Igen, mind",
                       "hiscore_edit", detail="Nem vonhato vissza.")
        szoveg = " | ".join(s for s, _k in c.confirm_lines())
        self.assertIn("Torlunk mindent?", szoveg)
        self.assertIn("Igen, mind", szoveg)
        self.assertIn("Nem vonhato vissza.", szoveg)

    def test_green_on_the_default_row_performs_nothing(self):
        c = menu()
        c._ask_confirm("hiscore_reset", "Torlunk?", "Igen", "hiscore_edit")
        zold(c)
        self.assertEqual(c.score_manager.reset_calls, 0)
        self.assertEqual(c.screen, "hiscore_edit")

    def test_moving_down_then_green_performs_the_action(self):
        c = menu()
        c._ask_confirm("hiscore_reset", "Torlunk?", "Igen", "hiscore_edit")
        le(c)
        self.assertEqual(c.confirm_cursor, 1)
        zold(c)
        self.assertEqual(c.score_manager.reset_calls, 1)

    def test_red_cancels_and_returns_to_the_calling_screen(self):
        c = menu()
        c.cursor = 2
        c._ask_confirm("hiscore_delete", "Torlunk?", "Igen", "hiscore_edit")
        piros(c)
        self.assertEqual(c.screen, "hiscore_edit")
        self.assertEqual(c.cursor, 2, "a kurzor visszaall a kiindulo sorra")
        self.assertEqual(len(c.score_manager.scores), 3)

    def test_the_keyboard_y_and_n_shortcuts_still_work(self):
        c = menu()
        c._ask_confirm("hiscore_reset", "Torlunk?", "Igen", "hiscore_edit")
        c.handle_pygame_events([FakeEvent(pygame.K_n, cabinet=False)])
        self.assertEqual(c.score_manager.reset_calls, 0)
        c._ask_confirm("hiscore_reset", "Torlunk?", "Igen", "hiscore_edit")
        c.handle_pygame_events([FakeEvent(pygame.K_y, cabinet=False)])
        self.assertEqual(c.score_manager.reset_calls, 1)

    def test_an_unknown_action_cannot_silently_do_something(self):
        c = menu()
        c._ask_confirm("nincs_ilyen", "Mi?", "Igen", "main")
        le(c)
        zold(c)
        self.assertEqual(c.screen, "main")


class HiscoreFootgunTests(unittest.TestCase):
    """A konkret baj: a zold gomb a listan leptet, a megerositesen pedig
    torolt - ket koppintas, es elment egy eredmeny."""

    def test_two_green_presses_on_the_list_delete_nothing(self):
        c = menu("hiscore_edit")
        zold(c, 2)
        self.assertEqual(len(c.score_manager.scores), 3)
        self.assertEqual(c.score_manager.reset_calls, 0)

    def test_three_green_presses_still_delete_nothing(self):
        # A megerositesen a zold a "Megse"-n all, tehat a harmadik
        # koppintas visszalep a listara, nem torol.
        c = menu("hiscore_edit")
        zold(c, 3)
        self.assertEqual(len(c.score_manager.scores), 3)

    def test_deleting_takes_a_deliberate_move_to_the_yes_row(self):
        c = menu("hiscore_edit")
        zold(c)
        self.assertEqual(c.screen, "confirm")
        self.assertIn("AA0", c.confirm_question)
        le(c)
        zold(c)
        self.assertEqual([b["name"] for b in c.score_manager.scores],
                         ["AA1", "AA2"])

    def test_the_reset_row_asks_before_wiping_the_whole_table(self):
        c = menu("hiscore_edit")
        c.cursor = len(c.score_manager.scores)  # a reset sor
        zold(c)
        self.assertEqual(c.screen, "confirm")
        self.assertEqual(c.confirm_action, "hiscore_reset")
        self.assertEqual(c.score_manager.reset_calls, 0)
        le(c)
        zold(c)
        self.assertEqual(c.score_manager.reset_calls, 1)

    def test_red_goes_one_level_back_not_out_of_the_whole_menu(self):
        # Korabban innen egyenesen az attract-loopba lepett ki, mikozben
        # minden mas kepernyon egy szintet lep vissza.
        c = menu("hiscore_edit")
        piros(c)
        self.assertEqual(c.screen, "main")
        self.assertFalse(c.should_exit)

    def test_an_empty_table_cannot_be_asked_to_delete_a_row(self):
        c = menu("hiscore_edit", scores=0)
        zold(c)
        # Egyetlen sor van, a reset - ures tablan az sem torol semmit.
        self.assertIn(c.screen, ("confirm", "hiscore_edit"))
        if c.screen == "confirm":
            le(c)
            zold(c)
        self.assertEqual(c.score_manager.scores, [])


class ThanksRowTests(unittest.TestCase):
    def test_the_add_row_sits_after_the_names(self):
        c = menu("thanks_edit")
        self.assertEqual(c.thanks_rows(), 3)

    def test_a_name_can_be_added_from_the_add_row(self):
        c = menu("thanks_edit")
        c.cursor = c.thanks_rows() - 1
        zold(c)
        self.assertEqual(c.screen, "thanks_add_input")

    def test_green_on_a_name_asks_before_deleting(self):
        c = menu("thanks_edit")
        zold(c)
        self.assertEqual(c.screen, "confirm")
        self.assertIn("ANNA", c.confirm_question)
        self.assertEqual(c.thanks_manager.names, ["ANNA", "BELA"])
        le(c)
        zold(c)
        self.assertEqual(c.thanks_manager.names, ["BELA"])

    def test_the_cursor_cycles_through_the_add_row(self):
        c = menu("thanks_edit")
        le(c, 2)
        self.assertEqual(c.cursor, 2)
        le(c)
        self.assertEqual(c.cursor, 0)

    def test_the_add_row_is_reachable_with_an_empty_list(self):
        c = menu("thanks_edit")
        c.thanks_manager = FakeThanks(names=())
        self.assertEqual(c.thanks_rows(), 1)
        zold(c)
        self.assertEqual(c.screen, "thanks_add_input")


class ValueScreenResetRowTests(unittest.TestCase):
    def test_the_particle_reset_row_sits_after_the_parameters(self):
        c = menu("particle_editor")
        self.assertEqual(c.particle_reset_row(), 2)

    def test_the_particle_reset_row_asks_first(self):
        c = menu("particle_editor")
        c.cursor = c.particle_reset_row()
        zold(c)
        self.assertEqual(c.screen, "confirm")
        self.assertEqual(c.particle_settings.reset_calls, 0)
        le(c)
        zold(c)
        self.assertEqual(c.particle_settings.reset_calls, 1)

    def test_left_and_right_do_nothing_on_the_particle_reset_row(self):
        # Kulonben az egy sorral feljebbi parametert hangolna at.
        c = menu("particle_editor")
        c.cursor = c.particle_reset_row()
        c.handle_pygame_events([FakeEvent(pygame.K_LEFT),
                                FakeEvent(pygame.K_RIGHT)])
        self.assertEqual(c.particle_settings.adjusts, [])

    def test_left_and_right_still_adjust_a_parameter_row(self):
        c = menu("particle_editor")
        c.handle_pygame_events([FakeEvent(pygame.K_RIGHT)])
        self.assertEqual(c.particle_settings.adjusts, [("count_mult", 1)])

    def test_the_minigame_reset_row_sets_every_game_to_normal(self):
        c = menu("minigame_difficulty")
        c.minigame_settings.levels["harleycaster_solo"] = 3
        c.cursor = len(c.minigame_settings.GAMES)
        zold(c)
        self.assertEqual(c.screen, "confirm")
        self.assertEqual(c.minigame_settings.resets, [])
        le(c)
        zold(c)
        self.assertEqual(set(c.minigame_settings.resets),
                         {"munchies_abduction", "harleycaster_solo"})

    def test_left_and_right_do_nothing_on_the_minigame_reset_row(self):
        c = menu("minigame_difficulty")
        c.cursor = len(c.minigame_settings.GAMES)
        c.handle_pygame_events([FakeEvent(pygame.K_LEFT),
                                FakeEvent(pygame.K_RIGHT)])
        self.assertEqual(c.minigame_settings.levels,
                         {"munchies_abduction": 0, "harleycaster_solo": 0})

    def test_green_still_advances_the_cursor_on_a_value_row(self):
        c = menu("minigame_difficulty")
        zold(c)
        self.assertEqual(c.cursor, 1)
        self.assertEqual(c.screen, "minigame_difficulty")


class NoHiddenKeysTests(unittest.TestCase):
    """Minden muvelet legyen sor vagy kurzoros valasztas - ne olyan betu,
    ami a kabinetben nem letezik."""

    def test_no_screen_hint_advertises_a_letter_only_action(self):
        forras = open(os.path.join(os.path.dirname(__file__), "..", "src",
                                   "score_gui.py"), encoding="utf-8").read()
        reszlet = forras[forras.index("def render_service_menu"):]
        for tilos in ("A: uj nev", "Del: torles", "R: alapertelmezett",
                      "R: NORMAL", "S: mentes", "Y: torles",
                      "P: preferalt"):
            self.assertNotIn(tilos, reszlet,
                             "a hint meg olyan billentyut ajanl, ami a "
                             "kabinetben nem letezik: %s" % tilos)

    def test_every_drawn_screen_has_a_handler(self):
        # Ha egy kepernyo cime letezik, de a kezeloje nem, az a kepernyo
        # a gepen beragad: semmilyen gomb nem visz ki belole.
        import re
        forras = open(os.path.join(os.path.dirname(__file__), "..", "src",
                                   "score_gui.py"), encoding="utf-8").read()
        reszlet = forras[forras.index("title_map = {"):]
        reszlet = reszlet[:reszlet.index("}")]
        for kepernyo in re.findall(r'"(\w+)":', reszlet):
            self.assertTrue(
                hasattr(ServiceMenuController, "_handle_%s" % kepernyo),
                "nincs kezeloje: %s" % kepernyo)


if __name__ == "__main__":
    unittest.main()
