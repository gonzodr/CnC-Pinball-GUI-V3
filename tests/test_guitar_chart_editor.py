"""Quantization and chart persistence contracts."""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import guitar_chart_editor
from guitar_chart_editor import (
    ChartDocument,
    GuitarChartEditor,
    build_activity_envelope,
    candidates_from_guitar_heatmap,
    detect_note_candidates,
    ensure_guitar_stem,
    ensure_playback_stems,
    quantize_time_ms,
)
import wave
from unittest import mock


class GuitarChartEditorTests(unittest.TestCase):
    def test_quantize_uses_bpm_subdivision_and_beat_offset(self):
        # 120 BPM, sixteenth grid = 125 ms.  A 1088 ms take becomes 1125 ms.
        self.assertEqual(quantize_time_ms(1088, 120, 0, 4), 1125)
        self.assertEqual(quantize_time_ms(1188, 120, 63, 4), 1188)

    def test_input_latency_is_removed_before_quantizing(self):
        with tempfile.TemporaryDirectory() as directory:
            audio = Path(directory) / "song.ogg"
            document = ChartDocument(audio)
            document.input_latency_ms = 40
            note_id = document.add_note(1, 1160)
            self.assertEqual(document.find_note(note_id)["time_ms"], 1125)
            self.assertEqual(document.find_note(note_id)["raw_time_ms"], 1160)

    def test_short_press_is_tap_and_long_press_is_quantized_sustain(self):
        with tempfile.TemporaryDirectory() as directory:
            document = ChartDocument(Path(directory) / "song.ogg")
            tap = document.add_note(0, 1002)
            document.finish_note(tap, 1090)
            self.assertEqual(document.find_note(tap)["duration_ms"], 0)
            sustain = document.add_note(2, 2002)
            document.finish_note(sustain, 2510)
            self.assertEqual(document.find_note(sustain)["duration_ms"], 500)

    def test_save_load_preserves_raw_and_corrected_times(self):
        with tempfile.TemporaryDirectory() as directory:
            audio = Path(directory) / "solo.ogg"
            document = ChartDocument(audio)
            document.bpm = 100
            document.beat_offset_ms = 37
            note_id = document.add_note(2, 1000)
            document.finish_note(note_id, 1450)
            document.save()
            payload = json.loads(document.chart_path.read_text(encoding="utf-8"))
            self.assertNotIn("_id", payload["notes"][0])
            loaded = ChartDocument(audio)
            self.assertEqual(loaded.notes[0]["raw_time_ms"], 1000)
            self.assertEqual(loaded.notes[0]["time_ms"], document.notes[0]["time_ms"])
            self.assertEqual(loaded.bpm, 100)

    def test_note_edges_can_be_resized_independently(self):
        with tempfile.TemporaryDirectory() as directory:
            document = ChartDocument(Path(directory) / "solo.ogg")
            document.quantize_enabled = False
            note_id = document.add_note(1, 1000)
            document.resize_note_end(note_id, 1600)
            note = document.find_note(note_id)
            self.assertEqual((note["time_ms"], note["duration_ms"]), (1000, 600))

            document.resize_note_start(note_id, 800)
            note = document.find_note(note_id)
            self.assertEqual((note["time_ms"], note["duration_ms"]), (800, 800))
            self.assertEqual(note["raw_time_ms"] + note["raw_duration_ms"], 1600)

    def test_auto_candidates_detect_separated_attacks(self):
        sample_rate = 4000
        samples = [0] * (sample_rate * 2)
        for start in (800, 2400, 5200):
            for index in range(start, start + 180):
                samples[index] = 12_000 if index % 2 else -12_000
        candidates = detect_note_candidates(samples, sample_rate, min_gap_ms=90)
        times = [time_ms for time_ms, _lane in candidates]
        self.assertGreaterEqual(len(times), 2)
        self.assertTrue(any(abs(value - 200) < 60 for value in times))
        self.assertTrue(any(abs(value - 600) < 60 for value in times))

    def test_generated_notes_are_one_undo_operation(self):
        with tempfile.TemporaryDirectory() as directory:
            document = ChartDocument(Path(directory) / "solo.ogg")
            added = document.add_generated_notes(((1000, 0), (1500, 2)))
            self.assertEqual(added, 2)
            self.assertEqual(len(document.notes), 2)
            self.assertTrue(document.undo())
            self.assertEqual(document.notes, [])

    def test_guitar_heatmap_generates_timed_multilane_sequence(self):
        heatmap = [(0.05, 0.05, 0.05) for _index in range(101)]
        heatmap[20] = (0.95, 0.08, 0.06)
        heatmap[50] = (0.08, 0.95, 0.06)
        heatmap[80] = (0.08, 0.06, 0.95)
        candidates = candidates_from_guitar_heatmap(
            heatmap, duration_ms=1000, min_gap_ms=80)
        self.assertEqual([lane for _time, lane in candidates], [0, 1, 2])
        self.assertEqual(
            [time_ms for time_ms, _lane in candidates],
            [200, 500, 800],
        )

    def test_companion_guitar_stem_is_preferred_without_running_ai(self):
        with tempfile.TemporaryDirectory() as directory:
            audio = Path(directory) / "song.wav"
            companion = Path(directory) / "song.guitar.wav"
            audio.touch()
            companion.touch()
            self.assertEqual(ensure_guitar_stem(audio), companion)

    def test_portable_playback_stem_pair_is_preferred_without_running_ai(self):
        with tempfile.TemporaryDirectory() as directory:
            audio = Path(directory) / "song.wav"
            guitar = Path(directory) / "song.guitar.wav"
            backing = Path(directory) / "song.no_guitar.wav"
            for path in (audio, guitar, backing):
                path.touch()
            self.assertEqual(
                ensure_playback_stems(audio),
                (guitar.resolve(), backing.resolve()),
            )

    def test_quiet_stem_leakage_cannot_create_notes(self):
        heatmap = [(0.05, 0.05, 0.05) for _index in range(101)]
        heatmap[20] = (0.95, 0.08, 0.06)  # loud guitar attack
        heatmap[50] = (0.08, 0.95, 0.06)  # spectral leak in a guitar gap
        activity = [0.0] * 101
        activity[19:22] = (0.3, 0.9, 0.5)
        activity[49:52] = (0.01, 0.03, 0.01)
        candidates = candidates_from_guitar_heatmap(
            heatmap, 1000, min_gap_ms=80, activity=activity)
        self.assertEqual(candidates, [(200, 0)])

    def test_activity_envelope_preserves_loud_and_quiet_regions(self):
        samples = [0] * 100 + [10_000] * 100
        activity = build_activity_envelope(samples, 10)
        self.assertLess(max(activity[:3]), 0.05)
        self.assertGreater(min(activity[-3:]), 0.9)

    def test_ctrl_s_is_save_not_middle_lane_note(self):
        editor = object.__new__(GuitarChartEditor)
        with tempfile.TemporaryDirectory() as directory:
            document = ChartDocument(Path(directory) / "solo.ogg")
            editor.document = document
            editor.held_notes = {}
            editor.set_status = lambda *args, **kwargs: None
            event = type("KeyEvent", (), {
                "key": __import__("pygame").K_s,
                "mod": __import__("pygame").KMOD_CTRL,
            })()
            editor.handle_editor_keydown(event)
            self.assertTrue(document.chart_path.is_file())
            self.assertEqual(document.notes, [])


