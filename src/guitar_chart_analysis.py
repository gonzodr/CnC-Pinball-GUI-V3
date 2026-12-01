"""Audio analysis behind the guitar chart editor's autochart and BPM tools.

The pipeline follows the way Guitar Hero charts are authored by hand:

1. a tempo map first (BPM + beat offset), because a correct grid is what
   makes a chart feel right;
2. the "expert" layer is a literal transcription of the guitar's picking
   attacks (onsets) on the separated guitar stem;
3. lanes follow the *relative* pitch contour (lowest notes left, highest
   right, repeated pitches stay on the same lane) instead of absolute pitch;
4. held notes become sustains that end a short gap before the next note;
5. easier layers are reductions that keep strong beats and strong attacks.

Everything heavy needs NumPy.  The editor keeps its older pure-Python
heatmap pipeline as a fallback, so the module itself imports without it.
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass, field
import math
import os
from pathlib import Path
import shutil
import subprocess
import wave

try:  # NumPy is optional on the cabinet; the editor falls back without it.
    import numpy as np
    HAVE_NUMPY = True
except ImportError:  # pragma: no cover - exercised only without numpy
    np = None
    HAVE_NUMPY = False


ANALYSIS_SAMPLE_RATE = 22_050
ONSET_FFT_SIZE = 1024
ONSET_HOP = 256
ENVELOPE_HOP_MS = 10.0
LANE_COUNT = 3

# name -> (minimum spacing in beats, minimum spacing in ms, sustain gap in
# beats).  Modelled on the Guitar Hero reduction rules: Hard thins 16th
# streams, Medium keeps eighths or slower, Easy leaves quarter rests.
DENSITY_LEVELS = {
    "expert": (0.23, 70.0, 0.25),
    "hard": (0.45, 140.0, 0.25),
    "medium": (0.90, 260.0, 0.5),
    "easy": (1.80, 480.0, 0.67),
}
DENSITY_ORDER = ("expert", "hard", "medium", "easy")
DENSITY_LABELS = {
    "expert": "EXPERT (minden pengetés)",
    "hard": "HARD (max. nyolcadok)",
    "medium": "MEDIUM (negyedek)",
    "easy": "EASY (félhangjegyek)",
}
LANE_MODES = ("contour", "pattern", "bands")
LANE_MODE_LABELS = {
    "contour": "Hangmagasság-kontúr (GH)",
    "pattern": "Ritmusminta (ütemhez kötött)",
    "bands": "Hangszín-sávok (mély/közép/magas)",
}
SENSITIVITY_LABELS = {0: "Alacsony", 1: "Közepes", 2: "Magas"}
# Attack-strength gates (relative to the song's 98th percentile onset).  On
# dense strumming most weak flux peaks are texture or demucs bleed and land
# on random beat positions, so a weak attack is only kept when it also sits
# on the 1/16 or triplet grid: (always keep >=, keep on-grid >=).
SENSITIVITY_GATES = {0: (1.00, 0.45), 1: (0.70, 0.30), 2: (0.45, 0.18)}
DETECTION_DELTA = 0.06
DETECTION_FLOOR = 0.16
REATTACK_STRENGTH = 0.35


class AnalysisCancelled(RuntimeError):
    """Raised when the user cancels a long analysis job."""


class AnalysisUnavailable(RuntimeError):
    """Raised when NumPy (or an audio decoder) is missing."""


def require_numpy():
    if not HAVE_NUMPY:
        raise AnalysisUnavailable(
            "A pontos elemzeshez NumPy kell: python -m pip install numpy")


def _check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise AnalysisCancelled("Megszakitva")


def _report(progress, value, message):
    if progress is not None:
        progress(float(value), message)


# ---------------------------------------------------------------------------
# Decoding
# ---------------------------------------------------------------------------

def _subprocess_kwargs():
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def _decode_wav_python(path, sample_rate):
    """Tiny no-ffmpeg fallback for 16-bit PCM WAV (cabinet stems)."""
    with wave.open(str(path), "rb") as source:
        channels = source.getnchannels()
        width = source.getsampwidth()
        rate = source.getframerate()
        frames = source.readframes(source.getnframes())
    if width != 2:
        raise RuntimeError("Csak 16 bites WAV dekodolhato ffmpeg nelkul")
    data = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        data = data[: len(data) // channels * channels]
        data = data.reshape(-1, channels).mean(axis=1)
    if rate != sample_rate and len(data) > 1:
        positions = np.arange(0, len(data) * sample_rate / rate) * rate / sample_rate
        data = np.interp(positions, np.arange(len(data)), data).astype(np.float32)
    return data


def _decode_with_pygame(path, sample_rate):
    """No ffmpeg: let SDL_mixer (already used for playback) decode MP3/OGG."""
    try:
        import pygame
    except ImportError as exc:
        raise RuntimeError("Az elemzéshez ffmpeg szükséges") from exc
    init = pygame.mixer.get_init()
    if init is None or abs(init[1]) != 16:
        raise RuntimeError("Az elemzéshez ffmpeg szükséges")
    rate, _size, channels = init
    raw = pygame.mixer.Sound(str(path)).get_raw()
    data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        data = data[: len(data) // channels * channels].reshape(-1, channels).mean(axis=1)
    if rate != sample_rate and len(data) > 1:
        positions = np.arange(0, len(data) * sample_rate / rate) * rate / sample_rate
        data = np.interp(positions, np.arange(len(data)), data).astype(np.float32)
    return data


def decode_audio(path, sample_rate=ANALYSIS_SAMPLE_RATE):
    """Return mono float32 samples in -1..1 (needs ffmpeg or a 16-bit WAV)."""
    require_numpy()
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        if Path(path).suffix.lower() == ".wav":
            return _decode_wav_python(path, sample_rate)
        return _decode_with_pygame(path, sample_rate)
    command = [ffmpeg, "-v", "error", "-i", str(path), "-vn", "-ac", "1",
               "-ar", str(sample_rate), "-f", "s16le", "pipe:1"]
    completed = subprocess.run(command, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, check=False,
                               **_subprocess_kwargs())
    if completed.returncode != 0:
        message = completed.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(message.splitlines()[-1] if message
                           else "Az audio dekodolasa sikertelen")
    payload = completed.stdout[: len(completed.stdout) // 2 * 2]
    return np.frombuffer(payload, dtype="<i2").astype(np.float32) / 32768.0


# ---------------------------------------------------------------------------
# Spectral helpers
# ---------------------------------------------------------------------------

def _frame_signal(samples, frame_size, hop):
    pad = frame_size // 2
    padded = np.pad(samples.astype(np.float32), (pad, pad))
    count = 1 + max(0, (len(padded) - frame_size) // hop)
    return np.lib.stride_tricks.as_strided(
        padded, shape=(count, frame_size),
        strides=(padded.strides[0] * hop, padded.strides[0]),
        writeable=False)


def log_filterbank(sample_rate, fft_size, bands_per_octave=12,
                   fmin=60.0, fmax=8000.0):
    """Triangular log-frequency filterbank (bins x bands), unit-area rows."""
    fmax = min(fmax, sample_rate / 2.0 - 1.0)
    bin_freqs = np.fft.rfftfreq(fft_size, 1.0 / sample_rate)
    count = int(math.floor(math.log2(fmax / fmin) * bands_per_octave)) + 1
    centers = fmin * 2.0 ** (np.arange(count) / bands_per_octave)
    center_bins = np.unique(np.round(centers / bin_freqs[1]).astype(int))
    center_bins = center_bins[(center_bins > 0) & (center_bins < len(bin_freqs) - 1)]
    bank = np.zeros((len(bin_freqs), max(1, len(center_bins) - 2)), np.float32)
    for band in range(1, len(center_bins) - 1):
        left, center, right = center_bins[band - 1:band + 2]
        rising = np.arange(left, center + 1)
        falling = np.arange(center, right + 1)
        if center > left:
            bank[rising, band - 1] = (rising - left) / float(center - left)
        if right > center:
            bank[falling, band - 1] = (right - falling) / float(right - center)
        bank[center, band - 1] = 1.0
        total = bank[:, band - 1].sum()
        if total > 0:
            bank[:, band - 1] /= total
    return bank, centers


def log_spectrogram(samples, sample_rate=ANALYSIS_SAMPLE_RATE,
                    fft_size=ONSET_FFT_SIZE, hop=ONSET_HOP, cancel=None,
                    progress=None, progress_span=(0.0, 1.0)):
    """Logarithmic-magnitude, log-frequency spectrogram (frames x bands)."""
    bank, _centers = log_filterbank(sample_rate, fft_size)
    frames = _frame_signal(samples, fft_size, hop)
    window = np.hanning(fft_size).astype(np.float32)
    result = np.empty((len(frames), bank.shape[1]), np.float32)
    chunk = 2048
    start_progress, end_progress = progress_span
    for start in range(0, len(frames), chunk):
        _check_cancel(cancel)
        block = frames[start:start + chunk] * window
        magnitude = np.abs(np.fft.rfft(block, axis=1)).astype(np.float32)
        result[start:start + chunk] = magnitude @ bank
        if progress is not None and len(frames):
            done = min(1.0, (start + chunk) / len(frames))
            _report(progress, start_progress + (end_progress - start_progress)
                    * done, "Spektrum")
    return np.log10(1.0 + 10.0 * result)


def superflux(spectrogram, lag=2, max_bins=3):
    """SuperFlux onset strength (Boeck & Widmer 2013), vibrato-tolerant."""
    if len(spectrogram) <= lag:
        return np.zeros(len(spectrogram), np.float32)
    reference = spectrogram.copy()
    radius = max_bins // 2
    for shift in range(1, radius + 1):
        reference[:, shift:] = np.maximum(reference[:, shift:],
                                          spectrogram[:, :-shift])
        reference[:, :-shift] = np.maximum(reference[:, :-shift],
                                           spectrogram[:, shift:])
    diff = spectrogram[lag:] - reference[:-lag]
    flux = np.maximum(diff, 0.0).sum(axis=1)
    return np.concatenate([np.zeros(lag, np.float32), flux.astype(np.float32)])


def _moving_max(values, before, after):
    padded = np.pad(values, (before, after), mode="edge")
    view = np.lib.stride_tricks.sliding_window_view(padded, before + after + 1)
    return view.max(axis=1)


def _moving_mean(values, before, after):
    padded = np.pad(values.astype(np.float64), (before, after), mode="edge")
    cumulative = np.concatenate([[0.0], np.cumsum(padded)])
    width = before + after + 1
    return ((cumulative[width:] - cumulative[:-width]) / width)[:len(values)]


def pick_peaks(odf, fps, threshold, pre_max=0.03, post_max=0.03,
               pre_avg=0.10, post_avg=0.07, combine=0.05):
    """Madmom-style adaptive peak picking; returns frame indices."""
    if len(odf) < 3:
        return np.zeros(0, int)
    to_frames = lambda seconds: max(1, int(round(seconds * fps)))
    local_max = _moving_max(odf, to_frames(pre_max), to_frames(post_max))
    local_avg = _moving_mean(odf, to_frames(pre_avg), to_frames(post_avg))
    candidates = np.flatnonzero((odf >= local_max) & (odf >= local_avg + threshold)
                                & (odf > 0))
    peaks = []
    combine_frames = combine * fps
    for index in candidates:
        if peaks and index - peaks[-1] < combine_frames:
            if odf[index] > odf[peaks[-1]]:
                peaks[-1] = index
            continue
        peaks.append(int(index))
    return np.asarray(peaks, int)


def rms_envelope(samples, sample_rate=ANALYSIS_SAMPLE_RATE,
                 hop_ms=ENVELOPE_HOP_MS):
    hop = max(1, int(round(sample_rate * hop_ms / 1000.0)))
    usable = len(samples) // hop * hop
    if usable == 0:
        return np.zeros(0, np.float32)
    blocks = samples[:usable].reshape(-1, hop)
    return np.sqrt((blocks.astype(np.float32) ** 2).mean(axis=1))


def refine_onset_time(samples, sample_rate, approx_seconds,
                      search_before=0.045, search_after=0.040):
    """Move an onset to the steepest rise of a 2 ms energy envelope."""
    hop = max(1, int(sample_rate * 0.002))
    start = int((approx_seconds - search_before) * sample_rate)
    end = int((approx_seconds + search_after) * sample_rate)
    start, end = max(0, start), min(len(samples), end)
    if end - start < hop * 6:
        return approx_seconds
    segment = samples[start:end]
    usable = len(segment) // hop * hop
    envelope = np.sqrt((segment[:usable].reshape(-1, hop) ** 2).mean(axis=1))
    smooth = np.convolve(envelope, np.ones(3) / 3.0, mode="same")
    peak = int(np.argmax(smooth))
    if peak < 2:
        return approx_seconds
    floor = float(smooth[:peak].min())
    level = floor + 0.35 * (float(smooth[peak]) - floor)
    crossing = peak
    while crossing > 0 and smooth[crossing - 1] >= level:
        crossing -= 1
    return (start + crossing * hop) / float(sample_rate)


# ---------------------------------------------------------------------------
# Pitch
# ---------------------------------------------------------------------------

_PITCH_FFT = 8192
_PITCH_MIDI = None


def estimate_pitch(samples, sample_rate, start_seconds, max_seconds=0.093):
    """Return ``(midi, confidence)`` of the dominant tone after an onset.

    Harmonic-sum salience over 82 Hz..1 kHz.  Power chords resolve to their
    root, which is exactly what a contour-based lane mapping needs.
    """
    global _PITCH_MIDI
    begin = int(max(0.0, start_seconds + 0.015) * sample_rate)
    length = int(max(0.035, max_seconds) * sample_rate)
    segment = samples[begin:begin + length]
    if len(segment) < 256 or not np.any(segment):
        return None, 0.0
    windowed = segment * np.hanning(len(segment)).astype(np.float32)
    spectrum = np.abs(np.fft.rfft(windowed, n=_PITCH_FFT))
    bin_hz = sample_rate / float(_PITCH_FFT)
    if _PITCH_MIDI is None:
        _PITCH_MIDI = np.arange(40.0, 84.01, 0.25)
    f0 = 440.0 * 2.0 ** ((_PITCH_MIDI - 69.0) / 12.0)
    harmonics = np.arange(1, 7)
    weights = 0.82 ** (harmonics - 1)
    indices = np.round(np.outer(f0, harmonics) / bin_hz).astype(int)
    indices = np.clip(indices, 1, len(spectrum) - 2)
    peak = np.maximum(np.maximum(spectrum[indices - 1], spectrum[indices]),
                      spectrum[indices + 1])
    salience = (peak * weights).sum(axis=1)
    best = int(np.argmax(salience))
    # Prefer the octave above when it explains the spectrum almost as well:
    # harmonic sums are biased towards sub-octave candidates.
    octave_up = best + 48
    if octave_up < len(salience) and salience[octave_up] >= 0.88 * salience[best]:
        best = octave_up
    median = float(np.median(salience)) or 1e-9
    confidence = float(clamp((salience[best] / median - 1.0) / 6.0, 0.0, 1.0))
    return float(_PITCH_MIDI[best]), confidence


def spectral_centroid_midi(samples, sample_rate, start_seconds, seconds=0.06):
    begin = int(max(0.0, start_seconds) * sample_rate)
    segment = samples[begin:begin + int(seconds * sample_rate)]
    if len(segment) < 128:
        return None
    spectrum = np.abs(np.fft.rfft(segment * np.hanning(len(segment))))
    freqs = np.fft.rfftfreq(len(segment), 1.0 / sample_rate)
    mask = (freqs >= 70) & (freqs <= 3000)
    weights = spectrum[mask]
    if weights.sum() <= 0:
        return None
    centroid = float((freqs[mask] * weights).sum() / weights.sum())
    return 69.0 + 12.0 * math.log2(max(centroid, 1.0) / 440.0)


def clamp(value, low, high):
    return max(low, min(high, value))


# ---------------------------------------------------------------------------
# Analysis result
# ---------------------------------------------------------------------------

@dataclass
class OnsetEvent:
    time_ms: float
    strength: float
    pitch: float | None = None
    pitch_confidence: float = 0.0
    held_ms: float = 0.0
    bands: tuple = (0.0, 0.0, 0.0)


@dataclass
class AudioAnalysis:
    source_path: str
    duration_ms: float
    onsets: list = field(default_factory=list)
    envelope: list = field(default_factory=list)       # 0..1 per 10 ms
    band_energy: list = field(default_factory=list)    # (low, mid, high)/col
    band_hop_ms: float = ENVELOPE_HOP_MS


def _band_energies(spectrogram, centers, frames_per_column):
    """Three-band (80-300, 300-900, 900-3200 Hz) energy, normalized 0..1."""
    edges = ((80, 300), (300, 900), (900, 3200))
    centers = centers[1:spectrogram.shape[1] + 1]
    columns = []
    for low, high in edges:
        mask = (centers >= low) & (centers < high)
        if not np.any(mask):
            columns.append(np.zeros(len(spectrogram), np.float32))
        else:
            columns.append(spectrogram[:, mask].mean(axis=1))
    bands = np.stack(columns, axis=1)
    if frames_per_column > 1:
        usable = len(bands) // frames_per_column * frames_per_column
        bands = bands[:usable].reshape(-1, frames_per_column, 3).mean(axis=1)
    scale = np.percentile(bands, 97, axis=0)
    scale[scale <= 1e-9] = 1.0
    return np.clip(bands / scale, 0.0, 1.0)


def analyze_guitar_audio(path, progress=None, cancel=None,
                         gate_db=30.0, min_gap_ms=55.0, samples=None):
    """Detect picking attacks, their pitch, strength and natural hold time."""
    require_numpy()
    _report(progress, 0.02, "Audio dekodolasa")
    if samples is None:
        samples = decode_audio(path)
    _check_cancel(cancel)
    sample_rate = ANALYSIS_SAMPLE_RATE
    duration_ms = len(samples) * 1000.0 / sample_rate
    if len(samples) < sample_rate // 4:
        return AudioAnalysis(str(path), duration_ms)

    spectrogram = log_spectrogram(samples, cancel=cancel, progress=progress,
                                  progress_span=(0.08, 0.55))
    _bank, centers = log_filterbank(sample_rate, ONSET_FFT_SIZE)
    fps = sample_rate / float(ONSET_HOP)
    odf = superflux(spectrogram)
    positive = odf[odf > 0]
    scale = float(np.percentile(positive, 98)) if len(positive) else 1.0
    odf = odf / max(scale, 1e-9)
    peaks = pick_peaks(odf, fps, DETECTION_DELTA, combine=min_gap_ms / 1000.0)
    peaks = peaks[odf[peaks] >= DETECTION_FLOOR] if len(peaks) else peaks
    _report(progress, 0.62, f"{len(peaks)} attack-jelolt")

    envelope = rms_envelope(samples)
    loud = float(np.percentile(envelope, 95)) if len(envelope) else 0.0
    gate = loud * 10.0 ** (-gate_db / 20.0)
    env_per_second = 1000.0 / ENVELOPE_HOP_MS
    bands = _band_energies(spectrogram, centers, 1)

    raw_events = []
    for frame in peaks:
        seconds = frame / fps
        env_index = int(seconds * env_per_second)
        window = envelope[env_index:env_index + 7]
        if not len(window) or float(window.max()) < gate:
            continue  # quiet demucs leakage (drums/cymbals) in a guitar gap
        raw_events.append((seconds, float(odf[frame]), int(frame)))
    _check_cancel(cancel)

    onsets = []
    total = max(1, len(raw_events))
    for number, (seconds, strength, frame) in enumerate(raw_events):
        if number % 64 == 0:
            _check_cancel(cancel)
            _report(progress, 0.62 + 0.33 * number / total, "Hangmagassag")
        refined = refine_onset_time(samples, sample_rate, seconds)
        next_seconds = (raw_events[number + 1][0] if number + 1 < len(raw_events)
                        else duration_ms / 1000.0)
        span = max(0.035, min(0.093, next_seconds - refined - 0.02))
        pitch, confidence = estimate_pitch(samples, sample_rate, refined, span)
        if pitch is None or confidence < 0.08:
            centroid = spectral_centroid_midi(samples, sample_rate, refined)
            if centroid is not None:
                pitch, confidence = centroid, 0.05
        # A note rings until it decays or the guitar is picked again.  Very
        # weak candidates (texture/bleed) do not end a sustain; the kept next
        # note trims it again in build_chart_events.
        next_attack = next((later[0] for later in raw_events[number + 1:]
                            if later[1] >= REATTACK_STRENGTH),
                           duration_ms / 1000.0)
        held_ms = _held_time_ms(envelope, refined,
                                min(next_attack, refined + 4.0),
                                env_per_second)
        band_values = tuple(float(value) for value in
                            bands[min(len(bands) - 1, frame + 2)])
        onsets.append(OnsetEvent(refined * 1000.0, strength, pitch,
                                 confidence, held_ms, band_values))

    max_level = loud * 1.4 if loud > 0 else 1.0
    display_env = np.clip(envelope / max_level, 0.0, 1.0)
    _report(progress, 1.0, f"{len(onsets)} gitar-attack")
    return AudioAnalysis(
        str(path), duration_ms, onsets,
        envelope=[round(float(value), 3) for value in display_env],
        band_energy=[tuple(round(float(value), 3) for value in row)
                     for row in _band_energies(spectrogram, centers,
                                               max(1, int(round(fps / 100))))],
        band_hop_ms=1000.0 / fps * max(1, int(round(fps / 100))),
    )


def _held_time_ms(envelope, start_seconds, next_seconds, env_per_second,
                  decay_db=18.0):
    """How long the note rings before falling ``decay_db`` below its peak."""
    first = int(start_seconds * env_per_second)
    last = min(len(envelope), int(next_seconds * env_per_second))
    if last - first < 3:
        return max(0.0, (next_seconds - start_seconds) * 1000.0)
    attack = envelope[first:min(last, first + 8)]
    peak = float(attack.max())
    if peak <= 0:
        return 0.0
    floor = peak * 10.0 ** (-decay_db / 20.0)
    body = envelope[first:last]
    below = np.flatnonzero(body < floor)
    peak_index = int(np.argmax(attack))
    below = below[below > peak_index]
    end = int(below[0]) if len(below) else last - first
    return end * 1000.0 / env_per_second


def analysis_from_note_events(notes, duration_ms, source_path="",
                              chord_window_ms=35.0):
    """Turn Basic Pitch ``[start_s, end_s, midi, amplitude]`` notes into onsets.

    Basic Pitch is polyphonic: a strummed chord arrives as several notes with
    (almost) the same start.  They become one pick attack whose pitch is the
    chord's lowest strong note (the root of a power chord), whose hold time
    is the longest ringing chord tone, and whose strength is the loudest
    amplitude normalised so the editor's sensitivity gates keep working.
    Pure Python - the GUI does not need NumPy for this path.
    """
    groups = []
    for start, end, pitch, amplitude in sorted(notes):
        start_ms, end_ms = float(start) * 1000.0, float(end) * 1000.0
        if groups and start_ms - groups[-1]["time"] <= chord_window_ms:
            groups[-1]["notes"].append((end_ms, int(pitch), float(amplitude)))
        else:
            groups.append({"time": start_ms,
                           "notes": [(end_ms, int(pitch), float(amplitude))]})
    if not groups:
        return AudioAnalysis(str(source_path), float(duration_ms))
    loudness = sorted(max(note[2] for note in group["notes"]) for group in groups)
    reference = loudness[min(len(loudness) - 1, int(len(loudness) * 0.9))] or 1.0
    onsets = []
    for group in groups:
        loudest = max(note[2] for note in group["notes"])
        strong = [note for note in group["notes"] if note[2] >= 0.6 * loudest]
        root = min(strong, key=lambda note: note[1])[1]
        held = max(note[0] for note in group["notes"]) - group["time"]
        band = 0 if root < 52 else (1 if root < 64 else 2)
        onsets.append(OnsetEvent(
            group["time"], loudest / reference, float(root), 1.0, max(0.0, held),
            tuple(1.0 if index == band else 0.0 for index in range(3))))
    return AudioAnalysis(str(source_path), float(duration_ms), onsets)


def merge_analyses(primary, secondary, window_ms=35.0, secondary_keep=0.7):
    """Combine two detectors into one "best" onset list.

    ``primary`` (Basic Pitch) decides time, pitch and ring time (measured on
    real songs its attacks sit on the beat grid more often than the DSP
    ones).  An attack both detectors found is confirmed and gets a strength
    bonus, so it survives any reduction.  Attacks only one detector found need to be convincing on
    their own: primary-only ones are slightly weakened, secondary-only ones
    are kept only when strong (``secondary_keep``).
    """
    if primary is None or not primary.onsets:
        return secondary
    if secondary is None or not secondary.onsets:
        return primary
    others = sorted(secondary.onsets, key=lambda onset: onset.time_ms)
    other_times = [onset.time_ms for onset in others]
    used = set()
    merged = []
    for onset in primary.onsets:
        index = bisect.bisect_left(other_times, onset.time_ms)
        best = None
        for candidate in (index - 1, index):
            if 0 <= candidate < len(others) and candidate not in used and \
                    abs(other_times[candidate] - onset.time_ms) <= window_ms:
                if best is None or abs(other_times[candidate] - onset.time_ms) < \
                        abs(other_times[best] - onset.time_ms):
                    best = candidate
        if best is not None:
            used.add(best)
            match = others[best]
            merged.append(OnsetEvent(
                onset.time_ms, min(2.0, max(onset.strength, match.strength) * 1.25),
                onset.pitch, onset.pitch_confidence, onset.held_ms, onset.bands))
        else:
            merged.append(OnsetEvent(onset.time_ms, onset.strength * 0.85,
                                     onset.pitch, onset.pitch_confidence,
                                     onset.held_ms, onset.bands))
    for index, onset in enumerate(others):
        if index not in used and onset.strength >= secondary_keep:
            merged.append(OnsetEvent(onset.time_ms, onset.strength * 0.8,
                                     onset.pitch, onset.pitch_confidence,
                                     onset.held_ms, onset.bands))
    merged.sort(key=lambda onset: onset.time_ms)
    return AudioAnalysis(primary.source_path, max(primary.duration_ms,
                                                  secondary.duration_ms),
                         merged, secondary.envelope or primary.envelope,
                         secondary.band_energy or primary.band_energy,
                         secondary.band_hop_ms if secondary.band_energy
                         else primary.band_hop_ms)


def choose_density(analysis, grid, max_notes_per_second=3.0, sensitivity=1):
    """Densest level whose note rate stays comfortably playable."""
    duration_s = max(1.0, analysis.duration_ms / 1000.0)
    for density in DENSITY_ORDER:
        events = build_chart_events(analysis, grid, density, sensitivity=sensitivity)
        if len(events) / duration_s <= max_notes_per_second or density == "easy":
            return density, events
    return "easy", []


# ---------------------------------------------------------------------------
# Tempo
# ---------------------------------------------------------------------------

@dataclass
class TempoEstimate:
    bpm: float
    beat_offset_ms: int
    confidence: float
    stable: bool = True
    beat_times_ms: list = field(default_factory=list)
    bpm_min: float = 0.0
    bpm_max: float = 0.0
    max_drift_ms: float = 0.0


def _onset_functions(samples, cancel=None, progress=None):
    spectrogram = log_spectrogram(samples, cancel=cancel, progress=progress,
                                  progress_span=(0.1, 0.6))
    _bank, centers = log_filterbank(ANALYSIS_SAMPLE_RATE, ONSET_FFT_SIZE)
    odf = superflux(spectrogram)
    low_bands = int(np.count_nonzero(centers[1:spectrogram.shape[1] + 1] < 180))
    low = superflux(spectrogram[:, :max(2, low_bands)])
    result = []
    for values in (odf, low):
        positive = values[values > 0]
        scale = float(np.percentile(positive, 98)) if len(positive) else 1.0
        result.append(values / max(scale, 1e-9))
    return result


def onset_strength(samples, cancel=None, progress=None):
    return _onset_functions(samples, cancel, progress)[0]


def _coarse_tempo(odf, fps, min_bpm, max_bpm):
    emphasized = np.maximum(0.0, odf - _moving_mean(odf, int(fps * 0.5),
                                                    int(fps * 0.5)))
    centered = emphasized - emphasized.mean()
    size = 1 << int(math.ceil(math.log2(len(centered) * 2)))
    spectrum = np.fft.rfft(centered, n=size)
    autocorrelation = np.fft.irfft(spectrum * np.conj(spectrum), n=size)
    autocorrelation = autocorrelation[:len(centered)]
    if autocorrelation[0] > 0:
        autocorrelation = autocorrelation / autocorrelation[0]

    def ac(lag):
        if lag >= len(autocorrelation) - 1:
            return 0.0
        low = int(lag)
        frac = lag - low
        return float(autocorrelation[low] * (1 - frac)
                     + autocorrelation[low + 1] * frac)

    best_bpm, best_score = 120.0, -1e9
    for bpm in np.arange(min_bpm, max_bpm + 0.01, 0.25):
        lag = 60.0 * fps / bpm
        comb = sum(ac(lag * multiple) / multiple for multiple in (1, 2, 3, 4))
        prior = math.exp(-0.5 * (math.log2(bpm / 120.0) / 0.85) ** 2)
        score = comb * (0.35 + prior)
        if score > best_score:
            best_bpm, best_score = float(bpm), score
    return best_bpm


def track_beats(odf, fps, bpm, tightness=100.0, cancel=None):
    """Dynamic-programming beat tracker (Ellis 2007); returns frame times."""
    period = 60.0 * fps / bpm
    radius = max(1, int(period / 8))
    offsets = np.arange(-radius, radius + 1)
    kernel = np.exp(-0.5 * (offsets / max(1.0, period / 32.0)) ** 2)
    score = np.convolve(odf, kernel, mode="same")
    deviation = float(score.std()) or 1.0
    score = score / deviation
    count = len(score)
    cumulative = score.copy()
    backlink = -np.ones(count, int)
    low, high = int(round(period / 2)), int(round(period * 2))
    steps = np.arange(low, high + 1)
    penalty = -tightness * np.log(steps / period) ** 2
    for frame in range(low, count):
        if frame % 4096 == 0:
            _check_cancel(cancel)
        previous = frame - steps
        valid = previous >= 0
        candidates = cumulative[previous[valid]] + penalty[valid]
        best = int(np.argmax(candidates))
        if candidates[best] > 0:
            cumulative[frame] = score[frame] + candidates[best]
            backlink[frame] = previous[valid][best]
    tail = max(1, int(period))
    frame = int(np.argmax(cumulative[count - tail:])) + count - tail
    beats = [frame]
    while backlink[beats[-1]] >= 0:
        beats.append(int(backlink[beats[-1]]))
    beats = np.asarray(beats[::-1], float)
    # Sub-frame position from the local score maximum (parabolic).
    refined = []
    for value in beats:
        index = int(value)
        if 0 < index < count - 1:
            left, middle, right = score[index - 1:index + 2]
            denominator = left - 2 * middle + right
            shift = 0.5 * (left - right) / denominator if denominator else 0.0
            refined.append(index + clamp(shift, -0.5, 0.5))
        else:
            refined.append(float(index))
    return np.asarray(refined)


def smooth_beats(beat_frames, half_window=4):
    """Local linear fit: removes frame jitter, keeps real tempo drift."""
    if len(beat_frames) < 4:
        return np.asarray(beat_frames, float)
    result = np.empty(len(beat_frames))
    indices = np.arange(len(beat_frames), dtype=float)
    for index in range(len(beat_frames)):
        low = max(0, index - half_window)
        high = min(len(beat_frames), index + half_window + 1)
        x = indices[low:high]
        y = beat_frames[low:high]
        slope, intercept = np.polyfit(x, y, 1)
        fitted = slope * index + intercept
        # Do not drag a beat further than a quarter of a beat.
        limit = 0.25 * slope
        result[index] = beat_frames[index] + clamp(fitted - beat_frames[index],
                                                   -limit, limit)
    return result


def estimate_tempo(samples, sample_rate=ANALYSIS_SAMPLE_RATE,
                   min_bpm=60.0, max_bpm=200.0, cancel=None, progress=None,
                   odf=None, low_odf=None, drift_tolerance_ms=30.0):
    """Tempo map: constant BPM fit plus a tracked (drift-following) beat grid.

    ``stable`` tells whether one constant BPM fits every tracked beat within
    ``drift_tolerance_ms``; band recordings without a click track usually
    drift, then the tracked beats make a far better quantization grid.
    """
    require_numpy()
    fps = sample_rate / float(ONSET_HOP)
    if odf is None:
        odf, low_odf = _onset_functions(samples, cancel=cancel,
                                        progress=progress)
    if low_odf is None:
        low_odf = odf
    if len(odf) < fps * 4:
        raise RuntimeError("Tul rovid a zene a tempofelismereshez")
    _report(progress, 0.65, "Tempo-autokorrelacio")
    coarse = _coarse_tempo(odf, fps, min_bpm, max_bpm)
    _check_cancel(cancel)
    _report(progress, 0.75, "Utemkovetes")
    beats = smooth_beats(track_beats(odf, fps, coarse, cancel=cancel))
    if len(beats) < 8:
        raise RuntimeError("Nem talalhato egyenletes lukteto")

    # Downbeat: the bar phase whose beats carry the most kick energy.
    phase_scores = []
    for phase in range(4):
        frames = beats[phase::4].astype(int)
        frames = frames[(frames >= 0) & (frames < len(low_odf))]
        phase_scores.append(float(low_odf[frames].mean()) if len(frames) else 0.0)
    downbeat_phase = int(np.argmax(phase_scores))
    beats = beats[downbeat_phase:]

    beat_ms = beats / fps * 1000.0 + ODF_LATENCY_MS
    indices = np.arange(len(beat_ms), dtype=float)
    slope, intercept = np.polyfit(indices, beat_ms, 1)
    residual = beat_ms - (slope * indices + intercept)
    max_drift = float(np.abs(residual).max())
    bpm = 60_000.0 / slope
    offset_ms = intercept % (slope * 4)  # a downbeat, as close to 0 as possible
    intervals = np.diff(beat_ms)
    local = 60_000.0 / np.convolve(intervals, np.ones(8) / 8.0, mode="valid") \
        if len(intervals) >= 8 else 60_000.0 / intervals
    on_beat = float(odf[np.clip(beats.astype(int), 0, len(odf) - 1)].mean())
    confidence = clamp((on_beat / (float(odf.mean()) or 1e-9) - 1.0) / 3.0,
                       0.0, 1.0)
    _report(progress, 1.0, f"{bpm:.2f} BPM")
    return TempoEstimate(
        round(float(bpm), 2), int(round(offset_ms)), round(confidence, 2),
        max_drift <= drift_tolerance_ms,
        [int(round(value)) for value in beat_ms],
        round(float(local.min()), 1), round(float(local.max()), 1),
        round(max_drift, 1))


# Measured with synthetic clicks: the SuperFlux peak of a centred 1024-point
# window lines up with the true attack within a few milliseconds.
ODF_LATENCY_MS = 0.0


# ---------------------------------------------------------------------------
# Beat grid (pure Python; shared by the editor and the autocharter)
# ---------------------------------------------------------------------------

class BeatGrid:
    """Constant-BPM grid, or a tracked beat list that follows tempo drift."""

    def __init__(self, bpm=120.0, offset_ms=0.0, beat_times_ms=None,
                 beats_per_bar=4):
        self.bpm = clamp(float(bpm), 20.0, 400.0)
        self.offset_ms = float(offset_ms)
        beats = sorted(float(value) for value in (beat_times_ms or ()))
        self.beats = beats if len(beats) >= 2 else None
        self.beats_per_bar = max(1, int(beats_per_bar))

    @property
    def tracked(self):
        return self.beats is not None

    def beat_position(self, time_ms):
        time_ms = float(time_ms)
        beats = self.beats
        if beats is None:
            return (time_ms - self.offset_ms) * self.bpm / 60_000.0
        if time_ms <= beats[0]:
            return (time_ms - beats[0]) / (beats[1] - beats[0])
        if time_ms >= beats[-1]:
            return len(beats) - 1 + (time_ms - beats[-1]) / (beats[-1] - beats[-2])
        index = bisect.bisect_right(beats, time_ms) - 1
        return index + (time_ms - beats[index]) / (beats[index + 1] - beats[index])

    def time_at(self, position):
        beats = self.beats
        if beats is None:
            return self.offset_ms + position * 60_000.0 / self.bpm
        last = len(beats) - 1
        if position <= 0:
            return beats[0] + position * (beats[1] - beats[0])
        if position >= last:
            return beats[-1] + (position - last) * (beats[-1] - beats[-2])
        index = int(math.floor(position))
        return beats[index] + (position - index) * (beats[index + 1] - beats[index])

    def beat_ms_at(self, time_ms):
        if self.beats is None:
            return 60_000.0 / self.bpm
        position = math.floor(self.beat_position(time_ms))
        return self.time_at(position + 1) - self.time_at(position)

    def bpm_at(self, time_ms):
        return 60_000.0 / max(1.0, self.beat_ms_at(time_ms))

    def quantize(self, time_ms, subdivision, strength=1.0):
        subdivision = max(1, int(subdivision))
        position = self.beat_position(time_ms)
        snapped = self.time_at(round(position * subdivision) / subdivision)
        strength = clamp(float(strength), 0.0, 1.0)
        return float(time_ms) + (snapped - float(time_ms)) * strength

    def step(self, time_ms, subdivision, direction):
        """Next/previous grid line strictly after/before ``time_ms``."""
        subdivision = max(1, int(subdivision))
        position = self.beat_position(time_ms) * subdivision
        target = (math.floor(position + 1e-6) + 1 if direction > 0
                  else math.ceil(position - 1e-6) - 1)
        return self.time_at(target / subdivision)

    def lines(self, start_ms, end_ms, subdivision):
        """Yield ``(time_ms, kind, bar_number)`` for drawing the grid."""
        subdivision = max(1, int(subdivision))
        first = math.floor(self.beat_position(start_ms) * subdivision)
        last = math.ceil(self.beat_position(end_ms) * subdivision)
        if last - first > 4000:
            first = last - 4000
        for index in range(first, last + 1):
            beat_number, remainder = divmod(index, subdivision)
            if remainder:
                kind = "sub"
            elif beat_number % self.beats_per_bar == 0:
                kind = "bar"
            else:
                kind = "beat"
            yield (self.time_at(index / subdivision), kind,
                   beat_number // self.beats_per_bar + 1)


# ---------------------------------------------------------------------------
# From analysis to chart notes
# ---------------------------------------------------------------------------

def _as_grid(grid):
    return grid if isinstance(grid, BeatGrid) else BeatGrid(*grid)


def metric_weight(time_ms, grid):
    """1.0 on bar downbeats, 0.8 on beats, then eighths, triplets, 16ths."""
    grid = _as_grid(grid)
    position = grid.beat_position(time_ms)
    nearest_beat = round(position)
    if abs(position - nearest_beat) <= 0.07:
        return 1.0 if nearest_beat % grid.beats_per_bar == 0 else 0.8
    for division, weight in ((2, 0.5), (3, 0.35), (4, 0.3), (6, 0.2), (8, 0.15)):
        scaled = position * division
        if abs(scaled - round(scaled)) <= 0.07 * division / 2:
            return weight
    return 0.1


def reduce_events(events, grid, density="expert"):
    """Greedy Guitar-Hero-style reduction keeping strong/on-beat notes.

    Notes are ranked by attack strength, metric position (downbeat > beat >
    eighth > sixteenth) and sustain, then accepted while they keep the
    density's minimum spacing from every already accepted note.
    """
    grid = _as_grid(grid)
    min_beats, min_ms, _gap = DENSITY_LEVELS.get(density,
                                                 DENSITY_LEVELS["expert"])
    if not events:
        return []
    strengths = sorted(event.get("strength", 1.0) for event in events)
    reference = strengths[int(len(strengths) * 0.9)] or 1.0

    def priority(event):
        strength = min(1.5, event.get("strength", 1.0) / reference)
        sustain_bonus = 0.35 if event.get("duration_ms", 0) > 0 else 0.0
        return (strength + 1.2 * metric_weight(event["time_ms"], grid)
                + sustain_bonus)

    order = sorted(range(len(events)), key=lambda i: priority(events[i]),
                   reverse=True)
    accepted_times = []
    accepted = []
    for index in order:
        time_ms = events[index]["time_ms"]
        spacing = max(min_ms, min_beats * grid.beat_ms_at(time_ms))
        position = bisect.bisect_left(accepted_times, time_ms)
        neighbours = accepted_times[max(0, position - 1):position + 1]
        if any(abs(time_ms - other) < spacing for other in neighbours):
            continue
        accepted_times.insert(position, time_ms)
        accepted.append(index)
    return [events[index] for index in sorted(accepted)]


def assign_lanes_contour(events, window=8, same_semitones=0.6,
                         phrase_gap_ms=1600.0):
    """Lane = local pitch rank, with contour and repeated-pitch rules.

    Guitar Hero frets are relative: within a riff the lowest note is on the
    left, the highest on the right, a repeated pitch keeps its lane, and a
    rising interval never moves left (and vice versa).
    """
    pitches = [event.get("pitch") for event in events]
    lanes = []
    previous_lane, previous_pitch, previous_time = None, None, None
    for index, event in enumerate(events):
        pitch = pitches[index]
        same_phrase = (previous_time is not None
                       and event["time_ms"] - previous_time <= phrase_gap_ms)
        if pitch is None:
            lane = 1 if previous_lane is None else previous_lane
        elif (same_phrase and previous_pitch is not None
              and abs(pitch - previous_pitch) <= same_semitones):
            lane = previous_lane
        else:
            local = [value for value in
                     pitches[max(0, index - window):index + window + 1]
                     if value is not None]
            below = sum(1 for value in local if value < pitch - same_semitones)
            equal = sum(1 for value in local
                        if abs(value - pitch) <= same_semitones)
            rank = (below + 0.5 * equal) / max(1, len(local))
            lane = 0 if rank < 1 / 3 else (2 if rank > 2 / 3 else 1)
            if same_phrase and previous_pitch is not None:
                if pitch > previous_pitch and lane <= previous_lane:
                    lane = min(2, previous_lane + 1)
                elif pitch < previous_pitch and lane >= previous_lane:
                    lane = max(0, previous_lane - 1)
        lanes.append(lane)
        previous_lane, previous_time = lane, event["time_ms"]
        if pitch is not None:
            previous_pitch = pitch
    return lanes


PATTERN_ON_BEAT = (0, 1, 2, 1)


def assign_lanes_pattern(events, grid, same_semitones=0.6):
    """Playable, music-locked pattern: the beat position chooses the lane."""
    grid = _as_grid(grid)
    lanes = []
    previous_lane, previous_pitch = None, None
    for event in events:
        position = grid.beat_position(event["time_ms"])
        beat = int(math.floor(position + 0.07))
        on_beat = abs(position - round(position)) <= 0.07
        pitch = event.get("pitch")
        if (previous_lane is not None and pitch is not None
                and previous_pitch is not None
                and abs(pitch - previous_pitch) <= same_semitones):
            lane = previous_lane
        elif on_beat or previous_lane is None:
            bar = beat // grid.beats_per_bar
            lane = PATTERN_ON_BEAT[(beat + (bar % 2)) % len(PATTERN_ON_BEAT)]
        else:
            # Off-beats step to a neighbour lane, following the pitch
            # direction when it is known.
            up = pitch is not None and previous_pitch is not None \
                and pitch > previous_pitch
            lane = previous_lane + (1 if up else -1)
            if lane < 0 or lane > 2:
                lane = previous_lane - (1 if up else -1)
        lanes.append(int(clamp(lane, 0, 2)))
        previous_lane = lanes[-1]
        if pitch is not None:
            previous_pitch = pitch
    return lanes


def assign_lanes_bands(events):
    lanes = []
    previous = None
    for event in events:
        strengths = list(event.get("bands") or (0.0, 0.0, 0.0))
        ordered = sorted(range(3), key=strengths.__getitem__, reverse=True)
        lane = ordered[0]
        if lane == previous:
            lane = ordered[1]
        lanes.append(lane)
        previous = lane
    return lanes


def grid_deviation_ms(time_ms, grid):
    """Distance to the nearest 1/16 or 1/8-triplet grid line."""
    return min(abs(time_ms - grid.quantize(time_ms, subdivision))
               for subdivision in (4, 6))


def build_chart_events(analysis, grid, density="expert",
                       lane_mode="contour", sustains=True, sensitivity=1,
                       start_ms=None, end_ms=None, min_sustain_ms=320.0):
    """Turn an :class:`AudioAnalysis` into ``{time_ms, lane, duration_ms}``.

    Times are the raw detected attacks; the editor quantizes them to its own
    grid and keeps them as ``raw_time_ms`` for lossless re-quantization.
    """
    grid = _as_grid(grid)
    strong_gate, grid_gate = SENSITIVITY_GATES.get(int(sensitivity),
                                                   SENSITIVITY_GATES[1])
    events = []
    for onset in analysis.onsets:
        if start_ms is not None and onset.time_ms < start_ms:
            continue
        if end_ms is not None and onset.time_ms > end_ms:
            continue
        if onset.strength < strong_gate:
            tolerance = min(32.0, 0.12 * grid.beat_ms_at(onset.time_ms))
            if (onset.strength < grid_gate
                    or grid_deviation_ms(onset.time_ms, grid) > tolerance):
                continue
        events.append({
            "time_ms": float(onset.time_ms),
            "strength": float(onset.strength),
            "pitch": onset.pitch,
            "bands": onset.bands,
            "held_ms": float(onset.held_ms),
            "duration_ms": 0.0,
        })
    if not events:
        return []
    if sustains:
        for event in events:
            threshold = max(min_sustain_ms,
                            0.75 * grid.beat_ms_at(event["time_ms"]))
            if event["held_ms"] >= threshold:
                event["duration_ms"] = event["held_ms"]
    events = reduce_events(events, grid, density)

    if lane_mode == "pattern":
        lanes = assign_lanes_pattern(events, grid)
    elif lane_mode == "bands":
        lanes = assign_lanes_bands(events)
    else:
        lanes = assign_lanes_contour(events)

    _min_beats, _min_ms, gap_beats = DENSITY_LEVELS.get(
        density, DENSITY_LEVELS["expert"])
    result = []
    for index, event in enumerate(events):
        duration = event["duration_ms"]
        if duration > 0:
            beat_ms = grid.beat_ms_at(event["time_ms"])
            gap_ms = max(70.0, gap_beats * beat_ms)
            next_time = (events[index + 1]["time_ms"] if index + 1 < len(events)
                         else analysis.duration_ms)
            duration = min(duration, next_time - gap_ms - event["time_ms"])
            if duration < max(min_sustain_ms * 0.8, 0.5 * beat_ms):
                duration = 0.0
        result.append({"time_ms": int(round(event["time_ms"])),
                       "lane": int(lanes[index]),
                       "duration_ms": int(round(max(0.0, duration))),
                       "strength": round(event["strength"], 3)})
    return result


# ---------------------------------------------------------------------------
# Display helpers (with or without NumPy)
# ---------------------------------------------------------------------------

def waveform_envelope(path, hop_ms=ENVELOPE_HOP_MS, samples=None):
    """0..1 RMS envelope per ``hop_ms`` for the editor's waveform strip."""
    require_numpy()
    if samples is None:
        samples = decode_audio(path)
    envelope = rms_envelope(samples, hop_ms=hop_ms)
    if not len(envelope):
        return []
    level = float(np.percentile(envelope, 98)) * 1.15 or 1.0
    return [round(float(value), 3)
            for value in np.clip(envelope / level, 0.0, 1.0)]


