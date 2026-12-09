"""Firmware update - onallo program, NEM resze a fo pygame event loopnak.

A szerviz menubol inditva: main.py elengedi a DRM kijelzot es a soros
portot, majd subprocess-kent elinditja ezt a scriptet es MEGVARJA (blokkolva),
amig ez a program vissza nem ter - utana main.py ujra magahoz veszi a
kijelzot/portot es folytatja a GUI-t onnan, ahol abbahagyta.

Sajat, egyszeru pygame ablakot nyit (ugyanazzal a kmsdrm-auto-detektalassal,
mint a score_gui.py), es elo logkent mutatja: Arduino port keresese,
git pull a firmware repoban, arduino-cli compile, arduino-cli upload.
A tenyleges munka kulon szalon fut, hogy a kepernyo a hosszabb lepesek
(forditas, feltoltes) alatt is frissuljon, ne fagyjon le.
"""

import argparse
import hashlib
import math
import os
from pathlib import Path
import subprocess
import sys
import threading
from tempfile import TemporaryDirectory

import pygame

import arduino_port
from gl_present import open_display

_has_x11_or_wayland = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
if sys.platform.startswith("linux") and not _has_x11_or_wayland:
    os.environ.setdefault("SDL_VIDEODRIVER", "kmsdrm")

FIRMWARE_DIR = os.environ.get("CNC_FIRMWARE_DIR", os.path.expanduser("~/CnC_firmware4"))
ARDUINO_CLI = arduino_port.ARDUINO_CLI_PATH
INSTALLED_PATH = Path(__file__).with_name("firmware_installed.json")
SKETCH_DIRS = {"mega": ".", "uno": "servo_uno"}
UNO_SERVO_LIBRARY = "Servo@1.2.2"

SCREEN_W, SCREEN_H = 640, 480
BG_COLOR = (20, 23, 26)
TEXT_COLOR = (220, 220, 225)
DIM_COLOR = (140, 140, 155)
OK_COLOR = (120, 220, 120)
ERR_COLOR = (255, 110, 110)
WARN_COLOR = (255, 210, 60)
UPDATE_STAGES = ("Letöltés", "Fordítás", "Feltöltés")
EXIT_PARTIAL = 3

