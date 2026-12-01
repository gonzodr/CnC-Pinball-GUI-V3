"""Small Pygame widget kit for the guitar chart editor.

Everything is keyboard-first (the cabinet has a service keyboard) and also
clickable with a mouse on a PC.  The default pygame font (FreeSans Bold)
covers Hungarian accents, but not arrows or symbols, so icons are drawn.
"""

from __future__ import annotations

from array import array
import math
import random

import pygame


BG = (11, 10, 20)
PANEL = (21, 19, 35)
PANEL_HI = (34, 31, 54)
PANEL_LO = (16, 15, 27)
BORDER = (72, 66, 102)
TEXT = (228, 226, 238)
MUTED = (150, 146, 174)
DIM = (96, 92, 120)
ACCENT = (255, 214, 80)
ACCENT2 = (110, 214, 255)
GOOD = (118, 238, 148)
BAD = (255, 98, 88)
WARN = (255, 176, 64)
WHITE = (255, 255, 255)


def clamp(value, low, high):
    return max(low, min(high, value))


def mix(first, second, amount):
    amount = clamp(amount, 0.0, 1.0)
    return tuple(int(round(a + (b - a) * amount)) for a, b in zip(first, second))


class Ui:
    """Fonts plus a small text-surface cache."""

    def __init__(self):
        self._fonts = {}
        self._cache = {}

    def font(self, size):
        font = self._fonts.get(size)
        if font is None:
            font = self._fonts[size] = pygame.font.Font(None, size)
        return font

    def render(self, text, size=18, color=TEXT):
        key = (text, size, color)
        surface = self._cache.get(key)
        if surface is None:
            if len(self._cache) > 3000:
                self._cache.clear()
            surface = self._cache[key] = self.font(size).render(
                str(text), True, color)
        return surface

    def fit(self, text, size, max_width):
        text = str(text)
        font = self.font(size)
        if max_width is None or font.size(text)[0] <= max_width:
            return text
        while text and font.size(text + "...")[0] > max_width:
            text = text[:-1]
        return text + "..."

    def text(self, surface, text, pos, size=18, color=TEXT, anchor="topleft",
             max_width=None):
        rendered = self.render(self.fit(text, size, max_width), size, color)
        rect = rendered.get_rect(**{anchor: pos})
        surface.blit(rendered, rect)
        return rect

    def wrap(self, text, size, max_width):
        font = self.font(size)
        lines = []
        for paragraph in str(text).split("\n"):
            words, line = paragraph.split(" "), ""
            for word in words:
                while font.size(word)[0] > max_width and len(word) > 1:
                    # Hard-split very long words (file names without spaces).
                    cut = len(word)
                    while cut > 1 and font.size(word[:cut])[0] > max_width:
                        cut -= 1
                    if line:
                        lines.append(line)
                        line = ""
                    lines.append(word[:cut])
                    word = word[cut:]
                candidate = f"{line} {word}".strip()
                if font.size(candidate)[0] <= max_width or not line:
                    line = candidate
                else:
                    lines.append(line)
                    line = word
            lines.append(line)
        return lines


# ---------------------------------------------------------------------------
# Icons (drawn, because the default font has no arrow/play glyphs)
# ---------------------------------------------------------------------------