def write_wav(path, seconds=1.0, rate=8000):
    """Small silent 16-bit mono WAV with a real duration header."""
    with wave.open(str(path), "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(rate)
        target.writeframes(b"\0\0" * int(rate * seconds))
    return path


class StemAndFileTests(unittest.TestCase):
    def test_browser_lists_masters_but_not_stems_or_hidden_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "album").mkdir()
            (root / ".stem_cache").mkdir()
            for name in ("song.wav", "song.guitar.wav", "song.no_guitar.wav",
                         "album/solo.mp3", "album/solo.guitar.wav",
                         ".stem_cache/x.wav", "notes.txt", "cover.png"):
                (root / name).touch()
            names = [path.relative_to(root).as_posix()
                     for path in guitar_chart_editor.list_song_files(root)]
            self.assertEqual(names, ["album/solo.mp3", "song.wav"])

    def test_stem_cache_key_separates_same_named_songs(self):
        songs = guitar_chart_editor.SONGS_DIR
        first = guitar_chart_editor.stem_cache_key(songs / "a" / "solo.wav")
        second = guitar_chart_editor.stem_cache_key(songs / "b" / "solo.wav")
        self.assertNotEqual(first, second)
        self.assertTrue(first.startswith("solo-"))
        self.assertEqual(first, guitar_chart_editor.stem_cache_key(
            songs / "a" / "solo.wav"))

    def test_stale_companion_stem_is_rebuilt(self):
        with tempfile.TemporaryDirectory() as directory:
            audio = write_wav(Path(directory) / "song.wav", 1.0)
            guitar = write_wav(Path(directory) / "song.guitar.wav", 1.0)
            backing = write_wav(Path(directory) / "song.no_guitar.wav", 1.0)
            old = audio.stat().st_mtime - 3600
            os.utime(guitar, (old, old))
            os.utime(backing, (old, old))
            self.assertFalse(guitar_chart_editor.stem_is_current(guitar, audio))
            with mock.patch.object(guitar_chart_editor, "STEM_CACHE_DIR",
                                   Path(directory) / ".cache"), \
                    mock.patch.object(guitar_chart_editor, "_run_guitar_separation",
                                      side_effect=RuntimeError("demucs called")):
                with self.assertRaisesRegex(RuntimeError, "demucs called"):
                    ensure_playback_stems(audio)

    def test_companion_with_different_length_is_not_current(self):
        with tempfile.TemporaryDirectory() as directory:
            audio = write_wav(Path(directory) / "song.wav", 2.0)
            guitar = write_wav(Path(directory) / "song.guitar.wav", 1.0)
            self.assertFalse(guitar_chart_editor.stem_is_current(guitar, audio))

    def test_missing_demucs_gives_install_hint(self):
        with tempfile.TemporaryDirectory() as directory:
            audio = write_wav(Path(directory) / "song.wav", 0.5)
            with mock.patch.object(guitar_chart_editor, "STEM_CACHE_DIR",
                                   Path(directory) / ".cache"), \
                    mock.patch.object(guitar_chart_editor, "find_demucs_command",
                                      return_value=None):
                with self.assertRaisesRegex(RuntimeError, "setup_basic_pitch"):
                    ensure_guitar_stem(audio)

    def test_failed_demucs_reports_log_line_and_cancel_kills_process(self):
        with tempfile.TemporaryDirectory() as directory:
            audio = write_wav(Path(directory) / "song.wav", 0.5)
            failing = [sys.executable, "-c",
                       "import sys; print('RuntimeError: model missing'); sys.exit(3)"]
            with mock.patch.object(guitar_chart_editor, "STEM_CACHE_DIR",
                                   Path(directory) / ".cache"), \
                    mock.patch.object(guitar_chart_editor, "find_demucs_command",
                                      return_value=failing):
                with self.assertRaisesRegex(RuntimeError, "model missing"):
                    guitar_chart_editor._run_guitar_separation(audio)
                log = guitar_chart_editor.stem_cache_dir(audio) / "demucs.log"
                self.assertIn("model missing", log.read_text(encoding="utf-8"))

            import threading
            cancel = threading.Event()
            cancel.set()
            sleeper = [sys.executable, "-c", "import time; time.sleep(30)"]
            with mock.patch.object(guitar_chart_editor, "STEM_CACHE_DIR",
                                   Path(directory) / ".cache"), \
                    mock.patch.object(guitar_chart_editor, "find_demucs_command",
                                      return_value=sleeper):
                with self.assertRaises(guitar_chart_editor.StemCancelled):
                    guitar_chart_editor._run_guitar_separation(
                        audio, cancel_event=cancel)

    def test_wav_duration_probe_reads_header(self):
        with tempfile.TemporaryDirectory() as directory:
            audio = write_wav(Path(directory) / "song.wav", 1.5)
            self.assertAlmostEqual(
                guitar_chart_editor.probe_duration_ms(audio), 1500.0, delta=1)


