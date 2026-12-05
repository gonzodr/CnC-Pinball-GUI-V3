"""A frissito kiutja a piszkos munkafabol - igazi Git repokkal.

A baj eles volt: a kabineten a GUI frissites megallt azzal, hogy "helyi
kod/asset modositas van", felsorolta a fajlokat, es ott vege is volt. A
gep elott negy gomb van; a piroson kivul nem maradt semmi. Vagyis a GUI-t
nem lehetett frissiteni anelkul, hogy valaki billentyuzettel odamenjen -
pont azt a karbantartast teszi lehetetlenne, amiert a szerviz menu van.

Ket resze volt a hibanak, es a masodik rosszabb: a `git diff HEAD` NEM
latja a koveteten kivuli fajlokat, igy egy kezzel felmasolt fajl (ami
idokozben bekerult a repoba) eszrevetlenul maradt, es a pull akkor is
elhasalt, ha a modositasokat valaki elintezte.

A tesztek igazi repokat epitenek egy ideiglenes mappaban, mert a lenyeg
pont a git viselkedese: mit lat a status, mit hoz a pull, mi marad meg.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from gui_update import (BLOCK_MODIFIED, BLOCK_UNTRACKED, GuiUpdateWorker,
                        RUNTIME_FILES)


def git(mappa, *args):
    return subprocess.run(["git", *args], cwd=mappa, capture_output=True,
                          text=True, check=True)


def ir(mappa, utvonal, tartalom):
    teljes = os.path.join(mappa, utvonal)
    os.makedirs(os.path.dirname(teljes), exist_ok=True)
    with open(teljes, "w", encoding="utf-8") as f:
        f.write(tartalom)


class RepoTeszt(unittest.TestCase):
    """Egy "tavoli" es egy "kabinet" repo, kozottuk igazi pull-lal."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cnc-gui-update-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.tavoli = os.path.join(self.tmp, "tavoli")
        self.kabinet = os.path.join(self.tmp, "kabinet")
        self.mentes = os.path.join(self.tmp, "backups")

        os.makedirs(self.tavoli)
        git(self.tavoli, "init", "-q", "-b", "main")
        git(self.tavoli, "config", "user.email", "teszt@pelda.hu")
        git(self.tavoli, "config", "user.name", "Teszt")
        ir(self.tavoli, "src/main.py", "elso valtozat\n")
        ir(self.tavoli, "src/hiscores.json", '[{"name": "OBI"}]\n')
        git(self.tavoli, "add", "-A")
        git(self.tavoli, "commit", "-qm", "elso")

        git(self.tmp, "clone", "-q", self.tavoli, self.kabinet)
        git(self.kabinet, "config", "user.email", "teszt@pelda.hu")
        git(self.kabinet, "config", "user.name", "Teszt")

    def tavoli_commit(self, utvonal, tartalom, uzenet="ujabb"):
        ir(self.tavoli, utvonal, tartalom)
        git(self.tavoli, "add", "-A")
        git(self.tavoli, "commit", "-qm", uzenet)

    def munkas(self, force=False):
        return GuiUpdateWorker(repo_dir=self.kabinet, force=force,
                               backup_root=self.mentes)

    def futtat(self, force=False):
        m = self.munkas(force=force)
        m.run()
        return m

    def olvas(self, utvonal):
        with open(os.path.join(self.kabinet, utvonal), encoding="utf-8") as f:
            return f.read()


