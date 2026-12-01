"""Run Spotify Basic Pitch on one audio file and write its note events as JSON.

This script is executed by the chart editor with the *Basic Pitch* Python
(``.basic_pitch_env``, created by ``tools/setup_basic_pitch.py``), because
Basic Pitch only supports Python 3.8-3.11 while the GUI venv may be newer.
It deliberately imports nothing from the GUI.

    python basic_pitch_runner.py <audio> <output.json> [options]
    python basic_pitch_runner.py --selftest
"""

from __future__ import annotations

import argparse
import json
import logging
import os
from pathlib import Path
import sys
import time


# basic_pitch warns at import time about every backend that is not installed
# (CoreML, TensorFlow...).  Only one is needed; keep the editor log clean.
logging.basicConfig(level=logging.ERROR)
os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")


def _say(message):
    print(f"PROGRESS {message}", flush=True)


def _model_path(preferred=None):
    from basic_pitch import ICASSP_2022_MODEL_PATH, build_icassp_2022_model_path
    if preferred:
        try:
            from basic_pitch import FilenameSuffix
            return build_icassp_2022_model_path(FilenameSuffix[preferred])
        except (ImportError, KeyError):
            pass
    return ICASSP_2022_MODEL_PATH


def transcribe(audio_path, onset_threshold=0.4, frame_threshold=0.3,
               minimum_note_ms=58.0, minimum_hz=65.0, maximum_hz=1600.0,
               model=None):
    _say("Basic Pitch modell betöltése")
    from basic_pitch.inference import predict
    started = time.monotonic()
    _say("Hangjegy-felismerés (CPU-n kb. a dal hosszának 15%-a)")
    _output, _midi, events = predict(
        str(audio_path), _model_path(model),
        onset_threshold=onset_threshold,
        frame_threshold=frame_threshold,
        minimum_note_length=minimum_note_ms,
        minimum_frequency=minimum_hz,
        maximum_frequency=maximum_hz,
        melodia_trick=True,
    )
    notes = sorted(
        [round(float(start), 4), round(float(end), 4), int(pitch),
         round(float(amplitude), 4)]
        for start, end, pitch, amplitude, *_bends in events
    )
    _say(f"{len(notes)} hangjegy {time.monotonic() - started:.0f} mp alatt")
    return notes


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("audio", nargs="?", type=Path)
    parser.add_argument("output", nargs="?", type=Path)
    parser.add_argument("--onset", type=float, default=0.4)
    parser.add_argument("--frame", type=float, default=0.3)
    parser.add_argument("--min-note-ms", type=float, default=58.0)
    parser.add_argument("--fmin", type=float, default=65.0)
    parser.add_argument("--fmax", type=float, default=1600.0)
    parser.add_argument("--model", choices=("tf", "coreml", "tflite", "onnx"))
    parser.add_argument("--selftest", action="store_true",
                        help="only check that basic_pitch can be imported")
    args = parser.parse_args(argv)
    if args.selftest:
        import basic_pitch
        path = _model_path(args.model)
        print(f"OK basic_pitch {getattr(basic_pitch, '__version__', '?')} "
              f"Python {sys.version.split()[0]} model {Path(str(path)).name}")
        return 0
    if args.audio is None or args.output is None:
        parser.error("audio and output are required")
    params = {"onset": args.onset, "frame": args.frame,
              "min_note_ms": args.min_note_ms, "fmin": args.fmin, "fmax": args.fmax}
    notes = transcribe(args.audio, args.onset, args.frame, args.min_note_ms,
                       args.fmin, args.fmax, args.model)
    payload = {"version": 1, "engine": "basic-pitch", "source": str(args.audio),
               "params": params, "notes": notes}
    temporary = args.output.with_name(args.output.name + ".tmp")
    temporary.write_text(json.dumps(payload), encoding="utf-8")
    os.replace(temporary, args.output)
    _say("Kész")
    return 0


if __name__ == "__main__":
    sys.exit(main())
