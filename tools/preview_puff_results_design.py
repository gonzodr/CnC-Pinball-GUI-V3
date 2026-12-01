"""Render review-only 640x480 Puff results concepts; no game code changes."""
import os
from pathlib import Path
import sys

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import pygame
from score_gui import ScoreGUI
from harleycaster_lobby import discover_lobby_songs

pygame.init()
gui = ScoreGUI()
gui.acquire_display()
screen = gui.screen
gold = (255, 205, 91)
cream = (255, 240, 205)
muted = (211, 184, 145)
song = next((s for s in discover_lobby_songs() if "Rock Fight" in s.title),
            discover_lobby_songs()[0])


def text(value, x, y, size=20, color=cream, width=600, heavy=True):
    surf = gui._harleycaster_fitted_text(
        value, width, size, 10, color, bowlby=heavy, outline=1 if size < 24 else 2
    )
    screen.blit(surf, surf.get_rect(center=(x, y)))


def shade(rect, color=(24, 11, 9, 160)):
    layer = pygame.Surface((rect[2], rect[3]), pygame.SRCALPHA)
    layer.fill(color)
    screen.blit(layer, rect[:2])


def background():
    screen.blit(gui.harleycaster_lobby_background, (0, 0))
    shade((0, 0, 640, 480), (19, 9, 12, 128))


def pick(x, y, number, color, scale=1):
    points = [(x - 15*scale, y - 15*scale), (x + 15*scale, y - 15*scale),
              (x + 18*scale, y - 6*scale), (x + 10*scale, y + 10*scale),
              (x, y + 21*scale), (x - 10*scale, y + 10*scale),
              (x - 18*scale, y - 6*scale)]
    pygame.draw.polygon(screen, (42, 17, 13), points)
    pygame.draw.polygon(screen, color, points, max(2, round(3*scale)))
    text(str(number), x, y, round(17*scale), color)


def song_header():
    cover = gui._harleycaster_cover(song, 62)
    screen.blit(cover, (24, 20))
    text(song.artist, 281, 34, 18, gold, 350)
    text(song.title, 281, 64, 26, cream, 350, heavy=False)
    stamp = pygame.transform.smoothscale(gui.harleycaster_difficulty_stamps[3], (46, 46))
    screen.blit(stamp, (559, 17))
    text("NORMAL", 582, 77, 11, gold, 95)
    pygame.draw.line(screen, (146, 100, 48), (24, 97), (616, 97), 1)


background()
song_header()
text("BATTLE OF THE RIFFS", 320, 123, 17, muted)
pick(113, 189, 1, gold, 1.35)
text("PLAYER 2", 320, 163, 24, cream)
text("RIFF KING", 320, 202, 38, gold)
text("450,000", 320, 254, 55, cream, heavy=False)
text("MAX COMBO  84     /     NOTES HIT  96%", 320, 299, 15, gold)

pygame.draw.line(screen, (146, 100, 48), (56, 324), (584, 324), 1)
text("PLAYER", 156, 341, 11, muted)
text("SCORE", 345, 341, 11, muted)
text("HIT %", 495, 341, 11, muted)
for rank, player, score, hit, y in [
        (2, 1, "324,000", "89%", 370),
        (3, 4, "216,000", "81%", 410),
        (4, 3, "142,000", "74%", 450)]:
    shade((56, y-17, 528, 34))
    color = (219, 220, 218) if rank == 2 else (208, 145, 85) if rank == 3 else muted
    pick(80, y, rank, color, .65)
    text(f"PLAYER {player}", 180, y, 17)
    text(score, 345, y, 24, cream, 180, heavy=False)
    text(hit, 495, y, 17, muted)
pygame.image.save(screen, str(ROOT / "outputs" / "puff_results_concept.png"))

background()
text("PUFF 'N' RIFF", 320, 26, 16, muted)
text("RIFF LEGENDS", 320, 65, 37, gold)
text(f"{song.artist}  /  {song.title}  /  NORMAL", 320, 103, 12, cream)
pygame.draw.line(screen, (146, 100, 48), (34, 120), (606, 120), 1)

shade((34, 132, 572, 83), (48, 25, 13, 190))
pick(74, 168, 1, gold, 1.15)
text("JAY", 187, 159, 28, gold)
text("ALL-TIME RIFF KING", 211, 194, 11, muted)
text("612,000", 466, 171, 38, gold, 230, heavy=False)

names = ["MAX", "ACE", "YOU", "RIF", "BUD", "ZED", "ASH", "FOX", "JOE"]
values = [548000, 489000, 450000, 398000, 364000, 312000, 279000, 241000, 198000]
for index, (name, value) in enumerate(zip(names, values), 2):
    y = 239 + (index-2)*27
    new = name == "YOU"
    shade((34, y-12, 572, 25), (91, 51, 21, 214) if new else (24, 11, 9, 165))
    color = (213, 217, 223) if index == 2 else (215, 151, 88) if index == 3 else muted
    if index < 4:
        pick(74, y, index, color, .55)
    else:
        text(f"{index:02d}", 74, y, 13, gold if new else muted)
    text(name, 183, y, 17, gold if new else cream)
    if new:
        text("NEW RECORD", 317, y, 10, gold, 125)
    text(f"{value:,}", 471, y, 22, gold if new else cream, 220, heavy=False)
pygame.image.save(screen, str(ROOT / "outputs" / "puff_highscore_concept.png"))
pygame.quit()
