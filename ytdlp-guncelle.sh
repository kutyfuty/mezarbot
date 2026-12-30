#!/usr/bin/env bash
set -euo pipefail

DIR="/home/kutay/mezarbot-v2"
LOGDIR="$DIR/logs"
LOGFILE="$LOGDIR/ytdlp-guncelle.log"
LOCKFILE="$DIR/ytdlp-guncelle.lock"

V2_PY="$DIR/venv/bin/python"
V2_PIP="$DIR/venv/bin/pip"
V1_PY="/home/kutay/mezarbot/venv/bin/python"
V1_PIP="/home/kutay/mezarbot/venv/bin/pip"
DENO_BIN="/home/kutay/.deno/bin/deno"
TEST_URL="https://www.youtube.com/watch?v=dQw4w9WgXcQ"

mkdir -p "$LOGDIR"
if [ -f "$LOGFILE" ] && [ "$(stat -c%s "$LOGFILE" 2>/dev/null || echo 0)" -gt 5242880 ]; then
  mv -f "$LOGFILE" "${LOGFILE}.1"
fi

exec 9>"$LOCKFILE"
flock -n 9 || exit 0

log() {
  printf '[%s] %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$*"
}

surum_oku() {
  local py="$1"
  if [ ! -x "$py" ]; then
    echo ""
    return 0
  fi
  "$py" -c 'import yt_dlp; print(yt_dlp.version.__version__)' 2>/dev/null || echo ""
}

duman_testi() {
  local py="$1"
  if [ ! -x "$py" ]; then
    return 1
  fi
  timeout 45 "$py" - "$TEST_URL" "$DENO_BIN" <<'PY'
import os
import sys
import yt_dlp

url = sys.argv[1]
deno_path = sys.argv[2]

opts = {
    "quiet": True,
    "no_warnings": True,
    "noplaylist": True,
    "skip_download": True,
    "socket_timeout": 15,
    "format": "bestaudio/best",
    "extractor_args": {"youtube": {"player_client": ["visionos"]}},
}
if deno_path and os.path.isfile(deno_path):
    opts["js_runtimes"] = {"deno": {"path": deno_path}}

with yt_dlp.YoutubeDL(opts) as ydl:
    info = ydl.extract_info(url, download=False)
    if not info or not info.get("title"):
        raise RuntimeError("Missing title metadata")
    audio_url = info.get("url")
    if not audio_url:
        for fmt in (info.get("requested_formats") or []):
            if fmt.get("url"):
                audio_url = fmt["url"]
                break
    if not audio_url:
        raise RuntimeError("Missing playable stream URL")
    print(f"OK ver={yt_dlp.version.__version__} title={info.get('title')!r}")
PY
}

geri_al() {
  local label="$1"
  local pip_bin="$2"
  local eski_ver="$3"
  if [ -n "$eski_ver" ] && [ -x "$pip_bin" ]; then
    log "ROLLBACK $label -> yt-dlp==$eski_ver"
    "$pip_bin" install -q --prefer-binary --force-reinstall --no-deps "yt-dlp==$eski_ver" || \
      "$pip_bin" install -q --prefer-binary "yt-dlp==$eski_ver" || true
  fi
}

V2_OLD="$(surum_oku "$V2_PY")"
V1_OLD="$(surum_oku "$V1_PY")"
log "Basliyor: v2_old=${V2_OLD:-yok} v1_old=${V1_OLD:-yok}"

UPGRADE_OK=1
if [ -x "$V2_PIP" ]; then
  if ! timeout 300 "$V2_PIP" install -q --prefer-binary -U "yt-dlp[default]"; then
    log "HATA: v2 pip upgrade basarisiz"
    UPGRADE_OK=0
  fi
else
  log "HATA: v2 pip bulunamadi ($V2_PIP)"
  UPGRADE_OK=0
fi

if [ "$UPGRADE_OK" -eq 1 ] && [ -x "$V1_PIP" ]; then
  if ! timeout 300 "$V1_PIP" install -q --prefer-binary -U "yt-dlp[default]"; then
    log "HATA: v1 pip upgrade basarisiz"
    UPGRADE_OK=0
  fi
fi

V2_NEW="$(surum_oku "$V2_PY")"
V1_NEW="$(surum_oku "$V1_PY")"
log "Yuklendi: v2_new=${V2_NEW:-yok} v1_new=${V1_NEW:-yok}"

SMOKE_OK=0
if [ "$UPGRADE_OK" -eq 1 ]; then
  if out="$(duman_testi "$V2_PY" 2>&1)"; then
    log "Duman testi (v2) BASARILI: $out"
    if [ ! -x "$V1_PY" ] || "$V1_PY" -c "import yt_dlp" >/dev/null 2>&1; then
      SMOKE_OK=1
    else
      log "Duman testi (v1 import) BASARISIZ"
    fi
  else
    log "Duman testi (v2) BASARISIZ: $out"
  fi
fi

if [ "$SMOKE_OK" -ne 1 ]; then
  geri_al "v2" "$V2_PIP" "$V2_OLD"
  geri_al "v1" "$V1_PIP" "$V1_OLD"
  log "Rollback tamamlandi: v2=$(surum_oku "$V2_PY") v1=$(surum_oku "$V1_PY")"
  exit 1
fi

log "Guncelleme saglikli tamamlandi: v2=$V2_NEW v1=$V1_NEW"
