"""Teljes jatekmenet-naplozas: minden, ami a GUI es a firmware kozott tortenik.

A szenzornaplo (``serial_reader.start_sensor_logging``) csak a 10 Hz-es analog
telemetriat rogziti. Ez a modul ennel tobbet akar: a naplobol a jatekmenetnek
rekonstrualhatonak kell lennie, tehat MINDEN bejovo es kimeno soros sor, minden
billentyu-esemeny es minden allapotvaltas bekerul, idobelyeggel.

Miert egyetlen, szeles CSV, es nem tobb kulon fajl:
    A rekonstrukciohoz a sorrend a legfontosabb informacio. Kulon fajlokban a
    kulonbozo forrasok osszefesulese utolagos, hibalehetoseggel terhelt munka
    lenne; egy kozos, novekvo ``seq`` oszloppal viszont a sorrend maga az adat.

Miert van ``raw`` oszlop a feldolgozott mezok MELLETT:
    A feldolgozas mindig egy ertelmezes. Ha kesobb kiderul, hogy valamit rosszul
    bontottunk szet, a nyers sor meg mindig ott van valtozatlanul - a naplo nem
    veszit informaciot attol, hogy kenyelmes is akar lenni.
"""

import csv
import io
import os
import threading
import time
import zipfile
from datetime import datetime

# A firmware a LABSZAMOT kuldi azonositokent (k_switch_log.ino), mert az a
# hardver igazsaga. A nevek itt elnek, mert egy string-tablazat a Mega
# flash-eben dragabb, mint Pythonban - cserebe ezt a tablat szinkronban kell
# tartani a firmware SWITCH_LOG_PINS tombjevel. A SWITCH_LOG,STARTED sor
# felsorolja a labakat, igy az elteres kideriil: lasd check_switch_table().
SWITCH_NAMES = {
    4: "rightSlingshotSwitch",
    7: "chongSwitch",
    8: "d8",
    9: "d9",
    10: "d10",          # FIGYELEM: az a10 ugyanez a lab, ket kulonbozo pinMode-dal
    11: "d11",
    12: "cheechSwitch",
    13: "shooterLaneSwitch",
    14: "cncLetterC1st",
    15: "cncLetterN",
    16: "fishTankSwitch1",
    17: "fishTankSwitch2",
    22: "daveLaneSwitchV",
    23: "daveLaneSwitchE",
    25: "cncLetterC3rd",
    26: "rightflipperButton",
    27: "leftFlipperButton",
    30: "loopSwitchTop",
    31: "leftSlingshotSwitch",
    34: "pop1Switch",
    35: "pop2Switch",
    38: "spinnerSwitch",
    39: "pop3Switch",
    40: "gateSwitch3",
    43: "loopSwitchSide",
    44: "gateSwitch2",
    45: "gateSwitch1",
    47: "startButton",
    49: "daveLaneSwitchD",
    50: "daveLaneSwitchA",
    51: "ballShooterButton",
    52: "bridgeHighSwitch",
    53: "bridgeLowSwitch",
    66: "tiltSwitch",     # PIN_A12 a Mega-n
}

COLUMNS = [
    "seq",
    "t_iso",
    "t_rel_ms",
    "t_fw_ms",
    "dir",
    "kind",
    "sw_pin",
    "sw_name",
    "sw_state",
    "detail",
    "raw",
]

# Iranyok
DIR_IN = "IN"      # firmware -> GUI
DIR_OUT = "OUT"    # GUI -> firmware
DIR_GUI = "GUI"    # a GUI sajat allapotvaltasai
DIR_KEY = "KEY"    # billentyuzet / gomb a GUI oldalan
DIR_ERR = "ERR"    # soros hiba, kapcsolatvesztes


