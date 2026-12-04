"""Teljes jatekmenet-naplozas: CSV tartalom, receptkonyv, csomagolas, menu."""

import csv
import io
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import pygame

from session_logger import SWITCH_NAMES, SessionLogger
from service_menu import ServiceMenuController


class FakeKey(object):
    """Annyi egy pygame KEYDOWN-bol, amennyit a menu olvas."""

    def __init__(self, key):
        self.key = key
        self.unicode = ""
        self.cabinet = True


def rows_of(zip_path, csv_name):
    with zipfile.ZipFile(zip_path) as zf:
        text = zf.read(csv_name).decode("utf-8")
    return list(csv.DictReader(io.StringIO(text)))


class SessionLoggerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = self._tmp.name
        self.addCleanup(self._tmp.cleanup)

    def test_switch_lines_are_split_into_named_columns(self):
        lg = SessionLogger(self.dir)
        csv_path = lg.start()
        lg.log_serial_in("SW,47,0,12345")
        zip_path = lg.stop()

        rows = rows_of(zip_path, os.path.basename(csv_path))
        sw = [r for r in rows if r["kind"] == "SW"]
        self.assertEqual(len(sw), 1)
        self.assertEqual(sw[0]["sw_pin"], "47")
        self.assertEqual(sw[0]["sw_name"], "startButton")
        self.assertEqual(sw[0]["sw_state"], "0")
        self.assertEqual(sw[0]["t_fw_ms"], "12345")
        # A nyers sor valtozatlanul megmarad a feldolgozott mezok mellett.
        self.assertEqual(sw[0]["raw"], "SW,47,0,12345")

    def test_unknown_pin_is_recorded_not_dropped(self):
        """Egy ismeretlen lab nem tunhet el: a naplo a hardvert rogziti, nem a
        sajat elkepzelesunket rola."""
        lg = SessionLogger(self.dir)
        csv_path = lg.start()
        lg.log_serial_in("SW,201,1,500")
        rows = rows_of(lg.stop(), os.path.basename(csv_path))
        sw = [r for r in rows if r["kind"] == "SW"][0]
        self.assertEqual(sw["sw_pin"], "201")
        self.assertEqual(sw["sw_name"], "ismeretlen_lab_201")

    def test_malformed_switch_line_survives_as_raw(self):
        lg = SessionLogger(self.dir)
        csv_path = lg.start()
        lg.log_serial_in("SW,nemszam,x,y")
        rows = rows_of(lg.stop(), os.path.basename(csv_path))
        bad = [r for r in rows if r["raw"] == "SW,nemszam,x,y"][0]
        self.assertEqual(bad["sw_pin"], "")
        self.assertEqual(bad["detail"], "nemszam,x,y")

    def test_sequence_numbers_have_no_gaps(self):
        """A seq hezagmentessege az egyetlen jelzes arrol, hogy nem veszett sor."""
        lg = SessionLogger(self.dir)
        csv_path = lg.start()
        for i in range(25):
            lg.log_serial_in(f"SCORE,{i},1,1,1,0,0")
        rows = rows_of(lg.stop(), os.path.basename(csv_path))
        self.assertEqual([int(r["seq"]) for r in rows],
                         list(range(1, len(rows) + 1)))

    def test_all_directions_are_captured(self):
        lg = SessionLogger(self.dir)
        csv_path = lg.start()
        lg.log_serial_in("SCORE,1,1,1,1,0,0")
        lg.log_serial_out("SWITCH_LOG,START")
        lg.log_key("F3")
        lg.log_gui("STATE", "attract -> game")
        lg.log_serial_error("[Errno 5] I/O error")
        rows = rows_of(lg.stop(), os.path.basename(csv_path))
        self.assertEqual({"GUI", "IN", "OUT", "KEY", "ERR"},
                         {r["dir"] for r in rows})

    def test_zip_holds_both_log_and_codebook_and_csv_is_removed(self):
        lg = SessionLogger(self.dir)
        csv_path = lg.start()
        lg.log_serial_in("SCORE,1,1,1,1,0,0")
        zip_path = lg.stop()
        with zipfile.ZipFile(zip_path) as zf:
            self.assertEqual({os.path.basename(csv_path), "OLVASS_EL.txt"},
                             set(zf.namelist()))
            self.assertIsNone(zf.testzip())
        # A CSV csak az ellenorzott zip utan tunhet el.
        self.assertFalse(os.path.exists(csv_path))

    def test_codebook_documents_every_column(self):
        lg = SessionLogger(self.dir)
        lg.start()
        book = zipfile.ZipFile(lg.stop()).read("OLVASS_EL.txt").decode("utf-8")
        from session_logger import COLUMNS
        for column in COLUMNS:
            self.assertIn(column, book, f"a receptkonyv nem irja le: {column}")

    def test_codebook_flags_a_firmware_gui_table_mismatch(self):
        """Ha a firmware mas labakat ismer, mint a GUI, arrol a naplot olvasonak
        tudnia kell - kulonben csendben rossz neveket hinne el."""
        lg = SessionLogger(self.dir)
        lg.start()
        lg.log_serial_in("SWITCH_LOG,STARTED,47:1,201:0")
        book = zipfile.ZipFile(lg.stop()).read("OLVASS_EL.txt").decode("utf-8")
        self.assertIn("ELTERES", book)
        self.assertIn("201", book)

    def test_codebook_confirms_a_matching_table(self):
        lg = SessionLogger(self.dir)
        lg.start()
        lg.log_serial_in("SWITCH_LOG,STARTED," +
                         ",".join(f"{p}:1" for p in sorted(SWITCH_NAMES)))
        book = zipfile.ZipFile(lg.stop()).read("OLVASS_EL.txt").decode("utf-8")
        self.assertIn("szinkronban", book)
        self.assertNotIn("ELTERES", book)

    def test_stop_without_start_is_harmless(self):
        self.assertIsNone(SessionLogger(self.dir).stop())

    def test_start_twice_keeps_the_first_file(self):
        lg = SessionLogger(self.dir)
        first = lg.start()
        self.assertEqual(lg.start(), first)
        lg.stop()

    def test_unwritable_directory_reports_instead_of_raising(self):
        lg = SessionLogger(os.path.join(self.dir, "nincs.txt", "melyebb"))
        open(os.path.join(self.dir, "nincs.txt"), "w").close()
        self.assertIsNone(lg.start())
        self.assertTrue(lg.last_error)


