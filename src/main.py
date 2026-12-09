"""Cheech & Chong Pinball - Raspberry Pi GUI/video vezerlo.

A teljes szoftver belepesi pontja: osszekoti a soros olvasot,
az allapotgepet, a PNG-sequence motort es a pontszam-GUI-t egyetlen
futo event loopba.

FEJLESZTOI MOD: a billentyuzet a MockInputController-en keresztul
ugyanolyan GameEvent-eket general, mint amiket a Teensy kuldene
soros porton - igy a teljes GUI/allapotgep lanc tesztelheto valodi
hardver nelkul. A Teensy csatlakoztatasa utan ez a kod valtozas
nelkul tovabb mukodik, a billentyuzet es a soros port egyszerre
"elhet" egymas mellett.
"""

import os
import signal
import subprocess
import time
import sys
import pygame

from serial_reader import SerialReader
from state_machine import StateMachine, AppState
from png_video_player import PngSequencePlayer
from score_gui import ScoreGUI
from mock_input import MockInputController
from protocol import GameEvent
from service_menu import ServiceMenuController
from raspi_config import run_raspi_config
from pi_shutdown import request_shutdown


# --- Konfiguracio ---
SERIAL_PORT = "/dev/ttyACM0"   # ellenorizd a Pi-n: `ls /dev/ttyACM*` vagy `/dev/ttyUSB*`
SERIAL_BAUDRATE = 115200
TARGET_FPS = 30                # 30 FPS bovven eleg egy pontszam-GUI-hoz

# PC-s mock hangelozetes. A Raspberry Pi-n/eles gepen maradjon False, mert
# ott ugyanezeket a hangokat az Arduino WAV Trigger jatsza le.
ENABLE_MOCK_MODE_AUDIO = sys.platform == "win32"
MOCK_MODE_AUDIO_DIR = r"F:\Projects\cheech and chong\sound\OrigySD 2026"

FIRMWARE_UPDATE_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "firmware_update.py")

# A kulon repoban elo CnC Light Editor (fenyeffekt szerkeszto). A GUI venv
# pygame-ce-jevel fut, a csomagot a PYTHONPATH=<repo>/src teszi elerhetove,
# igy nem kell kulon telepiteni. A ~ a szolgaltatas HOME-jara oldodik fel.
LIGHT_EDITOR_DIR = os.path.expanduser("~/CnC-Light-Editor")
LIGHT_EDITOR_SCRIPT = os.path.join(LIGHT_EDITOR_DIR, "main.py")
GUITAR_CHART_EDITOR_SCRIPT = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "guitar_chart_editor.py"
)


def run_firmware_update(gui, serial_reader, target="all"):
    """A szerviz menu 'Firmware update' pontja hivja: elengedi a DRM
    kijelzot es a soros portot, majd MEGVARJA a kulon firmware_update.py
    programot (sajat pygame ablak, git pull + arduino-cli compile/upload),
    utana ujra magahoz veszi mindkettot es folytatja a GUI-t onnan, ahol
    abbahagyta."""
    print("[main] firmware update inditasa...")
    kod = None
    gui.release_display()
    if target != "uno":
        serial_reader.stop(preserve_sensor_log=True)
    try:
        kod = subprocess.run([sys.executable, FIRMWARE_UPDATE_SCRIPT,
                              "--target", target]).returncode
    finally:
        if target != "uno":
            serial_reader.start()
        gui.acquire_display()
        # A kulon program futasa alatt beerkezett leutesek a sorban maradnak.
        # Kiuritjuk oket: kulonben a flash alatt lenyomott Enter itt, a menuben
        # jon be ujra, es azonnal ujabb flasht indit. (2026-12-04)
        pygame.event.clear()
    print(f"[main] firmware update vege ({kod}), GUI folytatva.")
    return kod


