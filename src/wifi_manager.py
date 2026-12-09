"""WiFi-vezerles a szerviz menu szamara.

A GUI a kabinetben korlatozott jogu felhasznalokent fut - meg a halozat
szkenneleset sem inditathatja el -, ezert minden muvelet a
`/usr/local/sbin/cnc-wifi` root burkolon keresztul megy, amit a sudoers
jelszo nelkul enged. Lasd tools/cnc-wifi es tools/cnc-wifi.sudoers.

Ket reteg van itt:

- `WifiManager`: egy-egy parancs lefuttatasa es a kimenet ertelmezese.
  A futtato befecskendezheto, ezert a tesztek nem igenyelnek sem sudo-t,
  sem NetworkManagert.
- `WifiWorker`: ugyanez hatterszalon. A menu minden kepkockaban hiv egy
  `poll()`-t; igy egy 10 masodperces halozatvaltas sem fagyasztja be a
  kepernyot. Egyszerre egy muvelet fut.
"""

import os
import subprocess
import threading
import time

BINARY = "/usr/local/sbin/cnc-wifi"

# A muveletek nagyon kulonbozo hosszuak: a status azonnal visszater, a
# kapcsolodas viszont DHCP-re var. Kulon idokorlat mindegyiknek.
TIMEOUTS = {
    "status": 15.0,
    "profiles": 20.0,
    "scan": 30.0,
    "connect": 45.0,
    "prefer": 20.0,
    "unprefer": 20.0,
    "add": 45.0,
    "forget": 20.0,
}
DEFAULT_TIMEOUT = 30.0

HIBA_UZENETEK = {
    "nincs_binaris": "A cnc-wifi helper nincs telepitve (tools/setup_pi.sh).",
    "idotullepes": "A muvelet idotullepessel leallt.",
    "nincs_jog": "Nincs jogosultsag a helper futtatasahoz (sudoers?).",
}


def _unescape(mezo):
    """Az nmcli terse kimenete a ':'-t '\\:'-kent adja vissza."""
    return mezo.replace("\\:", ":").replace("\\\\", "\\")


