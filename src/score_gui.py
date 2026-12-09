"""Pontszám-kijelző GUI, pygame-mel, framebuffer/DRM kimenetre.

PC-n (VS Code-ban) teszteléskor sima ablakban fut, mert ez a kód
csak Linuxon kényszeríti rá az SDL_VIDEODRIVER=kmsdrm drivert.
Windows-on és macOS-en a normál, natív SDL driver marad érvényben,
ami sima ablakot nyit.

A Raspberry Pi-n (Linux) explicit kmsdrm driverre állítva direktben
a framebufferre/DRM-re rajzol, X11/Wayland nélkül.

A SCORE kepernyo grafikai felepitese (assets/SCORE/, retegsorrend a
render()-ben): BACKGROUND.png -> hatterfust (Smoke2) -> MIDDLE_FRAME.png
-> jatekos-papirok (CigP1..4, 45 fokra forgatva, rajuk rendereltt nevvel
es pontszammal; inaktivnal baked CigSHADOW arnyek, aktivnal a harom
animalt glow-reteg az Active_Anim/ alol) -> TOP_FRAME.png -> kiirasok.
"""

import colorsys
import math
import random
import time
import pygame
import os
import sys

import audio_device
from particle_settings import ParticleSettingsManager
try:
    # Csak a kabinet Pi-jen hasznaljuk (kmsdrm); mashol az import is
    # elmaradhat, ezert nem kotelezo fuggoseg. UGYANAZ a kod nyitja a
    # kijelzot, mint a kulon processzben futo kepernyoknek (firmware
    # update, gitar-chart szerkeszto): ket parhuzamos display-ut volt az,
    # ami a firmware-frissito kepernyot vakon hagyta a kabineten.
    from gl_present import gl_path_needed, open_gl_display
except Exception:  # pragma: no cover - fejlesztoi gepen nincs GLES2
    gl_path_needed = None
    open_gl_display = None
from game_modes import (
    ARCADE_MUNCHIES,
    ARCADE_PUFF_N_RIFF,
    GAME_STANDARD,
    GAME_COOP,
    GAME_QUICK,
    GAME_ARCADE,
    GAME_MUNCHIES,
    GAME_MULTIBALL_MAYHEM,
    GAME_MODE_NAMES,
    normalize_arcade_game,
    normalize_game_mode,
)

# A kmsdrm drivert KIZAROLAG Linuxon allitjuk be
# A kmsdrm drivert KIZAROLAG akkor allitjuk be, ha Linuxon vagyunk
# ES nincs futo X11/Wayland desktop session. Ez kulonbozteti meg a
# tenyleges, headless Raspberry Pi OS Lite-ot (nincs DISPLAY/WAYLAND_
# DISPLAY valtozo, mert nincs grafikus felulet) a Linux desktop/VM
# rendszerektol (pl. VirtualBox-os Debian asztali feluettel) - ott a
# DISPLAY valtozo letezik, mert fut X11/Wayland, es a kmsdrm driver
# nem is mukodne (a virtualis videokartya nem ad DRM/KMS hozzaferest,
# es a desktop session amugy is lefoglalja a DRM master jogot).
#
# Igy ugyanez a kod automatikusan:
# - sima ablakot nyit Windows-on, macOS-en, ES Linux desktop/VM-en
# - kmsdrm-et hasznal CSAK a tenyleges, headless Pi-n
_has_x11_or_wayland = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
if sys.platform.startswith("linux") and not _has_x11_or_wayland:
    os.environ.setdefault("SDL_VIDEODRIVER", "kmsdrm")


ASSETS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")


def build_outlined_text_surface(font, text, fill_color, outline_color, outline_width=2):
    """
    Felépít egy KÉSZ surface-t kontúrozott (körvonalas) szöveggel.
    """
    text_surf = font.render(text, True, fill_color)
    outline_surf = font.render(text, True, outline_color)

    padded_w = text_surf.get_width() + outline_width * 2
    padded_h = text_surf.get_height() + outline_width * 2
    result = pygame.Surface((padded_w, padded_h), pygame.SRCALPHA)

    offsets = [(-outline_width, -outline_width), (0, -outline_width), (outline_width, -outline_width),
               (-outline_width, 0),                                    (outline_width, 0),
               (-outline_width, outline_width),  (0, outline_width),  (outline_width, outline_width)]
    for dx, dy in offsets:
        result.blit(outline_surf, (outline_width + dx, outline_width + dy))

    result.blit(text_surf, (outline_width, outline_width))
    return result


def build_outlined_text_surface_spaced(font, text, fill_color, outline_color, outline_width=2, extra_spacing=0):
    """
    Ugyanaz, mint a build_outlined_text_surface, csak betunkent kulon
    rajzolva, extra_spacing pixel tobblet-ressel a karakterek kozott
    (pygame.font nem tamogat betukoz-allitast kozvetlenul).
    """
    if not text:
        return pygame.Surface((0, 0), pygame.SRCALPHA)

    char_surfaces = [build_outlined_text_surface(font, ch, fill_color, outline_color, outline_width) for ch in text]
    total_w = sum(s.get_width() for s in char_surfaces) + extra_spacing * (len(char_surfaces) - 1)
    max_h = max(s.get_height() for s in char_surfaces)

    result = pygame.Surface((total_w, max_h), pygame.SRCALPHA)
    x = 0
    for s in char_surfaces:
        result.blit(s, (x, 0))
        x += s.get_width() + extra_spacing
    return result


def blit_outlined_text_spaced_centered(
    screen, font, text, fill_color, outline_color,
    center, outline_width=2, extra_spacing=0,
):
    """Ugyanaz a kimenet, mint build_outlined_text_surface_spaced + egy
    kozeppontra igazitott blit, de a szeles kozos SRCALPHA "block" surface
    NELKUL: minden betut kozvetlenul a kijelzore (screen) rajzol.

    A szeles SRCALPHA-ra-SRCALPHA blit 32 bites ARM-on (Pi 3B+) Bus Error-t
    okoz - lasd render_press_start / render_special_thanks ugyanezt a mintat.
    A per-karakter outline-surface epitese kicsi, ezert az biztonsagos."""
    if not text:
        return
    char_surfaces = [
        build_outlined_text_surface(font, ch, fill_color, outline_color, outline_width)
        for ch in text
    ]
    total_w = sum(s.get_width() for s in char_surfaces) + extra_spacing * (len(char_surfaces) - 1)
    max_h = max(s.get_height() for s in char_surfaces)
    x = center[0] - total_w // 2
    top = center[1] - max_h // 2
    for s in char_surfaces:
        screen.blit(s, (x, top))
        x += s.get_width() + extra_spacing


def _smoothscale_supported() -> bool:
    """32 bites ARM-on (armv7l/armv6l) a smoothscale Bus Error-t okoz, ezert
    ott sima scale-re valtunk. Ugyanez vonatkozik a box_blur-re: futasidoju
    blur NEM hasznalhato ezen a Pi-n - a papir-arnyek pl. ezert eleve
    beegetett (baked) CigSHADOW.png, nem kodbol blurozott surface."""
    import platform
    return platform.machine().lower() not in ("armv7l", "armv6l")


def ease_out_cubic(t: float) -> float:
    """
    Ease-out interpolacios fuggveny.
    """
    t = max(0.0, min(1.0, t))
    return 1 - pow(1 - t, 3)


class ParticleBurst:
    """
    Egyszeru, idoalapu (nem frame-fuggo) particle-effekt: egy adott
    pillanatban indulo "robbanas", aminek minden szemcseje onnantol
    szamitott egyenes vonalu mozgassal (+ enyhe gravitacioval) repul es
    zsugorodik, amig el nem eri az elettartamat. Sima `pygame.draw.circle`-
    lel rajzol (nincs per-particle surface/alpha blend), hogy a Pi-n is
    olcso maradjon.
    """

    def __init__(self, origin, count, colors, speed_range, lifetime_range, size_range, gravity=260.0):
        now = time.time()
        self.gravity = gravity
        self.particles = []
        for _ in range(count):
            angle = random.uniform(0, 2 * math.pi)
            speed = random.uniform(*speed_range)
            self.particles.append({
                "x0": origin[0], "y0": origin[1],
                "vx": math.cos(angle) * speed,
                "vy": math.sin(angle) * speed,
                "spawn": now,
                "lifetime": random.uniform(*lifetime_range),
                "color": random.choice(colors),
                "size": random.uniform(*size_range),
            })

    def is_alive(self) -> bool:
        now = time.time()
        return any(0 <= (now - p["spawn"]) <= p["lifetime"] for p in self.particles)

    def draw(self, surface):
        now = time.time()
        for p in self.particles:
            t = now - p["spawn"]
            if t < 0 or t > p["lifetime"]:
                continue
            progress = t / p["lifetime"]
            x = p["x0"] + p["vx"] * t
            y = p["y0"] + p["vy"] * t + 0.5 * self.gravity * t * t
            radius = int(p["size"] * (1 - progress))
            if radius >= 1:
                pygame.draw.circle(surface, p["color"], (int(x), int(y)), radius)


class CardAnimator:
    """
    Nyilvántartja a kártyák láthatóságát és az átlós animációkat.
    """
    ANIMATION_DURATION_SEC = 1.0

    def __init__(self, slide_distances: dict):
        self.slide_distances = slide_distances
        self._visible = {1: True, 2: False, 3: False, 4: False}
        self._anim_start = {1: None, 2: None, 3: None, 4: None}
        self._anim_direction = {1: None, 2: None, 3: None, 4: None}  # "in" / "out"

    def set_active_count(self, count: int):
        now = time.time()
        for slot in range(1, 5):
            should_be_visible = slot <= count
            was_visible = self._visible[slot]

            if should_be_visible and not was_visible:
                self._anim_start[slot] = now
                self._anim_direction[slot] = "in"
            elif not should_be_visible and was_visible:
                self._anim_start[slot] = now
                self._anim_direction[slot] = "out"

            self._visible[slot] = should_be_visible

    def get_offset_y(self, slot: int) -> float:
        slide_distance = self.slide_distances[slot]
        direction = self._anim_direction[slot]

        if direction is None:
            return 0.0 if self._visible[slot] else slide_distance

        elapsed = time.time() - self._anim_start[slot]
        t = elapsed / self.ANIMATION_DURATION_SEC

        if t >= 1.0:
            self._anim_direction[slot] = None
            return 0.0 if self._visible[slot] else slide_distance

        eased = ease_out_cubic(t)

        if direction == "in":
            return slide_distance * (1 - eased)
        else:  # "out"
            return slide_distance * eased

    def is_slot_relevant(self, slot: int) -> bool:
        return self._visible[slot] or self._anim_direction[slot] is not None