def firmware_signature(sketch, fqbn):
    """Hash the files Arduino builds for this sketch, including its src/ tree."""
    digest = hashlib.sha256(fqbn.encode())
    if fqbn == arduino_port.BOARD_FQBN["uno"]:
        digest.update(UNO_SERVO_LIBRARY.encode())
    extensions = {".ino", ".pde", ".c", ".cpp", ".s", ".h", ".hpp", ".hh", ".tpp", ".ipp"}
    sources = list(sketch.iterdir()) + list((sketch / "src").rglob("*"))
    for path in sorted(sources):
        if path.is_file() and (path.suffix.lower() in extensions
                               or path.name in ("sketch.yaml", "sketch.json")):
            digest.update(path.relative_to(sketch).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


class Worker:
    def __init__(self, target="all"):
        self._lines = []
        self._lock = threading.Lock()
        self.done = False
        self.success = None
        self.stage = -1
        self.target = target
        self.pending = False

    def log(self, text, color=TEXT_COLOR):
        with self._lock:
            self._lines.append((text, color))
        print(text)

    def get_lines(self):
        with self._lock:
            return list(self._lines)

    def run_cmd(self, args, cwd=None):
        self.log("$ " + " ".join(args), DIM_COLOR)
        try:
            proc = subprocess.Popen(
                args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1,
            )
        except FileNotFoundError as e:
            self.log(f"HIBA: {e}", ERR_COLOR)
            return 1
        for line in proc.stdout:
            self.log(line.rstrip())
        proc.wait()
        return proc.returncode

    def run(self):
        self.log("=== Firmware update inditasa ===", WARN_COLOR)
        self.log("")

        self.stage = 0
        self.log("")
        self.log("Git pull --ff-only...", WARN_COLOR)
        if self.run_cmd(["git", "pull", "--ff-only"], cwd=FIRMWARE_DIR) != 0:
            self.log("Git pull sikertelen. Feltoltes megszakitva.", ERR_COLOR)
            self._finish(False)
            return

        installed = arduino_port.read_settings(INSTALLED_PATH)
        boards = arduino_port.resolve_boards(arduino_port.list_boards())
        roles = SKETCH_DIRS if self.target == "all" else (self.target,)
        processed, success = False, True
        for role in roles:
            board = boards.get(role)
            label = arduino_port.BOARD_LABEL[role]
            if board is None:
                self.log(f"{label} · függőben, nincs azonosított port", WARN_COLOR)
                self.pending = True
                continue
            processed = True
            if not self.update_board(role, board, installed):
                success = False
        self._finish(processed and success)

    def update_board(self, role, board, installed):
        label = arduino_port.BOARD_LABEL[role]
        fqbn = arduino_port.BOARD_FQBN[role]
        sketch = Path(FIRMWARE_DIR).resolve() / SKETCH_DIRS[role]
        stamp = {"identity": board.identity, "signature": firmware_signature(sketch, fqbn)}
        if installed.get(role) == stamp:
            self.log(f"{label} · már naprakész", OK_COLOR)
            return True

        with TemporaryDirectory(prefix=f"cnc-{role}-") as build:
            self.stage = 1
            if role == "uno" and self.run_cmd(
                    [ARDUINO_CLI, "lib", "install", UNO_SERVO_LIBRARY]) != 0:
                self.log("Uno · a Servo könyvtár telepítése sikertelen", ERR_COLOR)
                return False
            self.log(f"{label} · fordítás", WARN_COLOR)
            if self.run_cmd([ARDUINO_CLI, "compile", "--fqbn", fqbn,
                             "--build-path", build, str(sketch)]) != 0:
                self.log(f"{label} · fordítás sikertelen", ERR_COLOR)
                return False
            current = arduino_port.resolve_boards(arduino_port.list_boards()).get(role)
            if current is None or current.identity != board.identity:
                self.log(f"{label} · a kijelölt panel eltűnt, a frissítés függőben maradt", ERR_COLOR)
                return False
            self.stage = 2
            self.log(f"{label} · feltöltés ({current.address})", WARN_COLOR)
            if self.run_cmd([ARDUINO_CLI, "upload", "-p", current.address, "--fqbn", fqbn,
                             "--input-dir", build, "--verify", str(sketch)]) != 0:
                self.log(f"{label} · feltöltés sikertelen", ERR_COLOR)
                return False
        installed[role] = stamp
        arduino_port.write_settings(INSTALLED_PATH, installed)
        if role not in arduino_port.saved_bindings():
            arduino_port.bind_board(role, current)
        self.log(f"{label} · feltöltve", OK_COLOR)
        return True

    def run_safely(self):
        """A szal sosem halhat meg csendben: a visszaszamlalas csak a
        befejezes utan indul, szoval egy elnyelt kivetel orokre ott hagyna
        a kepernyot - a kabinetben pedig nincs mivel kilepni belole.
        """
        try:
            self.run()
        except Exception as err:
            self.log("VARATLAN HIBA: %r" % (err,), ERR_COLOR)
            if not self.done:
                self._finish(False)

    def _finish(self, success):
        self.success = success
        self.log("")
        self.log("Kesz - visszateres a menube...", (255, 255, 255))
        self.done = True


# Amig ennyi masodperc el nem telt a befejezes ota, a leutesek nem leptetnek
# ki. A kabinetben a jatekos a lassu lepesek alatt nyomkod: enelkul az utolso
# leutes azonnal visszadobta a menube, ott pedig ugyanaz az Enter mar a
# kovetkezo flasht inditotta el. (2026-12-04, elesben majdnem egy bricked
# Arduino lett belole.)
EXIT_GUARD_SEC = 1.5
EXIT_KEYS = (pygame.K_RETURN, pygame.K_KP_ENTER, pygame.K_ESCAPE, pygame.K_SPACE)

# A befejezes utan a program MAGATOL visszater a menube. Billentyure varni itt
# zsakutca: a kabinetben nincs billentyuzet, a cabinet gombjai pedig ide nem
# jutnak el - a soros portot a flash idejere epp az arduino-cli kapta meg,
# es ez a program nem is olvassa. (2026-12-05)
EXIT_COUNTDOWN_SEC = 3.0


def kilepteto_leutes(event, varakozas_ok):
    """Csak a vedoido utan, es csak szandekos gombra lepunk ki."""
    if getattr(event, "type", None) != pygame.KEYDOWN:
        return False
    if not varakozas_ok:
        return False
    return getattr(event, "key", None) in EXIT_KEYS


def hatralevo_mp(kesz_ota, most):
    """Hany masodperc van meg a magatol valo kilepesig (3, 2, 1)."""
    if kesz_ota is None:
        return None
    hatra = EXIT_COUNTDOWN_SEC - (most - kesz_ota) / 1000.0
    if hatra <= 0:
        return 0
    return int(math.ceil(hatra))


def ideje_kilepni(kesz_ota, most):
    """Letelt-e a visszaszamlalas."""
    return kesz_ota is not None and most - kesz_ota >= EXIT_COUNTDOWN_SEC * 1000


def visszaszamlalas_felirat(success, hatra, pending=False):
    """Egy pillantassal lathato az eredmeny ES hogy mikor tunik el a kepernyo.
    A log reszletei a journalba is kimennek; itt csak a vegeredmeny szamit."""
    if hatra is None:
        return None, None
    if success and pending:
        return "RÉSZLEGES - vissza: %d" % hatra, WARN_COLOR
    if success:
        return "KESZ - vissza: %d" % hatra, OK_COLOR
    return "HIBA - vissza: %d" % hatra, ERR_COLOR


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", choices=("all", *SKETCH_DIRS), default="all")
    args = parser.parse_args()
    pygame.init()
    # A kabinet Pi 4-en a sima set_mode() texturazott utja nem jut ki a
    # kepernyore (lasd gl_present.py), ezert ez a kulon processz is a kozos
    # kikuldot hasznalja - kulonben a flash vakon fut le.
    screen, present = open_display((SCREEN_W, SCREEN_H), caption="Firmware Update")
    font = pygame.font.Font(None, 20)
    title_font = pygame.font.Font(None, 30)
    clock = pygame.time.Clock()

    worker = Worker(args.target)
    threading.Thread(target=worker.run_safely, daemon=True).start()

    running = True
    kesz_ota = None
    while running:
        most = pygame.time.get_ticks()
        if worker.done and kesz_ota is None:
            kesz_ota = most
            pygame.event.clear(pygame.KEYDOWN)
        varakozas_ok = (
            kesz_ota is not None and most - kesz_ota >= EXIT_GUARD_SEC * 1000
        )
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                running = False
            elif kilepteto_leutes(event, varakozas_ok):
                running = False
        if ideje_kilepni(kesz_ota, most):
            running = False

        screen.fill(BG_COLOR)
        title = title_font.render("ARDUINO-FRISSÍTÉS", True, (255, 255, 255))
        screen.blit(title, (20, 16))
        felirat, szin = visszaszamlalas_felirat(
            worker.success, hatralevo_mp(kesz_ota, most), worker.pending)
        if felirat:
            szamlalo = title_font.render(felirat, True, szin)
            screen.blit(szamlalo, szamlalo.get_rect(right=SCREEN_W - 20, top=16))
        pygame.draw.line(screen, (80, 80, 90), (20, 50), (SCREEN_W - 20, 50), 2)

        stage, done, success = worker.stage, worker.done, worker.success
        for index, name in enumerate(UPDATE_STAGES):
            x = 20 + 202 * index
            if index < stage or (index == stage and done and success):
                label, color = "kész", OK_COLOR
            elif index == stage:
                label, color = ("hiba", ERR_COLOR) if done else ("folyamatban", WARN_COLOR)
            else:
                label, color = ("kihagyva" if done else "vár"), DIM_COLOR
            pygame.draw.rect(screen, (29, 33, 37), (x, 62, 196, 38), border_radius=6)
            screen.blit(font.render(f"{name} · {label}", True, color), (x + 10, 73))

        lines = worker.get_lines()
        line_h = 18
        max_visible = (SCREEN_H - 122) // line_h
        for i, (text, color) in enumerate(lines[-max_visible:]):
            surf = font.render(text[:76], True, color)
            screen.blit(surf, (20, 112 + i * line_h))

        present()
        clock.tick(20)

    pygame.quit()
    sys.exit((EXIT_PARTIAL if worker.pending else 0) if worker.success else 1)


if __name__ == "__main__":
    main()