class CleanTreeTests(RepoTeszt):
    def test_a_clean_tree_updates(self):
        self.tavoli_commit("src/main.py", "masodik valtozat\n")
        m = self.futtat()
        self.assertTrue(m.success, "\n".join(m.get_lines()))
        self.assertFalse(m.blocked)
        self.assertEqual(self.olvas("src/main.py"), "masodik valtozat\n")

    def test_runtime_data_never_blocks_the_update(self):
        # A kabinet futas kozben irja a hiscore tablat; ha ez blokkolna, a
        # GUI-t soha nem lehetne frissiteni egy hasznalt gepen.
        self.tavoli_commit("src/main.py", "masodik valtozat\n")
        ir(self.kabinet, "src/hiscores.json", '[{"name": "BUZ"}]\n')
        m = self.futtat()
        self.assertTrue(m.success, "\n".join(m.get_lines()))
        self.assertEqual(self.olvas("src/hiscores.json"), '[{"name": "BUZ"}]\n')

    def test_the_runtime_list_covers_the_scoreboard(self):
        self.assertIn("src/hiscores.json", RUNTIME_FILES)
        self.assertIn("src/thanks_names.json", RUNTIME_FILES)

    def test_an_unrelated_untracked_file_is_not_a_blocker(self):
        # Sajat jegyzet, logs/ - ezek nem utkoznek a frissitessel.
        self.tavoli_commit("src/main.py", "masodik valtozat\n")
        ir(self.kabinet, "jegyzet.txt", "sajat\n")
        m = self.futtat()
        self.assertTrue(m.success, "\n".join(m.get_lines()))
        self.assertEqual(self.olvas("jegyzet.txt"), "sajat\n")


class BlockerTests(RepoTeszt):
    def test_a_modified_file_blocks_and_is_named(self):
        self.tavoli_commit("src/main.py", "masodik valtozat\n")
        ir(self.kabinet, "src/main.py", "kezzel atirva\n")
        m = self.futtat()
        self.assertFalse(m.success)
        self.assertTrue(m.blocked)
        self.assertEqual(m.blockers, [(BLOCK_MODIFIED, "src/main.py")])
        # A fajlt nem bantottuk.
        self.assertEqual(self.olvas("src/main.py"), "kezzel atirva\n")
        self.assertIn("src/main.py", "\n".join(m.get_lines()))

    def test_an_untracked_file_the_update_brings_is_a_blocker(self):
        # EZ volt a nem latott eset: a `git diff HEAD` nem lat koveteten
        # kivuli fajlt, igy a frissito tisztanak hitte a munkafat, a pull
        # viszont elhasalt rajta.
        self.tavoli_commit("src/uj_modul.py", "a repobol\n")
        ir(self.kabinet, "src/uj_modul.py", "kezzel felmasolva\n")
        m = self.futtat()
        self.assertFalse(m.success)
        self.assertTrue(m.blocked)
        self.assertEqual(m.blockers, [(BLOCK_UNTRACKED, "src/uj_modul.py")])

    def test_both_kinds_of_blocker_are_listed_together(self):
        self.tavoli_commit("src/main.py", "masodik\n")
        self.tavoli_commit("src/uj_modul.py", "a repobol\n")
        ir(self.kabinet, "src/main.py", "kezzel atirva\n")
        ir(self.kabinet, "src/uj_modul.py", "kezzel felmasolva\n")
        m = self.futtat()
        # A modositottak allnak elol, utanuk az utban levo uj fajlok: a
        # gep elott ebben a sorrendben erthetobb, mit kell atgondolni.
        self.assertEqual(m.blockers,
                         [(BLOCK_MODIFIED, "src/main.py"),
                          (BLOCK_UNTRACKED, "src/uj_modul.py")])

    def test_nothing_is_saved_when_only_reporting(self):
        # A sima (nem kenyszeritett) futas semmit nem mozdit meg.
        self.tavoli_commit("src/main.py", "masodik\n")
        ir(self.kabinet, "src/main.py", "kezzel atirva\n")
        self.futtat()
        self.assertFalse(os.path.exists(self.mentes))