def run_light_editor(gui, serial_reader):
    """A szerviz menu 'Light editor' pontja hivja: ugyanaz a minta, mint a
    firmware update-nel - elengedi a DRM kijelzot es a soros portot, majd
    MEGVARJA a kulon CnC Light Editor pygame-appot (sajat ablak), utana
    ujra magahoz veszi mindkettot es folytatja a GUI-t.

    A szerkesztot a GUI venv Python-javal es pygame-ce-jevel inditjuk; a
    csomagot a PYTHONPATH=<repo>/src teszi importalhatova (nincs kulon
    telepites). A cwd a repo gyokere, mert az app oda ment/onnan olvas
    (projects/, exports/)."""
    if not os.path.isfile(LIGHT_EDITOR_SCRIPT):
        print(f"[main] Light editor nem talalhato: {LIGHT_EDITOR_SCRIPT}")
        return
    print("[main] light editor inditasa...")
    gui.release_display()
    serial_reader.stop(preserve_sensor_log=True)
    try:
        env = dict(os.environ)
        src_dir = os.path.join(LIGHT_EDITOR_DIR, "src")
        env["PYTHONPATH"] = src_dir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        # --fullscreen: a szerkeszto sajat Pi-fullscreen utja (KMSDRM), hogy
        # atvegye a kijelzot ugyanugy, mint a GUI. A felbontas a
        # CNC_LIGHT_EDITOR_RESOLUTION kornyezeti valtozoval hangolhato.
        subprocess.run(
            [sys.executable, LIGHT_EDITOR_SCRIPT, "--fullscreen"],
            cwd=LIGHT_EDITOR_DIR, env=env,
        )
    finally:
        serial_reader.start()
        gui.acquire_display()
        # Lasd run_firmware_update: a kozben beerkezett leutesek nem kellenek.
        pygame.event.clear()
    print("[main] light editor vege, GUI folytatva.")


def run_guitar_chart_editor(gui, serial_reader):
    """Kulon folyamatban futtatja a gitar-chart szerkesztot."""
    if not os.path.isfile(GUITAR_CHART_EDITOR_SCRIPT):
        print(f"[main] Guitar chart editor nem talalhato: {GUITAR_CHART_EDITOR_SCRIPT}")
        return
    print("[main] guitar chart editor inditasa...")
    command = [sys.executable, GUITAR_CHART_EDITOR_SCRIPT]
    if getattr(gui, "_video_driver", "") == "kmsdrm":
        command.append("--fullscreen")
    gui.release_display()
    serial_reader.stop(preserve_sensor_log=True)
    try:
        subprocess.run(
            command,
            cwd=os.path.dirname(os.path.dirname(GUITAR_CHART_EDITOR_SCRIPT)),
        )
    finally:
        serial_reader.start()
        gui.acquire_display()
        # Lasd run_firmware_update: a kozben beerkezett leutesek nem kellenek.
        pygame.event.clear()
    print("[main] guitar chart editor vege, GUI folytatva.")


