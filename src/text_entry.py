"""Szabad szoveg bevitele a kabinet negy gombjaval.

Miert kell: a Special Thanks nev es a WiFi SSID/jelszo eddig csak
billentyuzetrol volt beirhato (event.unicode-bol gyujtott bufferrel), a
kabinetbol viszont csak negy gomb jon - vagyis a gep elott allva ezek a
kepernyok zsakutcak voltak. A WiFi-nel ez a legfajobb: halozat felvetelehez
billentyuzetet kellett bevinni a gephez, pont abban a helyzetben, amikor a
halozat (es igy a tavoli eleres) nem mukodik.

A hiscore nevbeiro (name_entry.py) mar bizonyitottan mukodik negy gombbal, de
fix hosszu, es nincs benne sem torles, sem kisbetu - egy SSID-hez vagy egy
WPA jelszohoz mindharom kell. Ezert egy "kerek": a karakterek mellett
muvelet-tokenek is allnak benne (kis/nagybetu, torles, kesz), igy minden
szukseges muvelet ugyanazzal az egyetlen gombbal erheto el, amivel a
karaktert is valasztod.

A kerek koruljar, es a KESZ a kerek vegen van: a kezdopoziciobol (A) egyetlen
BALRA lepes mar rajta all. A billentyuzetes ut valtozatlanul megmarad, mert
szerelokozben az gyorsabb.
"""

import string
import time

LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
DIGITS = "0123456789"
# WPA jelszavakban ezek fordulnak elo eletszeruen; a kerek hosszat viszont
# nem erdemes tovabb nyujtani, mert minden token egy lepes.
SYMBOLS = "-_.:,;/@#!?+*=&%$()"

KIND_CHAR = "char"
KIND_CASE = "case"
KIND_DEL = "del"
KIND_OK = "ok"


def build_wheel(symbols=True):
    """(kind, ertek) parok. A betuk kanonikusan nagybetusen allnak itt; a
    megjelenitett alakot a kis/nagybetu allas donti el."""
    wheel = [(KIND_CHAR, ch) for ch in LETTERS]
    wheel += [(KIND_CHAR, ch) for ch in DIGITS]
    wheel.append((KIND_CHAR, " "))
    if symbols:
        wheel += [(KIND_CHAR, ch) for ch in SYMBOLS]
        # Kis/nagybetu valtas csak ott, ahol szamit: a jelszo es az SSID
        # kis-nagybetu erzekeny, egy Special Thanks nev nem.
        wheel.append((KIND_CASE, None))
    wheel.append((KIND_DEL, None))
    wheel.append((KIND_OK, None))
    return wheel


