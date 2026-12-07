"""A szerviz menu hangjai a Raspberry sajat kimeneten.

Miert a Pi es nem a WAV trigger: a Pi analog kimenete is ra van kotve a
hangszorokra, es ezek a hangok a GUI-hoz tartoznak, nem a jatekhoz - igy a
firmware-t egyaltalan nem kell hozzanyulni, es a menu a hangjaival egyben
frissul.

Miert kell hang egyaltalan: a kabinet gombjain a firmware 140-220 ms
debounce-t tart, es a kepernyon egy sornyi kiemeles mozdul. Ha az ember nem
kap visszajelzest arrol, hogy a nyomas atment, erosebben es ujra nyom - ami
pont dupla leptetest eredmenyez. Egy koppanas ezt egyedul megoldja.

Ket fontos ovatossag:

1. SOHA nem dob kivetelt. A pinceben allo gepen egy hianyzo hangkartya vagy
   egy foglalt eszkoz nem allithatja meg a szerviz menut - az az utolso ut
   a gephez. Minden hiba nema uzemmodot jelent, nem osszeomlast.

2. A hosszu hangok (1,2-2,0 s) nem varhatjak ki egymast. Ket csoport van:
   a "tick" a rovid koppanasoknak es a "voice" minden masnak. Egy uj voice
   leallitja az elozot, igy harom gyors megerosites nem egymasra csuszva
   szol. A tick-et ezen felul idoben is ritkitjuk, kulonben a kerek
   negyes lepteteseinel kattogo gepfegyver lenne belole.
"""

import os

import pygame

import audio_device

SOUND_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "assets", "sounds")

# esemeny -> (fajl, csoport). A csoport donti el, mit vag el egy uj hang.
EVENTS = {
    "open":           ("menu_open.wav", "voice"),
    "move":           ("click.wav", "tick"),
    "tick":           ("click.wav", "tick"),
    "submenu_open":   ("submenu_open.wav", "voice"),
    "submenu_close":  ("submenu_close.wav", "voice"),
    "confirm":        ("confirm.wav", "voice"),
    "success":        ("success.wav", "voice"),
    "error":          ("error.wav", "voice"),
    "wifi_connected": ("wifi_connected.wav", "voice"),
    "wifi_scan_done": ("wifi_scan_done.wav", "voice"),
}

# Ennel surubben nem szolal meg koppanas. A firmware leggyorsabb gombja
# 140 ms-onkent kuld, tehat a kabinetbol ez nem vag le semmit; a kerek
# tobbszoros lepteteset es a billentyuzet auto-repeatjet viszont igen.
TICK_MIN_GAP_SEC = 0.045

# A ket csoport KULON csatornan szol, kulonben egy koppanas elvagna egy
# folyamatban levo "kesz" hangot. A magas indexek azert, hogy a jatek
# kesobbi, alacsony indexu csatornait ne vegyuk el.
TICK_CHANNEL = 6
VOICE_CHANNEL = 7


class ServiceSounds:
    """A menu hangjai. Hiba eseten csendben nemul el."""

    def __init__(self, sound_dir=SOUND_DIR, volume=0.6):
        self.sound_dir = sound_dir
        self.volume = volume
        self.enabled = True
        self.failure = ""
        self._sounds = {}
        self._channels = {}
        # None, nem 0.0: a "meg sosem szolalt" allapotot kulon kell tudni,
        # kulonben az ELSO koppanas elnyelodik, amikor az ora meg kozel
        # nullan all (pl. ha a pygame orajat meg nem inditottak el).
        self._last_tick = None
        self._ready = False

    # --- inditas ------------------------------------------------------

    def _ensure_ready(self):
        """Elso hasznalatkor indit. Kesleltetve, mert a GUI inditasakor meg
        az mpv tartja a hangeszkozt, es mert igy a jatekmenet egyaltalan nem
        fizet erte, ha a szerviz menut sosem nyitjak ki."""
        if self._ready or not self.enabled:
            return self._ready
        try:
            if pygame.mixer.get_init() is None:
                # 512-es buffer: a koppanas keslekedese igy ~12 ms, ami egy
                # gombnyomas visszajelzesehez mar nem erzekelheto.
                pygame.mixer.init(44100, -16, 2, 512)
            pygame.mixer.set_num_channels(max(8, pygame.mixer.get_num_channels()))
            self._channels = {"tick": pygame.mixer.Channel(TICK_CHANNEL),
                              "voice": pygame.mixer.Channel(VOICE_CHANNEL)}
            self._ready = True
        except Exception as exc:          # nincs hangeszkoz, foglalt, stb.
            self.enabled = False
            self.failure = str(exc)
        return self._ready

    def _sound(self, filename):
        if filename in self._sounds:
            return self._sounds[filename]
        hang = None
        try:
            hang = pygame.mixer.Sound(os.path.join(self.sound_dir, filename))
            hang.set_volume(self.volume)
        except Exception as exc:
            self.failure = str(exc)
        self._sounds[filename] = hang
        return hang

    # --- lejatszas ----------------------------------------------------

    def play(self, event, now=None):
        """Igaz, ha tenyleg megszolalt. Nem dob kivetelt semmilyen esetben."""
        bejegyzes = EVENTS.get(event)
        if bejegyzes is None or not self.enabled:
            return False
        filename, csoport = bejegyzes
        if csoport == "tick":
            most = pygame.time.get_ticks() / 1000.0 if now is None else now
            if (self._last_tick is not None
                    and most - self._last_tick < TICK_MIN_GAP_SEC):
                return False
            self._last_tick = most
        if not self._ensure_ready():
            return False
        hang = self._sound(filename)
        if hang is None:
            return False
        try:
            csatorna = self._channels[csoport]
            # Egy uj hang ugyanabban a csoportban elvagja az elozot: igy
            # harom gyors megerosites nem csuszik egymasra.
            csatorna.stop()
            csatorna.play(hang)
            return True
        except Exception as exc:
            self.failure = str(exc)
            return False

    def stop(self):
        """Minden menuhang elhallgat (kulso app inditasa elott)."""
        if not self._ready:
            return
        for csatorna in self._channels.values():
            try:
                csatorna.stop()
            except Exception:
                pass

    def release(self):
        """Elengedi a hangeszkozt.

        Ez nem kozmetika: a videokat az mpv jatssza, sajat hangkimenettel.
        Ha az SDL mixer nyitva tartja az eszkozt, az mpv - a hangszoro-lanc
        megosztasatol fuggoen - nem biztos, hogy meg tudja nyitni. A menu
        sosem fut egyszerre a jatekkal, tehat nincs mit megosztani: a
        kilepes es minden kulso app inditasa elott visszaadjuk. A kovetkezo
        belepes ujra elinditja (lasd _ensure_ready).

        A mixer.quit() utan a betoltott Sound objektumok hasznalhatatlanok,
        ezert a gyorsitotarat is eldobjuk.
        """
        self.stop()
        self._sounds = {}
        self._channels = {}
        self._ready = False
        try:
            if pygame.mixer.get_init() is not None:
                pygame.mixer.quit()
                # Innentol minden MAS modul korabban betoltott hangja
                # is halott, nem csak a sajat gyorsitotarunk.
                audio_device.closed()
        except Exception as exc:
            self.failure = str(exc)


class NullSounds:
    """Nema valtozat - tesztekhez es olyan gephez, ahol nem kell hang."""

    enabled = False
    failure = ""

    def play(self, event, now=None):
        return False

    def stop(self):
        pass

    def release(self):
        pass