class WifiManager:
    def __init__(self, binary=BINARY, runner=None):
        self.binary = binary
        # A runner(args, stdin_text, timeout) -> (rc, stdout, stderr).
        self._runner = runner or self._run_subprocess

    # --- futtatas ---

    def available(self):
        if self._runner is not self._run_subprocess:
            return True  # teszt-futtato: mindig elerheto
        return os.path.exists(self.binary)

    def _run_subprocess(self, args, stdin_text, timeout):
        proc = subprocess.run(
            ["sudo", "-n", self.binary] + list(args),
            input=stdin_text,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return proc.returncode, proc.stdout, proc.stderr

    def run(self, parancs, *args, stdin_text=None):
        """(sikeres, kimenet, hibauzenet) harmas."""
        if not self.available():
            return False, "", HIBA_UZENETEK["nincs_binaris"]
        timeout = TIMEOUTS.get(parancs, DEFAULT_TIMEOUT)
        try:
            rc, out, err = self._runner([parancs] + list(args), stdin_text, timeout)
        except subprocess.TimeoutExpired:
            return False, "", HIBA_UZENETEK["idotullepes"]
        except FileNotFoundError:
            return False, "", HIBA_UZENETEK["nincs_binaris"]
        except OSError as exc:
            return False, "", "A helper nem indithato: %s" % exc
        if rc != 0:
            uzenet = (err or "").strip() or "ismeretlen hiba (kilepesi kod %s)" % rc
            if "password is required" in uzenet or "a password is required" in uzenet:
                uzenet = HIBA_UZENETEK["nincs_jog"]
            return False, out, uzenet.replace("HIBA: ", "")
        return True, out, ""

    # --- ertelmezes ---

    @staticmethod
    def parse_status(szoveg):
        """`kulcs=ertek` sorok szotarra. Az ertekben lehet '=' is."""
        adat = {}
        for sor in (szoveg or "").splitlines():
            if "=" not in sor:
                continue
            kulcs, _, ertek = sor.partition("=")
            adat[kulcs.strip()] = ertek.strip()
        return adat

    @staticmethod
    def parse_profiles(szoveg):
        """nev TAB autoconnect TAB prioritas TAB tartos TAB aktiv."""
        profilok = []
        for sor in (szoveg or "").splitlines():
            mezok = sor.split("\t")
            if len(mezok) < 5 or not mezok[0].strip():
                continue
            try:
                prioritas = int(mezok[2])
            except (ValueError, TypeError):
                prioritas = 0
            profile = {
                "nev": _unescape(mezok[0]),
                "autoconnect": mezok[1].strip().lower() in ("yes", "igen", "true"),
                "prioritas": prioritas,
                "tartos": mezok[3].strip().lower() == "igen",
                "aktiv": mezok[4].strip().lower() == "igen",
            }
            if len(mezok) >= 6 and mezok[5]:
                profile["ssid"] = _unescape(mezok[5])
            profilok.append(profile)
        # Az aktiv elol, utana prioritas szerint csokkenoen.
        profilok.sort(key=lambda p: (not p["aktiv"], -p["prioritas"], p["nev"].lower()))
        return profilok

    @staticmethod
    def parse_scan(szoveg):
        """ssid TAB jel TAB biztonsag, a rejtett/ures SSID-ket eldobva."""
        halozatok = []
        latott = set()
        for sor in (szoveg or "").splitlines():
            mezok = sor.split("\t")
            if len(mezok) < 3:
                continue
            ssid = _unescape(mezok[0]).strip()
            if not ssid or ssid in latott:
                continue
            latott.add(ssid)
            try:
                jel = int(mezok[1])
            except (ValueError, TypeError):
                jel = 0
            halozatok.append({
                "ssid": ssid,
                "jel": jel,
                "biztonsag": mezok[2].strip() or "nyilt",
            })
        halozatok.sort(key=lambda h: -h["jel"])
        return halozatok

    # --- magas szintu muveletek ---

    def status(self):
        ok, out, hiba = self.run("status")
        status = self.parse_status(out) if ok else {}
        if status.get("ssid"):
            status["ssid"] = _unescape(status["ssid"])
        return status, hiba

    def profiles(self):
        ok, out, hiba = self.run("profiles")
        return (self.parse_profiles(out) if ok else []), hiba

    def scan(self):
        ok, out, hiba = self.run("scan")
        return (self.parse_scan(out) if ok else []), hiba

    def connect(self, profil):
        return self.run("connect", profil)[0::2]

    def prefer(self, profil):
        return self.run("prefer", profil)[0::2]

    def unprefer(self, profil):
        return self.run("unprefer", profil)[0::2]

    def forget(self, profil):
        return self.run("forget", profil)[0::2]

    def add(self, ssid, jelszo, hidden=False):
        # A jelszo STDIN-en megy at, hogy ne lassa a processzlista.
        return self.run("add-hidden" if hidden else "add", ssid,
                        stdin_text=(jelszo or "") + "\n")[0::2]

    @staticmethod
    def saved_profile(profiles, ssid):
        matching = [profile for profile in profiles
                    if (profile["ssid"] == ssid if profile.get("ssid") else
                        profile["nev"] in (ssid, f"netplan-wlan0-{ssid}"))]
        return next((profile for profile in matching if profile.get("aktiv")),
                    matching[0] if matching else None)

    def join(self, ssid, password, hidden=False):
        profiles, error = self.profiles()
        if error:
            return False, error
        previous = next((profile["nev"] for profile in profiles if profile.get("aktiv")), None)
        existing = self.saved_profile(profiles, ssid)
        if existing and existing.get("aktiv"):
            return True, ""
        if existing:
            profile = existing["nev"]
        else:
            if any(profile["nev"] == ssid for profile in profiles):
                return False, "Már van ilyen nevű Wi-Fi-profil egy másik hálózathoz."
            created, error = self.add(ssid, password, hidden=hidden)
            if not created:
                if hidden and "ismeretlen" in error.lower():
                    return False, "Rejtett hálózathoz frissíteni kell a cnc-wifi segédprogramot."
                return False, error.replace(password, "••••") if password else error
            profile = ssid
        ok, error = self.connect(profile)
        if not ok:
            if previous:
                self.connect(previous)
            if not existing:
                self.forget(profile)
        return ok, error.replace(password, "••••") if password else error


class WifiWorker:
    """Egy muvelet hatterszalon; a menu `poll()`-lal keri el az eredmenyt."""

    def __init__(self, manager=None):
        self.manager = manager or WifiManager()
        self._szal = None
        self._eredmeny = None
        self._lakat = threading.Lock()
        self.fut_e = False
        self.muvelet = ""
        self.indult = 0.0

    def start(self, muvelet, fuggveny):
        """Igaz, ha elindult; hamis, ha mar fut valami."""
        if self.fut_e:
            return False
        self.muvelet = muvelet
        self.indult = time.time()
        self.fut_e = True
        with self._lakat:
            self._eredmeny = None

        def fut():
            try:
                ertek = fuggveny()
                hiba = ""
            except Exception as exc:  # a szal soha ne haljon el csendben
                ertek = None
                hiba = "varatlan hiba: %s" % exc
            with self._lakat:
                self._eredmeny = (ertek, hiba)

        self._szal = threading.Thread(target=fut, daemon=True)
        self._szal.start()
        return True

    def poll(self):
        """(ertek, hiba) ha kesz, kulonben None."""
        with self._lakat:
            kesz = self._eredmeny
        if kesz is None:
            return None
        self.fut_e = False
        self._szal = None
        with self._lakat:
            self._eredmeny = None
        return kesz
