"""Hanyadik eletet eli a hangeszkoz.

A `pygame.mixer.quit()` utan MINDEN korabban betoltott Sound es Channel
felszabaditott memoriara mutat. A lejatszasuk NEM kivetelt dob, hanem
SIGSEGV-vel megoli a folyamatot - nincs traceback, nincs uzenet, a
systemd csak ujraindit.

2026-12-07-en elesben pont ez tortent: a szerviz menu kilepeskor
visszaadja a hangeszkozt (hogy a kulso appok meg tudjak nyitni), a GUI
viszont tovabb hasznalta az INDULASKOR betoltott START.wav-jat. A menubol
kilepve az elso Puff inditas azonnal elszallt, a kovetkezo - mar menu
nelkuli - inditas viszont hibatlan volt.

A megoldas egyetlen szamlalo: aki hangot gyorsitotaraz, elteszi a
betolteskori korszakot, es ujratolt, ha az azota lepett. Igy egyik
gyorsitotarnak sem kell ismernie a tobbit, sem azt, ki zarta be az
eszkozt.
"""

_epoch = 0


def epoch():
    """A hangeszkoz jelenlegi 'elete'. Minden bezaras utan nagyobb."""
    return _epoch


def closed():
    """Jelzi, hogy a mixert bezartak.

    Csak a tenyleges `pygame.mixer.quit()` UTAN hivd meg: innentol minden
    korabban betoltott hang halott.
    """
    global _epoch
    _epoch += 1
    return _epoch


def stale(loaded_epoch):
    """Igaz, ha az adott korszakban betoltott hangokat el kell dobni."""
    return loaded_epoch != _epoch
