"""A fő állapotgép: GUI, videó, minijáték és eredményállapotok váltása."""

import time
from collections import deque
from enum import Enum, auto
from protocol import GameEvent
from score_manager import ScoreManager
from name_entry import NameEntryController
from thanks_names_manager import ThanksNamesManager
from service_menu import ServiceMenuController
from minigame_settings import MinigameSettingsManager
from munchies_abduction import MunchiesAbductionGame
from harleycaster_solo import HarleycasterAssetError, HarleycasterSoloGame
from harleycaster_lobby import discover_lobby_songs, HarleycasterLobbyAudio
from video_catalog import resolve_serial_video_name
from mock_mode_audio import MockModeAudio
from game_modes import (
    ARCADE_MUNCHIES,
    ARCADE_PUFF_N_RIFF,
    GAME_COOP,
    GAME_QUICK,
    GAME_STANDARD,
    GAME_ARCADE,
    GAME_MUNCHIES,
    GAME_MULTIBALL_MAYHEM,
    GAME_MODE_MASK_ONE_PLAYER,
    availability_mask_for_players,
    normalize_game_mode,
    sanitize_availability_mask,
    normalize_arcade_game,
    step_arcade_game,
    step_game_mode,
)

class AppState(Enum):
    SCORE = auto()
    PLAYER_SELECT = auto()
    SUMMARY = auto()
    NAME_ENTRY = auto()
    HIGHSCORE = auto()
    PRESS_START = auto()
    SPECIAL_THANKS = auto()
    FINAL_SCORES = auto()
    LOGO = auto()
    BEAT_SCORE = auto()
    SERVICE_MENU = auto()
    HARLEYCASTER_LOBBY = auto()
    HARLEYCASTER_GAME_LOADING = auto()
    PUFF_LOADING = auto()
    MINIGAME = auto()
    PNG_VIDEO = auto()