def validate_notes(notes, duration_ms=0.0, min_gap_ms=45):
    """Return ``[(time_ms, message)]`` problems the game would not like."""
    problems = []
    ordered = sorted(notes, key=lambda note: (note["time_ms"], note["lane"]))
    last_by_lane = {}
    previous = None
    for note in ordered:
        time_ms = note["time_ms"]
        lane = note["lane"]
        if previous is not None:
            gap = time_ms - previous["time_ms"]
            if 0 < gap < min_gap_ms:
                problems.append((time_ms, f"Tul kozeli note-ok ({gap} ms)"))
        before = last_by_lane.get(lane)
        if before is not None:
            end = before["time_ms"] + before.get("duration_ms", 0)
            if before.get("duration_ms", 0) > 0 and end > time_ms - 20:
                problems.append((before["time_ms"],
                                 "A sustain belelog a kovetkezo note-ba"))
            elif time_ms == before["time_ms"]:
                problems.append((time_ms, "Duplikalt note"))
        if duration_ms and time_ms + note.get("duration_ms", 0) > duration_ms + 5:
            problems.append((time_ms, "A note a zene vege utan van"))
        last_by_lane[lane] = note
        previous = note
    return problems


def detect_tempo_from_file(path, progress=None, cancel=None):
    samples = decode_audio(path)
    _check_cancel(cancel)
    return estimate_tempo(samples, cancel=cancel, progress=progress)


def python_envelope(samples, sample_rate, hop_ms=ENVELOPE_HOP_MS):
    """NumPy-free envelope for the waveform strip (array('h') input)."""
    hop = max(1, int(sample_rate * hop_ms / 1000.0))
    stride = max(1, hop // 32)
    values = []
    for start in range(0, len(samples) - hop + 1, hop):
        block = samples[start:start + hop:stride]
        values.append(math.sqrt(sum(value * value for value in block)
                                / max(1, len(block))))
    if not values:
        return []
    level = sorted(values)[int(len(values) * 0.98)] * 1.15 or 1.0
    return [round(min(1.0, value / level), 3) for value in values]


