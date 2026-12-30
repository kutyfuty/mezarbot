#!/usr/bin/env bash
set -euo pipefail
DIZIN="/home/kutay/mezarbot-v2"
PID_DOSYA="$DIZIN/mezarbot.pid"
BOT_KILIT_DOSYA="$DIZIN/bot.lock"
YONET_KILIT_DOSYA="$DIZIN/mezarbot.lock"
LOG_DOSYA="$DIZIN/service.log"
AZAMI_LOG_BAYT=$((5 * 1024 * 1024))
PY="$DIZIN/venv/bin/python"

exec 9>"$YONET_KILIT_DOSYA"
flock -w 5 9 || exit 0

pid_mezarbot_mu() {
  local pid="${1:-}"
  [[ "$pid" =~ ^[0-9]+$ ]] || return 1
  kill -0 "$pid" 2>/dev/null || return 1
  [[ -r "/proc/$pid/cmdline" ]] || return 1
  local exe cmd
  exe=$(tr '\0' '\n' <"/proc/$pid/cmdline" 2>/dev/null | head -n 1 || true)
  cmd=$(tr '\0' ' ' <"/proc/$pid/cmdline" 2>/dev/null || true)
  [[ "$exe" == *"python"* ]] && [[ "$cmd" == *"/mezarbot-v2/main.py"* ]]
}

bot_pid_bul() {
  if [[ -f "$PID_DOSYA" ]]; then
    local pid
    pid=$(cat "$PID_DOSYA" 2>/dev/null || true)
    if pid_mezarbot_mu "$pid"; then
      echo "$pid"
      return 0
    fi
  fi
  if [[ -f "$BOT_KILIT_DOSYA" ]]; then
    local kpid
    kpid=$(cat "$BOT_KILIT_DOSYA" 2>/dev/null || true)
    if pid_mezarbot_mu "$kpid"; then
      echo "$kpid" >"$PID_DOSYA"
      echo "$kpid"
      return 0
    fi
  fi
  local p
  for p in $(pgrep -f "/home/kutay/mezarbot-v2/main\.py" 2>/dev/null || true); do
    if pid_mezarbot_mu "$p"; then
      echo "$p" >"$PID_DOSYA"
      echo "$p"
      return 0
    fi
  done
  return 1
}

calisiyor_mu() {
  bot_pid_bul >/dev/null 2>&1
}

log_dondur() {
  if [[ -f "$LOG_DOSYA" ]]; then
    local boyut
    boyut=$(stat -c%s "$LOG_DOSYA" 2>/dev/null || echo 0)
    if [[ "$boyut" -gt "$AZAMI_LOG_BAYT" ]]; then
      mv -f "$LOG_DOSYA" "$LOG_DOSYA.1"
    fi
  fi
}

baslat() {
  if calisiyor_mu; then
    return 0
  fi
  log_dondur
  cd "$DIZIN"
  export MEZARBOT_PROFIL="mezarbot"
  export PYTHONUNBUFFERED="1"
  export MEZARBOT_SADECE_DOSYA="1"
  export LAVALINK_PASSWORD_FILE="$DIZIN/.lavalink_password"
  export LAVALINK_URI="http://127.0.0.1:2333"
  set -a
  [[ -f .env ]] && source .env
  [[ -f .env.mezarbot ]] && source .env.mezarbot
  set +a
  nohup "$PY" "$DIZIN/main.py" >>"$LOG_DOSYA" 2>&1 </dev/null 9>&- &
  echo $! >"$PID_DOSYA"
}

durdur() {
  local pid
  if pid=$(bot_pid_bul 2>/dev/null); then
    kill "$pid" 2>/dev/null || true
    for _ in $(seq 1 15); do
      pid_mezarbot_mu "$pid" || break
      sleep 1
    done
    if pid_mezarbot_mu "$pid"; then
      kill -9 "$pid" 2>/dev/null || true
    fi
  fi
  rm -f "$PID_DOSYA"
}

case "${1:-durum}" in
  baslat) baslat ;;
  durdur) durdur ;;
  yeniden) durdur; baslat ;;
  sagla) log_dondur; calisiyor_mu || baslat ;;
  durum)
    if pid=$(bot_pid_bul 2>/dev/null); then
      echo "CALISIYOR PID=$pid"
    else
      echo "DURDU"
      exit 1
    fi
    ;;
  *) echo "Kullanim: $0 {baslat|durdur|yeniden|sagla|durum}"; exit 2 ;;
esac
