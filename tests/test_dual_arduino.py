import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import arduino_port
import firmware_update
import serial_reader


def board(port, key, *roles):
    label = " / ".join(arduino_port.BOARD_LABEL[role] for role in roles)
    return arduino_port.BoardPort(port, key, frozenset(roles), label)


MEGA = board("/dev/ttyACM1", "mega-usb", "mega")
UNO = board("/dev/ttyACM0", "uno-usb", "uno")


class BoardSelectionTests(unittest.TestCase):
    def test_cli_fqbn_and_usb_identity_select_roles_independently_of_order(self):
        output = {"detected_ports": [
            {"port": {"address": candidate.address, "protocol": "serial"},
             "matching_boards": [{"fqbn": arduino_port.BOARD_FQBN[role]}]}
            for candidate, role in [(UNO, "uno"), (MEGA, "mega")]
        ]}
        with patch.object(arduino_port, "usb_identities", return_value={
            UNO.address: UNO.identity, MEGA.address: MEGA.identity,
        }), patch.object(arduino_port.subprocess, "run") as run:
            run.return_value.stdout = json.dumps(output)
            self.assertEqual(arduino_port.resolve_boards(arduino_port.list_boards(), {}),
                             {"mega": MEGA, "uno": UNO})

    def test_unknown_and_duplicate_boards_require_assignment(self):
        generic = board("/dev/ttyUSB0", "generic")
        clone = board("/dev/ttyACM2", "another-mega", "mega")
        self.assertEqual(arduino_port.resolve_boards([generic, MEGA, clone], {}), {})
        self.assertEqual(arduino_port.resolve_boards([generic, MEGA, clone], {
            "mega": MEGA.identity, "uno": generic.identity,
        }), {"mega": MEGA, "uno": generic})
        self.assertNotIn("mega", arduino_port.resolve_boards([UNO], {"mega": UNO.identity}))

    def test_gameplay_follows_the_mega_after_the_ports_swap(self):
        reader = serial_reader.SerialReader("/dev/ttyACM0")
        with (
            patch.object(serial_reader.sys, "platform", "linux"),
            patch.object(arduino_port, "saved_bindings", return_value={"mega": MEGA.identity}),
            patch.object(arduino_port, "usb_identities") as identities,
        ):
            identities.return_value = {"/dev/ttyACM0": UNO.identity, "/dev/ttyACM1": MEGA.identity}
            self.assertEqual(reader._resolve_port(), "/dev/ttyACM1")
            identities.return_value = {"/dev/ttyACM0": MEGA.identity, "/dev/ttyACM1": UNO.identity}
            self.assertEqual(reader._resolve_port(), "/dev/ttyACM0")
            identities.return_value = {"/dev/ttyACM0": UNO.identity}
            self.assertIsNone(reader._resolve_port())


class BoardUpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self.mega_sketch = self.repo / "Mega.ino"
        self.mega_sketch.write_text("mega")
        self.uno_dir = self.repo / "servo_uno"
        self.uno_dir.mkdir()
        self.uno_sketch = self.uno_dir / "servo_uno.ino"
        self.uno_sketch.write_text("uno")
        self.installed_path = self.repo / "installed.json"
        self.original = {
            role: {"identity": candidate.identity,
                   "signature": firmware_update.firmware_signature(sketch, arduino_port.BOARD_FQBN[role])}
            for role, candidate, sketch in (("mega", MEGA, self.repo), ("uno", UNO, self.uno_dir))
        }
        arduino_port.write_settings(self.installed_path, self.original)
        self.addCleanup(patch.stopall)
        patch.object(firmware_update, "FIRMWARE_DIR", str(self.repo)).start()
        patch.object(firmware_update, "INSTALLED_PATH", self.installed_path).start()
        patch.object(arduino_port, "CONFIG_PATH", self.repo / "ports.json").start()
        self.enumerate = patch.object(arduino_port, "list_boards", return_value=[UNO, MEGA]).start()
        self.calls = []
        self.fail_upload = False

    def update(self, target="all"):
        worker = firmware_update.Worker(target)

        def run(args, cwd=None):
            self.calls.append(args)
            return int(self.fail_upload and args[1] == "upload")

        worker.run_cmd = run
        worker.run_safely()
        return worker

    def test_only_uno_is_compiled_and_uploaded_after_its_sketch_changes(self):
        self.uno_sketch.write_text("new Uno")
        self.assertTrue(self.update().success)
        self.assertEqual([cmd[1] for cmd in self.calls], ["pull", "lib", "compile", "upload"])
        self.assertIn("arduino:avr:uno", self.calls[2])
        self.assertIn(UNO.address, self.calls[3])
        self.assertEqual(arduino_port.saved_bindings(), {"uno": UNO.identity})
        self.assertEqual(arduino_port.read_settings(self.installed_path)["mega"], self.original["mega"])
        self.calls.clear()
        self.assertTrue(self.update().success)
        self.assertEqual([cmd[1] for cmd in self.calls], ["pull"])

    def test_unplugged_or_failed_uno_never_records_a_successful_upload(self):
        self.uno_sketch.write_text("new Uno")
        self.enumerate.return_value = [MEGA]
        self.assertTrue(self.update().pending)
        self.assertEqual([cmd[1] for cmd in self.calls], ["pull"])
        self.enumerate.return_value = [MEGA, UNO]
        self.fail_upload = True
        self.assertFalse(self.update("uno").success)
        self.assertEqual(arduino_port.read_settings(self.installed_path), self.original)

    def test_panel_is_checked_again_after_compiling(self):
        self.uno_sketch.write_text("new Uno")
        self.enumerate.side_effect = [[UNO, MEGA], [MEGA]]
        self.assertFalse(self.update("uno").success)
        self.assertEqual([cmd[1] for cmd in self.calls], ["pull", "lib", "compile"])
