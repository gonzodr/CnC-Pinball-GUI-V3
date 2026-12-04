"""Standalone, three-lane guitar chart editor for Puff 'n' Riff (Harleycaster).

Notes performed with A/S/D are corrected to a beat grid immediately.  Both the
performed and corrected times are saved, so a chart can be re-quantized later.
Audio, charts, stems and covers live in ``src/assets/GuitarHero/Songs``.

The heavy audio analysis (onsets, tempo map, pitch contour) lives in
``guitar_chart_analysis.py``; the widget kit in ``guitar_chart_ui.py``.
"""

from __future__ import annotations

import argparse
from array import array
import bisect
import copy
import glob
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
import threading
import time
import wave

import pygame

from gl_present import open_display
import guitar_chart_analysis as analysis
from guitar_chart_analysis import BeatGrid
from guitar_chart_ui import (
    ACCENT, ACCENT2, BAD, BG, BORDER, DIM, GOOD, MUTED, PANEL, PANEL_HI,
    PANEL_LO, TEXT, WARN, WHITE, Button, ListDialog, OptionDialog,
    ProgressDialog, Row, TextDialog, Ui, make_sound, mix,
)


WIDTH, HEIGHT, FPS = 640, 480, 60
SONGS_DIR = Path(__file__).resolve().parent / "assets" / "GuitarHero" / "Songs"
STEM_CACHE_DIR = SONGS_DIR.parent / ".stem_cache"
DEMUCS_MODEL = "htdemucs_6s"
AUDIO_EXTENSIONS = {".ogg", ".mp3", ".wav", ".flac"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
COMPANION_MARKERS = (".guitar", ".no_guitar")
GRID_OPTIONS = ((1, "1/4"), (2, "1/8"), (3, "1/8T"),
                (4, "1/16"), (6, "1/16T"), (8, "1/32"))
LANE_KEYS = {pygame.K_a: 0, pygame.K_s: 1, pygame.K_d: 2,
             pygame.K_1: 0, pygame.K_2: 1, pygame.K_3: 2}
LANE_NAMES = ("BAL", "SHOOT", "JOBB")
# Same colours as harleycaster_solo.LANE_COLORS, so the editor looks like the
# highway the player will see.
LANE_COLORS = ((82, 224, 76), (255, 86, 69), (189, 86, 250))
AUTO_SAMPLE_RATE = 11_025
GUITAR_SPECTRUM_START_HZ = 80
GUITAR_SPECTRUM_STOP_HZ = 3200
GUITAR_BANDS_HZ = ((80, 300), (300, 900), (900, 3200))
COVER_SIZE = 400
SPEED_OPTIONS = (1.0, 0.75, 0.5)
QUANTIZE_STRENGTHS = (1.0, 0.75, 0.5, 0.25)
AUTOSAVE_SECONDS = 90.0
GAME_DIFFICULTY_LABELS = {
    -3: "ALMOST ENDLESS", -2: "VERY EASY", -1: "EASY", 0: "NORMAL",
    1: "HARD", 2: "HARDER", 3: "VERY HARD",
}


def clamp(value, low, high):
    return max(low, min(high, value))


def format_time(milliseconds):
    milliseconds = max(0, int(round(milliseconds)))
    minutes, remainder = divmod(milliseconds, 60_000)
    seconds, millis = divmod(remainder, 1000)
    return f"{minutes:02d}:{seconds:02d}.{millis:03d}"


def _subprocess_kwargs():
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def quantize_time_ms(raw_time_ms, bpm, beat_offset_ms, subdivision, strength=1.0):
    """Pull an absolute time towards the nearest musical grid line."""
    bpm = clamp(float(bpm), 20.0, 400.0)
    subdivision = max(1, int(subdivision))
    strength = clamp(float(strength), 0.0, 1.0)
    step_ms = 60_000.0 / bpm / subdivision
    index = round((float(raw_time_ms) - beat_offset_ms) / step_ms)
    snapped = beat_offset_ms + index * step_ms
    result = float(raw_time_ms) + (snapped - float(raw_time_ms)) * strength
    return max(0, int(round(result)))


# ---------------------------------------------------------------------------
# Legacy NumPy-free analysis (fallback when NumPy is not installed)
# ---------------------------------------------------------------------------

def detect_note_candidates(samples, sample_rate=AUTO_SAMPLE_RATE,
                           min_gap_ms=90):
    """Return ``(time_ms, lane)`` candidates from mono signed-16 PCM.

    This is deliberately lightweight: short-time energy finds attacks, while
    zero-crossing density splits them into three repeatable pseudo-frequency
    lanes.  It needs no NumPy/librosa installation on the cabinet.
    """
    if not samples or sample_rate <= 0:
        return []
    frame_size = max(64, round(sample_rate * 0.023))
    energies, crossings = [], []
    for start in range(0, len(samples) - frame_size + 1, frame_size):
        frame = samples[start:start + frame_size]
        energies.append(sum(abs(value) for value in frame) / frame_size)
        crossings.append(sum(
            1 for left, right in zip(frame, frame[1:])
            if (left < 0 <= right) or (left >= 0 > right)
        ))
    if len(energies) < 4 or max(energies, default=0) < 32:
        return []

    novelty = []
    for index, energy in enumerate(energies):
        history = energies[max(0, index - 8):index]
        baseline = statistics.median(history) if history else energy
        novelty.append(max(0.0, energy - baseline))
    positive = [value for value in novelty if value > 0]
    if not positive:
        return []
    median = statistics.median(positive)
    deviations = [abs(value - median) for value in positive]
    # A median/MAD kuszob a halkabb zeneken is mukodik; a tul magas
    # szorzo a ritka, eros attackokat eppen sajat maguk miatt nyelne el.
    threshold = max(64.0, median + 0.75 * statistics.median(deviations))
    gap_frames = max(1, round(min_gap_ms / 1000.0 * sample_rate / frame_size))

    peaks = []
    for index in range(1, len(novelty) - 1):
        if (novelty[index] < threshold
                or novelty[index] < novelty[index - 1]
                or novelty[index] < novelty[index + 1]):
            continue
        if peaks and index - peaks[-1] < gap_frames:
            if novelty[index] > novelty[peaks[-1]]:
                peaks[-1] = index
            continue
        peaks.append(index)
    if not peaks:
        return []

    peak_crossings = sorted(crossings[index] for index in peaks)
    low_cut = peak_crossings[len(peak_crossings) // 3]
    high_cut = peak_crossings[(len(peak_crossings) * 2) // 3]
    result = []
    fallback_pattern = (0, 1, 2, 1)
    for peak_number, index in enumerate(peaks):
        crossing_count = crossings[index]
        if low_cut == high_cut:
            lane = fallback_pattern[peak_number % len(fallback_pattern)]
        else:
            lane = 0 if crossing_count <= low_cut else (
                2 if crossing_count >= high_cut else 1)
        time_ms = round(index * frame_size * 1000.0 / sample_rate)
        result.append((time_ms, lane))
    return result


def decode_audio_mono_pcm(audio_path, sample_rate=AUTO_SAMPLE_RATE):
    """Decode any ffmpeg-supported song to a small mono analysis stream."""
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise RuntimeError("Az automata note-keresőhöz ffmpeg szükséges")
    command = [
        ffmpeg, "-v", "error", "-i", str(audio_path), "-vn",
        "-ac", "1", "-ar", str(sample_rate), "-f", "s16le", "pipe:1",
    ]
    completed = subprocess.run(
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        check=False, **_subprocess_kwargs())
    if completed.returncode != 0:
        message = completed.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(message or "Az audio elemzése sikertelen")
    samples = array("h")
    samples.frombytes(completed.stdout[:len(completed.stdout) // 2 * 2])
    if sys.byteorder != "little":
        samples.byteswap()
    return samples


def _parse_ppm_rgb(payload):
    """Parse the fixed P6 stream emitted by ffmpeg's ppm encoder."""
    first, second, third, pixels = payload.split(b"\n", 3)
    if first != b"P6" or third.strip() != b"255":
        raise RuntimeError("Ismeretlen spektrum-kép formátum")
    width, height = (int(value) for value in second.split())
    expected = width * height * 3
    if len(pixels) < expected:
        raise RuntimeError("Hiányos spektrum-kép")
    return width, height, pixels[:expected]


def build_guitar_heatmap(audio_path, duration_ms, width=None, height=192):
    """Render and reduce an audio spectrogram to three guitar-band lanes."""
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise RuntimeError("A gitár-hőtérképhez ffmpeg szükséges")
    if width is None:
        width = int(clamp(round(duration_ms / 35.0), 1024, 8192))
    spectrum_filter = (
        f"showspectrumpic=s={width}x{height}:legend=0:color=intensity:"
        f"scale=log:fscale=log:start={GUITAR_SPECTRUM_START_HZ}:"
        f"stop={GUITAR_SPECTRUM_STOP_HZ}:win_func=hann"
    )
    command = [
        ffmpeg, "-v", "error", "-i", str(audio_path), "-lavfi",
        spectrum_filter, "-frames:v", "1", "-f", "image2pipe",
        "-vcodec", "ppm", "pipe:1",
    ]
    completed = subprocess.run(
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        check=False, **_subprocess_kwargs())
    if completed.returncode != 0:
        message = completed.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(message or "A gitár-spektrum előállítása sikertelen")
    width, height, pixels = _parse_ppm_rgb(completed.stdout)

    log_range = math.log(
        GUITAR_SPECTRUM_STOP_HZ / GUITAR_SPECTRUM_START_HZ)

    def frequency_y(frequency):
        ratio = math.log(frequency / GUITAR_SPECTRUM_START_HZ) / log_range
        return int(clamp(round((1.0 - ratio) * (height - 1)), 0, height - 1))

    band_rows = []
    for low_hz, high_hz in GUITAR_BANDS_HZ:
        top, bottom = frequency_y(high_hz), frequency_y(low_hz)
        band_rows.append(range(min(top, bottom), max(top, bottom) + 1))

    raw_columns = []
    for x in range(width):
        values = []
        for rows in band_rows:
            total = 0
            for y in rows:
                offset = (y * width + x) * 3
                total += max(pixels[offset:offset + 3])
            values.append(total / max(1, len(rows)))
        raw_columns.append(tuple(values))

    # Lane-enkenti robusztus normalizalas: a halkan kevert gitar is latszik,
    # de egyetlen hangos dobutes nem egeti feherre az egesz timeline-t.
    scales = []
    for lane in range(3):
        ordered = sorted(column[lane] for column in raw_columns)
        percentile = ordered[min(len(ordered) - 1, round(len(ordered) * 0.95))]
        scales.append(max(1.0, percentile))
    return [tuple(clamp(column[lane] / scales[lane], 0.0, 1.0)
                  for lane in range(3)) for column in raw_columns]


def build_activity_envelope(samples, column_count):
    """Return absolute guitar-stem loudness per heatmap column, normalized."""
    if not samples or column_count <= 0:
        return []
    samples_per_column = len(samples) / column_count
    raw = []
    for column in range(column_count):
        start = round(column * samples_per_column)
        end = max(start + 1, round((column + 1) * samples_per_column))
        frame = samples[start:min(end, len(samples))]
        raw.append(math.sqrt(sum(value * value for value in frame)
                             / max(1, len(frame))))
    ordered = sorted(raw)
    noise = ordered[min(len(ordered) - 1, round(len(ordered) * 0.10))]
    reference = ordered[min(len(ordered) - 1, round(len(ordered) * 0.95))]
    scale = max(1.0, reference - noise)
    normalized = [clamp((value - noise) / scale, 0.0, 1.0) for value in raw]
    # Harom oszlopos simitas: a blokkhatartol nem keletkezik hamis attack.
    return [sum(normalized[max(0, i - 1):min(len(normalized), i + 2)])
            / len(normalized[max(0, i - 1):min(len(normalized), i + 2)])
            for i in range(len(normalized))]


def candidates_from_guitar_heatmap(heatmap, duration_ms, min_gap_ms=90,
                                   activity=None):
    """Find guitar-rhythm attacks from positive spectral flux."""
    if len(heatmap) < 4 or duration_ms <= 0:
        return []
    flux = []
    for index, column in enumerate(heatmap):
        history = heatmap[max(0, index - 5):index]
        baseline = (
            tuple(statistics.median(row[lane] for row in history)
                  for lane in range(3))
            if history else column
        )
        flux.append(tuple(max(0.0, column[lane] - baseline[lane])
                          for lane in range(3)))

    lane_thresholds = []
    for lane in range(3):
        positive = [row[lane] for row in flux if row[lane] > 0]
        if not positive:
            lane_thresholds.append(1.0)
            continue
        median = statistics.median(positive)
        deviation = statistics.median(abs(value - median) for value in positive)
        lane_thresholds.append(max(0.035, median + 1.5 * deviation))

    spectral_scores = [
        max(row[lane] / lane_thresholds[lane] for lane in range(3))
        for row in flux
    ]
    if activity is None or len(activity) != len(heatmap):
        activity = [1.0] * len(heatmap)
    activity_flux = []
    for index, value in enumerate(activity):
        history = activity[max(0, index - 6):index]
        baseline = statistics.median(history) if history else value
        activity_flux.append(max(0.0, value - baseline))
    positive_activity_flux = [value for value in activity_flux if value > 0]
    activity_threshold = (
        max(0.025, statistics.median(positive_activity_flux) * 1.5)
        if positive_activity_flux else 1.0
    )
    scores = []
    for index, spectral_score in enumerate(spectral_scores):
        # A relative spektrumcsucs csak akkor ervenyes, ha a guitar stem
        # abszolut hangereje sem halk. Ez szuri ki a szunetben felerositett
        # dob/cin athallast.
        if activity[index] < 0.13:
            scores.append(0.0)
            continue
        onset_boost = activity_flux[index] / activity_threshold
        scores.append(spectral_score * (0.45 + activity[index])
                      + onset_boost * 0.70)
    gap_columns = max(1, round(min_gap_ms / duration_ms * len(heatmap)))
    peaks = []
    for index in range(1, len(scores) - 1):
        if scores[index] < 1.0 or scores[index] < scores[index - 1] \
                or scores[index] < scores[index + 1]:
            continue
        if peaks and index - peaks[-1] < gap_columns:
            if scores[index] > scores[peaks[-1]]:
                peaks[-1] = index
            continue
        peaks.append(index)

    candidates = []
    previous_lane = None
    for index in peaks:
        strengths = [flux[index][lane] / lane_thresholds[lane]
                     for lane in range(3)]
        lane = max(range(3), key=strengths.__getitem__)
        # Az azonos savban egymas utan jovo attackoknal a masodik legerosebb
        # savra valtunk, hogy a chart jatszhato ritmust adjon, ne egy oszlopot.
        if lane == previous_lane:
            lane = sorted(range(3), key=strengths.__getitem__, reverse=True)[1]
        previous_lane = lane
        candidates.append((round(index / (len(heatmap) - 1) * duration_ms), lane))
    return candidates


# ---------------------------------------------------------------------------
# Song files, durations, stems
# ---------------------------------------------------------------------------

def is_song_file(path):
    """True for a chartable master; false for stems, hidden and cache files."""
    path = Path(path)
    if path.suffix.lower() not in AUDIO_EXTENSIONS:
        return False
    stem = path.stem.casefold()
    if any(stem.endswith(marker) for marker in COMPANION_MARKERS):
        return False
    return not any(part.startswith(".") for part in path.parts[-3:])


def list_song_files(songs_dir=None):
    songs_dir = Path(songs_dir or SONGS_DIR)
    if not songs_dir.is_dir():
        return []
    files = []
    for path in songs_dir.rglob("*"):
        try:
            relative_parts = path.relative_to(songs_dir).parts
        except ValueError:
            relative_parts = path.parts
        if any(part.startswith(".") for part in relative_parts):
            continue
        if path.is_file() and is_song_file(path):
            files.append(path)
    return sorted(files, key=lambda path: str(path).casefold())


def wav_duration_ms(path):
    try:
        with wave.open(str(path), "rb") as source:
            rate = source.getframerate()
            return source.getnframes() * 1000.0 / rate if rate else 0.0
    except (OSError, EOFError, wave.Error, ZeroDivisionError):
        return 0.0


def probe_duration_ms(path):
    """Cheap duration probe: ``wave`` header, then ffprobe; 0 if unknown."""
    path = Path(path)
    if not path.is_file():
        return 0.0
    if path.suffix.lower() == ".wav":
        duration = wav_duration_ms(path)
        if duration > 0:
            return duration
    ffprobe = shutil.which("ffprobe")
    if ffprobe is None:
        return 0.0
    try:
        completed = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False,
            timeout=15, **_subprocess_kwargs())
        return max(0.0, float(completed.stdout.decode().strip()) * 1000.0)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0.0


def stem_cache_key(audio_path):
    """Folder name unique per song *path*, not just per file name."""
    audio_path = Path(audio_path).resolve()
    try:
        identity = audio_path.relative_to(SONGS_DIR.resolve()).as_posix()
    except ValueError:
        identity = str(audio_path)
    digest = hashlib.sha1(identity.casefold().encode("utf-8")).hexdigest()[:8]
    safe = re.sub(r"[^\w\-. ]+", "_", audio_path.stem).strip() or "song"
    return f"{safe}-{digest}"


def stem_cache_dir(audio_path):
    return STEM_CACHE_DIR / DEMUCS_MODEL / stem_cache_key(audio_path)


def legacy_stem_cache_dir(audio_path):
    return STEM_CACHE_DIR / DEMUCS_MODEL / Path(audio_path).stem


def cached_guitar_stem_path(audio_path):
    return stem_cache_dir(audio_path) / "guitar.wav"


def cached_no_guitar_stem_path(audio_path):
    return stem_cache_dir(audio_path) / "no_guitar.wav"


def companion_stem_paths(audio_path):
    audio_path = Path(audio_path).resolve()
    return (
        audio_path.with_name(f"{audio_path.stem}.guitar.wav"),
        audio_path.with_name(f"{audio_path.stem}.no_guitar.wav"),
    )


def _is_fresh(candidate, audio_path, slack_seconds=2.0):
    try:
        return (candidate.is_file() and candidate.stat().st_mtime + slack_seconds
                >= Path(audio_path).stat().st_mtime)
    except OSError:
        return False


def _durations_match(first, second, tolerance_ms=150.0):
    """Unknown durations (empty/odd files) never block a match."""
    first_ms, second_ms = probe_duration_ms(first), probe_duration_ms(second)
    if first_ms <= 0 or second_ms <= 0:
        return True
    return abs(first_ms - second_ms) <= tolerance_ms


def stem_is_current(candidate, audio_path):
    """A stem is valid if it is newer than the master and equally long."""
    candidate = Path(candidate)
    return _is_fresh(candidate, audio_path) and _durations_match(candidate,
                                                                 audio_path)


class StemCancelled(RuntimeError):
    pass


def _site_packages_has(prefix, package):
    """Cheap check (no subprocess) whether an environment contains a package."""
    prefix = Path(prefix)
    candidates = [prefix / "Lib" / "site-packages" / package]
    candidates += [Path(path) for path in glob.glob(
        str(prefix / "lib" / "python3*" / "site-packages" / package))]
    return any(candidate.is_dir() for candidate in candidates)


def _environment_prefix(python):
    python = Path(python)
    return python.parent.parent if python.parent.name in ("Scripts", "bin") \
        else python.parent


def find_demucs_command():
    """Locate Demucs wherever it was installed.

    Order: this interpreter (GUI venv), the editor's AI environment
    (``.basic_pitch_env``, filled by tools/setup_basic_pitch.py), the base
    Python the venv was made from, Scripts folders, then PATH.
    """
    try:
        if importlib.util.find_spec("demucs") is not None:
            return [sys.executable, "-m", "demucs"]
    except (ImportError, ValueError):
        pass
    ai_python = find_basic_pitch_python()
    if ai_python is not None and Path(ai_python) != Path(sys.executable) \
            and _site_packages_has(_environment_prefix(ai_python), "demucs"):
        return [str(ai_python), "-m", "demucs"]
    base_prefix = Path(sys.base_prefix)
    if base_prefix != Path(sys.prefix) and _site_packages_has(base_prefix, "demucs"):
        base_python = getattr(sys, "_base_executable", None)
        for candidate in (base_python, base_prefix / "python.exe",
                          base_prefix / "bin" / "python3"):
            if candidate and Path(candidate).is_file():
                return [str(candidate), "-m", "demucs"]
    interpreter_dir = Path(sys.executable).resolve().parent
    folders = [interpreter_dir, interpreter_dir / "Scripts", interpreter_dir / "bin",
               base_prefix / "Scripts", base_prefix / "bin"]
    appdata = os.environ.get("APPDATA")
    if appdata:  # pip install --user on Windows
        folders += [Path(path) for path in glob.glob(
            str(Path(appdata) / "Python" / "Python3*" / "Scripts"))]
    for folder in folders:
        for name in ("demucs.exe", "demucs"):
            candidate = folder / name
            if candidate.is_file():
                return [str(candidate)]
    found = shutil.which("demucs")
    return [found] if found else None


DEMUCS_SETUP_HINT = ("Nincs Demucs. Telepítés (Basic Pitch + Demucs): "
                     ".\\venv\\Scripts\\python.exe tools\\setup_basic_pitch.py")


_PERCENT_RE = re.compile(r"(\d{1,3}(?:\.\d+)?)%\|")


def _run_logged_process(command, log_path, progress_hook=None, cancel_event=None,
                        cancelled_message="Megszakítva"):
    """Run a long external tool with a log file, live progress and cancel.

    Returns ``(returncode, last_lines)``.  The progress hook receives
    ``(elapsed_seconds, fraction_or_None, last_line)``.
    """
    state = {"fraction": None, "line": "", "lines": []}
    with Path(log_path).open("w", encoding="utf-8", errors="replace") as log:
        log.write("$ " + " ".join(str(part) for part in command) + "\n")
        log.flush()
        process = subprocess.Popen(
            [str(part) for part in command], stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, **_subprocess_kwargs())

        def reader():
            buffer = b""
            while True:
                chunk = process.stdout.read(256)
                if not chunk:
                    break
                buffer += chunk
                parts = re.split(rb"[\r\n]", buffer)
                buffer = parts.pop()
                for raw in parts:
                    line = raw.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    log.write(line + "\n")
                    if line.startswith("PROGRESS "):
                        line = line[len("PROGRESS "):]
                    state["line"] = line
                    state["lines"] = (state["lines"] + [line])[-12:]
                    match = _PERCENT_RE.search(line)
                    if match:
                        state["fraction"] = float(match.group(1)) / 100.0
                log.flush()
            if buffer.strip():
                log.write(buffer.decode("utf-8", errors="replace") + "\n")

        thread = threading.Thread(target=reader, daemon=True)
        thread.start()
        started_at = time.monotonic()
        try:
            while process.poll() is None:
                if cancel_event is not None and cancel_event.is_set():
                    raise StemCancelled(cancelled_message)
                if progress_hook is not None:
                    progress_hook(time.monotonic() - started_at,
                                  state["fraction"], state["line"])
                time.sleep(0.1)
        except BaseException:
            # Cancel, hook error or Ctrl+C: never leave the tool running.
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            thread.join(timeout=2)
            raise
        thread.join(timeout=2)
    return process.returncode, state["lines"]


def _failure_detail(lines):
    return next((line for line in reversed(lines)
                 if "error" in line.lower() or "hiba" in line.lower()),
                lines[-1] if lines else "")


def _run_guitar_separation(audio_path, progress_hook=None, cancel_event=None):
    """Run HTDemucs with a live log, real progress and clean cancellation."""
    audio_path = Path(audio_path).resolve()
    command = find_demucs_command()
    if command is None:
        raise RuntimeError(DEMUCS_SETUP_HINT)
    output_dir = stem_cache_dir(audio_path)
    output_dir.mkdir(parents=True, exist_ok=True)
    log_path = output_dir / "demucs.log"
    command = command + [
        "-n", DEMUCS_MODEL, "--two-stems", "guitar",
        "--out", str(STEM_CACHE_DIR),
        "--filename", f"{stem_cache_key(audio_path)}/{{stem}}.{{ext}}",
        str(audio_path),
    ]
    returncode, lines = _run_logged_process(
        command, log_path, progress_hook, cancel_event,
        "A stem-leválasztás megszakítva")
    if returncode != 0:
        raise RuntimeError(
            f"Demucs hiba ({_failure_detail(lines)[:90]}); részletek: {log_path}")


# ---------------------------------------------------------------------------
# Basic Pitch (Spotify) AI note transcription, run out-of-process
# ---------------------------------------------------------------------------

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BASIC_PITCH_ENV = PROJECT_ROOT / ".basic_pitch_env"
BASIC_PITCH_RUNNER = Path(__file__).resolve().parent / "basic_pitch_runner.py"
BASIC_PITCH_PARAMS = {"onset": 0.4, "frame": 0.3, "min_note_ms": 58.0,
                      "fmin": 65.0, "fmax": 1600.0}
BASIC_PITCH_SETUP_HINT = (
    "Basic Pitch nincs telepítve: .\\venv\\Scripts\\python.exe "
    "tools\\setup_basic_pitch.py")


def find_basic_pitch_python():
    """BASIC_PITCH_PYTHON, then .basic_pitch_env, then this interpreter."""
    override = os.environ.get("BASIC_PITCH_PYTHON")
    if override and Path(override).is_file():
        return Path(override)
    for candidate in (BASIC_PITCH_ENV / "Scripts" / "python.exe",
                      BASIC_PITCH_ENV / "python.exe",
                      BASIC_PITCH_ENV / "bin" / "python"):
        if candidate.is_file():
            return candidate
    try:
        if importlib.util.find_spec("basic_pitch") is not None:
            return Path(sys.executable)
    except (ImportError, ValueError):
        pass
    return None


def basic_pitch_cache_path(audio_path):
    return stem_cache_dir(audio_path) / "basic_pitch.json"


def load_basic_pitch_notes(audio_path, stem_path):
    """Cached note events if newer than the stem and made with our params."""
    cache = basic_pitch_cache_path(audio_path)
    try:
        if not cache.is_file() or cache.stat().st_mtime < Path(stem_path).stat().st_mtime:
            return None
        data = json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if data.get("params") != BASIC_PITCH_PARAMS or not isinstance(data.get("notes"), list):
        return None
    return data["notes"]


def run_basic_pitch(audio_path, stem_path, progress_hook=None, cancel_event=None):
    """Note events ``[start_s, end_s, midi, amplitude]`` of the guitar stem."""
    cached = load_basic_pitch_notes(audio_path, stem_path)
    if cached is not None:
        return cached
    python = find_basic_pitch_python()
    if python is None:
        raise RuntimeError(BASIC_PITCH_SETUP_HINT)
    output = basic_pitch_cache_path(audio_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    log_path = output.with_suffix(".log")
    params = BASIC_PITCH_PARAMS
    command = [python, BASIC_PITCH_RUNNER, Path(stem_path).resolve(), output,
               "--onset", params["onset"], "--frame", params["frame"],
               "--min-note-ms", params["min_note_ms"],
               "--fmin", params["fmin"], "--fmax", params["fmax"]]
    returncode, lines = _run_logged_process(
        command, log_path, progress_hook, cancel_event,
        "A hangjegy-felismerés megszakítva")
    if returncode != 0:
        raise RuntimeError(f"Basic Pitch hiba ({_failure_detail(lines)[:90]}); "
                           f"részletek: {log_path}")
    notes = load_basic_pitch_notes(audio_path, stem_path)
    if notes is None:
        raise RuntimeError(f"Basic Pitch nem adott eredményt; részletek: {log_path}")
    return notes


def _cached_pairs(audio_path):
    for folder in (stem_cache_dir(audio_path), legacy_stem_cache_dir(audio_path)):
        yield folder / "guitar.wav", folder / "no_guitar.wav"


def ensure_guitar_stem(audio_path, progress_hook=None, cancel_event=None):
    """Return a current guitar stem, creating and caching it with HTDemucs."""
    audio_path = Path(audio_path).resolve()
    companion, _backing = companion_stem_paths(audio_path)
    if stem_is_current(companion, audio_path):
        return companion
    for cached, _cached_backing in _cached_pairs(audio_path):
        if stem_is_current(cached, audio_path):
            return cached
    _run_guitar_separation(audio_path, progress_hook, cancel_event)
    cached = cached_guitar_stem_path(audio_path)
    if not cached.is_file():
        raise RuntimeError(
            "A guitar stem leválasztása sikertelen; lásd a demucs.log fájlt")
    return cached


def ensure_playback_stems(audio_path, progress_hook=None, cancel_event=None):
    """Create portable guitar/no-guitar companions beside the source song.

    Companions older than the master (or of a different length) are treated
    as stale and rebuilt, so replacing a song never keeps an old stem.
    """
    audio_path = Path(audio_path).resolve()
    guitar_companion, backing_companion = companion_stem_paths(audio_path)
    if (stem_is_current(guitar_companion, audio_path)
            and stem_is_current(backing_companion, audio_path)):
        return guitar_companion, backing_companion

    source = next(((guitar, backing) for guitar, backing in _cached_pairs(audio_path)
                   if stem_is_current(guitar, audio_path)
                   and stem_is_current(backing, audio_path)), None)
    if source is None:
        _run_guitar_separation(audio_path, progress_hook, cancel_event)
        source = (cached_guitar_stem_path(audio_path),
                  cached_no_guitar_stem_path(audio_path))
    cached_guitar, cached_backing = source
    if not cached_guitar.is_file() or not cached_backing.is_file():
        raise RuntimeError(
            "A Demucs nem készítette el a guitar/no_guitar stem-párt")

    shutil.copy2(cached_guitar, guitar_companion)
    shutil.copy2(cached_backing, backing_companion)
    now = time.time()
    for path in (guitar_companion, backing_companion):
        os.utime(path, (now, now))
    return guitar_companion, backing_companion


def existing_guitar_stem(audio_path):
    companion, _backing = companion_stem_paths(audio_path)
    if stem_is_current(companion, audio_path):
        return companion
    for cached, _backing_path in _cached_pairs(audio_path):
        if stem_is_current(cached, audio_path):
            return cached
    return None


def existing_backing_stem(audio_path):
    _guitar, backing = companion_stem_paths(audio_path)
    return backing if stem_is_current(backing, audio_path) else None


def render_speed_variant(source_path, speed, cancel_event=None):
    """Time-stretched (pitch-preserving) WAV for slow-motion charting.

    With ``speed == 1`` it is a plain decoded WAV: MP3/OGG/FLAC seeking in
    SDL_mixer is approximate (VBR MP3 especially), a WAV seeks exactly.
    """
    ffmpeg = shutil.which("ffmpeg")
    source_path = Path(source_path).resolve()
    target_dir = STEM_CACHE_DIR / "speed"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{stem_cache_key(source_path)}-{int(round(speed * 100))}.wav"
    if _is_fresh(target, source_path, 0.0) and target.stat().st_size > 1024:
        return target
    temporary = target.with_suffix(".tmp.wav")
    if ffmpeg is None:
        if speed != 1.0:
            raise RuntimeError("A lassításhoz ffmpeg szükséges")
        _decode_with_pygame(source_path, temporary)
        os.replace(temporary, target)
        return target
    tempo_filter = ["-filter:a", f"atempo={speed:.3f}"] if speed != 1.0 else []
    process = subprocess.Popen(
        [ffmpeg, "-v", "error", "-y", "-i", str(source_path), "-vn"]
        + tempo_filter + ["-ar", "44100", "-ac", "2", str(temporary)],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, **_subprocess_kwargs())
    while process.poll() is None:
        if cancel_event is not None and cancel_event.is_set():
            process.kill()
            process.wait()
            temporary.unlink(missing_ok=True)
            raise StemCancelled("Megszakítva")
        time.sleep(0.05)
    if process.returncode != 0 or not temporary.is_file():
        message = process.stderr.read().decode("utf-8", errors="replace")
        raise RuntimeError(message.strip().splitlines()[-1] if message.strip()
                           else "A lassított változat elkészítése sikertelen")
    os.replace(temporary, target)
    return target


def _decode_with_pygame(source_path, target):
    """ffmpeg-free fallback: let SDL_mixer decode the whole file sequentially
    (exact, unlike its MP3 seeking) and store the PCM as a WAV."""
    init = pygame.mixer.get_init()
    if init is None:
        raise RuntimeError("Nincs hangkimenet a dekódoláshoz")
    rate, size, channels = init
    if abs(size) != 16:
        raise RuntimeError("Csak 16 bites keverővel dekódolható")
    raw = pygame.mixer.Sound(str(source_path)).get_raw()
    with wave.open(str(target), "wb") as output:
        output.setnchannels(channels)
        output.setsampwidth(2)
        output.setframerate(rate)
        output.writeframes(raw)


# ---------------------------------------------------------------------------
# Finding new songs (PC folders, USB sticks on the cabinet)
# ---------------------------------------------------------------------------

SKIPPED_FOLDERS = {"$recycle.bin", "system volume information", "windows",
                   "program files", "program files (x86)", "programdata",
                   "appdata", "node_modules", "venv", "__pycache__", "proc",
                   "sys", "dev"}


def external_music_roots():
    """Folders worth scanning for new songs: USB sticks, Downloads, Music."""
    candidates = []
    home = Path.home()
    for name in ("Downloads", "Letöltések", "Music", "Zene", "Desktop", "Asztal"):
        candidates.append(home / name)
    if os.name == "nt":
        system_drive = os.environ.get("SystemDrive", "C:").upper()
        for letter in "DEFGHIJKLMNOPQRSTUVWXYZ":
            if f"{letter}:" != system_drive:
                candidates.append(Path(f"{letter}:\\"))
    else:
        for pattern in ("/media/*", "/media/*/*", "/run/media/*/*", "/mnt/*"):
            candidates.extend(Path(path) for path in sorted(glob.glob(pattern)))
    roots, seen = [], set()
    for candidate in candidates:
        try:
            if not candidate.is_dir():
                continue
            resolved = candidate.resolve()
        except OSError:
            continue
        key = str(resolved).casefold()
        if key not in seen:
            seen.add(key)
            roots.append(resolved)
    return roots


def find_audio_files(roots, max_depth=4, limit=400, cancel_event=None,
                     time_budget=10.0, exclude=None):
    """Audio masters under ``roots`` (newest first), skipping stems/system dirs."""
    exclude = Path(exclude or SONGS_DIR).resolve()
    deadline = time.monotonic() + time_budget
    found = []
    for root in roots:
        root = Path(root)
        base_depth = len(root.parts)
        for folder, folders, files in os.walk(root):
            if cancel_event is not None and cancel_event.is_set():
                raise StemCancelled("Megszakítva")
            current = Path(folder)
            try:
                if current.resolve() == exclude or exclude in current.resolve().parents:
                    folders[:] = []
                    continue
            except OSError:
                folders[:] = []
                continue
            if len(current.parts) - base_depth >= max_depth:
                folders[:] = []
            folders[:] = [name for name in folders if not name.startswith(".")
                          and name.casefold() not in SKIPPED_FOLDERS]
            for name in files:
                path = current / name
                if is_song_file(path):
                    found.append(path)
            if len(found) >= limit or time.monotonic() > deadline:
                break
        if len(found) >= limit or time.monotonic() > deadline:
            break

    def newest(path):
        try:
            return -path.stat().st_mtime
        except OSError:
            return 0
    return sorted(found, key=newest)[:limit]


def import_song_file(path, songs_dir=None):
    """Copy a song into Songs; returns ``(target, copied)``.

    A file already inside Songs is used in place, and re-importing the very
    same file (same name and size) does not create ``_2`` duplicates.
    """
    songs_dir = Path(songs_dir or SONGS_DIR)
    path = Path(path)
    if not is_song_file(path) or not path.is_file():
        raise ValueError(f"Nem támogatott zenefájl: {path.name}")
    try:
        path.resolve().relative_to(songs_dir.resolve())
        return path, False
    except ValueError:
        pass
    songs_dir.mkdir(parents=True, exist_ok=True)
    target = songs_dir / path.name
    counter = 2
    while target.exists():
        if target.stat().st_size == path.stat().st_size:
            return target, False
        target = songs_dir / f"{path.stem}_{counter}{path.suffix}"
        counter += 1
    temporary = target.with_name(target.name + ".part")
    shutil.copy2(path, temporary)
    os.replace(temporary, target)
    return target, True


# ---------------------------------------------------------------------------
# Covers
# ---------------------------------------------------------------------------

def cover_path_for(audio_path):
    audio_path = Path(audio_path)
    return audio_path.with_name(f"{audio_path.stem}.cover.png")


def find_existing_cover(audio_path, declared=None):
    """The chart's declared cover, then naming conventions beside the song."""
    audio_path = Path(audio_path)
    folder = audio_path.parent
    names = []
    if declared:
        names.append(Path(str(declared)).name)
    stem = audio_path.stem
    for extension in (".png", ".jpg", ".jpeg", ".webp"):
        names.append(f"{stem}.cover{extension}")
    for extension in (".png", ".jpg", ".jpeg"):
        names.append(f"{stem}{extension}")
    try:
        in_root = folder.resolve() == SONGS_DIR.resolve()
    except OSError:
        in_root = False
    if not in_root:  # album folders: cover.jpg / folder.jpg is shared
        names += ["cover.png", "cover.jpg", "folder.jpg", "front.jpg"]
    for name in names:
        candidate = folder / name
        if candidate.is_file():
            return candidate
    return None


def _square_image(image):
    width, height = image.get_size()
    side = min(width, height)
    crop = pygame.Rect((width - side) // 2, (height - side) // 2, side, side)
    return image.subsurface(crop).copy()


def _scale(image, size):
    try:
        return pygame.transform.smoothscale(image, size)
    except ValueError:  # 8-bit palette images cannot be smooth-scaled
        return pygame.transform.scale(image, size)


def load_square_image(path, size):
    image = pygame.image.load(str(path))
    if pygame.display.get_surface() is not None:
        image = image.convert_alpha()
    return _scale(_square_image(image), (size, size))


def save_cover_image(source_path, audio_path, size=COVER_SIZE):
    """Centre-crop, scale and store ``<song>.cover.png`` beside the audio."""
    target = cover_path_for(audio_path)
    image = load_square_image(source_path, size)
    temporary = target.with_name(target.stem + ".tmp.png")
    pygame.image.save(image, str(temporary))
    os.replace(temporary, target)
    return target


def extract_embedded_cover(audio_path):
    """Album art embedded in an MP3/FLAC/OGG, saved as the song's cover."""
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise RuntimeError("A beágyazott borítóhoz ffmpeg szükséges")
    target = cover_path_for(audio_path)
    temporary = target.with_name(target.stem + ".extract.png")
    completed = subprocess.run(
        [ffmpeg, "-v", "error", "-y", "-i", str(audio_path), "-an",
         "-map", "0:v:0", "-frames:v", "1", str(temporary)],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=False,
        **_subprocess_kwargs())
    if completed.returncode != 0 or not temporary.is_file():
        temporary.unlink(missing_ok=True)
        raise RuntimeError("A zenefájlban nincs beágyazott borító")
    try:
        return save_cover_image(temporary, audio_path)
    finally:
        temporary.unlink(missing_ok=True)


def list_cover_images(songs_dir=None, limit=200):
    songs_dir = Path(songs_dir or SONGS_DIR)
    if not songs_dir.is_dir():
        return []
    images = [path for path in songs_dir.rglob("*")
              if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS
              and ".tmp" not in path.name]
    images.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    return images[:limit]


# ---------------------------------------------------------------------------
# Chart document
# ---------------------------------------------------------------------------

class ChartDocument:
    FORMAT_VERSION = 1
    TAP_DURATION_THRESHOLD_MS = 160
    KNOWN_KEYS = {
        "format_version", "title", "artist", "audio", "cover", "duration",
        "bpm", "beat_offset_ms", "grid_subdivision", "quantize_enabled",
        "quantize_strength", "input_latency_ms", "beat_times_ms", "sections",
        "notes",
    }
    SETTINGS = ("bpm", "beat_offset_ms", "subdivision", "quantize_enabled",
                "quantize_strength", "input_latency_ms", "beat_times_ms",
                "sections", "title", "artist", "cover")

    def __init__(self, audio_path):
        self.audio_path = Path(audio_path).resolve()
        self.chart_path = self.audio_path.with_suffix(".chart.json")
        self.title = self.audio_path.stem
        self.artist = ""
        self.cover = None
        self.duration_ms = 0.0
        self.bpm = 120.0
        self.beat_offset_ms = 0
        self.beat_times_ms = None
        self.sections = []
        self.subdivision = 4
        self.quantize_enabled = True
        self.quantize_strength = 1.0
        self.input_latency_ms = 0
        self.notes = []
        self.selection = set()
        self.extra = {}
        self.dirty = False
        self.revision = 0
        self._next_id = 1
        self._undo, self._redo = [], []
        self._last_checkpoint = (None, 0.0)
        if self.chart_path.is_file():
            self.load()

    # -- paths ---------------------------------------------------------------
    @property
    def autosave_path(self):
        return self.audio_path.with_name(f"{self.audio_path.stem}.chart.autosave.json")

    @property
    def backup_path(self):
        return self.chart_path.with_name(self.chart_path.name + ".bak")

    # -- selection -------------------------------------------------------------
    @property
    def selected_id(self):
        if len(self.selection) == 1:
            return next(iter(self.selection))
        return getattr(self, "_primary", None) if self.selection else None

    @selected_id.setter
    def selected_id(self, value):
        self.selection = set() if value is None else {value}
        self._primary = value

    def selected_notes(self):
        return [note for note in self.notes if note["_id"] in self.selection]

    # -- grid ------------------------------------------------------------------
    def grid(self):
        return BeatGrid(self.bpm, self.beat_offset_ms, self.beat_times_ms)

    @property
    def tracked_grid(self):
        return bool(self.beat_times_ms)

    @property
    def grid_label(self):
        return next((label for value, label in GRID_OPTIONS
                     if value == self.subdivision), f"x{self.subdivision}")

    @property
    def grid_step_ms(self):
        return 60_000.0 / self.bpm / self.subdivision

    def mark_dirty(self):
        self.dirty = True
        self.revision += 1

    # -- undo ------------------------------------------------------------------
    def _snapshot(self):
        settings = {key: copy.deepcopy(getattr(self, key)) for key in self.SETTINGS}
        return {"notes": copy.deepcopy(self.notes), "settings": settings}

    def _restore(self, snapshot):
        if isinstance(snapshot, list):  # pre-settings snapshots
            self.notes = snapshot
        else:
            self.notes = snapshot["notes"]
            for key, value in snapshot["settings"].items():
                setattr(self, key, value)
        self.selection = set()
        self.dirty = True
        self.revision += 1

    def checkpoint(self, label=None, coalesce_seconds=1.5):
        """Store an undo step; repeated nudges with the same label merge."""
        now = time.monotonic()
        last_label, last_time = self._last_checkpoint
        if (label is not None and label == last_label
                and now - last_time < coalesce_seconds and self._undo):
            self._last_checkpoint = (label, now)
            return
        self._undo.append(self._snapshot())
        self._undo = self._undo[-200:]
        self._redo.clear()
        self._last_checkpoint = (label, now)

    def discard_checkpoint(self):
        if self._undo:
            self._undo.pop()
        self._last_checkpoint = (None, 0.0)

    def undo(self):
        if not self._undo:
            return False
        self._redo.append(self._snapshot())
        self._restore(self._undo.pop())
        self._last_checkpoint = (None, 0.0)
        return True

    def redo(self):
        if not self._redo:
            return False
        self._undo.append(self._snapshot())
        self._restore(self._redo.pop())
        self._last_checkpoint = (None, 0.0)
        return True

    # -- timing ----------------------------------------------------------------
    def corrected_time(self, raw_time_ms):
        corrected = float(raw_time_ms) - self.input_latency_ms
        if not self.quantize_enabled:
            return max(0, int(round(corrected)))
        if self.beat_times_ms:
            snapped = self.grid().quantize(corrected, self.subdivision,
                                           self.quantize_strength)
            return max(0, int(round(snapped)))
        return quantize_time_ms(corrected, self.bpm, self.beat_offset_ms,
                                self.subdivision, self.quantize_strength)

    def raw_for_audio_time(self, audio_time_ms):
        """Raw (performed) time whose latency-corrected value is ``audio``."""
        return float(audio_time_ms) + self.input_latency_ms

    def _sort(self):
        self.notes.sort(key=lambda item: (item["time_ms"], item["lane"]))

    def find_note(self, note_id):
        return next((note for note in self.notes
                     if note.get("_id") == note_id), None)

    def _new_note(self, lane, raw_time_ms, raw_duration_ms=0):
        note_id = self._next_id
        self._next_id += 1
        note = {
            "_id": note_id, "time_ms": self.corrected_time(raw_time_ms),
            "lane": int(clamp(int(lane), 0, 2)), "duration_ms": 0,
            "raw_time_ms": max(0, int(round(raw_time_ms))),
            "raw_duration_ms": max(0, int(round(raw_duration_ms))),
        }
        if note["raw_duration_ms"]:
            self._update_note_duration(
                note, note["raw_time_ms"] + note["raw_duration_ms"])
        self.notes.append(note)
        return note

    def add_note(self, lane, raw_time_ms):
        lane = int(clamp(int(lane), 0, 2))
        corrected = self.corrected_time(raw_time_ms)
        duplicate = next((note for note in self.notes
                          if note["lane"] == lane
                          and abs(note["time_ms"] - corrected) <= 1), None)
        if duplicate is not None:
            self.selected_id = duplicate["_id"]
            return None
        self.checkpoint()
        note = self._new_note(lane, raw_time_ms)
        self._sort()
        self.selected_id = note["_id"]
        self.mark_dirty()
        return note["_id"]

    def finish_note(self, note_id, raw_end_ms):
        note = self.find_note(note_id)
        if note is None:
            return False
        raw_duration = max(0, int(round(raw_end_ms - note["raw_time_ms"])))
        note["raw_duration_ms"] = raw_duration
        if raw_duration < self.TAP_DURATION_THRESHOLD_MS:
            note["duration_ms"] = 0
        else:
            note["duration_ms"] = max(
                1, self.corrected_time(raw_end_ms) - note["time_ms"])
        self.mark_dirty()
        return True

    def resize_note_start(self, note_id, raw_start_ms):
        """Move a note's left edge while keeping its right edge fixed."""
        note = self.find_note(note_id)
        if note is None:
            return False
        raw_end = note["raw_time_ms"] + note.get("raw_duration_ms", 0)
        raw_start = int(round(clamp(raw_start_ms, 0, raw_end)))
        note["raw_time_ms"] = raw_start
        note["raw_duration_ms"] = raw_end - raw_start
        note["time_ms"] = self.corrected_time(raw_start)
        self._update_note_duration(note, raw_end)
        self._sort()
        self.mark_dirty()
        return True

    def resize_note_end(self, note_id, raw_end_ms):
        """Move a note's right edge while keeping its left edge fixed."""
        note = self.find_note(note_id)
        if note is None:
            return False
        raw_end = max(note["raw_time_ms"], int(round(raw_end_ms)))
        note["raw_duration_ms"] = raw_end - note["raw_time_ms"]
        self._update_note_duration(note, raw_end)
        self.mark_dirty()
        return True

    def _update_note_duration(self, note, raw_end_ms):
        raw_duration = note.get("raw_duration_ms", 0)
        note["duration_ms"] = (
            max(1, self.corrected_time(raw_end_ms) - note["time_ms"])
            if raw_duration >= self.TAP_DURATION_THRESHOLD_MS else 0
        )

    def add_generated_notes(self, candidates, replace=False, region=None,
                            checkpoint=True):
        """Add detected candidates in one undo step.

        ``candidates`` are ``(audio_time_ms, lane)`` tuples or dicts with
        ``time_ms``, ``lane`` and optional ``duration_ms``.  ``region`` limits
        a replace to ``(start_ms, end_ms)``.
        """
        items = []
        for candidate in candidates:
            if isinstance(candidate, dict):
                items.append((float(candidate["time_ms"]), int(candidate["lane"]),
                              float(candidate.get("duration_ms", 0) or 0)))
            else:
                items.append((float(candidate[0]), int(candidate[1]), 0.0))
        if not items and not replace:
            return 0
        if checkpoint:
            self.checkpoint()
        if replace:
            if region is None:
                self.notes.clear()
            else:
                start, end = region
                self.notes = [note for note in self.notes
                              if not start <= note["time_ms"] <= end]
            self.selection = set()
        occupied = {(note["lane"], note["time_ms"]) for note in self.notes}
        added = 0
        new_ids = set()
        for audio_time, lane, duration in items:
            lane = int(clamp(lane, 0, 2))
            raw = self.raw_for_audio_time(audio_time)
            corrected = self.corrected_time(raw)
            if any(existing_lane == lane and abs(existing_time - corrected) <= 1
                   for existing_lane, existing_time in occupied):
                continue
            note = self._new_note(lane, raw, duration)
            occupied.add((lane, corrected))
            new_ids.add(note["_id"])
            added += 1
        self._sort()
        if added or replace:
            self.mark_dirty()
        self.last_generated_ids = new_ids
        return added

    def delete_ids(self, ids):
        ids = set(ids)
        remaining = [note for note in self.notes if note["_id"] not in ids]
        if len(remaining) == len(self.notes):
            return 0
        self.checkpoint()
        removed = len(self.notes) - len(remaining)
        self.notes = remaining
        self.selection -= ids
        self.mark_dirty()
        return removed

    def delete_selected(self):
        if not self.selection:
            return False
        return self.delete_ids(self.selection) > 0

    def move_note(self, note_id, raw_time_ms, lane):
        note = self.find_note(note_id)
        if note is None:
            return False
        note["raw_time_ms"] = max(0, int(round(raw_time_ms)))
        note["time_ms"] = self.corrected_time(raw_time_ms)
        note["lane"] = int(clamp(int(lane), 0, 2))
        raw_duration = note.get("raw_duration_ms", 0)
        if raw_duration >= self.TAP_DURATION_THRESHOLD_MS:
            raw_end = note["raw_time_ms"] + raw_duration
            note["duration_ms"] = max(
                1, self.corrected_time(raw_end) - note["time_ms"])
        self._sort()
        self.mark_dirty()
        return True

    def requantize_all(self, checkpoint=True):
        if checkpoint:
            self.checkpoint()
        for note in self.notes:
            raw_start = note.get("raw_time_ms", note["time_ms"])
            raw_duration = note.get("raw_duration_ms", note.get("duration_ms", 0))
            note["time_ms"] = self.corrected_time(raw_start)
            note["duration_ms"] = (
                max(1, self.corrected_time(raw_start + raw_duration)
                    - note["time_ms"])
                if raw_duration >= self.TAP_DURATION_THRESHOLD_MS else 0
            )
        self._sort()
        self.mark_dirty()

    # -- selection editing -------------------------------------------------------
    def change_selection_lane(self, delta):
        notes = self.selected_notes()
        if not notes:
            return False
        lanes = [note["lane"] + delta for note in notes]
        if min(lanes) < 0 or max(lanes) > 2:
            return False
        self.checkpoint("lane")
        for note in notes:
            note["lane"] += delta
        self._sort()
        self.mark_dirty()
        return True

    def mirror_selection(self):
        notes = self.selected_notes() or list(self.notes)
        if not notes:
            return 0
        self.checkpoint()
        for note in notes:
            note["lane"] = 2 - note["lane"]
        self._sort()
        self.mark_dirty()
        return len(notes)

    def nudge_selection(self, direction):
        """Move selected notes by one grid step (follows a tracked grid)."""
        notes = self.selected_notes()
        if not notes:
            return False
        grid = self.grid()
        self.checkpoint("nudge")
        for note in notes:
            target = grid.step(note["time_ms"], self.subdivision, direction)
            if target < 0:
                continue
            raw_end = note["raw_time_ms"] + note.get("raw_duration_ms", 0)
            end_target = (grid.step(note["time_ms"] + note["duration_ms"],
                                    self.subdivision, direction)
                          if note["duration_ms"] else None)
            note["raw_time_ms"] = int(round(self.raw_for_audio_time(target)))
            note["time_ms"] = self.corrected_time(note["raw_time_ms"])
            if end_target is not None:
                raw_end = self.raw_for_audio_time(end_target)
                note["raw_duration_ms"] = max(0, int(round(raw_end - note["raw_time_ms"])))
            self._update_note_duration(note, note["raw_time_ms"]
                                       + note.get("raw_duration_ms", 0))
        self._sort()
        self.mark_dirty()
        return True

    def copy_selection(self):
        notes = self.selected_notes()
        if not notes:
            return None
        grid = self.grid()
        anchor = grid.beat_position(min(note["time_ms"] for note in notes))
        anchor = math.floor(anchor * self.subdivision + 1e-6) / self.subdivision
        result = []
        for note in notes:
            start = grid.beat_position(note["time_ms"])
            end = grid.beat_position(note["time_ms"] + note["duration_ms"])
            result.append({"beat": start - anchor, "lane": note["lane"],
                           "beats": end - start if note["duration_ms"] else 0.0})
        return result

    def paste(self, clipboard, at_audio_time_ms):
        if not clipboard:
            return []
        grid = self.grid()
        anchor = grid.beat_position(grid.quantize(at_audio_time_ms, self.subdivision))
        self.checkpoint()
        ids = []
        for item in clipboard:
            start = grid.time_at(anchor + item["beat"])
            if start < 0:
                continue
            duration = (grid.time_at(anchor + item["beat"] + item["beats"]) - start
                        if item["beats"] else 0.0)
            existing = next((note for note in self.notes
                             if note["lane"] == item["lane"]
                             and abs(note["time_ms"] - start) <= 2), None)
            if existing is not None:
                self.notes.remove(existing)
            note = self._new_note(item["lane"], self.raw_for_audio_time(start),
                                  duration)
            ids.append(note["_id"])
        self._sort()
        self.selection = set(ids)
        self.mark_dirty()
        return ids

    # -- tempo -------------------------------------------------------------------
    def apply_tempo(self, bpm, beat_offset_ms, beat_times_ms=None,
                    requantize=True, checkpoint=True):
        if checkpoint:
            self.checkpoint()
        self.bpm = clamp(float(bpm), 20.0, 400.0)
        self.beat_offset_ms = int(round(beat_offset_ms))
        self.beat_times_ms = [int(value) for value in beat_times_ms] \
            if beat_times_ms else None
        if requantize:
            self.requantize_all(checkpoint=False)
        self.mark_dirty()

    # -- sections ----------------------------------------------------------------
    def add_section(self, time_ms, name=None):
        self.checkpoint()
        name = name or f"Szakasz {len(self.sections) + 1}"
        self.sections.append({"time_ms": int(round(time_ms)), "name": name})
        self.sections.sort(key=lambda item: item["time_ms"])
        self.mark_dirty()
        return name

    def nearest_section(self, time_ms):
        if not self.sections:
            return None
        return min(range(len(self.sections)),
                   key=lambda index: abs(self.sections[index]["time_ms"] - time_ms))

    # -- persistence -------------------------------------------------------------
    def load(self, path=None):
        source = Path(path) if path else self.chart_path
        with source.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        self.title = str(data.get("title") or self.audio_path.stem)
        self.artist = str(data.get("artist") or "")
        self.cover = str(data["cover"]) if data.get("cover") else None
        try:
            self.duration_ms = float(data.get("duration") or 0) * 1000.0
        except (TypeError, ValueError):
            self.duration_ms = 0.0
        self.bpm = clamp(float(data.get("bpm", 120.0)), 20.0, 400.0)
        self.beat_offset_ms = int(data.get("beat_offset_ms", 0))
        beats = data.get("beat_times_ms")
        self.beat_times_ms = ([int(value) for value in beats]
                              if isinstance(beats, list) and len(beats) >= 2 else None)
        sections = data.get("sections")
        self.sections = []
        if isinstance(sections, list):
            for item in sections:
                try:
                    self.sections.append({"time_ms": int(item["time_ms"]),
                                          "name": str(item.get("name", ""))})
                except (KeyError, TypeError, ValueError):
                    continue
        self.subdivision = max(1, int(data.get("grid_subdivision", 4)))
        self.quantize_enabled = bool(data.get("quantize_enabled", True))
        self.quantize_strength = clamp(
            float(data.get("quantize_strength", 1.0)), 0.0, 1.0)
        self.input_latency_ms = int(data.get("input_latency_ms", 0))
        self.extra = {key: value for key, value in data.items()
                      if key not in self.KNOWN_KEYS}
        self.notes = []
        for source_note in data.get("notes", []):
            try:
                note = {
                    "time_ms": max(0, int(source_note["time_ms"])),
                    "lane": int(clamp(int(source_note["lane"]), 0, 2)),
                    "duration_ms": max(0, int(source_note.get("duration_ms", 0))),
                    "raw_time_ms": max(0, int(source_note.get(
                        "raw_time_ms", source_note["time_ms"]))),
                    "raw_duration_ms": max(0, int(source_note.get(
                        "raw_duration_ms", source_note.get("duration_ms", 0)))),
                }
            except (KeyError, TypeError, ValueError):
                continue
            self.notes.append(note)
        self._sort()
        self._next_id = 1
        for note in self.notes:
            note["_id"] = self._next_id
            self._next_id += 1
        self._undo.clear()
        self._redo.clear()
        self.selection = set()
        self.dirty = False
        self.revision += 1

    def to_payload(self):
        keys = ("time_ms", "lane", "duration_ms",
                "raw_time_ms", "raw_duration_ms")
        serial_notes = [
            {key: note[key] for key in keys}
            for note in sorted(self.notes,
                               key=lambda item: (item["time_ms"], item["lane"]))
        ]
        payload = {
            "format_version": self.FORMAT_VERSION,
            "title": self.title,
            "audio": self.audio_path.name,
            "bpm": round(self.bpm, 3),
            "beat_offset_ms": int(self.beat_offset_ms),
            "grid_subdivision": int(self.subdivision),
            "quantize_enabled": bool(self.quantize_enabled),
            "quantize_strength": round(self.quantize_strength, 3),
            "input_latency_ms": int(self.input_latency_ms),
        }
        # Optional, additive fields: the runtime loader ignores what it does
        # not know; "duration" (seconds) is used by it for non-WAV songs.
        if self.artist:
            payload["artist"] = self.artist
        if self.cover:
            payload["cover"] = self.cover
        if self.duration_ms > 0:
            payload["duration"] = round(self.duration_ms / 1000.0, 3)
        if self.sections:
            payload["sections"] = [dict(item) for item in self.sections]
        if self.beat_times_ms:
            payload["beat_times_ms"] = [int(value) for value in self.beat_times_ms]
        for key, value in self.extra.items():
            payload.setdefault(key, value)
        payload["notes"] = serial_notes
        return payload

    def _write_json(self, target, payload):
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(target.name + ".tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
        os.replace(temporary, target)

    def save(self):
        if self.chart_path.is_file():
            try:
                shutil.copy2(self.chart_path, self.backup_path)
            except OSError:
                pass
        self._write_json(self.chart_path, self.to_payload())
        self.dirty = False
        self.discard_autosave()

    def write_autosave(self):
        self._write_json(self.autosave_path, self.to_payload())

    def discard_autosave(self):
        try:
            self.autosave_path.unlink()
        except OSError:
            pass

    def has_newer_autosave(self):
        autosave = self.autosave_path
        if not autosave.is_file():
            return False
        if not self.chart_path.is_file():
            return True
        return autosave.stat().st_mtime > self.chart_path.stat().st_mtime + 1


# ---------------------------------------------------------------------------
# Playback
# ---------------------------------------------------------------------------

class MusicTransport:
    """Absolute song-time wrapper around pygame.mixer.music.

    ``speed`` < 1 plays a pre-rendered, time-stretched file; the reported
    position is always in original song milliseconds.

    The position follows the *audio* clock (``mixer.music.get_pos``), not
    the wall clock: the sound device starts a little after ``play()`` returns,
    so a wall clock runs ahead of what is heard and every pause/resume used
    to skip that lead.  Between the coarse audio-callback updates the value
    is interpolated, and it never runs backwards while playing.
    """

    MAX_INTERPOLATION_MS = 60.0

    def __init__(self):
        self.audio_path = None
        self.playback_path = None
        self.speed = 1.0
        self.cursor_ms = self.duration_ms = 0.0
        self.playing = False
        self._base_ms = self._started_at = 0.0
        self._reported = None
        self._reported_at = 0.0
        self._last_value = 0.0

    def load(self, path, duration_ms=None):
        self.stop()
        self.audio_path = Path(path)
        self.playback_path = self.audio_path
        self.speed = 1.0
        pygame.mixer.music.load(str(path))
        self.cursor_ms = 0.0
        self.duration_ms = float(duration_ms or probe_duration_ms(path))
        if self.duration_ms <= 0:
            try:
                probe = pygame.mixer.Sound(str(path))
                self.duration_ms = probe.get_length() * 1000.0
                del probe
            except (pygame.error, OSError):
                self.duration_ms = 0.0

    def set_source(self, playback_path, speed=1.0):
        """Switch the audible file (stem / slowed copy) keeping the position."""
        position = self.current_ms()
        was_playing = self.playing
        if was_playing:
            self.pause()
        pygame.mixer.music.load(str(playback_path))
        self.playback_path = Path(playback_path)
        self.speed = float(speed)
        self.cursor_ms = position
        if was_playing:
            self.play()

    def _clock_ms(self):
        now = time.monotonic()
        wall = self._base_ms + (now - self._started_at) * 1000.0 * self.speed
        try:
            position = pygame.mixer.music.get_pos()
        except pygame.error:
            position = -1
        if position < 0:
            return wall  # no audio clock (no device / finished): wall clock
        reported = self._base_ms + position * self.speed
        if reported != self._reported:
            self._reported, self._reported_at = reported, now
        estimate = reported + (now - self._reported_at) * 1000.0 * self.speed
        return min(estimate, reported + self.MAX_INTERPOLATION_MS * self.speed)

    def current_ms(self):
        if not self.playing:
            return self.cursor_ms
        value = max(self._last_value, self._clock_ms())
        self._last_value = value
        if self.duration_ms and value >= self.duration_ms:
            self.stop(self.duration_ms)
            return self.cursor_ms
        return value

    def play(self):
        if self.audio_path is None:
            return False, "Nincs betöltött zene"
        if self.duration_ms and self.cursor_ms >= self.duration_ms - 50:
            # The song has ended: play again from the beginning.
            self.cursor_ms = 0.0
        start_ms = self.cursor_ms
        try:
            pygame.mixer.music.play(
                loops=0, start=max(0.0, start_ms / 1000.0 / self.speed))
        except (pygame.error, TypeError) as exc:
            if start_ms > 1:
                return False, f"Ez a formátum innen nem indítható: {exc}"
            pygame.mixer.music.play(loops=0)
        self._base_ms, self._started_at = start_ms, time.monotonic()
        self._reported, self._reported_at = None, self._started_at
        self._last_value = start_ms
        self.playing = True
        return True, "Lejátszás"

    def pause(self):
        if self.playing:
            self.cursor_ms = self.current_ms()
            pygame.mixer.music.stop()
            self.playing = False

    def toggle(self):
        if self.playing:
            self.pause()
            return True, "Szünet"
        return self.play()

    def seek(self, milliseconds):
        was_playing = self.playing
        if was_playing:
            self.pause()
        upper = self.duration_ms if self.duration_ms > 0 else max(0, milliseconds)
        self.cursor_ms = clamp(float(milliseconds), 0.0, upper)
        return self.play() if was_playing else (True, "Pozíció beállítva")

    def stop(self, at_ms=0.0):
        try:
            pygame.mixer.music.stop()
        except pygame.error:
            pass
        self.playing = False
        self.cursor_ms = max(0.0, float(at_ms))


# ---------------------------------------------------------------------------
# Background jobs (analysis threads never touch pygame surfaces)
# ---------------------------------------------------------------------------

class BackgroundJob:
    def __init__(self, title, function, on_done=None, on_error=None,
                 modal=True, cancellable=True, token=None):
        self.title = title
        self.function = function
        self.on_done = on_done
        self.on_error = on_error
        self.modal = modal
        self.cancellable = cancellable
        self.token = token
        self.progress = None
        self.message = ""
        self.result = None
        self.error = None
        self.cancelled = False
        self.done = False
        self.cancel_event = threading.Event()
        self.started_at = time.monotonic()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def _run(self):
        try:
            self.result = self.function(self)
        except (analysis.AnalysisCancelled, StemCancelled):
            self.cancelled = True
        except Exception as exc:  # reported to the UI thread
            self.error = exc
        finally:
            self.done = True

    def report(self, value=None, message=None):
        if value is not None:
            self.progress = float(value)
        if message is not None:
            self.message = message
        if self.cancel_event.is_set():
            raise analysis.AnalysisCancelled("Megszakítva")

    def cancel(self):
        self.cancel_event.set()

    @property
    def cancel_requested(self):
        return self.cancel_event.is_set()

    def elapsed(self):
        return time.monotonic() - self.started_at


class SongInfo:
    """What the song browser shows for one audio file (cached by mtime)."""

    def __init__(self, path):
        self.path = Path(path)
        self.title = self.path.stem
        self.artist = ""
        self.cover = None
        self.has_chart = False
        self.notes = 0
        self.bpm = None
        self.tracked = False
        chart = self.path.with_suffix(".chart.json")
        declared = None
        if chart.is_file():
            try:
                data = json.loads(chart.read_text(encoding="utf-8"))
                self.has_chart = True
                self.title = str(data.get("title") or self.title)
                self.artist = str(data.get("artist") or "")
                self.notes = len(data.get("notes") or [])
                self.bpm = float(data.get("bpm") or 0) or None
                self.tracked = bool(data.get("beat_times_ms"))
                declared = data.get("cover")
            except (OSError, ValueError, TypeError):
                self.title = f"{self.title} (hibás chart)"
        self.cover = find_existing_cover(self.path, declared)
        guitar, backing = companion_stem_paths(self.path)
        self.has_stems = guitar.is_file() and backing.is_file()
        self.has_autosave = self.path.with_name(
            f"{self.path.stem}.chart.autosave.json").is_file()


# ---------------------------------------------------------------------------
# The editor
# ---------------------------------------------------------------------------

HELP_SECTIONS = (
    ("FELJÁTSZÁS", (
        ("A / S / D  vagy 1 / 2 / 3", "note a BAL / SHOOT / JOBB sávba (tartva: sustain)"),
        ("Space", "lejátszás / szünet"),
        ("Bal / Jobb nyíl", "±100 ms (Shift: ±1 mp, Alt: egy rácsnyi)"),
        ("PgUp / PgDn", "előző / következő ütem;  Ctrl: szakaszjelölők"),
        ("Home / End", "dal eleje / vége (a végéről Space elölről indít)"),
        ("Vonalzó / hullámforma / minitérkép", "klikk vagy húzás: ugrás; görgő: zoom"),
        ("Tab / Shift+Tab", "következő / előző note kijelölése"),
        ("F4", "lassítás 100% / 75% / 50% (hangmagasság marad)"),
        ("F7 / F8", "metronóm / csattanás a note-okon"),
        ("L,  Ctrl+L", "loop be/ki,  loop = kijelölés vagy aktuális ütem"),
    )),
    ("SZERKESZTÉS", (
        ("Egér", "klikk: kijelöl, húzás: mozgat, fehér szél: hossz"),
        ("Üres helyen húzás", "a sáv görgetése (megfogod és húzod)"),
        ("Ctrl+húzás / Shift+húzás", "keretes kijelölés / hozzáadás"),
        ("Note húzása", "fel/le: csak sávot vált, oldalra: csak időt (Alt: szabad)"),
        ("Dupla klikk / E rajz mód", "új note a rácsra; rajz módban húzva sustain"),
        ("Jobb klikk / Delete", "törlés"),
        ("Ctrl+A / C / X / V / D", "mind / másol / kivág / beilleszt / duplikál"),
        ("Fel / Le nyíl", "kijelölt note-ok sávja;  Ctrl+Bal/Jobb: rácsnyit tol"),
        ("M", "tükrözés (bal <-> jobb)"),
        ("Ctrl+Z / Ctrl+Y", "visszavonás / újra (beállításokra is)"),
    )),
    ("RÁCS ÉS TEMPÓ", (
        ("F6  (TEMPÓ gomb)", "automatikus tempó-térkép, BPM, késleltetés-kalibrálás"),
        ("T / B", "tap tempo / ütemrács kezdete a kurzornál"),
        (", / .", "BPM -/+ 0.5 (Shift: 0.1)"),
        ("G / Shift+G", "rácsfelosztás"),
        ("Q / Shift+Q", "kvantálás be/ki / kvantálás erőssége"),
        ("R", "újrakvantálás a nyers időkből"),
        ("- / +", "input késleltetés ±5 ms"),
    )),
    ("AUTOMATIKA ÉS DAL", (
        ("F  /  Shift+F", "auto chart varázsló (1 kattintás) / részletes beállítás"),
        ("H", "lejátszás: master / csak gitár stem"),
        ("F2 / F3", "dal adatai (cím, előadó) / borító"),
        ("K, Ctrl+K, Shift+K", "szakaszjelölő: új / átnevez / töröl"),
        ("F9", "játék-nehézség előnézet (mi marad meg)"),
        ("J vagy F10", "következő chart-hiba"),
        ("P vagy F5", "próbajáték a valódi minijátékkal"),
        ("Ctrl+S", "mentés  (Esc: vissza a listához)"),
    )),
)


class GuitarChartEditor:
    TOOLBAR_H = 26
    RULER = pygame.Rect(38, 80, 596, 14)
    WAVE = pygame.Rect(38, 95, 596, 22)
    TIMELINE = pygame.Rect(38, 119, 596, 183)
    MINIMAP = pygame.Rect(38, 308, 596, 20)
    PANEL = pygame.Rect(6, 334, 628, 118)
    PLAYHEAD_RATIO = 0.35
    RESIZE_HANDLE_WIDTH = 9
    REPEATABLE_KEYS = {
        pygame.K_LEFT, pygame.K_RIGHT, pygame.K_UP, pygame.K_DOWN,
        pygame.K_LEFTBRACKET, pygame.K_RIGHTBRACKET, pygame.K_COMMA,
        pygame.K_PERIOD, pygame.K_MINUS, pygame.K_EQUALS, pygame.K_PLUS,
        pygame.K_KP_MINUS, pygame.K_KP_PLUS, pygame.K_PAGEUP, pygame.K_PAGEDOWN,
        pygame.K_TAB, pygame.K_BACKSPACE,
    }

    def __init__(self, fullscreen=False, initial_audio=None):
        pygame.mixer.pre_init(44100, -16, 2, 512)
        pygame.init()
        if pygame.mixer.get_init() is None:
            try:
                pygame.mixer.init(44100, -16, 2, 512)
            except pygame.error:
                pass
        if pygame.mixer.get_init() is not None:
            pygame.mixer.set_num_channels(16)
        flags = pygame.FULLSCREEN if fullscreen else 0
        self.fullscreen = fullscreen
        # A kabinet Pi 4-en a sima set_mode() texturazott utja nem jut ki a
        # kepernyore (lasd gl_present.py), ezert a szerkeszto is a kozos
        # kikuldon megy at - kulonben F10-re csak sotetseg van.
        self.screen, self._present = open_display(
            (WIDTH, HEIGHT),
            caption="Puff 'n' Riff - Guitar Chart Editor",
            fallback_flags=flags,
        )
        pygame.mouse.set_visible(True)
        pygame.key.set_repeat(320, 45)
        self.clock = pygame.time.Clock()
        self.ui = Ui()
        self.mode, self.files = "browser", []
        self.browser_cursor = self.browser_scroll = 0
        self.browser_filter = ""
        self.browser_searching = False
        self.song_infos = {}
        self.thumbnails = {}
        self.document = None
        self.transport = MusicTransport()
        self.running = True
        self.held_notes = {}
        self._keys_down = set()
        self.dialog = None
        self.show_help = False
        self.calibration = None
        self.modal_job = None
        self.passive_jobs = []
        self.song_token = 0
        self.status, self.status_until, self.status_level = "", 0.0, "info"
        self.leave_confirm_until = 0.0
        self.tap_times = []
        self.clipboard = None
        self.mouse_pos = (0, 0)
        self.hover_button = None
        self.chip_rects = []
        self.sounds = {}
        self.metronome = False
        self.clap = False
        self.preview_difficulty = None
        self._last_click = (0, None)
        self._add_song_rect = pygame.Rect(300, 44, 94, 24)
        self._reset_song_state()
        self._build_buttons()
        self._build_sounds()
        self.rescan()
        if initial_audio is not None and Path(initial_audio).is_file():
            self.open_song(Path(initial_audio))

    # -- small helpers ---------------------------------------------------------
    def _reset_song_state(self):
        self.dragging_id = None
        self.dragging_edge = None
        self.drag = None
        self.box_select = None
        self.scrub = None
        self.draw_mode = False
        self.drag_offset_ms = 0.0
        self.view_span_ms = 6000.0
        self.guitar_heatmap = None
        self.guitar_heatmap_duration_ms = 0.0
        self.guitar_heatmap_hop_ms = 0.0
        self.guitar_activity = None
        self.guitar_stem_path = None
        self.auditioning_guitar = False
        self.speed = 1.0
        self.master_envelope = None
        self.guitar_envelope = None
        self.analysis_cache = {}
        self.loop = None
        self.loop_enabled = False
        self._last_tick_ms = None
        self._minimap_cache = None
        self._problems_cache = (None, [])
        self._preview_cache = (None, None)
        self._stats_cache = (None, None)
        self._note_times_cache = (None, [])
        self._cover_thumb = (None, None)
        self.last_autosave = time.monotonic()
        self._autosave_revision = None
        self.tap_times = []

    def set_status(self, message, seconds=3.0, level="info"):
        self.status = message
        self.status_until = time.monotonic() + seconds
        self.status_level = level

    def _build_sounds(self):
        if pygame.mixer.get_init() is None:
            return
        self.sounds = {
            "bar": make_sound(1760, 45, 0.42, 70),
            "beat": make_sound(1175, 35, 0.32, 85),
            "clap": [make_sound(freq, 40, 0.5, 95, noise=0.55)
                     for freq in (300, 520, 820)],
        }

    def _play(self, name, index=None):
        sound = self.sounds.get(name)
        if isinstance(sound, list):
            sound = sound[index or 0]
        if sound is not None:
            try:
                sound.play()
            except pygame.error:
                pass

    def _build_buttons(self):
        editor = self
        self.buttons = [
            Button("play", lambda: editor.toggle_play(), "Lejátszás / szünet (Space)",
                   icon="play", width=24,
                   active=lambda: editor.transport.playing),
            Button("save", lambda: editor.save_document(), "Mentés (Ctrl+S)",
                   icon="save", width=24,
                   active=lambda: bool(editor.document and editor.document.dirty)),
            Button("undo", lambda: editor.undo(), "Visszavonás (Ctrl+Z)",
                   icon="undo", width=24),
            Button("redo", lambda: editor.redo(), "Újra (Ctrl+Y)", icon="redo",
                   width=24),
            Button("AUTO", lambda: editor.open_autochart_dialog(),
                   "Auto chart varázsló (F); Shift+F: részletes beállítások", width=42),
            Button("TEMPÓ", lambda: editor.open_tempo_dialog(),
                   "Tempó-térkép, BPM, késleltetés (F6)", width=48,
                   active=lambda: bool(editor.document and editor.document.tracked_grid)),
            Button("BORÍTÓ", lambda: editor.open_cover_dialog(),
                   "Borítókép a dalhoz (F3)", width=52),
            Button("RAJZ", lambda: editor.toggle_draw_mode(),
                   "Rajz mód: kattintás = új note (E)", width=42,
                   active=lambda: editor.draw_mode),
            Button("METR", lambda: editor.toggle_metronome(), "Metronóm (F7)",
                   width=42, active=lambda: editor.metronome),
            Button("CSATT", lambda: editor.toggle_clap(),
                   "Csattanás minden note-nál (F8)", width=46,
                   active=lambda: editor.clap),
            Button("LOOP", lambda: editor.toggle_loop(),
                   "Loop be/ki (L); Shift+húzás a vonalzón: tartomány", width=42,
                   active=lambda: editor.loop_enabled),
            Button(lambda: f"{int(round(editor.speed * 100))}%",
                   lambda: editor.cycle_speed(), "Lejátszási sebesség (F4)",
                   width=42, active=lambda: editor.speed != 1.0),
            Button("GITÁR", lambda: editor.toggle_guitar_audition(),
                   "Csak a gitár stem szóljon (H)", width=48,
                   active=lambda: editor.auditioning_guitar),
            Button("PRÓBA", lambda: editor.open_playtest_dialog(),
                   "Próbajáték a valódi minijátékkal (P)", width=48),
            Button("help", lambda: editor.toggle_help(), "Súgó (F1)", icon="help",
                   width=24, active=lambda: editor.show_help),
        ]
        x = 4
        for index, button in enumerate(self.buttons):
            if index in (4, 7, 13):
                x += 5
            button.rect = pygame.Rect(x, 2, button.width, 22)
            x += button.width + 3

    # -- jobs --------------------------------------------------------------------
    def start_job(self, title, function, on_done=None, on_error=None, modal=True,
                  cancellable=True):
        job = BackgroundJob(title, function, on_done, on_error, modal,
                            cancellable, token=self.song_token)
        if modal:
            self.transport.pause()
            self.modal_job = job
            self.dialog = ProgressDialog(title, job, cancellable)
        else:
            self.passive_jobs.append(job)
        return job.start()

    def poll_jobs(self):
        finished = [job for job in self.passive_jobs if job.done]
        self.passive_jobs = [job for job in self.passive_jobs if not job.done]
        if self.modal_job is not None and self.modal_job.done:
            finished.append(self.modal_job)
            if isinstance(self.dialog, ProgressDialog) and self.dialog.job is self.modal_job:
                self.dialog = None
            self.modal_job = None
        for job in finished:
            if job.token != self.song_token and not job.modal:
                continue
            if job.cancelled:
                self.set_status(f"{job.title}: megszakítva", 3.0, "warn")
            elif job.error is not None:
                if job.on_error is not None:
                    job.on_error(job.error)
                elif job.modal:
                    self.set_status(f"{job.title}: {job.error}", 7.0, "error")
                else:
                    print(f"[chart-editor] {job.title}: {job.error}")
            elif job.on_done is not None:
                job.on_done(job.result)

    # -- browser -------------------------------------------------------------------
    def rescan(self):
        SONGS_DIR.mkdir(parents=True, exist_ok=True)
        self.files = list_song_files(SONGS_DIR)
        self.song_infos.clear()
        self.browser_cursor = int(clamp(
            self.browser_cursor, 0, max(0, len(self.visible_files()) - 1)))

    def visible_files(self):
        if not self.browser_filter:
            return self.files
        needle = self.browser_filter.casefold()
        result = []
        for path in self.files:
            info = self.song_info(path)
            haystack = f"{path.stem} {info.title} {info.artist}".casefold()
            if needle in haystack:
                result.append(path)
        return result

    def song_info(self, path):
        try:
            chart = path.with_suffix(".chart.json")
            key = (chart.stat().st_mtime if chart.is_file() else 0)
        except OSError:
            key = 0
        cached = self.song_infos.get(path)
        if cached is None or cached[0] != key:
            cached = self.song_infos[path] = (key, SongInfo(path))
        return cached[1]

    def thumbnail(self, path, size):
        if path is None:
            return None
        try:
            stamp = path.stat().st_mtime
        except OSError:
            return None
        key = (str(path), size)
        cached = self.thumbnails.get(key)
        if cached is None or cached[0] != stamp:
            try:
                surface = load_square_image(path, size)
            except (pygame.error, OSError, ValueError):
                surface = None
            if len(self.thumbnails) > 120:
                self.thumbnails.clear()
            cached = self.thumbnails[key] = (stamp, surface)
        return cached[1]

    def import_audio(self, path):
        """Dropped songs are copied into Songs, where the game finds them."""
        target, copied = import_song_file(path, SONGS_DIR)
        self.set_status(f"Bemásolva a Songs mappába: {target.name}" if copied
                        else f"Már a listában van: {target.name}", 4.0)
        return target

    def add_songs(self, paths, open_single=True):
        """Import songs into Songs, select them, open a single one directly."""
        targets, errors = [], []
        for path in paths:
            try:
                targets.append(import_song_file(path, SONGS_DIR))
            except (OSError, ValueError) as exc:
                errors.append(str(exc))
        self.browser_filter = ""
        self.rescan()
        if not targets:
            self.set_status(errors[0] if errors else "Nem lett új dal", 5.0, "error")
            return []
        first = targets[0][0]
        if first in self.files:
            self.browser_cursor = self.files.index(first)
        copied = sum(1 for _target, was_copied in targets if was_copied)
        if len(targets) == 1 and open_single:
            self.open_song(first)
            if self.document is not None:
                self.set_status(("Új dal hozzáadva: " if copied else "Már megvolt: ")
                                + f"{first.name} - F: automatikus chart", 6.0, "good")
        else:
            message = f"{copied} új dal hozzáadva"
            if len(targets) > copied:
                message += f", {len(targets) - copied} már megvolt"
            if errors:
                message += f", {len(errors)} hiba"
            self.set_status(message, 6.0, "good")
        return [target for target, _copied in targets]

    def open_add_song_dialog(self):
        def browse(dialog):
            dialog.close()
            paths = self._native_file_dialog(
                "Zene hozzáadása",
                [("Zenék", "*.ogg *.mp3 *.wav *.flac"), ("Minden fájl", "*.*")],
                multiple=True)
            if paths:
                self.add_songs(paths)

        def scan(dialog):
            dialog.close()

            def run(job):
                job.report(None, "Zenék keresése (USB, Letöltések, Zene)...")
                return find_audio_files(external_music_roots(),
                                        cancel_event=job.cancel_event)
            self.start_job("Zene keresése", run, self._show_found_songs)

        rows = [
            Row("info", "Formátum: .ogg .mp3 .wav .flac - a Songs mappába másolódik"),
            Row("action", "Fájl tallózása... (PC, több is kijelölhető)", action=browse,
                enabled=not self.fullscreen),
            Row("action", "Keresés: USB meghajtó, Letöltések, Zene mappa", action=scan),
            Row("action", "Mégse", action=lambda dialog: dialog.close()),
        ]
        self.dialog = OptionDialog("Új zene hozzáadása", rows, footer=(
            "PC-n a fájlokat az ablakra is húzhatod. A dal ezután a listában "
            "és a játékban is megjelenik, amint van mentett chartja."), width=470)

    def _show_found_songs(self, paths):
        items = []
        for path in paths:
            try:
                size = path.stat().st_size / 1_048_576
            except OSError:
                size = 0.0
            already = (SONGS_DIR / path.name).is_file()
            folder = str(path.parent)
            try:
                folder = "~/" + path.parent.relative_to(Path.home()).as_posix()
            except ValueError:
                pass
            items.append((path.name + ("  (már a listában)" if already else ""),
                          f"{size:.1f} MB  ·  {folder}", path, None))
        self.dialog = ListDialog(
            f"Talált zenék ({len(items)})", items, lambda path: self.add_songs([path]),
            "Nem találtam zenét. Dugj be egy USB-t, vagy tedd a fájlt a "
            "Letöltések / Zene mappába.", width=560)

    def handle_browser_key(self, event):
        files = self.visible_files()
        if self.browser_searching:
            if event.key in (pygame.K_RETURN, pygame.K_KP_ENTER, pygame.K_DOWN):
                self.browser_searching = False
            elif event.key == pygame.K_ESCAPE:
                self.browser_searching = False
                self.browser_filter = ""
            elif event.key == pygame.K_BACKSPACE:
                self.browser_filter = self.browser_filter[:-1]
            self.browser_cursor = 0
            return
        if event.key == pygame.K_ESCAPE:
            if self.browser_filter:
                self.browser_filter = ""
                self.browser_cursor = 0
            else:
                self.running = False
        elif event.key in (pygame.K_SLASH, pygame.K_KP_DIVIDE) or (
                event.key == pygame.K_f and event.mod & pygame.KMOD_CTRL):
            self.browser_searching = True
            self.browser_filter = ""
        elif event.key in (pygame.K_r, pygame.K_F5):
            self.rescan()
            self.set_status("Zenelista frissítve")
        elif event.key == pygame.K_UP and files:
            self.browser_cursor = (self.browser_cursor - 1) % len(files)
        elif event.key == pygame.K_DOWN and files:
            self.browser_cursor = (self.browser_cursor + 1) % len(files)
        elif event.key == pygame.K_PAGEUP and files:
            self.browser_cursor = max(0, self.browser_cursor - 8)
        elif event.key == pygame.K_PAGEDOWN and files:
            self.browser_cursor = min(len(files) - 1, self.browser_cursor + 8)
        elif event.key == pygame.K_HOME:
            self.browser_cursor = 0
        elif event.key == pygame.K_END and files:
            self.browser_cursor = len(files) - 1
        elif event.key in (pygame.K_RETURN, pygame.K_KP_ENTER) and files:
            self.open_song(files[self.browser_cursor])
        elif event.key in (pygame.K_n, pygame.K_INSERT, pygame.K_PLUS,
                           pygame.K_KP_PLUS, pygame.K_EQUALS):
            self.open_add_song_dialog()
        elif event.key == pygame.K_F3 and files:
            self.open_cover_dialog(files[self.browser_cursor])
        elif event.key == pygame.K_F1:
            self.toggle_help()

    def browser_row_rects(self):
        files = self.visible_files()
        visible = 9
        if self.browser_cursor < self.browser_scroll:
            self.browser_scroll = self.browser_cursor
        if self.browser_cursor >= self.browser_scroll + visible:
            self.browser_scroll = self.browser_cursor - visible + 1
        self.browser_scroll = int(clamp(self.browser_scroll, 0,
                                        max(0, len(files) - visible)))
        rows = []
        for row, index in enumerate(range(self.browser_scroll,
                                          min(len(files), self.browser_scroll + visible))):
            rows.append((index, pygame.Rect(10, 74 + row * 40, 384, 37)))
        return rows

    def handle_browser_mouse(self, event):
        files = self.visible_files()
        if event.type == pygame.MOUSEWHEEL and files:
            self.browser_cursor = int(clamp(self.browser_cursor - event.y, 0,
                                            len(files) - 1))
            return
        if event.type != pygame.MOUSEBUTTONDOWN or event.button != 1:
            return
        for index, rect in self.browser_row_rects():
            if rect.collidepoint(event.pos):
                now = pygame.time.get_ticks()
                double = (self._last_click[1] == ("song", index)
                          and now - self._last_click[0] < 420)
                self.browser_cursor = index
                self._last_click = (now, ("song", index))
                if double:
                    self.open_song(files[index])
                return
        if self._add_song_rect.collidepoint(event.pos):
            self.open_add_song_dialog()
            return
        if hasattr(self, "_browser_cover_rect") and files \
                and self._browser_cover_rect.collidepoint(event.pos):
            self.open_cover_dialog(files[self.browser_cursor])

    # -- open / close ----------------------------------------------------------------
    def open_song(self, path):
        path = Path(path)
        try:
            document = ChartDocument(path)
            self.transport.load(path)
        except (OSError, ValueError, json.JSONDecodeError, pygame.error) as exc:
            self.set_status(f"Nem tölthető be: {exc}", 6.0, "error")
            return
        self.song_token += 1
        self._reset_song_state()
        if self.transport.duration_ms > 0:
            document.duration_ms = self.transport.duration_ms
        self.document, self.mode = document, "editor"
        self.guitar_stem_path = existing_guitar_stem(document.audio_path)
        self.held_notes.clear()
        self.set_status("Chart betöltve" if document.chart_path.is_file()
                        else "Új chart - a tempót a háttérben felismerem", 4.0)
        self._start_song_background_jobs(new_chart=not document.chart_path.is_file())
        self.apply_playback()  # compressed songs get an exact-seek WAV copy
        if document.has_newer_autosave():
            self.offer_autosave_restore()

    def _start_song_background_jobs(self, new_chart=False):
        document = self.document
        master = document.audio_path
        guitar = self.guitar_stem_path

        def envelope_job(path):
            def run(job):
                if analysis.HAVE_NUMPY:
                    return analysis.waveform_envelope(path)
                samples = decode_audio_mono_pcm(path)
                return analysis.python_envelope(samples, AUTO_SAMPLE_RATE)
            return run

        def store_master(result):
            self.master_envelope = result

        def store_guitar(result):
            self.guitar_envelope = result

        self.start_job("Hullámforma", envelope_job(master), store_master,
                       modal=False)
        if guitar is not None:
            self.start_job("Gitár hullámforma", envelope_job(guitar), store_guitar,
                           modal=False)
        if guitar is not None:
            notes = load_basic_pitch_notes(master, guitar)
            if notes is not None:  # cheap: an earlier AI run's cached JSON
                self.analysis_cache["ai"] = analysis.analysis_from_note_events(
                    notes, probe_duration_ms(guitar), guitar)
        if analysis.HAVE_NUMPY and guitar is not None:
            def analyze(job):
                return analysis.analyze_guitar_audio(guitar, cancel=job.cancel_event)
            self.start_job("Gitár-elemzés", analyze,
                           lambda result: self._store_analysis("guitar", result),
                           modal=False)
        if analysis.HAVE_NUMPY and new_chart:
            backing = existing_backing_stem(master) or master

            def tempo(job):
                return analysis.estimate_tempo(analysis.decode_audio(backing),
                                               cancel=job.cancel_event)

            def apply(result):
                doc = self.document
                if doc is None or doc.notes or not self._grid_is_default():
                    return
                self._apply_tempo_estimate(result, tracked=None, requantize=False)
                self.set_status(self._tempo_summary(result, applied=True), 6.0)
            self.start_job("Tempófelismerés", tempo, apply, modal=False)

    def _store_analysis(self, source, result):
        self.analysis_cache[source] = result
        if source == "guitar" and result is not None and result.band_energy:
            self.guitar_heatmap = result.band_energy
            self.guitar_heatmap_hop_ms = result.band_hop_ms
            self.guitar_heatmap_duration_ms = result.duration_ms

    def offer_autosave_restore(self):
        document = self.document
        stamp = time.strftime("%Y-%m-%d %H:%M",
                              time.localtime(document.autosave_path.stat().st_mtime))

        def restore(_dialog):
            try:
                document.load(document.autosave_path)
                document.mark_dirty()
                self.set_status("Automatikus mentés visszaállítva - Ctrl+S menti", 5.0)
            except (OSError, ValueError) as exc:
                self.set_status(f"Nem állítható vissza: {exc}", 5.0, "error")
            self.dialog.close() if self.dialog else None

        def drop(_dialog):
            document.discard_autosave()
            self.dialog.close() if self.dialog else None

        self.dialog = OptionDialog("Nem mentett munka", [
            Row("info", f"Automatikus mentés: {stamp}"),
            Row("action", "Visszaállítás", action=restore),
            Row("action", "Eldobás", action=drop),
        ], width=380)

    def close_song(self):
        self.transport.stop()
        for job in self.passive_jobs:
            job.cancel()
        self.song_token += 1
        self.document, self.mode = None, "browser"
        self.held_notes.clear()
        self._reset_song_state()
        self.rescan()

    def request_close_song(self):
        if self.document is not None and self.document.dirty:
            now = time.monotonic()
            if now > self.leave_confirm_until:
                self.leave_confirm_until = now + 2.0
                self.set_status("NINCS MENTVE - Esc újra: eldobás", 2.0, "warn")
                return
            self.document.discard_autosave()
        self.close_song()

    def request_quit(self):
        if self.document is None or not self.document.dirty:
            self.running = False
            return

        def save_and_quit(_dialog):
            if self.save_document():
                self.running = False
            self.dialog.close() if self.dialog else None

        def quit_now(_dialog):
            self.running = False
            self.dialog.close() if self.dialog else None

        self.dialog = OptionDialog("Kilépés", [
            Row("info", "A chart nincs elmentve."),
            Row("action", "Mentés és kilépés", action=save_and_quit),
            Row("action", "Kilépés mentés nélkül", action=quit_now),
            Row("action", "Mégse", action=lambda dialog: dialog.close()),
        ], width=360)

    def save_document(self):
        document = self.document
        if document is None:
            return False
        try:
            document.save()
        except OSError as exc:
            self.set_status(f"Mentési hiba: {exc}", 6.0, "error")
            return False
        self.set_status(f"Mentve: {document.chart_path.name} - ez lett a játék "
                        "aktív chartja", 4.0, "good")
        return True

    # -- playback ----------------------------------------------------------------------
    def cursor_ms(self):
        return self.transport.current_ms()

    def toggle_play(self):
        if self.document is None:
            return
        ok, message = self.transport.toggle()
        self._last_tick_ms = self.cursor_ms()
        if not ok:
            self.set_status(f"Hiba: {message}", 4.0, "error")

    def seek(self, milliseconds):
        self.transport.seek(milliseconds)
        self._last_tick_ms = self.cursor_ms()

    def _playback_base(self):
        if self.auditioning_guitar and self.guitar_stem_path is not None:
            return self.guitar_stem_path
        return self.document.audio_path

    def apply_playback(self, reload=False):
        """Point the transport at master/guitar at the current speed."""
        base = self._playback_base()
        cache = getattr(self, "_speed_cache", {})
        if self.speed == 1.0:
            target = base
            if base.suffix.lower() != ".wav":
                decoded = cache.get((str(base), 1.0))
                if decoded is not None:
                    target = decoded
                else:
                    self._decode_for_seeking(base)
        else:
            target = cache.get((str(base), self.speed))
            if target is None:
                self._render_speed(base, self.speed)
                return
        if reload or self.transport.playback_path != target \
                or self.transport.speed != self.speed:
            try:
                self.transport.set_source(target, self.speed)
            except pygame.error as exc:
                self.set_status(f"Lejátszási hiba: {exc}", 5.0, "error")

    def _decode_for_seeking(self, base):
        """Background WAV copy of a compressed song, for exact pause/resume."""
        if getattr(self, "_decoding", None) == base:
            return
        self._decoding = base

        def run(job):
            job.report(None, "MP3/OGG kicsomagolása WAV-ba, hogy a lejátszás "
                             "pontosan oda ugorjon, ahol megállsz (csak egyszer)...")
            return render_speed_variant(base, 1.0, job.cancel_event)

        def done(path):
            self._decoding = None
            if not hasattr(self, "_speed_cache"):
                self._speed_cache = {}
            self._speed_cache[(str(base), 1.0)] = path
            if self.document is not None:
                self.apply_playback()

        def failed(error):
            self._decoding = None
            self.set_status(f"A WAV-másolat nem készült el ({error}); MP3-ban az "
                            "ugrás pontatlan lehet", 8.0, "warn")
        # Modal on purpose: playing the MP3 before this finishes would seek
        # inaccurately (SDL_mixer estimates MP3 positions; embedded cover art
        # and VBR make that estimate 0.5-1 s off).
        self.start_job("Zene előkészítése", run, done, failed)

    def _render_speed(self, base, speed):
        def run(job):
            job.report(None, f"{int(speed * 100)}%-os változat készítése...")
            return render_speed_variant(base, speed, job.cancel_event)

        def done(path):
            if not hasattr(self, "_speed_cache"):
                self._speed_cache = {}
            self._speed_cache[(str(base), speed)] = path
            self.apply_playback()
            self.set_status(f"Lejátszás {int(speed * 100)}% sebességgel "
                            "(a hangmagasság nem változik)", 4.0)

        def failed(error):
            self.speed = 1.0
            self.set_status(f"Lassítás nem elérhető: {error}", 5.0, "error")
        self.start_job("Lassítás", run, done, failed)

    def cycle_speed(self):
        if self.document is None:
            return
        index = SPEED_OPTIONS.index(self.speed) if self.speed in SPEED_OPTIONS else 0
        self.speed = SPEED_OPTIONS[(index + 1) % len(SPEED_OPTIONS)]
        self.apply_playback()
        if self.speed == 1.0:
            self.set_status("Lejátszás 100% sebességgel")

    def toggle_guitar_audition(self):
        """Switch playback between the master and the guitar stem."""
        if self.document is None:
            return
        if self.guitar_stem_path is None or not self.guitar_stem_path.is_file():
            self.set_status("Még nincs guitar stem; előbb futtasd az AUTO-t (F)", 4.0,
                            "warn")
            return
        self.auditioning_guitar = not self.auditioning_guitar
        self.apply_playback()
        self.set_status("Lejátszás: CSAK GITÁR STEM" if self.auditioning_guitar
                        else "Lejátszás: EREDETI MASTER", 3.0)

    def toggle_metronome(self):
        self.metronome = not self.metronome
        self.set_status(f"Metronóm {'BE' if self.metronome else 'KI'}")

    def toggle_clap(self):
        self.clap = not self.clap
        self.set_status(f"Csattanás a note-okon {'BE' if self.clap else 'KI'}")

    def toggle_loop(self):
        if self.loop is None:
            self.set_loop_from_selection()
            return
        self.loop_enabled = not self.loop_enabled
        self.set_status(f"Loop {'BE' if self.loop_enabled else 'KI'}: "
                        f"{format_time(self.loop[0])} - {format_time(self.loop[1])}")

    def set_loop_from_selection(self):
        document = self.document
        if document is None:
            return
        notes = document.selected_notes()
        grid = document.grid()
        if notes:
            start = min(note["time_ms"] for note in notes)
            end = max(note["time_ms"] + note["duration_ms"] for note in notes)
            start = grid.time_at(math.floor(grid.beat_position(start) + 1e-6))
            end = grid.time_at(math.ceil(grid.beat_position(end + 1) - 1e-6))
        else:
            bar = grid.beats_per_bar
            position = math.floor(grid.beat_position(self.cursor_ms()) / bar) * bar
            start, end = grid.time_at(position), grid.time_at(position + bar)
        if end - start < 200:
            end = start + 2000
        self.loop = (max(0.0, start), end)
        self.loop_enabled = True
        self.set_status(f"Loop: {format_time(self.loop[0])} - "
                        f"{format_time(self.loop[1])}  (L: ki/be)")

    # -- coordinates ------------------------------------------------------------------
    @property
    def playhead_x(self):
        return self.TIMELINE.x + self.TIMELINE.w * self.PLAYHEAD_RATIO

    def time_to_x(self, milliseconds, cursor=None):
        cursor = self.cursor_ms() if cursor is None else cursor
        return round(self.playhead_x + (milliseconds - cursor)
                     / self.view_span_ms * self.TIMELINE.w)

    def x_to_time(self, x, cursor=None):
        cursor = self.cursor_ms() if cursor is None else cursor
        return max(0.0, cursor + (x - self.playhead_x) / self.TIMELINE.w
                   * self.view_span_ms)

    def view_range(self, cursor=None):
        cursor = self.cursor_ms() if cursor is None else cursor
        before = self.view_span_ms * self.PLAYHEAD_RATIO
        return cursor - before, cursor + self.view_span_ms - before

    def y_to_lane(self, y):
        return int(clamp((y - self.TIMELINE.y) // (self.TIMELINE.h // 3), 0, 2))

    def lane_rect(self, lane):
        lane_h = self.TIMELINE.h // 3
        return pygame.Rect(self.TIMELINE.x, self.TIMELINE.y + lane * lane_h,
                           self.TIMELINE.w, lane_h)

    def note_rect(self, note, cursor=None):
        """Gem + sustain bounding box (gem is centred on the note time)."""
        lane = self.lane_rect(note["lane"])
        x = self.time_to_x(note["time_ms"], cursor)
        right = x + 8
        if note.get("duration_ms", 0) > 0:
            right = max(right, self.time_to_x(note["time_ms"] + note["duration_ms"],
                                              cursor))
        return pygame.Rect(x - 8, lane.y + 12, right - x + 8, lane.h - 24)

    def note_resize_handles(self, note):
        rect = self.note_rect(note)
        half = self.RESIZE_HANDLE_WIDTH // 2
        left = pygame.Rect(rect.left - half, rect.top - 2,
                           self.RESIZE_HANDLE_WIDTH, rect.h + 4)
        right = pygame.Rect(rect.right - half, rect.top - 2,
                            self.RESIZE_HANDLE_WIDTH, rect.h + 4)
        return left, right

    def resize_edge_at(self, note, position):
        left, right = self.note_resize_handles(note)
        hits = []
        if left.collidepoint(position):
            hits.append((abs(position[0] - left.centerx), "start"))
        if right.collidepoint(position):
            hits.append((abs(position[0] - right.centerx), "end"))
        return min(hits)[1] if hits else None

    def note_at(self, position):
        if self.document is None:
            return None
        start, end = self.view_range()
        hits = [note for note in self.document.notes
                if note["time_ms"] + note["duration_ms"] >= start - 200
                and note["time_ms"] <= end + 200
                and self.note_rect(note).inflate(6, 6).collidepoint(position)]
        mouse_time = self.x_to_time(position[0])
        return min(hits, key=lambda n: abs(n["time_ms"] - mouse_time)) \
            if hits else None

    def notes_in_rect(self, rect):
        return [note["_id"] for note in self.document.notes
                if self.note_rect(note).colliderect(rect)]

    def snapped_time(self, audio_time):
        document = self.document
        if not document.quantize_enabled:
            return audio_time
        return document.grid().quantize(audio_time, document.subdivision)

    # -- editing commands -------------------------------------------------------------
    def undo(self):
        if self.document is not None:
            self.set_status("Visszavonás" if self.document.undo()
                            else "Nincs mit visszavonni")

    def redo(self):
        if self.document is not None:
            self.set_status("Újra" if self.document.redo()
                            else "Nincs mit újra végrehajtani")

    def toggle_draw_mode(self):
        self.draw_mode = not self.draw_mode
        self.set_status("RAJZ mód: kattintás = új note, húzás = sustain"
                        if self.draw_mode else "KIJELÖLŐ mód")

    def toggle_help(self):
        self.show_help = not self.show_help

    def cycle_grid(self, direction=1):
        document = self.document
        values = [value for value, _label in GRID_OPTIONS]
        try:
            index = values.index(document.subdivision)
        except ValueError:
            index = 0
        document.checkpoint("grid")
        document.subdivision = values[(index + direction) % len(values)]
        document.mark_dirty()
        self.set_status(f"Rács: {document.grid_label}; R = újrakvantálás")

    def cycle_strength(self):
        document = self.document
        values = QUANTIZE_STRENGTHS
        index = min(range(len(values)),
                    key=lambda i: abs(values[i] - document.quantize_strength))
        document.checkpoint("strength")
        document.quantize_strength = values[(index + 1) % len(values)]
        document.mark_dirty()
        self.set_status(f"Kvantálás erőssége: {int(document.quantize_strength * 100)}%"
                        " (R = újrakvantálás)")

    def toggle_quantize(self):
        document = self.document
        document.checkpoint()
        document.quantize_enabled = not document.quantize_enabled
        document.mark_dirty()
        self.set_status("Automatikus kvantálás BE" if document.quantize_enabled
                        else "Automatikus kvantálás KI")

    def nudge_bpm(self, delta):
        document = self.document
        document.checkpoint("bpm")
        if document.beat_times_ms:
            document.beat_times_ms = None
            self.set_status("A követő ütemrács állandó BPM-re váltott", 3.0, "warn")
        document.bpm = clamp(document.bpm + delta, 20.0, 400.0)
        document.mark_dirty()
        self.set_status(f"BPM: {document.bpm:.1f}; R = újrakvantálás")

    def nudge_latency(self, delta):
        document = self.document
        document.checkpoint("latency")
        document.input_latency_ms += delta
        document.mark_dirty()
        self.set_status(f"Input késleltetés: {document.input_latency_ms:+d} ms "
                        "(R = újrakvantálás)")

    def set_beat_start(self):
        document = self.document
        document.checkpoint()
        if document.beat_times_ms:
            # Shift the whole tracked grid so a beat lands on the cursor.
            grid = document.grid()
            nearest = grid.time_at(round(grid.beat_position(self.cursor_ms())))
            shift = self.cursor_ms() - nearest
            document.beat_times_ms = [int(round(value + shift))
                                      for value in document.beat_times_ms]
        document.beat_offset_ms = int(round(self.cursor_ms()))
        document.mark_dirty()
        self.set_status(f"Ütemrács kezdete: {format_time(document.beat_offset_ms)}")

    def tap_tempo(self):
        document = self.document
        song_time = self.cursor_ms()
        if self.tap_times and song_time - self.tap_times[-1] > 2500:
            self.tap_times.clear()
        self.tap_times.append(song_time)
        self.tap_times = self.tap_times[-9:]
        if len(self.tap_times) == 1:
            document.checkpoint("tap")
            document.beat_times_ms = None
            document.beat_offset_ms = int(round(song_time))
            document.mark_dirty()
            self.set_status("Első ütem rögzítve; T minden negyedre")
            return
        intervals = [b - a for a, b in zip(self.tap_times, self.tap_times[1:])
                     if b > a]
        if intervals:
            document.checkpoint("tap")
            document.bpm = clamp(
                60_000.0 / statistics.median(intervals), 20.0, 400.0)
            document.mark_dirty()
            self.set_status(f"Tap tempo: {document.bpm:.1f} BPM")

    def requantize(self):
        self.document.requantize_all()
        self.set_status(f"{len(self.document.notes)} note újrakvantálva")

    def select_all(self):
        document = self.document
        document.selection = {note["_id"] for note in document.notes}
        self.set_status(f"{len(document.selection)} note kijelölve")

    def copy_selection(self, cut=False):
        clip = self.document.copy_selection()
        if clip is None:
            self.set_status("Nincs kijelölt note", 2.0, "warn")
            return
        self.clipboard = clip
        if cut:
            self.document.delete_selected()
        self.set_status(f"{len(clip)} note {'kivágva' if cut else 'másolva'} - "
                        "Ctrl+V a kurzorhoz illeszti")

    def paste(self):
        if not self.clipboard:
            self.set_status("A vágólap üres", 2.0, "warn")
            return
        ids = self.document.paste(self.clipboard, self.cursor_ms())
        self.set_status(f"{len(ids)} note beillesztve")

    def duplicate_selection(self):
        document = self.document
        notes = document.selected_notes()
        if not notes:
            self.set_status("Nincs kijelölt note", 2.0, "warn")
            return
        grid = document.grid()
        start = min(note["time_ms"] for note in notes)
        end = max(note["time_ms"] + note["duration_ms"] for note in notes)
        span = math.ceil(grid.beat_position(end + 1) - grid.beat_position(start) - 1e-6)
        target = grid.time_at(math.floor(grid.beat_position(start) + 1e-6)
                              + max(1, span))
        clip = document.copy_selection()
        ids = document.paste(clip, target)
        self.set_status(f"{len(ids)} note duplikálva {max(1, span)} ütemmel később")

    def mirror(self):
        count = self.document.mirror_selection()
        self.set_status(f"{count} note tükrözve" if count else "Nincs note")

    def select_adjacent_note(self, direction):
        document = self.document
        if not document.notes:
            return
        current = document.find_note(document.selected_id) if document.selected_id \
            else None
        reference = current["time_ms"] if current else self.cursor_ms()
        ordered = document.notes
        if direction > 0:
            target = next((note for note in ordered
                           if (note["time_ms"], note["lane"]) >
                           ((reference, current["lane"]) if current else (reference, 9))),
                          None)
        else:
            target = next((note for note in reversed(ordered)
                           if (note["time_ms"], note["lane"]) <
                           ((reference, current["lane"]) if current else (reference, -1))),
                          None)
        if target is not None:
            document.selected_id = target["_id"]
            self.seek(target["time_ms"])

    def jump_bar(self, direction):
        grid = self.document.grid()
        bar = grid.beats_per_bar
        position = grid.beat_position(self.cursor_ms()) / bar
        target = (math.floor(position + 1e-6) + 1 if direction > 0
                  else math.ceil(position - 1e-6) - 1)
        self.seek(max(0.0, grid.time_at(target * bar)))

    def jump_grid(self, direction):
        document = self.document
        self.seek(max(0.0, document.grid().step(self.cursor_ms(), document.subdivision,
                                                direction)))

    def add_marker(self):
        name = self.document.add_section(self.cursor_ms())
        self.set_status(f"Szakaszjelölő: {name} (Ctrl+K: átnevezés)")

    def rename_marker(self):
        document = self.document
        index = document.nearest_section(self.cursor_ms())
        if index is None:
            self.set_status("Nincs szakaszjelölő (K: új)", 2.0, "warn")
            return
        section = document.sections[index]

        def confirm(values):
            document.checkpoint()
            section["name"] = values["name"] or section["name"]
            document.mark_dirty()
        self.dialog = TextDialog("Szakasz neve", [("name", "Név", section["name"])],
                                 confirm, width=380)

    def delete_marker(self):
        document = self.document
        index = document.nearest_section(self.cursor_ms())
        if index is None:
            return
        document.checkpoint()
        removed = document.sections.pop(index)
        document.mark_dirty()
        self.set_status(f"Törölve: {removed['name']}")

    def jump_marker(self, direction):
        sections = self.document.sections
        now = self.cursor_ms()
        if direction > 0:
            target = next((item for item in sections if item["time_ms"] > now + 5), None)
        else:
            target = next((item for item in reversed(sections)
                           if item["time_ms"] < now - 5), None)
        if target is not None:
            self.seek(target["time_ms"])
            self.set_status(target["name"], 1.5)

    # -- derived data (cached by document revision) ------------------------------------
    def problems(self):
        document = self.document
        key = (document.revision, round(document.duration_ms))
        if self._problems_cache[0] != key:
            self._problems_cache = (key, analysis.validate_notes(
                document.notes, document.duration_ms))
        return self._problems_cache[1]

    def jump_next_problem(self):
        problems = self.problems()
        if not problems:
            self.set_status("Nincs chart-hiba", 2.0, "good")
            return
        now = self.cursor_ms()
        target = next((item for item in problems if item[0] > now + 5), problems[0])
        self.seek(target[0])
        note = next((note for note in self.document.notes
                     if note["time_ms"] == target[0]), None)
        if note is not None:
            self.document.selected_id = note["_id"]
        self.set_status(f"{target[1]} ({format_time(target[0])})", 4.0, "warn")

    def note_times(self):
        document = self.document
        if self._note_times_cache[0] != document.revision:
            self._note_times_cache = (document.revision,
                                      [(note["time_ms"], note["lane"])
                                       for note in document.notes])
        return self._note_times_cache[1]

    def thinned_ids(self):
        """Note ids the minigame keeps at the previewed difficulty."""
        if self.preview_difficulty is None:
            return None
        document = self.document
        key = (document.revision, self.preview_difficulty)
        if self._preview_cache[0] == key:
            return self._preview_cache[1]
        try:
            import harleycaster_solo as game
            rules = game.DIFFICULTY[self.preview_difficulty]
            source = [game.RhythmNote(note["time_ms"] / 1000.0, note["lane"],
                                      note["duration_ms"] / 1000.0)
                      for note in document.notes]
            holder = type("RulesHolder", (), {"rules": rules})()
            kept = game.HarleycasterSoloGame._thin_notes(holder, source)
            keys = {(round(note.at * 1000), note.lane) for note in kept}
            result = {note["_id"] for note in document.notes
                      if (note["time_ms"], note["lane"]) in keys}
        except Exception as exc:  # the game module is optional here
            self.set_status(f"Előnézet nem elérhető: {exc}", 4.0, "error")
            self.preview_difficulty = None
            result = None
        self._preview_cache = (key, result)
        return result

    def cycle_preview(self):
        order = [None, -3, -2, -1, 0, 1, 2, 3]
        index = order.index(self.preview_difficulty) \
            if self.preview_difficulty in order else 0
        self.preview_difficulty = order[(index + 1) % len(order)]
        if self.preview_difficulty is None:
            self.set_status("Nehézség-előnézet KI")
        else:
            kept = self.thinned_ids()
            if kept is not None:
                self.set_status(
                    f"Előnézet {GAME_DIFFICULTY_LABELS[self.preview_difficulty]}: "
                    f"{len(kept)}/{len(self.document.notes)} note marad a játékban", 4.0)

    def chart_stats(self):
        document = self.document
        if self._stats_cache[0] == document.revision:
            return self._stats_cache[1]
        times = [note["time_ms"] for note in document.notes]
        sustains = sum(1 for note in document.notes if note["duration_ms"] > 0)
        peak = 0
        start = 0
        for end, value in enumerate(times):
            while value - times[start] > 2000:
                start += 1
            peak = max(peak, end - start + 1)
        duration = max(1.0, (document.duration_ms or (times[-1] + 1000 if times else 1))
                       / 1000.0)
        lanes = [sum(1 for note in document.notes if note["lane"] == lane)
                 for lane in range(3)]
        stats = {"notes": len(times), "sustains": sustains, "nps": len(times) / duration,
                 "peak": peak / 2.0, "lanes": lanes}
        self._stats_cache = (document.revision, stats)
        return stats

    # -- tempo ------------------------------------------------------------------------------
    def _grid_is_default(self):
        document = self.document
        return (abs(document.bpm - 120.0) < 1e-6 and document.beat_offset_ms == 0
                and not document.beat_times_ms)

    @staticmethod
    def _tempo_summary(estimate, applied=False):
        prefix = "Tempó felismerve" if applied else "Tempó"
        if estimate.stable:
            return f"{prefix}: {estimate.bpm:.2f} BPM (állandó) - Ctrl+Z visszavonja"
        return (f"{prefix}: követő ütemrács {estimate.bpm_min:.0f}-"
                f"{estimate.bpm_max:.0f} BPM (élő felvétel) - Ctrl+Z visszavonja")

    def _apply_tempo_estimate(self, estimate, tracked=None, requantize=True,
                              checkpoint=True):
        use_tracked = (not estimate.stable) if tracked is None else tracked
        self.document.apply_tempo(
            estimate.bpm, estimate.beat_offset_ms,
            estimate.beat_times_ms if use_tracked else None,
            requantize=requantize and self.document.quantize_enabled,
            checkpoint=checkpoint)

    def run_tempo_detection(self):
        if not analysis.HAVE_NUMPY:
            self.set_status("A tempófelismeréshez NumPy kell: "
                            "python -m pip install numpy", 6.0, "error")
            return
        document = self.document
        source = existing_backing_stem(document.audio_path) or document.audio_path

        def run(job):
            job.report(0.02, "Audio dekódolása...")
            samples = analysis.decode_audio(source)
            return analysis.estimate_tempo(
                samples, cancel=job.cancel_event,
                progress=lambda value, message: job.report(value, message))
        self.start_job("Tempófelismerés", run, self.show_tempo_result_dialog)

    def show_tempo_result_dialog(self, estimate):
        tracked_label = (f"Követő ütemrács ({len(estimate.beat_times_ms)} ütés, "
                         f"{estimate.bpm_min:.0f}-{estimate.bpm_max:.0f} BPM)")
        constant_label = (f"Állandó {estimate.bpm:.2f} BPM "
                          f"(max. elcsúszás {estimate.max_drift_ms:.0f} ms)")
        recommended = "constant" if estimate.stable else "tracked"
        rows = [
            Row("info", "Ajánlott: " + ("állandó BPM (stúdiófelvétel, klikkre játszva)"
                                        if estimate.stable else
                                        "követő rács (a tempó ingadozik)")),
            Row("choice", "Rács", "grid", [("tracked", tracked_label),
                                           ("constant", constant_label)],
                recommended,
                hint="A követő rács ütésenként követi a zenekar tempóját, így a "
                     "kvantálás a dal végén is pontos marad."),
            Row("choice", "Note-ok újrakvantálása", "requantize",
                [(True, "Igen"), (False, "Nem")], True),
            Row("action", "Alkalmaz", action=lambda dialog: dialog.confirm()),
        ]

        def confirm(dialog):
            self._apply_tempo_estimate(estimate, dialog.value("grid") == "tracked",
                                       dialog.value("requantize"))
            self.set_status(self._tempo_summary(estimate), 5.0, "good")
        self.dialog = OptionDialog(
            "Tempó-térkép", rows, confirm,
            footer=f"Megbízhatóság: {int(estimate.confidence * 100)}%", width=500)

    def open_tempo_dialog(self):
        document = self.document
        if document is None:
            return
        self.transport.pause()
        if document.tracked_grid:
            grid = document.grid()
            beats = document.beat_times_ms
            intervals = [b - a for a, b in zip(beats, beats[1:])] or [500]
            description = (f"Követő rács: {len(beats)} ütés, "
                           f"{60000 / max(intervals):.0f}-{60000 / min(intervals):.0f} BPM"
                           f", most {grid.bpm_at(self.cursor_ms()):.1f}")
        else:
            description = f"Állandó rács: {document.bpm:.2f} BPM, kezdet " \
                          f"{format_time(document.beat_offset_ms)}"

        def detect(dialog):
            dialog.close()
            self.run_tempo_detection()

        def halve(dialog):
            row = dialog.row("bpm")
            row.value = clamp(row.value / 2.0, 20.0, 400.0)

        def double(dialog):
            row = dialog.row("bpm")
            row.value = clamp(row.value * 2.0, 20.0, 400.0)

        def beat_here(dialog):
            dialog.close()
            self.set_beat_start()

        def calibrate(dialog):
            dialog.close()
            self.start_calibration()

        rows = [
            Row("info", description),
            Row("action", "Automatikus tempó-térkép felismerése", action=detect),
            Row("number", "BPM", "bpm", value=round(document.bpm, 2), step=0.1,
                big_step=1.0, minimum=20.0, maximum=400.0, fmt="{:.2f}",
                hint="Kézi BPM-módosításnál a követő rács állandó rácsra vált."),
            Row("action", "BPM felezése", action=halve),
            Row("action", "BPM duplázása", action=double),
            Row("action", "Ütemrács kezdete = kurzor (B)", action=beat_here),
            Row("number", "Input késleltetés (ms)", "latency",
                value=document.input_latency_ms, step=1, big_step=10,
                minimum=-500, maximum=500, fmt="{:+.0f}",
                hint="Ennyivel később nyomod le a gombot, mint ahogy hallod. "
                     "A kalibrálás megméri."),
            Row("action", "Késleltetés kalibrálása metronómmal", action=calibrate),
            Row("choice", "Note-ok újrakvantálása", "requantize",
                [(True, "Igen"), (False, "Nem")], document.quantize_enabled),
            Row("action", "Alkalmaz", action=lambda dialog: dialog.confirm()),
        ]

        def confirm(dialog):
            bpm = dialog.value("bpm")
            latency = int(round(dialog.value("latency")))
            changed_bpm = abs(bpm - document.bpm) > 1e-6
            if not changed_bpm and latency == document.input_latency_ms \
                    and not dialog.value("requantize"):
                return
            document.checkpoint()
            if changed_bpm:
                document.bpm = bpm
                document.beat_times_ms = None
            document.input_latency_ms = latency
            if dialog.value("requantize"):
                document.requantize_all(checkpoint=False)
            document.mark_dirty()
            self.set_status(f"Tempó: {document.bpm:.2f} BPM, késleltetés "
                            f"{document.input_latency_ms:+d} ms", 4.0, "good")
        self.dialog = OptionDialog("Tempó és időzítés", rows, confirm, width=480)

    # -- latency calibration -----------------------------------------------------------------
    def start_calibration(self):
        if not self.sounds.get("beat"):
            self.set_status("Nincs hangkimenet a kalibráláshoz", 4.0, "error")
            return
        self.transport.pause()
        self.calibration = {"start": time.monotonic() + 1.2, "interval": 0.6,
                            "count": 20, "next": 0, "ticks": [], "taps": [],
                            "flash": 0.0}

    def update_calibration(self):
        state = self.calibration
        now = time.monotonic()
        while state["next"] < state["count"] and \
                now >= state["start"] + state["next"] * state["interval"]:
            self._play("bar" if state["next"] % 4 == 0 else "beat")
            state["ticks"].append(time.monotonic())
            state["flash"] = time.monotonic()
            state["next"] += 1
        if state["next"] >= state["count"] and now > state["ticks"][-1] + 0.9:
            self.finish_calibration()

    def finish_calibration(self):
        state, self.calibration = self.calibration, None
        ticks = state["ticks"][4:]
        offsets = []
        for tap in state["taps"]:
            if not ticks:
                break
            nearest = min(ticks, key=lambda tick: abs(tick - tap))
            if abs(tap - nearest) <= 0.3:
                offsets.append((tap - nearest) * 1000.0)
        if len(offsets) < 6:
            self.set_status("Túl kevés ütés a kalibráláshoz - próbáld újra (F6)",
                            5.0, "warn")
            return
        latency = int(round(statistics.median(offsets)))
        spread = statistics.pstdev(offsets)
        document = self.document
        document.checkpoint()
        document.input_latency_ms = latency
        document.mark_dirty()
        self.set_status(f"Mért késleltetés: {latency:+d} ms (szórás {spread:.0f} ms)"
                        " - R újrakvantál", 6.0, "good")

    def handle_calibration_event(self, event):
        if event.type == pygame.KEYDOWN:
            if event.key == pygame.K_ESCAPE:
                self.calibration = None
                self.set_status("Kalibrálás megszakítva")
            elif event.key in LANE_KEYS or event.key in (pygame.K_SPACE,
                                                          pygame.K_RETURN):
                self.calibration["taps"].append(time.monotonic())
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            self.calibration["taps"].append(time.monotonic())

    # -- autochart ---------------------------------------------------------------------------
    def open_autochart_dialog(self, replace=False):
        """One-click wizard: picks tools, tempo, density and lanes itself."""
        document = self.document
        if document is None:
            return
        if replace:
            self.open_autochart_advanced(replace=True)
            return
        self.transport.pause()
        has_stem = self.guitar_stem_path is not None
        has_demucs = has_stem or find_demucs_command() is not None
        has_ai = find_basic_pitch_python() is not None
        engines = []
        if has_demucs:
            engines.append("Demucs gitár stem")
        if has_ai and has_demucs:
            engines.append("Basic Pitch AI")
        if analysis.HAVE_NUMPY:
            engines.append("DSP onset")
        if not engines or engines == ["Demucs gitár stem"]:
            engines.append("hőtérkép")
        lines = [Row("info", "Mindent magától választ, egy kattintás:"),
                 Row("info", "  " + " + ".join(engines)),
                 Row("info", "  tempó-térkép, hangmagasság-sávok, sustainek,"),
                 Row("info", "  a legsűrűbb még kényelmesen játszható szint")]
        if document.notes:
            lines.append(Row("info", f"A meglévő {len(document.notes)} note helyére "
                                     "kerül (Ctrl+Z visszahozza)."))
        tips = []
        if not has_demucs or not has_ai:
            tips.append("Pontosabb lesz: .\\venv\\Scripts\\python.exe "
                        "tools\\setup_basic_pitch.py")
        if not analysis.HAVE_NUMPY:
            tips.append("NumPy nélkül nincs tempó-térkép: pip install numpy")

        def start(dialog):
            dialog.close()
            self.run_autochart_options({
                "source": "best", "density": "auto", "lanes": "contour",
                "sensitivity": 1, "sustains": True, "region": "all",
                "mode": "replace", "tempo": "auto"})

        def advanced(dialog):
            dialog.close()
            self.open_autochart_advanced()

        self.dialog = OptionDialog("Automatikus chart - varázsló", lines + [
            Row("action", "Mehet!", action=start),
            Row("action", "Részletes beállítások...", action=advanced),
            Row("action", "Mégse", action=lambda dialog: dialog.close()),
        ], footer=" ".join(tips) or None, width=480)
        self.dialog.cursor = len(lines)

    def open_autochart_advanced(self, replace=False):
        document = self.document
        if document is None:
            return
        self.transport.pause()
        regions = [("all", "Egész dal")]
        if self.loop is not None:
            regions.append(("loop", "Loop szakasz"))
        if document.selection:
            regions.append(("selection", "Kijelölés tartománya"))
        regions += [("cursor", "Kurzortól a végéig"), ("view", "Látható rész")]
        has_stem = self.guitar_stem_path is not None
        has_ai = find_basic_pitch_python() is not None
        missing_demucs = (not has_stem and find_demucs_command() is None)
        rows = [
            Row("choice", "Forrás", "source",
                [("ai", "Basic Pitch AI hangjegyek" + ("" if has_ai
                                                       else " (nincs telepítve)")),
                 ("guitar", "Gitár stem, gyors DSP"
                  + ("" if has_stem else " (Demucs fut)")),
                 ("mix", "Teljes mix, gyors DSP")],
                "ai" if has_ai else "guitar",
                hint="Basic Pitch: a Spotify neurális hangjegy-felismerője a gitár "
                     "stemen (pontosabb hangok és hosszok, ~20-40 mp). DSP: gyors "
                     "jelfeldolgozás. Teljes mix: a dobokra is reagál."),
            Row("choice", "Sűrűség", "density",
                [(name, analysis.DENSITY_LABELS[name])
                 for name in analysis.DENSITY_ORDER], "hard",
                hint="Guitar Hero-szerű ritkítás: az erős és ütemre eső "
                     "pengetések maradnak meg."),
            Row("choice", "Sávkiosztás", "lanes",
                [(name, analysis.LANE_MODE_LABELS[name])
                 for name in analysis.LANE_MODES], "contour",
                hint="Kontúr: mélyebb hang balra, magasabb jobbra, ismételt hang "
                     "ugyanott. Minta: ütemhez kötött, könnyen tanulható."),
            Row("choice", "Érzékenység", "sensitivity",
                [(key, label) for key, label in analysis.SENSITIVITY_LABELS.items()], 1,
                hint="Magasabb érzékenység halkabb pengetéseket is felvesz "
                     "(csak ha a rácsra esnek)."),
            Row("choice", "Sustain", "sustains", [(True, "Be"), (False, "Ki")], True),
            Row("choice", "Tartomány", "region", regions,
                "selection" if document.selection else "all"),
            Row("choice", "Meglévő note-ok", "mode",
                [("add", "Megmaradnak (hozzáadás)"), ("replace", "Csere a tartományban")],
                "replace" if replace else "add"),
            Row("choice", "Tempó-térkép előtte", "tempo",
                [("auto", "Ha még nincs beállítva"), ("always", "Mindig újra"),
                 ("never", "Nem")], "auto",
                enabled=analysis.HAVE_NUMPY),
            Row("action", "Generálás", action=lambda dialog: dialog.confirm()),
        ]
        estimate_cache = {}

        def footer(dialog):
            source = dialog.value("source")
            if source == "ai" and not has_ai:
                return BASIC_PITCH_SETUP_HINT
            if source in ("ai", "guitar") and missing_demucs:
                return (DEMUCS_SETUP_HINT + " - vagy válaszd a 'Teljes mix' forrást "
                        "(dobokra is reagál).")
            if not analysis.HAVE_NUMPY and source != "ai":
                return ("NumPy nélkül a régi hőtérképes módszer fut. Pontosabb: "
                        "python -m pip install numpy")
            result = self.analysis_cache.get(source)
            if result is None:
                if source == "ai":
                    return ("Az AI felismerés a Generálás után fut (kb. 20-40 mp, "
                            "első alkalommal a Demucs is). Utána már cache-ből jön.")
                return "Az elemzés a Generálás után fut (első alkalommal Demucs is)."
            retempo = dialog.value("tempo") == "always" or (
                dialog.value("tempo") == "auto" and self._grid_is_default())
            key = tuple(row.value for row in dialog.rows if row.key) + (document.revision,)
            if key not in estimate_cache:
                region = self._autochart_region(dialog.value("region"))
                events = analysis.build_chart_events(
                    result, document.grid(), dialog.value("density"),
                    dialog.value("lanes"), dialog.value("sustains"),
                    dialog.value("sensitivity"), *(region or (None, None)))
                sustains = sum(1 for event in events if event["duration_ms"] > 0)
                span = ((region[1] - region[0]) if region else result.duration_ms) / 1000
                estimate_cache[key] = (f"Várhatóan {len(events)} note ({sustains} sustain), "
                                       f"{len(events) / max(1.0, span):.1f} note/mp")
            suffix = " - a tempó-térkép után kicsit változhat" if retempo else ""
            return estimate_cache[key] + suffix

        self.dialog = OptionDialog("Automatikus chart", rows,
                                   lambda dialog: self.run_autochart(dialog),
                                   footer=footer, width=500)

    def _autochart_region(self, name):
        document = self.document
        if name == "loop" and self.loop is not None:
            return self.loop
        if name == "selection" and document.selection:
            notes = document.selected_notes()
            return (min(note["time_ms"] for note in notes) - 1,
                    max(note["time_ms"] + note["duration_ms"] for note in notes) + 1)
        if name == "cursor":
            return (self.cursor_ms(), document.duration_ms or 10 ** 9)
        if name == "view":
            return self.view_range()
        return None

    def run_autochart(self, dialog):
        self.run_autochart_options({row.key: row.value for row in dialog.rows
                                    if row.key})

    def run_autochart_options(self, options):
        document = self.document
        region = self._autochart_region(options["region"])
        tempo_mode = options.get("tempo", "never") if analysis.HAVE_NUMPY else "never"
        want_tempo = tempo_mode == "always" or (tempo_mode == "auto"
                                                and self._grid_is_default())
        audio_path = document.audio_path
        cached = self.analysis_cache.get(options["source"])

        def run(job):
            result = {"tempo": None, "analysis": cached, "stem": None,
                      "legacy": None, "engines": [], "notes": []}
            source_path = audio_path
            wants_stem = options["source"] in ("guitar", "ai") or (
                options["source"] == "best"
                and (self.guitar_stem_path is not None
                     or find_demucs_command() is not None))
            if wants_stem:
                job.report(None, "AI guitar stem (első alkalommal pár perc)...")

                def hook(elapsed, fraction, line):
                    message = f"Demucs: {elapsed:.0f} mp"
                    if fraction is not None:
                        message += f" - {fraction * 100:.0f}%"
                    job.report(fraction, message)
                try:
                    source_path, _backing = ensure_playback_stems(
                        audio_path, progress_hook=hook, cancel_event=job.cancel_event)
                    result["stem"] = source_path
                except RuntimeError as exc:
                    if options["source"] != "best" or isinstance(exc, StemCancelled):
                        raise
                    result["notes"].append("Demucs hiba, a teljes mixből")
                if cached is not None and Path(cached.source_path) != source_path:
                    result["analysis"] = None
            elif options["source"] == "best":
                result["notes"].append("nincs Demucs, a teljes mixből")
            if want_tempo:
                job.report(0.05, "Tempó-térkép...")
                backing = existing_backing_stem(audio_path) or audio_path
                try:
                    result["tempo"] = analysis.estimate_tempo(
                        analysis.decode_audio(backing), cancel=job.cancel_event)
                except RuntimeError as exc:
                    # No steady pulse (intro, rubato): keep the current grid.
                    if isinstance(exc, (StemCancelled, analysis.AnalysisCancelled)):
                        raise
                    result["notes"].append("a tempó nem ismerhető fel, a rács marad")
            if options["source"] == "best" and result["analysis"] is None:
                primary = secondary = None
                if result["stem"] is not None and find_basic_pitch_python() is not None:
                    job.progress = None
                    job.report(None, "Basic Pitch hangjegy-felismerés...")
                    try:
                        notes = run_basic_pitch(
                            audio_path, source_path,
                            lambda elapsed, _f, line: job.report(
                                None, f"Basic Pitch: {elapsed:.0f} mp"),
                            job.cancel_event)
                        primary = analysis.analysis_from_note_events(
                            notes, probe_duration_ms(source_path), source_path)
                        result["engines"].append("Basic Pitch")
                    except RuntimeError as exc:
                        if isinstance(exc, StemCancelled):
                            raise
                        result["notes"].append("Basic Pitch hiba")
                if analysis.HAVE_NUMPY:
                    secondary = analysis.analyze_guitar_audio(
                        source_path, cancel=job.cancel_event,
                        progress=lambda value, message: job.report(value, message))
                    result["engines"].append("DSP onset")
                if primary is not None or secondary is not None:
                    result["analysis"] = analysis.merge_analyses(
                        primary, secondary, secondary_keep=1.0)
            if options["source"] == "best" and result["analysis"] is not None:
                return result
            if options["source"] == "ai":
                if result["analysis"] is None:
                    job.progress = None   # no percentage: indeterminate bar
                    job.report(None, "Basic Pitch hangjegy-felismerés...")

                    def ai_hook(elapsed, _fraction, line):
                        job.report(None, f"Basic Pitch: {elapsed:.0f} mp - {line}"
                                   if line else f"Basic Pitch: {elapsed:.0f} mp")
                    notes = run_basic_pitch(audio_path, source_path, ai_hook,
                                            job.cancel_event)
                    result["analysis"] = analysis.analysis_from_note_events(
                        notes, probe_duration_ms(source_path), source_path)
            elif analysis.HAVE_NUMPY:
                if result["analysis"] is None:
                    result["analysis"] = analysis.analyze_guitar_audio(
                        source_path, cancel=job.cancel_event,
                        progress=lambda value, message: job.report(value, message))
            else:
                job.report(None, "Hőtérképes elemzés (NumPy nélkül)...")
                samples = decode_audio_mono_pcm(source_path)
                duration_ms = len(samples) * 1000.0 / AUTO_SAMPLE_RATE
                heatmap = build_guitar_heatmap(source_path, duration_ms)
                activity = build_activity_envelope(samples, len(heatmap))
                candidates = candidates_from_guitar_heatmap(
                    heatmap, duration_ms, min_gap_ms=90, activity=activity)
                result["legacy"] = (heatmap, activity, duration_ms, candidates)
            return result

        def done(result):
            self.apply_autochart(result, options, region)

        def failed(error):
            hint = (" - vagy a 'Teljes mix' forrás"
                    if "Demucs" in str(error) else "")
            if "Basic Pitch" in str(error) and "nincs" not in str(error):
                hint = " - a gyors DSP forrás közben is működik"
            self.set_status(f"Auto chart hiba: {error}{hint}", 9.0, "error")
        self.start_job("Automatikus chart", run, done, failed)

    def apply_autochart(self, result, options, region):
        document = self.document
        if document is None:
            return
        if result["stem"] is not None:
            self.guitar_stem_path = result["stem"]
        document.checkpoint()
        tempo_note = ""
        if result["tempo"] is not None:
            self._apply_tempo_estimate(result["tempo"], requantize=True,
                                       checkpoint=False)
            tempo_note = " + tempó-térkép"
        grid = document.grid()
        if result["analysis"] is not None and options["density"] == "auto":
            density, _events = analysis.choose_density(
                result["analysis"], grid, sensitivity=options["sensitivity"])
            options = dict(options, density=density)
        if result["analysis"] is not None:
            self._store_analysis(options["source"], result["analysis"])
            events = analysis.build_chart_events(
                result["analysis"], grid, options["density"], options["lanes"],
                options["sustains"], options["sensitivity"], *(region or (None, None)))
            if options["source"] == "best":
                method = " + ".join(result.get("engines") or ["DSP"])
                method += f", {options['density'].upper()} sűrűség"
            else:
                method = ("Basic Pitch AI" if options["source"] == "ai"
                          else "onset + hangmagasság")
        else:
            heatmap, activity, duration_ms, candidates = result["legacy"]
            self.guitar_heatmap = heatmap
            self.guitar_heatmap_hop_ms = duration_ms / max(1, len(heatmap))
            self.guitar_heatmap_duration_ms = duration_ms
            self.guitar_activity = activity
            events = [{"time_ms": time_ms, "lane": lane, "strength": 1.0}
                      for time_ms, lane in candidates
                      if region is None or region[0] <= time_ms <= region[1]]
            density = "hard" if options["density"] == "auto" else options["density"]
            events = analysis.reduce_events(events, grid, density)
            method = "hőtérkép"
        added = document.add_generated_notes(
            events, replace=options["mode"] == "replace", region=region,
            checkpoint=False)
        if options["source"] in ("guitar", "ai", "best") \
                and self.guitar_envelope is None \
                and self.guitar_stem_path is not None:
            stem = self.guitar_stem_path

            def envelope(job):
                return analysis.waveform_envelope(stem) if analysis.HAVE_NUMPY \
                    else analysis.python_envelope(decode_audio_mono_pcm(stem),
                                                  AUTO_SAMPLE_RATE)
            self.start_job("Gitár hullámforma", envelope,
                           lambda value: setattr(self, "guitar_envelope", value),
                           modal=False)
        action = "cserélve" if options["mode"] == "replace" else "hozzáadva"
        if result.get("notes"):
            method += "; " + ", ".join(result["notes"])
        self.set_status(f"Auto chart: {added} note {action} ({method}{tempo_note}) - "
                        "Ctrl+Z visszavonja", 6.0, "good")

    # backwards compatible entry point (old F key behaviour)
    def auto_generate_chart(self, replace=False):
        self.open_autochart_dialog(replace)

    # -- cover / info ------------------------------------------------------------------------
    def open_cover_dialog(self, audio_path=None):
        document = self.document if audio_path is None else None
        if audio_path is None:
            if self.document is None:
                return
            audio_path = self.document.audio_path
        audio_path = Path(audio_path)
        self.transport.pause()

        def apply(source):
            self.apply_cover(source, audio_path, document)

        def browse(dialog):
            dialog.close()
            path = self._native_file_dialog()
            if path:
                apply(Path(path))

        def embedded(dialog):
            dialog.close()
            try:
                target = extract_embedded_cover(audio_path)
                self.apply_cover(target, audio_path, document, already_saved=True)
            except (RuntimeError, OSError, pygame.error) as exc:
                self.set_status(str(exc), 5.0, "error")

        def pick(dialog):
            dialog.close()
            items = []
            for path in list_cover_images(limit=60):
                try:
                    relative = path.relative_to(SONGS_DIR)
                except ValueError:
                    relative = path
                items.append((path.name, str(relative.parent), path,
                              self.thumbnail(path, 32)))
            self.dialog = ListDialog("Kép a Songs mappából", items, apply,
                                     "Nincs kép a Songs mappában - másolj be egy "
                                     "jpg/png fájlt, vagy húzd az ablakra.")

        def remove(dialog):
            dialog.close()
            target = cover_path_for(audio_path)
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            self._set_document_cover(document, audio_path, None)
            self.set_status("Borító törölve")

        current = find_existing_cover(audio_path,
                                      document.cover if document else None)
        rows = [
            Row("info", f"Jelenlegi: {current.name if current else 'nincs'}"),
            Row("action", "Kép tallózása... (PC)", action=browse,
                enabled=not self.fullscreen),
            Row("action", "Kép a Songs mappából", action=pick),
            Row("action", "Beágyazott borító a zenefájlból", action=embedded),
            Row("action", "Borító törlése", action=remove, enabled=current is not None),
        ]
        self.dialog = OptionDialog("Borító", rows, footer=(
            "Tipp: egy képfájlt az ablakra húzva is beállíthatsz. A borító "
            f"{COVER_SIZE}x{COVER_SIZE} PNG-ként a zene mellé kerül."), width=430)

    def _native_file_dialog(self, title="Borítókép kiválasztása", filetypes=None,
                            multiple=False):
        try:
            import tkinter
            from tkinter import filedialog
        except ImportError:
            self.set_status("Nincs tkinter - használd a Songs mappát vagy a "
                            "fogd-és-vidd módszert", 5.0, "warn")
            return None
        try:
            root = tkinter.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            filetypes = filetypes or [
                ("Képek", "*.png *.jpg *.jpeg *.webp *.bmp *.gif"),
                ("Minden fájl", "*.*")]
            if multiple:
                result = list(filedialog.askopenfilenames(title=title,
                                                          filetypes=filetypes))
            else:
                result = filedialog.askopenfilename(title=title, filetypes=filetypes)
            root.destroy()
            return result or None
        except Exception as exc:  # tkinter.TclError without a desktop
            self.set_status(f"Fájlválasztó nem nyitható: {exc}", 5.0, "warn")
            return None

    def apply_cover(self, source, audio_path, document=None, already_saved=False):
        try:
            target = source if already_saved else save_cover_image(source, audio_path)
        except (pygame.error, OSError, ValueError) as exc:
            self.set_status(f"A kép nem tölthető be: {exc}", 5.0, "error")
            return
        self._set_document_cover(document, audio_path, target.name)
        self.thumbnails.clear()
        self._cover_thumb = (None, None)
        self.set_status(f"Borító beállítva: {target.name}", 4.0, "good")

    def _set_document_cover(self, document, audio_path, name):
        if document is not None:
            document.checkpoint()
            document.cover = name
            document.mark_dirty()
            return
        chart = Path(audio_path).with_suffix(".chart.json")
        if chart.is_file():  # browser: patch only the cover key on disk
            try:
                data = json.loads(chart.read_text(encoding="utf-8"))
                if name:
                    data["cover"] = name
                else:
                    data.pop("cover", None)
                temporary = chart.with_name(chart.name + ".tmp")
                temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False)
                                     + "\n", encoding="utf-8")
                os.replace(temporary, chart)
            except (OSError, ValueError) as exc:
                self.set_status(f"Chart frissítési hiba: {exc}", 5.0, "error")
        self.song_infos.clear()

    def open_info_dialog(self):
        document = self.document
        if document is None:
            return

        def confirm(values):
            document.checkpoint()
            document.title = values["title"] or document.audio_path.stem
            document.artist = values["artist"]
            document.mark_dirty()
            self.set_status("Dal adatai frissítve")
        self.dialog = TextDialog("Dal adatai", [
            ("title", "Cím", document.title),
            ("artist", "Előadó", document.artist),
        ], confirm)

    # -- playtest ------------------------------------------------------------------------------
    def open_playtest_dialog(self):
        document = self.document
        if document is None:
            return
        if not document.notes:
            self.set_status("Nincs note a próbajátékhoz", 3.0, "warn")
            return
        self.transport.pause()
        difficulty = 0
        try:
            from minigame_settings import MinigameSettingsManager
            difficulty = MinigameSettingsManager().get_difficulty("harleycaster_solo")
        except Exception:
            pass
        rows = [
            Row("choice", "Nehézség", "difficulty",
                [(level, f"{level:+d} {label}") for level, label in
                 GAME_DIFFICULTY_LABELS.items()], difficulty,
                hint="A szervizmenü HARLEYCASTER SOLO beállítása az alapérték."),
            Row("choice", "Kezdés", "start",
                [("begin", "A dal elejéről"), ("cursor", "A kurzor előtt 2 mp-cel")],
                "begin" if self.cursor_ms() < 3000 else "cursor"),
            Row("action", "Indítás", action=lambda dialog: dialog.confirm()),
        ]

        def confirm(dialog):
            start = 0.0 if dialog.value("start") == "begin" \
                else max(0.0, self.cursor_ms() - 2000)
            self.run_playtest(dialog.value("difficulty"), start)
        self.dialog = OptionDialog("Próbajáték", rows, confirm, footer=(
            "Bal: A / bal nyíl,  Shoot: Space / le nyíl,  Jobb: D / jobb nyíl. "
            "Esc: vissza a szerkesztőbe."), width=440)

    def run_playtest(self, difficulty, start_ms=0.0):
        document = self.document
        try:
            import harleycaster_solo as game
        except Exception as exc:
            self.set_status(f"A minijáték nem tölthető be: {exc}", 6.0, "error")
            return
        self.transport.pause()
        position = self.cursor_ms()
        temporary = document.audio_path.with_name(
            f".{document.audio_path.stem}.playtest.json")
        payload = document.to_payload()
        offset_s = start_ms / 1000.0
        if start_ms > 0:
            payload["notes"] = [dict(note, time_ms=note["time_ms"] - int(start_ms))
                                for note in payload["notes"]
                                if note["time_ms"] >= start_ms]
            if document.duration_ms:
                payload["duration"] = round((document.duration_ms - start_ms) / 1000.0, 3)
        if not payload["notes"]:
            self.set_status("A kurzor után nincs note", 3.0, "warn")
            return
        self._draw_loading("Próbajáték betöltése...")
        try:
            document._write_json(temporary, payload)
            base = game.HarleycasterSoloGame
            if offset_s > 0:
                class OffsetGame(base):
                    def _load_guitar_stem(inner):
                        # The guitar Sound cannot start mid-song; play the
                        # master from the offset instead.
                        inner.guitar_audio_path = None
                        inner.backing_audio_path = inner.audio_path
                        super()._load_guitar_stem()

                    def _start_music(inner):
                        super()._start_music()
                        if inner._music_active:
                            try:
                                pygame.mixer.music.play(loops=0, start=offset_s)
                            except pygame.error:
                                pass
                game_class = OffsetGame
            else:
                game_class = base
            session = game_class(temporary, difficulty=difficulty)
        except Exception as exc:
            temporary.unlink(missing_ok=True)
            self.set_status(f"Próbajáték hiba: {exc}", 6.0, "error")
            self.apply_playback(reload=True)
            return
        try:
            session.activate()
            clock = pygame.time.Clock()
            running = True
            while running:
                dt = clock.tick(FPS) / 1000.0
                for event in pygame.event.get():
                    if event.type == pygame.QUIT:
                        running = False
                    elif event.type == pygame.KEYDOWN and event.key in (
                            pygame.K_ESCAPE, pygame.K_F5):
                        running = False
                    else:
                        session.handle_event(event)
                session.update(dt)
                session.draw(self.screen)
                self.ui.text(self.screen, "PRÓBAJÁTÉK - Esc: vissza",
                             (WIDTH // 2, HEIGHT - 4), 15, ACCENT, "midbottom")
                self._present()
                if session.finished:
                    running = False
            result = session.result_dict()
        finally:
            try:
                session._stop_music()
            except Exception:
                pass
            temporary.unlink(missing_ok=True)
        self.apply_playback(reload=True)
        self.transport.seek(position)
        self.set_status(f"Próbajáték: {result['hits']} hit, {result['misses']} miss, "
                        f"legjobb combo {result['best_combo']} ({result['outcome'] or 'kilépve'})",
                        7.0, "good")

    def _draw_loading(self, message):
        self.screen.fill(BG)
        self.ui.text(self.screen, message, (WIDTH // 2, HEIGHT // 2), 26, ACCENT,
                     "center")
        self._present()

    # -- drop handling ---------------------------------------------------------------------------
    def handle_drop(self, path):
        path = Path(path)
        suffix = path.suffix.lower()
        if suffix in AUDIO_EXTENSIONS:
            if self.document is not None and self.document.dirty:
                self.set_status("Előbb mentsd a nyitott chartot (Ctrl+S)", 4.0, "warn")
                return
            try:
                target = self.import_audio(path)
            except (OSError, ValueError) as exc:
                self.set_status(f"Nem adható hozzá: {exc}", 5.0, "error")
                return
            if self.document is not None:
                self.close_song()
            self.rescan()
            self.open_song(target)
        elif suffix in IMAGE_EXTENSIONS:
            if self.document is not None:
                self.apply_cover(path, self.document.audio_path, self.document)
            else:
                files = self.visible_files()
                if files:
                    self.apply_cover(path, files[self.browser_cursor])

    # -- keyboard --------------------------------------------------------------------------------
    def handle_editor_keydown(self, event):
        document = self.document
        mods = getattr(event, "mod", 0)
        ctrl = bool(mods & pygame.KMOD_CTRL)
        shift = bool(mods & pygame.KMOD_SHIFT)
        alt = bool(mods & pygame.KMOD_ALT)
        # Ctrl+S must be handled before bare S, which is the middle lane.
        if ctrl and event.key == pygame.K_s:
            try:
                document.save()
                self.set_status(f"Mentve: {document.chart_path.name}")
            except OSError as exc:
                self.set_status(f"Mentési hiba: {exc}", 5.0)
            return
        if ctrl:
            command = {
                pygame.K_z: self.undo, pygame.K_y: self.redo,
                pygame.K_a: self.select_all,
                pygame.K_c: lambda: self.copy_selection(False),
                pygame.K_x: lambda: self.copy_selection(True),
                pygame.K_v: self.paste, pygame.K_d: self.duplicate_selection,
                pygame.K_l: self.set_loop_from_selection,
                pygame.K_k: self.rename_marker,
                pygame.K_LEFT: lambda: self._nudge(-1),
                pygame.K_RIGHT: lambda: self._nudge(1),
                pygame.K_PAGEUP: lambda: self.jump_marker(-1),
                pygame.K_PAGEDOWN: lambda: self.jump_marker(1),
            }.get(event.key)
            if command is not None:
                command()
                return
        if event.key in LANE_KEYS and not ctrl:
            if event.key not in self.held_notes:
                note_id = document.add_note(LANE_KEYS[event.key], self.cursor_ms())
                self.held_notes[event.key] = note_id
                if note_id is not None:
                    note = document.find_note(note_id)
                    delta = note["time_ms"] - note["raw_time_ms"]
                    self.set_status(f"Note kvantálva: {delta:+d} ms", 1.0)
            return
        key = event.key
        if key == pygame.K_SPACE:
            self.toggle_play()
        elif key == pygame.K_ESCAPE:
            if document.selection:
                document.selection = set()
            else:
                self.request_close_song()
        elif key in (pygame.K_LEFT, pygame.K_RIGHT):
            direction = -1 if key == pygame.K_LEFT else 1
            if alt:
                self.jump_grid(direction)
            else:
                self.seek(self.cursor_ms() + direction * (1000 if shift else 100))
        elif key in (pygame.K_UP, pygame.K_DOWN):
            if not document.change_selection_lane(-1 if key == pygame.K_UP else 1) \
                    and not document.selection:
                self.set_status("Jelölj ki note-ot a sávváltáshoz", 1.5)
        elif key == pygame.K_HOME:
            self.seek(0)
        elif key == pygame.K_END:
            self.seek(max(0.0, self.transport.duration_ms - 1))
        elif key == pygame.K_PAGEUP:
            self.jump_bar(-1)
        elif key == pygame.K_PAGEDOWN:
            self.jump_bar(1)
        elif key == pygame.K_TAB:
            self.select_adjacent_note(-1 if shift else 1)
        elif key in (pygame.K_DELETE, pygame.K_BACKSPACE):
            count = len(document.selection)
            if document.delete_selected():
                self.set_status(f"{count} note törölve")
        elif key == pygame.K_q:
            self.cycle_strength() if shift else self.toggle_quantize()
        elif key == pygame.K_g:
            self.cycle_grid(-1 if shift else 1)
        elif key == pygame.K_b:
            self.set_beat_start()
        elif key == pygame.K_t:
            self.tap_tempo()
        elif key == pygame.K_r:
            self.requantize()
        elif key == pygame.K_f:
            self.open_autochart_dialog(replace=shift)
        elif key == pygame.K_h:
            self.toggle_guitar_audition()
        elif key == pygame.K_e:
            self.toggle_draw_mode()
        elif key == pygame.K_m:
            self.mirror()
        elif key == pygame.K_l:
            self.toggle_loop()
        elif key == pygame.K_k:
            self.delete_marker() if shift else self.add_marker()
        elif key in (pygame.K_j, pygame.K_F10):
            self.jump_next_problem()
        elif key in (pygame.K_p, pygame.K_F5):
            self.open_playtest_dialog()
        elif key == pygame.K_F1:
            self.toggle_help()
        elif key == pygame.K_F2:
            self.open_info_dialog()
        elif key == pygame.K_F3:
            self.open_cover_dialog()
        elif key == pygame.K_F4:
            self.cycle_speed()
        elif key == pygame.K_F6:
            self.open_tempo_dialog()
        elif key == pygame.K_F7:
            self.toggle_metronome()
        elif key == pygame.K_F8:
            self.toggle_clap()
        elif key == pygame.K_F9:
            self.cycle_preview()
        elif key in (pygame.K_COMMA, pygame.K_LESS):
            self.nudge_bpm(-(0.1 if shift else 0.5))
        elif key in (pygame.K_PERIOD, pygame.K_GREATER):
            self.nudge_bpm(0.1 if shift else 0.5)
        elif key in (pygame.K_MINUS, pygame.K_KP_MINUS):
            self.nudge_latency(-5)
        elif key in (pygame.K_EQUALS, pygame.K_PLUS, pygame.K_KP_PLUS):
            self.nudge_latency(5)
        elif key == pygame.K_LEFTBRACKET:
            self.view_span_ms = clamp(self.view_span_ms / 1.5, 800.0, 60_000.0)
        elif key == pygame.K_RIGHTBRACKET:
            self.view_span_ms = clamp(self.view_span_ms * 1.5, 800.0, 60_000.0)

    def _nudge(self, direction):
        if self.document.nudge_selection(direction):
            self.set_status("Kijelölés eltolva egy rácsnyival", 1.5)
        else:
            self.jump_grid(direction)

    def handle_editor_keyup(self, event):
        if event.key in self.held_notes:
            note_id = self.held_notes.pop(event.key)
            if note_id is not None:
                self.document.finish_note(note_id, self.cursor_ms())

    # -- mouse ------------------------------------------------------------------------------------
    def _button_at(self, position):
        return next((button for button in self.buttons
                     if button.rect.collidepoint(position)), None)

    def handle_mouse_down(self, event):
        document = self.document
        position = event.pos
        if event.button == 1:
            button = self._button_at(position)
            if button is not None and button.is_enabled():
                button.action()
                return
            for rect, action in self.chip_rects:
                if rect.collidepoint(position):
                    action()
                    return
        if self.MINIMAP.collidepoint(position) and event.button == 1:
            self.scrub = "minimap"
            self._minimap_seek(position[0])
            return
        if self.RULER.collidepoint(position) or self.WAVE.collidepoint(position):
            if event.button == 1:
                if pygame.key.get_mods() & pygame.KMOD_SHIFT:
                    start = self.x_to_time(position[0])
                    self.scrub = ("loop", start)
                    self.loop = (start, start)
                else:
                    self.scrub = "ruler"
                    self.seek(self.x_to_time(position[0]))
            elif event.button == 3 and self.loop is not None:
                self.loop, self.loop_enabled = None, False
                self.set_status("Loop törölve")
            return
        if not self.TIMELINE.collidepoint(position):
            return
        if event.button == 2:
            self.scrub = ("pan", position[0], self.cursor_ms())
            self.transport.pause()
            return
        note = self.note_at(position)
        mods = pygame.key.get_mods()
        additive = bool(mods & (pygame.KMOD_SHIFT | pygame.KMOD_CTRL))
        if event.button == 3:
            if note is not None:
                ids = document.selection if note["_id"] in document.selection \
                    else {note["_id"]}
                count = document.delete_ids(ids)
                self.set_status(f"{count} note törölve")
            return
        if event.button != 1:
            return
        now = pygame.time.get_ticks()
        double = (self._last_click[1] == "timeline" and now - self._last_click[0] < 380
                  and abs(position[0] - self._last_click_pos[0]) < 6)
        self._last_click = (now, "timeline")
        self._last_click_pos = position
        if note is not None:
            if additive:
                document.selection ^= {note["_id"]}
                return
            if note["_id"] not in document.selection:
                document.selected_id = note["_id"]
            edge = self.resize_edge_at(note, position) \
                if len(document.selection) == 1 else None
            self.transport.pause()
            document.checkpoint()
            self.drag = {
                "kind": "resize" if edge else "move", "edge": edge,
                "anchor_time": self.x_to_time(position[0]),
                "anchor_lane": self.y_to_lane(position[1]),
                "origins": {item["_id"]: (item["raw_time_ms"], item["lane"])
                            for item in document.selected_notes()},
                "note": note["_id"], "changed": False,
                "start_pos": position, "axis": None,
            }
            self.dragging_id, self.dragging_edge = note["_id"], edge
            return
        if self.draw_mode or double:
            self._create_note_at(position)
            return
        if additive:
            # Ctrl+drag: new box selection, Shift+drag: add to the selection.
            keep = bool(mods & pygame.KMOD_SHIFT)
            self.box_select = {"start": position, "end": position, "additive": keep,
                               "base": set(document.selection) if keep else set()}
            return
        # Plain drag on empty lanes grabs the note board and scrolls it.
        self.scrub = {"kind": "grab", "x": position[0], "cursor": self.cursor_ms(),
                      "was_playing": self.transport.playing, "moved": False}

    def _create_note_at(self, position):
        document = self.document
        audio_time = self.snapped_time(self.x_to_time(position[0]))
        lane = self.y_to_lane(position[1])
        note_id = document.add_note(lane, document.raw_for_audio_time(audio_time))
        if note_id is None:
            return
        self.transport.pause()
        self.drag = {"kind": "resize", "edge": "end", "note": note_id,
                     "anchor_time": audio_time, "anchor_lane": lane,
                     "origins": {}, "changed": True, "created": True}
        self.dragging_id, self.dragging_edge = note_id, "end"

    def _minimap_seek(self, x):
        duration = self.transport.duration_ms or self.document.duration_ms
        if duration > 0:
            ratio = clamp((x - self.MINIMAP.x) / self.MINIMAP.w, 0.0, 1.0)
            self.seek(ratio * duration)

    def handle_mouse_motion(self, event):
        self.mouse_pos = event.pos
        document = self.document
        if self.scrub is not None and event.buttons[0] or (
                isinstance(self.scrub, tuple) and self.scrub[0] == "pan"
                and event.buttons[1]):
            if self.scrub == "minimap":
                self._minimap_seek(event.pos[0])
            elif self.scrub == "ruler":
                self.seek(self.x_to_time(event.pos[0]))
            elif isinstance(self.scrub, tuple) and self.scrub[0] == "loop":
                start = self.scrub[1]
                end = self.x_to_time(event.pos[0])
                self.loop = (min(start, end), max(start, end))
            elif isinstance(self.scrub, tuple) and self.scrub[0] == "pan":
                _kind, x0, cursor0 = self.scrub
                self.seek(max(0.0, cursor0 - (event.pos[0] - x0) / self.TIMELINE.w
                              * self.view_span_ms))
            elif isinstance(self.scrub, dict) and self.scrub["kind"] == "grab":
                grab = self.scrub
                if not grab["moved"] and abs(event.pos[0] - grab["x"]) < 4:
                    return
                if not grab["moved"]:
                    grab["moved"] = True
                    self.transport.pause()
                    grab["cursor"] = self.cursor_ms()
                self.seek(max(0.0, grab["cursor"] - (event.pos[0] - grab["x"])
                              / self.TIMELINE.w * self.view_span_ms))
            return
        if self.box_select is not None and event.buttons[0]:
            self.box_select["end"] = event.pos
            rect = self._box_rect()
            if rect.w > 3 or rect.h > 3:
                document.selection = self.box_select["base"] | set(self.notes_in_rect(rect))
            return
        drag = self.drag
        if drag is None or not event.buttons[0]:
            return
        mouse_time = self.x_to_time(event.pos[0])
        if drag["kind"] == "resize":
            raw = document.raw_for_audio_time(mouse_time)
            if drag["edge"] == "start":
                document.resize_note_start(drag["note"], raw)
            else:
                document.resize_note_end(drag["note"], raw)
            drag["changed"] = True
            return
        delta_time = mouse_time - drag["anchor_time"]
        delta_lane = self.y_to_lane(event.pos[1]) - drag["anchor_lane"]
        free = bool(pygame.key.get_mods() & pygame.KMOD_ALT)
        if not free:
            # Sticky axis: the first clear movement decides whether the drag
            # changes only the lane (vertical) or only the time (horizontal).
            dx = event.pos[0] - drag["start_pos"][0]
            dy = event.pos[1] - drag["start_pos"][1]
            if drag["axis"] is None:
                if max(abs(dx), abs(dy)) < 7:
                    return
                drag["axis"] = "lane" if abs(dy) > abs(dx) else "time"
                self.set_status("Húzás: csak sávváltás (Alt: szabad)"
                                if drag["axis"] == "lane"
                                else "Húzás: csak időben (Alt: szabad)", 1.5)
            if drag["axis"] == "lane":
                delta_time = 0.0
            else:
                delta_lane = 0
        lanes = [lane + delta_lane for _raw, lane in drag["origins"].values()]
        if lanes and (min(lanes) < 0 or max(lanes) > 2):
            delta_lane = 0
        for note_id, (raw, lane) in drag["origins"].items():
            note = document.find_note(note_id)
            if note is None:
                continue
            note["raw_time_ms"] = max(0, int(round(raw + delta_time)))
            note["time_ms"] = document.corrected_time(note["raw_time_ms"])
            note["lane"] = lane + delta_lane
            document._update_note_duration(
                note, note["raw_time_ms"] + note.get("raw_duration_ms", 0))
        document._sort()
        document.mark_dirty()
        drag["changed"] = True

    def handle_mouse_up(self, event):
        document = self.document
        if event.button == 1:
            if self.box_select is not None:
                rect = self._box_rect()
                if rect.w <= 3 and rect.h <= 3:
                    # A plain click on empty lanes only clears the selection;
                    # seeking is done on the ruler/waveform/minimap, so the
                    # view never jumps away from under the mouse.
                    if not self.box_select["additive"]:
                        document.selection = set()
                elif document.selection:
                    self.set_status(f"{len(document.selection)} note kijelölve", 1.5)
                self.box_select = None
            if self.drag is not None:
                if not self.drag["changed"] and not self.drag.get("created"):
                    document.discard_checkpoint()
                self.drag = None
            if isinstance(self.scrub, tuple) and self.scrub[0] == "loop":
                if self.loop and self.loop[1] - self.loop[0] > 100:
                    self.loop_enabled = True
                    self.set_status(f"Loop: {format_time(self.loop[0])} - "
                                    f"{format_time(self.loop[1])}")
                else:
                    self.loop = None
            if isinstance(self.scrub, dict) and self.scrub["kind"] == "grab":
                if not self.scrub["moved"]:
                    # A plain click on empty lanes clears the selection.
                    document.selection = set()
                elif self.scrub["was_playing"]:
                    self.transport.play()
            self.scrub = None
            self.dragging_id = None
            self.dragging_edge = None
        elif event.button == 2:
            self.scrub = None

    def _box_rect(self):
        (x1, y1), (x2, y2) = self.box_select["start"], self.box_select["end"]
        return pygame.Rect(min(x1, x2), min(y1, y2), abs(x2 - x1), abs(y2 - y1))

    def handle_wheel(self, event):
        position = pygame.mouse.get_pos()
        if self.MINIMAP.collidepoint(position):
            self.seek(self.cursor_ms() - event.y * self.view_span_ms * 0.5)
            return
        if pygame.key.get_mods() & pygame.KMOD_SHIFT or event.x:
            amount = event.y if not event.x else -event.x
            self.seek(self.cursor_ms() - amount * self.view_span_ms * 0.15)
            return
        factor = 0.8 if event.y > 0 else 1.25
        self.view_span_ms = clamp(self.view_span_ms * factor, 800.0, 60_000.0)

    # -- event loop ------------------------------------------------------------------------------
    def process_events(self):
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                self.request_quit()
                continue
            if event.type == pygame.KEYUP:
                self._keys_down.discard(event.key)
            if event.type == pygame.KEYDOWN:
                if event.key in self._keys_down and event.key not in self.REPEATABLE_KEYS:
                    continue  # auto-repeat of a non-repeatable key
                self._keys_down.add(event.key)
            if event.type == pygame.DROPFILE and self.dialog is None:
                self.handle_drop(event.file)
                continue
            if self.dialog is not None:
                dialog = self.dialog
                dialog.handle_event(event)
                if self.dialog is dialog and dialog.closed:
                    self.dialog = None
                continue
            if self.show_help:
                if event.type in (pygame.KEYDOWN, pygame.MOUSEBUTTONDOWN):
                    self.show_help = False
                continue
            if self.calibration is not None:
                self.handle_calibration_event(event)
                continue
            if self.mode == "browser":
                if event.type == pygame.KEYDOWN:
                    self.handle_browser_key(event)
                elif event.type == pygame.TEXTINPUT and self.browser_searching:
                    self.browser_filter += event.text
                    self.browser_cursor = 0
                elif event.type in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEWHEEL):
                    self.handle_browser_mouse(event)
                continue
            if event.type == pygame.KEYDOWN:
                self.handle_editor_keydown(event)
            elif event.type == pygame.KEYUP:
                self.handle_editor_keyup(event)
            elif event.type == pygame.MOUSEWHEEL:
                self.handle_wheel(event)
            elif event.type == pygame.MOUSEBUTTONDOWN and event.button in (1, 2, 3):
                self.handle_mouse_down(event)
            elif event.type == pygame.MOUSEMOTION:
                self.handle_mouse_motion(event)
            elif event.type == pygame.MOUSEBUTTONUP:
                self.handle_mouse_up(event)

    def update(self):
        self.poll_jobs()
        if self.calibration is not None:
            self.update_calibration()
        document = self.document
        if document is None or self.mode != "editor":
            return
        now = self.cursor_ms()
        if self.transport.playing:
            if self.loop_enabled and self.loop and now >= self.loop[1]:
                self.seek(self.loop[0])
                now = self.cursor_ms()
            previous = self._last_tick_ms
            if previous is not None and 0 < now - previous < 400:
                if self.metronome:
                    for time_ms, kind, _bar in document.grid().lines(previous, now, 1):
                        if previous < time_ms <= now:
                            self._play("bar" if kind == "bar" else "beat")
                if self.clap:
                    times = self.note_times()
                    index = bisect.bisect_right(times, (previous, 9))
                    lanes_played = set()
                    while index < len(times) and times[index][0] <= now:
                        lane = times[index][1]
                        if lane not in lanes_played:
                            self._play("clap", lane)
                            lanes_played.add(lane)
                        index += 1
            self._last_tick_ms = now
        else:
            self._last_tick_ms = now
        if (document.dirty and document.revision != self._autosave_revision
                and time.monotonic() - self.last_autosave > AUTOSAVE_SECONDS):
            try:
                document.write_autosave()
                self._autosave_revision = document.revision
            except OSError:
                pass
            self.last_autosave = time.monotonic()
        if self.mouse_pos:
            self.hover_button = self._button_at(self.mouse_pos)

    # -- drawing -----------------------------------------------------------------------------------
    def draw_vinyl(self, rect, seed_text):
        center = rect.center
        radius = rect.w // 2 - 2
        pygame.draw.circle(self.screen, (18, 16, 26), center, radius)
        for ring in range(radius - 4, radius // 3, -4):
            pygame.draw.circle(self.screen, (34, 31, 46), center, ring, 1)
        digest = hashlib.md5(seed_text.encode("utf-8")).digest()
        label = (90 + digest[0] % 150, 60 + digest[1] % 140, 60 + digest[2] % 160)
        pygame.draw.circle(self.screen, label, center, max(4, radius // 3))
        pygame.draw.circle(self.screen, BG, center, max(2, radius // 14))

    def draw_cover(self, path, rect, seed_text):
        thumb = self.thumbnail(path, rect.w) if path is not None else None
        if thumb is not None:
            self.screen.blit(thumb, rect)
            pygame.draw.rect(self.screen, BORDER, rect, 1)
        else:
            self.draw_vinyl(rect, seed_text)

    def draw_browser(self):
        screen, ui = self.screen, self.ui
        screen.fill(BG)
        ui.text(screen, "PUFF 'N' RIFF", (14, 10), 30, ACCENT)
        ui.text(screen, "gitár-chart szerkesztő", (172, 18), 20, MUTED)
        files = self.visible_files()
        count = f"{len(files)} dal" + (f" / {len(self.files)}" if self.browser_filter else "")
        ui.text(screen, count, (394, 18), 16, MUTED, "topright")
        search = pygame.Rect(10, 44, 284, 24)
        add = self._add_song_rect
        hover = add.collidepoint(pygame.mouse.get_pos())
        pygame.draw.rect(screen, mix(PANEL, ACCENT, 0.45 if hover else 0.3), add,
                         border_radius=5)
        pygame.draw.rect(screen, ACCENT, add, 1, border_radius=5)
        ui.text(screen, "+ ÚJ ZENE (N)", add.center, 16, TEXT, "center", add.w - 6)
        pygame.draw.rect(screen, PANEL_HI if self.browser_searching else PANEL, search,
                         border_radius=5)
        pygame.draw.rect(screen, ACCENT2 if self.browser_searching else BORDER, search, 1,
                         border_radius=5)
        if self.browser_filter or self.browser_searching:
            caret = "|" if self.browser_searching and pygame.time.get_ticks() % 1000 < 500 \
                else ""
            ui.text(screen, f"Keresés: {self.browser_filter}{caret}",
                    (search.x + 8, search.centery), 17, TEXT, "midleft")
        else:
            ui.text(screen, "/ : keresés cím vagy előadó szerint", (search.x + 8,
                    search.centery), 16, DIM, "midleft")

        if not self.files:
            lines = ("Nincs zene a Songs mappában.",
                     "Nyomj N-t (+ ÚJ ZENE), húzz egy fájlt az ablakra,",
                     "vagy másold ide, majd nyomj R-t:", str(SONGS_DIR))
            for index, line in enumerate(lines):
                ui.text(screen, line, (20, 96 + index * 26), 18 if index < 3 else 14,
                        TEXT if index < 3 else MUTED, max_width=600)
        for index, rect in self.browser_row_rects():
            path = files[index]
            info = self.song_info(path)
            selected = index == self.browser_cursor
            pygame.draw.rect(screen, PANEL_HI if selected else PANEL, rect,
                             border_radius=6)
            if selected:
                pygame.draw.rect(screen, ACCENT, rect, 1, border_radius=6)
            self.draw_cover(info.cover, pygame.Rect(rect.x + 4, rect.y + 3, 31, 31),
                            info.title)
            ui.text(screen, info.title, (rect.x + 42, rect.y + 3), 18,
                    ACCENT if selected else TEXT, max_width=rect.w - 50)
            details = []
            if info.artist:
                details.append(info.artist)
            if info.has_chart:
                details.append(f"{info.notes} note")
                if info.bpm:
                    details.append(f"{info.bpm:.0f} BPM" + (" (követő)" if info.tracked
                                                             else ""))
            else:
                details.append("még nincs chart")
            if info.has_stems:
                details.append("stemek kész")
            if info.has_autosave:
                details.append("nem mentett munka!")
            ui.text(screen, "  ·  ".join(details), (rect.x + 42, rect.y + 21), 14,
                    MUTED, max_width=rect.w - 50)

        panel = pygame.Rect(404, 10, 228, 432)
        pygame.draw.rect(screen, PANEL_LO, panel, border_radius=8)
        if files:
            path = files[self.browser_cursor]
            info = self.song_info(path)
            cover_rect = pygame.Rect(panel.x + 14, panel.y + 14, 200, 200)
            self._browser_cover_rect = cover_rect
            self.draw_cover(info.cover, cover_rect, info.title)
            y = cover_rect.bottom + 10
            for line in ui.wrap(info.title, 22, panel.w - 24)[:2]:
                ui.text(screen, line, (panel.x + 12, y), 22, ACCENT)
                y += 20
            if info.artist:
                ui.text(screen, info.artist, (panel.x + 12, y), 17, TEXT,
                        max_width=panel.w - 24)
                y += 18
            y += 6
            facts = [path.name]
            facts.append(f"Chart: {info.notes} note" if info.has_chart else "Chart: még nincs")
            facts.append("Gitár/no-gitár stem: kész" if info.has_stems
                         else "Stemek: az AUTO készíti el")
            facts.append("Borító: " + (info.cover.name if info.cover else
                                       "nincs (F3 vagy kép ráhúzása)"))
            for fact in facts:
                ui.text(screen, fact, (panel.x + 12, y), 14, MUTED, max_width=panel.w - 24)
                y += 17
        hints = "Enter: megnyit   N: új zene   F3: borító   R: frissít   Esc: kilép"
        ui.text(screen, hints, (14, HEIGHT - 24), 15, ACCENT2)

    def draw_toolbar(self):
        pygame.draw.rect(self.screen, PANEL_LO, (0, 0, WIDTH, self.TOOLBAR_H))
        for button in self.buttons:
            if button.icon == "play":
                button.icon = "pause" if self.transport.playing else "play"
            elif button.icon == "pause" and not self.transport.playing:
                button.icon = "play"
            button.draw(self.ui, self.screen, button is self.hover_button)

    def _cover_thumbnail(self):
        document = self.document
        if self._cover_thumb[0] != document.revision:
            self._cover_thumb = (document.revision,
                                 find_existing_cover(document.audio_path,
                                                     document.cover))
        return self._cover_thumb[1]

    def draw_header(self):
        document, screen, ui = self.document, self.screen, self.ui
        cover_rect = pygame.Rect(6, 30, 44, 44)
        self.draw_cover(self._cover_thumbnail(), cover_rect, document.title)
        self.chip_rects = [(cover_rect, self.open_cover_dialog)]
        title = document.title + (" *" if document.dirty else "")
        title_rect = ui.text(screen, title, (56, 29), 23, ACCENT, max_width=400)
        if document.artist:
            ui.text(screen, document.artist, (title_rect.right + 8, 33), 17, MUTED,
                    max_width=max(10, 470 - title_rect.right))
        self.chip_rects.append((title_rect.inflate(4, 4), self.open_info_dialog))
        ui.text(screen, format_time(self.cursor_ms()), (634, 28), 25, TEXT, "topright")
        grid = document.grid()
        if document.tracked_grid:
            tempo = f"{grid.bpm_at(self.cursor_ms()):.1f} BPM követő"
        else:
            tempo = f"{document.bpm:.1f} BPM"
        bar_position = grid.beat_position(self.cursor_ms())
        bar = int(math.floor(bar_position / grid.beats_per_bar)) + 1
        beat = int(math.floor(bar_position)) % grid.beats_per_bar + 1
        chips = [
            (tempo, self.open_tempo_dialog, document.tracked_grid),
            (f"rács {document.grid_label}", lambda: self.cycle_grid(1), False),
            (f"Q {'BE' if document.quantize_enabled else 'KI'}"
             + (f" {int(document.quantize_strength * 100)}%"
                if document.quantize_strength < 1 else ""),
             self.toggle_quantize, not document.quantize_enabled),
            (f"késl. {document.input_latency_ms:+d}ms", self.open_tempo_dialog, False),
            (f"ütem {bar}.{beat}", None, False),
        ]
        if self.preview_difficulty is not None:
            chips.append((f"játék: {GAME_DIFFICULTY_LABELS[self.preview_difficulty]}",
                          self.cycle_preview, True))
        else:
            chips.append(("játék-előnézet ki", self.cycle_preview, False))
        x = 56
        for label, action, highlight in chips:
            width = ui.font(15).size(label)[0] + 12
            rect = pygame.Rect(x, 56, width, 18)
            if rect.right > 634:
                break
            pygame.draw.rect(screen, mix(PANEL, ACCENT, 0.25) if highlight else PANEL,
                             rect, border_radius=9)
            pygame.draw.rect(screen, BORDER, rect, 1, border_radius=9)
            ui.text(screen, label, rect.center, 15, TEXT, "center")
            if action is not None:
                self.chip_rects.append((rect, action))
            x = rect.right + 5

    def draw_ruler(self, cursor, grid_lines):
        screen, ui, ruler = self.screen, self.ui, self.RULER
        pygame.draw.rect(screen, PANEL, ruler)
        if self.loop is not None:
            x1 = max(ruler.left, self.time_to_x(self.loop[0], cursor))
            x2 = min(ruler.right, self.time_to_x(self.loop[1], cursor))
            if x2 > x1:
                color = ACCENT2 if self.loop_enabled else DIM
                pygame.draw.rect(screen, mix(PANEL, color, 0.55),
                                 (x1, ruler.y, x2 - x1, ruler.h))
        last_label_x = -100
        for time_ms, kind, bar, x in grid_lines:
            if kind == "bar":
                pygame.draw.line(screen, MUTED, (x, ruler.bottom - 6), (x, ruler.bottom))
                if x - last_label_x >= 26:
                    ui.text(screen, str(bar), (x + 2, ruler.y), 13, TEXT)
                    last_label_x = x
            elif kind == "beat":
                pygame.draw.line(screen, DIM, (x, ruler.bottom - 3), (x, ruler.bottom))
        for section in self.document.sections:
            x = self.time_to_x(section["time_ms"], cursor)
            if ruler.left <= x <= ruler.right:
                pygame.draw.polygon(screen, ACCENT, ((x, ruler.y), (x + 7, ruler.y + 4),
                                                     (x, ruler.y + 8)))
                ui.text(screen, section["name"], (x + 9, ruler.y), 13, ACCENT,
                        max_width=120)

    def draw_waveform(self, cursor):
        screen, wave_rect = self.screen, self.WAVE
        pygame.draw.rect(screen, PANEL_LO, wave_rect)
        middle = wave_rect.centery
        half = wave_rect.h // 2 - 1
        hop = analysis.ENVELOPE_HOP_MS
        for offset, envelope, color in ((0, self.master_envelope, (96, 92, 128)),
                                        (1, self.guitar_envelope, (214, 140, 66))):
            if not envelope:
                continue
            count = len(envelope)
            for x in range(wave_rect.left + offset, wave_rect.right, 2):
                index = int(self.x_to_time(x, cursor) / hop)
                if 0 <= index < count:
                    height = int(envelope[index] * half)
                    if height:
                        pygame.draw.line(screen, color, (x, middle - height),
                                         (x, middle + height))
        if self.master_envelope is None:
            self.ui.text(screen, "hullámforma készül...", wave_rect.center, 13, DIM,
                         "center")

    def draw_timeline(self, cursor, grid_lines):
        document, screen = self.document, self.screen
        timeline = self.TIMELINE
        lane_h = timeline.h // 3
        for lane in range(3):
            rect = self.lane_rect(lane)
            pygame.draw.rect(screen, (24 + lane * 2, 22 + lane * 2, 38 + lane * 3), rect)
            pygame.draw.line(screen, (60, 56, 80), rect.bottomleft, rect.bottomright)
            label_rect = pygame.Rect(2, rect.y, timeline.x - 4, rect.h)
            pygame.draw.rect(screen, mix(BG, LANE_COLORS[lane], 0.25), label_rect,
                             border_radius=4)
            self.ui.text(screen, LANE_NAMES[lane], label_rect.center, 13,
                         LANE_COLORS[lane], "center", label_rect.w - 2)

        if self.guitar_heatmap and self.guitar_heatmap_hop_ms > 0:
            count = len(self.guitar_heatmap)
            for x in range(timeline.left, timeline.right, 3):
                index = int(self.x_to_time(x, cursor) / self.guitar_heatmap_hop_ms)
                if not 0 <= index < count:
                    continue
                values = self.guitar_heatmap[index]
                activity = self.guitar_activity[index] if self.guitar_activity and \
                    index < len(self.guitar_activity) else 1.0
                for lane, strength in enumerate(values):
                    strength *= activity
                    if strength < 0.08:
                        continue
                    base = (24 + lane * 2, 22 + lane * 2, 38 + lane * 3)
                    color = mix(base, LANE_COLORS[lane], (strength - 0.08) * 0.17)
                    pygame.draw.rect(screen, color, (x, timeline.y + lane * lane_h + 1,
                                                     3, lane_h - 2))

        if self.loop is not None:
            x1 = max(timeline.left, self.time_to_x(self.loop[0], cursor))
            x2 = min(timeline.right, self.time_to_x(self.loop[1], cursor))
            if x2 > x1:
                shade = pygame.Surface((x2 - x1, timeline.h), pygame.SRCALPHA)
                shade.fill((*ACCENT2, 26 if self.loop_enabled else 12))
                screen.blit(shade, (x1, timeline.y))

        for time_ms, kind, _bar, x in grid_lines:
            if kind == "bar":
                pygame.draw.line(screen, (112, 104, 142), (x, timeline.y),
                                 (x, timeline.bottom), 2)
            elif kind == "beat":
                pygame.draw.line(screen, (72, 67, 96), (x, timeline.y), (x, timeline.bottom))
            else:
                pygame.draw.line(screen, (44, 42, 60), (x, timeline.y), (x, timeline.bottom))
        for section in document.sections:
            x = self.time_to_x(section["time_ms"], cursor)
            if timeline.left <= x <= timeline.right:
                for y in range(timeline.y, timeline.bottom, 8):
                    pygame.draw.line(screen, ACCENT, (x, y), (x, min(timeline.bottom, y + 4)))

        start, end = self.view_range(cursor)
        kept = self.thinned_ids()
        problems = {time_ms for time_ms, _message in self.problems()}
        clip = screen.get_clip()
        screen.set_clip(timeline)
        for note in document.notes:
            if note["time_ms"] + note["duration_ms"] < start - 100:
                continue
            if note["time_ms"] > end + 100:
                break
            self._draw_note(note, cursor, kept, note["time_ms"] in problems)
        screen.set_clip(clip)

        if self.box_select is not None:
            rect = self._box_rect()
            if rect.w > 3 or rect.h > 3:
                shade = pygame.Surface(rect.size, pygame.SRCALPHA)
                shade.fill((*ACCENT2, 40))
                screen.blit(shade, rect)
                pygame.draw.rect(screen, ACCENT2, rect, 1)

        x = int(self.playhead_x)
        for lane in range(3):
            if any(LANE_KEYS.get(key) == lane for key in self.held_notes):
                rect = self.lane_rect(lane)
                pygame.draw.rect(screen, LANE_COLORS[lane], (x - 4, rect.y + 2, 8,
                                                             rect.h - 4), border_radius=3)
        pygame.draw.line(screen, WHITE, (x, self.RULER.y), (x, timeline.bottom + 3), 2)
        pygame.draw.polygon(screen, WHITE, ((x - 6, self.RULER.y - 2),
                                            (x + 6, self.RULER.y - 2), (x, self.RULER.y + 5)))
        pygame.draw.rect(screen, BORDER, timeline, 1)

    def _draw_note(self, note, cursor, kept, problem):
        document, screen = self.document, self.screen
        lane_rect = self.lane_rect(note["lane"])
        color = LANE_COLORS[note["lane"]]
        ghost = kept is not None and note["_id"] not in kept
        if ghost:
            color = mix((30, 28, 44), color, 0.35)
        x = self.time_to_x(note["time_ms"], cursor)
        cy = lane_rect.centery
        if note["duration_ms"] > 0:
            x2 = self.time_to_x(note["time_ms"] + note["duration_ms"], cursor)
            tail = pygame.Rect(x, cy - 6, max(2, x2 - x), 12)
            pygame.draw.rect(screen, mix(color, (20, 18, 30), 0.35), tail, border_radius=6)
            pygame.draw.rect(screen, color, tail, 2, border_radius=6)
        gem = pygame.Rect(x - 8, lane_rect.y + 12, 16, lane_rect.h - 24)
        pygame.draw.rect(screen, color, gem, border_radius=6)
        if not ghost:
            pygame.draw.rect(screen, mix(color, WHITE, 0.55), gem.inflate(-8, -8),
                             border_radius=4)
        selected = note["_id"] in document.selection
        if problem:
            pygame.draw.rect(screen, BAD, gem.inflate(6, 6), 2, border_radius=8)
        if selected:
            rect = self.note_rect(note, cursor)
            pygame.draw.rect(screen, WHITE, rect.inflate(4, 4), 2, border_radius=7)
            if len(document.selection) == 1:
                for handle in self.note_resize_handles(note):
                    pygame.draw.rect(screen, WHITE, handle.inflate(-4, -10),
                                     border_radius=2)

    def draw_minimap(self, cursor):
        document, screen = self.document, self.screen
        rect = self.MINIMAP
        duration = self.transport.duration_ms or document.duration_ms or \
            (document.notes[-1]["time_ms"] + 2000 if document.notes else 0)
        key = (document.revision, round(duration))
        if self._minimap_cache is None or self._minimap_cache[0] != key:
            surface = pygame.Surface(rect.size)
            surface.fill(PANEL_LO)
            if duration > 0:
                row_h = rect.h // 3
                for note in document.notes:
                    x = int(note["time_ms"] / duration * (rect.w - 1))
                    w = max(1, int(note["duration_ms"] / duration * rect.w))
                    pygame.draw.rect(surface, LANE_COLORS[note["lane"]],
                                     (x, note["lane"] * row_h + 1, w, row_h - 1))
                for time_ms, _message in self.problems():
                    x = int(time_ms / duration * (rect.w - 1))
                    pygame.draw.line(surface, BAD, (x, 0), (x, rect.h))
            self._minimap_cache = (key, surface)
        screen.blit(self._minimap_cache[1], rect)
        if duration > 0:
            for section in document.sections:
                x = rect.x + int(section["time_ms"] / duration * rect.w)
                pygame.draw.line(screen, ACCENT, (x, rect.y), (x, rect.bottom))
            if self.loop is not None:
                x1 = rect.x + int(self.loop[0] / duration * rect.w)
                x2 = rect.x + int(self.loop[1] / duration * rect.w)
                pygame.draw.rect(screen, ACCENT2, (x1, rect.bottom - 3, max(2, x2 - x1), 3))
            start, end = self.view_range(cursor)
            x1 = rect.x + int(clamp(start / duration, 0, 1) * rect.w)
            x2 = rect.x + int(clamp(end / duration, 0, 1) * rect.w)
            pygame.draw.rect(screen, WHITE, (x1, rect.y, max(3, x2 - x1), rect.h), 1)
            x = rect.x + int(clamp(cursor / duration, 0, 1) * rect.w)
            pygame.draw.line(screen, ACCENT, (x, rect.y - 2), (x, rect.bottom + 1), 2)
        pygame.draw.rect(screen, BORDER, rect, 1)

    def draw_panel(self, cursor):
        document, screen, ui = self.document, self.screen, self.ui
        panel = self.PANEL
        pygame.draw.rect(screen, PANEL_LO, panel, border_radius=8)
        columns = (pygame.Rect(panel.x + 10, panel.y + 6, 220, panel.h - 12),
                   pygame.Rect(panel.x + 240, panel.y + 6, 180, panel.h - 12),
                   pygame.Rect(panel.x + 430, panel.y + 6, 190, panel.h - 12))
        for column in columns[1:]:
            pygame.draw.line(screen, BORDER, (column.x - 6, column.y + 2),
                             (column.x - 6, column.bottom - 2))

        def lines(column, title, rows):
            ui.text(screen, title, column.topleft, 15, ACCENT2)
            y = column.y + 17
            for text, color in rows:
                ui.text(screen, text, (column.x, y), 15, color, max_width=column.w)
                y += 16

        selected = document.selected_notes()
        grid = document.grid()
        if not selected:
            rows = [("Nincs kijelölt note.", MUTED),
                    ("Klikk: kijelöl, üres helyen húzás: görget", DIM),
                    ("Ctrl+húzás: keret, dupla klikk: új note", DIM),
                    ("Ugrás: klikk a vonalzón / minitérképen", DIM),
                    ("A/S/D: feljátszás lejátszás közben", DIM)]
            if self.clipboard:
                rows.append((f"Vágólap: {len(self.clipboard)} note (Ctrl+V)", MUTED))
        elif len(selected) == 1:
            note = selected[0]
            position = grid.beat_position(note["time_ms"])
            bar = int(math.floor(position / grid.beats_per_bar)) + 1
            beat = position - (bar - 1) * grid.beats_per_bar + 1
            delta = note["time_ms"] - (note["raw_time_ms"] - document.input_latency_ms)
            rows = [(f"Sáv: {LANE_NAMES[note['lane']]}", LANE_COLORS[note["lane"]]),
                    (f"Idő: {format_time(note['time_ms'])}  (ütem {bar}, {beat:.2f})", TEXT),
                    ((f"Sustain: {note['duration_ms']} ms" if note["duration_ms"]
                      else "Tap note (a jobb szélét húzva sustain)"), TEXT),
                    (f"Nyers idő: {format_time(note['raw_time_ms'])} "
                     f"(kvantálás {delta:+d} ms)", MUTED),
                    ("Fel/Le: sáv  Ctrl+Bal/Jobb: tolás  Del", DIM)]
        else:
            start = min(note["time_ms"] for note in selected)
            end = max(note["time_ms"] + note["duration_ms"] for note in selected)
            counts = [sum(1 for note in selected if note["lane"] == lane)
                      for lane in range(3)]
            rows = [(f"{len(selected)} note kijelölve", TEXT),
                    (f"{format_time(start)} - {format_time(end)}", MUTED),
                    (f"bal {counts[0]} · shoot {counts[1]} · jobb {counts[2]}", MUTED),
                    ("Ctrl+C/X/V/D, M tükröz, Fel/Le sáv", DIM),
                    ("Ctrl+L: loop erre a részre", DIM)]
        lines(columns[0], "KIJELÖLÉS", rows)

        stats = self.chart_stats()
        problems = self.problems()
        rows = [(f"{stats['notes']} note, {stats['sustains']} sustain", TEXT),
                (f"átlag {stats['nps']:.1f} / csúcs {stats['peak']:.1f} note/mp", MUTED),
                (f"bal {stats['lanes'][0]} · shoot {stats['lanes'][1]} · "
                 f"jobb {stats['lanes'][2]}", MUTED)]
        if problems:
            rows.append((f"{len(problems)} hiba - J: következő", BAD))
        else:
            rows.append(("Nincs chart-hiba", GOOD))
        kept = self.thinned_ids()
        if kept is not None:
            rows.append((f"{GAME_DIFFICULTY_LABELS[self.preview_difficulty]}: "
                         f"{len(kept)} note marad", ACCENT))
        else:
            rows.append(("F9: játék-nehézség előnézet", DIM))
        lines(columns[1], "CHART", rows)

        state = []
        state.append((("LEJÁTSZÁS " if self.transport.playing else "SZÜNET ")
                      + f"{int(self.speed * 100)}%"
                      + (" · GITÁR" if self.auditioning_guitar else ""),
                      GOOD if self.transport.playing else MUTED))
        toggles = [name for name, on in (("metronóm", self.metronome),
                                         ("csattanás", self.clap),
                                         ("loop", self.loop_enabled)) if on]
        state.append(("Be: " + ", ".join(toggles) if toggles else "Metronóm/csattanás: F7/F8",
                      TEXT if toggles else DIM))
        if self.draw_mode:
            state.append(("RAJZ mód: klikk = új note", ACCENT))
        else:
            state.append(("Kijelölő mód (E: rajz)", DIM))
        if document.sections:
            current = [item for item in document.sections if item["time_ms"] <= cursor]
            state.append((f"Szakasz: {current[-1]['name']}" if current
                          else "Szakasz: (eleje)", MUTED))
        else:
            state.append(("K: szakaszjelölő", DIM))
        busy = [job.title for job in self.passive_jobs]
        state.append(((", ".join(busy) + "...") if busy else "F1: minden billentyű",
                      WARN if busy else DIM))
        lines(columns[2], "ÁLLAPOT", state)

    def draw_statusbar(self):
        screen, ui = self.screen, self.ui
        y = HEIGHT - 24
        pygame.draw.rect(screen, PANEL_LO, (0, y, WIDTH, 24))
        now = time.monotonic()
        if self.status and now < self.status_until:
            color = {"error": BAD, "warn": WARN, "good": GOOD}.get(self.status_level, ACCENT)
            ui.text(screen, self.status, (8, y + 12), 16, color, "midleft", WIDTH - 16)
        elif self.mode == "editor" and self.hover_button is not None:
            ui.text(screen, self.hover_button.tooltip, (8, y + 12), 16, ACCENT2,
                    "midleft", WIDTH - 16)
        elif self.mode == "editor":
            ui.text(screen, "Space: play  A/S/D: note  F: auto chart  Ctrl+S: mentés  "
                    "F1: súgó", (8, y + 12), 15, DIM, "midleft", WIDTH - 16)

    def draw_help(self):
        screen, ui = self.screen, self.ui
        shade = pygame.Surface((WIDTH, HEIGHT), pygame.SRCALPHA)
        shade.fill((4, 3, 10, 235))
        screen.blit(shade, (0, 0))
        ui.text(screen, "BILLENTYŰK", (14, 6), 22, ACCENT)
        ui.text(screen, "bármely gomb: bezár", (626, 10), 15, MUTED, "topright")
        columns = {0: [14, 30], 1: [326, 30]}
        for index, (title, rows) in enumerate(HELP_SECTIONS):
            column = columns[index % 2]
            x, y = column
            ui.text(screen, title, (x, y), 16, ACCENT2)
            y += 17
            for keys, description in rows:
                ui.text(screen, keys, (x, y), 13, ACCENT, max_width=300)
                ui.text(screen, description, (x + 8, y + 10), 13, TEXT, max_width=292)
                y += 23
            column[1] = y + 6

    def draw_calibration(self):
        screen, ui = self.screen, self.ui
        state = self.calibration
        shade = pygame.Surface((WIDTH, HEIGHT), pygame.SRCALPHA)
        shade.fill((4, 3, 10, 225))
        screen.blit(shade, (0, 0))
        ui.text(screen, "KÉSLELTETÉS KALIBRÁLÁSA", (WIDTH // 2, 90), 28, ACCENT, "center")
        ui.text(screen, "Nyomd a Space-t (vagy A/S/D-t) pontosan a kattanásokra.",
                (WIDTH // 2, 130), 19, TEXT, "center")
        ui.text(screen, "Az első 4 ütés bemelegítés.  Esc: megszakítás",
                (WIDTH // 2, 154), 16, MUTED, "center")
        age = time.monotonic() - state["flash"]
        radius = 46 + int(max(0.0, 0.18 - age) * 120)
        color = mix(PANEL_HI, ACCENT, max(0.0, 1 - age / 0.25))
        pygame.draw.circle(screen, color, (WIDTH // 2, 260), radius)
        ui.text(screen, f"{state['next']}/{state['count']}", (WIDTH // 2, 260), 26, TEXT,
                "center")
        ui.text(screen, f"Ütések: {len(state['taps'])}", (WIDTH // 2, 330), 18, MUTED,
                "center")

    def draw_editor(self):
        screen = self.screen
        screen.fill(BG)
        cursor = self.cursor_ms()
        start, end = self.view_range(cursor)
        document = self.document
        grid = document.grid()
        lines = []
        pixels_per_ms = self.TIMELINE.w / self.view_span_ms
        beat_px = grid.beat_ms_at(cursor) * pixels_per_ms
        subdivision = document.subdivision if beat_px / document.subdivision >= 5 else 1
        for time_ms, kind, bar in grid.lines(start, end, subdivision):
            if kind == "beat" and beat_px < 4:
                continue
            x = self.time_to_x(time_ms, cursor)
            if self.TIMELINE.left <= x <= self.TIMELINE.right:
                lines.append((time_ms, kind, bar, x))
        self.draw_toolbar()
        self.draw_header()
        self.draw_ruler(cursor, lines)
        self.draw_waveform(cursor)
        self.draw_timeline(cursor, lines)
        self.draw_minimap(cursor)
        self.draw_panel(cursor)
        self.draw_statusbar()

    def draw(self):
        if self.mode == "browser":
            self.draw_browser()
            self.draw_statusbar()
        else:
            self.draw_editor()
        if self.show_help:
            self.draw_help()
        if self.calibration is not None:
            self.draw_calibration()
        if self.dialog is not None:
            self.dialog.draw(self.ui, self.screen)
        self._present()

    def run(self):
        while self.running:
            self.process_events()
            self.update()
            self.draw()
            self.clock.tick(FPS)
        for job in self.passive_jobs + ([self.modal_job] if self.modal_job else []):
            job.cancel()
        self.transport.stop()
        pygame.quit()


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="CnC three-lane guitar chart editor")
    parser.add_argument("audio", nargs="?", type=Path,
                        help="optional audio file to open")
    parser.add_argument("--fullscreen", action="store_true",
                        help="use the cabinet fullscreen display")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    GuitarChartEditor(args.fullscreen, args.audio).run()


if __name__ == "__main__":
    main()