class ForceTests(RepoTeszt):
    def test_forcing_saves_discards_and_updates(self):
        self.tavoli_commit("src/main.py", "masodik valtozat\n")
        ir(self.kabinet, "src/main.py", "kezzel atirva\n")
        m = self.futtat(force=True)
        self.assertTrue(m.success, "\n".join(m.get_lines()))
        self.assertEqual(self.olvas("src/main.py"), "masodik valtozat\n")

    def test_the_discarded_work_is_saved_first(self):
        # Ez a lenyeg: az eldobas visszafordithatatlan, a gep elott allo
        # ember nem tud mast csinalni - a munkajanak meg kell maradnia.
        self.tavoli_commit("src/main.py", "masodik valtozat\n")
        ir(self.kabinet, "src/main.py", "kezzel atirva\n")
        m = self.futtat(force=True)
        mentett = []
        for gyoker, _mappak, fajlok in os.walk(self.mentes):
            for f in fajlok:
                mentett.append(os.path.join(gyoker, f))
        self.assertEqual(len(mentett), 1, mentett)
        with open(mentett[0], encoding="utf-8") as f:
            self.assertEqual(f.read(), "kezzel atirva\n")
        self.assertIn("Mentve", "\n".join(m.get_lines()))

    def test_forcing_removes_the_untracked_collision(self):
        self.tavoli_commit("src/uj_modul.py", "a repobol\n")
        ir(self.kabinet, "src/uj_modul.py", "kezzel felmasolva\n")
        m = self.futtat(force=True)
        self.assertTrue(m.success, "\n".join(m.get_lines()))
        self.assertEqual(self.olvas("src/uj_modul.py"), "a repobol\n")

    def test_forcing_keeps_the_scoreboard(self):
        # A kenyszerites a kodra vonatkozik, nem a jatekosok eredmenyere.
        self.tavoli_commit("src/main.py", "masodik\n")
        ir(self.kabinet, "src/main.py", "kezzel atirva\n")
        ir(self.kabinet, "src/hiscores.json", '[{"name": "BUZ"}]\n')
        m = self.futtat(force=True)
        self.assertTrue(m.success, "\n".join(m.get_lines()))
        self.assertEqual(self.olvas("src/hiscores.json"), '[{"name": "BUZ"}]\n')

    def test_a_failed_save_does_not_discard_anything(self):
        # Ha a mentes nem megy (tele kartya, csak olvashato mappa), akkor
        # SEMMIT nem szabad eldobni - kulonben a munka nyom nelkul vesz el.
        self.tavoli_commit("src/main.py", "masodik\n")
        ir(self.kabinet, "src/main.py", "kezzel atirva\n")
        m = self.munkas(force=True)

        def hasal(_blokkolok):
            raise OSError("nincs hely az eszkozon")

        m._save_blockers = hasal
        m.run()
        self.assertFalse(m.success)
        self.assertEqual(self.olvas("src/main.py"), "kezzel atirva\n")
        self.assertIn("nem nyulok semmihez", "\n".join(m.get_lines()))

    def test_the_backup_folder_is_named_in_the_log(self):
        self.tavoli_commit("src/main.py", "masodik\n")
        ir(self.kabinet, "src/main.py", "kezzel atirva\n")
        m = self.futtat(force=True)
        naplo = "\n".join(m.get_lines())
        self.assertIn("backups", naplo)
        self.assertIn("gui-update-", naplo)