def draw_icon(surface, name, rect, color):
    cx, cy = rect.center
    s = min(rect.w, rect.h) // 2 - 3
    if name == "play":
        pygame.draw.polygon(surface, color, ((cx - s + 2, cy - s), (cx - s + 2, cy + s),
                                             (cx + s, cy)))
    elif name == "pause":
        w = max(2, s // 2)
        pygame.draw.rect(surface, color, (cx - s + 1, cy - s, w, s * 2))
        pygame.draw.rect(surface, color, (cx + s - w, cy - s, w, s * 2))
    elif name == "stop":
        pygame.draw.rect(surface, color, (cx - s + 1, cy - s + 1, s * 2 - 2, s * 2 - 2))
    elif name in ("undo", "redo"):
        direction = -1 if name == "undo" else 1
        arc = pygame.Rect(0, 0, s * 2, s * 2)
        arc.center = (cx, cy + 2)
        start, end = (0.2, math.pi) if direction < 0 else (0.0, math.pi - 0.2)
        pygame.draw.arc(surface, color, arc, start, end, 2)
        tip_x = arc.left if direction < 0 else arc.right
        pygame.draw.polygon(surface, color, ((tip_x - 4, cy), (tip_x + 4, cy),
                                             (tip_x, cy + 5)))
    elif name == "save":
        body = pygame.Rect(0, 0, s * 2, s * 2)
        body.center = (cx, cy)
        pygame.draw.rect(surface, color, body, 2, border_radius=2)
        pygame.draw.rect(surface, color, (body.x + 3, body.y, body.w - 6, s - 1))
    elif name == "help":
        pygame.draw.circle(surface, color, (cx, cy), s, 2)
    elif name == "left":
        pygame.draw.polygon(surface, color, ((cx + s // 2, cy - s), (cx + s // 2, cy + s),
                                             (cx - s // 2, cy)))
    elif name == "right":
        pygame.draw.polygon(surface, color, ((cx - s // 2, cy - s), (cx - s // 2, cy + s),
                                             (cx + s // 2, cy)))


class Button:
    def __init__(self, label, action, tooltip="", icon=None, width=None,
                 active=None, enabled=None):
        self.label = label
        self.action = action
        self.tooltip = tooltip
        self.icon = icon
        self.width = width
        self.active = active
        self.enabled = enabled
        self.rect = pygame.Rect(0, 0, 0, 0)

    def is_active(self):
        return bool(self.active()) if callable(self.active) else False

    def is_enabled(self):
        return bool(self.enabled()) if callable(self.enabled) else True

    def label_text(self):
        return self.label() if callable(self.label) else self.label

    def draw(self, ui, surface, hover=False):
        enabled = self.is_enabled()
        active = self.is_active()
        fill = PANEL_HI if hover and enabled else PANEL
        if active:
            fill = mix(PANEL, ACCENT, 0.32)
        pygame.draw.rect(surface, fill, self.rect, border_radius=4)
        pygame.draw.rect(surface, ACCENT if active else BORDER, self.rect, 1,
                         border_radius=4)
        color = TEXT if enabled else DIM
        if self.icon:
            draw_icon(surface, self.icon, self.rect, ACCENT if active else color)
        else:
            ui.text(surface, self.label_text(), self.rect.center, 15, color,
                    "center", self.rect.w - 4)


def layout_buttons(buttons, x, y, height, gap=3, default_width=40):
    for button in buttons:
        width = button.width or default_width
        button.rect = pygame.Rect(x, y, width, height)
        x += width + gap
    return x


# ---------------------------------------------------------------------------
# Dialogs
# ---------------------------------------------------------------------------

class Row:
    """One dialog line: ``choice``, ``number``, ``action`` or ``info``."""

    def __init__(self, kind, label, key=None, options=None, value=None,
                 action=None, step=1.0, big_step=None, minimum=None,
                 maximum=None, fmt="{:.1f}", hint="", enabled=True):
        self.kind = kind
        self.label = label
        self.key = key
        self.options = list(options or [])
        self.value = value
        self.action = action
        self.step = step
        self.big_step = big_step or step * 10
        self.minimum = minimum
        self.maximum = maximum
        self.fmt = fmt
        self.hint = hint
        self.enabled = enabled
        self.rect = pygame.Rect(0, 0, 0, 0)

    @property
    def selectable(self):
        return self.enabled and self.kind != "info"

    def option_index(self):
        for index, (value, _label) in enumerate(self.options):
            if value == self.value:
                return index
        return 0

    def value_label(self):
        if self.kind == "choice" and self.options:
            return self.options[self.option_index()][1]
        if self.kind == "number":
            return self.fmt.format(self.value)
        return ""

    def change(self, direction, big=False):
        if self.kind == "choice" and self.options:
            index = (self.option_index() + direction) % len(self.options)
            self.value = self.options[index][0]
            return True
        if self.kind == "number":
            value = self.value + direction * (self.big_step if big else self.step)
            if self.minimum is not None:
                value = max(self.minimum, value)
            if self.maximum is not None:
                value = min(self.maximum, value)
            self.value = round(value, 6)
            return True
        return False


class Dialog:
    width = 440
    modal = True

    def __init__(self, title):
        self.title = title
        self.closed = False
        self.rect = pygame.Rect(0, 0, self.width, 100)

    def close(self):
        self.closed = True

    def handle_event(self, event):  # pragma: no cover - overridden
        return None

    def update(self):
        pass

    def draw_frame(self, ui, surface, height):
        shade = pygame.Surface(surface.get_size(), pygame.SRCALPHA)
        shade.fill((4, 3, 10, 168))
        surface.blit(shade, (0, 0))
        self.rect = pygame.Rect(0, 0, self.width, height)
        self.rect.center = (surface.get_width() // 2, surface.get_height() // 2)
        pygame.draw.rect(surface, PANEL_LO, self.rect, border_radius=8)
        pygame.draw.rect(surface, ACCENT, self.rect, 2, border_radius=8)
        ui.text(surface, self.title, (self.rect.x + 16, self.rect.y + 10), 24,
                ACCENT, max_width=self.rect.w - 32)


class OptionDialog(Dialog):
    """Keyboard + mouse driven form made of :class:`Row` objects."""

    ROW_H = 26

    def __init__(self, title, rows, on_confirm=None, on_cancel=None,
                 footer=None, width=460, on_change=None):
        super().__init__(title)
        self.width = width
        self.rows = rows
        self.on_confirm = on_confirm
        self.on_cancel = on_cancel
        self.footer = footer
        self.on_change = on_change
        self.cursor = next((i for i, row in enumerate(rows) if row.selectable), 0)
        self.hover = None

    def value(self, key, default=None):
        for row in self.rows:
            if row.key == key:
                return row.value
        return default

    def row(self, key):
        return next((row for row in self.rows if row.key == key), None)

    def _move(self, direction):
        if not any(row.selectable for row in self.rows):
            return
        index = self.cursor
        for _ in range(len(self.rows)):
            index = (index + direction) % len(self.rows)
            if self.rows[index].selectable:
                self.cursor = index
                return

    def _activate(self, row):
        if row.kind == "action" and row.enabled and row.action is not None:
            row.action(self)
        elif row.kind in ("choice", "number"):
            self.confirm()

    def confirm(self):
        self.close()
        if self.on_confirm is not None:
            self.on_confirm(self)

    def cancel(self):
        self.close()
        if self.on_cancel is not None:
            self.on_cancel(self)

    def _changed(self):
        if self.on_change is not None:
            self.on_change(self)

    def handle_event(self, event):
        if event.type == pygame.KEYDOWN:
            shift = bool(event.mod & pygame.KMOD_SHIFT)
            row = self.rows[self.cursor] if self.rows else None
            if event.key == pygame.K_ESCAPE:
                self.cancel()
            elif event.key in (pygame.K_UP, pygame.K_w):
                self._move(-1)
            elif event.key in (pygame.K_DOWN, pygame.K_s, pygame.K_TAB):
                self._move(-1 if (event.key == pygame.K_TAB and shift) else 1)
            elif event.key in (pygame.K_LEFT, pygame.K_a) and row is not None:
                if row.change(-1, shift):
                    self._changed()
            elif event.key in (pygame.K_RIGHT, pygame.K_d) and row is not None:
                if row.change(1, shift):
                    self._changed()
            elif event.key in (pygame.K_RETURN, pygame.K_KP_ENTER, pygame.K_SPACE) \
                    and row is not None:
                self._activate(row)
        elif event.type == pygame.MOUSEMOTION:
            self.hover = next((i for i, row in enumerate(self.rows)
                               if row.selectable and row.rect.collidepoint(event.pos)),
                              None)
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button in (1, 3):
            if not self.rect.collidepoint(event.pos):
                if event.button == 1:
                    self.cancel()
                return
            for index, row in enumerate(self.rows):
                if row.selectable and row.rect.collidepoint(event.pos):
                    self.cursor = index
                    if row.kind == "action":
                        self._activate(row)
                    else:
                        # Left arrow area (or right button) steps back.
                        value_x = row.rect.x + row.rect.w * 0.45
                        back = event.button == 3 or value_x <= event.pos[0] < value_x + 24
                        if row.change(-1 if back else 1):
                            self._changed()
                    break
        elif event.type == pygame.MOUSEWHEEL:
            row = self.rows[self.cursor] if self.rows else None
            if row is not None and row.change(1 if event.y > 0 else -1):
                self._changed()

    def draw(self, ui, surface):
        footer_lines = []
        if self.footer is not None:
            text = self.footer(self) if callable(self.footer) else self.footer
            footer_lines = ui.wrap(text, 16, self.width - 32) if text else []
        hint_row = self.rows[self.cursor] if self.rows else None
        hint_lines = ui.wrap(hint_row.hint, 15, self.width - 32) \
            if hint_row is not None and hint_row.hint else []
        height = (48 + len(self.rows) * self.ROW_H + 10
                  + 16 * len(footer_lines) + 15 * len(hint_lines) + 22)
        self.draw_frame(ui, surface, height)
        y = self.rect.y + 44
        for index, row in enumerate(self.rows):
            row.rect = pygame.Rect(self.rect.x + 10, y, self.rect.w - 20,
                                   self.ROW_H - 3)
            selected = index == self.cursor and row.selectable
            if selected:
                pygame.draw.rect(surface, PANEL_HI, row.rect, border_radius=5)
                pygame.draw.rect(surface, ACCENT2, row.rect, 1, border_radius=5)
            elif index == self.hover:
                pygame.draw.rect(surface, PANEL, row.rect, border_radius=5)
            color = TEXT if row.enabled else DIM
            if row.kind == "info":
                color = MUTED
            if row.kind == "action":
                ui.text(surface, row.label, (row.rect.centerx, row.rect.centery),
                        19, ACCENT if selected else color, "center", row.rect.w - 10)
            elif row.kind == "info":
                ui.text(surface, row.label, (row.rect.x + 8, row.rect.centery), 16,
                        color, "midleft", row.rect.w - 16)
            else:
                ui.text(surface, row.label, (row.rect.x + 8, row.rect.centery), 18,
                        color, "midleft", row.rect.w * 0.45)
            if row.kind in ("choice", "number"):
                value_rect = pygame.Rect(row.rect.x + row.rect.w * 0.45,
                                         row.rect.y, row.rect.w * 0.55, row.rect.h)
                draw_icon(surface, "left",
                          pygame.Rect(value_rect.x, value_rect.y + 4, 14, 16),
                          ACCENT2 if selected else DIM)
                draw_icon(surface, "right",
                          pygame.Rect(value_rect.right - 16, value_rect.y + 4, 14, 16),
                          ACCENT2 if selected else DIM)
                ui.text(surface, row.value_label(), value_rect.center, 18,
                        ACCENT if selected else TEXT, "center", value_rect.w - 34)
            y += self.ROW_H
        y += 6
        for line in hint_lines:
            ui.text(surface, line, (self.rect.x + 16, y), 15, ACCENT2)
            y += 15
        for line in footer_lines:
            ui.text(surface, line, (self.rect.x + 16, y), 16, MUTED)
            y += 16
        ui.text(surface, "Fel/Le: sor   Bal/Jobb: érték   Enter: OK   Esc: mégse",
                (self.rect.centerx, self.rect.bottom - 12), 14, DIM, "center")


class TextDialog(Dialog):
    """One or more text fields (title, artist, marker name...)."""

    def __init__(self, title, fields, on_confirm=None, width=460):
        super().__init__(title)
        self.width = width
        self.fields = [[key, label, str(value or "")] for key, label, value in fields]
        # Like a selected text box: the first keystroke replaces the value.
        self.fresh = [True] * len(self.fields)
        self.cursor = 0
        self.on_confirm = on_confirm
        self.field_rects = []
        self.blink = 0
        try:
            pygame.key.start_text_input()
        except pygame.error:
            pass

    def values(self):
        return {key: value.strip() for key, _label, value in self.fields}

    def close(self):
        super().close()
        try:
            pygame.key.stop_text_input()
        except pygame.error:
            pass

    def handle_event(self, event):
        if event.type == pygame.TEXTINPUT:
            field = self.fields[self.cursor]
            if self.fresh[self.cursor]:
                field[2] = ""
                self.fresh[self.cursor] = False
            if len(field[2]) < 80:
                field[2] += event.text
        elif event.type == pygame.KEYDOWN:
            field = self.fields[self.cursor]
            if event.key == pygame.K_ESCAPE:
                self.close()
            elif event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                self.close()
                if self.on_confirm is not None:
                    self.on_confirm(self.values())
            elif event.key == pygame.K_BACKSPACE:
                if event.mod & pygame.KMOD_CTRL or self.fresh[self.cursor]:
                    field[2] = ""
                else:
                    field[2] = field[2][:-1]
                self.fresh[self.cursor] = False
            elif event.key in (pygame.K_LEFT, pygame.K_RIGHT, pygame.K_END,
                               pygame.K_HOME):
                self.fresh[self.cursor] = False  # keep and edit the old value
            elif event.key in (pygame.K_TAB, pygame.K_DOWN):
                back = event.key == pygame.K_TAB and event.mod & pygame.KMOD_SHIFT
                self.cursor = (self.cursor + (-1 if back else 1)) % len(self.fields)
            elif event.key == pygame.K_UP:
                self.cursor = (self.cursor - 1) % len(self.fields)
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            for index, rect in enumerate(self.field_rects):
                if rect.collidepoint(event.pos):
                    self.cursor = index

    def draw(self, ui, surface):
        height = 58 + len(self.fields) * 52 + 26
        self.draw_frame(ui, surface, height)
        self.field_rects = []
        y = self.rect.y + 46
        self.blink = (self.blink + 1) % 60
        for index, (_key, label, value) in enumerate(self.fields):
            ui.text(surface, label, (self.rect.x + 16, y), 16, MUTED)
            box = pygame.Rect(self.rect.x + 14, y + 16, self.rect.w - 28, 28)
            self.field_rects.append(box)
            active = index == self.cursor
            pygame.draw.rect(surface, PANEL_HI if active else PANEL, box,
                             border_radius=4)
            if active and self.fresh[index] and value:
                width = min(box.w - 12, ui.font(20).size(value)[0] + 4)
                pygame.draw.rect(surface, (52, 70, 110),
                                 (box.x + 6, box.y + 5, width, box.h - 10))
            pygame.draw.rect(surface, ACCENT2 if active else BORDER, box, 1,
                             border_radius=4)
            shown = value
            while shown and ui.font(20).size(shown)[0] > box.w - 18:
                shown = shown[1:]
            rect = ui.text(surface, shown, (box.x + 8, box.centery), 20, TEXT,
                           "midleft")
            if active and self.blink < 30:
                x = rect.right + 2 if shown else box.x + 8
                pygame.draw.line(surface, ACCENT, (x, box.y + 6), (x, box.bottom - 6), 2)
            y += 52
        ui.text(surface, "Gépelés: csere  Bal/Jobb: szerkesztés  Tab: mező  Enter: OK",
                (self.rect.centerx, self.rect.bottom - 12), 14, DIM, "center")


class ListDialog(Dialog):
    """Pick one entry; optional thumbnails (e.g. cover images)."""

    ROW_H = 40

    def __init__(self, title, items, on_pick, empty_text="Nincs találat",
                 width=480, visible=8):
        super().__init__(title)
        self.width = width
        self.items = items          # [(label, sublabel, payload, thumb|None)]
        self.on_pick = on_pick
        self.empty_text = empty_text
        self.cursor = 0
        self.scroll = 0
        self.visible = visible
        self.row_rects = []
        self._last_click = (None, 0)

    def _pick(self):
        if self.items:
            self.close()
            self.on_pick(self.items[self.cursor][2])

    def handle_event(self, event):
        count = len(self.items)
        if event.type == pygame.KEYDOWN:
            if event.key == pygame.K_ESCAPE:
                self.close()
            elif event.key == pygame.K_UP and count:
                self.cursor = (self.cursor - 1) % count
            elif event.key == pygame.K_DOWN and count:
                self.cursor = (self.cursor + 1) % count
            elif event.key == pygame.K_PAGEUP and count:
                self.cursor = max(0, self.cursor - self.visible)
            elif event.key == pygame.K_PAGEDOWN and count:
                self.cursor = min(count - 1, self.cursor + self.visible)
            elif event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                self._pick()
        elif event.type == pygame.MOUSEWHEEL and count:
            self.cursor = int(clamp(self.cursor - event.y, 0, count - 1))
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            if not self.rect.collidepoint(event.pos):
                self.close()
                return
            for index, rect in self.row_rects:
                if rect.collidepoint(event.pos):
                    now = pygame.time.get_ticks()
                    double = (self._last_click[0] == index
                              and now - self._last_click[1] < 400)
                    self.cursor = index
                    self._last_click = (index, now)
                    if double:
                        self._pick()

    def draw(self, ui, surface):
        rows = min(self.visible, max(1, len(self.items)))
        height = 52 + rows * self.ROW_H + 30
        self.draw_frame(ui, surface, height)
        if self.cursor < self.scroll:
            self.scroll = self.cursor
        if self.cursor >= self.scroll + self.visible:
            self.scroll = self.cursor - self.visible + 1
        self.row_rects = []
        y = self.rect.y + 44
        if not self.items:
            ui.text(surface, self.empty_text, (self.rect.x + 20, y + 10), 18, MUTED)
        for index in range(self.scroll, min(len(self.items), self.scroll + self.visible)):
            label, sublabel, _payload, thumb = self.items[index]
            rect = pygame.Rect(self.rect.x + 10, y, self.rect.w - 20, self.ROW_H - 4)
            self.row_rects.append((index, rect))
            if index == self.cursor:
                pygame.draw.rect(surface, PANEL_HI, rect, border_radius=5)
                pygame.draw.rect(surface, ACCENT2, rect, 1, border_radius=5)
            x = rect.x + 6
            if thumb is not None:
                surface.blit(thumb, thumb.get_rect(midleft=(x, rect.centery)))
                x += thumb.get_width() + 8
            ui.text(surface, label, (x, rect.y + 3), 18,
                    ACCENT if index == self.cursor else TEXT, max_width=rect.right - x - 6)
            if sublabel:
                ui.text(surface, sublabel, (x, rect.y + 20), 14, MUTED,
                        max_width=rect.right - x - 6)
            y += self.ROW_H
        ui.text(surface, "Fel/Le: választ   Enter / dupla klikk: kiválaszt   Esc: mégse",
                (self.rect.centerx, self.rect.bottom - 12), 14, DIM, "center")


class ProgressDialog(Dialog):
    """Modal progress for a background job; Esc requests cancellation."""

    width = 420

    def __init__(self, title, job, cancellable=True):
        super().__init__(title)
        self.job = job
        self.cancellable = cancellable

    def handle_event(self, event):
        if (self.cancellable and event.type == pygame.KEYDOWN
                and event.key == pygame.K_ESCAPE):
            self.job.cancel()
        elif (self.cancellable and event.type == pygame.MOUSEBUTTONDOWN
              and event.button == 1 and hasattr(self, "cancel_rect")
              and self.cancel_rect.collidepoint(event.pos)):
            self.job.cancel()

    def draw(self, ui, surface):
        self.draw_frame(ui, surface, 132)
        ui.text(surface, self.job.message or "Dolgozom...",
                (self.rect.x + 18, self.rect.y + 46), 18, TEXT,
                max_width=self.rect.w - 36)
        bar = pygame.Rect(self.rect.x + 18, self.rect.y + 72, self.rect.w - 36, 14)
        pygame.draw.rect(surface, PANEL_HI, bar, border_radius=7)
        progress = self.job.progress
        if progress is None or progress <= 0:
            # Indeterminate: a sliding block.
            phase = (pygame.time.get_ticks() / 900.0) % 1.0
            block = pygame.Rect(0, bar.y, bar.w // 4, bar.h)
            block.x = bar.x + int((bar.w - block.w) * phase)
            pygame.draw.rect(surface, ACCENT2, block, border_radius=7)
        else:
            filled = bar.copy()
            filled.w = max(8, int(bar.w * clamp(progress, 0.0, 1.0)))
            pygame.draw.rect(surface, ACCENT, filled, border_radius=7)
        elapsed = self.job.elapsed()
        ui.text(surface, f"{elapsed:.0f} mp", (bar.right, bar.bottom + 6), 14, MUTED,
                "topright")
        if self.cancellable:
            self.cancel_rect = ui.text(
                surface, "Esc: megszakítás", (self.rect.centerx, self.rect.bottom - 14),
                15, WARN if not self.job.cancel_requested else DIM, "center")


# ---------------------------------------------------------------------------
# Synthesised editor sounds (metronome, note clap)
# ---------------------------------------------------------------------------

def make_sound(frequency, milliseconds=45, volume=0.45, decay=60.0, noise=0.0):
    """Short percussive tone/noise as a pygame Sound, or None if no mixer."""
    init = pygame.mixer.get_init()
    if init is None:
        return None
    rate, size, channels = init
    if size not in (-16, 16):
        return None
    count = max(1, int(rate * milliseconds / 1000.0))
    generator = random.Random(int(frequency))
    samples = array("h")
    for index in range(count):
        t = index / float(rate)
        envelope = math.exp(-t * decay) * min(1.0, index / (rate * 0.0015))
        tone = math.sin(2 * math.pi * frequency * t) if frequency else 0.0
        if noise:
            tone = tone * (1 - noise) + (generator.random() * 2 - 1) * noise
        value = int(clamp(tone * envelope * volume, -1.0, 1.0) * 32767)
        for _channel in range(channels):
            samples.append(value)
    try:
        return pygame.mixer.Sound(buffer=samples.tobytes())
    except (pygame.error, TypeError, ValueError):
        return None