class ScoreGUI:
    """
    A pontszám-kijelző alap képernyő 640x480 felbontásra optimalizálva.
    """

    # Új felbontás beállítása
    SCREEN_W = 640
    SCREEN_H = 480

    COLOR_TEXT = (245, 245, 245)
    COLOR_TEXT_OUTLINE = (40, 30, 10)
    COLOR_ACTIVE = (60, 40, 15)
    COLOR_INACTIVE = (110, 100, 90)
    COLOR_MULTIBALL = (220, 40, 40)

    # Allapotvaltaskori crossfade (lasd start_fade_transition/draw_fade_overlay).
    # Ugyanaz a biztonsagos technika (surface.set_alpha() + kozvetlen blit a
    # self.screen-re, NEM kozbenso SRCALPHA feluletre), mint amit a LOGO
    # kepernyo pszichedelikus hattere mar bizonyitottan hasznal ARM-on.
    FADE_DURATION_SEC = 0.25
    MODE_BACKGROUND_FADE_SEC = 1.2
    MODE_ART_SLIDE_SEC = 0.6
    # Kivalasztas utan a kep eloszor megmozdul, majd teljes fenyeron pihen;
    # csak ezutan indul a kifakulas. A state machine es a firmware teljes
    # kesleltetese ennek a ket szakasznak az osszege.
    MODE_CONFIRM_HOLD_SEC = 1.60
    MODE_CONFIRM_FADE_SEC = 0.65
    MODE_CONFIRM_DURATION_SEC = MODE_CONFIRM_HOLD_SEC + MODE_CONFIRM_FADE_SEC
    MODE_CONFIRM_WIGGLE_SEC = 0.30
    MODE_CONFIRM_WIGGLE_PX = 5
    ARCADE_TRANSITION_SEC = 0.55
    ARCADE_ENTRY_START_SCALE = 0.08
    ARCADE_PASS_THROUGH_SCALE = 1.65
    # Modonkenti kezi meret-finomhangolas. 1.0 = eredeti 640x480-as meret.
    MODE_ART_SCALE_STANDARD = 0.85
    MODE_ART_SCALE_COOP = 0.84
    MODE_ART_SCALE_QUICK = 0.87
    MODE_ART_SCALE_ARCADE = 0.65
    MODE_ART_SCALE_MUNCHIES = 0.90
    MODE_ART_SCALE_PUFF_N_RIFF = 0.65
    MODE_ART_SCALE_MAYHEM = 0.85
    MODE_ART_SCALES = {
        GAME_STANDARD: MODE_ART_SCALE_STANDARD,
        GAME_COOP: MODE_ART_SCALE_COOP,
        GAME_QUICK: MODE_ART_SCALE_QUICK,
        GAME_ARCADE: MODE_ART_SCALE_ARCADE,
        GAME_MULTIBALL_MAYHEM: MODE_ART_SCALE_MAYHEM,
    }
    # Modonkenti kezi Y-finomhangolas (640x480-as kompoziciohoz).
    # Pozitiv ertek lejjebb, negativ ertek feljebb tolja az adott kepet.
    MODE_ART_Y_STANDARD = 0
    MODE_ART_Y_COOP = -7
    MODE_ART_Y_QUICK = 0
    MODE_ART_Y_ARCADE = 45
    MODE_ART_Y_MUNCHIES = -25
    MODE_ART_Y_PUFF_N_RIFF = 60
    MODE_ART_Y_MAYHEM = -20
    MODE_ART_Y_OFFSETS = {
        GAME_STANDARD: MODE_ART_Y_STANDARD,
        GAME_COOP: MODE_ART_Y_COOP,
        GAME_QUICK: MODE_ART_Y_QUICK,
        GAME_ARCADE: MODE_ART_Y_ARCADE,
        GAME_MULTIBALL_MAYHEM: MODE_ART_Y_MAYHEM,
    }
    # Az Arcade-almenu ugyanennek a fenti, kozos kezi hangoloblokknak a
    # Munchies/Puff ertekeit hasznalja.
    ARCADE_ART_SCALES = {
        ARCADE_MUNCHIES: MODE_ART_SCALE_MUNCHIES,
        ARCADE_PUFF_N_RIFF: MODE_ART_SCALE_PUFF_N_RIFF,
    }
    ARCADE_ART_Y_OFFSETS = {
        ARCADE_MUNCHIES: MODE_ART_Y_MUNCHIES,
        ARCADE_PUFF_N_RIFF: MODE_ART_Y_PUFF_N_RIFF,
    }

    # 640x480-ra átszámolt fix pozíciók (eredeti * 0.8)
    CARD_LAYOUT = [
        {"pos": (8, 330), "angle": 45},
        {"pos": (152, 330), "angle": 45},
        {"pos": (296, 330), "angle": 45},
        {"pos": (440, 330), "angle": 45},
    ]
    # Arányosan csökkentett kártyaméretek
    CARD_WIDTH = 192   # 240 * 0.8
    CARD_HEIGHT = 80   # 100 * 0.8

    # --- SCORE kepernyo uj retegei (BACKGROUND / MIDDLE_FRAME / papirok +
    #     glow / TOP_FRAME). A pontos rteg-sorrend a render()-ben. ---
    SCORE_ANIM_FPS = 30            # az aktiv-jatekos animaciok (60 frame) loop-tempoja -> 2 mp
    # A glow merete a papirhoz kepest, KULON X es Y skalaval. A skalazas a
    # FORGATAS ELOTT tortenik, ezert X = a papir HOSSZTENGELYE menten (a 45
    # fokos papir hossza), Y = a papir VASTAGSAGA menten. A PL_BOT egy lagy,
    # lekerekitett folt: ha a papir vege kilog, novned az X-et; ha az oldalt
    # tul kover, csokkentsd az Y-t.
    SCORE_GLOW_SCALE = (1.1, 1.3)  # (X hossz, Y vastagsag)
    SCORE_SHADOW_OFFSET = (15, -4)  # a baked blur arnyek eltolasa az inaktiv papirok alatt (px)
    SCORE_SHADOW_SCALE = 0.9      # a baked arnyek merete a papirhoz kepest (1.0 = ugyanakkora)
    SCORE_BUBIK_OFFSET = (25, -175)  # a bubik-particle a papir kozeppontjahoz kepest (folfele)
    # A ket glow eltolasa a papir kozeppontjahoz kepest, KEPERNYO-terben
    # (+x = jobbra, +y = lefele). Alapbol a papir kozepere esnek; ezekkel
    # tudod ratolni a papirra, ha a glow "lelog".
    SCORE_GLOW_BOT_OFFSET = (0, 0)  # outer glow (Active PL_BOT / "low")
    SCORE_GLOW_TOP_OFFSET = (0, 0)  # inner glow (Active PL_TOP)
    # Az inner glow (PL_TOP) atlatszatlansaga: 0 = teljesen atlatszo,
    # 255 = valtozatlan (teljes). Betolteskor egyszer skalazza a per-pixel
    # alfat, futas kozben nincs tobblet-koltseg.
    SCORE_GLOW_TOP_OPACITY = 128

    # Fust a SCORE hatteren: a multiplayer-osszegzo Smoke2 animacioja, a
    # hatter fole (a MIDDLE_FRAME ala) rajzolva. AE-ben 300%-ra skalazva,
    # 15% opacityvel. A skala es az opacity betolteskor egyszer beegetodik.
    SCORE_BG_SMOKE_SCALE = 3.0           # 300% (mint After Effects-ben)
    SCORE_BG_SMOKE_OPACITY = 38          # 15% (0.15 * 255 ~ 38)
    SCORE_BG_SMOKE_CENTER = (320, 300)   # a felskalazott fust kozeppontja a kepernyon

    # --- Party-allapotdeszkak (Joint / Beer) ---------------------------
    # Ket fa deszka csuszik be oldalrol, ugyanugy, ahogy a jatekos-papirok:
    # ha van mit kijelezni, betolodik, ha nullara esik a szamlalo, kicsuszik.
    # A vegleges (bent levo) pozicio a deszka KOZEPPONTJA a kepernyon.
    PARTY_BOARD_WIDTH = 366               # deszka szelessege a kepernyon
    PARTY_BOARD_HEIGHT = 90               # deszka magassaga; 0 = a rajz sajat aranya
    PARTY_BOARD_ANGLE = 4                 # fokban; a bal deszka +, a jobb - ennyivel dol

    # A csuszas ket vegpontja, deszkankent: START_X = kint (innen indul),
    # END_X = bent (ide erkezik). Mindketto a deszka KOZEPPONTJANAK x-e a
    # kepernyon; az Y vegig valtozatlan.
    PARTY_JOINT_START_X = -250
    PARTY_JOINT_END_X = 80
    PARTY_JOINT_Y = 173
    PARTY_BEER_START_X = 840
    PARTY_BEER_END_X = 550
    PARTY_BEER_Y = 176
    PARTY_BOARD_SLIDE_SEC = 0.45          # be/ki csuszas hossza

    # A tartalom (felirat + ikonok) BALRA rendezve, a deszkan beluli ettol
    # az x-tol indul. Deszkankent kulon, mert a bal deszka kulso vege a
    # leveles keret ala csuszik, ott minden elveszne.
    PARTY_JOINT_CONTENT_X = 130
    PARTY_BEER_CONTENT_X = 40

    PARTY_JOINT_SCALE = 1               # ikon-meret a RAJZ sajat meretehez kepest
    PARTY_BEER_SCALE = 1.0
    PARTY_LABEL_SIZE = 25                 # a "Joint:" / "Beer:" felirat betumerete
    PARTY_LABEL_COLOR = (74, 46, 20)      # sotetbarna, a vilagos fara
    PARTY_ICON_ANGLE = 0                  # az ikon NEM kap sajat forgatast - a
                                          # rajzon mar jo a dolese, es a deszkaval
                                          # egyutt fordul a vegso forgatasnal
    # Ikonok kozotti hezag deszkankent kulon, mert a ket rajz nem
    # egyforma szeles. Negativ ertek = az ikonok egymasra csusznak.
    # --- Love Pack ---------------------------------------------------
    # 3 sor + 3 joint = egy Love Pack az UFO-nak. Ilyenkor a ket deszka
    # kicsuszik (mintha minden lenullazodott volna), es a ket felho kozott
    # 0-rol felnagyodik a csomag, majd lassan "lelegzik".
    LOVE_PACK_WIDTH = 150                 # kepernyo-szelesseg (a magassag aranyos)
    LOVE_PACK_CENTER = (320, 92)          # a ket felho kozott, felul
    LOVE_PACK_GROW_SEC = 0.45             # 0-rol teljes meretre ennyi ido alatt
    LOVE_PACK_PULSE_PERIOD_SEC = 2.6      # egy teljes lelegzes-ciklus
    # Hurry Up kijelzo: ugyanoda, ahova a Love Pack is kerul (a ket felho koze)
    HURRY_2X_CENTER = (320, 78)           # a lukteto "2X"
    HURRY_TIME_CENTER = (320, 118)        # alatta a visszaszamlalo
    HURRY_2X_SIZE = 54
    HURRY_TIME_SIZE = 30
    HURRY_2X_COLOR = (255, 226, 64)
    HURRY_TIME_COLOR = (255, 255, 255)
    HURRY_PULSE_PERIOD_SEC = 0.7          # gyorsabb, surgetobb, mint a Love Pack
    HURRY_PULSE_MIN_SCALE = 0.88
    HURRY_PULSE_MAX_SCALE = 1.12

    LOVE_PACK_PULSE_MIN_SCALE = 0.94
    LOVE_PACK_PULSE_MAX_SCALE = 1.06

    PARTY_JOINT_GAP = -15
    PARTY_BEER_GAP = 5
    PARTY_ICON_OVERHANG = 8               # ennyivel logHATnak az ikonok a deszka fole/ala

    # Score-watchdog: ha valtozik a kozepso pontszam, a SCORE-betuk lukteto
    # nagyitast kapnak SCORE_PULSE_DURATION_SEC-ig. Minden ujabb valtozas
    # ujrainditja az idozitot, igy folyamatos pontszerzes alatt vegig luktet.
    SCORE_PULSE_DURATION_SEC = 2.0   # ennyi ideig luktet egy valtozas utan
    SCORE_PULSE_PERIOD_SEC = 0.5     # egy teljes le-fel ciklus (0.5s -> masodpercenkent 2x)
    SCORE_PULSE_MAX_SCALE = 1.10     # a csucson 10%-kal nagyobb

    # --- HIGHSCORE képernyő layout ---
    # Ezek a koordináták a referencia képernyőkép (1111x829) alapján lettek
    # átszámolva 640x480-ra, hogy a szöveg pontosan a HiScoreBg.png keretére
    # illeszkedjen (cím, fejléc, oszlopok, sortávolság).
    HISCORE_TITLE_Y = 76
    HISCORE_HEADER_Y = 131
    HISCORE_ROW_START_Y = 159
    HISCORE_ROW_SPACING = 26

    HISCORE_LEAF_X = 172        # levél ikon közepe
    HISCORE_COL_POS_X = 190     # "POS" / "1ST" stb. - balra igazítva
    HISCORE_COL_SCORE_X = 295   # "SCORE" fejléc - középre igazítva
    HISCORE_COL_SCORE_RIGHT_X = 340  # a pontszám ERTEKEK jobbra igazitva ehhez
    HISCORE_COL_NAME_X = 370    # "NAME" - balra igazítva

    HISCORE_LEAF_SIZE = 22
    # Pontos színek a Unity referenciából (HighscoreTable.cs)
    HISCORE_GOLD = (255, 210, 0)      # FFD200
    HISCORE_SILVER = (198, 198, 198)  # C6C6C6
    HISCORE_BRONZE = (183, 111, 86)   # B76F56

    # EGY nagy, félig áttetsző, zöld keretes panel az egész tábla mögött
    # (a HiScoreBg.png maga csak a nyers autós/dzsungeles háttér, ezt a
    # panelt kódból rajzoljuk rá, hogy a szöveg elváljon a háttértől).
    # Méretek a referencia képernyőkép (1111x829) pixeleiből számolva,
    # átskálázva 640x480-ra.
    HISCORE_PANEL_RECT = (150, 38, 340, 425)   # x, y, w, h
    HISCORE_PANEL_RADIUS = 20
    HISCORE_PANEL_BORDER_WIDTH = 10
    HISCORE_PANEL_BORDER_COLOR = (2, 90, 15)
    HISCORE_PANEL_FILL_COLOR = (20, 25, 20)
    HISCORE_PANEL_FILL_ALPHA = 150

    # --- NAME ENTRY (hiscore beíró) képernyő layout ---
    # A referencia mockup (693x517) alapján, átskálázva 640x480-ra.
    NAME_TITLE_Y = 90
    NAME_LETTERS_Y = 220
    NAME_LETTER_X = [263, 320, 377]   # a 3 karakter-pozíció középpontjai
    NAME_ARROW_LEFT_X = 151
    NAME_ARROW_RIGHT_X = 489
    NAME_ARROW_SIZE = 46
    NAME_CARET_SIZE = 22
    NAME_CARET_OFFSET_Y = 40           # a betű alatt ennyivel lejjebb
    NAME_CARET_COLOR = (40, 200, 40)
    NAME_HINT_Y = 305
    NAME_HINT_LEFT_X = 190
    NAME_HINT_RIGHT_X = 450
    NAME_HINT_START_COLOR = (230, 40, 40)
    NAME_HINT_SHOOT_COLOR = (60, 210, 60)

    # --- SUMMARY (bónusz-összegző) képernyő layout ---
    # Tömörített elrendezés, hogy az 5 sor (PLAYER/SCORE/BONUS/+bonus/TOTAL)
    # a régi 4-soros elrendezéshez hasonló, szűkebb sávba férjen bele.
    SUMMARY_PLAYER_Y = 115
    SUMMARY_SCORE_Y = 152
    SUMMARY_BONUS_LABEL_Y = 190
    SUMMARY_BONUS_VALUE_Y = 220
    SUMMARY_TOTAL_Y = 270

    # Szikra-effekt a TOTAL sor megjelenesekor (lasd ParticleBurst) - ez
    # mindig van, szemben a bonusszal, ami lehet 0
    SUMMARY_SPARK_REVEAL_TIME = 4.0  # egyezik a TOTAL reveal-indulasaval
    SUMMARY_SPARK_COLORS = [(255, 245, 180), (255, 210, 60), (255, 160, 40)]
    SUMMARY_SPARK_COUNT = 54
    SUMMARY_SPARK_SPEED_RANGE = (60, 170)
    SUMMARY_SPARK_LIFETIME_RANGE = (0.5, 0.9)
    SUMMARY_SPARK_SIZE_RANGE = (3, 6)
    SUMMARY_SPARK_GRAVITY = 260.0

    # --- FINAL SCORES (tobb-jatekos vegeredmeny) kepernyo layout ---
    # 2x2 racs, a regi Unity GUI elrendezeset koveti: 1-es balfent,
    # 3-as jobbfent, 2-es ballent, 4-es joblent. Csak annyi slot latszik,
    # ahany jatekos tenylegesen jatszott (final_player_count).
    # A 2x2 racs feljebb es kompaktabban, hogy a multiplay_sum_frame.png
    # also sarkaiban levo Cheech & Chong karakterek NE takarjak az also
    # sort. A keret atlatszo kozepe kb. y=120..300 kozott hasznalhato.
    FINAL_SCORES_SLOT_POS = {
        1: (190, 165),
        3: (450, 165),
        2: (190, 270),
        4: (450, 270),
    }
    FINAL_SCORES_VALUE_OFFSET_Y = 42
    FINAL_SCORES_WINNER_COLOR = (255, 215, 0)
    FINAL_SCORES_LEAF_OFFSET_Y = 46  # a level-ikon a "PLAYER N" felirat FOLOTT, ennyivel feljebb (oldalra nem fer el a 2 oszlop kozott)
    # Fust-animaciok a FINAL_SCORES kepernyon: (mappanev, pozicio) parok,
    # mindegyik 59 db 103x181-es PNG, ~2 mp-es loop.
    # FIGYELEM a poziciora: az After Effects a rteg KOZEPPONTJAT adja meg,
    # a pygame blit viszont a BAL-FELSO sarkot varja. Atvaltas:
    # blit_x = AE_x - szelesseg/2, blit_y = AE_y - magassag/2.
    SMOKE_LAYERS = [
        ("Smoke", (54, 202)),    # AE (105, 292) - bal oldal, Cheech felett
        ("Smoke2", (481, 196)),  # AE (532, 286) - jobb oldal, Chong felett
    ]
    SMOKE_FPS = 30
    # A gyoztes pulzalasa - ugyanaz a keplet/idozites, mint a PRESS_START kepernyon
    FINAL_SCORES_WINNER_PULSE_PERIOD_SEC = 1.0
    FINAL_SCORES_WINNER_PULSE_MIN_SCALE = 0.7
    FINAL_SCORES_WINNER_PULSE_MAX_SCALE = 1.0

    # Ismetlodo kis "tuzijatek" robbanasok a gyoztes korul (lasd ParticleBurst)
    FINAL_SCORES_FIREWORK_INTERVAL_RANGE = (0.7, 1.3)  # ennyi ido telik ket robbanas kozott
    FINAL_SCORES_FIREWORK_SPREAD = 45  # a robbanas kozeppontja ennyi pixellel terhet el a gyoztes korul
    FINAL_SCORES_FIREWORK_COLORS = [(255, 90, 90), (255, 210, 60), (120, 220, 255), (140, 255, 140)]
    FINAL_SCORES_FIREWORK_COUNT = 48
    FINAL_SCORES_FIREWORK_SPEED_RANGE = (50, 150)
    FINAL_SCORES_FIREWORK_LIFETIME_RANGE = (0.5, 0.9)
    FINAL_SCORES_FIREWORK_SIZE_RANGE = (3, 6)
    FINAL_SCORES_FIREWORK_GRAVITY = 120.0

    # --- LOGO (attract-mode) képernyő ---
    # introscr.png (átlátszó "Cheech & Chong Pinball" logó) egy előre
    # legenerált, folyamatosan hullámzó pszichedelikus háttér fölött.
    # A hátteret egy kis felbontású rácson (LOGO_BG_GRID_*) számoljuk ki
    # HSV szín-eltolással, EGYSZER, betöltéskor - futásidőben csak a már
    # kész képkockák között lágy alfa-áttűnés van, hogy a Pi-n is olcsó
    # maradjon (nincs per-pixel szamolas minden frame-ben, es a felskalazas
    # is sima `scale`-lel tortenik, nem smoothscale-lel).
    LOGO_BG_GRID_W = 64
    LOGO_BG_GRID_H = 48
    LOGO_BG_FRAME_COUNT = 12
    LOGO_BG_HUE_SPREAD = 0.6      # a szinarnyalat "csavarodasa" a racs atlojan
    LOGO_BG_SATURATION = 0.65
    LOGO_BG_VALUE = 0.85
    LOGO_BG_CYCLE_SEC = 6.0       # a teljes N-frame-es ciklus idotartama

    # --- BEAT THIS SCORE (attract-mode) képernyő layout ---
    # A beatstate.png mar tartalmazza a cimet es a ket ures dobozt - csak
    # a #1 hiscore szamat es a jatekos nevet kell beleirni. Pozicioink
    # becsultek, finomithatok, ha eles kepen nem stimmelnek.
    BEAT_SCORE_NUMBER_Y = 250
    BEAT_SCORE_NUMBER_COLOR = (110, 20, 20)
    BEAT_SCORE_PLAYER_Y = 347
    BEAT_SCORE_PLAYER_COLOR = (40, 45, 20)
    BEAT_SCORE_PLAYER_LETTER_SPACING = 6

    # A cim (beattitle.png) kozeppontja az ures doboz mert kozepen, es
    # ugyanaz a pulzalasi keplet, mint a PRESS_START/FINAL_SCORES gyoztesnel.
    BEAT_TITLE_X = 320
    BEAT_TITLE_Y = 155
    BEAT_TITLE_PULSE_PERIOD_SEC = 1.0
    BEAT_TITLE_PULSE_MIN_SCALE = 0.9
    BEAT_TITLE_PULSE_MAX_SCALE = 1.0

    # Hatter-flicker: alapbol beatstate1, de a 3. es a 6. masodpercnel egy-egy
    # 1 masodperces "ablakban" ketszer oda-vissza valtunk beatstate2-re (4
    # egyenlo, 0.25 mp-es szakasz: 2,1,2,1), utana megint beatstate1-gyel
    # folytatodik.
    BEAT_SCORE_FLICKER_START_TIMES = (3.0, 6.0)
    BEAT_SCORE_FLICKER_SEGMENT_SEC = 0.25

    # Egyszeri (nem ismetlodo) szikraszoras a pontszam korul, amikor a
    # kepernyo megjelenik - visszafogott, nem akarja elvinni a hangsulyt
    # a pulzalo cimrol.
    BEAT_SCORE_SPARK_COLORS = [(255, 245, 180), (255, 210, 60), (255, 160, 40)]
    BEAT_SCORE_SPARK_COUNT = 48
    BEAT_SCORE_SPARK_SPEED_RANGE = (50, 150)
    BEAT_SCORE_SPARK_LIFETIME_RANGE = (0.5, 0.9)
    BEAT_SCORE_SPARK_SIZE_RANGE = (6, 10)
    BEAT_SCORE_SPARK_GRAVITY = 260.0

    # --- SZERVIZ MENU (Ctrl+M) ---
    SERVICE_MENU_BG_COLOR = (20, 23, 26)

    # --- PRESS START (attract-mode) képernyő layout ---
    # Zöld sugárirányú háttér (ugyanaz, mint a name entry képernyőn),
    # rajta pulzáló "Press Start / to / Play!" felirat. Egy videóreferencia
    # alapján visszamért ciklusidő/amplitúdó, finomítható.
    PRESS_START_LINES = ("Press Start", "to", "Play!")
    # Unity referencia: Line Spacing = 0.5 (a normal ~121px sortavolsag fele).
    # A build_outlined_text_surface mar hozzaad korvonal-paddinget a
    # sormagashoz, ezert a tenyleges gap negativ (osszehuzza a padding-et
    # is), hogy a sorok kozotti tavolsag kb. a fele legyen a normalnak.
    PRESS_START_LINE_GAP = -62
    # Unity-referencia (AnimationCurve, "Clamped Auto" tangens): 1 masodperces
    # teljes ciklus, 0s/1s-nel 100%, 0.5s-nel 70%. A "Clamped Auto" a
    # szelsoertekeknel (min/max) lapos erintot ad, hogy ne lojjon tul - ezt
    # egyetlen koszinusz-hullam pontosan visszaadja (annak is lapos az
    # erintoje minden szelsoertekben), ezert nincs szukseg kulon
    # keyframe-interpolaciora.
    PRESS_START_PULSE_PERIOD_SEC = 1.0
    PRESS_START_PULSE_MIN_SCALE = 0.7
    PRESS_START_PULSE_MAX_SCALE = 1.0

    # --- SPECIAL THANKS (attract-mode) képernyő layout ---
    # Unity referencia: Modak size 70, Line Spacing 2.89 (a normál
    # sormagasság - font.get_linesize() - szorzója), a cím ("Special
    # Thanks to") a képernyő közepéről indul, és 8 másodperc alatt
    # lineárisan (nincs easing/keyframe) felfelé csúszik, amíg az utolsó
    # sor is át nem ér a cím induló pozícióján.
    # A nevlista mostmar a ThanksNamesManager-bol jon (szerviz menuben
    # szerkesztheto), a "Special Thanks to" cim fix marad.
    THX_LINE_SPACING_MULT = 2.89
    THX_SCROLL_DURATION_SEC = 8.0

    def __init__(self):
        self.screen = None
        self.font_score_big = None
        self.font_active_player = None
        self.font_label = None
        self.font_small = None
        self.font_party = None
        self.font_hurry_2x = None
        self.font_hurry_time = None
        self.font_card_name = None
        self.font_card_score = None
        self.active = False
        # Nyers GL kikuldes a kabinet Pi-jen; mashol None marad.
        self._presenter = None

        self.background = None
        self.mode_backgrounds = {}
        self.mode_art = {}
        self.arcade_art = {}
        self.puff_loading_background = None
        self.puff_loading_title = None
        self.puff_loading_title_rect = None
        self._puff_loading_title_sound = None
        self._puff_loading_title_channel = None
        self.harleycaster_lobby_background = None
        self.harleycaster_lobby_background_zoom = None
        self._harleycaster_lobby_panel = None
        self._harleycaster_lobby_heading = None
        self._harleycaster_cover_cache = {}
        self._harleycaster_lobby_font_cache = {}
        self.harleycaster_difficulty_stamps = ()
        self._harleycaster_decor_cache = {}
        self._mode_background_current_id = GAME_STANDARD
        self._mode_background_previous_id = None
        self._mode_background_fade_start = 0.0
        self._mode_art_slide_direction = 1
        self._arcade_art_current_id = ARCADE_MUNCHIES
        self._arcade_art_previous_id = None
        self._arcade_art_slide_start = 0.0
        self._arcade_art_slide_direction = 1
        self._player_select_mode_id = None
        self.summary_anim_start = None

        # 640x480-hoz igazított átlós animációs úthossz (pixelben)
        distances = {1: 280, 2: 280, 3: 280, 4: 280}
        self.card_animator = CardAnimator(slide_distances=distances)

        self._card_cache = {1: None, 2: None, 3: None, 4: None}
        self._card_cache_key = {1: None, 2: None, 3: None, 4: None}
        self._ball_label_cache = None
        self._ball_label_cache_key = None
        self._main_score_cache = None
        self._main_score_cache_key = None
        # Score-watchdog allapota (lasd render(): kozepso pontszam luktetese)
        self._score_pulse_start = None   # a jelenlegi luktetes-sorozat kezdete
        self._score_pulse_until = 0.0    # min. befejezes (utolso valtozas + duration)
        self._score_pulse_prev_value = None
        # Party-deszkak be/ki csuszasanak allapota kulcsonkent.
        self._party_board_anim = {}
        self._love_pack_since = None   # mikor lett teljes a Love Pack
        self._active_player_cache = None
        self._active_player_cache_key = None
        self._press_start_cache = None
        self.thx_scroll_start = None
        self._thx_text_cache = None
        self._thx_line_gap = None
        self._thx_line_count = None

        self._bonus_spark_burst = None
        self._bonus_spark_spawned = False

        self.final_scores_start = None
        self._firework_bursts = []
        self._next_firework_time = 0.0

        self.logo_anim_start = None

        self.beat_score_start = None
        self._beat_score_spark_burst = None
        self._beat_score_spark_spawned = False

        self._fade_snapshot = None
        self._fade_start = None

        # Globalis reszecske-intenzitas szorzok (szerviz menu Particle
        # szerkesztojebol allithatok, lasd _apply_particle_multipliers).
        self.particle_settings = ParticleSettingsManager()
        self._particle_editor_burst = None
        self._particle_editor_next_spawn = None

    def acquire_display(self):
        if self.active:
            return

        pygame.init()
        # A kijelzo visszavetele VERSENYEZHET egy masik processzel: DRM
        # master egyszerre csak egy lehet, es a firmware-frissito, a
        # fenyszerkeszto es a gitar-chart szerkeszto sajat display-t nyit.
        # Az ebbol valo visszateres nem feltetlenul fejezodott be, amikor
        # mar visszavennenk a kepet, ezert nehany ujraprobalkozast engedunk.
        # (Korabban az mpv volt a masik fel; a videok a png sequence-re
        # valtas ota ugyanebben a processzben futnak.)
        fullscreen_flag = pygame.FULLSCREEN if os.environ.get("SDL_VIDEODRIVER") == "kmsdrm" else 0
        # A kabinet Pi 4-en az SDL sajat textura-utja nem jut ki a kepre
        # (a glClear igen, a texturazott rajzolas nem), ezert ott a vasznat
        # nyers GLES2-vel kuldjuk ki - lasd gl_present.py. Egyben a kijelzo
        # nativ felbontasara nagyit, kulonben a 640x480 egy kis folt lenne
        # a bal felso sarokban.
        try:
            pygame.display.init()
        except pygame.error:
            pass
        use_gl = open_gl_display is not None and gl_path_needed()
        last_error = None
        for attempt in range(12):  # ~3 mp, utana RuntimeError (lasd az else agat)
            try:
                if use_gl:
                    # A GL ut hibajat itt NEM nyeljuk el a sima set_mode()
                    # fele: ezen a gepen az fekete kepet adna, es egy mulo
                    # DRM-master verseny igy vegleg a torott utra kenyszer-
                    # itene a GUI-t. Inkabb ujraprobalunk.
                    self.screen, self._presenter = open_gl_display(
                        (self.SCREEN_W, self.SCREEN_H), smooth=True
                    )
                else:
                    self.screen = pygame.display.set_mode(
                        (self.SCREEN_W, self.SCREEN_H), fullscreen_flag
                    )
                break
            except pygame.error as e:
                last_error = e
                if attempt % 4 == 0:
                    print(f"[gui] kijelzo-visszavetel sikertelen ({e}), ujraproba {attempt + 1}/12...")
                pygame.display.quit()
                time.sleep(0.25)
                try:
                    pygame.display.init()
                except pygame.error:
                    pass  # a kovetkezo korben ujra probaljuk az egeszet
        else:
            raise RuntimeError(f"kijelzo-visszavetel vegleg sikertelen: {last_error}")
        pygame.display.set_caption("Cheech & Chong Pinball - Score")
        # Az egerkurzort elrejtjuk - a Pi-n kulonben ott ragad a 0,0
        # sarokban (SDL szoftveres kurzor). Minden display-visszavetelnel
        # ujra be kell allitani, ezert van itt (nem csak egyszer az initben).
        pygame.mouse.set_visible(False)
        # A TENYLEGESEN hasznalt SDL video driver (az env-valtozotol
        # fuggetlenul - a Pi-n az SDL magatol valaszt kmsdrm-et!) -
        # a has_quit_event() hasznalja a hamis QUIT-ok kiszuresehez.
        self._video_driver = pygame.display.get_driver().lower()

        modak_font_path = os.path.join(ASSETS_DIR, "Modak.ttf")

        # Betűméretek arányos csökkentése (eredeti * 0.8)
        self.font_score_big = pygame.font.Font(modak_font_path, 90)   # 80 * 0.8
        self.font_active_player = pygame.font.Font(modak_font_path, 40)       # 28 * 0.8
        self.font_label = pygame.font.Font(modak_font_path, 40)       # 28 * 0.8
        self.font_small = pygame.font.Font(modak_font_path, 18)       # 22 * 0.8
        # A party-deszkak felirata kulon fonton fut, hogy a meretet a
        # tobbi kiirastol fuggetlenul lehessen hangolni.
        self.font_party = pygame.font.Font(modak_font_path, self.PARTY_LABEL_SIZE)
        self.font_hurry_2x = pygame.font.Font(modak_font_path, self.HURRY_2X_SIZE)
        self.font_hurry_time = pygame.font.Font(modak_font_path, self.HURRY_TIME_SIZE)
        self.font_card_name = pygame.font.Font(modak_font_path, 20)   # 20 * 0.8
        self.font_card_score = pygame.font.Font(modak_font_path, 26)  # 26 * 0.8

        # A SUMMARY (kor-vegi bonusz osszegzo) kepernyohoz hasznalt
        # fontok - ezek hianyoztak, a render_summary() hivatkozott
        # rajuk, de sosem lettek letrehozva, ezert AttributeError-t
        # dobott amikor NEXT/GAMEOVER utan a SUMMARY allapotba lepett
        # a program.
        self.font_summary_title = pygame.font.Font(modak_font_path, 56)
        self.font_summary_mid = pygame.font.Font(modak_font_path, 36)
        self.font_summary_score = pygame.font.Font(modak_font_path, 75)

        # FINAL SCORES (tobb-jatekos vegeredmeny) kepernyo fontjai - kulon
        # peldanyok, NEM ugyanazok mint a SUMMARY-e, hogy kulon hangolhatok
        # legyenek (10-zel kisebbek, szellosebb elrendezeshez).
        self.font_final_label = pygame.font.Font(modak_font_path, 46)
        self.font_final_value = pygame.font.Font(modak_font_path, 26)

        # BEAT THIS SCORE kepernyo fontjai - kulon peldanyok, a beatstate.png
        # ket doboz-meretehez igazitva (a nev-doboz alacsonyabb).
        self.font_beat_number = pygame.font.Font(modak_font_path, 60)
        self.font_beat_player = pygame.font.Font(modak_font_path, 45)

        # Titkos szerviz menu fontjai - a pygame beepitett alapertelmezett
        # fontja (nem Modak), mert ez sur, sok soros listakhoz valo, nem
        # dizajnelemnek szant kepernyo.
        self.font_service_title = pygame.font.Font(None, 32)
        self.font_service_item = pygame.font.Font(None, 24)
        self.font_service_hint = pygame.font.Font(None, 18)

        # HIGHSCORE képernyő fontjai - kisebb méretek, hogy a 10 sor +
        # fejléc + cím ráférjen a HiScoreBg.png keretére.
        self.font_hiscore_title = pygame.font.Font(modak_font_path, 40)
        self.font_hiscore_header = pygame.font.Font(modak_font_path, 20)
        self.font_hiscore_row = pygame.font.Font(modak_font_path, 18)

        # NAME ENTRY képernyő fontjai
        self.font_name_title = pygame.font.Font(modak_font_path, 36)
        self.font_name_letters = pygame.font.Font(modak_font_path, 48)
        self.font_name_hint = pygame.font.Font(modak_font_path, 16)

        # Tartalek modfelirat arra az esetre, ha egy mode-art asset hianyozna.
        self.font_mode_selected = pygame.font.Font(modak_font_path, 46)

        self._harleycaster_modak_path = modak_font_path
        self._harleycaster_bowlby_path = os.path.join(
            ASSETS_DIR, "fonts", "BowlbyOneSC-Regular.ttf"
        )
        self.font_harleycaster_heading = pygame.font.Font(
            self._harleycaster_bowlby_path, 35
        )
        self.font_harleycaster_song = pygame.font.Font(modak_font_path, 29)
        self.font_harleycaster_artist = pygame.font.Font(
            self._harleycaster_bowlby_path, 15
        )
        self.font_harleycaster_difficulty = pygame.font.Font(
            self._harleycaster_bowlby_path, 18
        )
        self.font_harleycaster_hint = pygame.font.Font(
            self._harleycaster_bowlby_path, 11
        )

        # PRESS START (attract-mode) képernyő fontja
        self.font_press_start = pygame.font.Font(modak_font_path, 80)

        # SPECIAL THANKS (attract-mode) képernyő fontja
        self.font_thx = pygame.font.Font(modak_font_path, 70)

        self._load_assets()
        self.active = True

    def render_player_select(self, state):
        """Az eredeti SCORE-layout, a pontszam helyen a kivalasztott moddal."""
        if not self.active:
            return

        players = max(1, min(4, int(state.active_player_count)))
        mode_id = normalize_game_mode(
            state.selected_game_mode, state.game_mode_availability_mask, players
        )
        self._player_select_mode_id = mode_id
        try:
            self.render(state)
        finally:
            self._player_select_mode_id = None

    @staticmethod
    def _gameplay_background_mode(running_mode):
        """Selection-only tints that return to the normal green playfield."""
        return (
            GAME_STANDARD
            if running_mode in (GAME_COOP, GAME_QUICK)
            else running_mode
        )

    def _draw_mode_background(self, requested_mode):
        """Hatterszin-atmenet, a folotte levo SCORE retegek mozgatasa nelkul."""
        mode_id = (
            requested_mode
            if requested_mode in self.mode_backgrounds else GAME_STANDARD
        )
        now = time.time()
        if mode_id != self._mode_background_current_id:
            previous_mode = self._mode_background_current_id
            forward_steps = (mode_id - previous_mode) % len(GAME_MODE_NAMES)
            backward_steps = (previous_mode - mode_id) % len(GAME_MODE_NAMES)
            self._mode_art_slide_direction = (
                1 if forward_steps <= backward_steps else -1
            )
            self._mode_background_previous_id = self._mode_background_current_id
            self._mode_background_current_id = mode_id
            self._mode_background_fade_start = now

        current = self.mode_backgrounds[self._mode_background_current_id]
        self.screen.blit(current, (0, 0))

        previous_id = self._mode_background_previous_id
        if previous_id is None:
            return

        progress = (now - self._mode_background_fade_start) / self.MODE_BACKGROUND_FADE_SEC
        if progress >= 1.0:
            self._mode_background_previous_id = None
            return

        previous = self.mode_backgrounds.get(previous_id)
        if previous is None:
            self._mode_background_previous_id = None
            return

        # Kozvetlen RGB-surface -> display blit global alfaval. Nem epul
        # koztes, szeles SRCALPHA surface, igy a Pi 3 ARM/SDL korlatait is
        # ugyanugy elkeruli, mint a mar bevalt teljes-kepernyos fade.
        previous.set_alpha(round(255 * (1.0 - max(0.0, progress))))
        self.screen.blit(previous, (0, 0))
        previous.set_alpha(None)

    def _draw_mode_art(self, mode_id, confirmation_elapsed=None):
        """A mode-art iranyhelyes, cubic ease-out oldalvaltasat rajzolja."""
        current = self.mode_art.get(mode_id)
        if current is None:
            return None

        if confirmation_elapsed is not None:
            elapsed = max(0.0, confirmation_elapsed)
            wiggle_progress = min(1.0, elapsed / self.MODE_CONFIRM_WIGGLE_SEC)
            wiggle_x = round(
                math.sin(wiggle_progress * math.pi * 4.0)
                * self.MODE_CONFIRM_WIGGLE_PX
                * (1.0 - wiggle_progress)
            )
            fade_progress = max(
                0.0,
                min(
                    1.0,
                    (elapsed - self.MODE_CONFIRM_HOLD_SEC)
                    / self.MODE_CONFIRM_FADE_SEC,
                ),
            )
            alpha = round(255 * (1.0 - fade_progress ** 2))
            original_alpha = current.get_alpha()
            current.set_alpha(alpha)
            self.screen.blit(current, (wiggle_x, 0))
            # SRCALPHA mode-artnal a None kikapcsolna a pixelenkenti alfat,
            # amitől a kovetkezo selector-nyitaskor fekete teglalap lenne.
            current.set_alpha(original_alpha)
            return current

        previous_id = self._mode_background_previous_id
        if previous_id is None:
            self.screen.blit(current, (0, 0))
            return current

        previous = self.mode_art.get(previous_id)
        if previous is None:
            self.screen.blit(current, (0, 0))
            return current

        progress = (
            (time.time() - self._mode_background_fade_start)
            / self.MODE_ART_SLIDE_SEC
        )
        if progress >= 1.0:
            self.screen.blit(current, (0, 0))
            return current

        progress = max(0.0, progress)
        eased = 1.0 - (1.0 - progress) ** 3
        direction = self._mode_art_slide_direction
        current_x = round(direction * self.SCREEN_W * (1.0 - eased))
        previous_x = round(-direction * self.SCREEN_W * eased)
        self.screen.blit(current, (current_x, 0))
        self.screen.blit(previous, (previous_x, 0))
        return current

    def _blit_transition_surface(self, surface, scale, alpha, offset_x=0):
        """Center-scale a transparent full-screen art layer with global alpha."""
        scale = max(0.01, float(scale))
        width = max(1, round(self.SCREEN_W * scale))
        height = max(1, round(self.SCREEN_H * scale))
        scale_fn = (
            pygame.transform.smoothscale
            if _smoothscale_supported() else pygame.transform.scale
        )
        scaled = scale_fn(surface, (width, height))
        original_alpha = scaled.get_alpha()
        scaled.set_alpha(max(0, min(255, round(alpha))))
        self.screen.blit(
            scaled,
            scaled.get_rect(center=(self.SCREEN_W // 2 + offset_x, self.SCREEN_H // 2)),
        )
        scaled.set_alpha(original_alpha)

    def _draw_arcade_art(self, state, confirmation_elapsed=None):
        """Arcade portal transition plus the submenu's normal side-scroller."""
        game_id = normalize_arcade_game(state.selected_arcade_game)
        current = self.arcade_art.get(game_id)
        arcade_tile = self.mode_art.get(GAME_ARCADE)
        if current is None or arcade_tile is None:
            return None

        transition = getattr(state, "arcade_transition_kind", None)
        transition_elapsed = time.monotonic() - getattr(
            state, "arcade_transition_started_at", 0.0
        )
        if transition in ("enter", "exit") and transition_elapsed < self.ARCADE_TRANSITION_SEC:
            progress = max(0.0, transition_elapsed / self.ARCADE_TRANSITION_SEC)
            eased = 1.0 - (1.0 - progress) ** 3
            if transition == "enter":
                self._blit_transition_surface(
                    arcade_tile,
                    1.0 + (self.ARCADE_PASS_THROUGH_SCALE - 1.0) * eased,
                    255 * (1.0 - eased),
                )
                self._blit_transition_surface(
                    current,
                    self.ARCADE_ENTRY_START_SCALE
                    + (1.0 - self.ARCADE_ENTRY_START_SCALE) * eased,
                    255 * eased,
                )
            else:
                self._blit_transition_surface(
                    current,
                    1.0 - (1.0 - self.ARCADE_ENTRY_START_SCALE) * eased,
                    255 * (1.0 - eased),
                )
                self._blit_transition_surface(
                    arcade_tile,
                    self.ARCADE_PASS_THROUGH_SCALE
                    - (self.ARCADE_PASS_THROUGH_SCALE - 1.0) * eased,
                    255 * eased,
                )
            self._arcade_art_current_id = game_id
            self._arcade_art_previous_id = None
            return current if transition == "enter" else arcade_tile

        if not getattr(state, "arcade_menu_active", False):
            self.screen.blit(arcade_tile, (0, 0))
            return arcade_tile

        if game_id != self._arcade_art_current_id:
            previous = self._arcade_art_current_id
            self._arcade_art_previous_id = previous
            self._arcade_art_current_id = game_id
            self._arcade_art_slide_direction = 1 if game_id > previous else -1
            self._arcade_art_slide_start = time.time()

        if confirmation_elapsed is not None:
            elapsed = max(0.0, confirmation_elapsed)
            wiggle_progress = min(1.0, elapsed / self.MODE_CONFIRM_WIGGLE_SEC)
            wiggle_x = round(
                math.sin(wiggle_progress * math.pi * 4.0)
                * self.MODE_CONFIRM_WIGGLE_PX * (1.0 - wiggle_progress)
            )
            fade_progress = max(0.0, min(
                1.0,
                (elapsed - self.MODE_CONFIRM_HOLD_SEC) / self.MODE_CONFIRM_FADE_SEC,
            ))
            original_alpha = current.get_alpha()
            current.set_alpha(round(255 * (1.0 - fade_progress ** 2)))
            self.screen.blit(current, (wiggle_x, 0))
            current.set_alpha(original_alpha)
            return current

        previous_id = self._arcade_art_previous_id
        if previous_id is None:
            self.screen.blit(current, (0, 0))
            return current
        previous = self.arcade_art.get(previous_id)
        progress = (time.time() - self._arcade_art_slide_start) / self.MODE_ART_SLIDE_SEC
        if previous is None or progress >= 1.0:
            self._arcade_art_previous_id = None
            self.screen.blit(current, (0, 0))
            return current
        eased = 1.0 - (1.0 - max(0.0, progress)) ** 3
        direction = self._arcade_art_slide_direction
        self.screen.blit(current, (round(direction * self.SCREEN_W * (1.0 - eased)), 0))
        self.screen.blit(previous, (round(-direction * self.SCREEN_W * eased), 0))
        return current

    def _load_assets(self):
        # A SCORE kepernyo uj hattere (a regi BGR1_Gamemode.png helyett).
        score_dir = os.path.join(ASSETS_DIR, "SCORE")
        bg_path = os.path.join(score_dir, "BACKGROUND.png")
        bg_raw = pygame.image.load(bg_path).convert()
        self.background = pygame.transform.smoothscale(
            bg_raw, (self.SCREEN_W, self.SCREEN_H)
        )

        # A mode-hatterek csak a szinkezest/hangulatot cserelik; a SCORE
        # kerete, felhoi es jatekos-papirjai valtozatlan retegek maradnak.
        # Mindegyik asset eleve 640x480, ezert a Pi-n nincs futasideju
        # skalazas vagy extra kepfeldolgozas.
        self.mode_backgrounds = {GAME_STANDARD: self.background}
        for mode_id, filename in (
            (GAME_COOP, "BACKGROUND_COOP.png"),
            (GAME_QUICK, "BACKGROUND_QUICK.png"),
            (GAME_MUNCHIES, "BACKGROUND_MUNCHIES.png"),
            (GAME_MULTIBALL_MAYHEM, "BACKGROUND_MAYHEM.png"),
        ):
            mode_bg = pygame.image.load(os.path.join(score_dir, filename)).convert()
            if mode_bg.get_size() != (self.SCREEN_W, self.SCREEN_H):
                scale_fn = (
                    pygame.transform.smoothscale
                    if _smoothscale_supported() else pygame.transform.scale
                )
                mode_bg = scale_fn(mode_bg, (self.SCREEN_W, self.SCREEN_H))
            self.mode_backgrounds[mode_id] = mode_bg

        # Atlatszo, teljes kepernyos mode-art retegek. Betolteskor egyszer
        # Modonkent allithato meretre kicsinyitjuk es feljebb kompozitaljuk
        # oket; futas kozben mar csak a kesz 640x480-as feluleteket kell
        # oldalra blittelni.
        mode_art_dir = os.path.join(score_dir, "MODE_ART")
        self.mode_art = {}
        for mode_id, filename in (
            (GAME_STANDARD, "MODE_ART_STANDARD.png"),
            (GAME_COOP, "MODE_ART_COOP.png"),
            (GAME_QUICK, "MODE_ART_QUICK.png"),
            (GAME_ARCADE, "MODE_ART_ARCADE.png"),
            (GAME_MULTIBALL_MAYHEM, "MODE_ART_MAYHEM.png"),
        ):
            art = pygame.image.load(os.path.join(mode_art_dir, filename)).convert_alpha()
            scale = self.MODE_ART_SCALES.get(mode_id, 0.85)
            target_size = (
                round(self.SCREEN_W * scale),
                round(self.SCREEN_H * scale),
            )
            scale_fn = (
                pygame.transform.smoothscale
                if _smoothscale_supported() else pygame.transform.scale
            )
            art = scale_fn(art, target_size)
            composed = pygame.Surface(
                (self.SCREEN_W, self.SCREEN_H), pygame.SRCALPHA
            )
            art_x = (self.SCREEN_W - target_size[0]) // 2
            art_y = self.MODE_ART_Y_OFFSETS.get(mode_id, -25)
            composed.blit(art, (art_x, art_y))
            self.mode_art[mode_id] = composed

        # Az Arcade almenuben ugyanaz a 640x480-as, atlatszo art-formatum es
        # ugyanaz az oldalra ease-out lapozas fut, mint a fo modvalasztoban.
        for game_id, filename in (
            (ARCADE_MUNCHIES, "MODE_ART_MUNCHIES.png"),
            (ARCADE_PUFF_N_RIFF, "MODE_ART_PUFF_N_RIFF.png"),
        ):
            art = pygame.image.load(os.path.join(mode_art_dir, filename)).convert_alpha()
            scale = self.ARCADE_ART_SCALES[game_id]
            art_y = self.ARCADE_ART_Y_OFFSETS[game_id]
            target_size = (round(self.SCREEN_W * scale), round(self.SCREEN_H * scale))
            scale_fn = (
                pygame.transform.smoothscale
                if _smoothscale_supported() else pygame.transform.scale
            )
            art = scale_fn(art, target_size)
            composed = pygame.Surface((self.SCREEN_W, self.SCREEN_H), pygame.SRCALPHA)
            composed.blit(art, ((self.SCREEN_W - target_size[0]) // 2, art_y))
            self.arcade_art[game_id] = composed

        puff_intro_dir = os.path.join(ASSETS_DIR, "Minigame", "Intro")
        puff_background = pygame.image.load(os.path.join(
            puff_intro_dir, "PUFF_N_RIFF_BGR.png"
        )).convert()
        puff_title_full = pygame.image.load(os.path.join(
            puff_intro_dir, "PUFF_N_RIFF_TITLE.png"
        )).convert_alpha()
        scale_fn = (
            pygame.transform.smoothscale
            if _smoothscale_supported() else pygame.transform.scale
        )
        if puff_background.get_size() != (self.SCREEN_W, self.SCREEN_H):
            puff_background = scale_fn(
                puff_background, (self.SCREEN_W, self.SCREEN_H)
            ).convert()
        if puff_title_full.get_size() != (self.SCREEN_W, self.SCREEN_H):
            puff_title_full = scale_fn(
                puff_title_full, (self.SCREEN_W, self.SCREEN_H)
            ).convert_alpha()
        puff_title_rect = puff_title_full.get_bounding_rect(min_alpha=1)
        if puff_title_rect.width and puff_title_rect.height:
            self.puff_loading_title = puff_title_full.subsurface(
                puff_title_rect
            ).copy().convert_alpha()
            self.puff_loading_title_rect = puff_title_rect
        else:
            self.puff_loading_title = pygame.Surface(
                (1, 1), pygame.SRCALPHA
            ).convert_alpha()
            self.puff_loading_title_rect = pygame.Rect(
                self.SCREEN_W // 2, self.SCREEN_H // 2, 1, 1
            )
        self.puff_loading_background = puff_background

        lobby_background_path = os.path.join(
            ASSETS_DIR, "GuitarHero", "Prototype",
            "LobbyRoomBackground-v2.png",
        )
        lobby_background = pygame.image.load(lobby_background_path).convert()
        if lobby_background.get_size() != (self.SCREEN_W, self.SCREEN_H):
            lobby_background = scale_fn(
                lobby_background, (self.SCREEN_W, self.SCREEN_H)
            ).convert()
        self.harleycaster_lobby_background = lobby_background
        self.harleycaster_results_background = lobby_background.copy()
        self.harleycaster_results_background.fill(
            (130, 125, 130), special_flags=pygame.BLEND_RGB_MULT
        )
        zoom_size = (704, 528)
        zoomed = scale_fn(lobby_background, zoom_size).convert()
        self.harleycaster_lobby_background_zoom = zoomed.subsurface(
            ((zoom_size[0] - self.SCREEN_W) // 2,
             (zoom_size[1] - self.SCREEN_H) // 2,
             self.SCREEN_W, self.SCREEN_H)
        ).copy().convert()
        # A soft enlarged room keeps the name-entry letters readable. Build
        # once at load time; the cabinet only blits this background per frame.
        name_zoom = scale_fn(lobby_background, (832, 624)).convert()
        name_zoom = name_zoom.subsurface((96, 72, 640, 480)).copy()
        tiny_room = scale_fn(name_zoom, (80, 60))
        self.harleycaster_name_entry_background = scale_fn(
            tiny_room, (640, 480)
        ).convert()
        self.harleycaster_name_entry_background.fill(
            (155, 145, 130), special_flags=pygame.BLEND_RGB_MULT
        )
        self._harleycaster_cover_cache.clear()
        self._harleycaster_lobby_panel = pygame.Surface(
            (394, 458), pygame.SRCALPHA
        ).convert_alpha()
        pygame.draw.rect(
            self._harleycaster_lobby_panel, (25, 10, 7, 204),
            self._harleycaster_lobby_panel.get_rect(), border_radius=22,
        )
        pygame.draw.rect(
            self._harleycaster_lobby_panel, (255, 190, 56, 225),
            self._harleycaster_lobby_panel.get_rect(), 3, border_radius=22,
        )
        self._harleycaster_lobby_heading = build_outlined_text_surface(
            self.font_harleycaster_heading, "PUFF 'N' RIFF",
            (255, 201, 69), (58, 12, 13), 3,
        ).convert_alpha()

        stamp_sheet = pygame.image.load(os.path.join(
            ASSETS_DIR, "GuitarHero", "Lobby", "difficulty_stamps.png"
        )).convert_alpha()
        stamp_icons = []
        # Measured transparent gutters on the original 2200x715 sheet.
        # Its outer margins differ from the inner gaps, so width/7 cuts
        # through the paper and carries a sliver of the adjacent stamp.
        stamp_edges = (0, 337, 642, 947, 1252, 1557, 1862, 2200)
        sheet_width, sheet_height = stamp_sheet.get_size()
        for index in range(7):
            left = round(stamp_edges[index] * sheet_width / 2200)
            right = round(stamp_edges[index + 1] * sheet_width / 2200)
            cell = stamp_sheet.subsurface(
                (left, 0, right - left, sheet_height)
            ).copy()
            bounds = cell.get_bounding_rect(min_alpha=8)
            if not bounds.width or not bounds.height:
                stamp_icons.append(pygame.Surface((1, 1), pygame.SRCALPHA))
                continue
            icon = cell.subsurface(bounds).copy()
            scale = min(122 / icon.get_width(), 122 / icon.get_height())
            target_size = (
                max(1, round(icon.get_width() * scale)),
                max(1, round(icon.get_height() * scale)),
            )
            icon = scale_fn(icon, target_size).convert_alpha()
            stamp_icons.append(icon)
        self.harleycaster_difficulty_stamps = tuple(stamp_icons)

        self._puff_loading_title_path = os.path.join(
            ASSETS_DIR, "GuitarHero", "FX", "START.wav"
        )
        self._puff_loading_title_epoch = None
        self._puff_loading_title_sound = None
        self._load_puff_loading_title_sound()
        
        # SUMMARY hatter (auto-belso naplementes kep) - NEM ugyanaz, mint a
        # name entry BGR2-je (az a zold-leveles), konnyu osszekeverni!
        bg2_path = os.path.join(ASSETS_DIR, "BGR3_Scoremode.png")
        bg_raw2 = pygame.image.load(bg2_path).convert()
        self.background2 = pygame.transform.smoothscale(
            bg_raw2, (self.SCREEN_W, self.SCREEN_H)
        )

        bg3_path = os.path.join(ASSETS_DIR, "HiScoreBg.png")
        bg_raw3 = pygame.image.load(bg3_path).convert()
        self.background3 = pygame.transform.smoothscale(
            bg_raw3, (self.SCREEN_W, self.SCREEN_H)
        )

        # --- SCORE kepernyo uj retegei ---
        # A render() rteg-sorrendje: BACKGROUND -> MIDDLE_FRAME -> papirok
        # (inaktiv: baked CigSHADOW; aktiv: Bubik + PL_BOT glow + papir +
        # PL_TOP glow) -> TOP_FRAME -> kiirasok.
        self.score_middle_frame = pygame.image.load(
            os.path.join(score_dir, "MIDDLE_FRAME.png")
        ).convert_alpha()
        self.score_top_frame = pygame.image.load(
            os.path.join(score_dir, "TOP_FRAME.png")
        ).convert_alpha()

        # Per-jatekos papir-texturak (CigP1..4) a regi kozos cigip.jpg helyett.
        # A _build_card_surface skalazza CARD_WIDTH x CARD_HEIGHT-re es rajuk
        # rendereli a szoveget.
        self.cig_papers = {
            n: pygame.image.load(os.path.join(score_dir, f"CigP{n}.png")).convert_alpha()
            for n in range(1, 5)
        }

        scale_fn = pygame.transform.smoothscale if _smoothscale_supported() else pygame.transform.scale
        card_angle = self.CARD_LAYOUT[0]["angle"]

        # Baked blur arnyek (inaktiv jatekosok) - papir-meretre skalazva es a
        # papirral azonos szogre forgatva, egyszer a betolteskor (nincs tobbe
        # futasidoju blur, ami ARM-on amugy is tiltott).
        shadow_raw = pygame.image.load(os.path.join(score_dir, "CigSHADOW.png")).convert_alpha()
        shadow_scaled = scale_fn(shadow_raw, (int(self.CARD_WIDTH * self.SCORE_SHADOW_SCALE),
                                              int(self.CARD_HEIGHT * self.SCORE_SHADOW_SCALE)))
        self.card_shadow = pygame.transform.rotate(shadow_scaled, card_angle)

        # Aktiv-jatekos animaciok (mappankent 60 frame, ~4-8 MB RAM). A
        # glow-kat mar betolteskor a vegleges meretre (papir * SCORE_GLOW_SCALE)
        # skalazzuk ES a papir szogere forgatjuk - futas kozben mar csak egy
        # sima blit megy a kepernyore (nincs per-frame skalazas/forgatas es
        # nincs SRCALPHA-ra kompozitalas, lasd az ARM Bus Error-t). A Bubik
        # allo (nem forog), natif meretben marad.
        glow_size = (int(self.CARD_WIDTH * self.SCORE_GLOW_SCALE[0]),
                     int(self.CARD_HEIGHT * self.SCORE_GLOW_SCALE[1]))

        def _load_score_anim(subparts, scale_to=None, rotate=0):
            d = os.path.join(score_dir, *subparts)
            frames = []
            if os.path.isdir(d):
                for fn in sorted(os.listdir(d)):
                    if not fn.lower().endswith(".png"):
                        continue
                    s = pygame.image.load(os.path.join(d, fn)).convert_alpha()
                    if scale_to:
                        s = scale_fn(s, scale_to)
                    if rotate:
                        s = pygame.transform.rotate(s, rotate)
                    frames.append(s)
            return frames

        self.score_bubik = _load_score_anim(["Active_Anim", "Bubik"])
        self.score_glow_bot = _load_score_anim(["Active_Anim", "Active PL_BOT"], glow_size, card_angle)
        self.score_glow_top = _load_score_anim(["Active_Anim", "Active PL_TOP"], glow_size, card_angle)

        # Inner glow (PL_TOP) atlatszatlansag: a per-pixel alfat egyszer,
        # betolteskor skalazzuk (BLEND_RGBA_MULT az RGB-t valtozatlanul hagyja,
        # csak az alfat szorozza). 255-nel no-op, ezert csak akkor futtatjuk.
        if self.SCORE_GLOW_TOP_OPACITY < 255:
            for frame in self.score_glow_top:
                frame.fill((255, 255, 255, self.SCORE_GLOW_TOP_OPACITY),
                           special_flags=pygame.BLEND_RGBA_MULT)

        # SCORE-hatter fust: ugyanaz a Smoke2 animacio, mint a multiplayer
        # osszegzon, de SCORE_BG_SMOKE_SCALE-re nagyitva es SCORE_BG_SMOKE_OPACITY
        # opacityvel - mindketto egyszer, betolteskor beegetve (futas kozben
        # csak sima blit megy a kepernyore).
        smoke2_dir = os.path.join(ASSETS_DIR, "Smoke2")
        self.score_bg_smoke = []
        if os.path.isdir(smoke2_dir):
            for fn in sorted(os.listdir(smoke2_dir)):
                if not fn.lower().endswith(".png"):
                    continue
                s = pygame.image.load(os.path.join(smoke2_dir, fn)).convert_alpha()
                w, h = s.get_size()
                s = scale_fn(s, (int(w * self.SCORE_BG_SMOKE_SCALE),
                                 int(h * self.SCORE_BG_SMOKE_SCALE)))
                if self.SCORE_BG_SMOKE_OPACITY < 255:
                    s.fill((255, 255, 255, self.SCORE_BG_SMOKE_OPACITY),
                           special_flags=pygame.BLEND_RGBA_MULT)
                self.score_bg_smoke.append(s)

        # --- Party-allapotdeszkak (Joint / Beer) ---
        # A deszkak es az ikonok mar itt, betolteskor kapjak meg a vegleges
        # meretuket es szoguket; futas kozben mar csak kesz feluleteket
        # blittelunk a kepernyore (nincs per-frame skalazas/forgatas - lasd
        # az ARM Bus Error-t a render_special_thanks kommentjeben).
        self.party_boards = {}      # "joint"/"beer" -> [0..3 darabhoz kesz felulet]
        joint_icon = None
        joint_path = self._find_asset(score_dir, "JOINT.png")
        if joint_path:
            raw = pygame.image.load(joint_path).convert_alpha()
            bbox = raw.get_bounding_rect(min_alpha=1)
            if bbox.width and bbox.height:
                raw = raw.subsurface(bbox).copy()   # a nagy atlatszo keret levagasa
            joint_icon = self._prepare_party_icon(raw, scale_fn, self.PARTY_JOINT_SCALE)

        beer_icon = None
        beer_path = self._find_asset(score_dir, "BEER.png")   # meg nincs meg - ha jon, magatol eletre kel
        if beer_path:
            raw = pygame.image.load(beer_path).convert_alpha()
            bbox = raw.get_bounding_rect(min_alpha=1)
            if bbox.width and bbox.height:
                raw = raw.subsurface(bbox).copy()
            beer_icon = self._prepare_party_icon(raw, scale_fn, self.PARTY_BEER_SCALE)

        # Egyetlen deszka-rajz szolgal ki mindket oldalt, tukrozes NELKUL.
        # A rajzon a szeg a bal vegen van, es ez pont jol jon ki: a bal
        # deszkan a szeges veg csuszik a leveles keret ala (nem latszik
        # szeg), a jobb deszkan viszont ugyanaz a veg nez befele, igy ott
        # lathato a szeg.
        plank_path = self._find_asset(score_dir, "PLANK.png")
        if plank_path:
            raw_plank = pygame.image.load(plank_path).convert_alpha()
            pw, ph = raw_plank.get_size()
            target_w = self.PARTY_BOARD_WIDTH
            target_h = self.PARTY_BOARD_HEIGHT or max(1, round(ph * target_w / pw))
            plank = scale_fn(raw_plank, (target_w, target_h))

            for key, label, icon, angle, content_x, gap in (
                ("joint", "Joint:", joint_icon, self.PARTY_BOARD_ANGLE,
                 self.PARTY_JOINT_CONTENT_X, self.PARTY_JOINT_GAP),
                ("beer", "Beer:", beer_icon, -self.PARTY_BOARD_ANGLE,
                 self.PARTY_BEER_CONTENT_X, self.PARTY_BEER_GAP),
            ):
                self.party_boards[key] = [
                    self._build_party_board(plank, label, icon, count, content_x, gap, angle)
                    for count in range(4)
                ]

        # Love Pack ajandekdoboz (a party-deszkak helyett jelenik meg)
        self.love_pack_img = None
        lp_path = self._find_asset(score_dir, "LP_Gift_Box_Love_Pack_v02.png")
        if lp_path:
            raw = pygame.image.load(lp_path).convert_alpha()
            bbox = raw.get_bounding_rect(min_alpha=1)
            if bbox.width and bbox.height:
                raw = raw.subsurface(bbox).copy()
            lw, lh = raw.get_size()
            target_w = self.LOVE_PACK_WIDTH
            self.love_pack_img = scale_fn(
                raw, (target_w, max(1, round(lh * target_w / lw)))
            )

        # TOP3 levél ikon - a TrophyStar.png egy szürkeárnyalatos levél,
        # amit itt színezünk arany/ezüst/bronzra (multiply blend), ahogy
        # a referencia képen is utólag lett színezve.
        leaf_path = os.path.join(ASSETS_DIR, "TrophyStar.png")
        leaf_raw = pygame.image.load(leaf_path).convert_alpha()
        if _smoothscale_supported():
            leaf_base = pygame.transform.smoothscale(
                leaf_raw, (self.HISCORE_LEAF_SIZE, self.HISCORE_LEAF_SIZE)
            )
        else:
            leaf_base = pygame.transform.scale(
                leaf_raw, (self.HISCORE_LEAF_SIZE, self.HISCORE_LEAF_SIZE)
            )
        self.leaf_gold = self._tint_surface(leaf_base, self.HISCORE_GOLD)
        self.leaf_silver = self._tint_surface(leaf_base, self.HISCORE_SILVER)
        self.leaf_bronze = self._tint_surface(leaf_base, self.HISCORE_BRONZE)

        # Egy nagy, félig áttetsző, zöld keretes panel az egész
        # HIGHSCORES táblázat mögé - csak egyszer épül fel, utána cache-elve
        # blit-eljük rá a háttérre minden render_highscore() hívásnál.
        self.hiscore_panel = self._build_hiscore_panel()

        # --- NAME ENTRY assetek ---
        name_bg_path = os.path.join(ASSETS_DIR, "hiscorebg_nameentry.png")
        name_bg_raw = pygame.image.load(name_bg_path).convert()
        self.name_entry_bg = pygame.transform.smoothscale(
            name_bg_raw, (self.SCREEN_W, self.SCREEN_H)
        )

        # --- PRESS_START hatter ---
        # A "summary_bg" nev tortenelmi: a SUMMARY mar a BGR3_Scoremode.png-t
        # hasznalja (self.background2), a FINAL_SCORES pedig a sajat
        # multiplay_sum_bg.png-jet - ezt a kepet mar csak a PRESS_START keri.
        summary_bg_path = os.path.join(ASSETS_DIR, "bg640.png")
        summary_bg_raw = pygame.image.load(summary_bg_path).convert()
        self.summary_bg = pygame.transform.smoothscale(
            summary_bg_raw, (self.SCREEN_W, self.SCREEN_H)
        )

        # --- MULTIPLAYER FINAL_SCORES assetek ---
        # Kulon BG + frame reteg (Cheech & Chong leveles keret). Mindketto
        # mar pontosan 640x480, ezert NINCS skalazas. A frame kozepe
        # atlatszo (alpha=0), igy a pontszamok atlatszanak alatta; a
        # tuzijatek-particle-ok viszont a frame FOLE kerulnek (lasd
        # render_final_scores reteg-sorrend).
        final_bg_path = os.path.join(ASSETS_DIR, "multiplay_sum_bg.png")
        self.final_scores_bg = pygame.image.load(final_bg_path).convert()
        final_frame_path = os.path.join(ASSETS_DIR, "multiplay_sum_frame.png")
        self.final_scores_frame = pygame.image.load(final_frame_path).convert_alpha()

        # Fust-animaciok frame-jei (lasd SMOKE_LAYERS; mappankent 59 db
        # 103x181 PNG, ~4 MB RAM RGBA-ban). A fajlnevek 5 jegyre
        # nullazottak, ezert a sima sorted() a helyes sorrendet adja.
        # convert_alpha() csak itt, a betolteskor - futas kozben mar csak
        # egy sima blit megy a kepernyore (nincs skalazas es nincs
        # SRCALPHA-ra kompozitalas, lasd az ARM Bus Error-t a
        # render_special_thanks kommentjeben).
        # Eredmeny: (frame-lista, pozicio) parok listaja.
        self.smoke_layers = []
        for dir_name, pos in self.SMOKE_LAYERS:
            smoke_dir = os.path.join(ASSETS_DIR, dir_name)
            if not os.path.isdir(smoke_dir):
                continue
            frames = [
                pygame.image.load(os.path.join(smoke_dir, fn)).convert_alpha()
                for fn in sorted(os.listdir(smoke_dir))
                if fn.lower().endswith(".png")
            ]
            if frames:
                self.smoke_layers.append((frames, pos))

        # --- LOGO assetek ---
        logo_path = os.path.join(ASSETS_DIR, "introscr.png")
        self.logo_img = pygame.image.load(logo_path).convert_alpha()
        self.logo_bg_frames = self._build_logo_bg_frames()

        # --- BEAT THIS SCORE assetek ---
        # beatstate1.png (alap allapot) es beatstate2.png (megfeszult
        # "flicker" allapot) - ugyanaz a ket ures doboz (szam + jatekosnev)
        # mindketton, a cim (beattitle.png) kulon, atlatszo reteg -
        # kozpontba rakva, pulzalva (lasd render_beat_score). A keret
        # ugyanaz a Thanksframe.png vignette, mint a Special Thanks
        # kepernyon (mar be van toltve self.thx_vignette-kent).
        beat_bg_path = os.path.join(ASSETS_DIR, "beatstate1.png")
        self.beat_score_bg = pygame.image.load(beat_bg_path).convert()

        beat_bg2_path = os.path.join(ASSETS_DIR, "beatstate2.png")
        self.beat_score_bg2 = pygame.image.load(beat_bg2_path).convert()

        beat_title_path = os.path.join(ASSETS_DIR, "beattitle.png")
        self.beat_title_img = pygame.image.load(beat_title_path).convert_alpha()

        arrow_path = os.path.join(ASSETS_DIR, "arrow.png")
        arrow_raw = pygame.image.load(arrow_path).convert_alpha()
        scale_fn = pygame.transform.smoothscale if _smoothscale_supported() else pygame.transform.scale
        # arrow.png alapból balra mutat
        self.name_arrow_left = scale_fn(arrow_raw, (self.NAME_ARROW_SIZE, self.NAME_ARROW_SIZE))
        self.name_arrow_right = pygame.transform.flip(self.name_arrow_left, True, False)

        # Zöld "kurzor" nyíl a betű alá - ugyanaz az arrow.png, felfelé
        # forgatva (rotate -90) és zöldre tintelve.
        caret_base = scale_fn(arrow_raw, (self.NAME_CARET_SIZE, self.NAME_CARET_SIZE))
        caret_up = pygame.transform.rotate(caret_base, -90)
        self.name_caret = self._tint_surface(caret_up, self.NAME_CARET_COLOR)

        # --- SPECIAL THANKS assetek ---
        thx_bg_path = os.path.join(ASSETS_DIR, "THX_Scr", "ThanksBgr.png")
        thx_bg_raw = pygame.image.load(thx_bg_path).convert()
        self.thx_background = pygame.transform.smoothscale(
            thx_bg_raw, (self.SCREEN_W, self.SCREEN_H)
        )

        # Thanksframe.png: fekete kep, VALTOZO ALFAVAL (a kozepen atlatszo,
        # a szelek fele egyre atlatszatlanabb fekete) - legfelul kerul ra
        # sima alfa-kompozitalassal, hogy besotetitse a kepernyo szeleit
        # (a hatteret ES a szoveget is), a kozep valtozatlan marad.
        thx_frame_path = os.path.join(ASSETS_DIR, "THX_Scr", "Thanksframe.png")
        thx_frame_raw = pygame.image.load(thx_frame_path).convert_alpha()
        scale_fn = pygame.transform.smoothscale if _smoothscale_supported() else pygame.transform.scale
        self.thx_vignette = scale_fn(thx_frame_raw, (self.SCREEN_W, self.SCREEN_H))

    def _build_hiscore_panel(self):
        x, y, w, h = self.HISCORE_PANEL_RECT
        panel = pygame.Surface((w, h), pygame.SRCALPHA)

        fill_color = (*self.HISCORE_PANEL_FILL_COLOR, self.HISCORE_PANEL_FILL_ALPHA)
        pygame.draw.rect(
            panel, fill_color, panel.get_rect(),
            border_radius=self.HISCORE_PANEL_RADIUS
        )
        pygame.draw.rect(
            panel, (*self.HISCORE_PANEL_BORDER_COLOR, 255), panel.get_rect(),
            width=self.HISCORE_PANEL_BORDER_WIDTH, border_radius=self.HISCORE_PANEL_RADIUS
        )
        return panel

    def _build_logo_bg_frames(self):
        """Elore legenerall LOGO_BG_FRAME_COUNT db teljes kepernyos
        "pszichedelikus" hatteret: mindegyik egy kis (LOGO_BG_GRID_W x
        LOGO_BG_GRID_H) racson szamolt HSV szinatmenet, amit felskalazunk
        640x480-ra. A racs atlojan vegigfuto szin-eltolas (LOGO_BG_HUE_SPREAD)
        ad neki teruleti valtozatossagot, a kepkockak kozotti alap-szinarnyalat
        pedig egyenletesen fedi le a teljes szinkort, hogy a ciklus zokkeno-
        mentesen visszaerjen az elejere."""
        gw, gh = self.LOGO_BG_GRID_W, self.LOGO_BG_GRID_H
        scale_fn = pygame.transform.smoothscale if _smoothscale_supported() else pygame.transform.scale
        frames = []
        for i in range(self.LOGO_BG_FRAME_COUNT):
            base_hue = i / self.LOGO_BG_FRAME_COUNT
            small = pygame.Surface((gw, gh))
            for gy in range(gh):
                for gx in range(gw):
                    hue = (base_hue + (gx + gy) / (gw + gh) * self.LOGO_BG_HUE_SPREAD) % 1.0
                    r, g, b = colorsys.hsv_to_rgb(hue, self.LOGO_BG_SATURATION, self.LOGO_BG_VALUE)
                    small.set_at((gx, gy), (int(r * 255), int(g * 255), int(b * 255)))
            frames.append(scale_fn(small, (self.SCREEN_W, self.SCREEN_H)))
        return frames

    @staticmethod
    def _tint_surface(source_surface, color):
        """Egy szürkeárnyalatos (fehér-szürke) surface-t adott színűre tintel
        (BLEND_RGBA_MULT), az alpha csatorna és az árnyalás megmarad."""
        tinted = source_surface.copy()
        tinted.fill((color[0], color[1], color[2], 255), special_flags=pygame.BLEND_RGBA_MULT)
        return tinted

    @staticmethod
    def _cosine_pulse_scale(period_sec, min_scale, max_scale):
        """Lelegzesszeru fel-le pulzalo scale-erek: period_sec alatt egy
        teljes kor, max_scale-rol indul, period_sec/2-nel eri el a
        min_scale-t, majd vissza. Ugyanaz a keplet, mint a PRESS_START
        kepernyon (lasd PRESS_START_PULSE_* konstansok)."""
        phase = (time.time() % period_sec) / period_sec
        mid = (max_scale + min_scale) / 2
        half_range = (max_scale - min_scale) / 2
        return mid + half_range * math.cos(phase * 2 * math.pi)

    def _blit_scaled_centered(self, surface, center, scale):
        """Egy surface-t adott scale-lel (kozeppont megtartasaval) rajzol ki."""
        if scale != 1.0:
            w = max(1, int(surface.get_width() * scale))
            h = max(1, int(surface.get_height() * scale))
            scale_fn = pygame.transform.smoothscale if _smoothscale_supported() else pygame.transform.scale
            surface = scale_fn(surface, (w, h))
        self.screen.blit(surface, surface.get_rect(center=center))

    def _apply_particle_multipliers(self, count, speed_range, lifetime_range, size_range, gravity=260.0):
        """A szerviz menu Particle szerkesztojeben beallitott globalis
        szorzokat alkalmazza egy ParticleBurst parametereire - minden
        reszecske-effekt (SUMMARY/FINAL_SCORES/BEAT_SCORE/elonezeti) ezen
        keresztul megy, hogy egy helyen legyen hangolhato az intenzitas."""
        m = self.particle_settings.values
        scaled_count = max(1, int(round(count * m["count_mult"])))
        scaled_speed = (speed_range[0] * m["speed_mult"], speed_range[1] * m["speed_mult"])
        scaled_lifetime = (lifetime_range[0] * m["lifetime_mult"], lifetime_range[1] * m["lifetime_mult"])
        scaled_size = (size_range[0] * m["size_mult"], size_range[1] * m["size_mult"])
        scaled_gravity = gravity * m["gravity_mult"]
        return scaled_count, scaled_speed, scaled_lifetime, scaled_size, scaled_gravity

    def release_display(self):
        if not self.active:
            return
        # A GL eroforrasok a context-tel egyutt szunnek meg; csak eldobjuk.
        self._presenter = None
        pygame.display.quit()
        pygame.quit()
        self.active = False
        self._blank_console_fb()

    def _blank_console_fb(self):
        """A konzol-framebuffer feketere torlese: a pygame elengedese utan
        a kernel-konzol veszi at a kepet, es amit utoljara rarajzoltak
        (pl. a boot-splash kepe!), az villanna be a video elott. Csak
        Linuxon ertelmes; barmilyen hiba eseten csendben tovabbmegyunk."""
        if not sys.platform.startswith("linux"):
            return
        try:
            with open("/dev/fb0", "wb") as fb:
                # 640x480 @ 32bpp = ~1.2 MB; irunk bloventobbet, az ENOSPC
                # jelzi a vegat - pont ezt akarjuk (teljesen feketere irva)
                chunk = b"\x00" * 65536
                for _ in range(64):
                    fb.write(chunk)
        except OSError:
            pass

    @staticmethod
    def _find_asset(directory, filename):
        """Fajl keresese kis/nagybetu-fuggetlenul.

        A Pi (Linux) megkulonbozteti a kis- es nagybetut, a Windows nem -
        egy "beer.png" nevu rajz igy a fejlesztogepen mukodik, a gepben
        viszont csendben eltunne. Ezert nem a pontos nevre hagyatkozunk.
        """
        path = os.path.join(directory, filename)
        if os.path.isfile(path):
            return path
        if not os.path.isdir(directory):
            return None
        target = filename.casefold()
        for entry in os.listdir(directory):
            if entry.casefold() == target:
                return os.path.join(directory, entry)
        return None

    def _prepare_party_icon(self, raw, scale_fn, scale):
        """Egy joint/soruveg ikon vegleges merete es dolese, egyszer.

        A `scale` a RAJZ sajat (atlatszo kerettol megtisztitott) meretehez
        kepest ertendo: 1.0 = eredeti meret, 1.5 = masfelszeres.
        """
        w, h = raw.get_size()
        target = (max(1, round(w * scale)), max(1, round(h * scale)))
        icon = scale_fn(raw, target)
        if self.PARTY_ICON_ANGLE:
            icon = pygame.transform.rotate(icon, self.PARTY_ICON_ANGLE)
        return icon

    def _build_party_board(self, plank, label, icon, count, content_x, gap, angle):
        """A deszka darabjait keszti elo: (felulet, kozeppont-eltolas) parok.

        NEM komponal koztes feluletre! A deszka ~366px szeles, es a
        forgatas utan ~369x85 - ekkora SRCALPHA-ra SRCALPHA-t blittelni
        Bus Error-t dob az ARM-on (a Pi 3B+ ezzel crash-loopolt). Ezert
        minden darabot kulon forgatunk el, es rajzolaskor egyenkent
        mennek KOZVETLENUL a kepernyore - ez a bevalt biztonsagos minta.

        A darabonkenti forgatas ugyanoda teszi oket, mintha az egesz
        deszkat forgattuk volna: egy kozepponthoz kepesti (ux, uy)
        eltolas theta-val (oramutato ellen) forgatva
        (ux*cos+uy*sin, -ux*sin+uy*cos) lesz.

        Visszaad: (darabok, befoglalo_teglalap) - utobbi a kozepponthoz
        kepest, hogy a leveles keretet pontosan vissza lehessen huzni ra.
        """
        plank_w, plank_h = plank.get_size()
        # A sav magasabb a deszkanal, hogy a jointok/uvegek RALOGHASSANAK
        # a deszka szelere - a referencian is igy ulnek rajta.
        icon_h = icon.get_height() if (count and icon is not None) else 0
        board_h = max(plank_h, icon_h + 2 * self.PARTY_ICON_OVERHANG)
        cx, cy = plank_w / 2.0, board_h / 2.0
        mid_y = board_h // 2

        # Darabok a forgatas ELOTTI deszka-koordinatakban, kozepponttal.
        label_surf = self.font_party.render(label, True, self.PARTY_LABEL_COLOR)
        label_w = label_surf.get_width()
        flat = [
            (plank, (plank_w / 2.0, float(mid_y))),
            (label_surf, (content_x + label_w / 2.0, float(mid_y))),
        ]

        if count and icon is not None:
            icon_w = icon.get_width()
            start_x = content_x + label_w + 6
            step = icon_w + gap
            # Ha a deszka vegen kifutna, jobban egymasra csusztatjuk az
            # ikonokat ahelyett, hogy lelognanak a fatol.
            if count > 1:
                room = (plank_w - start_x) - icon_w
                if room > 0:
                    step = min(step, max(6, room / (count - 1)))
            for i in range(count):
                x = start_x + i * step
                flat.append((icon, (x + icon_w / 2.0, float(mid_y))))

        theta = math.radians(angle)
        cos_t, sin_t = math.cos(theta), math.sin(theta)
        pieces = []
        bounds = None
        for surf, (ux, uy) in flat:
            rot = pygame.transform.rotate(surf, angle)
            dx = (ux - cx) * cos_t + (uy - cy) * sin_t
            dy = -(ux - cx) * sin_t + (uy - cy) * cos_t
            pieces.append((rot, (dx, dy)))
            r = rot.get_rect(center=(int(round(dx)), int(round(dy))))
            bounds = r if bounds is None else bounds.union(r)

        return pieces, (bounds if bounds is not None else pygame.Rect(0, 0, 0, 0))

    def _party_board_offset(self, key, visible, now):
        """0.0 = teljesen bent, 1.0 = teljesen kint (a kepernyon kivul).

        Ugyanaz a logika, mint a jatekos-papiroknal: allapotvaltaskor indul
        egy ease-out csuszas, kozben barmikor visszafordulhat.
        """
        state = self._party_board_anim.get(key)
        if state is None or state["visible"] != visible:
            # Az aktualis pozicioból indulunk, hogy iranyvaltaskor ne ugorjon.
            current = self._party_board_offset(key, not visible, now) if state else (0.0 if visible else 1.0)
            state = {"visible": visible, "start": now, "from": current}
            self._party_board_anim[key] = state

        target = 0.0 if visible else 1.0
        elapsed = now - state["start"]
        if elapsed >= self.PARTY_BOARD_SLIDE_SEC:
            return target
        t = ease_out_cubic(elapsed / self.PARTY_BOARD_SLIDE_SEC)
        return state["from"] + (target - state["from"]) * t

    def _draw_party_boards(self, state):
        """A ket allapotdeszka kirajzolasa a becsuszas-animacioval."""
        if not self.party_boards:
            return
        party = state.party_progress.get(state.current_player, {})
        now = time.time()

        # Teljes a keszlet? Ilyenkor a ket deszka kicsuszik, es helyette a
        # Love Pack jelenik meg. A szamlalokat nezzuk (nem csak az
        # ufo_tier-t), hogy a billentyus mock-kal is kiprobalhato legyen.
        love_pack = (
            (party.get("beers", 0) >= 3 and party.get("joints", 0) >= 3)
            or party.get("ufo_tier", 0) == 4
        )
        if love_pack:
            if self._love_pack_since is None:
                self._love_pack_since = now
        else:
            self._love_pack_since = None

        for key, count_key, start_x, end_x, y in (
            ("joint", "joints", self.PARTY_JOINT_START_X, self.PARTY_JOINT_END_X, self.PARTY_JOINT_Y),
            ("beer", "beers", self.PARTY_BEER_START_X, self.PARTY_BEER_END_X, self.PARTY_BEER_Y),
        ):
            boards = self.party_boards.get(key)
            if not boards:
                continue
            count = max(0, min(3, int(party.get(count_key, 0))))
            offset = self._party_board_offset(key, count > 0 and not love_pack, now)
            if offset >= 1.0:
                continue                      # teljesen kint, nincs mit rajzolni
            pieces, bounds = boards[count]
            # 0.0 = bent (END_X), 1.0 = kint (START_X) - a ketto kozott
            # interpolalunk, igy a csuszas mindket vegpontja allithato.
            x = end_x + (start_x - end_x) * offset
            for surf, (dx, dy) in pieces:
                self.screen.blit(surf, surf.get_rect(center=(int(round(x + dx)), int(round(y + dy)))))
            rect = bounds.move(int(round(x)), int(round(y)))

            # A deszka a TOP_FRAME (felhok) UTAN rajzolodik, hogy azokra
            # ratakarjon - viszont a leveles keretnek tovabbra is a deszka
            # FOLOTT kell lennie. Ezert a keretbol pontosan a deszka
            # teruletet huzzuk vissza ra: a felhoket takarja a deszka, a
            # deszkat pedig a levelek, es a papirokhoz nem nyulunk hozza.
            clip = rect.clip(self.screen.get_rect())
            if clip.width and clip.height:
                self.screen.blit(self.score_middle_frame, clip, clip)

        self._draw_love_pack(now)

    def _draw_hurry_up(self, state):
        """Hurry Up alatt lukteto "2X" es alatta a hatralevo ido.

        Ugyanoda kerul, ahova a Love Pack doboz is - a ket felho koze -, mert
        a ketto sosem aktiv egyszerre: a Hurry Up alatt nem lehet jointot
        sodorni. Az idot a firmware kezdo ertekebol szamoljuk vissza.
        """
        remaining = getattr(state, "hurry_up_until", 0.0) - time.time()
        if remaining <= 0:
            return

        scale = self._cosine_pulse_scale(
            self.HURRY_PULSE_PERIOD_SEC,
            self.HURRY_PULSE_MIN_SCALE,
            self.HURRY_PULSE_MAX_SCALE,
        )
        label = build_outlined_text_surface(
            self.font_hurry_2x, "2X", self.HURRY_2X_COLOR, self.COLOR_TEXT_OUTLINE, 3
        )
        self._blit_scaled_centered(label, self.HURRY_2X_CENTER, scale)

        # A visszaszamlalo nem luktet - azt olvasni kell, nem unnepelni.
        time_surf = build_outlined_text_surface(
            self.font_hurry_time, str(int(remaining) + 1),
            self.HURRY_TIME_COLOR, self.COLOR_TEXT_OUTLINE, 2,
        )
        self.screen.blit(time_surf, time_surf.get_rect(center=self.HURRY_TIME_CENTER))

    def _draw_love_pack(self, now):
        """A Love Pack doboz: 0-rol felnagyodik, aztan lassan lelegzik.

        A per-frame skalazas a guarded _blit_scaled_centered-en megy (ARM-on
        sima scale, PC-n smoothscale) - ugyanaz a minta, mint a PRESS_START
        es a FINAL_SCORES gyoztes-pulzalasa.
        """
        if self.love_pack_img is None or self._love_pack_since is None:
            return
        elapsed = now - self._love_pack_since
        if elapsed < self.LOVE_PACK_GROW_SEC:
            scale = ease_out_cubic(elapsed / self.LOVE_PACK_GROW_SEC)
        else:
            scale = self._cosine_pulse_scale(
                self.LOVE_PACK_PULSE_PERIOD_SEC,
                self.LOVE_PACK_PULSE_MIN_SCALE,
                self.LOVE_PACK_PULSE_MAX_SCALE,
            )
        if scale <= 0.01:
            return
        self._blit_scaled_centered(self.love_pack_img, self.LOVE_PACK_CENTER, scale)

    def _build_card_surface(self, player_num, state):
        # Per-jatekos papir-textura (CigP1..4). A papir mar tartalmazza a sajat
        # alakjat (atlatszo szelekkel), ezert csak meretre skalazzuk.
        paper_raw = self.cig_papers.get(player_num, self.cig_papers[1])
        scale_fn = pygame.transform.smoothscale if _smoothscale_supported() else pygame.transform.scale
        card = pygame.Surface((self.CARD_WIDTH, self.CARD_HEIGHT), pygame.SRCALPHA)
        card.blit(scale_fn(paper_raw, (self.CARD_WIDTH, self.CARD_HEIGHT)), (0, 0))

        is_active = (player_num == state.current_player)
        text_color = self.COLOR_ACTIVE if is_active else self.COLOR_INACTIVE

        # Szövegek belső eltolása a kártyán belül (szintén skálázva)
        name_surf = self.font_card_name.render(f"Player {player_num}", True, text_color)
        card.blit(name_surf, (110, 3)) # PLAYER X

        score_surf = self.font_card_score.render(
            f"{state.players[player_num]:,}", True, text_color
        )
        card.blit(score_surf, (55, 28)) # SCORE X

        return card

    def _get_cached_card_surface(self, player_num, state):
        cache_key = (state.players[player_num], player_num == state.current_player)
        if self._card_cache_key[player_num] != cache_key:
            self._card_cache[player_num] = self._build_card_surface(player_num, state)
            self._card_cache_key[player_num] = cache_key
        return self._card_cache[player_num]

    def get_bounce_scale(self, t):
        """Egy egyszerű 'overshoot' (bounce) animáció."""
        # 0.0 -> 1.0 közötti érték, t = idő (0-1)
        # Ez egy sima back-out easing
        if t >= 1.0: return 1.0
        return 1.0 + 0.3 * math.sin(t * math.pi) * (1.0 - t)

    def _draw_animated(self, surface, center, start_time, elapsed):
        """
        Kirajzolja az elemet lassan induló (ease-in) animációval.
        start_time: mikor kell elindulnia ennek az elemnek (0.0, 1.0, 2.0...)
        """
        duration = 0.6 # Animáció hossza
        t = (elapsed - start_time) / duration
        
        # Ha még nem jött el az idő, ne rajzoljunk semmit
        if t < 0:
            return 
            
        # Clamp t 0 és 1 közé
        t = min(1.0, t)
        
        # Ease-in: t * t * t (gyorsuló hatás)
        scale = t * t * t
        
        # Rajzolás
        w = max(1, int(surface.get_width() * scale))
        h = max(1, int(surface.get_height() * scale))
        if _smoothscale_supported():
            scaled = pygame.transform.smoothscale(surface, (w, h))
        else:
            scaled = pygame.transform.scale(surface, (w, h))
        rect = scaled.get_rect(center=center)
        self.screen.blit(scaled, rect)

    # Score Screen Rendering
    def render(self, state):
        if not self.active:
            return

        player_select_mode = self._player_select_mode_id
        is_player_select = player_select_mode is not None
        self.card_animator.set_active_count(state.active_player_count)

        # 1. BG reteg
        background_mode = (
            player_select_mode
            if is_player_select
            else getattr(state, "running_game_mode", GAME_STANDARD)
        )
        # A Co-op szinezett hattere csak a valasztas visszajelzese. Startkor
        # ugyanazon az 1.2 mp-es crossfade motoron ter vissza a normal score
        # hatterre; a tobbi mod jatek-hattere egyelore valtozatlan marad.
        if not is_player_select:
            background_mode = self._gameplay_background_mode(background_mode)
        self._draw_mode_background(background_mode)

        # 1b. Fust a hatter fole (a BG reteg resze), a MIDDLE_FRAME ala.
        # Idoalapu, ugyanaz a loop-tempo, mint a tobbi score-animacio.
        if self.score_bg_smoke:
            smoke_idx = int(time.time() * self.SCORE_ANIM_FPS) % len(self.score_bg_smoke)
            frame = self.score_bg_smoke[smoke_idx]
            self.screen.blit(frame, frame.get_rect(center=self.SCORE_BG_SMOKE_CENTER))

        # 1c. Player Select mode-art. Csak valasztas kozben latszik; a futó
        # SCORE-kepernyon tovabbra is a pontszam marad kozepen.
        confirmation_elapsed = None
        if (
            is_player_select
            and getattr(state, "mode_confirm_active", False)
            and getattr(state, "mode_confirm_mode", None) == player_select_mode
        ):
            confirmation_elapsed = (
                time.monotonic() - state.mode_confirm_started_at
            )
        arcade_visual_active = (
            is_player_select
            and player_select_mode == GAME_ARCADE
            and (
                getattr(state, "arcade_menu_active", False)
                or getattr(state, "arcade_transition_kind", None) in ("enter", "exit")
            )
        )
        selected_mode_art = None
        if is_player_select:
            selected_mode_art = (
                self._draw_arcade_art(state, confirmation_elapsed)
                if arcade_visual_active
                else self._draw_mode_art(player_select_mode, confirmation_elapsed)
            )

        # 2. MIDDLE_FRAME (leveles keret a papirok mogott)
        self.screen.blit(self.score_middle_frame, (0, 0))

        # 3. Papirok jatekosonkent. Inaktivnal baked CigSHADOW (par px eltolva),
        # aktivnal a harom animalt glow-reteg: Bubik (buborek) -> outer glow
        # (PL_BOT) -> papir -> inner glow (PL_TOP). Kozos, idoalapu frame-index,
        # hogy egy esetleges FPS-ingadozas ne valtoztassa a loop tempot es a
        # retegek szinkronban maradjanak.
        anim_idx = int(time.time() * self.SCORE_ANIM_FPS)
        for player_num, layout in zip(self.players_order(), self.CARD_LAYOUT):
            slot = player_num
            if not self.card_animator.is_slot_relevant(slot):
                continue

            card = self._get_cached_card_surface(player_num, state)
            rotated = pygame.transform.rotate(card, layout["angle"])

            offset_anim = self.card_animator.get_offset_y(slot)
            pos_x, pos_y = layout["pos"]

            # Átlós mozgás: Y nő (+), X csökken (-). KEREKITUNK (nem a pygame
            # levagasara bizzuk): a becsuszas vegen az offset egy pici pozitiv
            # szam (pl. 0.00004), amitol pos_x - offset = 7.99996 a levagas
            # miatt 7-re esne, majd az utolso frame-en 0 offsettel visszaugrana
            # 8-ra - ez volt az "1 pixel jobbra" ugras. A round() ezt megszunteti.
            actual_x = round(pos_x - offset_anim)
            actual_y = round(pos_y + offset_anim)

            # A forgatott papir kozeppontja - a glow/bubik/arnyek ehhez igazodik
            paper_center = (actual_x + rotated.get_width() / 2,
                            actual_y + rotated.get_height() / 2)

            if player_num == state.current_player:
                # Aktiv jatekos: animalt glow-stack a papir korul
                if self.score_bubik:
                    frame = self.score_bubik[anim_idx % len(self.score_bubik)]
                    bubik_center = (paper_center[0] + self.SCORE_BUBIK_OFFSET[0],
                                    paper_center[1] + self.SCORE_BUBIK_OFFSET[1])
                    self.screen.blit(frame, frame.get_rect(center=bubik_center))
                if self.score_glow_bot:
                    frame = self.score_glow_bot[anim_idx % len(self.score_glow_bot)]
                    glow_bot_center = (paper_center[0] + self.SCORE_GLOW_BOT_OFFSET[0],
                                       paper_center[1] + self.SCORE_GLOW_BOT_OFFSET[1])
                    self.screen.blit(frame, frame.get_rect(center=glow_bot_center))
                self.screen.blit(rotated, (actual_x, actual_y))
                if self.score_glow_top:
                    frame = self.score_glow_top[anim_idx % len(self.score_glow_top)]
                    glow_top_center = (paper_center[0] + self.SCORE_GLOW_TOP_OFFSET[0],
                                       paper_center[1] + self.SCORE_GLOW_TOP_OFFSET[1])
                    self.screen.blit(frame, frame.get_rect(center=glow_top_center))
            else:
                # Inaktiv jatekos: baked blur arnyek a papir alatt, par px eltolva
                shadow_center = (paper_center[0] + self.SCORE_SHADOW_OFFSET[0],
                                 paper_center[1] + self.SCORE_SHADOW_OFFSET[1])
                self.screen.blit(self.card_shadow, self.card_shadow.get_rect(center=shadow_center))
                self.screen.blit(rotated, (actual_x, actual_y))

        # 4. TOP_FRAME (felhok + also levelek) - a papirok folott
        self.screen.blit(self.score_top_frame, (0, 0))

        # 4b. Party-allapotdeszkak - a felho-reteg FOLE, hogy rajuk takarjanak
        # ott, ahol a felhok alja beleer a deszkak savjaba.
        if not is_player_select:
            self._draw_party_boards(state)

        # 5. Kiirasok legfelul, a TOP_FRAME felhoire / a keret fole
        # "Ball: X" felirat a bal felhoben
        if self._ball_label_cache_key != state.current_ball:
            self._ball_label_cache = self.font_label.render(
                f"Ball: {state.current_ball}", True, self.COLOR_ACTIVE
            )
            self._ball_label_cache_key = state.current_ball
        ball_rect = self._ball_label_cache.get_rect(center=(135, 90))
        self.screen.blit(self._ball_label_cache, ball_rect)

        # Az eredeti jobb felho minden allapotban az aktualis jatekost
        # mutatja. A valasztott letszamot az alul becsuszo papirok jelzik.
        displayed_player = state.current_player
        if self._active_player_cache_key != displayed_player:
            self._active_player_cache = self.font_active_player.render(
                f"Player: {displayed_player}", True, self.COLOR_ACTIVE
            )
            self._active_player_cache_key = displayed_player
        active_player_rect = self._active_player_cache.get_rect(center=(515, 90))
        self.screen.blit(self._active_player_cache, active_player_rect)

        # Középen jatek kozben a pontszam latszik. Player Select alatt az
        # atlatszo mode-art veszi at a helyet; ha hianyzik, szoveges fallback
        # marad, kulon menu vagy panel nelkul.
        main_score_value = state.players[state.current_player]
        has_mode_art = selected_mode_art is not None
        center_cache_key = (
            ("mode", player_select_mode)
            if is_player_select else ("score", main_score_value)
        )
        if (not has_mode_art and self._main_score_cache_key != center_cache_key):
            center_text = (
                GAME_MODE_NAMES[player_select_mode]
                if is_player_select else f"{main_score_value:,}"
            )
            self._main_score_cache = build_outlined_text_surface(
                self.font_mode_selected if is_player_select else self.font_score_big,
                center_text,
                (255, 205, 45) if is_player_select else self.COLOR_TEXT,
                self.COLOR_TEXT_OUTLINE,
                outline_width=3,
            )
            self._main_score_cache_key = center_cache_key

        # Score-watchdog: ha valtozott a pontszam (nem az elso rendernel),
        # inditsuk/hosszabbitsuk a luktetest. A luktetes fazisat a SOROZAT
        # KEZDETEHEZ kotjuk (nem abszolut idohoz), igy a hullam mindig 100%-rol
        # indul es minden ciklus vegen visszaer 100%-ra.
        now = time.time()
        if (not is_player_select
                and self._score_pulse_prev_value is not None
                and main_score_value != self._score_pulse_prev_value):
            if self._score_pulse_start is None:
                self._score_pulse_start = now
            self._score_pulse_until = now + self.SCORE_PULSE_DURATION_SEC
        if not is_player_select:
            self._score_pulse_prev_value = main_score_value

        # KÉZI FINOMHANGOLÁS:
        # Ha balra/jobbra akarod tolni: változtasd a 0-t (pl. +20 vagy -20)
        # Ha feljebb/lejjebb akarod tolni: változtasd a -40-et
        korrekcio_x = 0
        korrekcio_y = 15

        center_x = (self.SCREEN_W // 2) + korrekcio_x
        center_y = (self.SCREEN_H // 2) + korrekcio_y

        # Luktetes: 0.5s-enkent (masodpercenkent 2x) egy teljes 100% -> 110% ->
        # 100% ciklus. NEM az idozitonel vagjuk el, hanem a kovetkezo ciklus-
        # hatarnal, ahol a meret pont 100% - igy nincs csuf visszaugras a
        # csucsrol. A ciklushatar mindig a SOROZAT kezdetehez kepest szamit.
        pulse_scale = 1.0
        if not is_player_select and self._score_pulse_start is not None:
            cycle = self.SCORE_PULSE_PERIOD_SEC
            cycles = max(1, math.ceil((self._score_pulse_until - self._score_pulse_start) / cycle))
            aligned_end = self._score_pulse_start + cycles * cycle
            if now >= aligned_end:
                self._score_pulse_start = None  # egesz ciklus vegen, 100%-nal allt le
            else:
                bump = 0.5 - 0.5 * math.cos(2 * math.pi * (now - self._score_pulse_start) / cycle)
                pulse_scale = 1.0 + (self.SCORE_PULSE_MAX_SCALE - 1.0) * bump

        if is_player_select:
            if not has_mode_art:
                max_mode_width = 430
                mode_scale = min(1.0, max_mode_width / self._main_score_cache.get_width())
                self._blit_scaled_centered(
                    self._main_score_cache, (center_x, center_y), mode_scale
                )

            # Visszafogott iranyjelzesek; kesobb a slide animacio mellett is
            # valtozatlanul hasznalhatok.
            arrow_color = (255, 205, 45)
            pygame.draw.polygon(
                self.screen, arrow_color,
                ((20, center_y), (36, center_y - 13), (36, center_y + 13)),
            )
            pygame.draw.polygon(
                self.screen, arrow_color,
                ((620, center_y), (604, center_y - 13), (604, center_y + 13)),
            )
        elif pulse_scale != 1.0:
            self._blit_scaled_centered(self._main_score_cache, (center_x, center_y), pulse_scale)
        else:
            score_rect = self._main_score_cache.get_rect(center=(center_x, center_y))
            self.screen.blit(self._main_score_cache, score_rect)

        # A sor/joint allast a ket oldalso deszka mutatja, a Love Packot a
        # doboz - az also szoveges kiirasok ezert megszuntek. Ami maradt: a
        # Hurry Up 2X-kijelzoje es a party_message esemeny-bejelentesei.
        if not is_player_select:
            self._draw_hurry_up(state)

        if (not is_player_select
                and state.party_message
                and time.time() < state.party_message_until):
            message_surf = build_outlined_text_surface(
                self.font_small, state.party_message,
                (255, 245, 185), (45, 15, 10), outline_width=2,
            )
            self.screen.blit(message_surf, message_surf.get_rect(center=(320, 386)))

        # Jatek kozben 5x piros Start csak elesiti a rejtett kodot; ez a
        # szandekosan diszkret sarga jelzes mutatja, hogy a Bal-Shoot-Jobb-
        # Start sor most fog szervizmodba lepni.
        if (not is_player_select
                and time.time() < getattr(state, "service_mode_armed_until", 0.0)):
            armed_surf = build_outlined_text_surface(
                self.font_small, "SERVICE MODE ARMED",
                (255, 220, 60), (55, 35, 0), outline_width=1,
            )
            self.screen.blit(armed_surf, armed_surf.get_rect(center=(320, 455)))

        

    def players_order(self):
        return [1, 2, 3, 4]

    def poll_pygame_events(self):
        if not self.active:
            return []
        return pygame.event.get()

    def has_quit_event(self, pygame_events) -> bool:
        """pygame.QUIT esemeny - DE kmsdrm (Pi, eles gep) alatt IGNORALJUK:
        ott nincs bezarhato ablak, viszont az mpv<->pygame kijelzo-atadas
        versenyhelyzeteiben az SDL neha hamis QUIT-ot general, amitol a GUI
        video utan kilepett ("kifagyas"). A kilepes utja a Pi-n: Alt+Q,
        Ctrl+C vagy systemd stop."""
        if not any(e.type == pygame.QUIT for e in pygame_events):
            return False
        if getattr(self, "_video_driver", "") == "kmsdrm":
            print("[gui] QUIT esemeny kmsdrm-en - figyelmen kivul hagyva")
            return False
        return True

    def has_quit_key_event(self, pygame_events) -> bool:
        """Alt+Q: szandekos kilepes minden kepernyorol; a sima Q nem lep ki."""
        return any(
            e.type == pygame.KEYDOWN and e.key == pygame.K_q
            and getattr(e, "mod", 0) & pygame.KMOD_ALT
            for e in pygame_events
        )

    def start_fade_transition(self):
        """Pillanatkepet keszit a JELENLEGI kepernyotartalomrol (az elozo
        allapot utolso kirajzolt kepe), hogy a kovetkezo nehany frame-ben
        draw_fade_overlay() elhalvanyithassa fole az uj allapot tartalmat.
        A main.py hivja allapotvaltaskor, MIELOTT az uj allapot render_*
        fuggvenye lefut."""
        if not self.active or self.screen is None:
            return
        self._fade_snapshot = self.screen.copy()
        self._fade_start = time.time()

    def cancel_fade_transition(self):
        """Azonnal eldobja a folyamatban levo GUI crossfade-et."""
        self._fade_snapshot = None
        self._fade_start = None

    def render_trough_safety_fault(self, state):
        """Keep the operator warning visible over videos and fades too."""
        if not self.active or getattr(state, "trough_safety_fault", None) is None:
            return
        fault_code = state.trough_safety_fault[0]
        message = ("BALL DELIVERY UNCERTAIN - CHECKING STOCK" if fault_code == 6
                   else "BALL SENSOR FAULT - SERVICE")
        panel = pygame.Rect(10, self.SCREEN_H - 36, self.SCREEN_W - 20, 28)
        pygame.draw.rect(self.screen, (55, 10, 10), panel, border_radius=5)
        pygame.draw.rect(self.screen, (210, 80, 55), panel, width=1, border_radius=5)
        text = build_outlined_text_surface(
            self.font_small, message,
            (255, 200, 150), (45, 15, 10), outline_width=1,
        )
        self.screen.blit(text, text.get_rect(center=panel.center))

    def draw_fade_overlay(self):
        """Ha van folyamatban levo crossfade, ratolja a regi kepernyokepet
        (csokkeno set_alpha-val) a mar kirajzolt uj tartalomra - NEM flip-el
        maga (a flip most mar egyetlen, kozponti helyen tortenik a main.py
        loop vegen, hogy frame-enkent PONTOSAN egyszer flip-eljunk; ket
        flip/frame DRM/KMS kimeneten latvanyos villogast okozott). A main.py
        minden frame-ben hivja, a rendes render_* hivas UTAN, a kozponti
        flip ELOTT - ha nincs aktiv fade, azonnal visszater, nincs extra
        koltseg. Szandekosan surface.set_alpha()-t hasznal (nem SRCALPHA
        feluletre komponalast) - lasd FADE_DURATION_SEC kommentje."""
        if self._fade_snapshot is None:
            return
        elapsed = time.time() - self._fade_start
        if elapsed >= self.FADE_DURATION_SEC:
            self._fade_snapshot = None
            return
        alpha = max(0, min(255, int(255 * (1 - elapsed / self.FADE_DURATION_SEC))))
        self._fade_snapshot.set_alpha(alpha)
        self.screen.blit(self._fade_snapshot, (0, 0))

    def flip_display(self):
        """Az EGYETLEN, kozponti pygame.display.flip() hivas - a main.py
        loop legvegen hivja, a rendes render_* dispatch ES a
        draw_fade_overlay() UTAN. A render_* fuggvenyek mar nem flip-elnek
        maguktol; ket flip/frame DRM/KMS kimeneten (Pi) latvanyos villogast
        okozott."""
        if not self.active:
            return
        if self._presenter is not None:
            # A nyers GL ut maga hivja a flip-et a kirajzolas utan.
            self._presenter.present(self.screen)
        else:
            pygame.display.flip()

    def render_loading(self, progress=0.0, status="LOADING"):
        """Minimal boot screen used while synchronous Pi caches are built."""
        if not self.active or self.screen is None:
            return
        progress = max(0.0, min(1.0, float(progress)))
        self.screen.fill((5, 1, 18))

        title = self.font_summary_title.render("LOADING...", True, (181, 255, 74))
        self.screen.blit(title, title.get_rect(center=(self.SCREEN_W // 2, 205)))

        outer = pygame.Rect(79, 266, 482, 34)
        inner = outer.inflate(-8, -8)
        pygame.draw.rect(self.screen, (91, 21, 153), outer, border_radius=12)
        pygame.draw.rect(self.screen, (16, 4, 35), inner, border_radius=8)
        fill_width = round(inner.width * progress)
        if fill_width > 0:
            fill = pygame.Rect(inner.x, inner.y, fill_width, inner.height)
            pygame.draw.rect(self.screen, (116, 255, 65), fill, border_radius=8)

        status_text = f"{status.upper()}  {round(progress * 100):d}%"
        status_surface = self.font_small.render(
            status_text, True, (225, 208, 245)
        )
        self.screen.blit(
            status_surface,
            status_surface.get_rect(center=(self.SCREEN_W // 2, 326)),
        )

    def _harleycaster_cover(self, song, size=166):
        key = (str(getattr(song, "cover_path", "")), int(size))
        cached = self._harleycaster_cover_cache.get(key)
        if cached is not None:
            return cached
        cover_path = getattr(song, "cover_path", None)
        try:
            if cover_path is None:
                raise FileNotFoundError("missing cover")
            source = pygame.image.load(str(cover_path)).convert()
            scale_fn = (
                pygame.transform.smoothscale
                if _smoothscale_supported() else pygame.transform.scale
            )
            cover = scale_fn(source, (size, size)).convert()
        except (OSError, pygame.error):
            cover = pygame.Surface((size, size)).convert()
            cover.fill((54, 22, 42))
            pygame.draw.circle(
                cover, (235, 177, 49), (size // 2, size // 2), size // 3, 5
            )
            pygame.draw.circle(
                cover, (25, 12, 22), (size // 2, size // 2), size // 9
            )
        self._harleycaster_cover_cache[key] = cover
        return cover

    def _harleycaster_fitted_text(self, text, max_width, max_size, min_size,
                                  color, bowlby=False, outline=2):
        text = str(text).upper()
        key = (text, max_width, max_size, min_size, color, bowlby, outline)
        cached = self._harleycaster_lobby_font_cache.get(key)
        if cached is not None:
            return cached
        font_path = (
            self._harleycaster_bowlby_path
            if bowlby else self._harleycaster_modak_path
        )
        font = None
        for size in range(max_size, min_size - 1, -1):
            candidate = pygame.font.Font(font_path, size)
            if candidate.size(text)[0] + outline * 2 <= max_width:
                font = candidate
                break
        if font is None:
            font = pygame.font.Font(font_path, min_size)
        surface = build_outlined_text_surface(
            font, text, color, (35, 13, 12), outline
        )
        self._harleycaster_lobby_font_cache[key] = surface
        return surface

    def _draw_harleycaster_cover(self, target, song, center, size, selected=True):
        cover = self._harleycaster_cover(song, size)
        cover_rect = cover.get_rect(center=(round(center[0]), round(center[1])))
        pygame.draw.rect(target, (15, 5, 6), cover_rect.move(6, 7),
                         border_radius=9)
        target.blit(cover, cover_rect)
        pygame.draw.rect(
            target,
            (255, 229, 119) if selected else (142, 91, 48),
            cover_rect.inflate(10, 10), 5 if selected else 2,
            border_radius=10,
        )

    def _draw_harleycaster_song_selector(self, target, state):
        songs = tuple(state.harleycaster_songs)
        selected_index = int(state.harleycaster_song_index) % len(songs)
        current_song = songs[selected_index]

        artist = self._harleycaster_fitted_text(
            current_song.artist, 590, 30, 14, (255, 221, 136),
            bowlby=True, outline=2,
        )
        target.blit(artist, artist.get_rect(center=(320, 36)))

        slide_progress = min(1.0, max(
            0.0,
            (time.monotonic() - state.harleycaster_lobby_slide_started_at) / .30,
        ))
        eased = 1.0 - (1.0 - slide_progress) ** 3
        direction = -1 if state.harleycaster_lobby_slide_direction < 0 else 1
        previous_index = state.harleycaster_previous_song_index
        if previous_index is not None and slide_progress < 1.0:
            previous = songs[int(previous_index) % len(songs)]
            self._draw_harleycaster_cover(
                target, previous, (320 - direction * 470 * eased, 205), 270,
            )
            current_x = 320 + direction * 470 * (1.0 - eased)
        else:
            current_x = 320
        self._draw_harleycaster_cover(
            target, current_song, (current_x, 205), 270,
        )

        if len(songs) > 1 and slide_progress >= 1.0:
            left_song = songs[(selected_index - 1) % len(songs)]
            right_song = songs[(selected_index + 1) % len(songs)]
            self._draw_harleycaster_cover(
                target, left_song, (62, 205), 102, selected=False,
            )
            self._draw_harleycaster_cover(
                target, right_song, (578, 205), 102, selected=False,
            )

        song_title = self._harleycaster_fitted_text(
            current_song.title, 590, 38, 18, (255, 244, 204)
        )
        target.blit(song_title, song_title.get_rect(center=(320, 378)))

    def _draw_harleycaster_difficulty_selector(self, target, state, loading=False):
        song = state.harleycaster_current_song
        heading = self._harleycaster_fitted_text(
            "CHOOSE DIFFICULTY", 365, 31, 20, (255, 201, 69), bowlby=True,
            outline=2,
        )
        target.blit(heading, heading.get_rect(center=(320, 31)))
        self._draw_harleycaster_cover(target, song, (320, 91), 82)
        song_title = self._harleycaster_fitted_text(
            song.title, 500, 22, 14, (255, 240, 196)
        )
        target.blit(song_title, song_title.get_rect(center=(320, 146)))

        difficulty_value = int(state.harleycaster_lobby_difficulty)
        stamp_index = max(0, min(6, difficulty_value + 3))
        stamp = self.harleycaster_difficulty_stamps[stamp_index]
        pulse = .5 + .5 * math.sin(time.monotonic() * 4.0)
        glow_radius = round(72 + pulse * 5)
        glow = pygame.Surface((glow_radius * 2, glow_radius * 2), pygame.SRCALPHA)
        pygame.draw.circle(
            glow, (255, 191, 54, round(34 + pulse * 24)),
            (glow_radius, glow_radius), glow_radius,
        )
        target.blit(glow, glow.get_rect(center=(320, 252)))
        target.blit(stamp, stamp.get_rect(center=(320, 252)))

        pygame.draw.polygon(target, (255, 226, 125),
                            ((141, 252), (169, 232), (169, 272)))
        pygame.draw.polygon(target, (255, 226, 125),
                            ((499, 252), (471, 232), (471, 272)))
        difficulty = self._harleycaster_fitted_text(
            state.harleycaster_difficulty_label, 265, 32, 18,
            (255, 245, 207), bowlby=True, outline=2,
        )
        target.blit(difficulty, difficulty.get_rect(center=(320, 337)))

        current = difficulty_value
        for index, value in enumerate(range(-3, 4)):
            center_x = 218 + index * 34
            selected = value == current
            radius = 10 if selected else 6
            pygame.draw.circle(
                target,
                (255, 217, 89) if selected else (111, 66, 48),
                (center_x, 378), radius,
            )
            if selected:
                pygame.draw.circle(target, (255, 248, 210),
                                   (center_x, 378), radius, 2)

        if loading:
            loading_text = self._harleycaster_fitted_text(
                "LOADING...", 300, 29, 20, (255, 199, 62), bowlby=True,
                outline=2,
            )
            target.blit(loading_text, loading_text.get_rect(center=(320, 427)))
        else:
            hint = self.font_harleycaster_hint.render(
                "LEFT / RIGHT: DIFFICULTY", True, (255, 220, 115)
            )
            target.blit(hint, hint.get_rect(center=(320, 414)))
            controls = self.font_harleycaster_hint.render(
                "SHOOT: BACK     START: PLAY", True, (255, 242, 208)
            )
            target.blit(controls, controls.get_rect(center=(320, 452)))

    def render_harleycaster_lobby(self, state, loading=False):
        """Separate song carousel and zoomed difficulty submenu."""
        if not self.active or self.screen is None:
            return
        songs = tuple(getattr(state, "harleycaster_songs", ()))
        if not songs:
            self.screen.blit(self.harleycaster_lobby_background, (0, 0))
            return

        transition = getattr(state, "harleycaster_lobby_transition_kind", None)
        elapsed = time.monotonic() - getattr(
            state, "harleycaster_lobby_transition_started_at", 0.0
        )
        active_transition = transition in ("enter", "exit") and elapsed < .48
        if active_transition:
            progress = max(0.0, min(1.0, elapsed / .48))
            eased = 1.0 - (1.0 - progress) ** 3
            zoom = eased if transition == "enter" else 1.0 - eased
            background_size = (
                round(self.SCREEN_W * (1.0 + .10 * zoom)),
                round(self.SCREEN_H * (1.0 + .10 * zoom)),
            )
            scale_fn = (
                pygame.transform.smoothscale
                if _smoothscale_supported() else pygame.transform.scale
            )
            background = scale_fn(
                self.harleycaster_lobby_background, background_size
            )
            self.screen.blit(background, background.get_rect(center=(320, 240)))

            song_layer = pygame.Surface((640, 480), pygame.SRCALPHA)
            difficulty_layer = pygame.Surface((640, 480), pygame.SRCALPHA)
            self._draw_harleycaster_song_selector(song_layer, state)
            self._draw_harleycaster_difficulty_selector(
                difficulty_layer, state, loading=loading
            )
            self._blit_transition_surface(
                song_layer, 1.0 + .55 * zoom, 255 * (1.0 - zoom)
            )
            self._blit_transition_surface(
                difficulty_layer, .72 + .28 * zoom, 255 * zoom
            )
            return

        difficulty_view = (
            loading or getattr(state, "harleycaster_lobby_view", "songs")
            == "difficulty"
        )
        self.screen.blit(
            self.harleycaster_lobby_background_zoom
            if difficulty_view else self.harleycaster_lobby_background,
            (0, 0),
        )
        if difficulty_view:
            self._draw_harleycaster_difficulty_selector(
                self.screen, state, loading=loading
            )
        else:
            self._draw_harleycaster_song_selector(self.screen, state)

    def render_puff_loading(self, state):
        """Munchies-style title scale-in while Puff assets are prepared."""
        if not self.active or self.screen is None:
            return
        self.screen.blit(self.puff_loading_background, (0, 0))
        elapsed = state.puff_loading_elapsed()
        progress = max(0.0, min(
            1.0, elapsed / state.PUFF_LOADING_TITLE_SEC
        ))
        progress = progress * progress * (3.0 - 2.0 * progress)
        if progress <= 0.0:
            return
        target_size = (
            max(1, round(self.puff_loading_title.get_width() * progress)),
            max(1, round(self.puff_loading_title.get_height() * progress)),
        )
        if target_size == self.puff_loading_title.get_size():
            title = self.puff_loading_title
        else:
            scale_fn = (
                pygame.transform.smoothscale
                if _smoothscale_supported() else pygame.transform.scale
            )
            title = scale_fn(self.puff_loading_title, target_size)
        self.screen.blit(
            title,
            title.get_rect(center=self.puff_loading_title_rect.center),
        )

    def _load_puff_loading_title_sound(self):
        """Betolti a Puff cimkep hangjat, es megjegyzi, melyik
        hangeszkoz-korszakban tette.
        """
        self._puff_loading_title_sound = None
        self._puff_loading_title_channel = None
        self._puff_loading_title_epoch = audio_device.epoch()
        try:
            if pygame.mixer.get_init() is None:
                pygame.mixer.init(
                    frequency=48000, size=-16, channels=2, buffer=1024
                )
            if os.path.isfile(self._puff_loading_title_path):
                self._puff_loading_title_sound = pygame.mixer.Sound(
                    self._puff_loading_title_path
                )
            else:
                print("[gui] Puff title sound missing: GuitarHero/FX/START.wav")
        except (pygame.error, OSError) as exc:
            print(f"[gui] Puff title sound unavailable: {exc}")

    def _refresh_puff_loading_title_audio(self):
        """A szerviz menu kilepeskor bezarja a mixert; az akkor betoltott
        Sound es Channel innentol felszabaditott memoriara mutat, es a
        lejatszasuk SIGSEGV-vel megoli a folyamatot. Ujratoltjuk.
        """
        if audio_device.stale(self._puff_loading_title_epoch):
            self._load_puff_loading_title_sound()

    def play_puff_loading_title_sound(self):
        """Play START.wav once when the Puff title begins its scale-in."""
        self._refresh_puff_loading_title_audio()
        if self._puff_loading_title_channel is not None:
            self._puff_loading_title_channel.stop()
        self._puff_loading_title_channel = (
            self._puff_loading_title_sound.play()
            if self._puff_loading_title_sound is not None
            else None
        )

    def puff_loading_title_sound_busy(self):
        """Gate the lobby on actual playback, including long intro sounds."""
        self._refresh_puff_loading_title_audio()
        if self._puff_loading_title_channel is None:
            return False
        try:
            return self._puff_loading_title_channel.get_busy()
        except pygame.error:
            return False

    # SUMMARY SCREEN RENDERING
    def render_summary(self, summary_data):
        """
        Kirajzolja a bónusz összegző felületet, ha SUMMARY állapotban vagyunk.
        """
        now = time.time()

        if self.summary_anim_start is None:
            self.summary_anim_start = now
            self._bonus_spark_burst = None
            self._bonus_spark_spawned = False

        elapsed = now - self.summary_anim_start

        # Sima hatter (BGR3_Scoremode.png), keret nelkul
        self.screen.blit(self.background2, (0, 0))

        # Adatok kibontása
        p_num = summary_data.get("player", 1)
        score = summary_data.get("old_score", 0)
        mult = summary_data.get("multiplier", 1)
        bonus = summary_data.get("bonus_points", 0)
        total = score + bonus

        # 1. PLAYER (0-1 mp)
        p_surf = build_outlined_text_surface(self.font_summary_title, f"PLAYER {p_num}", (255, 215, 0), self.COLOR_TEXT_OUTLINE, 3)
        self._draw_animated(p_surf, (self.SCREEN_W // 2, self.SUMMARY_PLAYER_Y), 0.0, elapsed)


        # 2. SCORE (1-2 mp)
        score_surf = build_outlined_text_surface(self.font_summary_mid, f"SCORE: {score:,}", self.COLOR_TEXT, self.COLOR_TEXT_OUTLINE, 2)
        self._draw_animated(score_surf, (self.SCREEN_W // 2, self.SUMMARY_SCORE_Y), 1.0, elapsed)


        # 3. BONUS (2-3 mp)
        mult_surf = build_outlined_text_surface(self.font_summary_mid, f"BONUS {mult}x", (240, 190, 40), self.COLOR_TEXT_OUTLINE, 2)
        self._draw_animated(mult_surf, (self.SCREEN_W // 2, self.SUMMARY_BONUS_LABEL_Y), 2.0, elapsed)


        # 4. +BONUS (3-4 mp) - ugyanakkora, mint az elotte levo sorok
        bonus_surf = build_outlined_text_surface(self.font_summary_mid, f"+{bonus:,}", (255, 255, 255), self.COLOR_TEXT_OUTLINE, 2)
        self._draw_animated(bonus_surf, (self.SCREEN_W // 2, self.SUMMARY_BONUS_VALUE_Y), 3.0, elapsed)

        # 5. TOTAL (4-5 mp) - a vegleges (pontszam+bonusz) osszeg, ez a
        # kiemelt nagy sor (ott, ahol korabban a +bonus volt), utana meg
        # tobb masodpercig allva marad a kepernyo (lasd SUMMARY_DURATION_SEC)
        total_surf = build_outlined_text_surface(self.font_summary_score, f"{total:,}", (255, 215, 0), self.COLOR_TEXT_OUTLINE, 3)
        self._draw_animated(total_surf, (self.SCREEN_W // 2, self.SUMMARY_TOTAL_Y), 4.0, elapsed)

        # Szikra-effekt, amikor a TOTAL sor megjelenik - ez mindig van
        # (a bonusz lehet 0, akkor nem lenne mit unnepelni), csak egyszer indul
        if elapsed >= self.SUMMARY_SPARK_REVEAL_TIME and not self._bonus_spark_spawned:
            count, speed, lifetime, size, gravity = self._apply_particle_multipliers(
                self.SUMMARY_SPARK_COUNT, self.SUMMARY_SPARK_SPEED_RANGE,
                self.SUMMARY_SPARK_LIFETIME_RANGE, self.SUMMARY_SPARK_SIZE_RANGE,
                self.SUMMARY_SPARK_GRAVITY,
            )
            self._bonus_spark_burst = ParticleBurst(
                (self.SCREEN_W // 2, self.SUMMARY_TOTAL_Y),
                count, self.SUMMARY_SPARK_COLORS,
                speed, lifetime, size, gravity=gravity,
            )
            self._bonus_spark_spawned = True
        if self._bonus_spark_burst is not None:
            self._bonus_spark_burst.draw(self.screen)

    def render_mayhem_overlay(self, state):
        """Compact live status fed exclusively by the firmware coordinator."""
        if not self.active:
            return
        stage_names = (
            "", "ACAPULCO GOLD", "MICHOACAN", "THAI STICK", "LABRADOR"
        )
        phase = getattr(state, "mayhem_phase", "")
        if phase == "READY":
            headline = f"READY PLAYER {state.current_player}"
            detail = str(state.mayhem_countdown) if state.mayhem_countdown else "GO!"
        elif phase == "STAGE":
            stage = max(1, min(4, state.mayhem_stage))
            remaining = max(0, math.ceil(state.mayhem_stage_ends_at - time.monotonic()))
            headline = f"{stage_names[stage]}  •  {remaining // 60}:{remaining % 60:02d}"
            detail = (
                "MAYHEM JACKPOT LIT • 2x"
                if state.mayhem_super_lit
                else f"JACKPOTS {state.mayhem_jackpots}/{state.mayhem_required}"
            )
        elif phase == "JACKPOT":
            headline = "MAYHEM JACKPOT!"
            detail = f"{state.mayhem_jackpot_points:,} POINTS"
        elif phase == "INTRO":
            stage = max(1, min(4, state.mayhem_stage))
            headline = stage_names[stage]
            detail = f"NEXT: {stage + 1} BALLS — KEEP PLAYING!"
        elif phase == "VICTORY":
            headline = "MAYHEM COMPLETE!"
            detail = "ALL FOUR MULTIBALLS CLEARED"
        elif phase == "BALLS RETURNING":
            headline = "BALLS RETURNING"
            detail = (
                "CHALLENGE COMPLETE" if state.mayhem_outcome == "WIN"
                else "TIME'S UP — ATTEMPT OVER" if state.mayhem_outcome == "TIMEOUT"
                else "WAIT FOR TROUGH"
            )
        else:
            headline = "MULTIBALL MAYHEM"
            detail = "WAITING FOR BALLS"

        panel = pygame.Surface((440, 70), pygame.SRCALPHA)
        pygame.draw.rect(panel, (10, 24, 7, 205), panel.get_rect(), border_radius=14)
        pygame.draw.rect(panel, (220, 170, 35, 230), panel.get_rect(), 2, border_radius=14)
        title_surf = build_outlined_text_surface(
            self.font_small, headline, (255, 220, 65), self.COLOR_TEXT_OUTLINE, 2
        )
        detail_surf = build_outlined_text_surface(
            self.font_small, detail, (255, 255, 255), self.COLOR_TEXT_OUTLINE, 1
        )
        panel.blit(title_surf, title_surf.get_rect(center=(220, 22)))
        panel.blit(detail_surf, detail_surf.get_rect(center=(220, 50)))
        self.screen.blit(panel, panel.get_rect(center=(320, 390)))

    def _harleycaster_result_text(self, text, center, width, size=30,
                                  color=(255, 240, 201), heavy=False):
        surface = self._harleycaster_fitted_text(
            text, width, size, 10, color, bowlby=heavy,
            outline=1 if size < 24 else 2,
        )
        self.screen.blit(surface, surface.get_rect(center=center))

    def _harleycaster_result_shade(self, rect, color=(24, 11, 9, 160)):
        key = (rect[2], rect[3], color)
        shade = self._harleycaster_decor_cache.get(key)
        if shade is None:
            shade = pygame.Surface((rect[2], rect[3]), pygame.SRCALPHA)
            shade.fill(color)
            self._harleycaster_decor_cache[key] = shade
        self.screen.blit(shade, rect[:2])

    def _harleycaster_rank_pick(self, center, rank, scale=1.0):
        colors = ((255, 205, 91), (219, 220, 225), (211, 145, 84))
        color = colors[min(rank - 1, 2)] if rank <= 3 else (211, 184, 145)
        key = ("pick", rank, scale)
        icon = self._harleycaster_decor_cache.get(key)
        if icon is None:
            size = max(24, round(44 * scale))
            icon = pygame.Surface((size, size), pygame.SRCALPHA)
            cx, cy = size / 2, size / 2 - 2 * scale
            points = [(round(cx + dx * scale), round(cy + dy * scale))
                      for dx, dy in ((-15, -15), (15, -15), (18, -6),
                                     (10, 10), (0, 21), (-10, 10), (-18, -6))]
            pygame.draw.polygon(icon, (42, 17, 13), points)
            pygame.draw.polygon(icon, color, points, max(2, round(3 * scale)))
            number = self._harleycaster_fitted_text(
                str(rank), size - 6, max(11, round(17 * scale)), 10,
                color, bowlby=True, outline=1,
            )
            icon.blit(number, number.get_rect(center=(round(cx), round(cy))))
            self._harleycaster_decor_cache[key] = icon
        self.screen.blit(icon, icon.get_rect(center=center))

    @staticmethod
    def _harleycaster_accuracy(result):
        total = int(result.get("total_notes", 0))
        if total <= 0:
            return "--"
        return f"{min(100, round(100 * result.get('hits', 0) / total))}%"

    def _render_harleycaster_results(self, scores, player_count, state=None):
        self.screen.blit(self.harleycaster_results_background, (0, 0))
        song = getattr(state, "harleycaster_current_song", None)
        if song is not None:
            self.screen.blit(self._harleycaster_cover(song, 62), (24, 20))
            self._harleycaster_result_text(
                song.artist, (281, 34), 350, 18, (255, 205, 91), heavy=True
            )
            self._harleycaster_result_text(song.title, (281, 64), 350, 26)
            difficulty = max(-3, min(3, state.harleycaster_lobby_difficulty))
            key = ("stamp", difficulty)
            stamp = self._harleycaster_decor_cache.get(key)
            if stamp is None:
                stamp = self._safe_smoothscale_stamp(difficulty)
                self._harleycaster_decor_cache[key] = stamp
            self.screen.blit(stamp, stamp.get_rect(center=(582, 40)))
            self._harleycaster_result_text(
                state.harleycaster_difficulty_label, (582, 78), 102, 11,
                (255, 205, 91), heavy=True,
            )
        else:
            self._harleycaster_result_text(
                "PUFF 'N' RIFF", (320, 54), 550, 39, (255, 205, 91), heavy=True
            )
        pygame.draw.line(self.screen, (146, 100, 48), (24, 97), (616, 97))
        self._harleycaster_result_text(
            "BATTLE OF THE RIFFS", (320, 123), 550, 17,
            (211, 184, 145), heavy=True,
        )
        players = sorted(
            range(1, player_count + 1),
            key=lambda player: (-scores.get(player, 0), player),
        )
        if not players:
            return
        winner = players[0]
        winners = [p for p in players if scores.get(p, 0) == scores.get(winner, 0)]
        self._harleycaster_rank_pick((113, 189), 1, 1.35)
        label = " / ".join(f"PLAYER {p}" for p in winners)
        self._harleycaster_result_text(label, (320, 163), 342, 24, heavy=True)
        pulse = .5 + .5 * math.sin(time.monotonic() * 3.0)
        winner_color = (255, round(200 + pulse * 23), round(85 + pulse * 30))
        self._harleycaster_result_text(
            "RIFF KING" if len(winners) == 1 else "SHARED VICTORY",
            (320, 202), 400, 38, winner_color, heavy=True,
        )
        self._harleycaster_result_text(
            f"{scores.get(winner, 0):,}", (320, 254), 435, 55
        )
        results = getattr(state, "harleycaster_player_results", {})
        result = results.get(winner, {})
        stats = (
            f"MAX COMBO  {result.get('best_combo', '--')}    /    "
            f"NOTES HIT  {self._harleycaster_accuracy(result)}"
            if len(winners) == 1 else "EQUAL SCORE — SHARED FIRST PLACE"
        )
        self._harleycaster_result_text(
            stats, (320, 299), 570, 15, (255, 205, 91), heavy=True
        )
        pygame.draw.line(self.screen, (146, 100, 48), (56, 324), (584, 324))
        for label, x in (("PLAYER", 156), ("SCORE", 345), ("HIT %", 495)):
            self._harleycaster_result_text(
                label, (x, 341), 150, 11, (211, 184, 145), heavy=True
            )
        # Keep every other player visible, including ties for first place.
        for index, player in enumerate(players[1:]):
            y = 370 + index * 40
            self._harleycaster_result_shade((56, y - 17, 528, 34))
            rank = 1 + sum(scores.get(p, 0) > scores.get(player, 0) for p in players)
            self._harleycaster_rank_pick((80, y), rank, .65)
            self._harleycaster_result_text(
                f"PLAYER {player}", (180, y), 180, 17, heavy=True
            )
            self._harleycaster_result_text(f"{scores.get(player, 0):,}", (345, y), 180, 24)
            self._harleycaster_result_text(
                self._harleycaster_accuracy(results.get(player, {})),
                (495, y), 90, 17, (211, 184, 145), heavy=True,
            )

    def _safe_smoothscale_stamp(self, difficulty):
        scale_fn = (pygame.transform.smoothscale if _smoothscale_supported()
                    else pygame.transform.scale)
        return scale_fn(self.harleycaster_difficulty_stamps[difficulty + 3], (46, 46))

    def _render_harleycaster_highscores(self, scores, new_record_index=None):
        self.screen.blit(self.harleycaster_results_background, (0, 0))
        self._harleycaster_result_text(
            "PUFF 'N' RIFF", (320, 26), 580, 16, (211, 184, 145), heavy=True
        )
        self._harleycaster_result_text(
            "RIFF LEGENDS", (320, 65), 540, 37, (255, 205, 91), heavy=True
        )
        self._harleycaster_result_text(
            "THE ALL-TIME RIFF CHART", (320, 103), 540, 12,
            (211, 184, 145), heavy=True,
        )
        pygame.draw.line(self.screen, (146, 100, 48), (34, 120), (606, 120))
        pulse = .5 + .5 * math.sin(time.monotonic() * 4.0)
        for index, entry in enumerate(scores[:10]):
            new = index == new_record_index
            color = (255, 217, 90) if index == 0 or new else (255, 240, 201)
            if index == 0:
                self._harleycaster_result_shade(
                    (34, 132, 572, 83),
                    (91, 51, 21, 192 + round(pulse * 7) * 8)
                    if new else (48, 25, 13, 190),
                )
                self._harleycaster_rank_pick((74, 168), 1, 1.15)
                self._harleycaster_result_text(
                    entry["name"], (187, 159), 180, 28, color, heavy=True
                )
                self._harleycaster_result_text(
                    "NEW RECORD" if new else "ALL-TIME RIFF KING",
                    (211, 194), 225, 11, (255, 205, 91) if new else (211, 184, 145),
                    heavy=True,
                )
                self._harleycaster_result_text(
                    f"{entry['score']:,}", (466, 171), 230, 38, color
                )
                continue
            y = 239 + (index - 1) * 27
            self._harleycaster_result_shade(
                (34, y - 12, 572, 25),
                (91, 51, 21, 192 + round(pulse * 7) * 8)
                if new else (24, 11, 9, 165),
            )
            if index < 3:
                self._harleycaster_rank_pick((74, y), index + 1, .55)
            else:
                self._harleycaster_result_text(
                    f"{index + 1:02d}", (74, y), 65, 13,
                    (255, 205, 91) if new else (211, 184, 145), heavy=True,
                )
            self._harleycaster_result_text(
                entry["name"], (183, y), 175, 17, color, heavy=True
            )
            if new:
                self._harleycaster_result_text(
                    "NEW RECORD", (317, y), 110, 10, (255, 205, 91), heavy=True
                )
            self._harleycaster_result_text(
                f"{entry['score']:,}", (471, y), 220, 22, color
            )

    def render_final_scores(self, final_scores: dict, player_count: int, title=None,
                            harleycaster=False, harleycaster_state=None):
        """Tobb-jatekos vegeredmeny kepernyo: csak akkor jon elo, ha 2+
        jatekos jatszott es a jatek valodi GAMEOVER-rel ert veget. Minden
        jatekos vegso pontszamat mutatja 2x2 racsban, a gyoztest (legmagasabb
        pontszam) arany szinnel es level-ikonnal kiemelve."""
        if not self.active:
            return
        if harleycaster:
            self._render_harleycaster_results(final_scores, player_count, harleycaster_state)
            return

        now = time.time()
        if self.final_scores_start is None:
            self.final_scores_start = now
            self._firework_bursts = []
            self._next_firework_time = now  # az elso robbanas szinte azonnal induljon

        # 1. BG reteg
        self.screen.blit(self.final_scores_bg, (0, 0))

        # 2. Fust-animaciok - kozvetlenul a hatter utan, minden mas reteg
        # ALATT. Idoalapu frame-valasztas (nem hivas-szamlalo), hogy egy
        # esetleges FPS-ingadozas ne gyorsitsa/lassitsa a loopot.
        smoke_elapsed = now - self.final_scores_start
        for smoke_frames, smoke_pos in self.smoke_layers:
            smoke_idx = int(smoke_elapsed * self.SMOKE_FPS) % len(smoke_frames)
            self.screen.blit(smoke_frames[smoke_idx], smoke_pos)

        # 3. Kiirasok (jatekosok pontszamai)
        active_scores = {p: final_scores.get(p, 0) for p in range(1, player_count + 1)}
        winner_score = max(active_scores.values()) if active_scores else 0

        winner_scale = self._cosine_pulse_scale(
            self.FINAL_SCORES_WINNER_PULSE_PERIOD_SEC,
            self.FINAL_SCORES_WINNER_PULSE_MIN_SCALE,
            self.FINAL_SCORES_WINNER_PULSE_MAX_SCALE,
        )

        winner_positions = []

        for player_num, (x, y) in self.FINAL_SCORES_SLOT_POS.items():
            if player_num > player_count:
                continue

            score = active_scores.get(player_num, 0)
            is_winner = score == winner_score
            # A gyoztes a jelenlegi (nagyobb) meretet kapja es pulzal, a
            # tobbi jatekos 10-zel kisebb, statikus betuvel jelenik meg.
            label_font = self.font_summary_title if is_winner else self.font_final_label
            value_font = self.font_summary_mid if is_winner else self.font_final_value
            color = self.FINAL_SCORES_WINNER_COLOR if is_winner else (255, 255, 255)
            scale = winner_scale if is_winner else 1.0

            label_surf = build_outlined_text_surface(
                label_font, f"PLAYER {player_num}", color, self.COLOR_TEXT_OUTLINE, 2
            )
            self._blit_scaled_centered(label_surf, (x, y), scale)

            score_surf = build_outlined_text_surface(
                value_font, f"{score:,}", color, self.COLOR_TEXT_OUTLINE, 2
            )
            self._blit_scaled_centered(score_surf, (x, y + self.FINAL_SCORES_VALUE_OFFSET_Y), scale)

            if is_winner:
                self._blit_scaled_centered(
                    self.leaf_gold, (x, y - self.FINAL_SCORES_LEAF_OFFSET_Y), scale
                )
                winner_positions.append((x, y))

        # 4. Frame reteg - a kiirasok FOLOTT (a keret kozepe atlatszo, igy a
        # pontszamok atlatszanak), de a particle-ok ALATT.
        self.screen.blit(self.final_scores_frame, (0, 0))

        if title:
            title_surf = build_outlined_text_surface(
                self.font_hiscore_title, title, self.FINAL_SCORES_WINNER_COLOR,
                self.COLOR_TEXT_OUTLINE, 2,
            )
            self.screen.blit(title_surf, title_surf.get_rect(center=(320, 35)))

        # 5. Ismetlodo kis tuzijatek-robbanasok a gyoztes(ek) korul - ezek
        # kerulnek legfelulre, a frame FOLE is atloghatnak
        if winner_positions and now >= self._next_firework_time:
            spread = self.FINAL_SCORES_FIREWORK_SPREAD
            ox, oy = random.choice(winner_positions)
            origin = (ox + random.uniform(-spread, spread), oy + random.uniform(-spread, spread))
            count, speed, lifetime, size, gravity = self._apply_particle_multipliers(
                self.FINAL_SCORES_FIREWORK_COUNT, self.FINAL_SCORES_FIREWORK_SPEED_RANGE,
                self.FINAL_SCORES_FIREWORK_LIFETIME_RANGE, self.FINAL_SCORES_FIREWORK_SIZE_RANGE,
                self.FINAL_SCORES_FIREWORK_GRAVITY,
            )
            self._firework_bursts.append(ParticleBurst(
                origin, count, self.FINAL_SCORES_FIREWORK_COLORS,
                speed, lifetime,
                size, gravity=gravity,
            ))
            self._next_firework_time = now + random.uniform(*self.FINAL_SCORES_FIREWORK_INTERVAL_RANGE)

        self._firework_bursts = [b for b in self._firework_bursts if b.is_alive()]
        for burst in self._firework_bursts:
            burst.draw(self.screen)


    @staticmethod
    def _hiscore_rank_label(rank: int) -> str:
        """Angol sorszám-utótagok, a Unity referencia (HighscoreTable.cs)
        CreateHighscoreEntryTransform() logikáját követve."""
        if rank == 1:
            return "1ST"
        if rank == 2:
            return "2ND"
        if rank == 3:
            return "3RD"
        return f"{rank}TH"

    def _hiscore_leaf_for_rank(self, index: int):
        if index == 0:
            return self.leaf_gold
        if index == 1:
            return self.leaf_silver
        if index == 2:
            return self.leaf_bronze
        return None

    def render_highscore(self, scores, title_text="HIGHSCORES", harleycaster=False,
                         new_record_index=None):
        if harleycaster:
            self._render_harleycaster_highscores(scores, new_record_index)
            return
        self.screen.blit(self.background3, (0, 0))  # HiScoreBg.png - nyers autós/dzsungel háttér

        # A nagy panel, ami elválasztja a táblázatot a háttértől
        panel_x, panel_y, _, _ = self.HISCORE_PANEL_RECT
        self.screen.blit(self.hiscore_panel, (panel_x, panel_y))

        # Cím
        title = build_outlined_text_surface(
            self.font_hiscore_title, title_text,
            (255, 255, 255), self.COLOR_TEXT_OUTLINE, 2
        )
        title_scale = min(1.0, 500 / title.get_width())
        self._blit_scaled_centered(
            title, (self.SCREEN_W // 2, self.HISCORE_TITLE_Y), title_scale
        )

        # Fejléc - külön-külön rajzolva, pontosan az oszlopok fölé igazítva
        pos_h = build_outlined_text_surface(
            self.font_hiscore_header, "POS", self.HISCORE_GOLD, self.COLOR_TEXT_OUTLINE, 2
        )
        self.screen.blit(pos_h, (self.HISCORE_COL_POS_X, self.HISCORE_HEADER_Y - pos_h.get_height() // 2))

        score_h = build_outlined_text_surface(
            self.font_hiscore_header, "SCORE", self.HISCORE_GOLD, self.COLOR_TEXT_OUTLINE, 2
        )
        self.screen.blit(score_h, score_h.get_rect(center=(self.HISCORE_COL_SCORE_X, self.HISCORE_HEADER_Y)))

        name_h = build_outlined_text_surface(
            self.font_hiscore_header, "NAME", self.HISCORE_GOLD, self.COLOR_TEXT_OUTLINE, 2
        )
        self.screen.blit(name_h, (self.HISCORE_COL_NAME_X, self.HISCORE_HEADER_Y - name_h.get_height() // 2))

        # Sorok
        for i, entry in enumerate(scores[:10]):
            y = self.HISCORE_ROW_START_Y + i * self.HISCORE_ROW_SPACING
            color = (50, 255, 50) if i == 0 else (255, 255, 255)  # csak az 1. hely zöld

            # POS
            pos_surf = build_outlined_text_surface(
                self.font_hiscore_row, self._hiscore_rank_label(i + 1), color, self.COLOR_TEXT_OUTLINE, 1
            )
            self.screen.blit(pos_surf, (self.HISCORE_COL_POS_X, y - pos_surf.get_height() // 2))

            # SCORE (nincs ezres tagoló, ahogy a referencián sem)
            score_surf = build_outlined_text_surface(
                self.font_hiscore_row, f"{entry['score']}", color, self.COLOR_TEXT_OUTLINE, 1
            )
            self.screen.blit(score_surf, score_surf.get_rect(right=self.HISCORE_COL_SCORE_RIGHT_X, centery=y))

            # NAME
            name_surf = build_outlined_text_surface(
                self.font_hiscore_row, entry['name'], color, self.COLOR_TEXT_OUTLINE, 1
            )
            self.screen.blit(name_surf, (self.HISCORE_COL_NAME_X, y - name_surf.get_height() // 2))

            # Levél ikon a TOP3-nak
            leaf = self._hiscore_leaf_for_rank(i)
            if leaf is not None:
                leaf_rect = leaf.get_rect(center=(self.HISCORE_LEAF_X, y))
                self.screen.blit(leaf, leaf_rect)


    def _blit_multicolor_line(self, parts, font, center_x, y):
        """parts: [(szöveg, szín), ...] - egy sorba rajzolja, a teljes sor
        középre igazítva center_x körül (pl. "Press " fehér + "Start" piros)."""
        surfaces = [
            build_outlined_text_surface(font, text, color, self.COLOR_TEXT_OUTLINE, 1)
            for text, color in parts
        ]
        total_w = sum(s.get_width() for s in surfaces)
        x = center_x - total_w // 2
        for s in surfaces:
            self.screen.blit(s, (x, y - s.get_height() // 2))
            x += s.get_width()

    def render_name_entry(self, name_entry, player_num=1, title_text=None,
                          harleycaster=False):
        """A hiscore név-beíró képernyő: karakterek bal/jobb nyilakkal
        váltva, zöld kurzorral az aktuális pozíció alatt."""
        self.screen.blit(
            self.harleycaster_name_entry_background
            if harleycaster else self.name_entry_bg,
            (0, 0),
        )
        if harleycaster:
            heading = self._harleycaster_fitted_text(
                "PUFF 'N' RIFF", 540, 39, 24, (255, 210, 93), bowlby=True
            )
            self.screen.blit(heading, heading.get_rect(center=(320, 54)))
            caption = self._harleycaster_fitted_text(
                "SIGN YOUR RECORD", 480, 26, 18, (255, 242, 204)
            )
            self.screen.blit(caption, caption.get_rect(center=(320, 102)))

        # Standardban "Player X", CO-OP rekordnal "TEAM NAME".
        if title_text is None:
            title_text = f"Player {player_num}"
        title = build_outlined_text_surface(
            self.font_name_title, title_text,
            (255, 255, 255), self.COLOR_TEXT_OUTLINE, 2
        )
        self.screen.blit(title, title.get_rect(center=(
            self.SCREEN_W // 2, 153 if harleycaster else self.NAME_TITLE_Y
        )))

        # Bal/jobb nyilak
        left_rect = self.name_arrow_left.get_rect(center=(self.NAME_ARROW_LEFT_X, self.NAME_LETTERS_Y))
        self.screen.blit(self.name_arrow_left, left_rect)
        right_rect = self.name_arrow_right.get_rect(center=(self.NAME_ARROW_RIGHT_X, self.NAME_LETTERS_Y))
        self.screen.blit(self.name_arrow_right, right_rect)

        # 3 karakteres initials vagy 8 karakteres team name + kurzor.
        chars = name_entry.get_chars()
        if len(chars) <= 3:
            letter_positions = self.NAME_LETTER_X
        else:
            left_x, right_x = 190, 450
            step = (right_x - left_x) / (len(chars) - 1)
            letter_positions = [round(left_x + i * step) for i in range(len(chars))]
        for i, ch in enumerate(chars):
            x = letter_positions[i]
            letter_surf = build_outlined_text_surface(
                self.font_name_letters, ch, (255, 255, 255), self.COLOR_TEXT_OUTLINE, 2
            )
            self.screen.blit(letter_surf, letter_surf.get_rect(center=(x, self.NAME_LETTERS_Y)))

            if i == name_entry.cursor and not name_entry.done:
                caret_rect = self.name_caret.get_rect(
                    center=(x, self.NAME_LETTERS_Y + self.NAME_CARET_OFFSET_Y)
                )
                self.screen.blit(self.name_caret, caret_rect)

        # Hint szövegek: "Press Start to Skip" / "Press Shoot to Next"
        # (a fizikai gomb nálunk a Player (P) gomb - lásd state_machine)
        self._blit_multicolor_line(
            [("Press ", (255, 255, 255)), ("Start", self.NAME_HINT_START_COLOR), (" to Skip", (255, 255, 255))],
            self.font_name_hint, self.NAME_HINT_LEFT_X, self.NAME_HINT_Y
        )
        self._blit_multicolor_line(
            [("Press ", (255, 255, 255)), ("Player", self.NAME_HINT_SHOOT_COLOR), (" to Next", (255, 255, 255))],
            self.font_name_hint, self.NAME_HINT_RIGHT_X, self.NAME_HINT_Y
        )


    def render_logo(self):
        """LOGO (attract-mode) képernyő: a "Cheech & Chong Pinball" logó
        (introscr.png, átlátszó) egy folyamatosan hullámzó pszichedelikus
        háttér fölött. A háttér előre legenerált képkockák (logo_bg_frames)
        közötti lágy alfa-áttűnéssel ciklizál, futásidőben nincs per-pixel
        számolás."""
        if not self.active:
            return

        now = time.time()
        if self.logo_anim_start is None:
            self.logo_anim_start = now
        elapsed = now - self.logo_anim_start

        n = len(self.logo_bg_frames)
        frame_duration = self.LOGO_BG_CYCLE_SEC / n
        pos = (elapsed % self.LOGO_BG_CYCLE_SEC) / frame_duration
        idx = int(pos) % n
        next_idx = (idx + 1) % n
        blend = pos - int(pos)

        current_frame = self.logo_bg_frames[idx]
        current_frame.set_alpha(255)
        self.screen.blit(current_frame, (0, 0))

        next_frame = self.logo_bg_frames[next_idx]
        next_frame.set_alpha(int(blend * 255))
        self.screen.blit(next_frame, (0, 0))

        self.screen.blit(self.logo_img, (0, 0))


    def _beat_score_current_bg(self, elapsed):
        """Melyik hattereet (beatstate1/2) kell mutatni a BEAT_SCORE
        kepernyo indulasa ota eltelt masodperc alapjan - lasd
        BEAT_SCORE_FLICKER_START_TIMES kommentje."""
        seg = self.BEAT_SCORE_FLICKER_SEGMENT_SEC
        for flicker_start in self.BEAT_SCORE_FLICKER_START_TIMES:
            window_end = flicker_start + 4 * seg
            if flicker_start <= elapsed < window_end:
                segment_index = int((elapsed - flicker_start) / seg)
                return self.beat_score_bg2 if segment_index % 2 == 0 else self.beat_score_bg
        return self.beat_score_bg

    def render_beat_score(self, scores):
        """BEAT THIS SCORE (attract-mode) képernyő: a beatstate.png hátteret
        (Cheech & Chong + felirat + két üres doboz) egészíti ki a #1 hiscore
        pontszámával és a nevével, majd a Thanksframe.png vignette kerül
        legfelülre."""
        if not self.active:
            return

        if self.beat_score_start is None:
            self.beat_score_start = time.time()
            self._beat_score_spark_burst = None
            self._beat_score_spark_spawned = False

        beat_elapsed = time.time() - self.beat_score_start
        self.screen.blit(self._beat_score_current_bg(beat_elapsed), (0, 0))

        title_scale = self._cosine_pulse_scale(
            self.BEAT_TITLE_PULSE_PERIOD_SEC, self.BEAT_TITLE_PULSE_MIN_SCALE, self.BEAT_TITLE_PULSE_MAX_SCALE
        )
        self._blit_scaled_centered(self.beat_title_img, (self.BEAT_TITLE_X, self.BEAT_TITLE_Y), title_scale)

        top_entry = scores[0] if scores else {"name": "---", "score": 0}

        number_surf = build_outlined_text_surface(
            self.font_beat_number, f"{top_entry['score']:,}",
            self.BEAT_SCORE_NUMBER_COLOR, self.COLOR_TEXT_OUTLINE, 2
        )
        elapsed = time.time() - self.beat_score_start
        self._draw_animated(number_surf, (self.SCREEN_W // 2, self.BEAT_SCORE_NUMBER_Y), 0.0, elapsed)

        if not self._beat_score_spark_spawned:
            count, speed, lifetime, size, gravity = self._apply_particle_multipliers(
                self.BEAT_SCORE_SPARK_COUNT, self.BEAT_SCORE_SPARK_SPEED_RANGE,
                self.BEAT_SCORE_SPARK_LIFETIME_RANGE, self.BEAT_SCORE_SPARK_SIZE_RANGE,
                self.BEAT_SCORE_SPARK_GRAVITY,
            )
            self._beat_score_spark_burst = ParticleBurst(
                (self.SCREEN_W // 2, self.BEAT_SCORE_NUMBER_Y),
                count, self.BEAT_SCORE_SPARK_COLORS,
                speed, lifetime, size, gravity=gravity,
            )
            self._beat_score_spark_spawned = True
        if self._beat_score_spark_burst is not None:
            self._beat_score_spark_burst.draw(self.screen)

        # Kozvetlenul a kijelzore rajzoljuk, betunkent: a szeles kozos
        # SRCALPHA "block" surface 32 bites ARM-on (Pi 3B+) Bus Error-t okozott
        # a render_beat_score-ban (crash-loop a BEAT_SCORE kepernyon).
        blit_outlined_text_spaced_centered(
            self.screen, self.font_beat_player, top_entry["name"],
            self.BEAT_SCORE_PLAYER_COLOR, self.COLOR_TEXT_OUTLINE,
            (self.SCREEN_W // 2, self.BEAT_SCORE_PLAYER_Y), 2,
            extra_spacing=self.BEAT_SCORE_PLAYER_LETTER_SPACING,
        )

        self.screen.blit(self.thx_vignette, (0, 0))


    def render_press_start(self):
        """Attract-mode "Press Start to Play!" képernyő: zöld sugárirányú
        háttér (bg640.png, ugyanaz, mint a SUMMARY/FINAL_SCORES képernyőn),
        rajta lélegzésszerűen pulzáló (fel-le méretező) felirat."""
        if not self.active:
            return

        self.screen.blit(self.summary_bg, (0, 0))

        if self._press_start_cache is None:
            line_surfaces = [
                build_outlined_text_surface(
                    self.font_press_start, line, (255, 255, 255), self.COLOR_TEXT_OUTLINE, 3
                )
                for line in self.PRESS_START_LINES
            ]
            # NE egy kozos SRCALPHA "block" feluletre komponaljuk ossze a
            # sorokat (lasd render_special_thanks kommentje - 32 bites
            # ARM-on Bus Error-t okoz a szeles SRCALPHA-ra-SRCALPHA blit).
            # Helyette minden sort kulon tarolunk, a teljes "block" kozepehez
            # viszonyitott fuggoleges eltolassal, es pulzalaskor mindegyiket
            # kulon-kulon skalazzuk/rajzoljuk kozvetlenul a kepernyore.
            total_h = sum(s.get_height() for s in line_surfaces) + self.PRESS_START_LINE_GAP * (len(line_surfaces) - 1)
            offsets = []
            y = 0
            for s in line_surfaces:
                offsets.append((y + s.get_height() / 2) - total_h / 2)
                y += s.get_height() + self.PRESS_START_LINE_GAP
            self._press_start_cache = list(zip(line_surfaces, offsets))

        scale = self._cosine_pulse_scale(
            self.PRESS_START_PULSE_PERIOD_SEC, self.PRESS_START_PULSE_MIN_SCALE, self.PRESS_START_PULSE_MAX_SCALE
        )

        center_x = self.SCREEN_W // 2
        center_y = self.SCREEN_H // 2
        for surf, offset in self._press_start_cache:
            self._blit_scaled_centered(surf, (center_x, center_y + offset * scale), scale)


    def render_special_thanks(self, names):
        """Special Thanks képernyő: htr (ThanksBgr.png) -> felfelé görgetett
        névlista -> vignette (Thanksframe.png) legfelül (BLEND_MULT-tal
        besötétítve a szélek). A cím a képernyő közepéről indul, és a teljes
        THX_SCROLL_DURATION_SEC alatt lineárisan (nincs easing) felfelé
        csúszik, amíg az utolsó sor a cím induló pozíciójára nem ér.

        names: a szerviz menüben szerkeszthető névlista (a "Special Thanks
        to" cím mindig fix, elé kerül)."""
        if not self.active:
            return

        now = time.time()
        if self.thx_scroll_start is None:
            self.thx_scroll_start = now
        elapsed = now - self.thx_scroll_start

        self.screen.blit(self.thx_background, (0, 0))

        lines = ("Special Thanks to",) + tuple(names)

        if self._thx_text_cache is None:
            line_surfaces = [
                build_outlined_text_surface(
                    self.font_thx, line, (255, 255, 255), self.COLOR_TEXT_OUTLINE, 3
                )
                for line in lines
            ]
            # NE egy szeles kozos SRCALPHA "block" feluletre komponaljuk ossze
            # a sorokat, majd azt blit-eljuk egyben - ez 32 bites ARM-on
            # (armv7l/armv6l) Bus Error-t okoz szeles (~500px+) SRCALPHA-ra-
            # SRCALPHA blitnel (ugyanaz a kategoria hardveres/SDL-bug, mint a
            # mar ismert smoothscale/blur ARM-problema). Helyette minden sort
            # KULON, kozvetlenul a kepernyore (self.screen, ami NEM SRCALPHA)
            # rajzolunk - ez mar bizonyítottan biztonsagos minta a tobbi
            # kepernyon.
            self._thx_text_cache = line_surfaces
            self._thx_line_gap = round(self.font_thx.get_linesize() * self.THX_LINE_SPACING_MULT)
            self._thx_line_count = len(lines)

        line_surfaces = self._thx_text_cache
        progress = min(elapsed / self.THX_SCROLL_DURATION_SEC, 1.0)
        scroll_distance = self._thx_line_gap * (self._thx_line_count - 1)
        y_offset = progress * scroll_distance

        first_line_center_y = (self.SCREEN_H // 2) - y_offset
        for i, s in enumerate(line_surfaces):
            line_center_y = first_line_center_y + i * self._thx_line_gap
            self.screen.blit(s, s.get_rect(center=(self.SCREEN_W // 2, line_center_y)))

        self.screen.blit(self.thx_vignette, (0, 0))


    def _draw_service_line(self, text, y, selected):
        color = (255, 230, 90) if selected else (220, 220, 225)
        prefix = "> " if selected else "  "
        surf = self.font_service_item.render(prefix + text, True, color)
        self.screen.blit(surf, (30, y))

    # --- Ablakozott listak ---------------------------------------------
    #
    # A vaszon 640x480: a lista 80-nal kezdodik, es 390 alatt mar a
    # statuszsor (398), a hint (428) es a gomb-legenda (460) all. Ablakozas
    # nelkul egy hosszabb lista egyszeruen beleir ezekbe, a kurzor pedig
    # elsetal olyan sorra, amit nem is latni - egy panelhazi WiFi-szkenbol
    # konnyen jon 20+ halozat. A fomenu 12 eleme is epp a hatarra er.
    LIST_TOP_Y = 80
    LIST_LINE_H = 28
    LIST_BOTTOM_Y = 390

    def _list_rows(self, top_y=None, line_h=None):
        """Hany sor fer el a cim es a statusz/hint sav kozott."""
        top = self.LIST_TOP_Y if top_y is None else top_y
        magassag = self.LIST_LINE_H if line_h is None else line_h
        return max(1, (self.LIST_BOTTOM_Y - top) // magassag)

    @staticmethod
    def list_window(count, cursor, rows):
        """Az ablak elso elemenek indexe.

        A kurzort kozepen tartja, de a lista ket vegen nem hagy ures
        helyet: igy a legelso es legutolso elem a sajat helyen latszik,
        nem a kepernyo kozepere kuszva.
        """
        if count <= rows:
            return 0
        return max(0, min(cursor - rows // 2, count - rows))

    def _draw_service_list(self, labels, cursor, top_y=None, line_h=None,
                           rows=None):
        """Szoveges lista ablakozva, a vegen helyzetjelzovel.

        A helyzetjelzo csak akkor jelenik meg, ha tenyleg nem fer ki
        minden - kulonben csak zajt adna a rovid listakhoz.
        """
        top = self.LIST_TOP_Y if top_y is None else top_y
        magassag = self.LIST_LINE_H if line_h is None else line_h
        darab = len(labels)
        sorok = self._list_rows(top, magassag) if rows is None else rows
        jelzo = darab > sorok
        if jelzo:
            # A helyzetjelzonek sajat sor kell, kulonben a statuszsorba ir.
            sorok = max(1, sorok - 1)
        kezdet = self.list_window(darab, cursor, sorok)
        for i in range(kezdet, min(darab, kezdet + sorok)):
            self._draw_service_line(labels[i], top + (i - kezdet) * magassag,
                                    i == cursor)
        if jelzo:
            self._draw_service_line(
                "-- %d / %d --" % (cursor + 1, darab),
                top + sorok * magassag, False)

    # A szovegbeviteli kerek szelessege. Paratlan, hogy a kijelolt token
    # pontosan kozepen alljon, es annyi, amennyi 640 px-en meg olvashato.
    TEXT_WHEEL_SPAN = 11

    def _draw_text_wheel(self, entry, y, area=None):
        """A negy gombos szovegbevitel kereke: egy vizszintes szalag, a
        kijelolt token kozepen kiemelve. A kerek koruljar, ezert a szalag
        ket vege is korbefordul - igy latszik, mi jon a vegek utan."""
        elemek = entry.visible(7 if area else self.TEXT_WHEEL_SPAN)
        if not elemek:
            return
        x, width = area or (0, self.SCREEN_W)
        kozep_x = x + width // 2
        lepes = min(52, width // 8) if area else 52
        bal = kozep_x - (len(elemek) - 1) * lepes // 2
        for i, (cimke, kijelolt) in enumerate(elemek):
            szin = (self.SERVICE_GOLD if kijelolt else self.SERVICE_MUTED) if area else (
                (255, 230, 90) if kijelolt else (150, 150, 165))
            surf = self.font_service_item.render(cimke, True, szin)
            rect = surf.get_rect(center=(bal + i * lepes, y))
            if kijelolt:
                pygame.draw.rect(self.screen, (56, 44, 31) if area else (70, 70, 85),
                                 rect.inflate(16, 10), border_radius=4)
                self.screen.blit(
                    self.font_service_item.render(cimke, True, szin), rect)
            else:
                self.screen.blit(surf, rect)

    def _draw_text_entry_screen(self, controller, cimke, y, line_h):
        """A harom szoveges kepernyo (Thanks nev, WiFi SSID, jelszo) kozos
        kinezete. Visszaadja a hint-sort."""
        entry = controller.text_entry
        self._draw_service_line(cimke, y, False)
        self._draw_service_line(entry.display_text() + "_", y + line_h, True)
        self._draw_service_line(
            "%d / %d karakter" % (len(entry.text), entry.max_length),
            y + line_h * 2, False)
        self._draw_text_wheel(entry, y + line_h * 4 + 10)
        return "A kerek ismetelve nyomva gyorsul."

    # --- Fejlec: hol vagyok ------------------------------------------
    #
    # Csak a kepernyo neve allt itt, pedig a menu negy szintig megy
    # (fomenu -> diagnosztika -> WiFi -> szken). A gep elott, negy gombbal
    # navigalva nem trivialis kitalalni, hol tartasz, es a piros gomb
    # hova fog visszavinni.

    SERVICE_TITLES = {
        "main": "SZERVIZ",
        "hiscore_edit": "HISCORE",
        "confirm": "MEGEROSITES",
        "thanks_edit": "SPECIAL THANKS",
        "thanks_add_input": "UJ NEV",
        "input_test": "INPUT TESZT",
        "serial_monitor": "SERIAL MONITOR",
        "particle_editor": "PARTICLE",
        "minigame_difficulty": "MINIGAME DIFFICULTY",
        "diagnostics": "DIAGNOSZTIKA",
        "logs": "NAPLÓK",
        "game_content": "JÁTÉK ÉS TARTALOM",
        "editors": "SZERKESZTŐK",
        "system": "RENDSZER",
        "light_test": "LIGHT TEST",
        "analog_test": "ANALOG TESZT",
        "version_info": "VERZIO",
        "updates": "FRISSÍTÉSEK ÉS VERZIÓK",
        "arduino_ports": "ARDUINO-PORTOK",
        "arduino_bind": "PORT HOZZÁRENDELÉSE",
        "gui_update": "GUI FRISSITES",
        "shutdown_confirm": "LEALLITAS",
        "wifi": "HALOZAT",
        "wifi_profile": "MUVELETEK",
        "wifi_scan": "LATHATO HALOZATOK",
        "wifi_add_ssid": "UJ HALOZAT - NEV",
        "wifi_add_psk": "JELSZO",
    }

    # Kinek a gyereke - ebbol all ossze a cim-lanc. A "confirm" nem szerepel:
    # barhonnan johet, ezert a hivo kepernyojet (confirm_back) hasznaljuk.
    SERVICE_PARENT = {
        "arduino_ports": "system",
        "arduino_bind": "arduino_ports",
        "thanks_add_input": "thanks_edit",
        "wifi_profile": "wifi",
        "wifi_scan": "wifi",
        "wifi_add_ssid": "wifi_scan",
    }

    def service_breadcrumb(self, controller):
        """A cim-lanc a fomenutol a jelenlegi kepernyoig."""
        kepernyo = controller.screen
        if kepernyo == "confirm":
            # A megerosites barhonnan johet; a hivo kepernyoje a helye.
            kepernyo = getattr(controller, "confirm_back", "main") or "main"
            lanc = [self.SERVICE_TITLES.get("confirm", "MEGEROSITES")]
        else:
            lanc = []
        latott = set()
        while kepernyo and kepernyo not in latott:
            latott.add(kepernyo)
            cim = self.SERVICE_TITLES.get(kepernyo)
            if cim:
                lanc.insert(0, cim)
            # A fomenunek nincs szuloje, ezert a .get() allitja meg a
            # jarast; a latott-halmaz pedig egy elirt szulo-bejegyzes
            # okozta vegtelen ciklust fog meg - az a gepet FAGYASZTANA.
            parent = self.SERVICE_PARENT.get(kepernyo)
            if kepernyo == "wifi_add_psk":
                parent = "wifi_add_ssid" if getattr(controller, "wifi_add_hidden", False) else "wifi_scan"
            if parent is None and kepernyo != "main":
                parent = controller.PARENT_SCREENS.get(kepernyo, "main")
            kepernyo = parent
        return lanc

    HEADER_X = 30
    HEADER_GAP = 8
    HEADER_TRUNCATED = "..."

    def _header_parts(self, lanc):
        """(felulet, utolso) parok a cim-lanchoz.

        A lanc elejet halvanyabban es kisebben, a jelenlegi kepernyot
        feheren, nagyban: igy egy pillantasbol latszik, hol all az ember.
        """
        reszek = []
        for i, cim in enumerate(lanc):
            utolso = i == len(lanc) - 1
            betu = (self.font_service_title if utolso
                    else self.font_service_item)
            szin = (255, 255, 255) if utolso else (135, 135, 150)
            reszek.append((betu.render(cim, True, szin), utolso))
        return reszek

    def _draw_service_header(self, controller, jobb_foglalt=0):
        lanc = self.service_breadcrumb(controller)
        jobb_szel = self.SCREEN_W - self.HEADER_X - jobb_foglalt
        nyil = self.font_service_item.render(">", True, (95, 95, 110))
        koz = nyil.get_width() + 2 * self.HEADER_GAP
        while True:
            reszek = self._header_parts(lanc)
            szeles = (sum(f.get_width() for f, _u in reszek)
                      + (len(reszek) - 1) * koz)
            if self.HEADER_X + szeles <= jobb_szel or len(lanc) <= 1:
                break
            # Ami nem fer ki, az a lanc ELEJE - a jelenlegi kepernyo neve
            # sosem eshet le rola, mert pont az a fontos informacio.
            if lanc[0] == self.HEADER_TRUNCATED:
                lanc = [self.HEADER_TRUNCATED] + lanc[2:]
            else:
                lanc = [self.HEADER_TRUNCATED] + lanc[1:]
        x = self.HEADER_X
        for felulet, utolso in reszek:
            self.screen.blit(felulet, (x, 24 if utolso else 30))
            x += felulet.get_width() + self.HEADER_GAP
            if not utolso:
                self.screen.blit(nyil, (x, 30))
                x += nyil.get_width() + self.HEADER_GAP
        pygame.draw.line(self.screen, (80, 80, 90), (30, 60),
                         (self.SCREEN_W - 30, 60), 2)

    def _service_text(self, text, font, color, x, y, width):
        if font.size(text)[0] > width:
            while text and font.size(text + "…")[0] > width:
                text = text[:-1]
            text = text.rstrip() + "…"
        self.screen.blit(font.render(text, True, color), (x, y))

    SERVICE_INK = (246, 241, 232)
    SERVICE_MUTED = (177, 175, 169)
    SERVICE_GOLD = (255, 207, 121)
    SERVICE_MINT = (154, 227, 188)
    SERVICE_RED = (255, 161, 147)
    SERVICE_BORDER = (53, 57, 61)
    SERVICE_PANEL = (27, 30, 34)

    def _draw_service_panel(self, x, width):
        panel = pygame.Rect(x, 85, width, 302)
        pygame.draw.rect(self.screen, self.SERVICE_PANEL, panel, border_radius=12)
        pygame.draw.rect(self.screen, self.SERVICE_BORDER, panel, width=1, border_radius=12)

    def _draw_service_frame_header(self, controller):
        self._service_text("C N C   P I N B A L L", self.font_service_hint,
                           self.SERVICE_GOLD, 24, 14, 240)
        self._service_text("Szervizmenü", self.font_service_title, self.SERVICE_INK, 24, 34, 300)
        pygame.draw.line(self.screen, self.SERVICE_BORDER, (24, 72), (615, 72))
        name, strength, network_label = controller.network_indicator()
        network_blue = (139, 195, 255)
        # Concentric arcs share the same centre as the signal dot.
        for index, radius in enumerate((6, 11, 16)):
            color = network_blue if name and strength >= (1, 40, 70)[index] else self.SERVICE_BORDER
            pygame.draw.arc(self.screen, color, (227 - radius, 45 - radius,
                                                 2 * radius, 2 * radius),
                            0.65, 2.49, 2)
        pygame.draw.circle(self.screen, network_blue if name else self.SERVICE_MUTED, (227, 45), 2)
        if name:
            self._service_text(name, self.font_service_item, network_blue, 251, 25, 182)
            self._service_text(network_label, self.font_service_hint, self.SERVICE_MUTED, 251, 47, 182)
        else:
            self._service_text(network_label, self.font_service_hint, self.SERVICE_MUTED, 251, 36, 182)
        if not self._draw_idle_countdown(controller):
            for index, (panel, message, available) in enumerate(controller.arduino_labels()):
                y = 27 + index * 21
                color = self.SERVICE_MINT if available else self.SERVICE_MUTED
                pygame.draw.circle(self.screen, color, (451, y + 7), 4)
                self._service_text(f"{panel} · {message}", self.font_service_hint,
                                   color, 463, y, 155)

    def _draw_service_frame_footer(self, controller, message="", color=None):
        if message:
            self._service_text(message, self.font_service_item, color or self.SERVICE_MINT,
                               25, 401, 590)
        pygame.draw.line(self.screen, self.SERVICE_BORDER, (24, 437), (615, 437))
        self._draw_button_legend(controller)

    def _draw_service_panel_row(self, label, x, y, width, active=False,
                                dim=False, danger=False, detail="", locked=False, height=34):
        if active or dim:
            pygame.draw.rect(self.screen, (56, 44, 31) if active else (38, 37, 37),
                             (x, y, width, height), border_radius=7)
            if active:
                pygame.draw.rect(self.screen, self.SERVICE_GOLD, (x + 1, y + 7, 3, height - 14),
                                 border_radius=2)
        color = self.SERVICE_RED if danger else self.SERVICE_GOLD if active or dim else self.SERVICE_INK
        right = x + width - 12
        if locked:
            pygame.draw.arc(self.screen, color, (right - 10, y + 7, 8, 10), 0, math.pi, 2)
            pygame.draw.rect(self.screen, color, (right - 12, y + 12, 12, 8), 2, border_radius=2)
            right -= 19
        if detail:
            detail_width = self.font_service_hint.size(detail)[0]
            self._service_text(detail, self.font_service_hint, self.SERVICE_MUTED,
                               right - detail_width, y + 8, detail_width)
            right -= detail_width + 10
        self._service_text(label, self.font_service_item, color, x + 12, y + 6, right - x - 12)

    def _draw_service_overview(self, controller):
        ink, muted = self.SERVICE_INK, self.SERVICE_MUTED
        gold, mint, border = self.SERVICE_GOLD, self.SERVICE_MINT, self.SERVICE_BORDER
        root_menu = controller.screen == "main"
        group = controller.MAIN_ITEMS[controller.cursor][0] if root_menu else controller.screen
        main_target = "system" if group == "updates" else group
        title = dict(controller.MAIN_ITEMS).get(group, "Frissítések és verziók")
        self._draw_service_panel(24, 200)
        self._draw_service_panel(240, 376)
        self._draw_service_frame_header(controller)
        row = self._draw_service_panel_row

        for index, (target, label) in enumerate(controller.MAIN_ITEMS):
            y = 96 + index * 38 + (15 if target in ("exit", "shutdown_confirm") else 0)
            if target == "exit":
                pygame.draw.line(self.screen, border, (36, y - 7), (212, y - 7))
            row(label, 33, y, 182, root_menu and target == main_target,
                not root_menu and target == main_target, target == "shutdown_confirm")

        self._service_text(title, self.font_service_title, ink, 257, 103, 342)
        if group == "shutdown_confirm":
            self._service_text("Biztosan leállítod a Raspberry Pi-t?",
                               self.font_service_item, muted, 257, 151, 342)
            if not root_menu:
                row("Mégse / vissza", 251, 182, 354, controller.shutdown_cursor == 0)
                row("Igen, leállítás", 251, 221, 354, controller.shutdown_cursor == 1,
                    danger=True)
            self._service_text("A tápot a Pi leállása után kapcsold ki.",
                               self.font_service_hint, muted, 257, 278, 342)
        elif group == "exit":
            self._service_text("Visszatérés az attract képernyőre.",
                               self.font_service_item, muted, 257, 151, 342)
        else:
            for index, (_, label) in enumerate(controller.group_items(group)):
                row(label, 251, 145 + index * 37, 354,
                    not root_menu and index == controller.cursor)
            if group == "logs":
                message, recording = controller.sensor_logging_status()
                color = mint if recording else gold
                pygame.draw.line(self.screen, border, (257, 337), (598, 337))
                pygame.draw.circle(self.screen, color, (264, 359), 4)
                self._service_text(message, self.font_service_hint, color, 276, 351, 317)
        if root_menu:
            now = pygame.time.get_ticks()
            previous = getattr(self, "_service_preview_group", group)
            if previous != group:
                self._service_preview_changed = now
            self._service_preview_group = group
            elapsed = now - getattr(self, "_service_preview_changed", now - 120)
            if elapsed < 120:
                veil = pygame.Surface((354, 273))
                veil.fill((27, 30, 34))
                veil.set_alpha(round(66 * (1 - elapsed / 120)))
                self.screen.blit(veil, (251, 100))
        else:
            self._service_preview_group = main_target
            self._service_preview_changed = -120
        self._draw_service_frame_footer(controller, controller.status_message)

    def _draw_service_wifi(self, controller):
        screen = controller.screen
        is_entry = screen in ("wifi_add_ssid", "wifi_add_psk")
        status = controller.network_status
        if status is None:
            status = controller.wifi_status
        self._draw_service_frame_header(controller)
        muted, ink = self.SERVICE_MUTED, self.SERVICE_INK
        small, item, title = self.font_service_hint, self.font_service_item, self.font_service_title
        text = self._service_text

        if is_entry:
            self._draw_service_panel(24, 178)
            self._draw_service_panel(218, 398)
            text("Hálózat", title, ink, 40, 103, 146)
            text(controller.wifi_add_ssid if screen == "wifi_add_psk" else "Rejtett hálózat",
                 item, self.SERVICE_GOLD, 40, 154, 146)
            text("Wi-Fi-jelszó" if screen == "wifi_add_psk" else "Hálózat neve (SSID)",
                 title, ink, 235, 103, 364)
            entry = controller.text_entry
            pygame.draw.rect(self.screen, (36, 40, 45), (235, 149, 364, 44), border_radius=8)
            display = entry.display_text()
            if item.size(display + "_")[0] > 335:
                while item.size("…" + display + "_")[0] > 335:
                    display = display[1:]
                display = "…" + display
            text(display + "_", item, self.SERVICE_GOLD, 247, 161, 339)
            if not controller.wifi_joining:
                group = getattr(entry, "group", None)
                hint = (f"Karaktercsoport · {group}" if group else "Válassz karaktercsoportot"
                        if screen == "wifi_add_psk" else "Írd be az SSID-t")
                text(hint, small, muted, 235, 210, 364)
                self._draw_text_wheel(entry, 262, area=(235, 364))
                if screen == "wifi_add_psk":
                    text("Mód · csoportváltás   DEL · törlés", small, muted, 235, 313, 364)
                    text("Mutat · 3 mp   OK · csatlakozás", small, muted, 235, 338, 364)
        else:
            self._draw_service_panel(24, 348)
            self._draw_service_panel(388, 228)
            headings = {"wifi": "Wi-Fi", "wifi_scan": "Elérhető hálózatok",
                        "wifi_profile": "Mentett hálózat", "confirm": "Megerősítés"}
            text(headings[screen], title, ink, 40, 103, 273)
            text("Kapcsolat", title, ink, 405, 103, 196)
            name = status.get("ssid") or status.get("profile")
            text(name or "Nincs Wi-Fi kapcsolat", item,
                 self.SERVICE_MINT if name else muted, 405, 147, 195)
            if name:
                if status.get("signal"):
                    text(f"Jelerősség · {status['signal']}%", small, muted, 405, 176, 195)
                if status.get("ip"):
                    text(f"IP · {status['ip'].split('/')[0]}", small, muted, 405, 200, 195)
            if status.get("tailscale_ip"):
                pygame.draw.line(self.screen, self.SERVICE_BORDER, (405, 231), (599, 231))
                text("Tailscale", small, muted, 405, 247, 195)
                text(status["tailscale_ip"], item, ink, 405, 267, 195)
                if status.get("tailscale_state"):
                    text(status["tailscale_state"], small, muted, 405, 294, 195)
            if (status.get("metered") or "").lower() in ("yes", "1", "true"):
                text("Forgalomkorlátos · mobiladat", small, self.SERVICE_GOLD, 405, 346, 195)

            if screen == "confirm":
                text(controller.confirm_question, item, ink, 40, 147, 315)
                for index, (label, active) in enumerate(controller.confirm_lines()[2:4]):
                    self._draw_service_panel_row(label, 33, 187 + index * 36, 330, active,
                                                 danger=index == 1)
                text(controller.confirm_detail, small, muted, 40, 283, 315)
            else:
                top = 140
                if screen == "wifi":
                    rows = [(label, "", False) for _, label, _ in controller.get_wifi_items()]
                elif screen == "wifi_scan":
                    rows = controller.wifi_scan_rows()
                    if not controller.wifi_networks and not controller.wifi_busy_label:
                        text("Nem található Wi-Fi-hálózat.", small, muted, 40, 139, 315)
                        top = 170
                else:
                    text(controller.wifi_profile_name, item, self.SERVICE_GOLD, 40, 146, 315)
                    top = 178
                    rows = [(label, "", False) for _, label in controller.get_wifi_profile_items()]
                visible = (374 - top) // 29
                start = self.list_window(len(rows), controller.cursor, visible)
                if len(rows) > visible:
                    counter = f"{controller.cursor + 1} / {len(rows)}"
                    counter_width = small.size(counter)[0]
                    text(counter, small, muted, 354 - counter_width, 111, counter_width)
                for index in range(start, min(start + visible, len(rows))):
                    label, detail, locked = rows[index]
                    self._draw_service_panel_row(label, 33, top + (index - start) * 29,
                                                 330, index == controller.cursor, detail=detail,
                                                 locked=locked, height=28)

        error = controller.wifi_error.splitlines()
        message = controller.wifi_busy_label or (error[0] if error else controller.status_message)
        color = self.SERVICE_GOLD if controller.wifi_busy_label else self.SERVICE_RED if error else None
        self._draw_service_frame_footer(controller, message, color)

    def render_service_menu(self, controller):
        """A kétpaneles menü és a szervizeszközök megjelenítése."""
        if not self.active:
            return

        self.screen.fill(self.SERVICE_MENU_BG_COLOR)
        if (controller.screen in ("main", "shutdown_confirm")
                or controller.screen in controller.GROUP_ITEMS):
            self._draw_service_overview(controller)
            return
        if (controller.screen.startswith("wifi") or
                controller.screen == "confirm" and controller.confirm_back.startswith("wifi")):
            self._draw_service_wifi(controller)
            return

        # Eloszor a visszaszamlalas, hogy a cim-lanc tudja, mennyi hely
        # marad neki jobbra - igy a ketto sosem ir egymasra.
        foglalt = self._draw_idle_countdown(controller)
        self._draw_service_header(controller, foglalt)

        y = 80
        line_h = 28
        hint = ""

        if controller.screen == "arduino_ports":
            self._draw_service_list(controller.arduino_port_rows(), controller.cursor, y, line_h)
            hint = "Válassz panelt a kézi port-hozzárendeléshez."

        elif controller.screen == "arduino_bind":
            rows = [f"{board.address} · {board.label}"
                    for board in getattr(controller, "arduino_candidates", ())]
            self._draw_service_list(rows, controller.cursor, y, line_h)
            hint = f"Válaszd ki a(z) {controller.arduino_binding_label()} USB-portját."

        elif controller.screen == "gui_update":
            worker = controller.gui_update_worker
            if worker is None:
                lines = ["GUI letoltes a Git repobol (csak fast-forward).",
                         "A helyi kod/asset modositasokat nem irjuk felul."]
                hint = ""
            else:
                lines = worker.get_lines()[-10:]
                hint = "" if worker.done else "Frissites folyamatban..."
            for i, line in enumerate(lines):
                self._draw_service_line(line[:70], y + i * line_h, False)

        elif controller.screen == "hiscore_edit":
            # Ket hasabos sorok (nev balra, pontszam jobbra), ezert itt
            # kezzel ablakozunk - a torles-sor az ablak resze, kulonben
            # legorgetve elerhetetlen lenne.
            scores = controller.score_manager.scores
            reset_index = len(scores)
            darab = reset_index + 1
            sorok = self._list_rows(y, line_h)
            kezdet = self.list_window(darab, controller.cursor, sorok)
            for i in range(kezdet, min(darab, kezdet + sorok)):
                selected = i == controller.cursor
                row_y = y + (i - kezdet) * line_h
                if i == reset_index:
                    self._draw_service_line("OSSZES HISCORE TORLESE",
                                            row_y, selected)
                    continue
                entry = scores[i]
                color = (255, 230, 90) if selected else (220, 220, 225)
                left_surf = self.font_service_item.render(
                    f"{'> ' if selected else '  '}{i + 1:2d}.  {entry['name']:<4}", True, color
                )
                self.screen.blit(left_surf, (30, row_y))
                score_surf = self.font_service_item.render(f"{entry['score']:,}", True, color)
                score_rect = score_surf.get_rect(right=self.SCREEN_W - 30, top=row_y)
                self.screen.blit(score_surf, score_rect)
            hint = ""

        elif controller.screen == "confirm":
            # A sorrend es az alapertek a vezerloben van (confirm_lines):
            # igy a "Megse" elso helye nem a renderer jolelken mulik.
            for i, (szoveg, kijelolt) in enumerate(controller.confirm_lines()):
                if szoveg:
                    self._draw_service_line(szoveg, y + i * line_h, kijelolt)
            hint = ""

        elif controller.screen == "thanks_edit":
            names = controller.thanks_manager.names
            if not names:
                self._draw_service_line("(nincs meg nev)", y, False)
            # A felvetel-sor a lista resze: igy a sok nev vegere gorgetve
            # is elerheto marad.
            sorok = ["%d. %s" % (i + 1, nev) for i, nev in enumerate(names)]
            sorok.append(">> UJ NEV FELVETELE")
            self._draw_service_list(sorok, controller.cursor,
                                    y if names else y + line_h, line_h)
            hint = ""

        elif controller.screen == "thanks_add_input":
            hint = self._draw_text_entry_screen(
                controller, "Uj nev:", y, line_h)

        elif controller.screen == "input_test":
            now = time.time()
            events = list(reversed(controller.recent_events))
            if not events:
                self._draw_service_line("(meg nincs esemeny)", y, False)
            for i, (ts, kind) in enumerate(events):
                ago = now - ts
                self._draw_service_line(f"{kind:<18} {ago:5.1f}s", y + i * line_h, i == 0)
            hint = ""

        elif controller.screen == "serial_monitor":
            now = time.time()
            if controller.serial_reader is None:
                self._draw_service_line("(nincs soros kapcsolat konfiguralva)", y, False)
            else:
                raw_lines = list(reversed(controller.serial_reader.get_raw_log()))
                if not raw_lines:
                    self._draw_service_line("(meg nem erkezett adat)", y, False)
                max_rows = 13
                for i, (ts, line) in enumerate(raw_lines[:max_rows]):
                    ago = now - ts
                    display = line if len(line) <= 40 else line[:37] + "..."
                    self._draw_service_line(f"{ago:5.1f}s  {display}", y + i * line_h, i == 0)
            hint = ""

        elif controller.screen == "particle_editor":
            ps = controller.particle_settings
            keys = ps.keys_in_order()
            row_h = 54
            bar_x = 30
            bar_w = self.SCREEN_W - 60
            bar_h = 14
            for i, key in enumerate(keys):
                row_y = y + i * row_h
                selected = i == controller.cursor
                color = (255, 230, 90) if selected else (220, 220, 225)
                value = ps.values[key]
                lo, hi, _step = ps.RANGES[key]
                label_surf = self.font_service_item.render(
                    f"{'> ' if selected else '  '}{ps.LABELS[key]}: {value:.1f}x", True, color
                )
                self.screen.blit(label_surf, (bar_x, row_y))
                bar_y = row_y + 26
                pygame.draw.rect(self.screen, (60, 60, 68), (bar_x, bar_y, bar_w, bar_h))
                frac = max(0.0, min(1.0, (value - lo) / (hi - lo)))
                fill_w = int(bar_w * frac)
                if fill_w > 0:
                    pygame.draw.rect(self.screen, color, (bar_x, bar_y, fill_w, bar_h))
                pygame.draw.rect(self.screen, (140, 140, 150), (bar_x, bar_y, bar_w, bar_h), 2)

            # Elo elonezet: folyamatosan ujrainduló reszecske-robbanas a
            # kepernyo aljan, hogy azonnal lassuk a hangolt ertekek hatasat.
            now = time.time()
            if self._particle_editor_next_spawn is None or now >= self._particle_editor_next_spawn:
                p_count, p_speed, p_lifetime, p_size, p_gravity = self._apply_particle_multipliers(
                    self.BEAT_SCORE_SPARK_COUNT, self.BEAT_SCORE_SPARK_SPEED_RANGE,
                    self.BEAT_SCORE_SPARK_LIFETIME_RANGE, self.BEAT_SCORE_SPARK_SIZE_RANGE,
                    self.BEAT_SCORE_SPARK_GRAVITY,
                )
                self._particle_editor_burst = ParticleBurst(
                    (self.SCREEN_W // 2, self.SCREEN_H - 80),
                    p_count, self.BEAT_SCORE_SPARK_COLORS, p_speed, p_lifetime, p_size, gravity=p_gravity,
                )
                self._particle_editor_next_spawn = now + max(0.4, p_lifetime[1] * 0.8)
            if self._particle_editor_burst is not None:
                self._particle_editor_burst.draw(self.screen)

            reset_row = controller.particle_reset_row()
            self._draw_service_line(">> ALAPERTELMEZESEK VISSZAALLITASA",
                                    y + reset_row * row_h,
                                    controller.cursor == reset_row)
            hint = ""

        elif controller.screen == "minigame_difficulty":
            settings = controller.minigame_settings
            if settings is None:
                self._draw_service_line("(minigame settings nem elerheto)", y, False)
            else:
                games = settings.GAMES
                row_h = 92
                bar_x = 46
                bar_w = self.SCREEN_W - 92
                bar_y_offset = 38
                positions = settings.MAX_DIFFICULTY - settings.MIN_DIFFICULTY
                for i, (game_id, game_label) in enumerate(games):
                    row_y = y + i * row_h
                    selected = i == controller.cursor
                    color = (255, 230, 90) if selected else (220, 220, 225)
                    level = settings.get_difficulty(game_id)
                    level_label = settings.difficulty_label(game_id)
                    name_surf = self.font_service_item.render(
                        f"{'> ' if selected else '  '}{game_label}", True, color
                    )
                    self.screen.blit(name_surf, (30, row_y))
                    value_surf = self.font_service_item.render(level_label, True, color)
                    self.screen.blit(
                        value_surf,
                        value_surf.get_rect(right=self.SCREEN_W - 30, top=row_y),
                    )

                    bar_y = row_y + bar_y_offset
                    pygame.draw.line(
                        self.screen, (95, 95, 112),
                        (bar_x, bar_y), (bar_x + bar_w, bar_y), 5,
                    )
                    for step in range(settings.MIN_DIFFICULTY, settings.MAX_DIFFICULTY + 1):
                        fraction = (step - settings.MIN_DIFFICULTY) / positions
                        tick_x = round(bar_x + bar_w * fraction)
                        tick_color = (100, 210, 120) if step == 0 else (145, 145, 158)
                        radius = 5
                        if step == level:
                            tick_color = color
                            radius = 9
                        pygame.draw.circle(self.screen, tick_color, (tick_x, bar_y), radius)
                        pygame.draw.circle(self.screen, (20, 20, 30), (tick_x, bar_y), radius, 2)

                    left = self.font_service_hint.render("ALMOST ENDLESS", True, (125, 185, 135))
                    normal = self.font_service_hint.render("NORMAL", True, (150, 150, 165))
                    right = self.font_service_hint.render("VERY HARD", True, (210, 130, 130))
                    labels_y = bar_y + 14
                    self.screen.blit(left, (bar_x, labels_y))
                    self.screen.blit(normal, normal.get_rect(centerx=self.SCREEN_W // 2, top=labels_y))
                    self.screen.blit(right, right.get_rect(right=bar_x + bar_w, top=labels_y))
                reset_row = len(games)
                self._draw_service_line(">> MINDET NORMAL-RA",
                                        y + reset_row * row_h,
                                        controller.cursor == reset_row)
            hint = ""

        elif controller.screen == "analog_test":
            names = controller.analog_names
            values = controller.analog_values
            thresholds = controller.analog_thresholds
            if not names:
                self._draw_service_line("Varakozas a firmware valaszara...", y, False)
                self._draw_service_line(
                    "(csak attract modban indul; R: kapcsolat ujraprobalasa)",
                    y + line_h * 2, False,
                )
            else:
                # Fejlec
                self._draw_service_line(
                    f"{'Szenzor':<14}{'Mert':>7}{'Kuszob':>9}   Allapot",
                    y, False,
                )
                for i, name in enumerate(names):
                    value = values[i] if i < len(values) else None
                    thr = thresholds[i] if i < len(thresholds) else None
                    value_text = f"{value:>7}" if value is not None else f"{'-':>7}"
                    thr_text = f"{thr:>9}" if thr is not None else f"{'-':>9}"
                    # A firmware FORDITOTT logikat hasznal: a kuszob ALATT van golyo.
                    if value is not None and thr is not None:
                        state = "GOLYO" if value < thr else "ures"
                    else:
                        state = "?"
                    self._draw_service_line(
                        f"{name:<14}{value_text}{thr_text}   {state}",
                        y + (i + 1) * line_h, i == controller.cursor,
                    )
                # A szenzorok utani MENTES sor: a kabinet gombjaival ez az
                # EGYETLEN ut az EEPROM-ba iras fele, mert az "S" csak
                # billentyuzetrol erheto el.
                save_row = controller.analog_save_row()
                if save_row is not None:
                    if controller.analog_save_pending:
                        allapot = "mentes folyamatban..."
                    elif controller.analog_dirty:
                        allapot = "NINCS MENTVE - itt mentsd"
                    else:
                        allapot = "elmentve"
                    self._draw_service_line(
                        f"{'>> MENTES EEPROM-BA':<21}{allapot}",
                        y + (save_row + 2) * line_h,
                        save_row == controller.cursor,
                    )
                stale = time.time() - controller.analog_last_update
                if controller.analog_last_update and stale > 2.0:
                    self._draw_service_line(
                        f"(nincs friss adat {stale:.0f} mp-e - a firmware leallt?)",
                        y + (len(names) + 4) * line_h, False,
                    )
            # "ismetelve", nem "kitartva": a kabinet gombjai el-vezereltek,
            # tehat a lenyomva tartas egyetlen esemenyt ad (lasd a
            # ServiceMenuController.ANALOG_ACCEL_STEPS kommentjet).
            hint = "Ismetelve nyomva a lepes +-5, majd +-10."

        elif controller.screen == "light_test":
            effects = controller.light_effects
            if not effects:
                self._draw_service_line("(nincs effekt - az effect_data.h nem talalhato vagy ures)", y, False)
                self._draw_service_line("A Pi-n a ~/CnC_firmware4/effect_data.h-bol olvassuk.", y + line_h * 2, False)
            else:
                # Az effekt-tabla hosszat a firmware adja: lehet 30+ is.
                self._draw_service_list(
                    ["ID %-3s %s" % (eid, nev) for eid, nev in effects],
                    controller.cursor, y, line_h)
            hint = "A kivalasztott effekt azonnal elindul."

        elif controller.screen == "version_info":
            for i, line in enumerate(controller.get_version_info_lines()):
                self._draw_service_line(line, y + i * line_h, False)
            hint = ""

        if controller.status_message:
            status_surf = self.font_service_item.render(controller.status_message, True, (120, 220, 120))
            self.screen.blit(status_surf, (30, self.SCREEN_H - 82))

        hint_surf = self.font_service_hint.render(hint, True, (140, 140, 150))
        self.screen.blit(hint_surf, (30, self.SCREEN_H - 52))
        self._draw_button_legend(controller)

    # A legenda szinei fizikailag osszekotik az also segitseget a kabinet
    # piros/zold/sarga kezeloszerveivel.
    LEGEND_RED = (255, 55, 55)
    LEGEND_GREEN = (55, 220, 90)
    LEGEND_YELLOW = (245, 205, 55)
    LEGEND_DIM = (80, 80, 92)

    def _draw_button_legend(self, controller):
        piros, zold, flipper = controller.button_legend()
        # Billentyuzeten a gomb neve nem segit - ott a billentyu kell.
        kabinet = getattr(controller, "last_input_was_cabinet", True)
        legend_y = self.SCREEN_H - 20
        x = 34
        tetelek = (
            (self.LEGEND_RED, 1, piros, "Esc"),
            (self.LEGEND_GREEN, 1, zold, "Enter"),
            (self.LEGEND_YELLOW, 2, flipper, "Bal/Jobb"),
        )
        for szin, pottyok, cimke, billentyu in tetelek:
            aktiv = bool(cimke)
            rajz_szin = szin if aktiv else self.LEGEND_DIM
            for i in range(pottyok):
                pygame.draw.circle(self.screen, rajz_szin,
                                   (x + i * 16, legend_y), 6)
            x += (pottyok - 1) * 16 + 11
            szoveg = cimke if aktiv else "-"
            if aktiv and not kabinet:
                szoveg = "%s: %s" % (billentyu, cimke)
            felulet = self.font_service_hint.render(szoveg, True, rajz_szin)
            self.screen.blit(
                felulet, (x, legend_y - felulet.get_height() // 2))
            x += felulet.get_width() + 22

    IDLE_COUNTDOWN_Y = 30

    def _draw_idle_countdown(self, controller):
        """Az utolso husz masodpercben kiirja, hogy magatol ki fog lepni -
        kulonben varatlanul tunne el a menu az ember orra elol.

        A jobb felso sarokba kerul, nem a hint-sorba: ott a leghosszabb
        segitsegsor szele mar 600 px-nel van, es a ketto egymasra irna.
        Visszaadja a lefoglalt szelesseget, hogy a cim-lanc kiterhessen.
        """
        hatra = controller.idle_seconds_left()
        if hatra is None:
            return 0
        szoveg = "Visszateres a jatekhoz: %d mp" % max(0, int(hatra))
        felulet = self.font_service_hint.render(szoveg, True, (230, 180, 90))
        self.screen.blit(
            felulet, felulet.get_rect(right=self.SCREEN_W - 30,
                                      top=self.IDLE_COUNTDOWN_Y))
        return felulet.get_width() + 12
