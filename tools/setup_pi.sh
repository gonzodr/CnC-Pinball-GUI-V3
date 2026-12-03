#!/bin/sh
# Cabinet-telepito egy friss Raspberry Pi-re.
#
# A README 2. fejezete ugyanezt irja le kezzel. Ez a szkript azert kesz, mert
# negy ponton friss gepen el lehet hasalni, es mindegyik csendben teszi:
#
#   1. A deploy-fajlok NEGY helyen tartalmaznak fix felhasznalonevet: a ket
#      systemd unit ES mindket .sudoers fajl. A sudoers-eket konnyu kihagyni,
#      es akkor a szervizmenu raspi-config/shutdown pontja jelszot ker, amit a
#      kabinetben nincs mivel beirni. Itt mind a negy az eppen futo
#      felhasznalora irodik at.
#   2. Az arduino-cli telepitoje a BINDIR-t NEM hozza letre, csak hibat dob.
#   3. A repo .git-je tobb GB (ujrarenderelt asset-blobok), ezert a klon legyen
#      sekely (--depth 1): a gui_update.py git pull --ff-only-ja ezzel is megy.
#   4. 32 bites ARM-on kellettek a smoothscale/blur keruloutak; aarch64-en a
#      score_gui.py magatol visszakapcsolja oket, nincs vele dolgod.
#
# A videoklipek NEM resze ennek: azok a repon kivul, a
# ~/CnC-Pinball-Video-Assets alatt elnek (lasd video_asset_paths.py), es vagy
# a tools/update_video_assets.py hozza le oket, vagy a fejlesztogeprol kell
# atmasolni.
#
# Hasznalat:  sh tools/setup_pi.sh [base|services|toolchain|verify|all]
# Alapertelmezes: all. Minden lepes idempotens, ujrafuttathato.

set -e

REPO=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
CNC_USER=$(id -un)
STEP=${1:-all}

say() { printf "\n=== %s ===\n" "$1"; }

step_base() {
  say "Alapcsomagok"
  # Az mpv mar NEM kell: a videot a png_video_player jatssza le, az mpv csak
  # kommentekben el. Az fbi a boot-splash-hez, a git a repokhoz.
  sudo apt-get update -qq
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3-pip python3-venv git fbi curl

  say "Csoportjogok (DRM/KMS iras + soros port)"
  sudo usermod -aG video,render,dialout "$CNC_USER"
  echo "csoportok: $(groups "$CNC_USER")"
  echo "FIGYELEM: ha most kerult be valamelyik csoport, kell egy ki/bejelentkezes vagy reboot."

  say "venv + fuggosegek"
  [ -d "$REPO/venv" ] || python3 -m venv "$REPO/venv"
  "$REPO/venv/bin/pip" install --quiet --upgrade pip
  "$REPO/venv/bin/pip" install --quiet -r "$REPO/requirements.txt"
  "$REPO/venv/bin/python3" -c "import pygame, serial, platform; print('pygame-ce', pygame.version.ver, '| pyserial', serial.__version__, '| arch', platform.machine())"
}

