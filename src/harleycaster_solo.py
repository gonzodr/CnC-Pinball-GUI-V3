"""Harleycaster Solo: three-lane rhythm minigame for the 640x480 GUI.

Charts are produced by ``guitar_chart_editor.py`` and live beside their audio
in ``assets/GuitarHero/Songs``.  The newest valid chart is selected whenever
the minigame starts, so an editor save is visible without restarting the GUI.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
import platform
import random
from pathlib import Path
import time
import wave
import colorsys

import pygame

import audio_device


ROOT = Path(__file__).resolve().parent
SONGS_DIR = ROOT / "assets" / "GuitarHero" / "Songs"
ART_DIR = ROOT / "assets" / "GuitarHero" / "GameScene"
LAYOUT_PATH = ART_DIR / "scene_layout.json"
FONT_PATH = ROOT / "assets" / "Modak.ttf"
HUD_FONT_PATH = ROOT / "assets" / "fonts" / "BowlbyOneSC-Regular.ttf"
WIDTH, HEIGHT = 640, 480
SPAWN_Y, HIT_Y = 161, 339
TRAVEL_TIME = 1.8
RESULT_SECONDS = 2.8
COUNTDOWN_SECONDS = 3.0
COUNTDOWN_SLOT_SECONDS = COUNTDOWN_SECONDS / 3.0
COUNTDOWN_PLAYER_Y = 117
COUNTDOWN_PLAYER_Y_OFFSET = -15
MISS_NOTE_FADE_SECONDS = .35
MISS_NOTE_FALL_PROGRESS_PER_SEC = .55
MISS_LIMIT = 10
PERFECT_RUN_SCORE = 100000
DIFFICULTY_SCORE_PERCENT = {-3: 50, -2: 65, -1: 80, 0: 100,
                            1: 125, 2: 150, 3: 180}
MUSIC_VOLUME = .90
GUITAR_STEM_VOLUME = .90
GUITAR_MISS_VOLUME = .14
GUITAR_MISS_HOLD_SECONDS = 2.0
GUITAR_DUCK_ATTACK_SECONDS = .06
GUITAR_RECOVER_SECONDS = .12
UPPER_CAMERA_COMBO_CAP = 32.0
PSYCHEDELIC_FADE_START_COMBO = 24.0
PSYCHEDELIC_FULL_COMBO = 30.0
PSYCHEDELIC_FADE_IN_SECONDS = .75
PSYCHEDELIC_FADE_OUT_SECONDS = 1.0
PSYCHEDELIC_MIN_ROTATION_DPS = 6.0
PSYCHEDELIC_MAX_ROTATION_DPS = 18.0
PSYCHEDELIC_ROTATION_STEP = 1.5
OVERDRIVE_FADE_IN_SECONDS = .18
OVERDRIVE_FADE_OUT_SECONDS = .50
PULLOUT_MUSIC_CUT_FRAME = 30
PULLOUT_FLASH_FRAMES = 2
PULLOUT_SPARK_COUNT = 36
PULLOUT_PUFF_IMPACT_SECONDS = .16777
CHEECH_BLINK_MIN_INTERVAL = 2.2
CHEECH_BLINK_MAX_INTERVAL = 5.8
CHEECH_BLINK_DURATION = .18
CHEECH_BLINK_CLOSED_FROM = .035
CHEECH_BLINK_CLOSED_TO = .145
LANE_COLORS = ((82, 224, 76), (255, 86, 69), (189, 86, 250))

# The chart stays identical across difficulty levels. Timing tolerance and
# density and Cheech's miss budget change with the selected level.
DIFFICULTY = {
    # early/late are intentionally asymmetric. Human reaction anticipates a
    # falling target, and the cabinet/audio path can add tens of ms latency.
    -3: {"perfect": .150, "early": .480, "late": .380, "misses": 25,
         "gap": 1.00, "chord": 1, "repeat": 1, "ghost": True},
    -2: {"perfect": .140, "early": .430, "late": .350, "misses": 20,
         "gap": .90, "chord": 1, "repeat": 1, "ghost": True},
    -1: {"perfect": .125, "early": .380, "late": .310, "misses": 15,
         "gap": .80, "chord": 1, "repeat": 2, "ghost": True},
     0: {"perfect": .110, "early": .330, "late": .270, "misses": MISS_LIMIT,
         "gap": .70, "chord": 1, "repeat": 2, "ghost": True},
     1: {"perfect": .090, "early": .260, "late": .210, "misses": 8,
         "gap": .50, "chord": 1, "repeat": 3, "ghost": False},
     2: {"perfect": .070, "early": .190, "late": .160, "misses": 6,
         "gap": .34, "chord": 2, "repeat": 4, "ghost": False},
     3: {"perfect": .050, "early": .125, "late": .105, "misses": 4,
         "gap": .09, "chord": 3, "repeat": 99, "ghost": False},
}


class HarleycasterAssetError(RuntimeError):
    pass


@dataclass
class RhythmNote:
    at: float
    lane: int
    duration: float = 0.0
    judged: bool = False
    holding: bool = False
    hit_offset: float = 0.0
    missed_visual_at: float | None = None
    missed_progress: float = 0.0


def _wav_duration(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as source:
            return source.getnframes() / float(source.getframerate())
    except (OSError, wave.Error, ZeroDivisionError):
        return 0.0


def load_chart(chart_path: Path):
    """Load editor JSON (milliseconds) and the old prototype format."""
    chart_path = Path(chart_path).resolve()
    try:
        data = json.loads(chart_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        raise HarleycasterAssetError(f"Chart nem olvashato: {exc}") from exc
    raw_notes = data.get("notes")
    if not isinstance(raw_notes, list):
        raise HarleycasterAssetError("A chart notes mezoje nem lista")
    generated_format = any("time_ms" in note for note in raw_notes)
    notes = []
    last_time = -1.0
    for source in raw_notes:
        try:
            at = (float(source["time_ms"]) / 1000.0
                  if generated_format else float(source["time"]))
            duration = (float(source.get("duration_ms", 0)) / 1000.0
                        if generated_format else float(source.get("duration", 0)))
            lane = int(source["lane"])
        except (KeyError, TypeError, ValueError) as exc:
            raise HarleycasterAssetError(f"Hibas note a chartban: {source!r}") from exc
        if at < 0 or at < last_time or lane not in (0, 1, 2) or duration < 0:
            raise HarleycasterAssetError("Chart idorend/lane/duration hiba")
        notes.append(RhythmNote(at, lane, duration))
        last_time = at
    audio_name = data.get("audio")
    if audio_name:
        audio_path = chart_path.parent / Path(str(audio_name)).name
    else:
        matches = [path for path in chart_path.parent.glob(chart_path.stem.replace(
            ".chart", "") + ".*") if path.suffix.lower() in (".wav", ".ogg", ".mp3")]
        audio_path = matches[0] if matches else None
    if audio_path is None or not audio_path.is_file():
        raise HarleycasterAssetError(f"A chart zeneje nem talalhato: {audio_name!r}")
    duration = float(data.get("duration", 0) or 0)
    if duration <= 0 and audio_path.suffix.lower() == ".wav":
        duration = _wav_duration(audio_path)
    if duration <= 0:
        duration = max((note.at + note.duration for note in notes), default=0) + 2.0
    if not notes or duration <= 0:
        raise HarleycasterAssetError("A chart ures vagy nincs ervenyes hossza")
    return data, notes, audio_path.resolve(), duration


def resolve_playback_stems(audio_path: Path):
    """Return (backing, guitar), falling back to the unsplit master."""
    audio_path = Path(audio_path).resolve()
    companion_pair = (
        audio_path.with_name(f"{audio_path.stem}.no_guitar.wav"),
        audio_path.with_name(f"{audio_path.stem}.guitar.wav"),
    )
    cache_dir = (
        audio_path.parent.parent / ".stem_cache" / "htdemucs_6s"
        / audio_path.stem
    )
    cached_pair = (cache_dir / "no_guitar.wav", cache_dir / "guitar.wav")
    for backing_path, guitar_path in (companion_pair, cached_pair):
        if not backing_path.is_file() or not guitar_path.is_file():
            continue
        backing_duration = _wav_duration(backing_path)
        guitar_duration = _wav_duration(guitar_path)
        if (backing_duration > 0.0 and guitar_duration > 0.0
                and abs(backing_duration - guitar_duration) <= .10):
            return backing_path.resolve(), guitar_path.resolve()
    return audio_path, None


def discover_chart(songs_dir: Path = SONGS_DIR) -> Path:
    candidates = sorted(songs_dir.glob("*.chart.json"),
                        key=lambda path: path.stat().st_mtime, reverse=True)
    errors = []
    for candidate in candidates:
        try:
            load_chart(candidate)
            return candidate
        except HarleycasterAssetError as exc:
            errors.append(f"{candidate.name}: {exc}")
    detail = "; ".join(errors) if errors else "nincs .chart.json"
    raise HarleycasterAssetError(f"Nincs jatszhato Harleycaster chart: {detail}")

class HarleycasterSoloGame:
    """State-machine compatible rhythm game with pygame and hardware input."""

    _ART_CACHE = None

    def __init__(self, chart_path=None, difficulty=0):
        self.chart_path = Path(chart_path) if chart_path else discover_chart()
        self.chart, self._source_notes, self.audio_path, self.duration = load_chart(
            self.chart_path)
        self.backing_audio_path, self.guitar_audio_path = (
            resolve_playback_stems(self.audio_path)
        )
        self.title = str(self.chart.get("title") or self.audio_path.stem)
        self.set_difficulty(difficulty)
        self._load_art()
        self._load_countdown_assets()
        self._load_miss_sounds()
        self._load_pullout_sound()
        self._load_guitar_stem()
        self._hardware_mask = 0
        self._held_lanes = [False, False, False]
        self._blink_rng = random.Random()
        self._audio_started = False
        self._audio_clock_start = None
        self._music_active = False
        self.reset()

    def set_difficulty(self, value):
        try:
            value = int(value)
        except (TypeError, ValueError):
            value = 0
        self.difficulty_level = max(-3, min(3, value))
        self.rules = DIFFICULTY[self.difficulty_level]
        if hasattr(self, "_source_notes"):
            self.notes = self._thin_notes(self._source_notes)
            # Normalize against a flawless run of this exact playable chart,
            # including its combo bonuses. Compute once, before play begins.
            self._maximum_raw_score = max(1, sum(
                1000 * self._multiplier_for_combo(index)
                for index in range(1, len(self.notes) + 1)
            ))

    def _thin_notes(self, source_notes):
        """Keep musical time groups while removing unplayably close attacks."""
        groups = []
        for note in source_notes:
            if groups and abs(groups[-1][0].at - note.at) < .0005:
                groups[-1].append(note)
            else:
                groups.append([note])
        selected = []
        last_group_time = -999.0
        last_lane = None
        repeat_count = 0
        for group in groups:
            at = group[0].at
            has_sustain = any(note.duration > 0.0 for note in group)
            if at - last_group_time < self.rules["gap"] and not has_sustain:
                continue
            ordered = list(group)
            if self.rules["chord"] == 1:
                alternatives = [note for note in ordered if note.lane != last_lane]
                if repeat_count >= self.rules["repeat"]:
                    if not alternatives:
                        continue
                    ordered = alternatives
            chosen = ordered[:self.rules["chord"]]
            for note in chosen:
                selected.append(RhythmNote(note.at, note.lane, note.duration))
            primary_lane = chosen[0].lane
            if primary_lane == last_lane:
                repeat_count += 1
            else:
                last_lane = primary_lane
                repeat_count = 1
            last_group_time = at
        return selected

    @staticmethod
    def _scale(surface, size):
        smooth_ok = platform.machine().lower() not in ("armv7l", "armv6l")
        scaler = pygame.transform.smoothscale if smooth_ok else pygame.transform.scale
        return scaler(surface, size)

    def _load_image(self, path, alpha=True):
        path = Path(path)
        if not path.is_file():
            raise HarleycasterAssetError(f"Hianyzo Harleycaster kep: {path}")
        try:
            loaded = pygame.image.load(str(path))
            loaded = loaded.convert_alpha() if alpha else loaded.convert()
            return loaded
        except pygame.error as exc:
            raise HarleycasterAssetError(f"Kep nem toltheto be: {path.name}: {exc}") from exc

    def _load_sequence(self, directory):
        directory = Path(directory)
        paths = sorted(directory.glob("*.png"))
        if not paths:
            raise HarleycasterAssetError(f"Ures Harleycaster szekvencia: {directory}")
        return tuple(self._load_image(path) for path in paths)

    def _load_prefixed_sequence(self, prefix):
        prefix = Path(prefix)
        paths = sorted(prefix.parent.glob(prefix.name + "*.png"))
        if not paths:
            raise HarleycasterAssetError(
                f"Ures Harleycaster hit feedback szekvencia: {prefix}")
        return tuple(self._load_image(path) for path in paths)

    def _font(self, size):
        return pygame.font.Font(str(FONT_PATH) if FONT_PATH.is_file() else None, size)

    def _load_art(self):
        try:
            self.scene_layout = json.loads(LAYOUT_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as exc:
            raise HarleycasterAssetError(f"Scene layout nem olvashato: {exc}") from exc
        if self.scene_layout.get("canvas") != [WIDTH, HEIGHT]:
            raise HarleycasterAssetError("A GAME_SCENE nem 640x480-as")

        if HarleycasterSoloGame._ART_CACHE is None:
            layers = self.scene_layout["layers"]
            chong = self.scene_layout["chong_comp"]
            hud = self.scene_layout["hud"]
            psychedelic = self.scene_layout["psychedelic_background"]
            heads = {
                name: self._load_image(ART_DIR / spec["file"])
                for name, spec in chong["heads"].items()
            }
            HarleycasterSoloGame._ART_CACHE = {
                "base": self._load_image(
                    ART_DIR / self.scene_layout["fallback_background"]),
                "bgr_upper": self._load_image(
                    ART_DIR / layers["BGR_Upper"]["file"]),
                "psychedelic_background": self._scale(
                    self._load_image(ART_DIR / psychedelic["file"]),
                    tuple(psychedelic["render_size"]),
                ),
                "bgr_lower": self._load_image(
                    ART_DIR / layers["BGR_UNTER"]["file"]),
                "amp": self._load_image(ART_DIR / layers["Amp"]["file"]),
                "highway": self._load_image(
                    ART_DIR / layers["NoteHighway"]["file"]),
                "noise": self._load_sequence(
                    ART_DIR / layers["Ricsaj"]["directory"]),
                "sound_wave": self._load_sequence(
                    ART_DIR / layers["Hang"]["directory"]),
                "idle": self._load_sequence(
                    ART_DIR / layers["Idle"]["directory"]),
                "idle_blink": self._load_image(
                    ART_DIR / layers["Idle"]["blink_overlay"]),
                "crawl": self._load_sequence(
                    ART_DIR / layers["Crawl"]["directory"]),
                "pullout": self._load_sequence(
                    ART_DIR / layers["Pullout"]["directory"]),
                "chong_body": self._load_sequence(
                    ART_DIR / chong["body"]["directory"]),
                "chong_hand": self._load_image(
                    ART_DIR / chong["left_hand"]["file"]),
                "chong_heads": heads,
                "hit_feedback": tuple(
                    self._load_prefixed_sequence(ART_DIR / prefix)
                    for prefix in self.scene_layout["hit_feedback"]["directories"]
                ),
                "hud_combo": self._load_image(
                    ART_DIR / hud["combo"]["file"]),
                "hud_score": self._load_image(
                    ART_DIR / hud["score"]["file"]),
                "hud_miss": self._load_image(
                    ART_DIR / hud["miss"]["file"]),
            }
        self.art = HarleycasterSoloGame._ART_CACHE
        self._chong_comp_surface = pygame.Surface(
            (WIDTH, HEIGHT), pygame.SRCALPHA).convert_alpha()
        self._upper_camera_surface = pygame.Surface(
            (WIDTH, HEIGHT), pygame.SRCALPHA).convert_alpha()
        self.font_hud = self._font(21)
        self.font_judgement = self._font(31)
        self.font_result = self._font(40)
        self._hud_font_cache = {}
        self.result_overlay = pygame.Surface((WIDTH, HEIGHT), pygame.SRCALPHA)
        self.result_overlay.fill((8, 6, 15, 177))

    def reset(self):
        self._stop_music()
        if getattr(self, "_countdown_sound_channel", None) is not None:
            self._countdown_sound_channel.stop()
            self._countdown_sound_channel = None
        for channel in getattr(self, "_miss_sound_channels", ()):
            channel.stop()
        self._miss_sound_channels = []
        self._last_miss_sound = None
        if getattr(self, "_pullout_sound_channel", None) is not None:
            self._pullout_sound_channel.stop()
        self._pullout_sound_started = False
        self._guitar_gain = GUITAR_STEM_VOLUME
        self._guitar_duck_hold_remaining = 0.0
        for note in self.notes:
            note.judged = False
            note.holding = False
            note.hit_offset = 0.0
            note.missed_visual_at = None
            note.missed_progress = 0.0
        self.score = 0
        self._raw_score = 0
        self.combo = 0
        self._camera_combo_visual = 0.0
        self._overdrive_visual = 0.0
        self._heated_feedback_cache = [None, None, None]
        self._psychedelic_visual = 0.0
        self._psychedelic_angle = 0.0
        self._psychedelic_rotated_key = None
        self._psychedelic_rotated_surface = None
        self.best_combo = 0
        self.hits = 0
        self.misses = 0
        self.cheech = 0.0
        self.outcome = None
        self.last_judgement = ""
        self.judgement_until = 0.0
        self.judgement_color = (255, 246, 205)
        self.hit_lane = None
        self.hit_flash_until = 0.0
        self._hit_animation_elapsed = [-1.0, -1.0, -1.0]
        self.song_time = -TRAVEL_TIME
        self.phase = "playing"
        self.countdown_elapsed = COUNTDOWN_SECONDS
        self._countdown_sound_number = None
        self.visual_time = 0.0
        self._crawl_active = False
        self._crawl_elapsed = 0.0
        self._crawl_frame_index = 0
        self._crawl_queue = 0
        self._crawl_display_progress = 0.0
        self._crawl_step_from = 0.0
        self._crawl_step_to = 0.0
        self._cheech_blink_elapsed = -1.0
        self._cheech_blink_wait = self._next_cheech_blink_wait()
        self._pullout_elapsed = 0.0
        self._pullout_frame_index = 0
        self._pullout_complete = False
        self._pullout_music_cut = False
        self._pullout_effect_triggered = False
        self._pullout_particles = []
        self._pullout_chong_freeze_time = None
        self._pullout_frozen_fret_hand_angle = 0.0
        self._pullout_frozen_fret_hand_y_offset = 0.0
        self._fret_hand_angle = 0.0
        self._fret_hand_y_offset = 0.0
        self._fret_hand_lane = 2
        self.active_head = self.scene_layout["chong_comp"]["active_head"]
        self.result_elapsed = 0.0
        self.finished = False
        self._audio_started = False
        self._audio_clock_start = None
        self._hardware_mask = 0
        self._held_lanes = [False, False, False]

    def _refresh_audio(self):
        """A szerviz menu kilepeskor bezarja a mixert, ez a jatek viszont
        tulel ket menet kozott (_preloaded_harleycaster). Az akkor
        betoltott Sound objektumok felszabaditott memoriara mutatnak, es
        a lejatszasuk SIGSEGV-vel megoli a folyamatot - ezert eldobjuk
        oket, a lusta betoltok pedig ujra feltoltik.
        """
        if not audio_device.stale(self._audio_epoch):
            return
        self._audio_epoch = audio_device.epoch()
        self._countdown_sounds = {}
        self._miss_sounds = {}
        self._pullout_sound = None
        self._load_countdown_sounds()
        self._load_miss_sounds()
        self._load_pullout_sound()

    def activate(self):
        self._refresh_audio()
        self.reset()
        self.phase = "countdown"
        self.countdown_elapsed = 0.0
        self._play_countdown_sound(3)

    @staticmethod
    def _outlined_text(font, value, color, outline=(28, 5, 52), width=3):
        core = font.render(str(value), True, color)
        edge = font.render(str(value), True, outline)
        surface = pygame.Surface(
            (core.get_width() + width * 2, core.get_height() + width * 2),
            pygame.SRCALPHA,
        ).convert_alpha()
        for offset_x in range(-width, width + 1):
            for offset_y in range(-width, width + 1):
                if offset_x * offset_x + offset_y * offset_y <= width * width:
                    surface.blit(edge, (width + offset_x, width + offset_y))
        surface.blit(core, (width, width))
        return surface

    def _load_countdown_assets(self):
        self.countdown_label_font = self._font(30)
        ui_dir = ROOT / "assets" / "GuitarHero" / "UI"
        self._countdown_frame = self._load_image(
            ui_dir / "PUFF_COUNTDOWN_FRAME.png"
        )
        self.countdown_numbers = {
            number: self._load_image(
                ui_dir / f"PUFF_COUNTDOWN_{number}.png"
            )
            for number in (3, 2, 1)
        }
        self._countdown_shade = pygame.Surface(
            (WIDTH, HEIGHT), pygame.SRCALPHA
        ).convert_alpha()
        self._countdown_shade.fill((16, 7, 2, 104))
        self.challenge_player = None
        self._countdown_player_label = None
        # Melyik hangeszkoz-korszakban toltottunk (lasd audio_device).
        self._audio_epoch = audio_device.epoch()
        self._countdown_sounds = {}
        self._countdown_sound_channel = None
        self._countdown_sound_number = None
        self._load_countdown_sounds()

    def _load_countdown_sounds(self):
        fx_dir = ROOT / "assets" / "Minigame" / "Sound" / "FX"
        path = fx_dir / "countdown.wav"
        try:
            if pygame.mixer.get_init() is None:
                pygame.mixer.init(
                    frequency=44100, size=-16, channels=2, buffer=1024
                )
            if path.is_file():
                self._countdown_sounds["normal"] = pygame.mixer.Sound(
                    str(path)
                )
            else:
                print(
                    "[harleycaster] countdown sound missing: "
                    "Sound/FX/countdown.wav"
                )
        except pygame.error as exc:
            self._countdown_sounds.clear()
            print(f"[harleycaster] countdown sound unavailable: {exc}")

    def _play_countdown_sound(self, number):
        if number == self._countdown_sound_number:
            return
        self._countdown_sound_number = number
        if self._countdown_sound_channel is not None:
            self._countdown_sound_channel.stop()
        # A rovid Munchies countdown-kattanast hasznaljuk mindharom szamnal.
        # A countdown2.wav hosszu UFO/start stingeret szandekosan nem jatszuk.
        sound = self._countdown_sounds.get("normal")
        self._countdown_sound_channel = (
            sound.play() if sound is not None else None
        )

    def _load_miss_sounds(self):
        fx_dir = ROOT / "assets" / "GuitarHero" / "FX"
        self._miss_sounds = []
        self._miss_sound_channels = []
        self._last_miss_sound = None
        try:
            if pygame.mixer.get_init() is None:
                pygame.mixer.init(
                    frequency=48000, size=-16, channels=2, buffer=1024
                )
            for number in range(1, 7):
                path = fx_dir / f"miss{number}.wav"
                if not path.is_file():
                    print(f"[harleycaster] miss sound missing: {path.name}")
                    continue
                sound = pygame.mixer.Sound(str(path))
                sound.set_volume(.88)
                self._miss_sounds.append(sound)
        except (pygame.error, OSError) as exc:
            self._miss_sounds.clear()
            print(f"[harleycaster] miss sounds unavailable: {exc}")

    def _load_pullout_sound(self):
        self._pullout_sound = None
        self._pullout_sound_channel = None
        self._pullout_sound_started = False
        fx_dir = ROOT / "assets" / "GuitarHero" / "FX"
        candidates = (fx_dir / "puff.wav", fx_dir / "pufffff.wav")
        path = next((candidate for candidate in candidates
                     if candidate.is_file()), None)
        if path is None:
            print("[harleycaster] pullout sound missing: puff.wav")
            return
        try:
            if pygame.mixer.get_init() is None:
                pygame.mixer.init(
                    frequency=48000, size=-16, channels=2, buffer=1024
                )
            if pygame.mixer.get_num_channels() < 16:
                pygame.mixer.set_num_channels(16)
            self._pullout_sound = pygame.mixer.Sound(str(path))
            self._pullout_sound.set_volume(1.0)
            self._pullout_sound_channel = pygame.mixer.Channel(14)
        except (pygame.error, OSError) as exc:
            self._pullout_sound = None
            self._pullout_sound_channel = None
            print(f"[harleycaster] pullout sound unavailable: {exc}")

    def _play_pullout_sound(self):
        if self._pullout_sound_started:
            return
        self._pullout_sound_started = True
        if (self._pullout_sound is None
                or self._pullout_sound_channel is None):
            return
        try:
            self._pullout_sound_channel.play(self._pullout_sound)
        except pygame.error:
            pass

    def _pullout_sound_busy(self):
        if (not self._pullout_sound_started
                or self._pullout_sound_channel is None):
            return False
        try:
            return bool(self._pullout_sound_channel.get_busy())
        except pygame.error:
            return False

    def _load_guitar_stem(self):
        self._guitar_stem_sound = None
        self._guitar_stem_channel = None
        self._guitar_gain = GUITAR_STEM_VOLUME
        self._guitar_duck_hold_remaining = 0.0
        if self.guitar_audio_path is None:
            print("[harleycaster] stem pair unavailable; using master mix")
            return
        try:
            if pygame.mixer.get_init() is None:
                pygame.mixer.init(
                    frequency=48000, size=-16, channels=2, buffer=1024
                )
            if pygame.mixer.get_num_channels() < 16:
                pygame.mixer.set_num_channels(16)
            self._guitar_stem_sound = pygame.mixer.Sound(
                str(self.guitar_audio_path)
            )
            # A magas dedikalt csatorna nem vagja el a Puff loading elejen
            # meg futo START.wav-ot, amelyet Sound.play() jellemzoen a 0-s
            # automatikus csatornara tesz.
            self._guitar_stem_channel = pygame.mixer.Channel(15)
        except (pygame.error, OSError) as exc:
            self._guitar_stem_sound = None
            self._guitar_stem_channel = None
            self.guitar_audio_path = None
            self.backing_audio_path = self.audio_path
            print(f"[harleycaster] guitar stem unavailable: {exc}")

    def _play_miss_sound(self):
        if not self._miss_sounds:
            return
        choices = [
            sound for sound in self._miss_sounds
            if sound is not self._last_miss_sound
        ] or self._miss_sounds
        sound = random.choice(choices)
        self._last_miss_sound = sound
        channel = sound.play()
        if channel is not None:
            self._miss_sound_channels = [
                active for active in self._miss_sound_channels
                if active.get_busy()
            ]
            self._miss_sound_channels.append(channel)

    def _set_guitar_gain(self, volume):
        self._guitar_gain = max(
            GUITAR_MISS_VOLUME, min(GUITAR_STEM_VOLUME, float(volume))
        )
        if self._guitar_stem_channel is None:
            return
        try:
            self._guitar_stem_channel.set_volume(self._guitar_gain)
        except pygame.error:
            pass

    def _duck_guitar_for_miss(self):
        if self._guitar_stem_channel is None:
            return
        self._guitar_duck_hold_remaining = GUITAR_MISS_HOLD_SECONDS

    def _restore_guitar_after_hit(self):
        self._guitar_duck_hold_remaining = 0.0

    def _update_guitar_duck(self, dt):
        if self._guitar_stem_channel is None:
            return
        self._guitar_duck_hold_remaining = max(
            0.0, self._guitar_duck_hold_remaining - dt
        )
        target = (
            GUITAR_MISS_VOLUME
            if self._guitar_duck_hold_remaining > 0.0
            else GUITAR_STEM_VOLUME
        )
        duration = (
            GUITAR_DUCK_ATTACK_SECONDS
            if target < self._guitar_gain else GUITAR_RECOVER_SECONDS
        )
        step = (
            (GUITAR_STEM_VOLUME - GUITAR_MISS_VOLUME)
            * dt / max(.001, duration)
        )
        if target < self._guitar_gain:
            self._set_guitar_gain(max(target, self._guitar_gain - step))
        elif target > self._guitar_gain:
            self._set_guitar_gain(min(target, self._guitar_gain + step))

    def set_challenge_player(self, player_num):
        """Show PLAYER X only when the surrounding game is multiplayer."""
        try:
            player_num = int(player_num)
        except (TypeError, ValueError):
            player_num = 0
        self.challenge_player = player_num if 1 <= player_num <= 4 else None
        self._countdown_player_label = (
            self._outlined_text(
                self.countdown_label_font,
                f"PLAYER {self.challenge_player}",
                (255, 226, 151),
                outline=(20, 8, 3),
                width=4,
            )
            if self.challenge_player is not None
            else None
        )

    def countdown_number(self):
        slot = min(2, int(
            (self.countdown_elapsed + 1e-9) / COUNTDOWN_SLOT_SECONDS
        ))
        return 3 - slot

    def _start_music(self):
        if self._audio_started:
            return
        self._audio_started = True
        self._audio_clock_start = time.monotonic()
        try:
            if pygame.mixer.get_init() is None:
                pygame.mixer.init(frequency=44100, size=-16, channels=2, buffer=1024)
            pygame.mixer.music.load(str(self.backing_audio_path))
            pygame.mixer.music.set_volume(MUSIC_VOLUME)
            pygame.mixer.music.play(loops=0)
            if (self._guitar_stem_sound is not None
                    and self._guitar_stem_channel is not None):
                self._guitar_stem_channel.stop()
                self._guitar_stem_channel.play(self._guitar_stem_sound)
                self._set_guitar_gain(GUITAR_STEM_VOLUME)
            self._music_active = True
            self._guitar_duck_hold_remaining = 0.0
            if self.guitar_audio_path is None:
                mix_name = self.audio_path.name
            else:
                mix_name = (
                    f"{self.backing_audio_path.name} + "
                    f"{self.guitar_audio_path.name}"
                )
            print(f"[harleycaster] playing {mix_name} / {self.chart_path.name}")
        except pygame.error as exc:
            # Keep the visual/chart clock alive for diagnostics, but make the
            # missing device visible in the log instead of crashing the GUI.
            self._music_active = False
            print(f"[harleycaster] audio unavailable: {exc}")

    def _stop_music(self):
        guitar_channel = getattr(self, "_guitar_stem_channel", None)
        if guitar_channel is not None:
            try:
                guitar_channel.stop()
            except pygame.error:
                pass
        if getattr(self, "_music_active", False):
            try:
                pygame.mixer.music.stop()
            except pygame.error:
                pass
        try:
            pygame.mixer.music.unload()
        except pygame.error:
            pass
        self._music_active = False
        self._guitar_duck_hold_remaining = 0.0
        self._guitar_gain = GUITAR_STEM_VOLUME

    def _playback_time(self):
        if self._audio_clock_start is None:
            return max(0.0, self.song_time)
        fallback = time.monotonic() - self._audio_clock_start
        try:
            position_ms = pygame.mixer.music.get_pos()
        except pygame.error:
            position_ms = -1
        return position_ms / 1000.0 if position_ms >= 0 else fallback

    def _feedback(self, label, lane=None, color=(255, 246, 205)):
        self.last_judgement = label
        self.judgement_until = self.song_time + .55
        self.judgement_color = color
        if lane is not None:
            self.hit_lane = lane
            self.hit_flash_until = self.song_time + .24
            self._hit_animation_elapsed[lane] = 0.0

    def _finish(self, outcome):
        if self.outcome is not None:
            return
        self.outcome = outcome
        self.result_elapsed = 0.0
        if outcome == "UNPLUGGED":
            self.cheech = 1.0
            self._crawl_display_progress = 1.0
            self._crawl_active = False
            self._crawl_queue = 0
            self._crawl_frame_index = len(self.art["crawl"]) - 1
            self._pullout_elapsed = 0.0
            self._pullout_frame_index = 0
            self._pullout_complete = False
            self._pullout_music_cut = False
            self._pullout_effect_triggered = False
            self._pullout_particles = []
            self._pullout_sound_started = False
            self._pullout_chong_freeze_time = None
            self._pullout_frozen_fret_hand_angle = self._fret_hand_angle
            self._pullout_frozen_fret_hand_y_offset = (
                self._fret_hand_y_offset
            )

    def _trigger_pullout_effect(self):
        if self._pullout_effect_triggered:
            return
        self._pullout_effect_triggered = True
        origin = self.scene_layout["layers"]["Pullout"]["spark_origin"]
        rng = random.Random(0xCA61E)
        particles = []
        for _index in range(PULLOUT_SPARK_COUNT):
            angle = rng.uniform(math.pi * .72, math.pi * 1.28)
            speed = rng.uniform(170.0, 430.0)
            particles.append({
                "x": float(origin[0]) + rng.uniform(-3.0, 3.0),
                "y": float(origin[1]) + rng.uniform(-4.0, 4.0),
                "vx": math.cos(angle) * speed,
                "vy": math.sin(angle) * speed - rng.uniform(30.0, 135.0),
                "age": 0.0,
                "life": rng.uniform(.30, .72),
                "size": rng.choice((1, 1, 2, 2, 3)),
            })
        self._pullout_particles = particles

    def _update_pullout_particles(self, dt):
        alive = []
        for particle in self._pullout_particles:
            particle["age"] += dt
            if particle["age"] >= particle["life"]:
                continue
            particle["x"] += particle["vx"] * dt
            particle["y"] += particle["vy"] * dt
            particle["vy"] += 520.0 * dt
            particle["vx"] *= max(0.0, 1.0 - 1.2 * dt)
            alive.append(particle)
        self._pullout_particles = alive

    def _start_crawl_step(self):
        if self._crawl_active or self._crawl_queue <= 0:
            return
        self._crawl_queue -= 1
        self._crawl_active = True
        self._crawl_elapsed = 0.0
        self._crawl_frame_index = 0
        # A crawl always begins with open eyes. Starting a fresh random wait
        # prevents a queued blink on the first idle frame after the movement.
        self._cheech_blink_elapsed = -1.0
        self._cheech_blink_wait = self._next_cheech_blink_wait()
        self._crawl_step_from = self._crawl_display_progress
        step = 1.0 / float(self.rules["misses"])
        self._crawl_step_to = min(1.0, self._crawl_step_from + step)

    def _queue_crawl_step(self):
        self._crawl_queue += 1
        self._start_crawl_step()

    def _next_cheech_blink_wait(self):
        return self._blink_rng.uniform(
            CHEECH_BLINK_MIN_INTERVAL,
            CHEECH_BLINK_MAX_INTERVAL,
        )

    def _update_cheech_blink(self, dt):
        """Advance a non-periodic blink only while Cheech is idling."""
        if self.outcome == "UNPLUGGED" or self._crawl_active:
            return
        remaining = max(0.0, float(dt))
        if self._cheech_blink_elapsed >= 0.0:
            self._cheech_blink_elapsed += remaining
        else:
            self._cheech_blink_wait -= remaining
            if self._cheech_blink_wait <= 0.0:
                self._cheech_blink_elapsed = -self._cheech_blink_wait
        if self._cheech_blink_elapsed >= CHEECH_BLINK_DURATION:
            self._cheech_blink_elapsed = -1.0
            self._cheech_blink_wait = self._next_cheech_blink_wait()

    def _cheech_blink_closed(self):
        return (
            not self._crawl_active
            and self.outcome != "UNPLUGGED"
            and CHEECH_BLINK_CLOSED_FROM
            <= self._cheech_blink_elapsed
            <= CHEECH_BLINK_CLOSED_TO
        )

    def _update_scene_animation(self, dt):
        self.visual_time += dt
        camera_target = max(0.0, min(UPPER_CAMERA_COMBO_CAP,
                                     float(self.combo)))
        if camera_target >= self._camera_combo_visual:
            self._camera_combo_visual = camera_target
        else:
            # A miss drops the gameplay combo immediately, while the camera
            # takes exactly one second to pull back from its current zoom.
            self._camera_combo_visual = max(
                camera_target,
                self._camera_combo_visual - UPPER_CAMERA_COMBO_CAP * dt,
            )
        overdrive_target = 1.0 if self._combo_multiplier() > 1 else 0.0
        if overdrive_target >= self._overdrive_visual:
            self._overdrive_visual = min(
                overdrive_target,
                self._overdrive_visual + dt / OVERDRIVE_FADE_IN_SECONDS,
            )
        else:
            self._overdrive_visual = max(
                overdrive_target,
                self._overdrive_visual - dt / OVERDRIVE_FADE_OUT_SECONDS,
            )
        psychedelic_target = self._psychedelic_combo_target()
        if psychedelic_target >= self._psychedelic_visual:
            fade_step = dt / PSYCHEDELIC_FADE_IN_SECONDS
            self._psychedelic_visual = min(
                psychedelic_target, self._psychedelic_visual + fade_step)
        else:
            fade_step = dt / PSYCHEDELIC_FADE_OUT_SECONDS
            self._psychedelic_visual = max(
                psychedelic_target, self._psychedelic_visual - fade_step)
        if self._psychedelic_visual > 0.0:
            degrees_per_second = (
                PSYCHEDELIC_MIN_ROTATION_DPS
                + (PSYCHEDELIC_MAX_ROTATION_DPS
                   - PSYCHEDELIC_MIN_ROTATION_DPS)
                * self._psychedelic_visual
            )
            self._psychedelic_angle = (
                self._psychedelic_angle + degrees_per_second * dt
            ) % 360.0
        hit_fps = float(self.scene_layout["hit_feedback"]["fps"])
        for lane, elapsed in enumerate(self._hit_animation_elapsed):
            if elapsed >= 0.0:
                duration = len(self.art["hit_feedback"][lane]) / hit_fps
                self._hit_animation_elapsed[lane] = min(duration, elapsed + dt)
        self._update_cheech_blink(dt)
        if self.outcome == "UNPLUGGED":
            pullout = self.scene_layout["layers"]["Pullout"]
            frame_count = len(self.art["pullout"])
            duration = frame_count / float(pullout["fps"])
            self._pullout_elapsed = min(
                duration, self._pullout_elapsed + dt
            )
            self._pullout_frame_index = min(
                frame_count - 1,
                int(self._pullout_elapsed * pullout["fps"]),
            )
            cut_time = PULLOUT_MUSIC_CUT_FRAME / float(pullout["fps"])
            puff_start_time = max(
                0.0, cut_time - PULLOUT_PUFF_IMPACT_SECONDS
            )
            if (not self._pullout_sound_started
                    and self._pullout_elapsed >= puff_start_time):
                self._play_pullout_sound()
            # Age particles from earlier frames before spawning the burst.
            # This keeps a large update step from immediately consuming the
            # sparks created on the cable-disconnect frame.
            self._update_pullout_particles(dt)
            if (not self._pullout_music_cut
                    and self._pullout_frame_index >= PULLOUT_MUSIC_CUT_FRAME):
                overshoot = max(0.0, self._pullout_elapsed - cut_time)
                self._pullout_chong_freeze_time = max(
                    0.0, self.visual_time - overshoot
                )
                self._pullout_frozen_fret_hand_angle = self._fret_hand_angle
                self._pullout_frozen_fret_hand_y_offset = (
                    self._fret_hand_y_offset
                )
                self._trigger_pullout_effect()
                self._pullout_music_cut = True
                self._stop_music()
            if self._pullout_elapsed >= duration:
                self._pullout_complete = True
                if not self._pullout_music_cut:
                    self._pullout_music_cut = True
                    self._stop_music()
            return
        if not self._crawl_active:
            self._start_crawl_step()
            return
        crawl = self.scene_layout["layers"]["Crawl"]
        frame_count = len(self.art["crawl"])
        duration = frame_count / float(crawl["fps"])
        self._crawl_elapsed = min(duration, self._crawl_elapsed + dt)
        progress = min(1.0, self._crawl_elapsed / duration)
        self._crawl_display_progress = (
            self._crawl_step_from
            + (self._crawl_step_to - self._crawl_step_from) * progress
        )
        self._crawl_frame_index = min(
            frame_count - 1, int(self._crawl_elapsed * crawl["fps"])
        )
        if progress >= 1.0:
            self._crawl_active = False
            self._crawl_display_progress = self._crawl_step_to
            self._crawl_frame_index = frame_count - 1
            self._start_crawl_step()

    def _miss(self, lane=None):
        self.combo = 0
        self.misses += 1
        self._play_miss_sound()
        self._duck_guitar_for_miss()
        self.cheech = min(
            1.0, self.cheech + 1.0 / float(self.rules["misses"])
        )
        self._queue_crawl_step()
        self._feedback("MISS!", color=(255, 86, 69))
        if self.misses >= self.rules["misses"]:
            self._finish("UNPLUGGED")

    def _mark_note_missed(self, note):
        note.judged = True
        note.holding = False
        note.missed_visual_at = self.visual_time
        note.missed_progress = max(
            1.0,
            1.0 - (note.at - self.song_time) / TRAVEL_TIME,
        )

    def _miss_note_visual(self, note):
        if note.missed_visual_at is None:
            return None
        age = max(0.0, self.visual_time - note.missed_visual_at)
        if age >= MISS_NOTE_FADE_SECONDS:
            return None
        progress = (
            note.missed_progress + age * MISS_NOTE_FALL_PROGRESS_PER_SEC
        )
        alpha = round(255 * (1.0 - age / MISS_NOTE_FADE_SECONDS) ** 2)
        return progress, alpha

    def _complete_note(self, note):
        """Resolve a tap or fully-held note and award its score/combo."""
        note.judged = True
        note.holding = False
        perfect = abs(note.hit_offset) <= self.rules["perfect"]
        self.combo += 1
        self.best_combo = max(self.best_combo, self.combo)
        self.hits += 1
        self._restore_guitar_after_hit()
        self._set_fret_hand_lane(note.lane)
        multiplier = self._combo_multiplier()
        self._raw_score += (1000 if perfect else 500) * multiplier
        # Integer arithmetic keeps live HUD, results and persisted records
        # identical, without per-note rounding drift or end-of-song bonuses.
        self.score = (
            self._raw_score * PERFECT_RUN_SCORE
            * DIFFICULTY_SCORE_PERCENT[self.difficulty_level]
            // (self._maximum_raw_score * 100)
        )
        if self.combo % 8 == 0 and self.misses > 0:
            # A visual retreat never erases recorded misses; it only gives the
            # player a small comeback on Cheech's position.
            self.cheech = max(0.0, self.cheech - .055)
        self._feedback(
            "PERFECT!" if perfect else "GOOD!",
            lane=note.lane,
            color=(255, 245, 110) if perfect else (126, 255, 150),
        )

    def _combo_multiplier(self):
        """Return the deliberately sparse party-friendly score multiplier."""
        return self._multiplier_for_combo(self.combo)

    @staticmethod
    def _multiplier_for_combo(combo):
        if combo >= 50:
            return 4
        if combo >= 40:
            return 3
        if combo >= 30:
            return 2
        return 1

    def press(self, lane, song_time=None):
        if self.outcome is not None or lane not in (0, 1, 2):
            return
        now = self._playback_time() if song_time is None and self._audio_started \
            else (self.song_time if song_time is None else float(song_time))
        self.song_time = now
        candidates = [note for note in self.notes
                      if note.lane == lane and not note.judged
                      and not note.holding
                      and -self.rules["late"] <= note.at - now
                      <= self.rules["early"]]
        if not candidates:
            # Easy/Normal party play uses ghost tapping: an enthusiastic or
            # very early press does not move Cheech. The note can still be hit
            # on the next press and is penalised only after passing the lane.
            if not self.rules["ghost"]:
                self._miss(lane)
            return
        note = min(candidates, key=lambda item: abs(item.at - now))
        note.hit_offset = now - note.at
        if note.duration > 0.0:
            note.holding = True
            self._set_fret_hand_lane(lane)
            return
        self._complete_note(note)

    def update(self, dt):
        dt = max(0.0, min(float(dt), .1))
        if self.finished:
            return
        if self.phase == "countdown":
            self.countdown_elapsed = min(
                COUNTDOWN_SECONDS, self.countdown_elapsed + dt
            )
            # A teljes ritmusjatek fagyasztva marad: nincs chart-idovonal,
            # note-beuszas, zene, miss vagy hatteranimacio a 3-2-1 alatt.
            self.song_time = -TRAVEL_TIME
            if self.countdown_elapsed >= COUNTDOWN_SECONDS - 1e-9:
                self.phase = "playing"
            else:
                self._play_countdown_sound(self.countdown_number())
            return
        self._update_guitar_duck(dt)
        self._update_scene_animation(dt)
        if self.outcome is not None:
            if (self.outcome == "UNPLUGGED"
                    and not self._pullout_complete):
                return
            self.result_elapsed += dt
            result_time_complete = self.result_elapsed >= RESULT_SECONDS
            if self.outcome == "UNPLUGGED" and result_time_complete:
                self.finished = not self._pullout_sound_busy()
            else:
                self.finished = result_time_complete
            return
        if not self._audio_started:
            self.song_time += dt
            if self.song_time >= 0.0:
                self.song_time = 0.0
                self._start_music()
        else:
            self.song_time = self._playback_time()
        for note in self.notes:
            if note.holding:
                if not self._held_lanes[note.lane]:
                    self._mark_note_missed(note)
                    self._miss(note.lane)
                    if self.outcome is not None:
                        return
                elif self.song_time >= note.at + note.duration:
                    self._complete_note(note)
                continue
            if (not note.judged
                    and self.song_time > note.at + self.rules["late"]):
                self._mark_note_missed(note)
                self._miss()
                if self.outcome is not None:
                    return
        if self.song_time >= self.duration:
            self._finish("SOLO COMPLETE")

    def handle_event(self, event):
        if self.phase == "countdown":
            return
        if hasattr(event, "kind"):
            kind = event.kind
            if kind.endswith("_UP"):
                lane = self._lane_for_input_kind(kind)
                if lane is not None:
                    self._held_lanes[lane] = False
                return
            if "FLIPPER_LEFT" in kind:
                self._held_lanes[0] = True
                self.press(0)
            elif "FLIPPER_RIGHT" in kind:
                self._held_lanes[2] = True
                self.press(2)
            elif "PLUNGER" in kind or kind == "PLAYER_PRESS":
                self.press(1)
            return
        keys = {
            pygame.K_LEFT: 0, pygame.K_a: 0,
            pygame.K_SPACE: 1, pygame.K_DOWN: 1, pygame.K_p: 1,
            pygame.K_RIGHT: 2, pygame.K_d: 2,
        }
        if event.type == pygame.KEYUP:
            lane = keys.get(event.key)
            if lane is not None:
                self._held_lanes[lane] = False
            return
        if event.type != pygame.KEYDOWN or getattr(event, "repeat", False):
            return
        if event.key in keys:
            lane = keys[event.key]
            self._held_lanes[lane] = True
            self.press(lane)
        elif event.key == pygame.K_r:
            self.activate()

    @staticmethod
    def _lane_for_input_kind(kind):
        if "FLIPPER_LEFT" in kind:
            return 0
        if "FLIPPER_RIGHT" in kind:
            return 2
        if "PLUNGER" in kind:
            return 1
        return None

    def set_hardware_input(self, mask):
        try:
            mask = int(mask) & 0x07
        except (TypeError, ValueError):
            return
        rising = mask & ~self._hardware_mask
        self._hardware_mask = mask
        self._held_lanes = [
            bool(mask & 0x01),
            bool(mask & 0x04),
            bool(mask & 0x02),
        ]
        if self.phase == "countdown":
            return
        if rising & 0x01:
            self.press(0)
        if rising & 0x04:
            self.press(1)
        if rising & 0x02:
            self.press(2)

    def result_dict(self):
        return {
            "total_bonus": int(self.score),
            "score": int(self.score),
            "hits": self.hits,
            "misses": self.misses,
            "best_combo": self.best_combo,
            "total_notes": len(self.notes),
            "outcome": self.outcome,
            "chart": self.chart_path.name,
            "audio": self.audio_path.name,
        }

    def prepare_for_replay(self):
        self._stop_music()
        self.reset()

    def _draw_countdown(self, screen):
        screen.blit(self._countdown_shade, (0, 0))
        screen.blit(self._countdown_frame, (0, 0))
        centre = (WIDTH // 2, 220)
        slot_progress = (
            self.countdown_elapsed % COUNTDOWN_SLOT_SECONDS
        ) / COUNTDOWN_SLOT_SECONDS
        pulse = math.sin(slot_progress * math.pi) ** 2
        base_number = self.countdown_numbers[self.countdown_number()]
        scale = .92 + pulse * .08
        target_size = (
            max(1, round(base_number.get_width() * scale)),
            max(1, round(base_number.get_height() * scale)),
        )
        number = (
            base_number
            if target_size == base_number.get_size()
            else self._scale(base_number, target_size)
        )
        screen.blit(number, number.get_rect(center=centre))
        if self._countdown_player_label is not None:
            label_rect = self._countdown_player_label.get_rect(
                center=(
                    WIDTH // 2,
                    COUNTDOWN_PLAYER_Y + COUNTDOWN_PLAYER_Y_OFFSET,
                )
            )
            plate = label_rect.inflate(34, 14)
            pygame.draw.rect(screen, (37, 19, 10), plate, border_radius=9)
            pygame.draw.rect(screen, (187, 52, 28), plate, 3, border_radius=9)
            screen.blit(
                self._countdown_player_label,
                label_rect,
            )

    @staticmethod
    def _x_for_lane(lane, y):
        # A hit line utan is folytatjuk ugyanazt a perspektivikus ivet.
        # Korabban a max(1.0) clamp befagyasztotta a missed note X-et.
        progress = max(0.0, (y - SPAWN_Y) / (HIT_Y - SPAWN_Y))
        spread = 12 + progress * 99
        return 320 + (lane - 1) * spread

    def _set_fret_hand_lane(self, lane):
        poses = {
            0: (30.0, 20.0),
            1: (15.0, 15.0),
            2: (0.0, 0.0),
        }
        if lane not in poses:
            return
        self._fret_hand_lane = lane
        self._fret_hand_angle, self._fret_hand_y_offset = poses[lane]

    @staticmethod
    def _ae_top_left(anchor, position, scale=(100.0, 100.0)):
        return (
            float(position[0]) - float(anchor[0]) * float(scale[0]) / 100.0,
            float(position[1]) - float(anchor[1]) * float(scale[1]) / 100.0,
        )

    @staticmethod
    def _child_transform(parent, child):
        parent_scale = (
            float(parent["scale"][0]) / 100.0,
            float(parent["scale"][1]) / 100.0,
        )
        position = (
            float(parent["position"][0])
            + (float(child["position"][0]) - float(parent["anchor"][0]))
            * parent_scale[0],
            float(parent["position"][1])
            + (float(child["position"][1]) - float(parent["anchor"][1]))
            * parent_scale[1],
        )
        scale = (
            float(child["scale"][0]) * parent_scale[0],
            float(child["scale"][1]) * parent_scale[1],
        )
        return position, scale

    def _blit_anchored(self, target, surface, position, anchor,
                       scale=(100.0, 100.0), angle=0.0):
        scale_x = float(scale[0]) / 100.0
        scale_y = float(scale[1]) / 100.0
        scaled = surface
        if abs(scale_x - 1.0) > .0001 or abs(scale_y - 1.0) > .0001:
            size = (
                max(1, int(round(surface.get_width() * scale_x))),
                max(1, int(round(surface.get_height() * scale_y))),
            )
            scaled = self._scale(surface, size)
        scaled_anchor = pygame.Vector2(
            float(anchor[0]) * scale_x,
            float(anchor[1]) * scale_y,
        )
        if abs(angle) < .0001:
            destination = (
                int(round(float(position[0]) - scaled_anchor.x)),
                int(round(float(position[1]) - scaled_anchor.y)),
            )
            target.blit(scaled, destination)
            return scaled.get_rect(topleft=destination)
        rotated = pygame.transform.rotate(scaled, float(angle))
        center_to_anchor = scaled_anchor - pygame.Vector2(
            scaled.get_width() / 2.0, scaled.get_height() / 2.0)
        rotated_offset = center_to_anchor.rotate(-float(angle))
        center = pygame.Vector2(position) - rotated_offset
        rect = rotated.get_rect(center=(round(center.x), round(center.y)))
        target.blit(rotated, rect)
        return rect

    def _draw_layer(self, screen, surface, spec, position=None, angle=0.0):
        return self._blit_anchored(
            screen,
            surface,
            spec["position"] if position is None else position,
            spec["anchor"],
            spec.get("scale", (100.0, 100.0)),
            angle,
        )

    def _loop_frame(self, art_key, layer_spec, time_value=None):
        sequence = self.art[art_key]
        if time_value is None:
            time_value = self.visual_time
        index = int(time_value * float(layer_spec["fps"])) % len(sequence)
        return sequence[index]

    def _chong_animation_time(self):
        if (self._pullout_music_cut
                and self._pullout_chong_freeze_time is not None):
            return self._pullout_chong_freeze_time
        return self.visual_time

    def _chong_sway_angle(self, time_value=None):
        """Rock the complete Chong precomp between -5 and +5 degrees."""
        if time_value is None:
            time_value = self._chong_animation_time()
        phase = time_value % 2.0
        progress = phase if phase <= 1.0 else 2.0 - phase
        eased = progress * progress * (3.0 - 2.0 * progress)
        return -5.0 + 10.0 * eased

    def _upper_camera_effect(self):
        """Return combo-driven zoom, wiggle and red-light intensity."""
        intensity = max(0.0, min(1.0,
                                  self._camera_combo_visual
                                  / UPPER_CAMERA_COMBO_CAP))
        time_value = self.visual_time
        # Several low-amplitude frequencies keep this organic instead of
        # looking like a single mechanical sine-wave shake.
        wiggle_x = intensity * (
            math.sin(time_value * 17.0) * 2.4
            + math.sin(time_value * 29.0) * 1.1
        )
        wiggle_y = intensity * (
            math.sin(time_value * 19.0 + .7) * 1.7
            + math.sin(time_value * 31.0) * .7
        )
        wiggle_angle = intensity * (
            math.sin(time_value * 15.0) * 1.15
            + math.sin(time_value * 23.0 + 1.2) * .55
        )
        zoom = 1.0 + intensity * .24
        red_alpha = int(round(intensity * 62.0))
        return zoom, (wiggle_x, wiggle_y), wiggle_angle, red_alpha

    def _upper_camera_tint(self):
        """Return a slowly cycling psychedelic tint for the upper camera."""
        intensity = max(0.0, min(1.0,
                                  self._camera_combo_visual
                                  / UPPER_CAMERA_COMBO_CAP))
        # Start at red and make the hue drift only as the combo effect builds.
        # One full cycle takes about 16 seconds at maximum intensity.
        hue = (0.01 + self.visual_time * .06 * intensity) % 1.0
        red, green, blue = colorsys.hsv_to_rgb(hue, .92, .75)
        _, _, _, alpha = self._upper_camera_effect()
        return (round(red * 255), round(green * 255), round(blue * 255), alpha)

    def _psychedelic_combo_target(self):
        """Smoothly introduce the rotating backdrop as combo approaches 30."""
        span = PSYCHEDELIC_FULL_COMBO - PSYCHEDELIC_FADE_START_COMBO
        progress = max(
            0.0,
            min(1.0, (float(self.combo) - PSYCHEDELIC_FADE_START_COMBO) / span),
        )
        return progress * progress * (3.0 - 2.0 * progress)

    def _draw_psychedelic_background(self, screen):
        if self._psychedelic_visual <= .001:
            return
        spec = self.scene_layout["psychedelic_background"]
        quantized_angle = (
            round(self._psychedelic_angle / PSYCHEDELIC_ROTATION_STEP)
            * PSYCHEDELIC_ROTATION_STEP
        ) % 360.0
        if quantized_angle != self._psychedelic_rotated_key:
            self._psychedelic_rotated_key = quantized_angle
            self._psychedelic_rotated_surface = pygame.transform.rotate(
                self.art["psychedelic_background"], -quantized_angle)
        rotated = self._psychedelic_rotated_surface
        rotated.set_alpha(round(255.0 * self._psychedelic_visual))
        center = tuple(spec["position"])
        screen.blit(rotated, rotated.get_rect(center=center))

    def _upper_camera_pivot(self):
        """Find Chong's current head center in GAME_SCENE coordinates."""
        parent = self.scene_layout["layers"]["CHONGGITARREN"]
        comp = self.scene_layout["chong_comp"]
        head_spec = comp["heads"].get(
            self.active_head, comp["heads"][comp["active_head"]])
        position, _ = self._child_transform(parent, head_spec)
        pivot = pygame.Vector2(position)
        parent_position = pygame.Vector2(parent["position"])
        # The Chong comp itself is also rotated by the independent sway.
        pivot = parent_position + (pivot - parent_position).rotate(
            -self._chong_sway_angle())
        return pivot

    def _draw_chong(self, screen):
        parent = self.scene_layout["layers"]["CHONGGITARREN"]
        comp = self.scene_layout["chong_comp"]
        target = self._chong_comp_surface
        target.fill((0, 0, 0, 0))
        animation_time = self._chong_animation_time()

        body_spec = comp["body"]
        body = self._loop_frame("chong_body", body_spec, animation_time)
        self._blit_anchored(
            target,
            body,
            body_spec["position"],
            body_spec["anchor"],
            body_spec["scale"],
        )

        hand_spec = comp["left_hand"]
        guitar_stopped = (
            self._pullout_music_cut
            and self._pullout_chong_freeze_time is not None
        )
        hand_angle = (
            self._pullout_frozen_fret_hand_angle
            if guitar_stopped else self._fret_hand_angle
        )
        hand_y_offset = (
            self._pullout_frozen_fret_hand_y_offset
            if guitar_stopped else self._fret_hand_y_offset
        )
        hand_position = (
            hand_spec["position"][0],
            hand_spec["position"][1] + hand_y_offset,
        )
        self._blit_anchored(
            target,
            self.art["chong_hand"],
            hand_position,
            hand_spec["anchor"],
            hand_spec["scale"],
            hand_angle,
        )

        if guitar_stopped:
            self.active_head = comp["unplugged_head"]
        else:
            head_cycle = tuple(comp.get("head_cycle", comp["heads"]))
            self.active_head = head_cycle[
                int(animation_time // 3.0) % len(head_cycle)]
        head_spec = comp["heads"].get(
            self.active_head, comp["heads"][comp["active_head"]])
        self._blit_anchored(
            target,
            self.art["chong_heads"].get(
                self.active_head,
                self.art["chong_heads"][comp["active_head"]],
            ),
            head_spec["position"],
            head_spec["anchor"],
            head_spec["scale"],
        )
        self._draw_layer(
            screen,
            target,
            parent,
            angle=self._chong_sway_angle(animation_time),
        )

    def _draw_silence_line(self, screen):
        spec = self.scene_layout["layers"]["Pullout"]["silence_line"]
        y = round(spec["y"])
        width = int(spec["width"])
        color = tuple(spec["color"])
        start, end = (0, y), (WIDTH, y)
        pygame.draw.line(screen, (69, 5, 12), start, end, width + 6)
        pygame.draw.line(screen, color, start, end, width)
        pygame.draw.line(screen, (255, 156, 132), start, end, 2)

    def _cheech_frame_and_spec(self):
        layers = self.scene_layout["layers"]
        if self._crawl_active:
            return (
                self.art["crawl"][self._crawl_frame_index],
                layers["Crawl"],
            )
        return self._loop_frame("idle", layers["Idle"]), layers["Idle"]

    def _draw_scene(self, screen):
        layers = self.scene_layout["layers"]
        screen.blit(self.art["base"], (0, 0))
        upper = self._upper_camera_surface
        upper.fill((0, 0, 0, 0))
        self._draw_layer(upper, self.art["bgr_upper"], layers["BGR_Upper"])
        self._draw_psychedelic_background(upper)
        self._draw_chong(upper)
        zoom, wiggle, camera_angle, _ = self._upper_camera_effect()
        pivot = self._upper_camera_pivot()
        camera_position = pivot + pygame.Vector2(wiggle)
        camera_spec = {
            "anchor": (pivot.x, pivot.y),
            "position": (camera_position.x, camera_position.y),
            "scale": (zoom * 100.0, zoom * 100.0),
        }
        self._draw_layer(screen, upper, camera_spec, angle=camera_angle)
        red, green, blue, alpha = self._upper_camera_tint()
        if alpha:
            red_overlay = pygame.Surface((WIDTH, 260), pygame.SRCALPHA)
            red_overlay.fill((red, green, blue, alpha))
            screen.blit(red_overlay, (0, 0))
        self._draw_layer(screen, self.art["bgr_lower"], layers["BGR_UNTER"])
        if self.outcome != "UNPLUGGED":
            self._draw_layer(
                screen,
                self._loop_frame("noise", layers["Ricsaj"]),
                layers["Ricsaj"],
            )
        if self.outcome == "UNPLUGGED":
            self._draw_layer(
                screen,
                self.art["pullout"][self._pullout_frame_index],
                layers["Pullout"],
            )
        else:
            self._draw_layer(screen, self.art["amp"], layers["Amp"])

            crawl = layers["Crawl"]
            start = crawl["start_position"]
            end = crawl["end_position"]
            crawl_position = (
                start[0] + (end[0] - start[0]) * self._crawl_display_progress,
                start[1] + (end[1] - start[1]) * self._crawl_display_progress,
            )
            cheech_frame, cheech_spec = self._cheech_frame_and_spec()
            self._blit_anchored(
                screen,
                cheech_frame,
                crawl_position,
                cheech_spec["anchor"],
                cheech_spec["scale"],
            )
            if self._cheech_blink_closed():
                idle_spec = layers["Idle"]
                self._blit_anchored(
                    screen,
                    self.art["idle_blink"],
                    crawl_position,
                    idle_spec["anchor"],
                    idle_spec["scale"],
                )
        if self.outcome == "UNPLUGGED" and self._pullout_music_cut:
            self._draw_silence_line(screen)
        else:
            self._draw_layer(
                screen,
                self._loop_frame("sound_wave", layers["Hang"]),
                layers["Hang"],
            )
        self._draw_layer(screen, self.art["highway"], layers["NoteHighway"])

    @staticmethod
    def _draw_text(screen, face, label, pos, color=(255, 246, 205), center=False):
        shadow = face.render(label, True, (23, 15, 19))
        text = face.render(label, True, color)
        rect = text.get_rect(center=pos) if center else text.get_rect(topleft=pos)
        screen.blit(shadow, rect.move(2, 2))
        screen.blit(text, rect)

    def _hud_font(self, size):
        size = max(7, int(size))
        if size not in self._hud_font_cache:
            path = HUD_FONT_PATH if HUD_FONT_PATH.is_file() else FONT_PATH
            self._hud_font_cache[size] = pygame.font.Font(str(path), size)
        return self._hud_font_cache[size]

    def _fit_hud_text(self, label, bounds, max_size, min_size=7,
                      color=(255, 246, 205), outline=2):
        """Render a fixed-panel value, shrinking only when it must fit."""
        width, height = int(bounds[2]), int(bounds[3])
        for size in range(int(max_size), int(min_size) - 1, -1):
            surface = self._outlined_text(
                self._hud_font(size), label, color,
                outline=(22, 5, 8), width=outline,
            )
            if surface.get_width() <= width and surface.get_height() <= height:
                return surface
        return self._outlined_text(
            self._hud_font(min_size), label, color,
            outline=(22, 5, 8), width=1,
        )

    @staticmethod
    def _hud_heat_color(level):
        level = max(0.0, min(1.0, float(level)))
        if level <= .5:
            amount = level / .5
            return (
                round(44 + (255 - 44) * amount),
                round(235 + (220 - 235) * amount),
                round(48 + (42 - 48) * amount),
            )
        amount = (level - .5) / .5
        return (
            255,
            round(220 + (48 - 220) * amount),
            round(42 + (28 - 42) * amount),
        )

    @staticmethod
    def _center_hud_text(target, surface, bounds):
        rect = surface.get_rect(center=(
            int(bounds[0]) + int(bounds[2]) // 2,
            int(bounds[1]) + int(bounds[3]) // 2,
        ))
        target.blit(surface, rect)

    def _draw_combo_meter(self, screen):
        spec = self.scene_layout["hud"]["combo"]
        frame = self.art["hud_combo"]
        meter = pygame.Surface(frame.get_size(), pygame.SRCALPHA).convert_alpha()
        meter.blit(frame, (0, 0))
        maximum = max(1.0, float(spec.get("max_value", UPPER_CAMERA_COMBO_CAP)))
        progress = max(0.0, min(1.0, float(self.combo) / maximum))
        heat = self._overdrive_visual
        pulse = self._overdrive_pulse()

        if progress > 0.0:
            tube = pygame.Rect(spec["tube_rect"])
            if heat > .0:
                glow = pygame.Surface(frame.get_size(), pygame.SRCALPHA)
                glow_strength = round((55 + 75 * pulse) * heat)
                for padding, alpha_scale in ((15, .30), (9, .55), (4, 1.0)):
                    glow_rect = tube.inflate(padding, padding)
                    pygame.draw.rect(
                        glow, (255, 224, 92, round(glow_strength * alpha_scale)),
                        glow_rect, width=max(2, padding // 3), border_radius=10,
                    )
                bulb_glow = pygame.Rect(spec["bulb_rect"]).inflate(18, 18)
                pygame.draw.ellipse(
                    glow, (255, 232, 115, round(glow_strength * .8)),
                    bulb_glow, width=7,
                )
                meter.blit(glow, (0, 0))
            fill_height = max(2, round(tube.height * progress))
            fill_top = tube.bottom - fill_height
            for y in range(fill_top, tube.bottom):
                level = (tube.bottom - y) / float(tube.height)
                color = self._hud_heat_color(level)
                if heat > .0:
                    hot = self._mix_color(
                        (255, 218, 72), (255, 255, 224), .48 + .52 * pulse)
                    color = self._mix_color(color, hot, heat)
                pygame.draw.line(
                    meter, color,
                    (tube.left, y), (tube.right - 1, y),
                )
            if heat > .0:
                # Small procedural flame tongues make the full meter feel
                # overheated without adding another animated asset sequence.
                for index in range(5):
                    phase = self.visual_time * (8.0 + index * .37) + index * 1.7
                    base_x = tube.left + 2 + index * (tube.width - 4) / 4.0
                    height = (7.0 + 7.0 * (.5 + .5 * math.sin(phase))) * heat
                    tip_x = base_x + math.sin(phase * .73) * 3.0
                    flame_color = self._mix_color(
                        (255, 190, 32), (255, 255, 224),
                        .35 + .65 * pulse,
                    )
                    pygame.draw.polygon(meter, flame_color, (
                        (round(base_x - 3), fill_top + 3),
                        (round(base_x + 3), fill_top + 3),
                        (round(tip_x), round(fill_top - height)),
                    ))
            bulb_color = self._hud_heat_color(progress * .25)
            if heat > .0:
                hot = self._mix_color(
                    (255, 214, 62), (255, 255, 230), .42 + .58 * pulse)
                bulb_color = self._mix_color(bulb_color, hot, heat)
            pygame.draw.ellipse(
                meter,
                bulb_color,
                pygame.Rect(spec["bulb_rect"]),
            )
            bulb = pygame.Rect(spec["bulb_rect"])
            pygame.draw.ellipse(
                meter, (235, 255, 213, 190),
                pygame.Rect(bulb.x + 9, bulb.y + 7, 9, 14),
            )

        value_bounds = spec["value_rect"]
        value = self._fit_hud_text(
            str(self.combo), value_bounds, 25, min_size=12, outline=2,
        )
        self._center_hud_text(meter, value, value_bounds)
        meter_position = tuple(spec["position"])
        screen.blit(meter, meter_position)
        multiplier = self._combo_multiplier()
        if multiplier > 1:
            # Two smooth beats each second, independent of tube heat speed.
            badge_pulse = .5 - .5 * math.cos(4.0 * math.pi * self.visual_time)
            label_color = self._mix_color(
                (255, 207, 55), (255, 255, 224), .45 + .55 * badge_pulse)
            badge = self._outlined_text(
                self._hud_font(25), f"{multiplier}X", label_color,
                outline=(72, 18, 3), width=3,
            )
            badge_scale = .90 + .25 * badge_pulse
            badge = self._scale(badge, (
                max(1, round(badge.get_width() * badge_scale)),
                max(1, round(badge.get_height() * badge_scale)),
            ))
            badge_rect = badge.get_rect(center=(
                meter_position[0] + frame.get_width() // 2,
                max(15, meter_position[1] - 13),
            ))
            if meter_position[1] < badge.get_height() + 8:
                badge_rect.midleft = (
                    meter_position[0] + frame.get_width() - 4,
                    meter_position[1] + 20,
                )
            screen.blit(badge, badge_rect)

    def _draw_score_meter(self, screen):
        spec = self.scene_layout["hud"]["score"]
        plaque = self.art["hud_score"]
        panel = pygame.Surface(plaque.get_size(), pygame.SRCALPHA).convert_alpha()
        panel.blit(plaque, (0, 0))
        bounds = spec["value_rect"]
        value = self._fit_hud_text(
            str(max(0, int(self.score))), bounds, 29, min_size=12, outline=2,
        )
        self._center_hud_text(panel, value, bounds)
        screen.blit(panel, tuple(spec["position"]))

    def _draw_miss_meter(self, screen):
        spec = self.scene_layout["hud"]["miss"]
        frame = self.art["hud_miss"]
        panel = pygame.Surface(frame.get_size(), pygame.SRCALPHA).convert_alpha()
        panel.blit(frame, (0, 0))
        track = pygame.Rect(spec["track_rect"])
        limit = max(1, int(self.rules["misses"]))
        progress = max(0.0, min(1.0, float(self.misses) / limit))
        if progress > 0.0:
            fill = track.copy()
            fill.width = max(1, round(track.width * progress))
            pygame.draw.rect(panel, (237, 25, 34), fill, border_radius=3)
            pygame.draw.line(
                panel, (255, 151, 126),
                (fill.left + 2, fill.top + 1),
                (max(fill.left + 2, fill.right - 2), fill.top + 1),
            )
        for index in range(1, limit):
            x = round(track.left + track.width * index / limit)
            pygame.draw.line(
                panel, (91, 47, 29),
                (x, track.top), (x, track.bottom - 1),
            )
        bounds = spec["value_rect"]
        value = self._fit_hud_text(
            f"MISS {self.misses}/{limit}", bounds, 12,
            min_size=8, outline=1,
        )
        self._center_hud_text(panel, value, bounds)
        screen.blit(panel, tuple(spec["position"]))

    def _draw_gameplay_hud(self, screen):
        self._draw_combo_meter(screen)
        self._draw_score_meter(screen)
        self._draw_miss_meter(screen)

    def _draw_pullout_sparks(self, screen):
        for particle in self._pullout_particles:
            remaining = 1.0 - particle["age"] / particle["life"]
            if remaining <= 0.0:
                continue
            x, y = particle["x"], particle["y"]
            tail_scale = .016 + .012 * remaining
            tail = (
                round(x - particle["vx"] * tail_scale),
                round(y - particle["vy"] * tail_scale),
            )
            head = (round(x), round(y))
            glow = (
                255,
                max(80, round(205 * remaining)),
                max(20, round(75 * remaining)),
            )
            pygame.draw.line(
                screen, glow, tail, head, max(1, particle["size"])
            )
            pygame.draw.circle(
                screen,
                (255, 250, 205),
                head,
                max(1, particle["size"] - 1),
            )

    def _pullout_flash_active(self):
        return (
            self.outcome == "UNPLUGGED"
            and PULLOUT_MUSIC_CUT_FRAME
            <= self._pullout_frame_index
            < PULLOUT_MUSIC_CUT_FRAME + PULLOUT_FLASH_FRAMES
        )

    @staticmethod
    def _mix_color(first, second, amount):
        return tuple(round(a + (b - a) * amount)
                     for a, b in zip(first, second))

    def _overdrive_pulse(self):
        speed = 7.0 + self._combo_multiplier() * 1.2
        return .5 + .5 * math.sin(self.visual_time * speed)

    def _heated_note_palette(self, lane):
        lane_color = LANE_COLORS[lane]
        heat = max(0.0, min(1.0, self._overdrive_visual))
        pulse = self._overdrive_pulse()
        hot = self._mix_color(
            (255, 205, 48), (255, 255, 224), .40 + .60 * pulse)
        core = self._mix_color(lane_color, hot, heat)
        light = self._mix_color(core, (255, 255, 240), .58)
        deep = self._mix_color(core, (22, 10, 28), .26)
        return core, lane_color, light, deep

    def _draw_note_glow(self, screen, x, y, half_width, half_height, alpha=255):
        heat = max(0.0, min(1.0, self._overdrive_visual))
        if heat <= .01:
            return
        pulse = self._overdrive_pulse()
        padding = 8 + round(4 * pulse)
        glow = pygame.Surface(
            ((half_width + padding) * 2, (half_height + padding) * 2),
            pygame.SRCALPHA,
        )
        glow_alpha = round(alpha * heat * (54 + 46 * pulse) / 255.0)
        pygame.draw.ellipse(
            glow, (255, 226, 74, glow_alpha), glow.get_rect())
        screen.blit(glow, glow.get_rect(center=(round(x), round(y))))

    def _heated_hit_feedback(self, lane, frame_index):
        pulse_step = round(self._overdrive_pulse() * 3)
        key = (frame_index, pulse_step)
        cached = self._heated_feedback_cache[lane]
        if cached is not None and cached[0] == key:
            return cached[1]
        source = self.art["hit_feedback"][lane][frame_index]
        hot = source.copy()
        hot.fill((0, 0, 0, 255), special_flags=pygame.BLEND_RGBA_MULT)
        color = self._mix_color(
            (255, 197, 42), (255, 255, 220), pulse_step / 3.0)
        hot.fill((*color, 0), special_flags=pygame.BLEND_RGB_ADD)
        self._heated_feedback_cache[lane] = (key, hot)
        return hot

    def _draw_sustain_body(self, screen, lane, head, tail, head_half_width):
        """Draw a tapered neon ribbon joining a sustain gem to its tail."""
        head_x, head_y = head
        tail_x, tail_y = tail
        tail_progress = max(
            0.0, min(1.0, (tail_y - SPAWN_Y) / (HIT_Y - SPAWN_Y)))
        body_head_half = max(9, int(head_half_width * .82))
        body_tail_half = max(6, int(6 + tail_progress * 6))

        def ribbon(extra=0):
            return (
                (int(tail_x - body_tail_half - extra), int(tail_y)),
                (int(tail_x + body_tail_half + extra), int(tail_y)),
                (int(head_x + body_head_half + extra), int(head_y)),
                (int(head_x - body_head_half - extra), int(head_y)),
            )

        color, lane_color, light, deep = self._heated_note_palette(lane)
        pygame.draw.polygon(screen, (12, 8, 18), ribbon(4))
        pygame.draw.polygon(screen, deep, ribbon(1))
        pygame.draw.polygon(screen, color, ribbon())
        pygame.draw.aaline(
            screen, lane_color if self._overdrive_visual > .01 else light,
            (int(tail_x - body_tail_half + 1), int(tail_y)),
            (int(head_x - body_head_half + 1), int(head_y)),
        )
        pygame.draw.aaline(
            screen, lane_color if self._overdrive_visual > .01 else light,
            (int(tail_x + body_tail_half - 1), int(tail_y)),
            (int(head_x + body_head_half - 1), int(head_y)),
        )
        tail_cap = pygame.Rect(
            int(tail_x - body_tail_half), int(tail_y - body_tail_half * .42),
            body_tail_half * 2, max(4, int(body_tail_half * .84)),
        )
        pygame.draw.ellipse(screen, color, tail_cap)
        pygame.draw.ellipse(
            screen,
            lane_color if self._overdrive_visual > .01 else light,
            tail_cap, 1 if self._overdrive_visual > .01 else 2,
        )

    def draw(self, screen):
        now = self.song_time
        self._draw_scene(screen)

        # The pull-out sequence already contains Cheech and the amplifier.
        # Keep its two-second cinematic clean, then reveal the result overlay.
        if self.outcome == "UNPLUGGED":
            self._draw_pullout_sparks(screen)
            if self._pullout_flash_active():
                screen.fill((255, 255, 255))
            if not self._pullout_complete:
                return

        for note in self.notes:
            missed_visual = self._miss_note_visual(note) if note.judged else None
            if note.judged and missed_visual is None:
                continue
            if missed_visual is not None:
                progress, note_alpha = missed_visual
            else:
                progress = 1 - (note.at - now) / TRAVEL_TIME
                note_alpha = 255
            if progress < 0:
                continue
            visual_progress = max(0.0, min(1.0, progress))
            raw_y = SPAWN_Y + progress * (HIT_Y - SPAWN_Y)
            y = (
                min(raw_y, HIT_Y)
                if note.duration > 0.0 and missed_visual is None
                else raw_y
            )
            x = int(self._x_for_lane(note.lane, y))
            half_width = int(8 + 10 * visual_progress)
            half_height = int(4 + 5 * visual_progress)
            if note.duration > 0 and missed_visual is None:
                tail_start = max(
                    SPAWN_Y,
                    min(HIT_Y, raw_y - note.duration / TRAVEL_TIME
                        * (HIT_Y - SPAWN_Y)),
                )
                tail_x = int(self._x_for_lane(note.lane, tail_start))
                self._draw_sustain_body(
                    screen, note.lane,
                    (x, int(y)), (tail_x, int(tail_start)), half_width,
                )
            if note_alpha < 255:
                self._draw_note_glow(
                    screen, x, y, half_width, half_height, note_alpha)
                sprite = pygame.Surface(
                    ((half_width + 4) * 2, (half_height + 4) * 2),
                    pygame.SRCALPHA,
                )
                shadow = pygame.Rect(
                    1, 5, (half_width + 3) * 2, (half_height + 3) * 2
                )
                note_rect = pygame.Rect(
                    4, 4, half_width * 2, half_height * 2
                )
                pygame.draw.ellipse(
                    sprite, (13, 10, 20, note_alpha), shadow
                )
                pygame.draw.ellipse(
                    sprite,
                    (*self._heated_note_palette(note.lane)[0], note_alpha),
                    note_rect,
                )
                rim = self._heated_note_palette(note.lane)[1]
                pygame.draw.ellipse(
                    sprite,
                    (*(rim if self._overdrive_visual > .01
                       else (255, 249, 209)), note_alpha),
                    note_rect, 1 if self._overdrive_visual > .01 else 2,
                )
                screen.blit(sprite, sprite.get_rect(center=(x, round(y))))
                continue
            self._draw_note_glow(screen, x, y, half_width, half_height)
            shadow = pygame.Rect(
                x - half_width - 3,
                int(y) - half_height + 1,
                (half_width + 3) * 2,
                (half_height + 3) * 2,
            )
            note_rect = pygame.Rect(
                x - half_width,
                int(y) - half_height,
                half_width * 2,
                half_height * 2,
            )
            pygame.draw.ellipse(screen, (13, 10, 20), shadow)
            note_color, lane_rim, _, _ = self._heated_note_palette(note.lane)
            pygame.draw.ellipse(screen, note_color, note_rect)
            pygame.draw.ellipse(
                screen,
                lane_rim if self._overdrive_visual > .01 else (255, 249, 209),
                note_rect, 1 if self._overdrive_visual > .01 else 2,
            )

        hit_fps = float(self.scene_layout["hit_feedback"]["fps"])
        highway_spec = self.scene_layout["layers"]["NoteHighway"]
        for lane, elapsed in enumerate(self._hit_animation_elapsed):
            if elapsed < 0.0:
                continue
            sequence = self.art["hit_feedback"][lane]
            frame_index = min(len(sequence) - 1, int(elapsed * hit_fps))
            frame = sequence[frame_index]
            if self._overdrive_visual > .01:
                frame = self._heated_hit_feedback(lane, frame_index)
            self._draw_layer(screen, frame, highway_spec)

        self._draw_gameplay_hud(screen)
        if (self.last_judgement == "MISS!"
                and now < self.judgement_until):
            self._draw_text(screen, self.font_judgement,
                            self.last_judgement, (320, 310),
                            color=self.judgement_color, center=True)
        if self.phase == "countdown":
            self._draw_countdown(screen)
        if self.outcome:
            screen.blit(self.result_overlay, (0, 0))
            self._draw_text(screen, self.font_result,
                            self.outcome, (320, 211), center=True)
            detail = f"{self.score:,} PONT   {self.hits} HIT   {self.misses} MISS"
            self._draw_text(screen, self.font_hud,
                            detail, (320, 260), center=True)
            self._draw_text(screen, self.font_hud,
                            "R = RESTART", (320, 292), center=True)
