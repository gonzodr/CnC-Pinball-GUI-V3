"""Harleycaster chart, gameplay and state-machine integration tests."""

import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
import wave

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import pygame

from harleycaster_solo import (
    CHEECH_BLINK_CLOSED_FROM,
    CHEECH_BLINK_CLOSED_TO,
    COUNTDOWN_PLAYER_Y_OFFSET,
    GUITAR_DUCK_ATTACK_SECONDS,
    GUITAR_MISS_HOLD_SECONDS,
    GUITAR_MISS_VOLUME,
    GUITAR_RECOVER_SECONDS,
    GUITAR_STEM_VOLUME,
    HIT_Y,
    MISS_NOTE_FADE_SECONDS,
    MISS_LIMIT,
    PULLOUT_MUSIC_CUT_FRAME,
    PULLOUT_PUFF_IMPACT_SECONDS,
    PSYCHEDELIC_FADE_START_COMBO,
    PSYCHEDELIC_FULL_COMBO,
    RESULT_SECONDS,
    HarleycasterSoloGame,
    TRAVEL_TIME,
    load_chart,
    resolve_playback_stems,
)
from mock_input import MockInputController
from protocol import GameEvent
from state_machine import AppState, StateMachine


def make_song(directory, notes):
    directory = Path(directory)
    audio = directory / "song.wav"
    with wave.open(str(audio), "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(8000)
        target.writeframes(b"\0\0" * 24_000)
    chart = directory / "song.chart.json"
    chart.write_text(json.dumps({
        "format_version": 1,
        "title": "Test Solo",
        "audio": audio.name,
        "notes": notes,
    }), encoding="utf-8")
    return chart


class HarleycasterSoloTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pygame.init()
        pygame.display.set_mode((640, 480))

    @classmethod
    def tearDownClass(cls):
        pygame.quit()

    def test_editor_chart_resolves_audio_and_wav_duration(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [
                {"time_ms": 1000, "lane": 2, "duration_ms": 250},
            ])
            _data, notes, audio, duration = load_chart(chart)
            self.assertEqual(notes[0].at, 1.0)
            self.assertEqual(notes[0].duration, .25)
            self.assertEqual(audio.name, "song.wav")
            self.assertAlmostEqual(duration, 3.0)

    def test_hit_scores_and_normal_miss_budget_unplugs_amp(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [
                {"time_ms": 1000, "lane": 0, "duration_ms": 0},
                {"time_ms": 2000, "lane": 1, "duration_ms": 0},
            ])
            game = HarleycasterSoloGame(chart, difficulty=0)
            game.press(0, 1.0)
            self.assertEqual(game.hits, 1)
            self.assertEqual(game.score, 50000)
            for _ in range(MISS_LIMIT):
                game._miss()
            self.assertEqual(game.outcome, "UNPLUGGED")
            self.assertEqual(game.misses, MISS_LIMIT)

    def test_each_difficulty_unplugs_only_when_its_miss_budget_is_exhausted(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [{"time_ms": 1000, "lane": 0}])
            game = HarleycasterSoloGame(chart)
            for level, limit in ((-3, 25), (-2, 20), (-1, 15), (0, 10),
                                 (1, 8), (2, 6), (3, 4)):
                with self.subTest(level=level):
                    game.set_difficulty(level)
                    game.reset()
                    for _ in range(limit - 1):
                        game._miss()
                    self.assertNotEqual(game.outcome, "UNPLUGGED")
                    game._miss()
                    self.assertEqual(game.outcome, "UNPLUGGED")
                    self.assertEqual(game.misses, limit)

    def test_combo_overdrive_uses_sparse_two_three_four_x_thresholds(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [
                {"time_ms": 1000, "lane": 0, "duration_ms": 0},
            ])
            for starting_combo, expected_combo, expected_multiplier in (
                    (28, 29, 1), (29, 30, 2), (39, 40, 3), (49, 50, 4),
                    (79, 80, 4)):
                game = HarleycasterSoloGame(chart, difficulty=0)
                game.combo = starting_combo
                game.press(0, 1.0)
                self.assertEqual(game.combo, expected_combo)
                self.assertEqual(game._raw_score, 1000 * expected_multiplier)
                self.assertEqual(game._combo_multiplier(), expected_multiplier)
            game._miss()
            self.assertEqual(game.combo, 0)
            self.assertEqual(game._combo_multiplier(), 1)

    def test_live_normalized_score_has_same_ceiling_for_short_and_long_songs(self):
        for count in (8, 65):
            with tempfile.TemporaryDirectory() as directory:
                chart = make_song(directory, [
                    {"time_ms": (i + 1) * 1500, "lane": i % 3}
                    for i in range(count)
                ])
                game = HarleycasterSoloGame(chart)
                for difficulty, ceiling in ((-3, 50000), (-2, 65000),
                        (-1, 80000), (0, 100000), (1, 125000),
                        (2, 150000), (3, 180000)):
                    game.set_difficulty(difficulty)
                    game.reset()
                    previous = 0
                    for note in game.notes:
                        game.press(note.lane, note.at)
                        self.assertGreater(game.score, previous)
                        self.assertEqual(game.score, game.result_dict()["total_bonus"])
                        previous = game.score
                    self.assertEqual(game.score, ceiling)

    def test_hardware_mask_maps_left_shoot_right_on_rising_edges(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [
                {"time_ms": 1000, "lane": 0},
                {"time_ms": 1125, "lane": 1},
                {"time_ms": 1250, "lane": 2},
            ])
            game = HarleycasterSoloGame(chart, difficulty=3)
            game.song_time = 1.0
            game.set_hardware_input(0x01)
            game.song_time = 1.125
            game.set_hardware_input(0)
            game.set_hardware_input(0x04)
            game.song_time = 1.25
            game.set_hardware_input(0)
            game.set_hardware_input(0x02)
            self.assertEqual(game.hits, 3)
            # A START bit (0x08) a Puff dallistajat kezeli; a dalban
            # nem lehet sem talalat, sem elgepelt savnyomas belole.
            game.song_time = 1.5
            game.set_hardware_input(0x08)
            self.assertEqual(game.hits, 3)
            self.assertEqual(game.misses, 0)

    def test_normal_chart_thins_close_attacks_and_hit_sets_visible_flash(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [
                {"time_ms": 1000, "lane": 0},
                {"time_ms": 1125, "lane": 1},
                {"time_ms": 1250, "lane": 2},
                {"time_ms": 1750, "lane": 1},
            ])
            game = HarleycasterSoloGame(chart, difficulty=0)
            self.assertEqual([(note.at, note.lane) for note in game.notes], [
                (1.0, 0), (1.75, 1),
            ])
            # Normal accepts a deliberately early, party-player press.
            game.song_time = .70
            game.press(0, .70)
            self.assertEqual(game.hit_lane, 0)
            self.assertGreater(game.hit_flash_until, game.song_time)
            self.assertEqual(game.last_judgement, "GOOD!")

    def test_runtime_thinning_keeps_sustain_notes_and_their_duration(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [
                {"time_ms": 1000, "lane": 2},
                {"time_ms": 1125, "lane": 1, "duration_ms": 500},
            ])
            game = HarleycasterSoloGame(chart, difficulty=0)
            sustains = [note for note in game.notes if note.duration > 0]
            self.assertEqual(len(sustains), 1)
            self.assertEqual(sustains[0].at, 1.125)
            self.assertEqual(sustains[0].duration, .5)

    def test_normal_ghost_tap_does_not_count_as_miss(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [{"time_ms": 1000, "lane": 0}])
            game = HarleycasterSoloGame(chart, difficulty=0)
            game.press(2, .25)
            self.assertEqual(game.misses, 0)
            self.assertFalse(game.notes[0].judged)

    def test_successful_note_starts_matching_lane_hit_animation(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [{"time_ms": 1000, "lane": 1}])
            game = HarleycasterSoloGame(chart, difficulty=0)
            game.press(1, 1.0)
            self.assertEqual(game._hit_animation_elapsed, [-1.0, 0.0, -1.0])
            game._update_scene_animation(.1)
            self.assertAlmostEqual(game._hit_animation_elapsed[1], .1)
            game._update_scene_animation(1.0)
            self.assertAlmostEqual(
                game._hit_animation_elapsed[1],
                len(game.art["hit_feedback"][1]) / 30.0,
            )

    def test_long_note_scores_only_after_button_is_held_to_the_end(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [
                {"time_ms": 1000, "lane": 0, "duration_ms": 500},
            ])
            game = HarleycasterSoloGame(chart, difficulty=0)
            game._held_lanes[0] = True
            game.press(0, 1.0)
            self.assertTrue(game.notes[0].holding)
            self.assertFalse(game.notes[0].judged)
            self.assertEqual(game.hits, 0)
            game._audio_started = True
            game.song_time = 1.49
            game.update(0.0)
            self.assertEqual(game.hits, 0)
            game.song_time = 1.5
            game.update(0.0)
            self.assertEqual(game.hits, 1)
            self.assertTrue(game.notes[0].judged)

    def test_releasing_long_note_early_counts_as_one_miss(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [
                {"time_ms": 1000, "lane": 0, "duration_ms": 500},
            ])
            game = HarleycasterSoloGame(chart, difficulty=0)
            game._held_lanes[0] = True
            game.press(0, 1.0)
            game._held_lanes[0] = False
            game._audio_started = True
            game.song_time = 1.2
            game.update(0.0)
            self.assertEqual(game.hits, 0)
            self.assertEqual(game.misses, 1)
            self.assertTrue(game.notes[0].judged)

    def test_ae_anchor_math_preserves_amp_and_fret_hand_pivots(self):
        amp_left, amp_top = HarleycasterSoloGame._ae_top_left(
            (193.5, 240.0), (554.5, 398.0), (44.2, 44.2))
        self.assertAlmostEqual(amp_left, 468.973)
        self.assertAlmostEqual(amp_top, 291.92)
        parent = {
            "anchor": (298.0, 317.272727272727),
            "position": (295.0, 214.0),
            "scale": (100.0, 88.0),
        }
        hand = {
            "position": (407.25, 306.5),
            "scale": (34.5745856353592, 33.4235727440147),
        }
        position, scale = HarleycasterSoloGame._child_transform(parent, hand)
        self.assertAlmostEqual(position[0], 404.25)
        self.assertAlmostEqual(position[1], 204.52)
        self.assertAlmostEqual(scale[0], 34.5745856353592)
        self.assertAlmostEqual(scale[1], 29.4127440147329)

    def test_each_miss_starts_one_non_looping_crawl_step(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [{"time_ms": 1000, "lane": 0}])
            game = HarleycasterSoloGame(chart, difficulty=0)
            idle_frame, idle_spec = game._cheech_frame_and_spec()
            self.assertIn(idle_frame, game.art["idle"])
            self.assertIs(idle_spec, game.scene_layout["layers"]["Idle"])
            self.assertEqual(len(game.art["idle"]), 60)
            self.assertEqual(idle_spec["fps"], 30.0)
            game._miss()
            self.assertTrue(game._crawl_active)
            self.assertEqual(game._crawl_queue, 0)
            crawl_frame, crawl_spec = game._cheech_frame_and_spec()
            self.assertIs(crawl_frame, game.art["crawl"][0])
            self.assertIs(crawl_spec, game.scene_layout["layers"]["Crawl"])
            for _ in range(24):
                game._update_scene_animation(.1)
            self.assertFalse(game._crawl_active)
            self.assertEqual(game._crawl_frame_index, len(game.art["crawl"]) - 1)
            self.assertAlmostEqual(game._crawl_display_progress, 1 / MISS_LIMIT)
            idle_frame, idle_spec = game._cheech_frame_and_spec()
            self.assertIn(idle_frame, game.art["idle"])
            self.assertIs(idle_spec, game.scene_layout["layers"]["Idle"])

    def test_cheech_blinks_randomly_only_while_idle(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [{"time_ms": 1000, "lane": 0}])
            game = HarleycasterSoloGame(chart, difficulty=0)
            game._cheech_blink_wait = .01
            game._update_scene_animation(
                .01 + (CHEECH_BLINK_CLOSED_FROM + CHEECH_BLINK_CLOSED_TO) / 2
            )
            self.assertTrue(game._cheech_blink_closed())

            game._miss()
            self.assertTrue(game._crawl_active)
            self.assertFalse(game._cheech_blink_closed())
            blink_wait = game._cheech_blink_wait
            game._update_scene_animation(.5)
            self.assertEqual(game._cheech_blink_wait, blink_wait)

    def test_cheech_blink_overlay_keeps_idle_animation_separate(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [{"time_ms": 1000, "lane": 0}])
            game = HarleycasterSoloGame(chart, difficulty=0)
            self.assertEqual(game.art["idle_blink"].get_size(), (640, 196))
            self.assertEqual(game.art["idle_blink"].get_at((330, 78)).a, 255)
            self.assertEqual(game.art["idle_blink"].get_at((10, 10)).a, 0)

    def test_ornate_hud_uses_live_values_and_large_scores_fit(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [{"time_ms": 1000, "lane": 0}])
            game = HarleycasterSoloGame(chart, difficulty=0)
            hud = game.scene_layout["hud"]
            self.assertEqual(game.art["hud_combo"].get_size(), (116, 350))
            self.assertEqual(game.art["hud_score"].get_size(), (176, 88))
            self.assertEqual(game.art["hud_miss"].get_size(), (192, 28))
            self.assertEqual(hud["combo"]["position"][1], 16)
            self.assertEqual(hud["score"]["position"][1], 8)
            self.assertEqual(game.art["hud_miss"].get_width(), round(640 * .30))

            score_bounds = hud["score"]["value_rect"]
            for score in (400000, 9999999):
                rendered = game._fit_hud_text(
                    str(score), score_bounds, 29, min_size=12, outline=2,
                )
                self.assertLessEqual(rendered.get_width(), score_bounds[2])
                self.assertLessEqual(rendered.get_height(), score_bounds[3])

            game.combo = 12
            game.misses = 2
            game.score = 400000
            screen = pygame.Surface((640, 480), pygame.SRCALPHA)
            game._draw_gameplay_hud(screen)
            combo_fill = screen.get_at((50, 220))
            miss_fill = screen.get_at((30, 468))
            self.assertGreater(combo_fill.g, combo_fill.b)
            self.assertGreater(miss_fill.r, miss_fill.g * 2)

    def test_tenth_miss_runs_ae_pullout_before_result_overlay(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [{"time_ms": 1000, "lane": 0}])
            game = HarleycasterSoloGame(chart, difficulty=0)
            for _ in range(MISS_LIMIT):
                game._miss()

            self.assertEqual(game.outcome, "UNPLUGGED")
            self.assertFalse(game._pullout_complete)
            self.assertEqual(game._pullout_frame_index, 0)
            with patch.object(game, "_stop_music") as stop_music:
                game._update_scene_animation(
                    PULLOUT_MUSIC_CUT_FRAME / 30.0
                )
                stop_music.assert_called_once_with()
                self.assertEqual(
                    game._pullout_frame_index, PULLOUT_MUSIC_CUT_FRAME
                )
                self.assertTrue(game._pullout_effect_triggered)
                self.assertTrue(game._pullout_particles)
                freeze_time = game._pullout_chong_freeze_time
                frozen_body = game._loop_frame(
                    "chong_body",
                    game.scene_layout["chong_comp"]["body"],
                    game._chong_animation_time(),
                )
                frozen_sway = game._chong_sway_angle()
                game._update_scene_animation(1.0)
            self.assertTrue(game._pullout_complete)
            self.assertEqual(game._chong_animation_time(), freeze_time)
            self.assertIs(
                game._loop_frame(
                    "chong_body",
                    game.scene_layout["chong_comp"]["body"],
                    game._chong_animation_time(),
                ),
                frozen_body,
            )
            self.assertEqual(game._chong_sway_angle(), frozen_sway)

            layers = game.scene_layout["layers"]
            self.assertEqual(layers["Amp"]["position"], [554.5, 398.0])
            self.assertEqual(layers["Crawl"]["start_position"], [192.0, 405.0])
            self.assertEqual(layers["Crawl"]["end_position"], [262.0, 405.0])
            self.assertEqual(layers["Pullout"]["position"], [320.0, 390.0])

    def test_pullout_hides_separate_amp_and_noise_and_flashes_white(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [{"time_ms": 1000, "lane": 0}])
            game = HarleycasterSoloGame(chart, difficulty=0)
            game._finish("UNPLUGGED")
            with patch.object(game, "_stop_music"):
                game._update_scene_animation(
                    PULLOUT_MUSIC_CUT_FRAME / 30.0
                )

            screen = pygame.Surface((640, 480))
            with patch.object(game, "_draw_layer", wraps=game._draw_layer) as draw:
                game._draw_scene(screen)
            surfaces = [call.args[1] for call in draw.call_args_list]
            self.assertFalse(any(item is game.art["amp"] for item in surfaces))
            self.assertFalse(any(
                item is noise_frame
                for item in surfaces
                for noise_frame in game.art["noise"]
            ))
            self.assertTrue(any(
                item is game.art["pullout"][PULLOUT_MUSIC_CUT_FRAME]
                for item in surfaces
            ))
            self.assertFalse(any(
                item is sound_frame
                for item in surfaces
                for sound_frame in game.art["sound_wave"]
            ))
            self.assertEqual(
                game.active_head,
                game.scene_layout["chong_comp"]["unplugged_head"],
            )

            game.draw(screen)
            self.assertEqual(screen.get_at((320, 240))[:3], (255, 255, 255))

            game._pullout_frame_index += 2
            game._draw_scene(screen)
            silence_line = game.scene_layout["layers"]["Pullout"][
                "silence_line"
            ]
            self.assertEqual(
                screen.get_at((10, round(silence_line["y"]) + 4))[:3],
                tuple(silence_line["color"]),
            )

    def test_pullout_sound_cue_aligns_wav_impact_with_disconnect(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [{"time_ms": 1000, "lane": 0}])
            game = HarleycasterSoloGame(chart, difficulty=0)
            game._finish("UNPLUGGED")
            sound = object()
            channel = Mock()
            game._pullout_sound = sound
            game._pullout_sound_channel = channel
            game._pullout_sound_started = False

            pullout_fps = game.scene_layout["layers"]["Pullout"]["fps"]
            disconnect_time = PULLOUT_MUSIC_CUT_FRAME / pullout_fps
            cue_time = disconnect_time - PULLOUT_PUFF_IMPACT_SECONDS
            game._update_scene_animation(cue_time - .001)
            channel.play.assert_not_called()
            game._update_scene_animation(.002)
            channel.play.assert_called_once_with(sound)
            self.assertLess(
                game._pullout_frame_index, PULLOUT_MUSIC_CUT_FRAME
            )

    def test_unplugged_result_waits_until_pullout_sound_finishes(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [{"time_ms": 1000, "lane": 0}])
            game = HarleycasterSoloGame(chart, difficulty=0)
            game._finish("UNPLUGGED")
            pullout = game.scene_layout["layers"]["Pullout"]
            game._pullout_elapsed = len(game.art["pullout"]) / pullout["fps"]
            game._pullout_complete = True
            game._pullout_music_cut = True
            game._pullout_sound_started = True
            game.result_elapsed = RESULT_SECONDS
            channel = Mock()
            channel.get_busy.return_value = True
            game._pullout_sound_channel = channel

            game.update(.1)
            self.assertFalse(game.finished)
            channel.get_busy.return_value = False
            game.update(.1)
            self.assertTrue(game.finished)

    def test_fret_hand_lane_poses_use_purple_as_origin(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [{"time_ms": 1000, "lane": 0}])
            game = HarleycasterSoloGame(chart, difficulty=0)
            game._set_fret_hand_lane(2)
            self.assertEqual((game._fret_hand_angle, game._fret_hand_y_offset),
                             (0.0, 0.0))
            game._set_fret_hand_lane(1)
            self.assertEqual((game._fret_hand_angle, game._fret_hand_y_offset),
                             (15.0, 15.0))
            game._set_fret_hand_lane(0)
            self.assertEqual((game._fret_hand_angle, game._fret_hand_y_offset),
                             (30.0, 20.0))

    def test_outer_note_paths_converge_and_head_changes_every_three_seconds(self):
        self.assertEqual(HarleycasterSoloGame._x_for_lane(0, 161), 308)
        self.assertEqual(HarleycasterSoloGame._x_for_lane(2, 161), 332)
        self.assertEqual(HarleycasterSoloGame._x_for_lane(0, 339), 209)
        self.assertEqual(HarleycasterSoloGame._x_for_lane(2, 339), 431)
        self.assertLess(
            HarleycasterSoloGame._x_for_lane(0, HIT_Y + 70),
            HarleycasterSoloGame._x_for_lane(0, HIT_Y),
        )
        self.assertGreater(
            HarleycasterSoloGame._x_for_lane(2, HIT_Y + 70),
            HarleycasterSoloGame._x_for_lane(2, HIT_Y),
        )
        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [{"time_ms": 1000, "lane": 0}])
            game = HarleycasterSoloGame(chart, difficulty=0)
            screen = pygame.Surface((640, 480))
            expected = ("head5", "head6", "head10", "head7", "head8")
            for visual_time, head in zip(
                    (0.0, 3.0, 6.0, 9.0, 12.0), expected):
                game.visual_time = visual_time
                game._draw_chong(screen)
                self.assertEqual(game.active_head, head)

    def test_complete_chong_comp_sways_with_one_second_easy_ease_legs(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [{"time_ms": 1000, "lane": 0}])
            game = HarleycasterSoloGame(chart, difficulty=0)
            expected = (
                (0.0, -5.0),
                (0.25, -3.4375),
                (0.5, 0.0),
                (0.75, 3.4375),
                (1.0, 5.0),
                (1.5, 0.0),
                (2.0, -5.0),
            )
            for visual_time, angle in expected:
                game.visual_time = visual_time
                self.assertAlmostEqual(game._chong_sway_angle(), angle)

    def test_combo_drives_upper_camera_zoom_wiggle_and_red_light(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [{"time_ms": 1000, "lane": 0}])
            game = HarleycasterSoloGame(chart, difficulty=0)
            game.visual_time = .37
            game._camera_combo_visual = 0.0
            base = game._upper_camera_effect()
            game._camera_combo_visual = 32.0
            maximum = game._upper_camera_effect()
            self.assertEqual(base, (1.0, (0.0, 0.0), 0.0, 0))
            self.assertAlmostEqual(maximum[0], 1.24)
            self.assertGreater(abs(maximum[1][0]) + abs(maximum[1][1]), 0.0)
            self.assertGreater(abs(maximum[2]), 0.0)
            self.assertEqual(maximum[3], 62)

    def test_miss_retracts_upper_camera_zoom_over_one_second(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [{"time_ms": 1000, "lane": 0}])
            game = HarleycasterSoloGame(chart, difficulty=0)
            game.combo = 32
            game._camera_combo_visual = 32.0
            game._miss()
            self.assertEqual(game.combo, 0)
            self.assertGreater(game._camera_combo_visual, 0.0)
            game._update_scene_animation(.5)
            self.assertAlmostEqual(game._camera_combo_visual, 16.0)
            game._update_scene_animation(.5)
            self.assertAlmostEqual(game._camera_combo_visual, 0.0)

    def test_upper_camera_tint_drifts_hue_while_combo_is_high(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [{"time_ms": 1000, "lane": 0}])
            game = HarleycasterSoloGame(chart, difficulty=0)
            game._camera_combo_visual = 32.0
            game.visual_time = 0.0
            first = game._upper_camera_tint()
            game.visual_time = 8.0
            second = game._upper_camera_tint()
            self.assertEqual(first[3], 62)
            self.assertEqual(second[3], 62)
            self.assertNotEqual(first[:3], second[:3])

    def test_psychedelic_background_fades_in_near_thirty_and_cools_on_miss(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [{"time_ms": 1000, "lane": 0}])
            game = HarleycasterSoloGame(chart, difficulty=0)
            self.assertEqual(
                game.art["psychedelic_background"].get_size(), (800, 800))
            game.combo = int(PSYCHEDELIC_FADE_START_COMBO)
            self.assertEqual(game._psychedelic_combo_target(), 0.0)
            game.combo = 27
            self.assertAlmostEqual(game._psychedelic_combo_target(), .5)
            game.combo = int(PSYCHEDELIC_FULL_COMBO)
            self.assertEqual(game._psychedelic_combo_target(), 1.0)
            game._update_scene_animation(.75)
            self.assertAlmostEqual(game._psychedelic_visual, 1.0)
            first_angle = game._psychedelic_angle
            game._update_scene_animation(.1)
            self.assertGreater(game._psychedelic_angle, first_angle)
            game._miss()
            game._update_scene_animation(.5)
            self.assertAlmostEqual(game._psychedelic_visual, .5)
            game._update_scene_animation(.5)
            self.assertAlmostEqual(game._psychedelic_visual, 0.0)

    def test_overdrive_heats_notes_feedback_and_cools_in_half_a_second(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [{"time_ms": 1000, "lane": 0}])
            game = HarleycasterSoloGame(chart, difficulty=0)
            game.combo = 30
            game._update_scene_animation(.18)
            self.assertAlmostEqual(game._overdrive_visual, 1.0)
            green = game._heated_note_palette(0)
            purple = game._heated_note_palette(2)
            self.assertEqual(green[0], purple[0])
            self.assertNotEqual(green[1], purple[1])
            heated = game._heated_hit_feedback(0, 0)
            self.assertIsNot(heated, game.art["hit_feedback"][0][0])
            self.assertIs(heated, game._heated_hit_feedback(0, 0))
            game._miss()
            game._update_scene_animation(.25)
            self.assertAlmostEqual(game._overdrive_visual, .5)
            game._update_scene_animation(.25)
            self.assertAlmostEqual(game._overdrive_visual, 0.0)

    def test_u_key_requests_harleycaster_not_munchies(self):
        controller = MockInputController()
        event = pygame.event.Event(pygame.KEYDOWN, key=pygame.K_u, mod=0)
        kinds = [item.kind for item in controller.poll_events([event])]
        self.assertIn("GUITAR_SOLO_START", kinds)
        self.assertNotIn("MUNCHIES_START", kinds)

    def test_solo_story_screen_is_renderable_before_lazy_game_load(self):
        class StubSolo:
            finished = False

            def set_difficulty(self, value):
                self.difficulty = value

            def activate(self):
                self.activated = True

            def update(self, _dt):
                pass

            def set_challenge_player(self, player_num):
                self.challenge_player = player_num

        solo = StubSolo()
        with patch(
            "state_machine.HarleycasterSoloGame", return_value=solo
        ) as loader:
            state = StateMachine()
            state.state = AppState.SCORE
            state.active_player_count = 2
            state.current_player = 2
            state.handle_event(GameEvent("GUITAR_SOLO_START"))
            self.assertEqual(state.state, AppState.PUFF_LOADING)
            self.assertIsNone(state.minigame)

            # A Mega betoltes alatt is kuld score snapshotot. Ez frissitse
            # a pontot, de ne szakitsa meg a tortenetkep/lazy load allapotat.
            state.handle_event(GameEvent("SCORE_UPDATE", (1200, 2, 2, 1, 0, 0)))
            self.assertEqual(state.state, AppState.PUFF_LOADING)
            self.assertEqual(state.players[2], 1200)

            # A display-flip elotti tick meg nem kezdhet blokkoló betoltesbe.
            state.tick()
            self.assertEqual(state.state, AppState.PUFF_LOADING)
            self.assertFalse(loader.called)
            self.assertIsNone(state._preloaded_harleycaster)

            # A focim tenyleges display-flipje utan indulhat az idozitese.
            state.mark_puff_loading_presented()
            state.tick()
            self.assertFalse(loader.called)

            state._puff_loading_started_at -= state.PUFF_LOADING_TITLE_SEC
            state.tick()
            self.assertEqual(state.state, AppState.HARLEYCASTER_LOBBY)
            self.assertGreaterEqual(len(state.harleycaster_songs), 3)
            self.assertFalse(loader.called)

            # Az elso Start csak a kulon difficulty kepernyobe zoomol.
            state.handle_event(GameEvent("START"))
            self.assertEqual(state.state, AppState.HARLEYCASTER_LOBBY)
            self.assertEqual(state.harleycaster_lobby_view, "difficulty")
            self.assertFalse(loader.called)

            # A masodik Start utan egy lobby-frame meg biztosan megjelenik,
            # es csak annak flipje utan kezdodik a nehez assetbetoltes.
            state.handle_event(GameEvent("START"))
            self.assertEqual(state.state, AppState.HARLEYCASTER_GAME_LOADING)
            state.tick()
            self.assertFalse(loader.called)
            state.mark_puff_loading_presented()
            state.tick()
            self.assertEqual(state.state, AppState.MINIGAME)
            self.assertIs(state.minigame, solo)
            self.assertTrue(solo.activated)
            self.assertEqual(solo.challenge_player, 2)

    def test_activated_solo_uses_munchies_style_three_second_countdown(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [{"time_ms": 1000, "lane": 0}])
            game = HarleycasterSoloGame(chart, difficulty=0)
            game.set_challenge_player(2)
            game.activate()

            self.assertEqual(game.phase, "countdown")
            self.assertEqual(game.countdown_number(), 3)
            self.assertIsNotNone(game._countdown_player_label)
            self.assertEqual(COUNTDOWN_PLAYER_Y_OFFSET, -15)
            self.assertIn("normal", game._countdown_sounds)
            self.assertNotIn("final", game._countdown_sounds)
            self.assertEqual(game._countdown_sound_number, 3)

            game.countdown_elapsed = 1.0
            game._play_countdown_sound(game.countdown_number())
            self.assertEqual(game.countdown_number(), 2)
            self.assertEqual(game._countdown_sound_number, 2)
            game.countdown_elapsed = 2.0
            game._play_countdown_sound(game.countdown_number())
            self.assertEqual(game.countdown_number(), 1)
            self.assertEqual(game._countdown_sound_number, 1)

            game.countdown_elapsed = 2.9
            initial_visual_time = game.visual_time
            game.update(.1)
            self.assertEqual(game.phase, "playing")
            self.assertFalse(game._audio_started)
            self.assertEqual(game.song_time, -TRAVEL_TIME)
            self.assertEqual(game.misses, 0)
            self.assertEqual(game.visual_time, initial_visual_time)

            # A rendes note-beuszas csak a countdown utan indul; a zene a
            # korabbi, fairnesshez szukseges TRAVEL_TIME pre-roll vegen startol.
            for _ in range(round(TRAVEL_TIME / .1)):
                game.update(.1)
            self.assertTrue(game._audio_started)

            game.set_challenge_player(None)
            self.assertIsNone(game._countdown_player_label)
            game.prepare_for_replay()

    def test_missed_note_continues_lane_curve_and_fades_out(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [{"time_ms": 1000, "lane": 0}])
            game = HarleycasterSoloGame(chart, difficulty=0)
            note = game.notes[0]
            game.song_time = note.at + game.rules["late"]
            game.visual_time = 2.0
            game._mark_note_missed(note)

            start_progress, start_alpha = game._miss_note_visual(note)
            start_y = 161 + start_progress * (HIT_Y - 161)
            start_x = game._x_for_lane(note.lane, start_y)

            game.visual_time += MISS_NOTE_FADE_SECONDS / 2
            later_progress, later_alpha = game._miss_note_visual(note)
            later_y = 161 + later_progress * (HIT_Y - 161)
            later_x = game._x_for_lane(note.lane, later_y)
            self.assertGreater(later_y, start_y)
            self.assertLess(later_x, start_x)
            self.assertLess(later_alpha, start_alpha)

            game.visual_time += MISS_NOTE_FADE_SECONDS
            self.assertIsNone(game._miss_note_visual(note))

    def test_companion_stems_are_selected_for_playback(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [{"time_ms": 1000, "lane": 0}])
            master = Path(directory) / "song.wav"
            guitar = Path(directory) / "song.guitar.wav"
            backing = Path(directory) / "song.no_guitar.wav"
            shutil.copy2(master, guitar)
            shutil.copy2(master, backing)

            resolved_backing, resolved_guitar = resolve_playback_stems(master)
            self.assertEqual(resolved_backing, backing.resolve())
            self.assertEqual(resolved_guitar, guitar.resolve())

            game = HarleycasterSoloGame(chart, difficulty=0)
            self.assertEqual(game.backing_audio_path, backing.resolve())
            self.assertEqual(game.guitar_audio_path, guitar.resolve())

    def test_miss_plays_random_fx_and_only_ducks_guitar_stem(self):
        class FakeChannel:
            def __init__(self):
                self.volumes = []

            def get_busy(self):
                return True

            def stop(self):
                pass

            def set_volume(self, volume):
                self.volumes.append(volume)

        class FakeSound:
            def __init__(self, name):
                self.name = name
                self.play_count = 0

            def play(self):
                self.play_count += 1
                return FakeChannel()

        with tempfile.TemporaryDirectory() as directory:
            chart = make_song(directory, [{"time_ms": 1000, "lane": 0}])
            game = HarleycasterSoloGame(chart, difficulty=0)
            sounds = [FakeSound(str(index)) for index in range(6)]
            game._miss_sounds = sounds
            game._music_active = True
            guitar_channel = FakeChannel()
            game._guitar_stem_channel = guitar_channel
            game._guitar_gain = GUITAR_STEM_VOLUME

            with (
                patch("harleycaster_solo.random.choice", side_effect=lambda items: items[0]),
                patch("harleycaster_solo.pygame.mixer.music.set_volume") as volume,
            ):
                game._miss()
                first = game._last_miss_sound
                game._miss()
                second = game._last_miss_sound
                self.assertIsNot(first, second)
                self.assertEqual(sum(sound.play_count for sound in sounds), 2)
                volume.assert_not_called()

                game._update_guitar_duck(GUITAR_DUCK_ATTACK_SECONDS)
                self.assertAlmostEqual(game._guitar_gain, GUITAR_MISS_VOLUME)
                self.assertGreater(game._guitar_duck_hold_remaining, 0.0)

                # A jo talalat nem varja meg az automatikus hold veget.
                game._restore_guitar_after_hit()
                game._update_guitar_duck(GUITAR_RECOVER_SECONDS)
                self.assertAlmostEqual(game._guitar_gain, GUITAR_STEM_VOLUME)
                self.assertAlmostEqual(
                    guitar_channel.volumes[-1], GUITAR_STEM_VOLUME
                )

                # Talalat nelkul a gitarsav a hold utan szinten visszater.
                game._duck_guitar_for_miss()
                game._update_guitar_duck(GUITAR_DUCK_ATTACK_SECONDS)
                game._update_guitar_duck(GUITAR_MISS_HOLD_SECONDS)
                game._update_guitar_duck(GUITAR_RECOVER_SECONDS)
                self.assertAlmostEqual(game._guitar_gain, GUITAR_STEM_VOLUME)

    def test_state_machine_returns_solo_bonus_to_score(self):
        state = StateMachine()

        class FinishedSolo:
            finished = True
            def update(self, _dt): pass
            def result_dict(self): return {"total_bonus": 1234}
            def prepare_for_replay(self): self.prepared = True

        state.state = AppState.MINIGAME
        state.minigame = FinishedSolo()
        state._active_minigame_kind = "harleycaster_solo"
        state._minigame_last_tick = time.monotonic()
        state.tick()
        self.assertEqual(state.players[state.current_player], 1234)
        self.assertEqual(state.state, AppState.SCORE)
        self.assertIsNone(state.minigame)


if __name__ == "__main__":
    unittest.main()
