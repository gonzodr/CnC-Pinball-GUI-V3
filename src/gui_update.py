"""Non-blocking, fast-forward-only GUI repository update.

A kabineten nincs billentyuzet es nincs shell, ezert ez a kepernyo az
egyetlen ut a GUI frissitesehez. Ha a munkafa piszkos volt, a frissito
eddig felsorolta a blokkolo fajlokat es ott vege is volt: a pirosnal nem
maradt mas lehetoseg. A gep elott allva ez zsakutca - pont azt a
karbantartast teszi lehetetlenne, amiert a szerviz menu letezik.

Mostantol van kiut: `force=True` eseten a blokkolo fajlokat ELOBB elmenti
a home-ban levo backups mappaba, es csak utana dobja el oket. Sorrend
szamit: ha a mentes nem sikerul, nem nyulunk semmihez.
"""

from pathlib import Path
import os
import shutil
import subprocess
import threading
import time


# Runtime data may differ on a cabinet; code/asset edits must be saved first.
RUNTIME_FILES = {
    "src/hiscores.json", "src/thanks_names.json", "src/munchies_hiscores.json",
    "src/puff_hiscores.json",
    "src/particle_settings.json", "src/minigame_settings.json",
    "src/serial_port.json",
}

# Jelolesek a blokkolo-listan: modositott kovetett fajl, illetve koveteten
# kivuli fajl, amit a frissites is hozna.
BLOCK_MODIFIED = "M"
BLOCK_UNTRACKED = "?"


