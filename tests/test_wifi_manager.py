"""A WiFi-kezelo modul tesztjei.

Sem sudo, sem NetworkManager nem kell hozzajuk: a WifiManager futtatoja
befecskendezheto, igy a valos `cnc-wifi` kimeneteit jatsszuk vissza.
"""

import os
import subprocess
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from wifi_manager import WifiManager, WifiWorker, HIBA_UZENETEK


def futtato(rc=0, out="", err="", kivetel=None, naplo=None):
    def fut(args, stdin_text, timeout):
        if naplo is not None:
            naplo.append((list(args), stdin_text, timeout))
        if kivetel is not None:
            raise kivetel
        return rc, out, err
    return fut


class StatusParseTests(unittest.TestCase):
    def test_kulcs_ertek_parokat_olvas(self):
        szoveg = "iface=wlan0\nssid=Fingos 2.4\nsignal=78\nip=192.168.1.37/24\n"
        adat = WifiManager.parse_status(szoveg)
        self.assertEqual(adat["ssid"], "Fingos 2.4")
        self.assertEqual(adat["signal"], "78")
        self.assertEqual(adat["ip"], "192.168.1.37/24")

    def test_az_ertekben_lehet_egyenlosegjel(self):
        adat = WifiManager.parse_status('tailscale_state=active; relay="fra"')
        self.assertEqual(adat["tailscale_state"], 'active; relay="fra"')

    def test_ures_es_hibas_sorokat_atugorja(self):
        adat = WifiManager.parse_status("\nnincs egyenlosegjel\nssid=X\n\n")
        self.assertEqual(adat, {"ssid": "X"})


class ProfileParseTests(unittest.TestCase):
    MINTA = (
        "netplan-wlan0-Fingos 2.4\tyes\t100\tnem\tigen\n"
        "hotspot-s23\tyes\t1\tigen\tnem\n"
    )

    def test_mezoket_helyesen_olvas(self):
        profilok = WifiManager.parse_profiles(self.MINTA)
        self.assertEqual(len(profilok), 2)
        otthon = profilok[0]
        self.assertEqual(otthon["nev"], "netplan-wlan0-Fingos 2.4")
        self.assertTrue(otthon["autoconnect"])
        self.assertEqual(otthon["prioritas"], 100)
        self.assertFalse(otthon["tartos"])
        self.assertTrue(otthon["aktiv"])

    def test_az_aktiv_kerul_elore(self):
        forditva = (
            "hotspot-s23\tyes\t200\tigen\tnem\n"
            "Fingos 2.4\tyes\t100\tnem\tigen\n"
        )
        profilok = WifiManager.parse_profiles(forditva)
        # A hotspot prioritasa nagyobb, megis az aktiv all elol.
        self.assertEqual(profilok[0]["nev"], "Fingos 2.4")

    def test_ertelmetlen_prioritas_nullara_esik(self):
        profilok = WifiManager.parse_profiles("X\tyes\tnem-szam\tigen\tnem\n")
        self.assertEqual(profilok[0]["prioritas"], 0)

    def test_hianyos_sorokat_eldob(self):
        self.assertEqual(WifiManager.parse_profiles("X\tyes\t1\n\n"), [])


class ScanParseTests(unittest.TestCase):
    def test_jel_szerint_rendez_es_duplikatumot_szur(self):
        szoveg = "Gyenge\t20\tWPA2\nEros\t90\tWPA2\nEros\t85\tWPA2\n"
        halozatok = WifiManager.parse_scan(szoveg)
        self.assertEqual([h["ssid"] for h in halozatok], ["Eros", "Gyenge"])

    def test_ures_ssid_kimarad(self):
        self.assertEqual(WifiManager.parse_scan("\t70\tWPA2\n"), [])

    def test_ures_biztonsag_nyilt(self):
        self.assertEqual(WifiManager.parse_scan("Vendeg\t50\t\n")[0]["biztonsag"], "nyilt")

    def test_ketpontot_visszafejt(self):
        self.assertEqual(WifiManager.parse_scan("a\\:b\t50\tWPA2\n")[0]["ssid"], "a:b")