class MenuTests(unittest.TestCase):
    """A negy gomb utja: blokkolt frissites -> megerosites -> kenyszerites."""

    def menu(self, **allapot):
        import pygame
        os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
        os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
        pygame.init()
        from service_menu import ServiceMenuController
        vezerlo = ServiceMenuController(None, None, [])
        vezerlo.screen = "gui_update"
        if allapot:
            vezerlo.gui_update_worker = SimpleNamespace(
                backup_root="/home/pinball/backups", start=Mock(), **allapot)
        return vezerlo

    def blokkolt(self):
        return self.menu(done=True, success=False, blocked=True,
                         blockers=[(BLOCK_MODIFIED, "src/score_gui.py"),
                                   (BLOCK_UNTRACKED, "src/wifi_manager.py")])

    def zold(self, vezerlo):
        import pygame
        vezerlo.handle_pygame_events(
            [pygame.event.Event(pygame.KEYDOWN, key=pygame.K_RETURN)])

    def piros(self, vezerlo):
        import pygame
        vezerlo.handle_pygame_events(
            [pygame.event.Event(pygame.KEYDOWN, key=pygame.K_ESCAPE)])

    def test_the_blocked_screen_offers_a_way_out(self):
        # Ez volt a panasz: a felsorolas utan csak a piros gomb maradt.
        vezerlo = self.blokkolt()
        self.assertEqual(vezerlo.button_legend()[1], "ELDOBAS + FRISSITES")

    def test_green_on_a_blocked_update_asks_first(self):
        vezerlo = self.blokkolt()
        self.zold(vezerlo)
        self.assertEqual(vezerlo.screen, "confirm")
        # A kurzor a "Megse"-n all: veletlen koppintas nem dob el semmit.
        self.assertEqual(vezerlo.confirm_cursor, 0)
        self.assertEqual(vezerlo.confirm_back, "gui_update")

    def test_the_question_says_how_many_files_and_where_they_go(self):
        vezerlo = self.blokkolt()
        self.zold(vezerlo)
        self.assertIn("2", vezerlo.confirm_detail)
        self.assertIn("backups", vezerlo.confirm_detail)

    def test_cancelling_returns_to_the_update_screen(self):
        vezerlo = self.blokkolt()
        self.zold(vezerlo)
        self.piros(vezerlo)
        self.assertEqual(vezerlo.screen, "gui_update")

    def test_confirming_starts_a_forced_update(self):
        vezerlo = self.blokkolt()
        self.zold(vezerlo)
        vezerlo.confirm_cursor = 1
        ujmunkas = SimpleNamespace(done=False, success=False, blocked=False,
                                   blockers=[], start=Mock())
        with patch("service_menu.GuiUpdateWorker",
                   return_value=ujmunkas) as gyar:
            self.zold(vezerlo)
        gyar.assert_called_once_with(force=True)
        ujmunkas.start.assert_called_once()
        self.assertEqual(vezerlo.screen, "gui_update")

    def test_green_does_nothing_while_the_update_is_running(self):
        vezerlo = self.menu(done=False, success=False, blocked=False,
                            blockers=[])
        self.zold(vezerlo)
        self.assertEqual(vezerlo.screen, "gui_update")
        self.assertIsNone(vezerlo.button_legend()[1])

    def test_a_half_finished_worker_cannot_be_acted_on(self):
        """A munkas eloszor blocked-re vall, es csak a finally-ben lesz done.

        Ebben a kis resben a zold gomb mar kiutat ajanlana egy meg futo
        munkara. Csak a done szamit: addig egyik gomb sem tesz semmit.
        """
        vezerlo = self.menu(done=False, success=False, blocked=True,
                            blockers=[(BLOCK_MODIFIED, "src/score_gui.py")])
        self.assertIsNone(vezerlo.button_legend()[1])
        self.zold(vezerlo)
        self.assertEqual(vezerlo.screen, "gui_update")

    def test_red_still_works_while_the_update_runs(self):
        """Frissites kozben sem nemulhat el a menu.

        A gomb-nyeles azert volt, hogy ne induljon masodik updater, de
        MINDEN gombot elnyelt. Egy lassu hotspoton a fetch percekig tart,
        es a gep elott allva ez megint zsakutcanak latszik.
        """
        vezerlo = self.menu(done=False, success=False, blocked=False,
                            blockers=[])
        self.piros(vezerlo)
        self.assertEqual(vezerlo.screen, "updates")

    def test_a_second_update_cannot_be_started_while_one_runs(self):
        """Kilepni szabad, masodik pullt inditani nem.

        Ket parhuzamos git muvelet ugyanabban a repoban zarolasi hibat
        vagy felig atirt munkafat hagyna - a kabineten ezt senki nem
        tudna kijavitani.
        """
        import pygame
        vezerlo = self.menu(done=False, success=False, blocked=False,
                            blockers=[])
        fut = vezerlo.gui_update_worker
        self.piros(vezerlo)
        self.assertEqual(vezerlo.screen, "updates")
        vezerlo.cursor = 0
        with patch("service_menu.GuiUpdateWorker") as gyar:
            vezerlo.handle_pygame_events(
                [pygame.event.Event(pygame.KEYDOWN, key=pygame.K_RETURN)])
            gyar.assert_not_called()
        # A futo munkas megvan; amint vegez, ujra be lehet lepni.
        self.assertIs(vezerlo.gui_update_worker, fut)
        self.assertEqual(vezerlo.screen, "updates")

    def test_a_finished_worker_is_cleared_when_reopening(self):
        import pygame
        vezerlo = self.menu(done=True, success=True, blocked=False,
                            blockers=[])
        self.piros(vezerlo)
        vezerlo.cursor = 0
        vezerlo.handle_pygame_events(
            [pygame.event.Event(pygame.KEYDOWN, key=pygame.K_RETURN)])
        self.assertEqual(vezerlo.screen, "gui_update")
        self.assertIsNone(vezerlo.gui_update_worker)

    def test_the_handler_itself_refuses_an_unfinished_worker(self):
        """Nem eleg, hogy a kozos gomb-orzo kiszuri.

        Az az orzo tavol van, a handle_pygame_events-ben, es a cel ott
        mas volt (ne induljon masodik updater). Ha valaki atirja vagy
        szukiti, ennek a kepernyonek akkor sem szabad egy meg futo
        munkara eldobast vagy ujrainditast inditania.
        """
        import pygame
        for allapot in ({"success": True, "blocked": False},
                        {"success": False, "blocked": True}):
            vezerlo = self.menu(done=False, blockers=[], **allapot)
            fut = vezerlo.gui_update_worker
            vezerlo._handle_gui_update(
                pygame.event.Event(pygame.KEYDOWN, key=pygame.K_RETURN))
            self.assertEqual(vezerlo.screen, "gui_update", allapot)
            self.assertFalse(vezerlo.should_restart_gui, allapot)
            self.assertIs(vezerlo.gui_update_worker, fut, allapot)

    def test_a_half_finished_success_cannot_restart_the_gui(self):
        vezerlo = self.menu(done=False, success=True, blocked=False,
                            blockers=[])
        self.zold(vezerlo)
        self.assertFalse(vezerlo.should_restart_gui)

    def test_a_plain_failure_offers_no_way_out(self):
        # Halozati hiba utan nincs mit eldobni: ne ajanljunk fel semmit.
        vezerlo = self.menu(done=True, success=False, blocked=False,
                            blockers=[])
        self.assertIsNone(vezerlo.button_legend()[1])
        self.zold(vezerlo)
        self.assertEqual(vezerlo.screen, "gui_update")

    def test_a_finished_update_still_offers_the_restart(self):
        vezerlo = self.menu(done=True, success=True, blocked=False,
                            blockers=[])
        self.assertEqual(vezerlo.button_legend()[1], "GUI UJRAINDITAS")
        self.zold(vezerlo)
        self.assertTrue(vezerlo.should_restart_gui)

    def test_the_first_press_starts_a_normal_update(self):
        vezerlo = self.menu()
        self.assertIsNone(vezerlo.gui_update_worker)
        self.assertEqual(vezerlo.button_legend()[1], "FRISSITES")
        munkas = SimpleNamespace(done=False, success=False, blocked=False,
                                 blockers=[], start=Mock())
        with patch("service_menu.GuiUpdateWorker",
                   return_value=munkas) as gyar:
            self.zold(vezerlo)
        gyar.assert_called_once_with(force=False)


class NoRepoTests(unittest.TestCase):
    def test_a_missing_repo_is_reported_not_crashed(self):
        tmp = tempfile.mkdtemp(prefix="cnc-nem-repo-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        m = GuiUpdateWorker(repo_dir=tmp, backup_root=os.path.join(tmp, "b"))
        m.run()
        self.assertTrue(m.done)
        self.assertFalse(m.success)
        self.assertFalse(m.blocked)
        self.assertTrue(m.get_lines())


if __name__ == "__main__":
    unittest.main()
