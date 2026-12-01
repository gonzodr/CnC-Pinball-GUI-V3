"""Onset, tempo-map, lane and reduction contracts of the autocharter."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import guitar_chart_analysis as analysis
from guitar_chart_analysis import BeatGrid

SAMPLE_RATE = analysis.ANALYSIS_SAMPLE_RATE


def synth_pluck(np, samples, start_s, midi, length_s, rng):
    f0 = 440.0 * 2 ** ((midi - 69) / 12.0)
    t = np.arange(int(length_s * SAMPLE_RATE)) / SAMPLE_RATE
    tone = sum((0.7 ** h) * np.sin(2 * np.pi * f0 * (h + 1) * t + rng.uniform(0, 6))
               for h in range(6))
    envelope = (np.exp(-t * 3.0) * (1 - np.exp(-t * 800))
                * np.clip((length_s - t) / 0.03, 0, 1))
    begin = int(start_s * SAMPLE_RATE)
    samples[begin:begin + len(t)] += (tone * envelope * 0.3).astype(np.float32)


class BeatGridTests(unittest.TestCase):
    def test_constant_grid_matches_legacy_quantizer(self):
        grid = BeatGrid(120, 0)
        self.assertEqual(round(grid.quantize(1088, 4)), 1125)
        self.assertAlmostEqual(grid.step(1000, 4, 1), 1125)
        self.assertAlmostEqual(grid.step(1000, 4, -1), 875)

    def test_tracked_grid_follows_beats_and_extrapolates(self):
        grid = BeatGrid(120, 0, [1000, 1500, 2100])
        self.assertAlmostEqual(grid.beat_position(1800), 1.5)
        self.assertAlmostEqual(grid.time_at(2.5), 2400)   # after the last beat
        self.assertAlmostEqual(grid.time_at(-1), 500)     # before the first
        kinds = [kind for _t, kind, _bar in grid.lines(1000, 2100, 2)]
        self.assertEqual(kinds, ["bar", "sub", "beat", "sub", "beat"])

    def test_metric_weight_prefers_downbeats(self):
        grid = BeatGrid(120, 0)
        self.assertEqual(analysis.metric_weight(0, grid), 1.0)
        self.assertEqual(analysis.metric_weight(500, grid), 0.8)
        self.assertEqual(analysis.metric_weight(250, grid), 0.5)
        self.assertLess(analysis.metric_weight(125, grid), 0.5)


class LaneAndReductionTests(unittest.TestCase):
    def test_contour_lanes_follow_relative_pitch(self):
        pitches = [45, 45, 52, 50, 48, 57, 57, 52]
        events = [{"time_ms": i * 250, "pitch": p} for i, p in enumerate(pitches)]
        lanes = analysis.assign_lanes_contour(events)
        self.assertEqual(lanes[0], lanes[1])           # repeated pitch
        self.assertGreater(lanes[2], lanes[1])          # up stays up
        self.assertLess(lanes[3], lanes[2])             # down goes down
        self.assertEqual(lanes[5], 2)                   # highest note right
        self.assertEqual(lanes[5], lanes[6])

    def test_reduction_keeps_strong_beats_and_spacing(self):
        grid = BeatGrid(120, 0)
        events = [{"time_ms": i * 125, "strength": 1.0} for i in range(32)]
        medium = analysis.reduce_events(events, grid, "medium")
        times = [event["time_ms"] for event in medium]
        self.assertTrue(all(b - a >= 450 for a, b in zip(times, times[1:])))
        self.assertTrue(all(t % 500 == 0 for t in times))
        easy = analysis.reduce_events(events, grid, "easy")
        self.assertLess(len(easy), len(medium))

    def test_validate_notes_flags_overlapping_sustain(self):
        notes = [{"time_ms": 0, "lane": 0, "duration_ms": 800},
                 {"time_ms": 500, "lane": 0, "duration_ms": 0},
                 {"time_ms": 520, "lane": 1, "duration_ms": 0}]
        messages = [message for _t, message in analysis.validate_notes(notes)]
        self.assertTrue(any("sustain" in message for message in messages))
        self.assertTrue(any("közeli" in message or "kozeli" in message
                            for message in messages))


@unittest.skipUnless(analysis.HAVE_NUMPY, "NumPy nincs telepítve")
class SignalTests(unittest.TestCase):
    def setUp(self):
        import numpy as np
        self.np = np
        self.rng = np.random.default_rng(3)

    def test_onsets_pitches_and_holds_of_synthetic_riff(self):
        np = self.np
        samples = np.zeros(SAMPLE_RATE * 8, np.float32)
        melody = [(1.00, 45, 0.24), (1.25, 45, 0.24), (1.50, 52, 0.24),
                  (1.75, 50, 0.24), (2.00, 48, 1.20), (3.50, 57, 0.24),
                  (3.75, 52, 0.24), (4.00, 45, 0.24)]
        for start, midi, length in melody:
            synth_pluck(np, samples, start, midi, length, self.rng)
        samples += self.rng.normal(0, 0.002, len(samples)).astype(np.float32)
        result = analysis.analyze_guitar_audio("synthetic", samples=samples)
        self.assertEqual(len(result.onsets), len(melody))
        for onset, (start, midi, length) in zip(result.onsets, melody):
            self.assertLess(abs(onset.time_ms - start * 1000), 15)
            self.assertLess(abs(onset.pitch - midi), 0.6)
        held = result.onsets[4].held_ms
        self.assertGreater(held, 600)
        events = analysis.build_chart_events(result, BeatGrid(120, 0), "expert")
        self.assertEqual(len(events), len(melody))
        self.assertGreater(events[4]["duration_ms"], 0)       # sustain
        self.assertEqual(events[0]["duration_ms"], 0)         # tap

    def test_tempo_map_of_click_track(self):
        np = self.np
        samples = np.zeros(SAMPLE_RATE * 40, np.float32)
        period = 60.0 / 128.0
        beat = 0.21
        while beat < 39:
            begin = int(beat * SAMPLE_RATE)
            length = int(0.03 * SAMPLE_RATE)
            burst = self.rng.normal(0, 0.3, length) * np.exp(
                -np.arange(length) / SAMPLE_RATE * 80)
            samples[begin:begin + length] += burst.astype(np.float32)
            beat += period
        estimate = analysis.estimate_tempo(samples)
        self.assertAlmostEqual(estimate.bpm, 128.0, delta=0.15)
        self.assertTrue(estimate.stable)
        phase = (estimate.beat_offset_ms - 210) % (period * 1000)
        self.assertLess(min(phase, period * 1000 - phase), 15)

    def test_drifting_tempo_is_reported_unstable_and_tracked(self):
        np = self.np
        samples = np.zeros(SAMPLE_RATE * 60, np.float32)
        beat, truth = 0.3, []
        while beat < 59:
            begin = int(beat * SAMPLE_RATE)
            length = int(0.03 * SAMPLE_RATE)
            burst = self.rng.normal(0, 0.3, length) * np.exp(
                -np.arange(length) / SAMPLE_RATE * 80)
            samples[begin:begin + length] += burst.astype(np.float32)
            truth.append(beat * 1000)
            bpm = 112 - 8 * beat / 60.0            # 112 -> 104 BPM
            beat += 60.0 / bpm
        estimate = analysis.estimate_tempo(samples)
        self.assertFalse(estimate.stable)
        grid = BeatGrid(estimate.bpm, estimate.beat_offset_ms,
                        estimate.beat_times_ms)
        errors = [abs(t - grid.quantize(t, 1)) for t in truth[10:-10]]
        self.assertLess(max(errors), 25)


class BasicPitchConversionTests(unittest.TestCase):
    def test_chord_notes_become_one_attack_with_root_and_ring_time(self):
        notes = [
            [1.000, 1.400, 45, 0.70], [1.010, 1.900, 52, 0.60],  # power chord
            [1.012, 1.100, 64, 0.20],                            # weak overtone
            [1.500, 1.620, 57, 0.50],
            [2.000, 2.100, 40, 0.30],
        ]
        result = analysis.analysis_from_note_events(notes, 3000)
        self.assertEqual(len(result.onsets), 3)
        chord = result.onsets[0]
        self.assertEqual(chord.time_ms, 1000)
        self.assertEqual(chord.pitch, 45)                 # root, not overtone
        self.assertAlmostEqual(chord.held_ms, 900, delta=1)
        self.assertGreater(chord.strength, result.onsets[2].strength)
        events = analysis.build_chart_events(result, BeatGrid(120, 0), "expert")
        self.assertEqual([event["time_ms"] for event in events], [1000, 1500, 2000])
        self.assertGreater(events[0]["duration_ms"], 0)   # rang long: sustain


class BestChartTests(unittest.TestCase):
    def _analysis(self, events):
        return analysis.AudioAnalysis("x", 8000, [
            analysis.OnsetEvent(t, strength, pitch, 1.0, 100.0)
            for t, strength, pitch in events])

    def test_merge_confirms_shared_attacks_and_filters_lone_weak_ones(self):
        ai = self._analysis([(1000, 0.8, 45), (1500, 0.8, 52), (2000, 0.5, 48)])
        dsp = self._analysis([(1008, 0.6, 46), (2600, 0.4, 50), (3000, 1.4, 55)])
        merged = analysis.merge_analyses(ai, dsp, secondary_keep=1.0)
        self.assertEqual([round(o.time_ms) for o in merged.onsets],
                         [1000, 1500, 2000, 3000])
        confirmed, ai_only = merged.onsets[0], merged.onsets[1]
        self.assertEqual(confirmed.pitch, 45)            # pitch from the AI
        self.assertGreater(confirmed.strength, ai_only.strength)
        self.assertIs(analysis.merge_analyses(None, dsp), dsp)

    def test_choose_density_picks_densest_playable_level(self):
        dense = self._analysis([(i * 125.0, 1.0, 45 + i % 5) for i in range(64)])
        level, events = analysis.choose_density(dense, BeatGrid(120, 0),
                                                max_notes_per_second=3.0)
        self.assertEqual(level, "medium")       # 8/s expert, 4/s hard: too dense
        self.assertLessEqual(len(events) / 8.0, 3.0)


if __name__ == "__main__":
    unittest.main()