step_services() {
  say "systemd unitok + sudoers helperek ($CNC_USER)"
  # A repoban levo fajlok egy korabbi felhasznalo nevere szolnak. Barmi is az,
  # a User= sorbol olvassuk ki, igy a szkript akkor is mukodik, ha a repo
  # kesobb mas nevet tartalmaz.
  OLD=$(sed -n "s/^User=//p" "$REPO/cnc-pinball.service" | head -1)
  if [ -z "$OLD" ]; then
    echo "HIBA: nincs User= sor a cnc-pinball.service-ben"
    exit 1
  fi
  echo "csere: $OLD -> $CNC_USER"

  TMP=$(mktemp -d)
  trap "rm -rf $TMP" EXIT

  for f in cnc-pinball.service splashscreen.service; do
    sed "s#$OLD#$CNC_USER#g" "$REPO/$f" > "$TMP/$f"
    if grep -q "$OLD" "$TMP/$f"; then
      echo "HIBA: maradt $OLD a $f-ben"
      exit 1
    fi
  done
  grep -E "^(User|Group|WorkingDirectory|ExecStart)=" "$TMP/cnc-pinball.service"
  sudo cp "$TMP/cnc-pinball.service" "$TMP/splashscreen.service" /etc/systemd/system/

  say "boot-splash kep"
  cp "$REPO/src/assets/bootimage.png" "$HOME/bootimage.png"

  # A helperek root tulajdonu, argumentum nelkul futtathato inditok. Csak
  # ezeket engedi jelszo nelkul a sudoers, nem altalanos sudo-jogot adunk.
  for helper in cnc-raspi-config cnc-pinball-shutdown cnc-wifi; do
    say "$helper"
    case "$helper" in
      cnc-raspi-config)     dropin=cnc-pinball-raspi-config ;;
      cnc-pinball-shutdown) dropin=cnc-pinball-shutdown ;;
      cnc-wifi)             dropin=cnc-pinball-wifi ;;
    esac
    sudo install -o root -g root -m 0755 "$REPO/tools/$helper" "/usr/local/sbin/$helper"
    sed "s#$OLD#$CNC_USER#g" "$REPO/tools/$helper.sudoers" > "$TMP/$helper.sudoers"
    # A visudo -c KOTELEZO: egy hibas sudoers fajl kizarhat a sudo-bol.
    sudo visudo -cf "$TMP/$helper.sudoers"
    sudo install -o root -g root -m 0440 "$TMP/$helper.sudoers" "/etc/sudoers.d/$dropin"
  done
  echo "jelszo nelkuli bejegyzesek:"
  sudo -ln | grep "cnc-" || echo "  (egy sincs - ez baj)"

  say "unitok engedelyezese"
  sudo systemctl daemon-reload
  sudo systemctl enable splashscreen.service cnc-pinball.service
  echo "splashscreen: $(systemctl is-enabled splashscreen.service)"
  echo "cnc-pinball : $(systemctl is-enabled cnc-pinball.service)"
  echo ""
  echo "A GUI-t NEM inditjuk el: a KMSDRM-hez csatlakoztatott kijelzo kell."
  echo "Kijelzovel:  cat /sys/class/drm/*/status"
  echo "             sudo systemctl start cnc-pinball.service"
}

step_toolchain() {
  say "arduino-cli"
  # A telepito a BINDIR-t NEM hozza letre, csak hibat dob, ha nincs meg.
  mkdir -p "$HOME/bin"
  if [ ! -x "$HOME/bin/arduino-cli" ]; then
    # A dokumentalt BINDIR env-var valtozat kell; az install.sh -b flag-je hibas.
    curl -fsSL https://raw.githubusercontent.com/arduino/arduino-cli/master/install.sh | BINDIR="$HOME/bin" sh
  fi
  "$HOME/bin/arduino-cli" version
  grep -q "HOME/bin" "$HOME/.bashrc" 2>/dev/null || printf 'export PATH="$HOME/bin:$PATH"\n' >> "$HOME/.bashrc"

  say "AVR core + FastLED"
  "$HOME/bin/arduino-cli" config init --overwrite >/dev/null
  "$HOME/bin/arduino-cli" core update-index >/dev/null
  "$HOME/bin/arduino-cli" core install arduino:avr
  "$HOME/bin/arduino-cli" lib install FastLED

  say "wavTrigger (nincs a standard indexben, es Serial1-re kell allitani)"
  mkdir -p "$HOME/Arduino/libraries"
  [ -d "$HOME/Arduino/libraries/wavTrigger" ] || git clone -q \
    https://github.com/robertsonics/WAV-Trigger-Arduino-Serial-Library.git \
    "$HOME/Arduino/libraries/wavTrigger"
  WT="$HOME/Arduino/libraries/wavTrigger/wavTrigger.h"
  sed -i "s|^#define __WT_USE_ALTSOFTSERIAL__|//#define __WT_USE_ALTSOFTSERIAL__|" "$WT"
  sed -i "s|^//#define __WT_USE_SERIAL1__|#define __WT_USE_SERIAL1__|" "$WT"
  grep -q "^//#define __WT_USE_ALTSOFTSERIAL__" "$WT" || { echo "HIBA: ALTSOFTSERIAL nincs kikommentezve"; exit 1; }
  grep -q "^#define __WT_USE_SERIAL1__" "$WT" || { echo "HIBA: SERIAL1 nincs aktivalva"; exit 1; }
  echo "wavTrigger: Serial1-re allitva"

  say "firmware repo"
  # A GUI testverekent kell allnia: a tesztek ROOT.parent/CnC_firmware4-et
  # neznek, es az arduino-cli a mappanevbol azonositja a sketch-et, ezert a
  # nev pontosan CnC_firmware4 legyen (symlink nem jo, feloldja).
  [ -d "$HOME/CnC_firmware4" ] || git clone -q https://github.com/gonzodr/CnC_firmware4.git "$HOME/CnC_firmware4"
  ( cd "$HOME/CnC_firmware4" && git log --oneline -1 )

  say "probaforditas (hardver nelkul is lefut)"
  "$HOME/bin/arduino-cli" compile --fqbn arduino:avr:mega "$HOME/CnC_firmware4" \
    | grep -E "Sketch uses|Global variables"
}