class RunTests(unittest.TestCase):
    def test_sikeres_futas(self):
        m = WifiManager(runner=futtato(0, "ssid=X\n"))
        ok, out, hiba = m.run("status")
        self.assertTrue(ok)
        self.assertEqual(hiba, "")

    def test_hibas_kilepesi_kod_uzenetet_ad(self):
        m = WifiManager(runner=futtato(1, "", "HIBA: nem letezo WiFi profil: Q\n"))
        ok, _, hiba = m.run("connect", "Q")
        self.assertFalse(ok)
        self.assertEqual(hiba, "nem letezo WiFi profil: Q")

    def test_ures_stderr_eseten_is_van_uzenet(self):
        m = WifiManager(runner=futtato(3, "", ""))
        ok, _, hiba = m.run("scan")
        self.assertFalse(ok)
        self.assertIn("3", hiba)

    def test_idotullepes(self):
        m = WifiManager(runner=futtato(kivetel=subprocess.TimeoutExpired("cnc-wifi", 5)))
        ok, _, hiba = m.run("connect", "X")
        self.assertFalse(ok)
        self.assertEqual(hiba, HIBA_UZENETEK["idotullepes"])

    def test_hianyzo_binaris(self):
        m = WifiManager(runner=futtato(kivetel=FileNotFoundError()))
        ok, _, hiba = m.run("status")
        self.assertFalse(ok)
        self.assertEqual(hiba, HIBA_UZENETEK["nincs_binaris"])

    def test_sudo_jelszot_ker(self):
        m = WifiManager(runner=futtato(1, "", "sudo: a password is required"))
        ok, _, hiba = m.run("status")
        self.assertFalse(ok)
        self.assertEqual(hiba, HIBA_UZENETEK["nincs_jog"])

    def test_a_jelszo_stdin_en_megy_nem_parameterkent(self):
        naplo = []
        m = WifiManager(runner=futtato(0, "hozzaadva=X\n", naplo=naplo))
        m.add("HaloNev", "titkos-jelszo")
        args, stdin_text, _ = naplo[0]
        self.assertEqual(args, ["add", "HaloNev"])
        self.assertNotIn("titkos-jelszo", " ".join(args))
        self.assertEqual(stdin_text, "titkos-jelszo\n")

    def test_muveletenkent_kulon_idokorlat(self):
        naplo = []
        m = WifiManager(runner=futtato(0, "", naplo=naplo))
        m.run("status")
        m.run("connect", "X")
        self.assertLess(naplo[0][2], naplo[1][2])


class WifiJoinTests(unittest.TestCase):
    def test_existing_profile_is_connected_without_recreating_it(self):
        calls = []

        def runner(args, stdin, timeout):
            calls.append(args)
            if args == ["profiles"]:
                return 0, "Home alias\tyes\t1\tigen\tnem\tHome WiFi\n", ""
            return 0, "", ""

        self.assertEqual(WifiManager(runner=runner).join("Home WiFi", ""), (True, ""))
        self.assertEqual(calls, [["profiles"], ["connect", "Home alias"]])

    def test_failed_connection_rolls_back_without_printing_the_password(self):
        calls = []

        def runner(args, stdin, timeout):
            calls.append((args, stdin))
            if args == ["profiles"]:
                return 0, "Old\tyes\t100\tigen\tigen\n", ""
            if args == ["connect", "Test"]:
                return 1, "", "Authentication failed for sample1234"
            return 0, "", ""

        result = WifiManager(runner=runner).join("Test", "sample1234", hidden=True)
        self.assertFalse(result[0])
        self.assertNotIn("sample1234", result[1])
        self.assertEqual(calls, [
            (["profiles"], None), (["add-hidden", "Test"], "sample1234\n"),
            (["connect", "Test"], None), (["connect", "Old"], None), (["forget", "Test"], None),
        ])


