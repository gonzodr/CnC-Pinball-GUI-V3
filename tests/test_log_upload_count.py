"""A "varakozo naplok" szamolasa: az eppen irt fajl nem varakozik.

2026-12-04-en a kabinetben a naplozas elinditasa utan a menu azonnal
"Naplok feltoltese (2 var)"-t irt - a ket most megnyitott fajlt szamolta.
A feltolto szkript ezeket szandekosan kihagyja (kor szerint szur), tehat a
menu olyan munkat kinalt, amit sosem vegzett volna el.
"""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import pygame  # noqa: F401  (a service_menu importalja)

from service_menu import ServiceMenuController


class FakeSessionLogger(object):
    def __init__(self, path, active=True):
        self.path = path
        self.active = active


class FakeReader(object):
    def __init__(self, log_dir, sensor_log_path=None, session_logger=None):
        self.diagnostic_log_dir = log_dir
        self.sensor_log_path = sensor_log_path
        self.session_logger = session_logger


def menu(reader):
    vezerlo = object.__new__(ServiceMenuController)
    vezerlo.serial_reader = reader
    vezerlo._file_count_cache = None
    vezerlo._file_count_cache_at = 0.0
    return vezerlo


class PendingUploadCountTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.addCleanup(self.tmp.cleanup)

    def ir(self, nev):
        ut = os.path.join(self.dir, nev)
        with open(ut, "w", encoding="utf-8") as f:
            f.write("x")
        return ut

    def test_closed_logs_are_counted(self):
        self.ir("sensor_log_1.csv.gz")
        self.ir("session_1.zip")
        vezerlo = menu(FakeReader(self.dir))
        self.assertEqual(vezerlo._pending_upload_count(), 2)

    def test_the_open_sensor_csv_is_not_counted(self):
        aktiv = self.ir("sensor_log_most.csv")
        vezerlo = menu(FakeReader(self.dir, sensor_log_path=aktiv))
        self.assertEqual(vezerlo._pending_upload_count(), 0)

    def test_the_open_session_log_is_not_counted(self):
        aktiv = self.ir("session_most.csv")
        vezerlo = menu(FakeReader(
            self.dir, session_logger=FakeSessionLogger(aktiv)))
        self.assertEqual(vezerlo._pending_upload_count(), 0)

    def test_starting_the_logging_does_not_conjure_two_pending_logs(self):
        # Pontosan az elesben latott allapot: naplozas ON, mas fajl nincs.
        szenzor = self.ir("sensor_log_most.csv")
        szesszio = self.ir("session_most.csv")
        vezerlo = menu(FakeReader(
            self.dir, sensor_log_path=szenzor,
            session_logger=FakeSessionLogger(szesszio)))
        self.assertEqual(vezerlo._pending_upload_count(), 0)

    def test_an_earlier_log_still_counts_while_a_new_one_is_being_written(self):
        self.ir("sensor_log_regi.csv.gz")
        aktiv = self.ir("sensor_log_most.csv")
        vezerlo = menu(FakeReader(self.dir, sensor_log_path=aktiv))
        self.assertEqual(vezerlo._pending_upload_count(), 1)

    def test_a_stopped_logger_no_longer_shields_its_file(self):
        # Leallitas utan a fajl mar feltoltheto, tehat szamolni KELL.
        kesz = self.ir("session_kesz.csv")
        vezerlo = menu(FakeReader(
            self.dir, session_logger=FakeSessionLogger(kesz, active=False)))
        self.assertEqual(vezerlo._pending_upload_count(), 1)

    def test_the_archive_count_is_unaffected(self):
        os.makedirs(os.path.join(self.dir, "archive"))
        with open(os.path.join(self.dir, "archive", "a.zip"), "w") as f:
            f.write("x")
        aktiv = self.ir("sensor_log_most.csv")
        vezerlo = menu(FakeReader(self.dir, sensor_log_path=aktiv))
        self.assertEqual(vezerlo._archive_count(), 1)

    def test_no_reader_is_harmless(self):
        self.ir("session_1.zip")
        vezerlo = menu(None)
        self.assertEqual(vezerlo._active_log_names(), frozenset())


if __name__ == "__main__":
    unittest.main()