class ArchiveAndUploadMenuTests(unittest.TestCase):
    """A menu oldali hibakezeles: minden kilepesi kodnak legyen magyar uzenete."""

    def _menu(self, log_dir):
        menu = object.__new__(ServiceMenuController)
        menu.serial_reader = None
        menu.screen = "diagnostics"
        menu.status_message = ""
        menu.cursor = 0
        menu._log_dir_override = log_dir
        # a _log_dir() a serial_reader-bol olvas; itt nincs, ezert raktarozunk
        menu.__dict__["_log_dir"] = lambda: log_dir
        menu.confirm_action = ""
        menu.confirm_cursor = 0
        menu.confirm_back = "diagnostics"
        menu.confirm_back_cursor = 0
        return menu

    def test_every_script_exit_code_has_a_message(self):
        documented = {0, 10, 20, 30, 31, 32, 40, 41}
        self.assertEqual(documented,
                         set(ServiceMenuController.UPLOAD_EXIT_MESSAGES))

    def test_upload_result_is_translated_for_each_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            for code, expected in ServiceMenuController.UPLOAD_EXIT_MESSAGES.items():
                menu = self._menu(tmp)
                menu._upload_result = (code, "", "")
                menu._poll_log_upload()
                if code == 0:
                    continue  # sikernel a szkript sajat utolso sora nyer
                self.assertEqual(menu.status_message, expected)

    def test_success_prefers_the_scripts_own_last_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            menu = self._menu(tmp)
            menu._upload_result = (0, "Tomoritve: 2 fajl.\nFeltoltve es archivalva: 2 fajl.\n", "")
            menu._poll_log_upload()
            self.assertEqual(menu.status_message, "Feltoltve es archivalva: 2 fajl.")

    def test_timeout_and_launch_failures_are_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            for code, needle in ((-1, "sem fejezodott be"),
                                 (-2, "nem indithato"),
                                 (-3, "Varatlan hiba")):
                menu = self._menu(tmp)
                menu._upload_result = (code, "", "reszletek")
                menu._poll_log_upload()
                self.assertIn(needle, menu.status_message)

    def test_unknown_exit_code_still_says_something_useful(self):
        with tempfile.TemporaryDirectory() as tmp:
            menu = self._menu(tmp)
            menu._upload_result = (77, "", "valami egzotikus baj")
            menu._poll_log_upload()
            self.assertIn("77", menu.status_message)
            self.assertIn("egzotikus", menu.status_message)

    def test_archive_clear_asks_on_the_confirmation_screen(self):
        # Korabban "nyomd meg megegyszer" volt, statuszsorban elrejtett
        # masodik lepeskent; most ugyanaz a megerosito kepernyo jon, mint
        # minden mas visszafordithatatlan muveletre, es a kurzor a
        # "Megse"-n all.
        with tempfile.TemporaryDirectory() as tmp:
            archive = os.path.join(tmp, "archive")
            os.makedirs(archive)
            for name in ("session_a.zip", "sensor_log_b.csv.gz"):
                open(os.path.join(archive, name), "w").close()
            menu = self._menu(tmp)

            menu._clear_log_archive()
            self.assertEqual(menu.screen, "confirm")
            self.assertEqual(menu.confirm_cursor, 0)
            self.assertIn("2", menu.confirm_question)
            self.assertEqual(len(os.listdir(archive)), 2, "elsore nem torolhet")

            # A zold gomb a "Megse" allason nem torol.
            menu._handle_confirm(FakeKey(pygame.K_RETURN))
            self.assertEqual(len(os.listdir(archive)), 2)
            self.assertEqual(menu.screen, "diagnostics")

            menu._clear_log_archive()
            menu._handle_confirm(FakeKey(pygame.K_DOWN))
            menu._handle_confirm(FakeKey(pygame.K_RETURN))
            self.assertIn("Torolve: 2", menu.status_message)
            self.assertEqual(os.listdir(archive), [])

    def test_red_on_the_archive_confirmation_keeps_the_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = os.path.join(tmp, "archive")
            os.makedirs(archive)
            open(os.path.join(archive, "session_a.zip"), "w").close()
            menu = self._menu(tmp)
            menu._clear_log_archive()
            menu._handle_confirm(FakeKey(pygame.K_ESCAPE))
            self.assertEqual(len(os.listdir(archive)), 1)
            self.assertEqual(menu.screen, "diagnostics")

    def test_archive_clear_on_empty_archive_says_so(self):
        with tempfile.TemporaryDirectory() as tmp:
            menu = self._menu(tmp)
            menu._clear_log_archive()
            self.assertIn("ures", menu.status_message)



if __name__ == "__main__":
    unittest.main()
