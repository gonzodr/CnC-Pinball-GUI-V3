#!/bin/sh
# A kabinet diagnosztikai naploit attolja a home serverre Tailscale-en at,
# majd a SIKERESEN feltoltotteket archivalja.
#
# Mit visz:
#   session_*.zip      - teljes jatekmenet-naplo + receptkonyv egy csomagban
#   sensor_log_*.csv.gz - a 10 Hz-es analog szenzornaplo
#   session_*.csv.gz   - arva session CSV: olyan naplo, amit nem zartak le
#                        rendesen (pl. aramtalanitas naplozas kozben). Ez
#                        receptkonyv nelkul marad, de a nyers adat tobbet er
#                        a semminel.
#
# MIERT ARCHIVAL, ES NEM TOROL
#   A feltoltes sikere nem jelenti, hogy az adat mar biztonsagban van: a cel
#   gep is elromolhat. Az archivum helyben marad, amig a felhasznalo a menubol
#   ki nem uriti - addig ket helyen van meg. Cserebe a feltoltesi lista mindig
#   csak az ujdonsagokat tartalmazza, nem noveszt vegtelen farkat.
#
# MIERT --files-from
#   A listazas es az archivalas kozott keletkezhet uj fajl. Ha a vegen
#   vakon archivalnank mindent, egy epp akkor erkezett, FEL NEM TOLTOTT naplot
#   is elraknank. Igy pontosan azt a listat toltjuk fel es archivaljuk, amit az
#   elejen rogzitettunk.
#
# KILEPESI KODOK (a GUI ezekbol csinal magyar uzenetet)
#    0  siker, vagy nem volt teendo
#   10  nincs konfiguracio (CNC_LOG_DEST)
#   20  a cel most nem erheto el (NEM hiba: a halozat hianyzik, majd ujra)
#   30  SSH/azonositasi hiba - a cel el, de nem enged be
#   31  rsync atviteli hiba
#   32  nincs hely a celgepen
#   40  a feltoltes sikerult, de az archivalas nem
#   41  helyi I/O vagy jogosultsagi hiba

set -u

SRC="${CNC_LOG_DIR:-$HOME/CnC-Pinball-GUI-V3/logs/diagnostics}"
DEST="${CNC_LOG_DEST:-}"
KEY="${CNC_LOG_KEY:-$HOME/.ssh/id_ed25519_logsync}"
MIN_AGE_MIN="${CNC_LOG_MIN_AGE_MIN:-2}"
ARCHIVE="$SRC/archive"

if [ -z "$DEST" ]; then
  echo "HIBA: nincs beallitva a cel (CNC_LOG_DEST). Lasd /etc/default/cnc-logsync." >&2
  exit 10
fi

if [ ! -d "$SRC" ]; then
  echo "Nincs meg naplo konyvtar ($SRC) - nincs teendo."
  exit 0
fi

# --- 1. Lezart CSV-k tomoritese -------------------------------------------
# Az EPPEN IRT fajlhoz nem nyulunk. Nincs ra megbizhato "le van zarva" jelzes,
# ezert korhatarral szurunk: amibe az elmult MIN_AGE_MIN percben irtak, az
# kimarad. Egy futo naplozas fajlja igy mindig friss marad; egy megszakadte
# par perc mulva bekerul.
gzipped=0
for pattern in 'sensor_log_*.csv' 'session_*.csv'; do
  found=$(find "$SRC" -maxdepth 1 -type f -name "$pattern" -mmin "+$MIN_AGE_MIN" 2>/dev/null)
  [ -z "$found" ] && continue
  if ! find "$SRC" -maxdepth 1 -type f -name "$pattern" -mmin "+$MIN_AGE_MIN" -exec gzip -9 {} + 2>/dev/null; then
    echo "HIBA: nem sikerult tomoriteni ($pattern). Tele a lemez, vagy jogosultsagi gond?" >&2
    exit 41
  fi
  gzipped=$((gzipped + $(printf '%s\n' "$found" | wc -l)))
done
[ "$gzipped" -gt 0 ] && echo "Tomoritve: $gzipped fajl."

# --- 2. Feltoltendo lista ---------------------------------------------------
LIST=$(mktemp) || { echo "HIBA: nem tudok ideiglenes fajlt letrehozni." >&2; exit 41; }
trap 'rm -f "$LIST"' EXIT INT TERM HUP
( cd "$SRC" && find . -maxdepth 1 -type f \
    \( -name 'session_*.zip' -o -name 'sensor_log_*.csv.gz' -o -name 'session_*.csv.gz' \) \
    -printf '%P\n' 2>/dev/null | sort ) > "$LIST"

