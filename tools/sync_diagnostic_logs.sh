#!/bin/sh
# A szervizmenubol inditott szenzornaplokat (logs/diagnostics/sensor_log_*.csv)
# attolja a home serverre Tailscale-en at.
#
# Miert igy:
#   - A firmware 10 Hz-cel kuldi a telemetriat (SENSOR_LOG_INTERVAL_MS = 100),
#     ami ~2.5 MB/ora nyers CSV. Tomoritve ennek a tizede, ezert gzipelunk
#     feltoltes elott: a pincei kapcsolat a telefon mobilnetje.
#   - Az EPPEN IRT fajlhoz nem nyulunk. Nincs ra megbizhato "le van-e zarva"
#     jelzes, ezert korhatarral szurunk: amibe az elmult MIN_AGE_MIN percben
#     meg irtak, azt kihagyjuk. Egy futo naplozas fajlja igy mindig friss
#     marad es kimarad, egy megszakadt sessione viszont pár perc mulva
#     bekerul - vagyis egy osszeomlas utan is megmarad a bizonyitek.
#   - Az rsync idempotens: a timer nyugodtan ujrafuttathatja, es halott
#     halozaton a ConnectTimeout miatt gyorsan elhasal retry helyett.
#   - Helyben NEM torlunk. A kabinetet kemenyen szoktak aramtalanitani, es a
#     .gz-k elhanyagolhatoak (~250 KB naplozott orankent) a 18 GB szabad
#     helyhez kepest. A feltoltes igy sosem jelent adatvesztes-kockazatot.
#
# Konfiguracio: /etc/default/cnc-logsync (lasd a cnc-logsync.service-t).

set -eu

SRC="${CNC_LOG_DIR:-$HOME/CnC-Pinball-GUI-V3/logs/diagnostics}"
DEST="${CNC_LOG_DEST:-}"
KEY="${CNC_LOG_KEY:-$HOME/.ssh/id_ed25519_logsync}"
MIN_AGE_MIN="${CNC_LOG_MIN_AGE_MIN:-2}"

if [ -z "$DEST" ]; then
  echo "HIBA: CNC_LOG_DEST nincs beallitva (pl. user@m-home-server:/srv/cnc-logs/)" >&2
  exit 1
fi

# Meg sosem naplozott a gep: ez nem hiba, csak nincs dolgunk.
if [ ! -d "$SRC" ]; then
  echo "nincs naplo konyvtar ($SRC), nincs teendo"
  exit 0
fi

# 1. Lezart CSV-k tomoritese.
BEFORE=$(find "$SRC" -maxdepth 1 -type f -name 'sensor_log_*.csv' -mmin "+$MIN_AGE_MIN" | wc -l)
if [ "$BEFORE" -gt 0 ]; then
  find "$SRC" -maxdepth 1 -type f -name 'sensor_log_*.csv' -mmin "+$MIN_AGE_MIN" \
    -exec gzip -9 {} +
  echo "tomoritve: $BEFORE fajl"
fi

PENDING=$(find "$SRC" -maxdepth 1 -type f -name 'sensor_log_*.csv.gz' | wc -l)
if [ "$PENDING" -eq 0 ]; then
  echo "nincs feltoltendo"
  exit 0
fi

# 2. Elerheto-e egyaltalan a cel?
#
# A pincei hotspot az ido nagy reszeben nincs bekapcsolva. Ha ilyenkor
# egyszeruen hagynank elhasalni az rsync-et, a timer 10 percenkent "failed"
# allapotba tenne a service-t, es egy VALODI hiba (rossz kulcs, tele lemez a
# szerveren) elveszne a hamis riasztasok kozott. Ezert elobb megkerdezzuk a
# Tailscale-t: ha a cel nincs fent, az nem hiba, csak varunk a kovetkezo
# korig. Ha viszont elerheto es az rsync MEGIS elhasal, az valodi baj, es a
# service joggal megy failed-be.
DEST_HOST=${DEST%%:*}
DEST_HOST=${DEST_HOST#*@}
if command -v tailscale >/dev/null 2>&1; then
  if ! tailscale ping -c 1 --timeout 8s "$DEST_HOST" >/dev/null 2>&1; then
    echo "a cel ($DEST_HOST) most nem erheto el a tailneten - $PENDING fajl var a kovetkezo korre"
    exit 0
  fi
fi

# 3. Feltoltes.
echo "feltoltes: $PENDING .gz -> $DEST"
rsync -a --timeout=60 \
  -e "ssh -i $KEY -o ConnectTimeout=15 -o BatchMode=yes -o StrictHostKeyChecking=accept-new" \
  --include='sensor_log_*.csv.gz' --exclude='*' \
  "$SRC"/ "$DEST"
echo "kesz"