class WorkerTests(unittest.TestCase):
    def _bevar(self, worker, hatarido=5.0):
        vege = time.time() + hatarido
        while time.time() < vege:
            eredmeny = worker.poll()
            if eredmeny is not None:
                return eredmeny
            time.sleep(0.01)
        self.fail("a worker nem fejezte be idoben")

    def test_eredmenyt_ad_vissza(self):
        w = WifiWorker(manager=WifiManager(runner=futtato(0, "")))
        self.assertTrue(w.start("status", lambda: "kesz"))
        ertek, hiba = self._bevar(w)
        self.assertEqual(ertek, "kesz")
        self.assertEqual(hiba, "")

    def test_a_kivetelt_elkapja_nem_dobja_tovabb(self):
        w = WifiWorker(manager=WifiManager(runner=futtato(0, "")))
        def robban():
            raise RuntimeError("elszallt")
        w.start("scan", robban)
        ertek, hiba = self._bevar(w)
        self.assertIsNone(ertek)
        self.assertIn("elszallt", hiba)

    def test_egyszerre_csak_egy_muvelet(self):
        w = WifiWorker(manager=WifiManager(runner=futtato(0, "")))
        akadaly = []
        w.start("connect", lambda: akadaly.append(1) or "elso")
        masodik = w.start("scan", lambda: "masodik")
        self.assertFalse(masodik)
        self._bevar(w)

    def test_befejezes_utan_ujra_inditahato(self):
        w = WifiWorker(manager=WifiManager(runner=futtato(0, "")))
        w.start("status", lambda: "a")
        self._bevar(w)
        self.assertTrue(w.start("status", lambda: "b"))
        ertek, _ = self._bevar(w)
        self.assertEqual(ertek, "b")

    def test_poll_ures_ha_nem_fut_semmi(self):
        w = WifiWorker(manager=WifiManager(runner=futtato(0, "")))
        self.assertIsNone(w.poll())


if __name__ == "__main__":
    unittest.main()


class RealCabinetOutputTests(unittest.TestCase):
    """A kabinet gepebol 2026-12-03-an kimasolt valodi kimenet.

    A mezonevek megvalasztasa egyszer mar hibas volt (a sima "STATE" es a
    nem letezo "connection.filename" ures stringet adott, amitol minden
    profil "nem tartos"-nak latszott), ezert a wrapper tenyleges kimenete
    itt rogzitve van.
    """

    STATUS = (
        "iface=wlan0\n"
        "profile=netplan-wlan0-Fingos 2.4\n"
        "state=connected\n"
        "ssid=Fingos 2.4\n"
        "signal=97\n"
        "ip=192.168.1.37/24\n"
        "gateway=192.168.1.1\n"
        "metered=unknown\n"
        "tailscale_ip=100.91.181.10\n"
        "tailscale_state=100.91.181.10 pinball linux -\n"
    )
    PROFILES = (
        "netplan-wlan0-Fingos 2.4\tyes\t100\tnem\tigen\n"
        "hotspot-s23\tyes\t1\tigen\tnem\n"
    )
    SCAN = (
        "Telekom-Hotspot\t97\tWPA2 802.1X\n"
        "Fingos 5\t85\tWPA2 WPA3\n"
        "Fingos 2.4\t76\tWPA2 WPA3\n"
    )

    def test_status_fields_are_all_populated(self):
        adat = WifiManager.parse_status(self.STATUS)
        self.assertEqual(adat["state"], "connected")
        self.assertEqual(adat["ssid"], "Fingos 2.4")
        self.assertEqual(adat["ip"], "192.168.1.37/24")
        self.assertNotIn("@", adat["tailscale_state"])

    def test_the_netplan_profile_is_not_persistent_but_the_hotspot_is(self):
        profilok = WifiManager.parse_profiles(self.PROFILES)
        netplan, hotspot = profilok
        self.assertFalse(netplan["tartos"])
        self.assertTrue(netplan["aktiv"])
        self.assertEqual(netplan["prioritas"], 100)
        self.assertTrue(hotspot["tartos"])
        self.assertEqual(hotspot["prioritas"], 1)

    def test_the_preferred_priority_beats_the_netplan_profile(self):
        # A netplan 100-on all: ezert kell 200 a preferalashoz, az 1 nem eleg.
        profilok = WifiManager.parse_profiles(self.PROFILES)
        netplan = profilok[0]
        self.assertGreater(200, netplan["prioritas"])
        self.assertLess(1, netplan["prioritas"])

    def test_scan_rows_keep_their_security_text(self):
        halozatok = WifiManager.parse_scan(self.SCAN)
        self.assertEqual([h["ssid"] for h in halozatok],
                         ["Telekom-Hotspot", "Fingos 5", "Fingos 2.4"])
        self.assertEqual(halozatok[0]["biztonsag"], "WPA2 802.1X")
        self.assertEqual(halozatok[0]["jel"], 97)