COUNT=$(wc -l < "$LIST")
if [ "$COUNT" -eq 0 ]; then
  echo "Nincs feltoltendo naplo."
  exit 0
fi

# --- 3. El-e egyaltalan a cel? ---------------------------------------------
# A pincei hotspot az ido nagy reszeben nincs bekapcsolva. Ha ilyenkor hagynank
# elhasalni az rsync-et, a 10 perces timer gyakorlatilag allandoan "failed"
# allapotban tartana a service-t, es egy VALODI hiba elveszne a zajban.
DEST_SSH=${DEST%%:*}
DEST_HOST=${DEST_SSH#*@}
# NEM `tailscale ping`: az akkor is 1-gyel ter vissza, ha megjon a pong, de a
# kapcsolat csak relayen all ossze ("direct connection not established").
# A pincei hotspoton MINDIG relay van, vagyis pont abban a helyzetben hazudott
# elerhetetlenseget, amiert ez az egesz letezik - 2026-12-09-en igy allt meg
# negy naplo. A proba most ugyanaz az SSH, amit az rsync is hasznal: ha ez
# atmegy, a feltoltes is fog.
if ! ssh -i "$KEY" -o BatchMode=yes -o ConnectTimeout=15         -o StrictHostKeyChecking=accept-new "$DEST_SSH" true >/dev/null 2>&1; then
  echo "A cel ($DEST_HOST) most nem erheto el. $COUNT naplo var a kovetkezo korre."
  exit 20
fi

# --- 4. Feltoltes -----------------------------------------------------------
echo "Feltoltes: $COUNT fajl -> $DEST"
RSYNC_ERR=$(mktemp) || { echo "HIBA: nem tudok ideiglenes fajlt letrehozni." >&2; exit 41; }
trap 'rm -f "$LIST" "$RSYNC_ERR"' EXIT INT TERM HUP

rsync -a --timeout=120 --files-from="$LIST" \
  -e "ssh -i $KEY -o ConnectTimeout=15 -o BatchMode=yes -o StrictHostKeyChecking=accept-new" \
  "$SRC"/ "$DEST" 2>"$RSYNC_ERR"
RC=$?

if [ "$RC" -ne 0 ]; then
  cat "$RSYNC_ERR" >&2
  # A kilepesi kodot forditjuk le arra, amit a GUI meg tud mutatni.
  if grep -qiE 'permission denied|publickey|authentication|host key' "$RSYNC_ERR"; then
    echo "HIBA: a cel nem enged be (kulcs vagy gazdakulcs gond)." >&2
    exit 30
  fi
  if grep -qiE 'no space left|disk quota|quota exceeded' "$RSYNC_ERR"; then
    echo "HIBA: nincs szabad hely a celgepen." >&2
    exit 32
  fi
  if [ "$RC" -eq 255 ] || [ "$RC" -eq 30 ] || [ "$RC" -eq 35 ]; then
    echo "HIBA: megszakadt a kapcsolat feltoltes kozben." >&2
    exit 31
  fi
  echo "HIBA: az rsync $RC kodadal elhasalt." >&2
  exit 31
fi

# --- 5. Archivalas ----------------------------------------------------------
# Csak az rsync 0-s kilepese utan, es pontosan a feltoltott listara. Az rsync
# 0-s kodja azt jelenti, hogy MINDEN felsorolt fajl atment es ellenorzott.
if ! mkdir -p "$ARCHIVE" 2>/dev/null; then
  echo "HIBA: a feltoltes sikerult, de az archivum konyvtar nem hozhato letre." >&2
  exit 40
fi
moved=0
failed=0
while IFS= read -r name; do
  [ -z "$name" ] && continue
  if mv -f "$SRC/$name" "$ARCHIVE/$name" 2>/dev/null; then
    moved=$((moved + 1))
  else
    failed=$((failed + 1))
    echo "FIGYELEM: nem sikerult archivalni: $name" >&2
  fi
done < "$LIST"

echo "Feltoltve es archivalva: $moved fajl."
if [ "$failed" -gt 0 ]; then
  echo "HIBA: $failed fajl feltoltodott, de helyben nem sikerult archivalni." >&2
  echo "A kovetkezo korben ujra felmennek - karuk nincs, csak folosleges forgalom." >&2
  exit 40
fi
exit 0
