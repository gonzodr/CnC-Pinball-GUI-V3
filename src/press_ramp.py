"""Ismetelt gombnyomas gyorsitasa - egy helyen, mert tobb kepernyo hasznalja.

A kabinet negy gombja EL-vezerelt (lasd ServiceButtonPressed() a
firmware-ben): egy leutes egy soros esemenyt ad, a felengedesrol semmi nem
jon. Ezert a "tartsd lenyomva es gyorsul" NEM megvalosithato a GUI-bol -
amit fel lehet ismerni, az a surun ismetelt koppintas.

Az ido-ablak a firmware sajat debounce-a (bal 220 ms, jobb 140 ms) FELETT
legyen, kulonben a leggyorsabb kopogtatas sem gyorsitana soha.
"""


class PressRamp:
    """Hany egyseggel lepjen a kovetkezo koppintas.

    `steps`: ((hany koppintasig, mekkora lepes), ...) parok, novekvo
    sorrendben; a None mint elso elem a "tovabb mindig ez" ag.
    """

    def __init__(self, steps, window):
        if not steps:
            raise ValueError("a steps nem lehet ures")
        self.steps = tuple(steps)
        self.window = float(window)
        self.reset()

    def reset(self):
        """Vissza a legfinomabb lepesre (szunet, iranyvaltas, kurzormozgas)."""
        self._direction = 0
        self._count = 0
        self._at = 0.0

    def step(self, direction, now):
        """A `now` idopontban leadott koppintas lepeskoze.

        A hivo adja az orat, nem ez a modul kerdezi le - igy a hivo oldalan
        kicserelt ora (tesztekben) ide is atlatszik.
        """
        if direction != self._direction or now - self._at > self.window:
            self._count = 0
        self._direction = direction
        self._at = now
        self._count += 1
        for limit, step in self.steps:
            if limit is None or self._count <= limit:
                return step
        return self.steps[-1][1]