class ChartDocumentFeatureTests(unittest.TestCase):
    def test_undo_restores_tempo_grid_and_latency(self):
        with tempfile.TemporaryDirectory() as directory:
            document = ChartDocument(Path(directory) / "song.ogg")
            document.checkpoint()
            document.bpm, document.subdivision = 90.0, 3
            document.input_latency_ms = 25
            document.beat_times_ms = [0, 600, 1200]
            self.assertTrue(document.undo())
            self.assertEqual((document.bpm, document.subdivision,
                              document.input_latency_ms, document.beat_times_ms),
                             (120.0, 4, 0, None))

    def test_extra_fields_round_trip_and_runtime_loader_accepts_them(self):
        import harleycaster_solo
        with tempfile.TemporaryDirectory() as directory:
            audio = write_wav(Path(directory) / "song.wav", 3.0)
            document = ChartDocument(audio)
            document.artist = "Cheech & Chong"
            document.cover = "song.cover.png"
            document.duration_ms = 3000.0
            document.sections = [{"time_ms": 500, "name": "Intro"}]
            document.beat_times_ms = [0, 500, 1000, 1500, 2000]
            document.extra = {"future_field": {"keep": True}}
            document.add_generated_notes([{"time_ms": 1000, "lane": 2,
                                           "duration_ms": 600}, (1500, 0)])
            document.save()
            loaded = ChartDocument(audio)
            self.assertEqual(loaded.artist, "Cheech & Chong")
            self.assertEqual(loaded.cover, "song.cover.png")
            self.assertEqual(loaded.sections[0]["name"], "Intro")
            self.assertEqual(loaded.beat_times_ms[-1], 2000)
            self.assertEqual(loaded.extra, {"future_field": {"keep": True}})
            self.assertEqual(loaded.notes[0]["duration_ms"], 625)  # 1/16 grid
            _data, notes, path, duration = harleycaster_solo.load_chart(
                document.chart_path)
            self.assertEqual([(note.at, note.lane) for note in notes],
                             [(1.0, 2), (1.5, 0)])
            self.assertEqual(path.name, "song.wav")
            self.assertAlmostEqual(duration, 3.0, places=2)

    def test_tracked_beat_grid_quantizes_with_tempo_drift(self):
        with tempfile.TemporaryDirectory() as directory:
            document = ChartDocument(Path(directory) / "song.ogg")
            # Beats slow down from 500 ms to 600 ms apart.
            document.beat_times_ms = [0, 500, 1000, 1600, 2200]
            document.subdivision = 2
            note_id = document.add_note(0, 1890)
            self.assertEqual(document.find_note(note_id)["time_ms"], 1900)

    def test_copy_paste_keeps_rhythm_in_beats(self):
        with tempfile.TemporaryDirectory() as directory:
            document = ChartDocument(Path(directory) / "song.ogg")
            document.add_generated_notes([(0, 0), (250, 1),
                                          {"time_ms": 500, "lane": 2,
                                           "duration_ms": 500}])
            document.selection = {note["_id"] for note in document.notes}
            clip = document.copy_selection()
            ids = document.paste(clip, 2000)
            pasted = sorted((document.find_note(i)["time_ms"],
                             document.find_note(i)["lane"],
                             document.find_note(i)["duration_ms"]) for i in ids)
            self.assertEqual(pasted, [(2000, 0, 0), (2250, 1, 0), (2500, 2, 500)])
            self.assertTrue(document.undo())
            self.assertEqual(len(document.notes), 3)

    def test_selection_lane_change_mirror_and_nudge(self):
        with tempfile.TemporaryDirectory() as directory:
            document = ChartDocument(Path(directory) / "song.ogg")
            document.add_generated_notes([(1000, 0), (1500, 1)])
            document.selection = {note["_id"] for note in document.notes}
            self.assertTrue(document.change_selection_lane(1))
            self.assertFalse(document.change_selection_lane(1))  # lane 3
            document.mirror_selection()
            self.assertEqual(sorted(note["lane"] for note in document.notes), [0, 1])
            document.nudge_selection(1)
            self.assertEqual([note["time_ms"] for note in document.notes],
                             [1125, 1625])

    def test_region_replace_keeps_notes_outside(self):
        with tempfile.TemporaryDirectory() as directory:
            document = ChartDocument(Path(directory) / "song.ogg")
            document.add_generated_notes([(500, 0), (1500, 1), (2500, 2)])
            document.add_generated_notes([(1750, 0)], replace=True,
                                         region=(1000, 2000))
            self.assertEqual([(n["time_ms"], n["lane"]) for n in document.notes],
                             [(500, 0), (1750, 0), (2500, 2)])

    def test_autosave_is_written_detected_and_removed_by_save(self):
        with tempfile.TemporaryDirectory() as directory:
            document = ChartDocument(Path(directory) / "song.ogg")
            document.add_note(1, 1000)
            document.write_autosave()
            self.assertTrue(document.has_newer_autosave())
            restored = ChartDocument(Path(directory) / "song.ogg")
            restored.load(restored.autosave_path)
            self.assertEqual(len(restored.notes), 1)
            document.save()
            self.assertFalse(document.autosave_path.exists())
            document.add_note(0, 2000)
            document.save()
            self.assertTrue(document.backup_path.is_file())

    def test_generated_notes_ignore_input_latency(self):
        with tempfile.TemporaryDirectory() as directory:
            document = ChartDocument(Path(directory) / "song.ogg")
            document.input_latency_ms = 60
            document.add_generated_notes([(1000, 1)])
            note = document.notes[0]
            self.assertEqual(note["time_ms"], 1000)
            document.requantize_all()
            self.assertEqual(document.notes[0]["time_ms"], 1000)

    def test_cover_image_is_cropped_scaled_and_saved(self):
        import pygame
        with tempfile.TemporaryDirectory() as directory:
            audio = Path(directory) / "song.ogg"
            source = Path(directory) / "photo.png"
            image = pygame.Surface((300, 200))
            image.fill((200, 30, 30))
            pygame.image.save(image, str(source))
            target = guitar_chart_editor.save_cover_image(source, audio, size=64)
            self.assertEqual(target.name, "song.cover.png")
            self.assertEqual(pygame.image.load(str(target)).get_size(), (64, 64))
            self.assertEqual(guitar_chart_editor.find_existing_cover(audio), target)


