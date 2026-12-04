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

import os
import subprocess
import sys
import threading

import pygame

import arduino_port
from gl_present import open_display

_has_x11_or_wayland = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
if sys.platform.startswith("linux") and not _has_x11_or_wayland:
    os.environ.setdefault("SDL_VIDEODRIVER", "kmsdrm")

FIRMWARE_DIR = os.environ.get("CNC_FIRMWARE_DIR", os.path.expanduser("~/CnC_firmware4"))
ARDUINO_CLI = arduino_port.ARDUINO_CLI_PATH
FQBN = "arduino:avr:mega"

SCREEN_W, SCREEN_H = 640, 480
BG_COLOR = (12, 18, 34)
TEXT_COLOR = (220, 220, 225)
DIM_COLOR = (140, 140, 155)
OK_COLOR = (120, 220, 120)
ERR_COLOR = (255, 110, 110)
WARN_COLOR = (255, 210, 60)


class Worker:
    def __init__(self):
        self._lines = []
        self._lock = threading.Lock()
        self.done = False
        self.success = None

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

    def detect_port(self):
        self.log("Arduino port keresese...", WARN_COLOR)
        port, label = arduino_port.detect_port()
        if port:
            self.log(f"Talalva: {port} ({label})", OK_COLOR)
            # Elmentjuk, hogy a fo GUI SerialReader-e legkozelebb (barmilyen
            # ujracsatlakozasi probalkozasnal) ezt hasznalja majd a
            # konstruktorban kapott alapertelmezett helyett.
            arduino_port.save_port(port)
        else:
            self.log(f"Nem talalhato csatlakoztatott Arduino ({label}).", WARN_COLOR)
        return port

    def run(self):
        self.log("=== Firmware update inditasa ===", WARN_COLOR)
        self.log("")

        port = self.detect_port()

        self.log("")
        self.log("Git pull...", WARN_COLOR)
        if self.run_cmd(["git", "pull"], cwd=FIRMWARE_DIR) != 0:
            # NEM vegzetes: a pinceben (halozat nelkul) a mar lehuzott,
            # helyi verziot forditjuk es toltjuk fel!
            self.log("Git pull sikertelen (nincs halozat?) - a HELYI verzio megy!", WARN_COLOR)

        self.log("")
        self.log("Forditas...", WARN_COLOR)
        if self.run_cmd([ARDUINO_CLI, "compile", "--fqbn", FQBN, FIRMWARE_DIR]) != 0:
            self.log("Forditas sikertelen!", ERR_COLOR)
            self._finish(False)
            return
        self.log("Forditas OK.", OK_COLOR)

        if not port:
            self.log("")
            self.log("Feltoltes kihagyva (nincs csatlakoztatott Arduino).", WARN_COLOR)
            self._finish(True)
            return

        self.log("")
        self.log(f"Feltoltes ({port})...", WARN_COLOR)
        if self.run_cmd([ARDUINO_CLI, "upload", "-p", port, "--fqbn", FQBN, FIRMWARE_DIR]) != 0:
            self.log("Feltoltes sikertelen!", ERR_COLOR)
            self._finish(False)
            return
        self.log("Feltoltes OK.", OK_COLOR)
        self._finish(True)

    def _finish(self, success):
        self.success = success
        self.log("")
        self.log("Kesz! Enter vagy Esc a visszatereshez.", (255, 255, 255))
        self.done = True


# Amig ennyi masodperc el nem telt a befejezes ota, a leutesek nem leptetnek
# ki. A kabinetben a jatekos a lassu lepesek alatt nyomkod: enelkul az utolso
# leutes azonnal visszadobta a menube, ott pedig ugyanaz az Enter mar a
# kovetkezo flasht inditotta el. (2026-12-04, elesben majdnem egy bricked
# Arduino lett belole.)
EXIT_GUARD_SEC = 1.5
EXIT_KEYS = (pygame.K_RETURN, pygame.K_KP_ENTER, pygame.K_ESCAPE, pygame.K_SPACE)


def kilepteto_leutes(event, varakozas_ok):
    """Csak a vedoido utan, es csak szandekos gombra lepunk ki."""
    if getattr(event, "type", None) != pygame.KEYDOWN:
        return False
    if not varakozas_ok:
        return False
    return getattr(event, "key", None) in EXIT_KEYS


def main():
    pygame.init()
    # A kabinet Pi 4-en a sima set_mode() texturazott utja nem jut ki a
    # kepernyore (lasd gl_present.py), ezert ez a kulon processz is a kozos
    # kikuldot hasznalja - kulonben a flash vakon fut le.
    screen, present = open_display((SCREEN_W, SCREEN_H), caption="Firmware Update")
    font = pygame.font.Font(None, 20)
    title_font = pygame.font.Font(None, 30)
    clock = pygame.time.Clock()

    worker = Worker()
    threading.Thread(target=worker.run, daemon=True).start()

    running = True
    kesz_ota = None
    while running:
        if worker.done and kesz_ota is None:
            kesz_ota = pygame.time.get_ticks()
            pygame.event.clear(pygame.KEYDOWN)
        varakozas_ok = (
            kesz_ota is not None
            and pygame.time.get_ticks() - kesz_ota >= EXIT_GUARD_SEC * 1000
        )
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                running = False
            elif kilepteto_leutes(event, varakozas_ok):
                running = False

        screen.fill(BG_COLOR)
        title = title_font.render("FIRMWARE UPDATE", True, (255, 255, 255))
        screen.blit(title, (20, 16))
        pygame.draw.line(screen, (80, 80, 90), (20, 50), (SCREEN_W - 20, 50), 2)

        lines = worker.get_lines()
        line_h = 18
        max_visible = (SCREEN_H - 70) // line_h
        for i, (text, color) in enumerate(lines[-max_visible:]):
            surf = font.render(text[:76], True, color)
            screen.blit(surf, (20, 60 + i * line_h))

        present()
        clock.tick(20)

    pygame.quit()
    sys.exit(0 if worker.success else 1)


if __name__ == "__main__":
    main()