class SessionLogger:
    """Egy naplozasi munkamenet. Szalbiztos: a soros olvasoszal es a fociklus
    is ir bele."""

    def __init__(self, log_dir, switch_names=None):
        self.log_dir = log_dir
        self.switch_names = dict(SWITCH_NAMES if switch_names is None else switch_names)
        self._lock = threading.Lock()
        self._file = None
        self._writer = None
        self._seq = 0
        self._t0 = None
        self._started_at = None
        self.path = None
        self.last_error = ""
        # A firmware SWITCH_LOG,STARTED sorabol kiolvasott labak. Ha ez elter a
        # sajat tablanktol, a receptkonyv figyelmeztet ra.
        self.firmware_pins = []

    # --- eletciklus ---------------------------------------------------

    @property
    def active(self):
        return self._file is not None

    def start(self):
        """Megnyitja a CSV-t. Hiba eseten None-t ad es a last_error beszel."""
        with self._lock:
            if self._file is not None:
                return self.path
            try:
                os.makedirs(self.log_dir, exist_ok=True)
                self._started_at = datetime.now()
                stamp = self._started_at.strftime("%Y%m%d_%H%M%S")
                path = os.path.join(self.log_dir, f"session_{stamp}.csv")
                handle = open(path, "w", newline="", encoding="utf-8")
            except OSError as exc:
                self.last_error = str(exc)
                return None
            self._file = handle
            self._writer = csv.writer(handle)
            self._writer.writerow(COLUMNS)
            self._seq = 0
            self._t0 = time.monotonic()
            self.path = path
            self.last_error = ""
            self.firmware_pins = []
        self.log_gui("SESSION_START", f"naplo={os.path.basename(path)}")
        return path

    def stop(self):
        """Lezarja a CSV-t es becsomagolja a receptkonyvvel egyutt egy zipbe.

        A zip utjat adja vissza, vagy None-t, ha nem volt mit lezarni. Ha a
        csomagolas nem sikerul, a CSV akkor is a helyen marad: inkabb legyen
        csomagolatlan naplonk, mint semmilyen.
        """
        if self._file is None:
            return None
        self.log_gui("SESSION_STOP", "")
        with self._lock:
            csv_path = self.path
            try:
                self._file.flush()
                os.fsync(self._file.fileno())
            except OSError:
                pass  # a close() ugyis probalkozik; a flush hianya nem ok a dobasra
            try:
                self._file.close()
            except OSError as exc:
                self.last_error = str(exc)
            self._file = None
            self._writer = None
        try:
            return self._package(csv_path)
        except Exception as exc:          # a csomagolas sosem vihet el naplot
            self.last_error = f"csomagolas: {exc}"
            return csv_path

    # --- irasi pontok -------------------------------------------------

    def _write(self, direction, kind, detail="", raw="", fw_ms="",
               sw_pin="", sw_name="", sw_state=""):
        with self._lock:
            if self._writer is None:
                return
            self._seq += 1
            row = [
                self._seq,
                datetime.now().isoformat(timespec="milliseconds"),
                int((time.monotonic() - self._t0) * 1000),
                fw_ms,
                direction,
                kind,
                sw_pin,
                sw_name,
                sw_state,
                detail,
                raw,
            ]
            try:
                self._writer.writerow(row)
            except (OSError, ValueError) as exc:
                # Tele SD vagy lecsatolt fajl: ne dontsuk el a jatekot egy
                # naplosor miatt. A hiba latszik a menuben.
                self.last_error = str(exc)

    def log_serial_in(self, line):
        kind, fw_ms, sw_pin, sw_name, sw_state, detail = self._classify(line)
        self._write(DIR_IN, kind, detail, line, fw_ms, sw_pin, sw_name, sw_state)

    def log_serial_out(self, line):
        parts = line.split(",")
        self._write(DIR_OUT, parts[0].strip().upper() if parts else "",
                    ",".join(parts[1:]), line)

    def log_serial_error(self, message):
        self._write(DIR_ERR, "SERIAL_ERROR", message, message)

    def log_key(self, key_name, pressed=True):
        self._write(DIR_KEY, "KEYDOWN" if pressed else "KEYUP", key_name, key_name)

    def log_gui(self, kind, detail=""):
        self._write(DIR_GUI, kind, detail, "")

    # --- feldolgozas --------------------------------------------------

    def _classify(self, line):
        """Nyers sorbol (kind, fw_ms, sw_pin, sw_name, sw_state, detail)."""
        text = line.strip()
        if not text:
            return ("", "", "", "", "", "")
        parts = text.split(",")
        kind = parts[0].upper()

        # SW,<lab>,<allapot>,<firmware ms>
        if kind == "SW" and len(parts) >= 4:
            try:
                pin = int(parts[1])
                state = int(parts[2])
                fw_ms = int(parts[3])
            except ValueError:
                return (kind, "", "", "", "", ",".join(parts[1:]))
            return (kind, fw_ms, pin,
                    self.switch_names.get(pin, f"ismeretlen_lab_{pin}"),
                    state, "")

        # SWITCH_LOG,STARTED,<lab>:<allapot>,...
        if kind == "SWITCH_LOG" and len(parts) >= 2 and parts[1].upper() == "STARTED":
            pins = []
            for item in parts[2:]:
                pin_text = item.split(":")[0]
                try:
                    pins.append(int(pin_text))
                except ValueError:
                    continue
            self.firmware_pins = pins
            return (kind, "", "", "", "", ",".join(parts[1:]))

        return (kind, "", "", "", "", ",".join(parts[1:]))

    def switch_table_mismatch(self):
        """A firmware altal bejelentett labak es a sajat tablank elterese.

        ``(csak_firmware, csak_gui)`` parost ad. Ures-ures = szinkronban.
        """
        if not self.firmware_pins:
            return ((), ())
        fw = set(self.firmware_pins)
        gui = set(self.switch_names)
        return (tuple(sorted(fw - gui)), tuple(sorted(gui - fw)))

    # --- receptkonyv es csomagolas ------------------------------------

    def _codebook(self, csv_name):
        """A naplo mellé csomagolt olvasasi utmutato.

        Azert kerul MINDEN zipbe sajat peldanykent, es nem a repoba egyszer:
        a naplo honapokkal kesobb, mas gepen is ertelmezheto kell hogy legyen,
        amikor mar senki nem tudja, melyik firmware-verzio irta. Egy kulon
        tarolt leiras elcsuszik a naplotol; egy becsomagolt nem tud.
        """
        out = io.StringIO()
        w = out.write
        only_fw, only_gui = self.switch_table_mismatch()

        w("CnC Pinball - jatekmenet-naplo olvasasi utmutato\n")
        w("=" * 64 + "\n\n")
        w(f"Naplofajl      : {csv_name}\n")
        w(f"Naplozas kezdete: {self._started_at.isoformat(timespec='seconds') if self._started_at else '?'}\n")
        w(f"Sorok szama    : {self._seq}\n")
        w(f"Keszult        : {datetime.now().isoformat(timespec='seconds')}\n\n")

        w("MI VAN A NAPLOBAN\n")
        w("-" * 64 + "\n")
        w("Minden sor egyetlen esemeny. A sorrend maga is adat: a seq oszlop\n")
        w("hezagmentesen no, igy egy kimaradt szam elveszett sort jelent.\n")
        w("Egy sorban egyszerre szerepel a feldolgozott (kind, sw_*) es a nyers\n")
        w("(raw) alak - ha a feldolgozas valamit felreertett, a nyers sorbol az\n")
        w("eredeti informacio akkor is visszanyerheto.\n\n")

        w("OSZLOPOK\n")
        w("-" * 64 + "\n")
        for name, desc in [
            ("seq", "Sorszam 1-tol, hezagmentes. Hianyzo szam = elveszett sor."),
            ("t_iso", "A GUI gepenek fali oraja, ISO 8601, ezredmasodperc pontossaggal.\n"
                      "            Figyelem: a Pi-nek nincs valosideju oraja (RTC), tehat ha\n"
                      "            bootkor nem volt halozat, ez az ertek elcsuszhat. Idokulonbseg\n"
                      "            szamitasara mindig a t_rel_ms a megbizhato."),
            ("t_rel_ms", "Ezredmasodperc a naplozas kezdete ota, monoton orarol.\n"
                         "            Ez nem ugrik meg oraallitastol - idokozoket ebbol szamolj."),
            ("t_fw_ms", "A firmware sajat millis() erteke, ha a sor tartalmazta (SW soroknal).\n"
                        "            A firmware ujraindulasakor nullarol indul."),
            ("dir", "Az esemeny iranya - lasd lentebb."),
            ("kind", "Az esemeny tipusa: a soros parancs elso mezoje (pl. SCORE, JACKPOT,\n"
                     "            SW), vagy GUI oldali esemenynev (KEYDOWN, SESSION_START)."),
            ("sw_pin", "Csak SW soroknal: az Arduino Mega labszama. Ez a hardver igazsaga."),
            ("sw_name", "Csak SW soroknal: a labhoz tartozo nev a lenti tablabol."),
            ("sw_state", "Csak SW soroknal: 1 = HIGH, 0 = LOW. A kapcsolok INPUT_PULLUP-osak,\n"
                         "            tehat nyugalomban HIGH, ZARASKOR LOW. A tilt es a ket\n"
                         "            flippergomb is igy viselkedik."),
            ("detail", "A parancs tobbi mezoje vesszovel osszefuzve, feldolgozas nelkul."),
            ("raw", "A teljes eredeti sor, valtoztatas nelkul."),
        ]:
            w(f"  {name:<10} {desc}\n")
        w("\n")

        w("A 'dir' OSZLOP ERTEKEI\n")
        w("-" * 64 + "\n")
        for code, desc in [
            (DIR_IN, "A firmware kuldte a GUI-nak."),
            (DIR_OUT, "A GUI kuldte a firmware-nek."),
            (DIR_GUI, "A GUI sajat belso esemenye, nem ment at a soros porton."),
            (DIR_KEY, "Billentyuzet vagy szervizgomb a GUI oldalan."),
            (DIR_ERR, "Soros hiba vagy kapcsolatvesztes."),
        ]:
            w(f"  {code:<5} {desc}\n")
        w("\n")

        w("KAPCSOLOTABLA (lab -> nev)\n")
        w("-" * 64 + "\n")
        w("A firmware csak a labszamot kuldi; a nevek a GUI oldalan elnek\n")
        w("(src/session_logger.py, SWITCH_NAMES). A naplo keszultekor ervenyes\n")
        w("allapot:\n\n")
        for pin in sorted(self.switch_names):
            w(f"  {pin:>3}  {self.switch_names[pin]}\n")
        w("\n")

        if self.firmware_pins:
            w(f"A firmware {len(self.firmware_pins)} labat jelentett be a naplozas indulasakor.\n")
            if only_fw or only_gui:
                w("\n  !! ELTERES A FIRMWARE ES A GUI TABLAJA KOZOTT !!\n")
                if only_fw:
                    w(f"  Csak a firmware ismeri : {', '.join(str(p) for p in only_fw)}\n")
                    w("  Ezek a naplo sw_name oszlopaban 'ismeretlen_lab_N' nevvel jelennek meg.\n")
                if only_gui:
                    w(f"  Csak a GUI ismeri      : {', '.join(str(p) for p in only_gui)}\n")
                    w("  Ezekrol nem fog esemeny erkezni - a tabla elavult.\n")
                w("  A SWITCH_LOG,STARTED sor a naploban felsorolja a firmware labait.\n")
            else:
                w("  A ket tabla szinkronban van.\n")
        else:
            w("A naploban nincs SWITCH_LOG,STARTED sor: a kapcsolonaplozas nem indult el\n")
            w("(regi firmware, vagy nem volt csatlakoztatva az Arduino).\n")
        w("\n")

        w("TUDNIVALOK\n")
        w("-" * 64 + "\n")
        w("- A 10-es lab ketszer van beallitva a firmware-ben (d10 es a10 ugyanaz\n")
        w("  a lab, ket kulonbozo pinMode-dal). Az utolso pinMode nyer. Ez igy volt\n")
        w("  mar a naplozas bevezetese elott is.\n")
        w("- A kapcsolonaplo el-vezerelt: csak valtozaskor ir. Ha egy kapcsolo nem\n")
        w("  szerepel a naploban, az azt jelenti, hogy vegig valtozatlan volt - a\n")
        w("  kiindulo allapotat a SWITCH_LOG,STARTED sor tartalmazza.\n")
        w("- A firmware 5 ms-onkent mintavetelez. Egy ennel rovidebb erintkezes\n")
        w("  elvileg kimaradhat, de a tipikus golyo-erintkezes ennel hosszabb.\n")
        w("- Az analog golyoszenzorok (A0-A5) 10 Hz-cel, SENSOR_DATA sorokent\n")
        w("  erkeznek. A teljes naplozas ezt is bekapcsolja, tehat ITT vannak -\n")
        w("  kiveve, ha a kulon 'Szenzor naplozas' menupont mar futott, mert azt\n")
        w("  nem bantjuk, es olyankor a sensor_log_*.csv-be is bekerulnek.\n")
        w("- A SENSOR_DATA sorok adjak a naplo tomeget. Ha csak a jatekmenet\n")
        w("  erdekel, szurd ki oket: kind != SENSOR_DATA.\n")
        return out.getvalue()

    def _package(self, csv_path):
        """CSV + receptkonyv egyetlen zipbe.

        A zip a CSV melle kerul, azonos nevvel. A CSV-t csak akkor toroljuk, ha
        a zip mar a lemezen van ES visszaolvashato - kulonben egy felbeszakadt
        csomagolas pont a naplot vinne el.
        """
        base = os.path.splitext(os.path.basename(csv_path))[0]
        zip_path = os.path.join(os.path.dirname(csv_path), base + ".zip")
        codebook = self._codebook(os.path.basename(csv_path))

        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.write(csv_path, os.path.basename(csv_path))
            zf.writestr("OLVASS_EL.txt", codebook)

        # Ellenorzott torles: ha a zip barmiert serult, marad a CSV.
        with zipfile.ZipFile(zip_path) as zf:
            if zf.testzip() is not None:
                raise OSError("a zip ellenorzese megbukott")
            names = set(zf.namelist())
        if {os.path.basename(csv_path), "OLVASS_EL.txt"} <= names:
            try:
                os.remove(csv_path)
            except OSError:
                pass  # nem baj, ha marad - a zip mar kesz
        return zip_path