class EditorInteractionTests(unittest.TestCase):
    def test_record_copy_paste_and_undo_through_the_keyboard(self):
        import pygame
        with tempfile.TemporaryDirectory() as directory:
            songs = Path(directory)
            audio = write_wav(songs / "riff.wav", 4.0)
            with mock.patch.object(guitar_chart_editor, "SONGS_DIR", songs), \
                    mock.patch.object(guitar_chart_editor, "STEM_CACHE_DIR",
                                      songs / ".stem_cache"):
                editor = GuitarChartEditor(False, audio)
                try:
                    self.assertEqual(editor.mode, "editor")
                    document = editor.document

                    def key(code, mod=0, up=True):
                        down = pygame.event.Event(pygame.KEYDOWN, key=code, mod=mod)
                        editor.handle_editor_keydown(down)
                        if up:
                            editor.handle_editor_keyup(
                                pygame.event.Event(pygame.KEYUP, key=code, mod=mod))

                    editor.seek(1000)
                    key(pygame.K_a)
                    editor.seek(1250)
                    key(pygame.K_d)
                    self.assertEqual([(n["time_ms"], n["lane"]) for n in document.notes],
                                     [(1000, 0), (1250, 2)])
                    key(pygame.K_a, pygame.KMOD_CTRL)
                    key(pygame.K_c, pygame.KMOD_CTRL)
                    editor.seek(3000)
                    key(pygame.K_v, pygame.KMOD_CTRL)
                    self.assertEqual(len(document.notes), 4)
                    self.assertEqual(sorted(n["time_ms"] for n in document.notes)[2:],
                                     [3000, 3250])
                    key(pygame.K_z, pygame.KMOD_CTRL)
                    self.assertEqual(len(document.notes), 2)
                    key(pygame.K_m)  # mirror the (restored, unselected) chart
                    self.assertEqual(sorted(n["lane"] for n in document.notes), [0, 2])
                    editor.draw()
                    key(pygame.K_s, pygame.KMOD_CTRL)
                    self.assertTrue(document.chart_path.is_file())
                    self.assertFalse(document.dirty)
                    editor.close_song()
                    self.assertEqual([path.name for path in editor.files], ["riff.wav"])
                    editor.draw()
                finally:
                    for job in editor.passive_jobs:
                        job.cancel()
                    pygame.display.quit()


