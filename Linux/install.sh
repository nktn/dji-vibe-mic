#!/bin/bash
# DJI Mic Mini を Omarchy で使えるようにする。元に戻すには ./install.sh remove
set -euo pipefail
cd "$(dirname "$0")"

config="${XDG_CONFIG_HOME:-$HOME/.config}"
app="$HOME/.local/share/dji-vibe-mic"
unit="$config/systemd/user/dji-vibe-mic.service"
voxtype="$config/systemd/user/voxtype.service.d/dji-vibe-mic.conf"
bluetooth="$config/wireplumber/wireplumber.conf.d/51-dji-vibe-mic.conf"

reload() {
  systemctl --user daemon-reload
  systemctl --user restart wireplumber.service
  systemctl --user try-restart voxtype.service
}

if [[ ${1:-} == "remove" ]]; then
  systemctl --user disable --now dji-vibe-mic.service || true
  rm -f "$unit" "$voxtype" "$bluetooth"
  rm -rf "$app/dji_vibe_mic"
  rmdir "$app" 2>/dev/null || true
  reload
  echo "削除しました。設定 ($config/dji-vibe-mic) は残しています。"
  exit
elif (($#)); then
  echo "使い方: ./install.sh [remove]" >&2
  exit 1
fi

missing=()
for package in python python-gobject gtk4 gtk4-layer-shell liblc3 libpulse pipewire-pulse bluez-utils wtype; do
  pacman -Q "$package" &>/dev/null || missing+=("$package")
done
if ((${#missing[@]})); then
  echo "足りないパッケージを入れます: ${missing[*]}"
  sudo pacman -S --needed "${missing[@]}"
fi

mkdir -p "$app" "${unit%/*}" "${voxtype%/*}" "${bluetooth%/*}"
rm -rf "$app/dji_vibe_mic"
cp -r dji_vibe_mic "$app/"
cp dji-vibe-mic.service "$unit"

# Voxtype にだけ仮想マイクを使わせる。仮想マイクがないときは既定のマイクになる。
cat > "$voxtype" <<'CONF'
[Service]
Environment=PIPEWIRE_NODE=dji_vibe_mic
CONF

# 通話用の音声接続が始まるとボタンの信号が止まるため、DJI マイクを通常の音声機器から外す。
cat > "$bluetooth" <<'CONF'
monitor.bluez.rules = [
  {
    matches = [ { device.name = "~bluez_card.*", device.alias = "~DJI ?Mic ?Mini.*" } ]
    actions = { update-props = { device.disabled = true } }
  }
]
CONF

reload
systemctl --user enable dji-vibe-mic.service
systemctl --user stop dji-vibe-mic.service
echo "導入しました。次に、マイクを接続して校正してください:"
echo "  cd $app && /usr/bin/python3 -m dji_vibe_mic calibrate"
echo "  systemctl --user start dji-vibe-mic"