class TextEntryController:
    """Negy gombos szovegbevitel. A piros gomb (megszakitas) a hivo dolga."""

    def __init__(self):
        self.reset()

    def reset(self, text="", max_length=32, symbols=True, min_length=0,
              masked=False):
        self.max_length = max(1, int(max_length))
        self.min_length = max(0, int(min_length))
        self.masked = bool(masked)
        self.text = str(text)[:self.max_length]
        self.wheel = build_wheel(symbols=symbols)
        self.index = 0
        self.upper = True
        self.done = False
        self.message = ""

    # --- kerek ---

    def move(self, step):
        """Lepes a kerekben; a `step` lehet 1-nel nagyobb (gyorsitas)."""
        if self.done or not self.wheel:
            return
        self.index = (self.index + int(step)) % len(self.wheel)

    def selected(self):
        return self.wheel[self.index] if self.wheel else (KIND_OK, None)

    def label_at(self, position):
        """A kerek egy elemenek kiirhato alakja."""
        kind, value = self.wheel[position % len(self.wheel)]
        if kind == KIND_CHAR:
            if value == " ":
                return "SPC"
            return value if self.upper else value.lower()
        if kind == KIND_CASE:
            # Azt mutatja, mire VALT - igy a gomb hatasa latszik elore.
            return "abc" if self.upper else "ABC"
        if kind == KIND_DEL:
            return "DEL"
        return "KESZ"

    def visible(self, span):
        """(cimke, kijelolt-e) parok a kerekbol, a kurzor koruli ablakban.

        A kerek koruljar, ezert az ablak is korbefordul - a vegen allva is
        latszik, mi jon utana.
        """
        span = max(1, int(span))
        if not self.wheel:
            return []
        span = min(span, len(self.wheel))
        start = self.index - span // 2
        return [(self.label_at(start + i), (start + i) % len(self.wheel) == self.index)
                for i in range(span)]

    # --- muveletek ---

    def activate(self):
        """A kijelolt token vegrehajtasa. Visszaadja, mi tortent."""
        if self.done:
            return KIND_OK
        kind, value = self.selected()
        if kind == KIND_OK:
            return self.finish()
        if kind == KIND_DEL:
            self.backspace()
            return KIND_DEL
        if kind == KIND_CASE:
            self.upper = not self.upper
            return KIND_CASE
        ch = value if self.upper else value.lower()
        return KIND_CHAR if self.type_char(ch) else "full"

    def finish(self):
        """Keszre jelzes (kerek KESZ tokenje vagy billentyuzeten Enter)."""
        if len(self.text) < self.min_length:
            self.message = "Legalabb %d karakter kell." % self.min_length
            return "short"
        self.done = True
        self.message = ""
        return KIND_OK

    def reopen(self):
        """Visszaveszi a keszre jelzest: a hivo elutasitotta a szoveget
        (pl. tul rovid WPA jelszo), de a szerkesztes folytathato legyen."""
        self.done = False

    def type_char(self, ch):
        """Billentyuzetes ut is ezt hasznalja. False, ha mar tele van."""
        if self.done or not ch:
            return False
        if len(self.text) >= self.max_length:
            self.message = "Tele van (%d karakter)." % self.max_length
            return False
        self.text += ch
        self.message = ""
        return True

    def backspace(self):
        if self.done or not self.text:
            return False
        self.text = self.text[:-1]
        self.message = ""
        return True

    def display_text(self):
        """Amit kiirunk: a jelszo csillagozva, de a hossza latszik."""
        return ("*" * len(self.text)) if self.masked else self.text


class PasswordEntryController(TextEntryController):
    GROUPS = {"abc": LETTERS.lower(), "ABC": LETTERS, "123": DIGITS,
              "jelek": string.punctuation + " "}
    ACTIONS = [(KIND_DEL, None), ("reveal", None), (KIND_OK, None)]
    REVEAL_SECONDS = 3.0

    def reset(self, **kwargs):
        super().reset(**kwargs)
        self.reveal_until = 0.0
        self.open_group(None)

    def open_group(self, group):
        self.group = group
        if group is None:
            choices = [("group", name) for name in self.GROUPS]
        else:
            choices = [(KIND_CHAR, character) for character in self.GROUPS[group]]
            choices.append(("groups", None))
        self.wheel = choices + self.ACTIONS
        self.index = 0

    def label_at(self, position):
        kind, value = self.wheel[position % len(self.wheel)]
        if kind == KIND_CHAR:
            return "SPC" if value == " " else value
        if kind == "group":
            return value
        return {"groups": "Mód", KIND_DEL: "DEL", "reveal": "Mutat", KIND_OK: "OK"}[kind]

    def activate(self):
        kind, value = self.selected()
        if kind == "group" or kind == "groups":
            self.open_group(value)
            return kind
        if kind == "reveal":
            self.reveal_until = time.monotonic() + self.REVEAL_SECONDS
            return kind
        if kind == KIND_CHAR:
            return KIND_CHAR if self.type_char(value) else "full"
        return super().activate()

    def display_text(self):
        if time.monotonic() < self.reveal_until:
            return self.text
        return super().display_text()
