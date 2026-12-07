"""Song discovery and self-contained audio for the Harleycaster lobby."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

import pygame

import audio_device

from harleycaster_solo import HarleycasterAssetError, SONGS_DIR, load_chart


ROOT = Path(__file__).resolve().parent
LOBBY_AUDIO_DIR = ROOT / "assets" / "GuitarHero" / "Lobby"
LOBBY_PREVIEW_DIR = LOBBY_AUDIO_DIR / "Previews"


@dataclass(frozen=True)
class HarleycasterSong:
    chart_path: Path
    title: str
    artist: str
    duration: float
    cover_path: Path | None
    audio_path: Path


def discover_lobby_songs(songs_dir: Path = SONGS_DIR):
    """Return every playable chart with display metadata for the carousel."""
    songs = []
    errors = []
    for chart_path in Path(songs_dir).glob("*.chart.json"):
        try:
            data, _notes, audio_path, duration = load_chart(chart_path)
        except HarleycasterAssetError as exc:
            errors.append(f"{chart_path.name}: {exc}")
            continue
        title = str(data.get("title") or audio_path.stem).strip()
        artist = str(data.get("artist") or "UNKNOWN ARTIST").strip()
        cover_path = None
        cover_name = data.get("cover")
        candidates = []
        if cover_name:
            candidates.append(chart_path.parent / Path(str(cover_name)).name)
        candidates.extend((
            chart_path.with_name(chart_path.name.removesuffix(".chart.json")
                                 + ".cover.png"),
            audio_path.with_suffix(".cover.png"),
        ))
        cover_path = next(
            (candidate.resolve() for candidate in candidates
             if candidate.is_file()),
            None,
        )
        songs.append(HarleycasterSong(
            chart_path=chart_path.resolve(),
            title=title or audio_path.stem,
            artist=artist or "UNKNOWN ARTIST",
            duration=float(duration),
            cover_path=cover_path,
            audio_path=audio_path,
        ))
    songs.sort(key=lambda song: (song.title.casefold(), song.artist.casefold()))
    if not songs:
        detail = "; ".join(errors) if errors else "nincs .chart.json"
        raise HarleycasterAssetError(
            f"Nincs jatszhato Harleycaster lobby szam: {detail}")
    return tuple(songs)


class HarleycasterLobbyAudio:
    """The cabinet selector's key/woosh sounds, bundled for Raspberry Pi."""

    FILES = {
        "left": "0105_fx_keyleft.wav",
        "right": "0106_fx_keyright.wav",
        "whoosh": "0067_fx_woosh.wav",
        "select": "0068_fx_select_mode.wav",
    }

    def __init__(self, asset_dir=LOBBY_AUDIO_DIR):
        self.asset_dir = Path(asset_dir)
        self._sounds = {}
        self._loaded = False
        self._audio_epoch = audio_device.epoch()
        self._preview_sounds = {}
        self._preview_channels = ()
        self._preview_channel_index = 0
        self._preview_pending = None
        self._preview_due_at = 0.0
        self._preview_current_key = None
        self._preview_using_music = False

    def _ensure_loaded(self):
        if audio_device.stale(self._audio_epoch):
            # A mixert bezartak (szerviz menu): a regi Sound objektumok
            # halottak, a lejatszasuk SIGSEGV. Ujrakezdjuk.
            self._audio_epoch = audio_device.epoch()
            self._loaded = False
            self._sounds = {}
            self._preview_sounds = {}
            self._preview_channels = ()
            self._preview_channel_index = 0
            self._preview_pending = None
            self._preview_current_key = None
        if self._loaded:
            return bool(self._sounds)
        self._loaded = True
        try:
            if pygame.mixer.get_init() is None:
                pygame.mixer.init(
                    frequency=44100, size=-16, channels=2, buffer=1024)
            pygame.mixer.set_num_channels(max(8, pygame.mixer.get_num_channels()))
            for key, filename in self.FILES.items():
                path = self.asset_dir / filename
                if not path.is_file():
                    raise FileNotFoundError(path)
                self._sounds[key] = pygame.mixer.Sound(str(path))
        except (FileNotFoundError, OSError, pygame.error) as exc:
            print(f"[harleycaster-lobby] menu sounds unavailable: {exc}")
            self._sounds.clear()
        return bool(self._sounds)

    def navigate(self, direction):
        if not self._ensure_loaded():
            return
        self._sounds["left" if direction < 0 else "right"].play()
        self._sounds["whoosh"].play()

    def select(self):
        if self._ensure_loaded():
            self._sounds["select"].play()

    @staticmethod
    def _preview_key(song):
        return str(Path(song.chart_path).resolve()).casefold()

    def request_preview(self, song, delay=.18):
        """Debounce carousel movement before starting the selected song."""
        if song is None:
            return
        key = self._preview_key(song)
        if key == self._preview_current_key and self._preview_pending is None:
            return
        self._preview_pending = song
        self._preview_due_at = time.monotonic() + max(0.0, float(delay))

    def _preview_path(self, song):
        safe_name = re.sub(
            r"[^A-Za-z0-9._-]+", "_",
            Path(song.chart_path).name.removesuffix(".chart.json"),
        ).strip("._") or "song"
        return LOBBY_PREVIEW_DIR / f"{safe_name}.radio-v2.ogg"

    def _ensure_radio_preview(self, song):
        output_path = self._preview_path(song)
        if output_path.is_file() and output_path.stat().st_size > 1024:
            return output_path
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg is None:
            return None
        try:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            temp_path = output_path.with_suffix(".tmp.ogg")
            command = [
                ffmpeg, "-v", "error", "-y",
                "-ss", f"{max(0.0, float(song.duration) * .5):.3f}",
                "-i", str(song.audio_path), "-t", "28", "-vn",
                "-af", (
                    "highpass=f=1100:p=2,lowpass=f=3200:p=2,"
                    "acompressor=threshold=-18dB:ratio=3:attack=5:release=80,"
                    "volume=0.72"
                ),
                "-ac", "2", "-ar", "44100", "-c:a", "libvorbis",
                "-q:a", "4", str(temp_path),
            ]
            kwargs = {
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.PIPE,
                "timeout": 45,
                "check": False,
            }
            if os.name == "nt":
                kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
            result = subprocess.run(command, **kwargs)
            if result.returncode != 0 or not temp_path.is_file():
                temp_path.unlink(missing_ok=True)
                return None
            temp_path.replace(output_path)
            return output_path
        except (OSError, subprocess.SubprocessError):
            try:
                temp_path.unlink(missing_ok=True)
            except (OSError, UnboundLocalError):
                pass
            return None

    def _ensure_preview_channels(self):
        if not self._ensure_loaded():
            return False
        pygame.mixer.set_num_channels(max(16, pygame.mixer.get_num_channels()))
        if not self._preview_channels:
            self._preview_channels = (
                pygame.mixer.Channel(12), pygame.mixer.Channel(13)
            )
        return True

    def _start_preview(self, song):
        key = self._preview_key(song)
        preview_path = self._ensure_radio_preview(song)
        if preview_path is None or not self._ensure_preview_channels():
            self._start_unfiltered_fallback(song, key)
            return
        try:
            sound = self._preview_sounds.get(key)
            if sound is None:
                sound = pygame.mixer.Sound(str(preview_path))
                sound.set_volume(.72)
                self._preview_sounds[key] = sound
            for channel in self._preview_channels:
                if channel.get_busy():
                    channel.fadeout(360)
            self._preview_channel_index = 1 - self._preview_channel_index
            channel = self._preview_channels[self._preview_channel_index]
            channel.play(sound, loops=-1, fade_ms=950)
            self._preview_using_music = False
            self._preview_current_key = key
        except pygame.error as exc:
            print(f"[harleycaster-lobby] radio preview unavailable: {exc}")
            self._start_unfiltered_fallback(song, key)

    def _start_unfiltered_fallback(self, song, key):
        """Keep midpoint/fade behavior when ffmpeg is missing."""
        try:
            if pygame.mixer.get_init() is None:
                pygame.mixer.init(
                    frequency=44100, size=-16, channels=2, buffer=1024
                )
            pygame.mixer.music.fadeout(250)
            pygame.mixer.music.load(str(song.audio_path))
            pygame.mixer.music.set_volume(.45)
            pygame.mixer.music.play(
                loops=-1, start=max(0.0, float(song.duration) * .5),
                fade_ms=950,
            )
            self._preview_using_music = True
            self._preview_current_key = key
        except (OSError, pygame.error) as exc:
            print(f"[harleycaster-lobby] song preview unavailable: {exc}")

    def update(self):
        if self._preview_pending is None or time.monotonic() < self._preview_due_at:
            return
        song = self._preview_pending
        self._preview_pending = None
        self._start_preview(song)

    def stop_preview(self, fade_ms=300):
        self._preview_pending = None
        for channel in self._preview_channels:
            if channel.get_busy():
                channel.fadeout(max(0, int(fade_ms)))
        if self._preview_using_music:
            try:
                pygame.mixer.music.fadeout(max(0, int(fade_ms)))
            except pygame.error:
                pass
        self._preview_current_key = None
        self._preview_using_music = False