class EditorMouseTests(unittest.TestCase):
    def _editor(self, directory):
        songs = Path(directory)
        audio = write_wav(songs / "riff.wav", 4.0)
        patches = [mock.patch.object(guitar_chart_editor, "SONGS_DIR", songs),
                   mock.patch.object(guitar_chart_editor, "STEM_CACHE_DIR",
                                     songs / ".stem_cache")]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        editor = GuitarChartEditor(False, audio)
        self.addCleanup(lambda: [job.cancel() for job in editor.passive_jobs])
        return editor

    @staticmethod
    def _drag(editor, start, end, mods=0):
        import pygame
        pygame.key.set_mods(mods)
        try:
            editor.handle_mouse_down(pygame.event.Event(
                pygame.MOUSEBUTTONDOWN, button=1, pos=start))
            middle = ((start[0] + end[0]) // 2, (start[1] + end[1]) // 2)
            for position in (middle, end):
                editor.handle_mouse_motion(pygame.event.Event(
                    pygame.MOUSEMOTION, pos=position, rel=(0, 0), buttons=(1, 0, 0)))
            editor.handle_mouse_up(pygame.event.Event(
                pygame.MOUSEBUTTONUP, button=1, pos=end))
        finally:
            pygame.key.set_mods(0)

    def test_play_after_song_end_restarts_from_the_beginning(self):
        with tempfile.TemporaryDirectory() as directory:
            editor = self._editor(directory)
            transport = editor.transport
            transport.stop(transport.duration_ms)   # what reaching the end does
            ok, _message = transport.play()
            self.assertTrue(ok)
            self.assertLess(transport.current_ms(), 500)
            transport.stop()

    def test_dragging_empty_lane_scrolls_the_board(self):
        with tempfile.TemporaryDirectory() as directory:
            editor = self._editor(directory)
            editor.seek(2000)
            y = editor.lane_rect(1).centery
            x = int(editor.playhead_x)
            self._drag(editor, (x, y), (x - 100, y))
            expected = 2000 + 100 / editor.TIMELINE.w * editor.view_span_ms
            self.assertAlmostEqual(editor.cursor_ms(), expected, delta=30)
            self.assertIsNone(editor.box_select)

    def test_note_drag_locks_to_lane_or_time_axis(self):
        with tempfile.TemporaryDirectory() as directory:
            editor = self._editor(directory)
            document = editor.document
            document.add_generated_notes([(2000, 0)])
            editor.seek(2000)
            note = document.notes[0]
            x = editor.time_to_x(2000)
            # Mostly vertical, with some sideways wobble: only the lane moves.
            self._drag(editor, (x, editor.lane_rect(0).centery),
                       (x + 40, editor.lane_rect(2).centery))
            self.assertEqual((note["time_ms"], note["lane"]), (2000, 2))
            # Mostly horizontal with a little vertical drift: lane stays.
            x = editor.time_to_x(2000)
            target_x = editor.time_to_x(3000)
            y = editor.lane_rect(2).centery
            self._drag(editor, (x, y), (target_x, y - 35))   # ends over lane 1
            self.assertEqual((note["time_ms"], note["lane"]), (3000, 2))

    def test_ctrl_drag_still_box_selects(self):
        import pygame
        with tempfile.TemporaryDirectory() as directory:
            editor = self._editor(directory)
            document = editor.document
            document.add_generated_notes([(2000, 0), (2250, 2)])
            editor.seek(2000)
            timeline = editor.TIMELINE
            self._drag(editor, (editor.time_to_x(1800), timeline.y + 2),
                       (editor.time_to_x(2400), timeline.bottom - 2),
                       pygame.KMOD_CTRL)
            self.assertEqual(len(document.selection), 2)


class BasicPitchRunnerTests(unittest.TestCase):
    def test_runner_output_is_cached_and_missing_install_gives_hint(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            audio = write_wav(root / "song.wav", 1.0)
            stem = write_wav(root / "song.guitar.wav", 1.0)
            fake = root / "fake_runner.py"
            fake.write_text(
                "import json, sys\n"
                "args = sys.argv[1:]\n"
                "print('PROGRESS working', flush=True)\n"
                "params = {'onset': float(args[3]), 'frame': float(args[5]),\n"
                "          'min_note_ms': float(args[7]), 'fmin': float(args[9]),\n"
                "          'fmax': float(args[11])}\n"
                "json.dump({'params': params, 'notes': [[0.5, 0.9, 45, 0.6]]},\n"
                "          open(args[1], 'w'))\n", encoding="utf-8")
            with mock.patch.object(guitar_chart_editor, "STEM_CACHE_DIR", root / ".c"), \
                    mock.patch.object(guitar_chart_editor, "BASIC_PITCH_RUNNER", fake), \
                    mock.patch.object(guitar_chart_editor, "find_basic_pitch_python",
                                      return_value=Path(sys.executable)):
                seen = []
                notes = guitar_chart_editor.run_basic_pitch(
                    audio, stem, lambda *values: seen.append(values[2]))
                self.assertEqual(notes, [[0.5, 0.9, 45, 0.6]])
                fake.write_text("raise SystemExit('must not run again')",
                                encoding="utf-8")
                self.assertEqual(guitar_chart_editor.run_basic_pitch(audio, stem),
                                 notes)
            with mock.patch.object(guitar_chart_editor, "STEM_CACHE_DIR", root / ".d"), \
                    mock.patch.object(guitar_chart_editor, "find_basic_pitch_python",
                                      return_value=None):
                with self.assertRaisesRegex(RuntimeError, "setup_basic_pitch"):
                    guitar_chart_editor.run_basic_pitch(audio, stem)


class DemucsLookupTests(unittest.TestCase):
    def test_demucs_in_the_ai_environment_is_found(self):
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / ".basic_pitch_env"
            python = env / "Scripts" / "python.exe"
            python.parent.mkdir(parents=True)
            python.touch()
            (env / "Lib" / "site-packages" / "demucs").mkdir(parents=True)
            with mock.patch("importlib.util.find_spec", return_value=None), \
                    mock.patch.object(guitar_chart_editor, "find_basic_pitch_python",
                                      return_value=python), \
                    mock.patch("shutil.which", return_value=None):
                self.assertEqual(guitar_chart_editor.find_demucs_command(),
                                 [str(python), "-m", "demucs"])


class AddSongTests(unittest.TestCase):
    def test_find_audio_files_skips_stems_hidden_and_deep_folders(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("usb/riff.mp3", "usb/riff.guitar.wav", "usb/.trash/x.ogg",
                         "usb/album/cd1/track.flac", "usb/a/b/c/d/e/deep.wav",
                         "usb/notes.txt", "usb/$RECYCLE.BIN/old.mp3"):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            found = guitar_chart_editor.find_audio_files(
                [root / "usb"], max_depth=4, exclude=root / "songs")
            self.assertEqual(sorted(path.name for path in found),
                             ["riff.mp3", "track.flac"])

    def test_import_copies_once_and_renames_different_same_named_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            songs = root / "Songs"
            (root / "usb").mkdir()
            source = write_wav(root / "usb" / "solo.wav", 1.0)
            target, copied = guitar_chart_editor.import_song_file(source, songs)
            self.assertTrue(copied)
            self.assertEqual(target, songs / "solo.wav")
            again, copied = guitar_chart_editor.import_song_file(source, songs)
            self.assertEqual((again, copied), (target, False))
            other = write_wav(root / "solo.wav", 2.0)       # same name, new song
            renamed, copied = guitar_chart_editor.import_song_file(other, songs)
            self.assertTrue(copied)
            self.assertEqual(renamed.name, "solo_2.wav")
            with self.assertRaises(ValueError):
                guitar_chart_editor.import_song_file(root / "x.guitar.wav", songs)

    def test_browser_add_song_opens_the_new_song(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            songs = root / "Songs"
            songs.mkdir()
            source = write_wav(root / "new_riff.wav", 2.0)
            with mock.patch.object(guitar_chart_editor, "SONGS_DIR", songs), \
                    mock.patch.object(guitar_chart_editor, "STEM_CACHE_DIR",
                                      root / ".stem_cache"):
                editor = GuitarChartEditor(False, None)
                try:
                    self.assertEqual(editor.files, [])
                    editor.open_add_song_dialog()
                    self.assertIsNotNone(editor.dialog)
                    editor.dialog = None
                    editor.add_songs([source])
                    self.assertEqual(editor.mode, "editor")
                    self.assertEqual(editor.document.audio_path,
                                     (songs / "new_riff.wav").resolve())
                    self.assertEqual([p.name for p in editor.files], ["new_riff.wav"])
                finally:
                    for job in editor.passive_jobs:
                        job.cancel()


class AutochartWizardTests(unittest.TestCase):
    def test_wizard_replaces_chart_without_any_settings(self):
        import time as _time
        import guitar_chart_analysis as chart_analysis
        with tempfile.TemporaryDirectory() as directory:
            songs = Path(directory)
            audio = write_wav(songs / "riff.wav", 8.0)
            fake = chart_analysis.AudioAnalysis(str(audio), 8000, [
                chart_analysis.OnsetEvent(1000 + i * 250, 1.0, 45 + (i * 3) % 7,
                                          1.0, 120.0) for i in range(16)])
            with mock.patch.object(guitar_chart_editor, "SONGS_DIR", songs), \
                    mock.patch.object(guitar_chart_editor, "STEM_CACHE_DIR",
                                      songs / ".stem_cache"), \
                    mock.patch.object(guitar_chart_editor, "find_demucs_command",
                                      return_value=None), \
                    mock.patch.object(guitar_chart_editor, "find_basic_pitch_python",
                                      return_value=None), \
                    mock.patch.object(chart_analysis, "HAVE_NUMPY", True), \
                    mock.patch.object(chart_analysis, "analyze_guitar_audio",
                                      return_value=fake):
                editor = GuitarChartEditor(False, audio)
                try:
                    for job in editor.passive_jobs:
                        job.cancel()
                    editor.passive_jobs = []
                    editor.document.add_generated_notes([(500, 2)])
                    editor.open_autochart_dialog()
                    dialog = editor.dialog
                    go = next(row for row in dialog.rows if row.label == "Mehet!")
                    go.action(dialog)
                    deadline = _time.monotonic() + 10
                    while editor.modal_job is not None and _time.monotonic() < deadline:
                        editor.poll_jobs()
                        _time.sleep(0.01)
                    notes = editor.document.notes
                    self.assertEqual(len(notes), 16)        # old note replaced
                    self.assertNotIn(500, [n["time_ms"] for n in notes])
                    self.assertIn("EXPERT", editor.status)  # 4/s -> densest ok
                    self.assertIn("nincs Demucs", editor.status)
                    self.assertIn("tempó nem ismerhető fel", editor.status)
                    self.assertTrue(editor.document.undo())
                    self.assertEqual(len(editor.document.notes), 1)
                finally:
                    for job in editor.passive_jobs:
                        job.cancel()


class TransportClockTests(unittest.TestCase):
    def test_pause_and_resume_follow_the_audio_clock_not_the_wall_clock(self):
        import pygame
        transport = guitar_chart_editor.MusicTransport()
        transport.audio_path = Path("song.wav")
        transport.duration_ms = 60_000
        transport.cursor_ms = 5000
        with mock.patch.object(pygame.mixer.music, "play"), \
                mock.patch.object(pygame.mixer.music, "stop"), \
                mock.patch.object(pygame.mixer.music, "get_pos", return_value=800), \
                mock.patch.object(guitar_chart_editor.time, "monotonic",
                                  side_effect=[100.0, 101.2, 101.2, 101.2, 101.2]):
            transport.play()                 # wall clock: 1.2 s later ...
            transport.pause()                # ... but only 800 ms were played
        self.assertAlmostEqual(transport.cursor_ms, 5800, delta=1)


class ExactSeekCopyTests(unittest.TestCase):
    def test_compressed_song_gets_a_wav_copy_even_without_ffmpeg(self):
        import pygame
        pygame.mixer.init(44100, -16, 2, 512)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = write_wav(root / "song.wav", 1.5)
            real_which = guitar_chart_editor.shutil.which
            with mock.patch.object(guitar_chart_editor, "STEM_CACHE_DIR", root / ".c"), \
                    mock.patch.object(guitar_chart_editor.shutil, "which",
                                      lambda name: None if name == "ffmpeg"
                                      else real_which(name)):
                copy_path = guitar_chart_editor.render_speed_variant(source, 1.0)
                self.assertEqual(copy_path.suffix, ".wav")
                self.assertAlmostEqual(
                    guitar_chart_editor.wav_duration_ms(copy_path), 1500, delta=5)
                with self.assertRaisesRegex(RuntimeError, "ffmpeg"):
                    guitar_chart_editor.render_speed_variant(source, 0.5)


if __name__ == "__main__":
    unittest.main()
