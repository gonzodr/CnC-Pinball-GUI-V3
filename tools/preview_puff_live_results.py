"""Capture the production renderers with sample competition data."""
import os
from pathlib import Path
import sys
from types import SimpleNamespace

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import pygame
from score_gui import ScoreGUI
from harleycaster_lobby import discover_lobby_songs

gui = ScoreGUI()
gui.acquire_display()
songs = discover_lobby_songs()
song = next((song for song in songs if "Rock Fight" in song.title), songs[0])
context = SimpleNamespace(
    harleycaster_current_song=song,
    harleycaster_lobby_difficulty=0,
    harleycaster_difficulty_label="NORMAL",
    harleycaster_player_results={
        1: {"hits": 89, "total_notes": 100, "best_combo": 52},
        2: {"hits": 96, "total_notes": 100, "best_combo": 84},
        3: {"hits": 74, "total_notes": 100, "best_combo": 26},
        4: {"hits": 81, "total_notes": 100, "best_combo": 33},
    },
)
gui.render_final_scores(
    {1: 79000, 2: 94000, 3: 42000, 4: 61000}, 4,
    harleycaster=True, harleycaster_state=context,
)
pygame.image.save(gui.screen, str(ROOT / "outputs" / "puff_results.png"))
scores = [{"name": name, "score": score} for name, score in zip(
    ("JAY", "MAX", "ACE", "YOU", "RIF", "BUD", "ZED", "ASH", "FOX", "JOE"),
    (172000, 148000, 125000, 94000, 89000, 83000, 79000, 72000, 61000, 54000),
)]
for rank in (0, 3, 9):
    gui.render_highscore(scores, harleycaster=True, new_record_index=rank)
    pygame.image.save(gui.screen, str(ROOT / "outputs" / f"puff_highscore_rank_{rank+1}.png"))
gui.render_highscore(scores, harleycaster=True, new_record_index=3)
pygame.image.save(gui.screen, str(ROOT / "outputs" / "puff_highscore.png"))
pygame.quit()