class StateMachine:
    SUMMARY_DURATION_SEC = 8.0  # buvos 8 mp, mint a tobbi attract-kepernyonel - a reveal 4.6s-nal kesz, utana meg ~3.4s allva marad
    FINAL_SCORES_DURATION_SEC = 8.0  # ugyanaz a buvos 8 mp

    # Attract-mode loop: Logo -> Press Play -> Special Thanks -> Press Play
    # -> Hiscore -> Press Play -> Beat This Score -> Press Play
    # -> Puff highscore -> Press Play -> elolrol. Barmely
    # pontjan a Start kilepteti SCORE-ba. Az idozitesek finomithatok, ha
    # eles kepen nem stimmelnek.
    ATTRACT_SEQUENCE = [
        (AppState.LOGO, 8.0),
        (AppState.PRESS_START, 8.0),
        (AppState.SPECIAL_THANKS, 8.0),
        (AppState.PRESS_START, 8.0),
        (AppState.HIGHSCORE, 8.0),
        (AppState.PRESS_START, 8.0),
        (AppState.BEAT_SCORE, 8.0),
        (AppState.PRESS_START, 8.0),
        (AppState.HIGHSCORE, 8.0),
        (AppState.PRESS_START, 8.0),
    ]
    PUFF_ATTRACT_INDEX = len(ATTRACT_SEQUENCE) - 2
    # Game over utan (nem a bootnal es nem a kezi ATTRACT triggernel) a
    # loop ne a Logoval, hanem az elso Press Play-jel kezdodjon ujra.
    ATTRACT_INDEX_AFTER_GAMEOVER = next(
        i for i, (state, _) in enumerate(ATTRACT_SEQUENCE) if state == AppState.PRESS_START
    )

    # A titkos szerviz menu (Ctrl+M) csak ezekbol az allapotokbol nyithato
    # meg - jatek kozben (SUMMARY/NAME_ENTRY/FINAL_SCORES/PNG_VIDEO) nem, hogy
    # ne szakithassa felbe veletlenul egy elo kort.
    SERVICE_MENU_ALLOWED_STATES = (
        AppState.SCORE, AppState.LOGO, AppState.PRESS_START,
        AppState.SPECIAL_THANKS, AppState.HIGHSCORE, AppState.BEAT_SCORE,
    )

    MINIGAME_HEARTBEAT_SEC = 0.50
    MINIGAME_DONE_RETRY_SEC = 0.25
    MINIGAME_DONE_RETRY_WINDOW_SEC = 3.0
    SUMMARY_DONE_RETRY_SEC = 0.25
    SUMMARY_DONE_RETRY_WINDOW_SEC = 3.0
    GAMEOVER_EXIT_RETRY_SEC = 0.5
    MODE_CONFIRM_DURATION_SEC = 2.25
    MAYHEM_CELEBRATION_SEC = 3.0
    MAYHEM_DONE_RETRY_SEC = 0.25
    MAYHEM_DONE_RETRY_WINDOW_SEC = 3.0
    # Pontosan a Munchies intro cim-animaciojanak hossza. A nehez, szinkron
    # assetload csak a smoothstep scale-in befejezese utan indul el.
    PUFF_LOADING_TITLE_SEC = 1.0
    PUFF_LOADING_MIN_SEC = PUFF_LOADING_TITLE_SEC
    PUFF_LOADING_ARM_SEC = PUFF_LOADING_TITLE_SEC

    def __init__(
        self,
        serial_reader=None,
        mock_mode_audio_enabled=False,
        mock_mode_audio_dir=None,
    ):
        self.serial_reader = serial_reader  # csak a szerviz menu Serial Monitor kepernyojehez
        self._mock_mode_audio = MockModeAudio(
            mock_mode_audio_enabled, mock_mode_audio_dir
        )
        self.score_manager = ScoreManager()
        self.team_score_manager = ScoreManager(
            ScoreManager.TEAM_FILE_PATH, placeholder="--------"
        )
        self.quick_score_manager = ScoreManager(ScoreManager.QUICK_FILE_PATH)
        self.mayhem_score_manager = ScoreManager(ScoreManager.MAYHEM_FILE_PATH)
        self.munchies_score_manager = ScoreManager(ScoreManager.MUNCHIES_FILE_PATH)
        self.puff_score_manager = ScoreManager(ScoreManager.PUFF_FILE_PATH)
        self.highscore_manager = self.score_manager
        self.highscore_title = "HIGHSCORES"
        self.name_entry_title = None
        self.thanks_manager = ThanksNamesManager()
        self.minigame_settings = MinigameSettingsManager()
        self.state = AppState.SCORE
        self._previous_state = AppState.SCORE
        
        self.players = {1: 0, 2: 0, 3: 0, 4: 0}
        self.current_player = 1
        self.current_ball = 1
        self.active_player_count = 1
        self._previous_player_count = 1
        self.multiball_active = False
        self.selected_game_mode = GAME_STANDARD
        self.running_game_mode = GAME_STANDARD
        self.game_mode_availability_mask = GAME_MODE_MASK_ONE_PLAYER
        self.mode_confirm_active = False
        self.mode_confirm_mode = GAME_STANDARD
        self.mode_confirm_started_at = 0.0
        self._mock_mode_start_pending = False
        self.arcade_menu_active = False
        self.selected_arcade_game = ARCADE_MUNCHIES
        self.running_arcade_game = ARCADE_MUNCHIES
        self.arcade_transition_kind = None
        self.arcade_transition_started_at = 0.0
        
        self.current_bonus = 0
        self.current_bonusx = 0
        self.party_progress = {
            p: {"beers": 0, "joints": 0, "ufo_tier": 0, "weed_ready": False}
            for p in range(1, 5)
        }
        self.party_message = ""
        self.party_message_until = 0
        self.trough_safety_fault = None
        # Az Arduino 5 Start utan kuldi. Csak a SCORE kepernyon jelenik meg,
        # es a firmware 8 mp-es kodablakaval egyutt automatikusan elmulik.
        self.service_mode_armed_until = 0.0
        # Hurry Up: mikor jar le, es milyen hosszu volt (a GUI 2X-kijelzojehez)
        self.hurry_up_until = 0.0
        self.hurry_up_seconds = 0.0
        # Uj firmware: a Steal sor tartalmazza a tenyleges 10k/20k osszeget,
        # az utana jovo Ufo10..13 csak video. Regi firmware-nel a video
        # tovabbra is a historikus 10k levonast vegzi.
        self._pending_steal_video_victim = None
        self._pending_steal_video_until = 0.0

        self.summary_data = {
            "player": 1,
            "old_score": 0,
            "multiplier": 1,
            "bonus_points": 0
        }
        self._summary_end_time = 0.0
        self._summary_done_pending = False
        self._summary_done_retry_until = 0.0
        self._summary_done_next_send = 0.0
        self._summary_session = None
        self._highscore_end_time = 0.0
        self._pending_highscore_check = None  # Ebbe mentjük a végleges pontot
        self._pending_game_over = False  # True, ha ez a SUMMARY valodi GAMEOVER-bol jott (NEXT-nel False)
        self._gameover_exit_pending = None
        self._gameover_exit_next_send = 0.0
        self._service_resume_next_send = None
        self.pending_highscore_player = 1    # melyik player ért GAMEOVER-t
        self.name_entry = NameEntryController()

        # Tobb-jatekos vegeredmeny kepernyohoz (FINAL_SCORES) - a players
        # dict pillanatkepe GAMEOVER-kor, MIELOTT nullazodik.
        self.final_scores = {1: 0, 2: 0, 3: 0, 4: 0}
        self.final_player_count = 1
        self._final_scores_end_time = 0.0
        self.final_scores_title = None

        self.mayhem_active = False
        self.mayhem_phase = ""
        self.mayhem_stage = 0
        self.mayhem_countdown = 0
        self.mayhem_jackpots = 0
        self.mayhem_required = 0
        self.mayhem_super_lit = False
        self.mayhem_stage_ends_at = 0.0
        self.mayhem_bonus_seconds = 0
        self.mayhem_jackpot_points = 0
        self.mayhem_outcome = ""
        self._mayhem_pending = None
        self._mayhem_last_completed = None
        self._mayhem_done_pending = None

        self.munchies_challenge_active = False
        self.munchies_challenge_phase = ""
        self._mock_munchies_challenge = False

        self._in_attract_loop = False
        self._attract_index = 0
        self._attract_state_end_time = 0.0

        # Az utobbi (nem SCORE_UPDATE/VIDEO) esemenyek naploja a szerviz
        # menu input-teszt kepernyojehez (kapcsolo-teszt).
        self.recent_events = deque(maxlen=12)
        self.service_menu = ServiceMenuController(
            self.score_manager,
            self.thanks_manager,
            self.recent_events,
            self.serial_reader,
            minigame_settings=self.minigame_settings,
        )
        self.minigame = None
        self._active_minigame_kind = None
        self._preloaded_minigame = None
        self._preloaded_harleycaster = None
        self.harleycaster_songs = ()
        self.harleycaster_song_index = 0
        self.harleycaster_previous_song_index = None
        self.harleycaster_lobby_slide_direction = 1
        self.harleycaster_lobby_slide_started_at = 0.0
        self.harleycaster_lobby_focus = "song"
        self.harleycaster_lobby_view = "songs"
        self.harleycaster_lobby_transition_kind = None
        self.harleycaster_lobby_transition_started_at = 0.0
        self.harleycaster_lobby_difficulty = self.minigame_settings.get_difficulty(
            "harleycaster_solo"
        )
        self.harleycaster_selected_chart = None
        self.harleycaster_player_results = {}
        self.highscore_new_index = None
        self._harleycaster_competition_locked = False
        self._harleycaster_lobby_hardware_mask = None
        self._harleycaster_lobby_audio = HarleycasterLobbyAudio()
        self._puff_loading_started_at = 0.0
        self._puff_loading_presented = False
        self._puff_loading_attempted = False
        self.puff_intro_sound_busy = lambda: False
        self.last_minigame_result = None
        self._minigame_last_tick = 0.0
        self._minigame_session = None
        self._minigame_last_input_seq = None
        self._minigame_next_heartbeat = 0.0
        self._minigame_pending_done = None
        # Ket jointos UFO Feature Wheel: a session azonosito miatt az Arduino
        # 500 ms-os ujrakuldese nem inditja ujra a mar futo sequence-et.
        self._ufo_wheel_pending = None  # (session, result, "wheel")
        self._ufo_wheel_last_completed = None
        # A Pygame-alapu PNG sequence motor a kijelzo letrehozasa utan
        # kerul ide a main.py-bol (a Surface.convert() aktiv displayt ker).
        self.png_video_player = None

        # Indulaskor rogton az attract-loop fut (Press Play -> Special
        # Thanks -> Press Play -> Hiscore -> elolrol), amig Start ki nem
        # lepteti SCORE-ba - nem a SCORE kepernyovel indulunk.
        self._enter_attract_loop()

    def preload_minigame(self, progress_callback=None):
        """Build the dormant VUK game after the display is available."""
        if self._preloaded_minigame is not None or self.minigame is not None:
            return
        started = time.monotonic()
        self._preloaded_minigame = MunchiesAbductionGame(
            autoplay_intro=False,
            progress_callback=progress_callback,
            difficulty=self.minigame_settings.get_difficulty("munchies_abduction"),
            sound_hook=self._handle_minigame_sound,
        )
        print(
            f"[munchies] preloaded in {time.monotonic() - started:.2f}s; "
            "VUK trigger is armed"
        )

    def _get_multiplier(self, bonusx_index):
        if bonusx_index == 1: return 2
        if bonusx_index == 2: return 4
        if bonusx_index == 3: return 6
        if bonusx_index == 4: return 8
        return 1

    ANALOG_TEST_EVENTS = (
        "ANALOG_INFO", "ANALOG_VALUES", "ANALOG_THRESHOLDS",
        "ANALOG_SAVED", "ANALOG_ERROR", "ANALOG_STOPPED",
    )
    SENSOR_LOG_EVENTS = (
        "SENSOR_LOG_STARTED", "SENSOR_LOG_STOPPED", "SENSOR_LOG_ERROR",
        "SENSOR_DATA",
    )

    def _is_coop_game(self):
        return getattr(self, "running_game_mode", GAME_STANDARD) == GAME_COOP

    def _select_highscore_profile(self):
        """A futó rulesethez tartozó, egymástól teljesen külön ranglista."""
        if self._is_coop_game():
            self.highscore_manager = getattr(self, "team_score_manager", None)
            self.highscore_title = "TEAM HIGH SCORES"
            self.name_entry_title = "TEAM NAME"
        elif getattr(self, "running_game_mode", GAME_STANDARD) == GAME_QUICK:
            self.highscore_manager = getattr(self, "quick_score_manager", None)
            self.highscore_title = "QUICK GAME HIGH SCORES"
            self.name_entry_title = None
        elif getattr(self, "running_game_mode", GAME_STANDARD) == GAME_MULTIBALL_MAYHEM:
            self.highscore_manager = getattr(self, "mayhem_score_manager", None)
            self.highscore_title = "MULTIBALL MAYHEM HIGH SCORES"
            self.name_entry_title = None
        elif (getattr(self, "running_game_mode", GAME_STANDARD) == GAME_ARCADE
              and getattr(self, "running_arcade_game", ARCADE_MUNCHIES)
                  == ARCADE_MUNCHIES):
            self.highscore_manager = getattr(self, "munchies_score_manager", None)
            self.highscore_title = "MUNCHIES HIGH SCORES"
            self.name_entry_title = None
        elif (getattr(self, "running_game_mode", GAME_STANDARD) == GAME_ARCADE
              and getattr(self, "running_arcade_game", ARCADE_MUNCHIES)
                  == ARCADE_PUFF_N_RIFF):
            self.highscore_manager = getattr(self, "puff_score_manager", None)
            self.highscore_title = "PUFF 'N' RIFF HIGH SCORES"
            self.name_entry_title = None
        else:
            self.highscore_manager = getattr(self, "score_manager", None)
            self.highscore_title = "HIGHSCORES"
            self.name_entry_title = None

    def handle_event(self, event: GameEvent):
        if event.kind == "SERVICE_RESUMED":
            self._service_resume_next_send = None
            return
        if self._service_resume_next_send is not None and event.kind in (
            "GAME_MODE_STATE", "GAME_MODE_CONFIRM", "ARCADE_ENTER", "ARCADE_STATE",
            "ARCADE_EXIT", "ARCADE_CONFIRM",
        ):
            # A pre-handshake selector snapshot must not steal the service UI.
            return
        if event.kind in ("SERVICE_MENU_ENTER", "LOCAL_SERVICE_MENU_ENTER"):
            # Only the firmware can authorize an interruption of physical play.
            if (event.kind == "LOCAL_SERVICE_MENU_ENTER" and
                    self.state not in self.SERVICE_MENU_ALLOWED_STATES):
                return
            self._gameover_exit_pending = None
            self._summary_done_pending = False
            self._mock_mode_start_pending = False
            self.mode_confirm_active = False
            self._cancel_mayhem_presentation()
            self.mayhem_active = False
            self._mock_mode_audio.stop_selector()
            if self.state in (
                AppState.HARLEYCASTER_LOBBY, AppState.HARLEYCASTER_GAME_LOADING,
                AppState.PUFF_LOADING, AppState.MINIGAME,
            ):
                self._abort_minigame()
            self._in_attract_loop = False
            self.service_menu.reset()
            self.state = AppState.SERVICE_MENU
            self.service_mode_armed_until = 0.0
            self._service_resume_next_send = None
            return
        if event.kind == "TROUGH_SAFETY_FAULT":
            if self.trough_safety_fault != event.args:
                print(f"[trough] ball accounting paused: {event.args}")
            self.trough_safety_fault = event.args
            return
        if event.kind == "TROUGH_SAFETY_OK":
            self.trough_safety_fault = None
            return
        # Exit/Exit1 is complete only when the firmware reports attract.
        # Until then its cabinet buttons still belong to name entry, so a
        # repeated Start must not open the GUI's next player selector.
        if getattr(self, "_gameover_exit_pending", None) is not None:
            if event.kind == "ATTRACT":
                print("[gameover] firmware attract confirmed")
                self._gameover_exit_pending = None
                return
            if event.kind == "GAME_START":
                # An authoritative new game also makes the old exit obsolete.
                self._gameover_exit_pending = None
            elif event.kind in (
                "START", "PLAYER_PRESS", "PLAYERCOUNT_NEXT", "PLUNGER",
                "FLIPPER_LEFT", "FLIPPER_RIGHT",
            ):
                return
        # Az analog teszt valaszai kizarolag a szerviz menue: ~5 Hz-en jonnek,
        # ezert nem naplozzuk oket a recent_events-be (elmosnak minden mast),
        # es nincs jatek-allapotra gyakorolt hatasuk sem.
        if event.kind in self.ANALOG_TEST_EVENTS:
            self.service_menu.handle_analog_event(event)
            return

        # A nyers meresi sorokat a SerialReader mar a hatterszalon CSV-be
        # irja es normal esetben nem is teszi a GUI queue-ba. Ez az ag a
        # START/STOP statuszt kezeli, valamint biztonsagosan elnyeli a direkt
        # beadott/mocked SENSOR_DATA esemenyt is.
        if event.kind in self.SENSOR_LOG_EVENTS:
            self.service_menu.handle_sensor_log_event(event)
            return

        if event.kind == "SUMMARY_ACK":
            ack_session = event.args[0] if event.args else None
            if ack_session is None or ack_session == self._summary_session:
                self._summary_done_pending = False
            return

        if event.kind == "SUMMARY_TIMEOUT":
            # A firmware sajat 15 mp-es vedohaloja mar kiadta a golyot.
            timeout_session = event.args[0] if event.args else None
            if timeout_session is None or timeout_session == self._summary_session:
                self._summary_done_pending = False
            return

        if event.kind not in (
            "SCORE_UPDATE", "VIDEO", "VIDEO_STOP", "GAME_MODE_STATE"
        ):
            # Kapcsolo-teszthez (szerviz menu / input_test) - minden "valodi
            # gomb" jellegu esemenyt naplozunk, a zajos SCORE_UPDATE/VIDEO-t nem.
            self.recent_events.append((time.time(), event.kind))

        if event.kind == "GAME_MODE_STATE":
            mode_id, availability_mask = event.args
            self.game_mode_availability_mask = sanitize_availability_mask(
                availability_mask
            )
            self.selected_game_mode = normalize_game_mode(
                mode_id, self.game_mode_availability_mask
            )
            self._in_attract_loop = False
            self.state = AppState.PLAYER_SELECT
            return

        if event.kind in ("ARCADE_ENTER", "ARCADE_STATE"):
            self.selected_arcade_game = normalize_arcade_game(event.args[0])
            if event.kind == "ARCADE_ENTER":
                self.arcade_menu_active = True
                self.arcade_transition_kind = "enter"
                self.arcade_transition_started_at = time.monotonic()
            self.mode_confirm_active = False
            self._in_attract_loop = False
            self.state = AppState.PLAYER_SELECT
            return

        if event.kind == "ARCADE_EXIT":
            self.arcade_menu_active = False
            self.arcade_transition_kind = "exit"
            self.arcade_transition_started_at = time.monotonic()
            self.mode_confirm_active = False
            self._in_attract_loop = False
            self.state = AppState.PLAYER_SELECT
            return

        if event.kind == "ARCADE_CONFIRM":
            self.selected_arcade_game = normalize_arcade_game(event.args[0])
            self.mode_confirm_mode = GAME_ARCADE
            self.mode_confirm_started_at = time.monotonic()
            self.mode_confirm_active = True
            self._mock_mode_start_pending = False
            self.arcade_menu_active = True
            self._in_attract_loop = False
            self.state = AppState.PLAYER_SELECT
            return

        if event.kind == "GAME_MODE_CONFIRM":
            mode_id = normalize_game_mode(
                event.args[0],
                self.game_mode_availability_mask,
                player_count=self.active_player_count,
            )
            self.selected_game_mode = mode_id
            self.mode_confirm_mode = mode_id
            self.mode_confirm_started_at = time.monotonic()
            self.mode_confirm_active = True
            self._mock_mode_start_pending = False
            self._in_attract_loop = False
            self.state = AppState.PLAYER_SELECT
            return

        if event.kind == "GAME_START":
            self.harleycaster_player_results = {}
            self.highscore_new_index = None
            self._harleycaster_competition_locked = False
            self._cancel_mayhem_presentation()
            mode_id, player_count = event.args
            self.active_player_count = player_count
            self.game_mode_availability_mask = availability_mask_for_players(
                player_count
            )
            self.selected_game_mode = normalize_game_mode(
                mode_id, self.game_mode_availability_mask, player_count=player_count
            )
            self.running_game_mode = self.selected_game_mode
            if self.running_game_mode == GAME_ARCADE:
                self.running_arcade_game = self.selected_arcade_game
            self.arcade_menu_active = False
            self.arcade_transition_kind = None
            self.mode_confirm_active = False
            self._mock_mode_start_pending = False
            self._mock_munchies_challenge = False
            self._summary_done_pending = False
            self._select_highscore_profile()
            self._in_attract_loop = False
            self.state = AppState.SCORE
            self.mayhem_active = self.running_game_mode == GAME_MULTIBALL_MAYHEM
            if self.mayhem_active:
                self.mayhem_phase = "WAITING FOR BALLS"
            self.munchies_challenge_active = (
                self.running_game_mode == GAME_ARCADE
                and self.running_arcade_game == ARCADE_MUNCHIES
            )
            if self.munchies_challenge_active:
                self.munchies_challenge_phase = "READY"
            return

        if event.kind == "MUNCHIES_PLAYER":
            player_num = event.args[0]
            self.munchies_challenge_active = self.running_arcade_game == ARCADE_MUNCHIES
            self.munchies_challenge_phase = "RUNNING"
            self.current_player = player_num
            return

        if event.kind == "MUNCHIES_RESULT":
            player_num, total = event.args
            self.players[player_num] = total
            self.munchies_challenge_phase = "RESULT"
            return

        if event.kind == "MUNCHIES_FINISH":
            winner = event.args[0]
            self.munchies_challenge_active = False
            self.final_scores = dict(self.players)
            self.final_player_count = self.active_player_count
            self.final_scores_title = (
                "PUFF 'N' RIFF RESULTS"
                if self.running_arcade_game == ARCADE_PUFF_N_RIFF
                else "MUNCHIES RESULTS"
            )
            self._select_highscore_profile()
            self._pending_highscore_check = self.players.get(winner, 0)
            self.pending_highscore_player = winner
            self._pending_game_over = True
            self._final_scores_end_time = time.time() + self.FINAL_SCORES_DURATION_SEC
            self._harleycaster_competition_locked = False
            if (self.running_arcade_game == ARCADE_PUFF_N_RIFF
                    and self.active_player_count == 1):
                self._resolve_after_summary()
            else:
                self.state = AppState.FINAL_SCORES
            return

        if event.kind == "MAYHEM_PLAYER":
            self._cancel_mayhem_presentation()
            self.mayhem_outcome = ""
            self.mayhem_active = True
            self.mayhem_phase = "WAITING FOR BALLS"
            self.current_player = event.args[0]
            self.state = AppState.SCORE
            return

        if event.kind == "MAYHEM_READY":
            player_num, countdown = event.args
            self.mayhem_active = True
            self.mayhem_phase = "READY"
            self.current_player = player_num
            self.mayhem_countdown = countdown
            self.state = AppState.SCORE
            return

        if event.kind == "MAYHEM_STAGE":
            self._cancel_mayhem_presentation()
            player_num, stage, seconds, required = event.args
            self.mayhem_active = True
            self.mayhem_phase = "STAGE"
            self.current_player = player_num
            self.current_ball = stage
            self.mayhem_stage = stage
            self.mayhem_required = required
            self.mayhem_jackpots = 0
            self.mayhem_super_lit = False
            self.mayhem_stage_ends_at = time.monotonic() + seconds
            self.state = AppState.SCORE
            return

        if event.kind == "MAYHEM_PROGRESS":
            stage, jackpots, required, super_lit = event.args
            self.mayhem_stage = stage
            self.mayhem_jackpots = jackpots
            self.mayhem_required = required
            self.mayhem_super_lit = super_lit
            return

        if event.kind == "MAYHEM_SUPER_LIT":
            self.mayhem_super_lit = True
            return

        if event.kind == "MAYHEM_TRANSITION":
            session, phase, player_num, stage, points = event.args
            if not self.mayhem_active or self.state not in (AppState.SCORE, AppState.PNG_VIDEO):
                return
            if session == self._mayhem_last_completed:
                self._send_minigame_line(f"MAYHEM_DONE,{session}")
                return
            if self._mayhem_pending is not None and self._mayhem_pending[0] == session:
                return  # Firmware retry must not restart the clip or text timer.
            self._cancel_mayhem_presentation()
            if self.state == AppState.PNG_VIDEO and self.png_video_player is not None:
                self.png_video_player.stop()
            self.state = AppState.SCORE
            self.current_player = player_num
            self.mayhem_stage = stage
            self.mayhem_phase = phase
            self.mayhem_jackpot_points = points
            self._mayhem_pending = (session, phase, time.monotonic() + self.MAYHEM_CELEBRATION_SEC)
            if phase == "INTRO":
                video_name = (
                    resolve_serial_video_name(f"Multiball{stage}", self.png_video_player.clip_names)
                    if self.png_video_player is not None else None
                )
                if video_name is not None and self.png_video_player.start(video_name):
                    self.state = AppState.PNG_VIDEO
                else:
                    print(f"[mayhem] intro unavailable, stage={stage}; releasing firmware")
                    self._complete_mayhem_presentation()
            return

        if event.kind == "MAYHEM_ACK":
            if self._mayhem_done_pending is not None and self._mayhem_done_pending[0] == event.args[0]:
                self._mayhem_done_pending = None
            return

        if event.kind == "MAYHEM_STAGE_END":
            self._cancel_mayhem_presentation()
            stage, jackpots, bonus_seconds = event.args[:3]
            self.mayhem_outcome = event.args[3] if len(event.args) > 3 else ""
            self.mayhem_phase = "BALLS RETURNING"
            self.mayhem_stage = stage
            self.mayhem_jackpots = jackpots
            self.mayhem_bonus_seconds = bonus_seconds
            return

        if event.kind == "MAYHEM_RESULT":
            player_num, total = event.args
            self.players[player_num] = total
            return

        if event.kind == "MAYHEM_FINISH":
            self._cancel_mayhem_presentation()
            winner = event.args[0]
            self.mayhem_active = False
            self.final_scores = dict(self.players)
            self.final_player_count = self.active_player_count
            self.final_scores_title = "MULTIBALL MAYHEM RESULTS"
            self._select_highscore_profile()
            self._pending_highscore_check = self.players.get(winner, 0)
            self.pending_highscore_player = winner
            self._pending_game_over = True
            self._final_scores_end_time = time.time() + self.FINAL_SCORES_DURATION_SEC
            self.state = AppState.FINAL_SCORES
            return

        if event.kind == "MUNCHIES_ACK":
            session = event.args[0] if event.args else None
            if self._minigame_pending_done is not None:
                pending_session = self._minigame_pending_done[0]
                if session == pending_session:
                    print(f"[munchies] firmware ACK, session={session}")
                    self._minigame_pending_done = None
            return

        if event.kind == "MUNCHIES_INPUT":
            session, sequence, mask = event.args
            if session != self._minigame_session:
                return
            # Soros vonalon sorrendtartoak a csomagok. A modulo-16 bites
            # vizsgalat a sequence atfordulasat is helyesen kezeli.
            if self._minigame_last_input_seq is not None:
                delta = (sequence - self._minigame_last_input_seq) & 0xFFFF
                if delta == 0 or delta >= 0x8000:
                    return
            self._minigame_last_input_seq = sequence
            if self.state == AppState.HARLEYCASTER_LOBBY:
                previous = self._harleycaster_lobby_hardware_mask
                self._harleycaster_lobby_hardware_mask = mask
                if previous is None:
                    # A firmware a lobby alatt is 50 ms-onkent ujrakuldi
                    # az allapotot, ezert az elso csomag nem gombnyomas,
                    # hanem a kiindulasi allapot. Egy a lobby nyitasakor
                    # mar lenyomva tartott flipper igy nem leptet egyet
                    # magatol a dallistan.
                    return
                rising = mask & ~previous
                if rising & 0x01:
                    self._navigate_harleycaster_lobby(-1)
                if rising & 0x02:
                    self._navigate_harleycaster_lobby(1)
                if rising & 0x04:
                    self._toggle_harleycaster_lobby_focus()
                if rising & 0x08:
                    self._confirm_harleycaster_lobby()
                return
            if self.state != AppState.MINIGAME or self.minigame is None:
                return
            self.minigame.set_hardware_input(mask)
            return

        if event.kind == "MUNCHIES_ABORT":
            session = None
            reason = event.args[1] if len(event.args) > 1 else "UNKNOWN"
            if event.args:
                try:
                    session = int(event.args[0])
                except (TypeError, ValueError):
                    pass
            if (
                self.state in (
                    AppState.HARLEYCASTER_LOBBY,
                    AppState.HARLEYCASTER_GAME_LOADING,
                    AppState.PUFF_LOADING,
                    AppState.MINIGAME,
                )
                and (session is None or session == self._minigame_session)
            ):
                print(
                    f"[munchies] firmware megszakitas, "
                    f"session={session}, reason={reason}"
                )
                self._abort_minigame()
            return

        # A minijatek alatt a flipper/plunger hardveres el-es felengedes
        # esemenyei kozvetlenul a jatekmenethez tartoznak.
        if self.state == AppState.MINIGAME and self.minigame is not None and (
            "FLIPPER" in event.kind or "PLUNGER" in event.kind or event.kind == "PLAYER_PRESS"
        ):
            self.minigame.handle_event(event)
            return

        # A firmware szervizmodja ugyanazt a negy fizikai gombot kuldi fel,
        # amit a menu pygame-billentyukent mar eddig is kezelt.
        if self.state == AppState.SERVICE_MENU and event.kind in (
            "SERVICE_LEFT", "SERVICE_RIGHT", "SERVICE_CONFIRM", "SERVICE_BACK",
        ):
            self.service_menu.handle_cabinet_input(event.kind)
            return

        if event.kind == "SCORE_UPDATE":
            score, num_players, player, ball, bonus, bonusx = event.args[:6]
            self.active_player_count = num_players
            if len(event.args) >= 7:
                # A firmware minden score snapshotban visszaigazolja az
                # inditaskor lezart rulesetet. Igy egy elveszett GAME_START
                # sor vagy kesobbi selector-allapot sem szakithatja ket
                # kulon jatekospontra a CO-OP csapatot.
                running_mode = normalize_game_mode(
                    event.args[6],
                    availability_mask_for_players(num_players),
                    player_count=num_players,
                )
                self.running_game_mode = running_mode
                self._select_highscore_profile()
            if self._is_coop_game() and self.state != AppState.PLAYER_SELECT:
                for team_player in range(1, num_players + 1):
                    self.players[team_player] = score
            else:
                self.players[player] = score
            self.current_player = player
            self.current_ball = ball
            self.current_bonus = bonus
            self.current_bonusx = bonusx

            # A valodi firmware kulon GAME_MODE snapshotot is kuld. A PC-s
            # mock csak SCORE_UPDATE-t general, ezert itt tartjuk vele
            # szinkronban a Co-op 2P+ elerhetoseget es a fallbacket.
            if self.state == AppState.PLAYER_SELECT:
                self.game_mode_availability_mask = availability_mask_for_players(
                    num_players
                )
                self.selected_game_mode = normalize_game_mode(
                    self.selected_game_mode,
                    self.game_mode_availability_mask,
                    player_count=num_players,
                )
            
            if self.state not in (
                AppState.SUMMARY, AppState.HIGHSCORE, AppState.NAME_ENTRY,
                AppState.PRESS_START, AppState.SPECIAL_THANKS, AppState.LOGO,
                AppState.BEAT_SCORE, AppState.SERVICE_MENU,
                AppState.HARLEYCASTER_LOBBY,
                AppState.HARLEYCASTER_GAME_LOADING,
                AppState.PUFF_LOADING,
                AppState.MINIGAME,
                AppState.PNG_VIDEO,
                AppState.PLAYER_SELECT,
            ):
                self.state = AppState.SCORE
                self._in_attract_loop = False

        elif event.kind == "HURRY_UP":
            seconds = event.args[0] if event.args else 0
            if seconds > 0:
                self.hurry_up_until = time.time() + seconds
                self.hurry_up_seconds = seconds
            else:
                self.hurry_up_until = 0.0

        elif event.kind == "PARTY_STATE":
            player, beers, joints, ufo_tier, weed_ready = event.args
            progress = {
                "beers": beers,
                "joints": joints,
                "ufo_tier": ufo_tier,
                "weed_ready": weed_ready,
            }
            if self._is_coop_game():
                for team_player in range(1, self.active_player_count + 1):
                    self.party_progress[team_player] = dict(progress)
            else:
                self.party_progress[player] = progress

        elif event.kind == "PARTY_EVENT":
            player, party_event = event.args
            messages = {
                "BEER": "BEER COLLECTED",
                "BEER_FULL": "BEER FULL - ROLL A JOINT",
                "CHOOSE": "CHOOSE: UFO / GET HIGH / ROLL A JOINT",
                "NEED_BEER": "GET A BEER TO ROLL A JOINT",
                "SPINNER": "GET HIGH - MULTIBALL PROGRESS",
                "CASHOUT": "UFO CASH OUT",
                "SUPER_CASHOUT": "SUPER CASH OUT",
                "JOINT1": "JOINT 1/3 - SUPER CASH OUT LIT",
                "JOINT2": "JOINT 2/3 - FEATURE WHEEL LIT",
                "FEATURE_WHEEL": "UFO FEATURE WHEEL",
                "WHEEL_EXTRA_BALL": "EXTRA BALL AWARDED",
                "WHEEL_HURRY_UP": "HURRY UP!",
                "WHEEL_MUNCHIES": "MUNCHIES!",
                "LOVE_PACK": "LOVE PACK! SHOOT THE UFO FOR COKE!",
                "SPACE_COKE": "SPACE COKE MULTIBALL",
            }
            self.party_message = messages.get(party_event, party_event.replace("_", " "))
            self.party_message_until = time.time() + (
                6.0 if party_event == "LOVE_PACK" else 3.5
            )

        elif event.kind == "UFO_WHEEL_START":
            session, result = event.args

            # A firmware DONE-ig ujrakuldi a START-ot. Futaskor nem restartoljuk
            # a sequence-et; mar befejezett sessionre csak a DONE-t ismeteljuk.
            if session == self._ufo_wheel_last_completed:
                self._send_ufo_wheel_done(session)
                return
            if self._ufo_wheel_pending is not None:
                if session == self._ufo_wheel_pending[0]:
                    return
                # Egy uj firmware-session felulirhat egy arva regi allapotot.
                self._ufo_wheel_pending = None

            if self.state not in (AppState.SCORE, AppState.PNG_VIDEO):
                print(
                    f"[ufo-wheel] GUI foglalt, tovabblepes video nelkul: "
                    f"session={session}, state={self.state.name}"
                )
                self._ufo_wheel_last_completed = session
                self._send_ufo_wheel_done(session)
                return
            if self.png_video_player is None:
                print(f"[ufo-wheel] video motor nem elerheto, session={session}")
                self._ufo_wheel_last_completed = session
                self._send_ufo_wheel_done(session)
                return

            requested_name = f"UfoWheel_{result}"
            video_name = resolve_serial_video_name(
                requested_name,
                self.png_video_player.clip_names,
            )
            if video_name is None or not self.png_video_player.start(video_name):
                print(
                    f"[ufo-wheel] hianyzo/hibas sequence: {requested_name}; "
                    f"session={session}"
                )
                self._ufo_wheel_last_completed = session
                self._send_ufo_wheel_done(session)
                return

            self._ufo_wheel_pending = (session, result, "wheel")
            self._in_attract_loop = False
            self.state = AppState.PNG_VIDEO

        elif event.kind == "SCORE_STEAL":
            victim, amount = event.args
            self.players[victim] = max(0, self.players[victim] - amount)
            self._pending_steal_video_victim = victim
            self._pending_steal_video_until = time.time() + 2.0

        elif event.kind == "NEXT" or event.kind == "GAMEOVER":
            self._summary_session = (
                event.args[0] if event.kind == "NEXT" and event.args else None
            )
            # A Tilt sequence introja egyszer fut, majd a LOOP_INFO szerinti
            # resz addig ismetlodik, amig a firmware a drain utan NEXT/END-et
            # nem kuld. Ugyanez a biztos leallitas mas, drain kozben meg futo
            # PNG-klipnel is helyes.
            if self.state == AppState.PNG_VIDEO and self.png_video_player is not None:
                self.png_video_player.stop()

            mult = self._get_multiplier(self.current_bonusx)
            bonus_total = self.current_bonus * mult
            
            self.summary_data = {
                "player": self.current_player,
                "old_score": self.players[self.current_player],
                "multiplier": mult,
                "bonus_points": bonus_total
            }
            
            self.players[self.current_player] += bonus_total
            self._start_summary()
            
            if event.kind == "GAMEOVER":
                # 1. A GYOZTES (legmagasabb pontszamu) jatekos pontjat merjuk
                #    a hiscore-tablahoz - NEM az utolsokent befejezo jatekosét!
                #    (Tobbjatekos modban a game over mindig az utolso jatekos
                #    utolso golyojanal jon, es korabban az o pontja ment be.)
                #    A tenyleges mentes csak a nevbeiras utan tortenik meg
                #    (lasd tick() / NAME_ENTRY allapot).
                if self._is_coop_game():
                    self.highscore_manager = getattr(
                        self, "team_score_manager", None
                    )
                    self.highscore_title = "TEAM HIGH SCORES"
                    self.name_entry_title = "TEAM NAME"
                    self._pending_highscore_check = self.players.get(
                        self.current_player, 0
                    )
                    self.pending_highscore_player = 0
                else:
                    winner = max(
                        range(1, self.active_player_count + 1),
                        key=lambda p: self.players.get(p, 0),
                    )
                    self._select_highscore_profile()
                    self._pending_highscore_check = self.players[winner]
                    self.pending_highscore_player = winner
                self._pending_game_over = True

                # 1b. Pillanatkep mindenki vegso allasarol a FINAL_SCORES
                #     kepernyohoz, MIELOTT a players dict nullazodik.
                self.final_scores = dict(self.players)
                self.final_player_count = self.active_player_count
                self.final_scores_title = None

                # 2. Csak EZUTÁN nullázzuk a változókat
                self.players = {1: 0, 2: 0, 3: 0, 4: 0}
                self.current_player = 1
                self.current_ball = 1
                self.active_player_count = 1
                self.current_bonus = 0
                self.current_bonusx = 0
                self.party_progress = {
                    p: {"beers": 0, "joints": 0, "ufo_tier": 0, "weed_ready": False}
                    for p in range(1, 5)
                }
                self.party_message = ""
                self.party_message_until = 0.0
                self._pending_steal_video_victim = None
                self._pending_steal_video_until = 0.0
            else:
                self._pending_highscore_check = None
                self._pending_game_over = False

        elif event.kind == "FLIPPER_LEFT":
            if self.state == AppState.HARLEYCASTER_LOBBY:
                self._navigate_harleycaster_lobby(-1)
            elif self.state == AppState.PLAYER_SELECT and not self.mode_confirm_active:
                if self.arcade_menu_active:
                    self.selected_arcade_game = step_arcade_game(
                        self.selected_arcade_game, -1
                    )
                else:
                    self.selected_game_mode = step_game_mode(
                        self.selected_game_mode,
                        self.game_mode_availability_mask,
                        -1,
                    )
                self._mock_mode_audio.navigate(-1)
            elif self.state == AppState.NAME_ENTRY:
                self.name_entry.prev_char()

        elif event.kind == "FLIPPER_RIGHT":
            if self.state == AppState.HARLEYCASTER_LOBBY:
                self._navigate_harleycaster_lobby(1)
            elif self.state == AppState.PLAYER_SELECT and not self.mode_confirm_active:
                if self.arcade_menu_active:
                    self.selected_arcade_game = step_arcade_game(
                        self.selected_arcade_game, 1
                    )
                else:
                    self.selected_game_mode = step_game_mode(
                        self.selected_game_mode,
                        self.game_mode_availability_mask,
                        1,
                    )
                self._mock_mode_audio.navigate(1)
            elif self.state == AppState.NAME_ENTRY:
                self.name_entry.next_char()

        elif event.kind == "PLAYER_PRESS":
            if self.state == AppState.HARLEYCASTER_LOBBY:
                self._toggle_harleycaster_lobby_focus()
            elif (self.state == AppState.PLAYER_SELECT
                    and self.arcade_menu_active
                    and not self.mode_confirm_active):
                self.arcade_menu_active = False
                self.arcade_transition_kind = "exit"
                self.arcade_transition_started_at = time.monotonic()
                getattr(self._mock_mode_audio, "exit_arcade", lambda: None)()
            elif self.state == AppState.NAME_ENTRY:
                self.name_entry.confirm()

        elif event.kind == "START":
            if self.state == AppState.HARLEYCASTER_LOBBY:
                self._confirm_harleycaster_lobby()
            elif self.state == AppState.NAME_ENTRY:
                self.name_entry.skip()
            elif self.state == AppState.PLAYER_SELECT:
                # PC-s mockban az Arduino GAME_MODE_CONFIRM -> 1.6 s nyugalmi
                # helyzet + 0.65 s fade -> GAME_START sorrendjet reprodukaljuk.
                if not self.mode_confirm_active:
                    if (not self.arcade_menu_active
                            and self.selected_game_mode == GAME_ARCADE):
                        self.arcade_menu_active = True
                        self.selected_arcade_game = ARCADE_MUNCHIES
                        self.arcade_transition_kind = "enter"
                        self.arcade_transition_started_at = time.monotonic()
                        getattr(
                            self._mock_mode_audio, "enter_arcade", lambda: None
                        )()
                        return
                    self.selected_game_mode = normalize_game_mode(
                        self.selected_game_mode,
                        self.game_mode_availability_mask,
                        player_count=self.active_player_count,
                    )
                    self.mode_confirm_mode = self.selected_game_mode
                    self.mode_confirm_started_at = time.monotonic()
                    self.mode_confirm_active = True
                    self._mock_mode_start_pending = True
                    self._mock_mode_audio.play(self.selected_game_mode)
            elif self.state in (AppState.PRESS_START, AppState.SPECIAL_THANKS, AppState.LOGO, AppState.BEAT_SCORE) or \
                    (self._in_attract_loop and self.state == AppState.HIGHSCORE):
                # Barmely attract-kepernyorol (akar a teljes loopban, akar
                # egy-egy kepernyo onallo dev-tesztelesekor) a Start
                # kilepteti a jatekost a SCORE kepernyore.
                self._in_attract_loop = False
                self.selected_game_mode = GAME_STANDARD
                self.game_mode_availability_mask = GAME_MODE_MASK_ONE_PLAYER
                self.state = AppState.PLAYER_SELECT
                self._mock_mode_audio.start_selector()

        elif event.kind == "ATTRACT":
            # Elinditja a teljes attract-loopot: Press Play -> Special
            # Thanks -> Press Play -> Hiscore -> elolrol, amig Start ki
            # nem lepteti (lasd fent).
            if self.state in (AppState.SCORE, AppState.PLAYER_SELECT):
                self._enter_attract_loop()

        elif event.kind == "ESCAPE_TO_ATTRACT":
            # Globalis "vissza az attract-loopba" gyorsgomb (Esc): barmikor
            # hasznalhato, amikor NEM mar az attract-loop fut (pl. dev
            # elonezeti kepernyon, jatek utani Hiscore-on, stb.). Ha mar
            # loopban vagyunk, nem csinal semmit.
            if not self._in_attract_loop:
                self._enter_attract_loop()

        elif event.kind == "SERVICE_ARMED":
            self.service_mode_armed_until = time.time() + 8.0

        elif event.kind == "SERVICE_DISARMED":
            self.service_mode_armed_until = 0.0

        elif event.kind == "DEV_THX":
            # IDEIGLENES teszt-esemeny: csak a Special Thanks kepernyo
            # onallo, loopon kivuli elonezetehez (gyors vizualis check).
            if self.state == AppState.SCORE:
                self.state = AppState.SPECIAL_THANKS

        elif event.kind == "DEV_LOGO":
            # IDEIGLENES teszt-esemeny: csak a Logo kepernyo onallo,
            # loopon kivuli elonezetehez (gyors vizualis check). Meg
            # nincs bekotve az attract-loopba.
            if self.state == AppState.SCORE:
                self.state = AppState.LOGO

        elif event.kind == "DEV_BEAT_SCORE":
            # IDEIGLENES teszt-esemeny: csak a Beat This Score kepernyo
            # onallo, loopon kivuli elonezetehez. Meg nincs bekotve az
            # attract-loopba.
            if self.state == AppState.SCORE:
                self.state = AppState.BEAT_SCORE

        elif event.kind == "GUITAR_SOLO_START":
            # Eloszor a tortenetkep jelenik meg. A Harleycaster csak a
            # kovetkezo main-loop frame-ben kezd betoltodni, igy a lassabb
            # Raspberry Pi-n sem fekete/fagyott kep fogadja a jatekost.
            session = event.args[0] if event.args else None
            if (session is not None and self._minigame_pending_done is not None
                    and session == self._minigame_pending_done[0]):
                # A delayed START cannot replay a run awaiting its DONE ack.
                self._send_minigame_line(
                    f"MG_DONE,{session},{self._minigame_pending_done[1]}"
                )
                return
            if (session is not None and session == self._minigame_session
                    and self.state in (
                        AppState.HARLEYCASTER_LOBBY,
                        AppState.HARLEYCASTER_GAME_LOADING,
                        AppState.PUFF_LOADING,
                        AppState.MINIGAME,
                    )):
                # Retries must not restart loading or falsely acknowledge it.
                self._send_minigame_line(f"MG_ALIVE,{session}")
                if self.state == AppState.MINIGAME:
                    self._send_minigame_line(f"MG_READY,{session}")
                return
            if self.state != AppState.SCORE or self.minigame is not None:
                if session is not None:
                    self._send_minigame_line(f"MG_BUSY,{session}")
                return
            self._minigame_session = session
            self._minigame_last_input_seq = None
            self._minigame_pending_done = None
            self._active_minigame_kind = "harleycaster_solo"
            self._minigame_next_heartbeat = time.monotonic()
            if session is not None:
                self._send_minigame_line(f"MG_ALIVE,{session}")
                self._arm_minigame_heartbeat(session)
            self._puff_loading_started_at = 0.0
            self._puff_loading_presented = False
            self._puff_loading_attempted = False
            self._in_attract_loop = False
            self._harleycaster_lobby_audio.stop_preview(0)
            if self._harleycaster_competition_locked:
                # All players in this competition replay the same selection.
                # Assets are already decoded, so skip title, lobby and loader.
                self._puff_loading_presented = True
                self._puff_loading_started_at = time.monotonic()
                self.state = AppState.HARLEYCASTER_GAME_LOADING
            else:
                self.state = AppState.PUFF_LOADING

        elif event.kind == "MUNCHIES_START":
            session = event.args[0] if event.args else None

            # A firmware a READY megjoveteleig ujrakuldi a START-ot. Egy mar
            # futo, azonos sessionre ezert csak megismetli a valaszt.
            if self.state == AppState.MINIGAME and self.minigame is not None:
                if session is not None and session == self._minigame_session:
                    self._send_minigame_line(f"MG_READY,{session}")
                    self._arm_minigame_heartbeat(session)
                return

            # Az UFO elsobbseget kap egy eppen futo klippel szemben: a golyo
            # mar fizikailag a VUK-ban all, nem varhat egy video vegere.
            if self.state in (AppState.SCORE, AppState.PNG_VIDEO):
                if self._preloaded_minigame is not None:
                    self.minigame = self._preloaded_minigame
                    self._preloaded_minigame = None
                    self.minigame.set_difficulty(
                        self.minigame_settings.get_difficulty("munchies_abduction")
                    )
                    self.minigame.activate()
                else:
                    # Fallback for an early trigger if boot preloading failed
                    # or was deliberately disabled.
                    self.minigame = MunchiesAbductionGame(
                        difficulty=self.minigame_settings.get_difficulty(
                            "munchies_abduction"
                        ),
                        sound_hook=self._handle_minigame_sound,
                    )
                self._minigame_session = session
                self._active_minigame_kind = "munchies_abduction"
                self._minigame_last_input_seq = None
                self._minigame_pending_done = None
                now = time.monotonic()
                # A READY utan rogton kuldunk egy ALIVE-ot is. Ez lezárja azt
                # az inditasi rest, amelyben egy lassabb elso render vagy USB
                # utemezes miatt a firmware meg az elso 500 ms-os heartbeat
                # elott watchdogot kezdhetne szamolni.
                self._minigame_next_heartbeat = now
                self._minigame_last_tick = now
                self._in_attract_loop = False
                if (getattr(self, "running_game_mode", GAME_STANDARD) == GAME_ARCADE
                        and getattr(self, "running_arcade_game", ARCADE_MUNCHIES)
                            == ARCADE_MUNCHIES):
                    self.munchies_challenge_active = True
                    self.munchies_challenge_phase = "RUNNING"
                    if hasattr(self.minigame, "set_challenge_player"):
                        self.minigame.set_challenge_player(self.current_player)
                elif hasattr(self.minigame, "set_challenge_player"):
                    self.minigame.set_challenge_player(None)
                self.state = AppState.MINIGAME
                if session is not None:
                    self._send_minigame_line(f"MG_READY,{session}")
                    self._service_minigame_protocol(now)
                    self._arm_minigame_heartbeat(session)
            elif session is not None:
                self._send_minigame_line(f"MG_BUSY,{session}")

        elif event.kind == "PNG_VIDEO_RANDOM":
            # Fejlesztoi PNG-videoag: nyugalmi SCORE-bol indulhat, egy mar
            # futo PNG-videot pedig ugyanazzal a triggerrel azonnal lecserel.
            # Mas allapot (summary, minijatek, menu) foglaltnak
            # szamit, ott a trigger szandekosan nem csinal semmit.
            if self.state in (AppState.SCORE, AppState.PNG_VIDEO) and self.png_video_player is not None:
                selected = self.png_video_player.start_random()
                if selected is not None:
                    self._in_attract_loop = False
                    self.state = AppState.PNG_VIDEO
                elif self.state == AppState.PNG_VIDEO:
                    # Ha egy hibas/mar eltunt sequence-re valtaskor nem tud
                    # elindulni az uj klip, ne maradjunk fekete videostate-ben.
                    self.state = AppState.SCORE

        elif event.kind == "VIDEO":
            if self.mayhem_active and self.mayhem_phase in ("INTRO", "JACKPOT", "VICTORY"):
                return  # Keep the transition intact while physical play continues.
            requested_name = str(event.args[0])

            # Ufo10..13 = az UFO "pontlopas" videoja. Az uj firmware elotte
            # pontos Steal sort kuld (10k vagy Super Cashoutnal 20k); regi
            # firmware-nel tovabbra is itt alkalmazzuk a historikus 10k-t.
            if requested_name.casefold() in ("ufo10", "ufo11", "ufo12", "ufo13"):
                victim = int(requested_name[3:]) - 9  # Ufo10 -> 1 ... Ufo13 -> 4
                if (self._pending_steal_video_victim == victim
                        and time.time() <= self._pending_steal_video_until):
                    self._pending_steal_video_victim = None
                    self._pending_steal_video_until = 0.0
                else:
                    self._pending_steal_video_victim = None
                    self._pending_steal_video_until = 0.0
                    self.players[victim] = max(0, self.players[victim] - 10000)

            # Minden platform ugyanazt a Pygame PNG-sequence motort hasznalja.
            # Egy uj soros trigger a mar futo klipet is azonnal lecsereli.
            if self.state in (AppState.SCORE, AppState.PNG_VIDEO):
                if self.png_video_player is None:
                    print(f"[png-video] trigger kihagyva, a motor meg nincs kesz: {requested_name}")
                    return
                video_name = resolve_serial_video_name(
                    requested_name,
                    self.png_video_player.clip_names,
                )
                if video_name is None:
                    print(
                        f"[png-video] nincs sequence a soros parancshoz: "
                        f"{requested_name}"
                    )
                    return
                if self.png_video_player.start(video_name):
                    self._in_attract_loop = False
                    self.state = AppState.PNG_VIDEO

        elif event.kind == "VIDEO_STOP":
            if self.state == AppState.PNG_VIDEO and self.png_video_player is not None:
                self.png_video_player.stop()
                if self._ufo_wheel_pending is not None:
                    session, _result, _phase = self._ufo_wheel_pending
                    self._ufo_wheel_pending = None
                    self._ufo_wheel_last_completed = session
                    self._send_ufo_wheel_done(session)
                self.state = AppState.SCORE

    def _send_exit_to_firmware(self, variant: str):
        """Retry the game-over exit until firmware confirms with Attract.

        Keep the pending command even when the serial write fails: it must
        survive a temporary disconnect. Mock mode has no firmware to wait for.
        """
        if (self.serial_reader is None
                or getattr(self.serial_reader, "has_connected", True) is False):
            return
        self._gameover_exit_pending = variant
        self._gameover_exit_next_send = 0.0
        self._service_gameover_exit_protocol(time.monotonic())

    def _service_gameover_exit_protocol(self, now: float):
        variant = self._gameover_exit_pending
        if variant is None or now < self._gameover_exit_next_send:
            return
        # No retry deadline: giving up would leave intmon == 2 forever.
        self._gameover_exit_next_send = now + self.GAMEOVER_EXIT_RETRY_SEC
        if hasattr(self.serial_reader, "send_line"):
            self.serial_reader.send_line(variant)
        elif hasattr(self.serial_reader, "send_raw"):
            self.serial_reader.send_raw(variant + "\n")

    def _send_service_exit_to_firmware(self):
        if self.serial_reader is not None and hasattr(self.serial_reader, "send_raw"):
            self.serial_reader.send_raw("SERVICE_EXIT\n")

    def resume_cabinet_service(self):
        """Restore cabinet input ownership after the updater releases serial."""
        self._service_resume_next_send = 0.0

    def _service_resume_protocol(self, now):
        if self._service_resume_next_send is None or now < self._service_resume_next_send:
            return
        self._service_resume_next_send = now + 0.5
        self._send_minigame_line("SERVICE_RESUME")

    def _send_minigame_line(self, text: str) -> bool:
        if self.serial_reader is None:
            return False
        if hasattr(self.serial_reader, "send_line"):
            return self.serial_reader.send_line(text)
        # Minimal fake/older SerialReader compatibility for tests and local
        # tools. A real recent reader always takes the send_line branch.
        if hasattr(self.serial_reader, "send_raw"):
            return self.serial_reader.send_raw(text + "\n")
        return False

    def _send_ufo_wheel_done(self, session: int) -> bool:
        return self._send_minigame_line(f"WHEEL_DONE,{session}")

    def _cancel_mayhem_presentation(self):
        pending = getattr(self, "_mayhem_pending", None)
        if pending is not None and pending[1] == "INTRO":
            if self.png_video_player is not None:
                self.png_video_player.stop()
            if self.state == AppState.PNG_VIDEO:
                self.state = AppState.SCORE
        self._mayhem_pending = None
        self._mayhem_done_pending = None

    def _complete_mayhem_presentation(self):
        pending = self._mayhem_pending
        if pending is None:
            return
        session = pending[0]
        self._mayhem_pending = None
        self._mayhem_last_completed = session
        self.state = AppState.SCORE
        now = time.monotonic()
        self._mayhem_done_pending = (session, now + self.MAYHEM_DONE_RETRY_WINDOW_SEC, now)
        self._service_mayhem_protocol(now)

    def _service_mayhem_protocol(self, now):
        pending = getattr(self, "_mayhem_pending", None)
        if pending is not None and pending[1] != "INTRO" and now >= pending[2]:
            self._complete_mayhem_presentation()
        done = getattr(self, "_mayhem_done_pending", None)
        if done is None:
            return
        session, deadline, next_send = done
        if now >= deadline:
            self._mayhem_done_pending = None
        elif now >= next_send:
            self._send_minigame_line(f"MAYHEM_DONE,{session}")
            self._mayhem_done_pending = (session, deadline, now + self.MAYHEM_DONE_RETRY_SEC)

    def _handle_minigame_sound(self, name: str):
        """Forward gameplay outcomes to the cabinet light controller."""
        session = self._minigame_session
        if session is None or self.state != AppState.MINIGAME:
            return
        if name == "collect":
            self._send_minigame_line(f"MG_PICKUP,{session},GOOD")
        elif name == "bad_pickup":
            self._send_minigame_line(f"MG_PICKUP,{session},BAD")
        elif name == "collection_complete":
            self._send_minigame_line(f"MG_COLLECTION,{session}")

    @property
    def harleycaster_current_song(self):
        if not self.harleycaster_songs:
            return None
        index = self.harleycaster_song_index % len(self.harleycaster_songs)
        return self.harleycaster_songs[index]

    @property
    def harleycaster_difficulty_label(self):
        return self.minigame_settings.LEVEL_LABELS[
            self.minigame_settings.clamp(self.harleycaster_lobby_difficulty)
        ]

    def _open_harleycaster_lobby(self):
        try:
            self.harleycaster_songs = discover_lobby_songs()
        except HarleycasterAssetError as exc:
            print(f"[harleycaster] lobby nem indithato: {exc}")
            self.party_message = "HARLEYCASTER ASSET ERROR"
            self.party_message_until = time.time() + 4.0
            if self._minigame_session is not None:
                self._send_minigame_line(f"MG_BUSY,{self._minigame_session}")
            self._abort_minigame()
            return
        self.harleycaster_song_index = 0
        self.harleycaster_previous_song_index = None
        self.harleycaster_lobby_slide_direction = 1
        self.harleycaster_lobby_slide_started_at = time.monotonic()
        self.harleycaster_lobby_focus = "song"
        self.harleycaster_lobby_view = "songs"
        self.harleycaster_lobby_transition_kind = None
        self.harleycaster_lobby_transition_started_at = 0.0
        self.harleycaster_lobby_difficulty = self.minigame_settings.get_difficulty(
            "harleycaster_solo"
        )
        self._harleycaster_lobby_hardware_mask = None
        song = self.harleycaster_current_song
        self.harleycaster_selected_chart = song.chart_path if song else None
        self.state = AppState.HARLEYCASTER_LOBBY
        self._harleycaster_lobby_audio.request_preview(song)

    def _navigate_harleycaster_lobby(self, direction):
        direction = -1 if direction < 0 else 1
        if self.harleycaster_lobby_view == "difficulty":
            self.harleycaster_lobby_difficulty = self.minigame_settings.clamp(
                self.harleycaster_lobby_difficulty + direction
            )
        elif self.harleycaster_songs:
            self.harleycaster_previous_song_index = self.harleycaster_song_index
            self.harleycaster_song_index = (
                self.harleycaster_song_index + direction
            ) % len(self.harleycaster_songs)
            self.harleycaster_lobby_slide_direction = direction
            self.harleycaster_lobby_slide_started_at = time.monotonic()
            self.harleycaster_selected_chart = (
                self.harleycaster_current_song.chart_path
            )
            self._harleycaster_lobby_audio.request_preview(
                self.harleycaster_current_song
            )
        self._harleycaster_lobby_audio.navigate(direction)

    def _toggle_harleycaster_lobby_focus(self):
        if self.harleycaster_lobby_view == "difficulty":
            self.harleycaster_lobby_view = "songs"
            self.harleycaster_lobby_focus = "song"
            self.harleycaster_lobby_transition_kind = "exit"
            self.harleycaster_lobby_transition_started_at = time.monotonic()
            self._harleycaster_lobby_audio.select()

    def _confirm_harleycaster_lobby(self):
        song = self.harleycaster_current_song
        if song is None:
            self._abort_minigame()
            return
        self.harleycaster_selected_chart = song.chart_path
        if self.harleycaster_lobby_view == "songs":
            self.harleycaster_lobby_view = "difficulty"
            self.harleycaster_lobby_focus = "difficulty"
            self.harleycaster_lobby_transition_kind = "enter"
            self.harleycaster_lobby_transition_started_at = time.monotonic()
            self._harleycaster_lobby_audio.select()
            return
        self._puff_loading_started_at = 0.0
        self._puff_loading_presented = False
        self._puff_loading_attempted = False
        self._harleycaster_lobby_audio.select()
        self._harleycaster_lobby_audio.stop_preview(220)
        self._harleycaster_competition_locked = self.active_player_count > 1
        self.state = AppState.HARLEYCASTER_GAME_LOADING

    def _abort_minigame(self):
        self._harleycaster_competition_locked = False
        self._disarm_minigame_heartbeat()
        self._harleycaster_lobby_audio.stop_preview(180)
        aborted = self.minigame
        self.minigame = None
        if aborted is not None:
            aborted.prepare_for_replay()
            if self._active_minigame_kind == "munchies_abduction":
                self._preloaded_minigame = aborted
            elif self._active_minigame_kind == "harleycaster_solo":
                self._preloaded_harleycaster = aborted
        self._active_minigame_kind = None
        self._minigame_session = None
        self._minigame_last_input_seq = None
        self._minigame_pending_done = None
        self._mock_munchies_challenge = False
        self.state = AppState.SCORE

    def _arm_minigame_heartbeat(self, session):
        if self.serial_reader is not None and hasattr(
                self.serial_reader, "start_minigame_heartbeat"):
            self.serial_reader.start_minigame_heartbeat(session)

    def _disarm_minigame_heartbeat(self):
        if self.serial_reader is not None and hasattr(
                self.serial_reader, "stop_minigame_heartbeat"):
            self.serial_reader.stop_minigame_heartbeat()

    def _service_minigame_protocol(self, now: float):
        session = self._minigame_session
        if (
            session is not None
            and self.state in (
                AppState.HARLEYCASTER_LOBBY,
                AppState.HARLEYCASTER_GAME_LOADING,
                AppState.PUFF_LOADING,
                AppState.MINIGAME,
            )
            and now >= self._minigame_next_heartbeat
        ):
            self._send_minigame_line(f"MG_ALIVE,{session}")
            self._minigame_next_heartbeat = now + self.MINIGAME_HEARTBEAT_SEC

        pending = self._minigame_pending_done
        if pending is None:
            return
        done_session, bonus, deadline, next_send = pending
        if now >= deadline:
            print(f"[munchies] firmware ACK timeout, session={done_session}")
            self._minigame_pending_done = None
        elif now >= next_send:
            self._send_minigame_line(f"MG_DONE,{done_session},{bonus}")
            self._minigame_pending_done = (
                done_session, bonus, deadline,
                now + self.MINIGAME_DONE_RETRY_SEC,
            )

    def _start_summary(self):
        self._summary_end_time = time.time() + self.SUMMARY_DURATION_SEC
        self.state = AppState.SUMMARY
        self._mark_sensor_log("SUMMARY")

    def _mark_sensor_log(self, event):
        mark = getattr(self.serial_reader, "mark_sensor_log", None)
        if mark is not None:
            mark(event)

    def _send_summary_done_to_firmware(self):
        """Release the next physical ball only after SCORE is on screen."""
        if self.serial_reader is None:
            return False
        command = (
            f"SUMMARY_DONE,{self._summary_session}"
            if self._summary_session is not None else "SUMMARY_DONE"
        )
        if hasattr(self.serial_reader, "send_line"):
            return self.serial_reader.send_line(command)
        if hasattr(self.serial_reader, "send_raw"):
            return self.serial_reader.send_raw(command + "\n")
        return False

    def _arm_summary_done_retry(self):
        now = time.monotonic()
        self._summary_done_pending = True
        self._summary_done_retry_until = now + self.SUMMARY_DONE_RETRY_WINDOW_SEC
        self._summary_done_next_send = now
        self._service_summary_protocol(now)

    def _service_summary_protocol(self, now: float):
        if not self._summary_done_pending:
            return
        if now >= self._summary_done_retry_until:
            self._summary_done_pending = False
            print("[summary] firmware ACK timeout; firmware fallback remains active")
            return
        if now >= self._summary_done_next_send:
            self._send_summary_done_to_firmware()
            self._summary_done_next_send = now + self.SUMMARY_DONE_RETRY_SEC

    def _resolve_after_summary(self):
        """A SUMMARY (es tobb-jatekos eseten a rautan kovetkezo
        FINAL_SCORES) vege utan donti el, hova lepjunk: CSAK AKKOR
        nezzuk a rekordot, ha ez egy GAMEOVER volt."""
        if (
            self._pending_highscore_check is not None
            and self.highscore_manager.is_highscore(self._pending_highscore_check)
        ):
            if self._is_coop_game():
                self.name_entry.reset(length=8, allow_space=True)
                self.name_entry_title = "TEAM NAME"
            else:
                self.name_entry.reset()
                self.name_entry_title = None
            self.state = AppState.NAME_ENTRY
            self._mark_sensor_log("NAME_ENTRY")
            # _pending_highscore_check-et NEM töröljük - kell még
            # a NAME_ENTRY végén a tényleges mentéshez.
        else:
            self._pending_highscore_check = None
            if self._pending_game_over:
                # Valodi jatekveg volt, csak nem lett rekord - nincs
                # NAME_ENTRY/HIGHSCORE kiterulo, vissza az attract-loopba
                # (Press Play-tol, nem a Logotol), nem a SCORE kepernyore.
                self._pending_game_over = False
                self._send_exit_to_firmware("Exit")  # rekord nelkuli valtozat
                self._enter_attract_loop(self.ATTRACT_INDEX_AFTER_GAMEOVER)
            else:
                # Ez csak egy NEXT (labdavaltas) volt, a jatek folytatodik
                self.state = AppState.SCORE
                # Elobb valtunk SCORE-ra, es csak utana oldjuk a firmware
                # golyokiadasi kapujat. Igy a fizikai loket es a kepvaltas
                # ugyanahhoz a GUI frame-hez kotodik, nem egy becsult delayhez.
                self._arm_summary_done_retry()

    def _enter_attract_loop(self, start_index=0):
        self._cancel_mayhem_presentation()
        self.mayhem_active = False
        self._mock_mode_audio.stop_selector()
        self._harleycaster_lobby_audio.stop_preview(180)
        self.highscore_manager = self.score_manager
        self.highscore_title = "HIGHSCORES"
        self.name_entry_title = None
        self._in_attract_loop = True
        self._attract_index = start_index
        self._goto_attract_step()

    def _advance_attract_loop(self):
        self._attract_index = (self._attract_index + 1) % len(self.ATTRACT_SEQUENCE)
        self._goto_attract_step()

    def _goto_attract_step(self):
        state, duration = self.ATTRACT_SEQUENCE[self._attract_index]
        if state == AppState.HIGHSCORE:
            if self._attract_index == self.PUFF_ATTRACT_INDEX:
                self.highscore_manager = self.puff_score_manager
                self.highscore_title = "PUFF 'N' RIFF HIGHSCORES"
            else:
                self.highscore_manager = self.score_manager
                self.highscore_title = "HIGHSCORES"
            self.highscore_new_index = None
        self.state = state
        self._attract_state_end_time = time.time() + duration

    def tick(self):
        protocol_now = time.monotonic()
        if self.state == AppState.SERVICE_MENU:
            self.service_menu.tick(protocol_now)
            if not self.service_menu.should_exit:
                self._service_resume_protocol(protocol_now)
        self._service_minigame_protocol(protocol_now)
        self._service_summary_protocol(protocol_now)
        self._service_gameover_exit_protocol(protocol_now)
        self._service_mayhem_protocol(protocol_now)

        if self.state == AppState.HARLEYCASTER_LOBBY:
            self._harleycaster_lobby_audio.update()

        if (
            self._mock_mode_start_pending
            and self.state == AppState.PLAYER_SELECT
            and protocol_now - self.mode_confirm_started_at
                >= self.MODE_CONFIRM_DURATION_SEC
        ):
            mode_id = self.mode_confirm_mode
            player_count = self.active_player_count
            self.handle_event(GameEvent("GAME_START", (mode_id, player_count)))
            if mode_id == GAME_ARCADE and self.running_arcade_game == ARCADE_MUNCHIES:
                # PC-s mockban nincs firmware, amely MG_START-ot kuldene,
                # ezert ugyanazt a challenge lifecycle-t helyben inditjuk.
                self.players = {1: 0, 2: 0, 3: 0, 4: 0}
                self.current_player = 1
                self.munchies_challenge_active = True
                self.munchies_challenge_phase = "RUNNING"
                self._mock_munchies_challenge = True
                self.handle_event(GameEvent("MUNCHIES_START"))
            elif mode_id == GAME_ARCADE and self.running_arcade_game == ARCADE_PUFF_N_RIFF:
                self.players = {1: 0, 2: 0, 3: 0, 4: 0}
                self.current_player = 1
                self._mock_munchies_challenge = True
                self.handle_event(GameEvent("GUITAR_SOLO_START"))

        if self.state == AppState.PUFF_LOADING and self._puff_loading_presented:
            loading_elapsed = time.monotonic() - self._puff_loading_started_at
            if (loading_elapsed >= self.PUFF_LOADING_TITLE_SEC
                    and not self.puff_intro_sound_busy()):
                self._open_harleycaster_lobby()

        if (
            self.state == AppState.HARLEYCASTER_GAME_LOADING
            and self._puff_loading_presented
        ):
            if not self._puff_loading_attempted:
                self._puff_loading_attempted = True
                try:
                    selected_chart = self.harleycaster_selected_chart
                    preloaded_chart = getattr(
                        self._preloaded_harleycaster, "chart_path", selected_chart
                    )
                    chart_changed = (
                        self._preloaded_harleycaster is not None
                        and selected_chart is not None
                        and preloaded_chart is not None
                        and str(preloaded_chart) != str(selected_chart)
                    )
                    if self._preloaded_harleycaster is None or chart_changed:
                        self._preloaded_harleycaster = HarleycasterSoloGame(
                            chart_path=selected_chart,
                            difficulty=self.harleycaster_lobby_difficulty,
                        )
                    else:
                        self._preloaded_harleycaster.set_difficulty(
                            self.harleycaster_lobby_difficulty
                        )
                except HarleycasterAssetError as exc:
                    print(f"[harleycaster] nem indithato: {exc}")
                    self.party_message = "HARLEYCASTER ASSET ERROR"
                    self.party_message_until = time.time() + 4.0
                    self._preloaded_harleycaster = None
                    if self._minigame_session is not None:
                        self._send_minigame_line(f"MG_BUSY,{self._minigame_session}")
                    self._abort_minigame()
                    return

            if self._preloaded_harleycaster is not None:
                self.minigame = self._preloaded_harleycaster
                self._preloaded_harleycaster = None
                if hasattr(self.minigame, "set_challenge_player"):
                    self.minigame.set_challenge_player(
                        self.current_player
                        if self.active_player_count > 1 else None
                    )
                self.minigame.activate()
                self._active_minigame_kind = "harleycaster_solo"
                self._minigame_last_input_seq = None
                self._minigame_pending_done = None
                self._minigame_last_tick = time.monotonic()
                self.state = AppState.MINIGAME
                if self._minigame_session is not None:
                    self._send_minigame_line(f"MG_READY,{self._minigame_session}")
                    self._service_minigame_protocol(time.monotonic())

        if self.state == AppState.MINIGAME and self.minigame is not None:
            now = time.monotonic()  # loading may have blocked since protocol_now
            self.minigame.update(now - self._minigame_last_tick)
            self._minigame_last_tick = now
            if self.minigame.finished:
                puff = self._active_minigame_kind == "harleycaster_solo"
                result = self.minigame.result_dict()
                self.last_minigame_result = result
                if puff:
                    self.harleycaster_player_results[self.current_player] = dict(result)
                bonus = result["total_bonus"]
                self.players[self.current_player] += bonus
                if self._minigame_session is not None:
                    session = self._minigame_session
                    deadline = now + self.MINIGAME_DONE_RETRY_WINDOW_SEC
                    self._minigame_pending_done = (session, bonus, deadline, now)
                    # Az elso DONE ne varjon a kovetkezo GUI frame-ig.
                    self._service_minigame_protocol(now)
                elif (not puff and not self._mock_munchies_challenge
                      and self.serial_reader is not None
                      and hasattr(self.serial_reader, "send_raw")):
                    # Regi, session nelkuli firmware kompatibilitasa.
                    self.serial_reader.send_raw(f"MunchiesBonus,{bonus}")
                completed_game = self.minigame
                self.minigame = None
                self._disarm_minigame_heartbeat()
                # Reuse decoded sprites, portraits, fonts, UI and all voice/SFX
                # samples. Re-arming only creates a fresh lightweight road
                # streamer, so later VUK entries remain just as immediate.
                completed_game.prepare_for_replay()
                if puff:
                    self._preloaded_harleycaster = completed_game
                else:
                    self._preloaded_minigame = completed_game
                self._active_minigame_kind = None
                self._minigame_session = None
                self._minigame_last_input_seq = None
                if self._mock_munchies_challenge:
                    if self.current_player < self.active_player_count:
                        self.current_player += 1
                        self.munchies_challenge_phase = "RUNNING"
                        self.state = AppState.SCORE
                        self.handle_event(GameEvent(
                            "GUITAR_SOLO_START" if puff else "MUNCHIES_START"
                        ))
                    else:
                        winner = max(
                            range(1, self.active_player_count + 1),
                            key=lambda p: self.players.get(p, 0),
                        )
                        self._mock_munchies_challenge = False
                        self.handle_event(GameEvent("MUNCHIES_FINISH", (winner,)))
                else:
                    self.state = AppState.SCORE
            return

        if self.state == AppState.PNG_VIDEO and self.png_video_player is not None:
            self.png_video_player.update()
            if self.png_video_player.finished:
                if self._mayhem_pending is not None and self._mayhem_pending[1] == "INTRO":
                    self._complete_mayhem_presentation()
                    return
                if self._ufo_wheel_pending is not None:
                    session, result, phase = self._ufo_wheel_pending
                    if phase == "wheel" and result in ("EXTRABALL", "HURRYUP"):
                        result_trigger = f"UfoWheelResult_{result}"
                        result_video = resolve_serial_video_name(
                            result_trigger,
                            self.png_video_player.clip_names,
                        )
                        if (
                            result_video is not None
                            and self.png_video_player.start(result_video)
                        ):
                            # A firmware mar az eredmenyvideo alatt adhassa a
                            # jutalmat es dobhassa ki a golyot. A result klip
                            # vege ezert mar nem kuld masodik DONE-t.
                            self._ufo_wheel_pending = None
                            self._ufo_wheel_last_completed = session
                            self._send_ufo_wheel_done(session)
                            return
                        print(
                            f"[ufo-wheel] eredmenyvideo hianyzik/hibas: "
                            f"{result_trigger}; session={session}"
                        )
                    self._ufo_wheel_pending = None
                    self._ufo_wheel_last_completed = session
                    self._send_ufo_wheel_done(session)
                self.state = AppState.SCORE
            return

        # Attract-loop lepteto: barmelyik loop-kepernyon (LOGO, PRESS_START,
        # SPECIAL_THANKS, HIGHSCORE, BEAT_SCORE) ez donti el, mikor kell
        # tovabblepni a kovetkezo elemre - MEGELOZI az egyes allapotok sajat
        # (nem-loop) tick-logikajat, hogy a ket eset (attract HIGHSCORE vs.
        # jatek utani HIGHSCORE) ne zavarja egymast.
        if self._in_attract_loop and self.state in (
            AppState.LOGO, AppState.PRESS_START, AppState.SPECIAL_THANKS,
            AppState.HIGHSCORE, AppState.BEAT_SCORE,
        ):
            if time.time() >= self._attract_state_end_time:
                self._advance_attract_loop()
            return

        if self.state == AppState.SUMMARY:
            if time.time() >= self._summary_end_time:
                if (
                    self._pending_game_over
                    and self.final_player_count > 1
                    and not self._is_coop_game()
                ):
                    # Tobb jatekos jatszott, es ez valodi jatekveg volt -
                    # eloszor mindenki vegso allasat mutatjuk (FINAL_SCORES),
                    # csak utana jon a hiscore-check.
                    self._final_scores_end_time = time.time() + self.FINAL_SCORES_DURATION_SEC
                    self.state = AppState.FINAL_SCORES
                else:
                    self._resolve_after_summary()

        elif self.state == AppState.FINAL_SCORES:
            if time.time() >= self._final_scores_end_time:
                self._resolve_after_summary()

        elif self.state == AppState.NAME_ENTRY:
            if self.name_entry.done:
                if self.name_entry.skipped:
                    self.highscore_new_index = None
                    self._pending_highscore_check = None
                    self._pending_game_over = False
                    self._send_exit_to_firmware("Exit")
                    self._enter_attract_loop(self.ATTRACT_INDEX_AFTER_GAMEOVER)
                    return
                # Existing equal scores sort ahead of the newly appended one.
                new_index = sum(
                    entry["score"] >= self._pending_highscore_check
                    for entry in self.highscore_manager.scores
                )
                self.highscore_new_index = new_index if new_index < 10 else None
                self.highscore_manager.add_score(
                    self.name_entry.get_name(), self._pending_highscore_check
                )
                self._pending_highscore_check = None
                self._highscore_end_time = time.time() + 5.0
                self.state = AppState.HIGHSCORE
                self._mark_sensor_log("HIGHSCORE")

        elif self.state == AppState.HIGHSCORE:
            if time.time() >= self._highscore_end_time:
                # Jatek utani hiscore-megjelenites vege - vissza az
                # attract-loopba (Press Play-tol, nem Logotol, nem SCORE-ba),
                # amig ujra Start nem jon.
                self._pending_game_over = False
                self._send_exit_to_firmware("Exit1")  # volt rekord -> hangos valtozat
                self._enter_attract_loop(self.ATTRACT_INDEX_AFTER_GAMEOVER)

        elif self.state == AppState.SERVICE_MENU:
            if self.service_menu.should_exit:
                # A szerviz menubol mindig az attract-loopba terunk vissza
                # (nem a SCORE kepernyore) - real pinball gepeken is igy
                # mukodik a szerviz menu utan.
                self._service_resume_next_send = None
                self._send_service_exit_to_firmware()
                self._enter_attract_loop()

    def consume_transition(self):
        if self.state != self._previous_state:
            transition = (self._previous_state, self.state)
            self._previous_state = self.state
            return transition
        return None

    def mark_puff_loading_presented(self):
        """Arm lazy loading only after the story image reached the display."""
        if (
            self.state not in (
                AppState.PUFF_LOADING,
                AppState.HARLEYCASTER_GAME_LOADING,
            )
            or self._puff_loading_presented
        ):
            return
        self._puff_loading_presented = True
        self._puff_loading_started_at = time.monotonic()

    def puff_loading_elapsed(self):
        if not self._puff_loading_presented:
            return 0.0
        return max(0.0, time.monotonic() - self._puff_loading_started_at)