def main():
    print("[main] inditas...")

    serial_reader = SerialReader(SERIAL_PORT, SERIAL_BAUDRATE)
    serial_reader.start()

    state = StateMachine(
        serial_reader,
        mock_mode_audio_enabled=ENABLE_MOCK_MODE_AUDIO,
        mock_mode_audio_dir=MOCK_MODE_AUDIO_DIR,
    )

    gui = ScoreGUI()
    gui.acquire_display()   # induláskor is a GUI kapja a kijelzőt (attract-loop, nem VIDEO)
    state.puff_intro_sound_busy = gui.puff_loading_title_sound_busy
    state.service_menu.particle_settings = gui.particle_settings  # particle_editor kepernyohoz

    # The caches must be built synchronously because Pi pygame Surface
    # creation is not thread-safe. Keep the player informed with a tiny real
    # progress screen instead of leaving a frozen logo or a black display.
    def show_loading(progress, status):
        gui.render_loading(progress, status)
        gui.flip_display()

    show_loading(.04, "STARTING GUI")

    # Aktiv Pygame display utan hozhato letre: a motor az elso frame-eket
    # rogton a kijelzo formatumara konvertalja az azonnali triggerhez.
    show_loading(.08, "VIDEO CACHE")
    png_video = PngSequencePlayer()
    state.png_video_player = png_video
    show_loading(.23, "MINIGAME")

    # Reserve ~88 MiB for the complete dormant minigame.  All sprite scales,
    # UI, portraits and voice/SFX samples are ready before the first VUK,
    # making the trigger itself effectively instantaneous.
    state.preload_minigame(
        lambda progress, status: show_loading(
            .23 + progress * .74, status
        )
    )
    show_loading(1.0, "READY")

    mock_input = MockInputController()

    clock_interval = 1.0 / TARGET_FPS
    running = True
    exit_code = 0
    restart_requested = False

    def system_stop(_signum, _frame):
        nonlocal running
        # SDL kmsdrm SIGTERM-bol QUIT-ot csinalna, amit a videok miatt
        # szandekosan ignoraltunk. systemd stop/poweroff viszont valodi stop.
        running = False

    signal.signal(signal.SIGTERM, system_stop)

    try:
        while running:
            loop_start = time.time()

            # 1. Soros parancsok feldolgozasa (nem blokkol, queue-bol olvas)
            for event in serial_reader.poll_events():
                state.handle_event(event)

            # 2. Video-vege detektalas
            state.tick()

            # 3. Pygame esemenyek
            pygame_events = gui.poll_pygame_events()

            # Billentyu-esemenyek a teljes naploba. Itt gyujtjuk be, MIELOTT
            # az allapotgep szetosztana oket: lejjebb mar agankent mashova
            # kerulnek (szerviz menu, minijatek, mock input), es konnyen
            # kimaradna valamelyik ag. Naplozas nelkul a ciklus ki sem indul.
            session_log = getattr(serial_reader, "session_logger", None)
            wifi_menu = (state.state == AppState.SERVICE_MENU
                         and state.service_menu.screen.startswith("wifi"))
            if session_log is not None and not wifi_menu:
                for pg_event in pygame_events:
                    if pg_event.type in (pygame.KEYDOWN, pygame.KEYUP):
                        try:
                            key_name = pygame.key.name(pg_event.key)
                        except Exception:
                            key_name = str(getattr(pg_event, "key", "?"))
                        session_log.log_key(key_name,
                                            pg_event.type == pygame.KEYDOWN)

            if (gui.has_quit_event(pygame_events)
                    or gui.has_quit_key_event(pygame_events)):
                running = False
                continue

            if state.state == AppState.SERVICE_MENU:
                # Amig a titkos szerviz menu aktiv, a nyers billentyu-eventek
                # KOZVETLENUL a menuhoz mennek, NEM a mock_input GameEvent-
                # forditasan keresztul - igy szabadon lehet gepelni
                # (neveket beirni, stb.) anelkul, hogy a W/R/B/P/stb.
                # tesztgombok veletlenul jatek-akciokat valtananak ki.
                state.service_menu.handle_pygame_events(pygame_events)
            elif state.state == AppState.PUFF_LOADING:
                # A tortenetkep alatt mar ne lehessen ujabb jatek-/menu-
                # esemenyt beadni; az Alt+Q kilepes viszont megmarad.
                if gui.has_quit_key_event(pygame_events):
                    running = False
            elif state.state == AppState.MINIGAME:
                # A minijatek nyomva-tartott iranyitast hasznal, ezert a
                # KEYDOWN es KEYUP esemenyeket is nyersen kapja meg.
                for pg_event in pygame_events:
                    state.minigame.handle_event(pg_event)
                if gui.has_quit_key_event(pygame_events):
                    running = False
            else:
                if gui.has_quit_key_event(pygame_events):
                    running = False
                # Globalis F-gombok (F1..F12): VAK hasznalatra - barmely
                # nyugalmi allapotbol egyetlen gombnyomassal megnyitjak a
                # szerviz menut ES vegrehajtjak a menupontot (pl. F7 =
                # frissitesi almenu, monitor nelkul, powerbankrol a pinceben).
                fkey = ServiceMenuController.fkey_in_events(pygame_events)
                if fkey is not None:
                    state.handle_event(GameEvent("LOCAL_SERVICE_MENU_ENTER", ()))
                    if state.state == AppState.SERVICE_MENU:
                        state.service_menu.handle_fkey(fkey)
                else:
                    mock_input.set_game_mode(
                        state.selected_game_mode
                        if state.state == AppState.PLAYER_SELECT
                        else state.running_game_mode
                    )
                    mock_input.set_arcade_menu_active(
                        state.state == AppState.PLAYER_SELECT
                        and state.arcade_menu_active
                    )
                    for mock_event in mock_input.poll_events(pygame_events):
                        state.handle_event(mock_event)

            if state.state == AppState.SERVICE_MENU and state.service_menu.arduino_reconnect_pending:
                state.service_menu.arduino_reconnect_pending = False
                serial_reader.reconnect()
                state.resume_cabinet_service()

            if state.state == AppState.SERVICE_MENU and state.service_menu.should_launch_firmware_update:
                state.service_menu.should_launch_firmware_update = False
                target = state.service_menu.firmware_target
                state.service_menu.report_firmware_update(
                    run_firmware_update(gui, serial_reader, target)
                )
                if target != "uno":
                    state.resume_cabinet_service()
                continue  # ez a korulfordulas mar ne probaljon SERVICE_MENU-t rajzolni

            if state.state == AppState.SERVICE_MENU and state.service_menu.should_launch_light_editor:
                state.service_menu.should_launch_light_editor = False
                run_light_editor(gui, serial_reader)
                continue  # ez a korulfordulas mar ne probaljon SERVICE_MENU-t rajzolni

            if (state.state == AppState.SERVICE_MENU
                    and state.service_menu.should_launch_guitar_chart_editor):
                state.service_menu.should_launch_guitar_chart_editor = False
                run_guitar_chart_editor(gui, serial_reader)
                continue

            if (state.state == AppState.SERVICE_MENU
                    and state.service_menu.should_launch_raspi_config):
                state.service_menu.should_launch_raspi_config = False
                # A soros kapcsolat nyitva marad: ne reseteljuk az Arduinot.
                run_raspi_config(gui, state.service_menu)
                continue

            if state.state == AppState.SERVICE_MENU:
                if state.service_menu.should_shutdown:
                    state.service_menu.should_shutdown = False
                    if request_shutdown(state.service_menu):
                        running = False
                        continue
                if state.service_menu.should_restart_gui:
                    restart_requested = True
                    running = False
                    continue

            # 4. Allapotvaltas kezelese
            transition = state.consume_transition()
            if transition:
                old_state, new_state = transition
                print(f"[main] allapotvaltas: {old_state.name} -> {new_state.name}")

                video_states = (AppState.PNG_VIDEO,)
                if new_state == AppState.PUFF_LOADING:
                    # A loading kep elso frame-jet nem takarhatja el a regi
                    # player-select snapshot. Kulonben a szinkron assetload
                    # alatt fizikailag meg a regi kep marad a kijelzon.
                    gui.cancel_fade_transition()
                    gui.play_puff_loading_title_sound()
                elif old_state not in video_states and new_state not in video_states:
                    # Pillanatkepet keszitunk az elozo allapot utolso
                    # kirajzolt kepebol, hogy a kovetkezo par frame-ben
                    # elhalvanyodjon az uj allapot tartalma fole (lasd
                    # draw_fade_overlay lejjebb). PNG_VIDEO-ba/-bol nem
                    # csinalunk fade-et, hogy az elso frame azonnal latszodjon.
                    gui.start_fade_transition()
                else:
                    # A videonak mar az elso trigger-frame-ben latszania kell;
                    # egy korabbi GUI-fade se maradjon rajta.
                    gui.cancel_fade_transition()

                if old_state == AppState.PNG_VIDEO and new_state != AppState.PNG_VIDEO:
                    png_video.stop()

                if new_state == AppState.SUMMARY:
                    gui.summary_anim_start = None
               #     gui.release_display()
               #     gui.acquire_display()

                elif new_state == AppState.SPECIAL_THANKS:
                    gui.thx_scroll_start = None
                    gui._thx_text_cache = None  # a nevlista a szerviz menuben valtozhatott

                elif new_state == AppState.FINAL_SCORES:
                    gui.final_scores_start = None

                elif new_state == AppState.LOGO:
                    gui.logo_anim_start = None

                elif new_state == AppState.BEAT_SCORE:
                    gui.beat_score_start = None

            # 5. Rajzolas, ha SCORE allapotban vagyunk
            if state.state == AppState.SCORE:
                gui.render(state)
                if state.mayhem_active:
                    gui.render_mayhem_overlay(state)
            elif state.state == AppState.PLAYER_SELECT:
                gui.render_player_select(state)
            elif state.state == AppState.SUMMARY:
                gui.render_summary(state.summary_data)
            elif state.state == AppState.FINAL_SCORES:
                gui.render_final_scores(
                    state.final_scores, state.final_player_count,
                    state.final_scores_title,
                    harleycaster=state.highscore_manager is state.puff_score_manager,
                    harleycaster_state=state,
                )
            elif state.state == AppState.LOGO:
                gui.render_logo()
            elif state.state == AppState.BEAT_SCORE:
                gui.render_beat_score(state.score_manager.scores)
            elif state.state == AppState.HIGHSCORE:
                gui.render_highscore(
                    state.highscore_manager.scores, state.highscore_title,
                    harleycaster=state.highscore_manager is state.puff_score_manager,
                    new_record_index=state.highscore_new_index,
                )
            elif state.state == AppState.NAME_ENTRY:
                gui.render_name_entry(
                    state.name_entry,
                    state.pending_highscore_player,
                    state.name_entry_title,
                    harleycaster=state.highscore_manager is state.puff_score_manager,
                )
            elif state.state == AppState.PRESS_START:
                gui.render_press_start()
            elif state.state == AppState.SPECIAL_THANKS:
                gui.render_special_thanks(state.thanks_manager.names)
            elif state.state == AppState.SERVICE_MENU:
                gui.render_service_menu(state.service_menu)
            elif state.state == AppState.HARLEYCASTER_LOBBY:
                gui.render_harleycaster_lobby(state)
            elif state.state == AppState.HARLEYCASTER_GAME_LOADING:
                gui.render_harleycaster_lobby(state, loading=True)
            elif state.state == AppState.PUFF_LOADING:
                gui.render_puff_loading(state)
            elif state.state == AppState.MINIGAME and state.minigame is not None:
                state.minigame.draw(gui.screen)
            elif state.state == AppState.PNG_VIDEO:
                png_video.draw(gui.screen)
                if state.mayhem_active:
                    gui.render_mayhem_overlay(state)

            # 5b. Folyamatban levo crossfade rarajzolasa, ha van (no-op, ha nincs)
            gui.draw_fade_overlay()

            # A latched sensor fault must remain visible even over a Tilt
            # loop/video that cannot end while the firmware refuses drain.
            if getattr(state, "trough_safety_fault", None) is not None:
                gui.render_trough_safety_fault(state)

            # 5c. Kozponti, EGYETLEN flip/frame (a render_* fuggvenyek mar nem flip-elnek)
            gui.flip_display()
            if state.state in (
                AppState.PUFF_LOADING,
                AppState.HARLEYCASTER_GAME_LOADING,
            ):
                # Csak a tenyleges display-flip utan engedjuk elindulni a
                # szinkron Harleycaster assetbetoltest. Igy a fizikai kijelzon
                # mar a tortenetkep marad kint a teljes varakozas alatt.
                state.mark_puff_loading_presented()

            # 6. Frame-utemezes tartasa (ne porgessuk feleslegesen a CPU-t)
            elapsed = time.time() - loop_start
            sleep_time = clock_interval - elapsed
            if sleep_time > 0:
                time.sleep(sleep_time)

    except KeyboardInterrupt:
        print("[main] Ctrl+C, leallas...")

    except Exception:
        # FONTOS: a finally-beli sys.exit elnyelne a kivetelt, es a
        # naploba SEMMI nem kerulne - a GUI "hangtalanul" halt meg igy
        # (ezt vadasztuk orakig a bench-en). Itt kiirjuk, mielott kilepunk.
        import traceback
        print("[main] VARATLAN HIBA - a GUI osszeomlott:")
        traceback.print_exc()
        exit_code = 1  # nem-nulla -> a systemd (Restart=on-failure) ujrainditja!

    finally:
        print("[main] takaritas...")
        serial_reader.stop()
        png_video.close()
        gui.release_display()
        if restart_requested and exit_code == 0:
            # Sikeres frissites utan ugyanebben a systemd processben uj GUI.
            os.execv(sys.executable, [sys.executable, os.path.abspath(__file__)])
        sys.exit(exit_code)


if __name__ == "__main__":
    main()