class GuiUpdateWorker:
    # A halozat lassu lehet (hotspoton relay-n keresztul ~1 MB/s), a tobbi
    # git muvelet viszont helyi.
    FETCH_TIMEOUT_SEC = 180
    GIT_TIMEOUT_SEC = 60

    def __init__(self, repo_dir=None, force=False, backup_root=None):
        self.repo_dir = Path(repo_dir) if repo_dir else Path(__file__).resolve().parents[1]
        self.force = force
        self.backup_root = (Path(backup_root) if backup_root
                            else Path.home() / "backups")
        self.done = False
        self.success = False
        # Ha ezek allnak, a kepernyo felajanlhatja az eldobas+frissitest.
        self.blocked = False
        self.blockers = []
        self._lines = []
        self._lock = threading.Lock()

    def log(self, line):
        print(f"[gui-update] {line}")
        with self._lock:
            self._lines.append(line)

    def get_lines(self):
        with self._lock:
            return list(self._lines)

    def start(self):
        # A normal quit must not abandon an in-flight Git write.
        threading.Thread(target=self.run, daemon=False).start()

    def _git(self, *args, **kwargs):
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
        return subprocess.run(
            ["git", *args], cwd=self.repo_dir, env=env,
            capture_output=True, text=True,
            timeout=kwargs.get("timeout", self.GIT_TIMEOUT_SEC),
        )

    # --- mi blokkolja a frissitest ------------------------------------

    def _incoming(self):
        """A frissitessel erkezo fajlok halmaza; ha nem deritheto ki, ures.

        Ures halmaz eseten egyetlen koveteten kivuli fajl sem szamit
        blokkolonak - inkabb probaljuk meg a pullt, es hadd mondja meg o,
        mint hogy letezo fajlok miatt feleslegesen alljunk le.
        """
        ag = self._git("rev-parse", "--abbrev-ref", "@{upstream}")
        if ag.returncode:
            return set()
        kulonbseg = self._git("diff", "HEAD", ag.stdout.strip(), "--name-only")
        if kulonbseg.returncode:
            return set()
        return set(kulonbseg.stdout.splitlines())

    def _blockers(self):
        """[(jel, utvonal)] - ami miatt a pull elakadna. None = nincs repo."""
        allapot = self._git("status", "--porcelain")
        if allapot.returncode:
            return None
        modositott = []
        koveteten_kivul = []
        for sor in allapot.stdout.splitlines():
            if len(sor) < 4:
                continue
            jel, utvonal = sor[:2], sor[3:].strip().strip('"')
            if utvonal in RUNTIME_FILES:
                continue
            if jel == "??":
                koveteten_kivul.append(utvonal)
            else:
                modositott.append(utvonal)
        blokkolok = [(BLOCK_MODIFIED, ut) for ut in sorted(modositott)]
        # Egy koveteten kivuli fajl csak akkor baj, ha a frissites IS hozza.
        # A sajat jegyzetek es a logs/ maradhatnak ott, ahol vannak.
        erkezo = self._incoming()
        blokkolok += [(BLOCK_UNTRACKED, ut) for ut in sorted(koveteten_kivul)
                      if ut in erkezo]
        return blokkolok

    # --- a kiut: mentes, majd eldobas ---------------------------------

    def _save_blockers(self, blokkolok):
        """Elmenti a blokkolo fajlokat; a mentes mappajat adja vissza.

        Kivetelt szandekosan NEM nyel el: ha a mentes nem sikerul, a hivo
        ne dobjon el semmit.
        """
        mappa = self.backup_root / time.strftime("gui-update-%Y%m%d-%H%M%S")
        for _jel, utvonal in blokkolok:
            forras = self.repo_dir / utvonal
            if not forras.is_file():
                continue
            cel = mappa / utvonal
            cel.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(forras, cel)
        return mappa

    def _discard_blockers(self, blokkolok):
        modositott = [ut for jel, ut in blokkolok if jel == BLOCK_MODIFIED]
        if modositott:
            eredmeny = self._git("checkout", "--", *modositott)
            if eredmeny.returncode:
                self.log(eredmeny.stderr.strip()
                         or "A helyi modositasokat nem sikerult eldobni.")
                return False
        for jel, utvonal in blokkolok:
            if jel != BLOCK_UNTRACKED:
                continue
            try:
                (self.repo_dir / utvonal).unlink()
            except OSError as exc:
                self.log(f"Nem torolheto: {utvonal} ({exc})")
                return False
        return True

    def _clear_the_way(self, blokkolok):
        """True, ha a munkafa tiszta lett. Elobb ment, csak utana dob el."""
        self.log("Mentes a frissites elott...")
        try:
            mappa = self._save_blockers(blokkolok)
        except OSError as exc:
            self.log(f"A mentes nem sikerult, nem nyulok semmihez: {exc}")
            return False
        self.log(f"Mentve: {mappa}")
        if not self._discard_blockers(blokkolok):
            self.log(f"A fajlok megvannak itt: {mappa}")
            return False
        self.log("Helyi modositasok eldobva.")
        return True

    # --- a futas ------------------------------------------------------

    def run(self):
        try:
            self.log("Valtozasok lekerese...")
            lehozas = self._git("fetch", "--quiet",
                                timeout=self.FETCH_TIMEOUT_SEC)
            if lehozas.returncode:
                self.log(lehozas.stderr.strip().splitlines()[-1]
                         if lehozas.stderr.strip()
                         else "A Git tavoli nem erheto el.")
                return
            self.log("Helyi modositasok ellenorzese...")
            blokkolok = self._blockers()
            if blokkolok is None:
                self.log("Nem erheto el a GUI Git repo.")
                return
            if blokkolok:
                self.blockers = blokkolok
                for jel, utvonal in blokkolok:
                    self.log(("modositott: " if jel == BLOCK_MODIFIED
                              else "utban van: ") + utvonal)
                if not self.force:
                    # A kiutat a kepernyo ajanlja fel, nem ez a sor: a
                    # gombokrol a legenda beszel.
                    self.blocked = True
                    self.log("Ezek miatt a frissites nem tud lefutni.")
                    return
                if not self._clear_the_way(blokkolok):
                    return
            self.log("GUI letoltes: git pull --ff-only...")
            result = self._git("pull", "--ff-only",
                               timeout=self.FETCH_TIMEOUT_SEC)
            for line in (result.stdout + result.stderr).splitlines():
                self.log(line)
            if result.returncode:
                self.log("Frissites sikertelen; a GUI nem indul ujra.")
                return
            self.success = True
            self.log("Kesz.")
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.log(f"Frissitesi hiba: {exc}")
        finally:
            self.done = True