step_verify() {
  say "1. syntax"
  "$REPO/venv/bin/python3" -m compileall -q "$REPO/src" && echo OK

  say "2. teszt suite"
  # Kabineten HET teszt bukasa a HELYES eredmeny, nem telepitesi hiba: a
  # test_hurry_score_videos.py es a test_multiball_videos.py fixen a repon
  # BELULI src/assets/Videos-t nezi, mikozben futasidoben a
  # resolve_sequence_root() a kulso ~/CnC-Pinball-Video-Assets-et preferalja.
  # Fejlesztoi PC-n a klipek a repoban vannak, ezert ott zoldek.
  # Elvart kabinet-eredmeny: 155 passed, 7 failed.
  ( cd "$REPO" && SDL_VIDEODRIVER=dummy SDL_AUDIODRIVER=dummy \
      "$REPO/venv/bin/python3" -m pytest tests/ -q 2>&1 | tail -3 ) || true

  say "3. a valodi klip-utvonal"
  ( cd "$REPO/src" && SDL_VIDEODRIVER=dummy "$REPO/venv/bin/python3" -c "
import video_asset_paths as vap
root = vap.resolve_sequence_root()
print('sequence gyoker:', root)
print('letezik:', root.is_dir(), '| klipek:', len(list(root.iterdir())) if root.is_dir() else 0)" )

  say "4. teljes assetbetoltes + attract loop (kijelzo nelkul)"
  # Ez a legertekesebb ellenorzes: minden assetet betolt es vegigmegy az
  # attract allapotokon - pont ott eltek a regi ARM Bus Error-ok.
  # A /dev/ttyACM0 hibak varhatoak Arduino nelkul, ezert kiszurjuk oket.
  ( cd "$REPO/src" && SDL_VIDEODRIVER=dummy SDL_AUDIODRIVER=dummy PYGAME_BLEND_ALPHA_SDL2=1 \
      timeout 30 "$REPO/venv/bin/python3" main.py 2>&1 \
      | grep -v "\[serial\]" | head -20 ) || true
}

case "$STEP" in
  base)      step_base ;;
  services)  step_services ;;
  toolchain) step_toolchain ;;
  verify)    step_verify ;;
  all)       step_base; step_services; step_toolchain; step_verify ;;
  *) echo "Hasznalat: sh tools/setup_pi.sh [base|services|toolchain|verify|all]"; exit 2 ;;
esac

say "kesz: $STEP"
