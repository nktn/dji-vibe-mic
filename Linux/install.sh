#!/bin/bash
# DJI Mic Mini を Omarchy 4 で使えるようにする。元に戻すには ./install.sh remove
set -euo pipefail
cd "$(dirname "$0")"

config="${XDG_CONFIG_HOME:-$HOME/.config}"
app="$HOME/.local/share/dji-vibe-mic"
unit="$config/systemd/user/dji-vibe-mic.service"
voxtype="$config/systemd/user/voxtype.service.d/dji-vibe-mic.conf"
launcher="$HOME/.local/bin/dji-vibe-mic"
plugin="$config/omarchy/plugins/nktn.dji-vibe-mic"
menu="$config/omarchy/extensions/omarchy-menu.jsonc"
bluetooth="$config/wireplumber/wireplumber.conf.d/51-dji-vibe-mic.conf"
udev="/etc/udev/rules.d/70-dji-vibe-mic.rules"

reload() {
  systemctl --user daemon-reload
  systemctl --user restart wireplumber.service
  systemctl --user try-restart voxtype.service
}

menu_without_entries() {
  [[ ! -f $menu ]] || sed '/\/\/ dji-vibe-mic begin$/,/\/\/ dji-vibe-mic end$/d' "$menu"
}

add_menu() {
  local current
  current=$(menu_without_entries)
  [[ -n $current ]] || current=$'{\n}'
  if ! grep -qE '^[[:space:]]*\{[[:space:]]*$' <<<"$current"; then
    echo "$menu の形が想定と違うため、メニューには追加しませんでした。"
    return
  fi
  mkdir -p "${menu%/*}"
  # 最初の { の直後に入れる。書き換えは中身だけにして、リンクや権限を保つ。
  awk 'NR == FNR { block = block $0 "\n"; next }
       { print }
       !done && /^[[:space:]]*\{[[:space:]]*$/ { printf "%s", block; done = 1 }' \
    omarchy-menu.jsonc - <<<"$current" >"$menu.dji-vibe-mic"
  cat "$menu.dji-vibe-mic" >"$menu"
  rm "$menu.dji-vibe-mic"
}

enable_plugin() {
  omarchy-shell shell rescanPlugins >/dev/null || return 1
  for _ in {1..40}; do
    [[ $(omarchy-shell shell enablePlugin nktn.dji-vibe-mic '{}') != "ok" ]] || return 0
    sleep 0.05
  done
  return 1
}

if [[ ${1:-} == "remove" ]]; then
  omarchy-plugin-disable nktn.dji-vibe-mic || true
  systemctl --user disable --now dji-vibe-mic.service || true
  rm -f "$unit" "$voxtype" "$bluetooth" "$launcher"
  rm -rf "$app/dji_vibe_mic" "$plugin"
  omarchy-shell -q shell rescanPlugins || true
  if [[ -f $menu ]]; then
    current=$(menu_without_entries)
    printf '%s\n' "$current" >"$menu"
  fi
  rmdir "$app" 2>/dev/null || true
  if [[ -f $udev ]]; then
    echo "USB レシーバー用の設定を消します。"
    sudo rm -f "$udev" && sudo udevadm control --reload || true
  fi
  reload
  echo "削除しました。設定 ($config/dji-vibe-mic) と調整 (~/.local/state/dji-vibe-mic) は残しています。"
  exit
elif (($#)); then
  echo "使い方: ./install.sh [remove]" >&2
  exit 1
fi

if ! command -v omarchy-plugin-enable >/dev/null; then
  echo "Omarchy 4 が必要です。" >&2
  exit 1
fi
if ! omarchy-default-dictation >/dev/null 2>&1; then
  echo "先に音声入力を選んでください: Omarchy メニューの Setup > Dictation" >&2
  exit 1
fi

missing=()
for package in python liblc3 libpulse pipewire-pulse bluez-utils wtype; do
  pacman -Q "$package" &>/dev/null || missing+=("$package")
done
if ((${#missing[@]})); then
  echo "足りないパッケージを入れます: ${missing[*]}"
  sudo pacman -S --needed "${missing[@]}"
fi

mkdir -p "$app" "${unit%/*}" "${bluetooth%/*}" "${launcher%/*}" "${plugin%/*}"
rm -rf "$app/dji_vibe_mic"
cp -r dji_vibe_mic "$app/"
cp dji-vibe-mic.service "$unit"
rm -rf "$plugin"
cp -r plugin "$plugin"
add_menu

cat > "$launcher" <<'SH'
#!/bin/sh
cd "$HOME/.local/share/dji-vibe-mic" && exec /usr/bin/python3 -m dji_vibe_mic "$@"
SH
chmod +x "$launcher"

# Voxtype は常駐するので、そのサービスにだけ仮想マイクを使わせる。仮想マイクがないときは既定の
# マイクになる。Omarchy Dictation は録音のたびに起動されるので、常駐プログラムが毎回指定する。
if command -v voxtype >/dev/null; then
  mkdir -p "${voxtype%/*}"
  cat > "$voxtype" <<'CONF'
[Service]
Environment=PIPEWIRE_NODE=dji_vibe_mic
CONF
fi

# 通話用の音声接続が始まるとボタンの信号が止まるため、DJI マイクを通常の音声機器から外す。
cat > "$bluetooth" <<'CONF'
monitor.bluez.rules = [
  {
    matches = [ { device.name = "~bluez_card.*", device.alias = "~DJI.?M[Ii][Cc].*" } ]
    actions = { update-props = { device.disabled = true } }
  }
]
CONF

# USB レシーバーのボタンは音量キーとして届く。ログイン中の人が読めるようにする。
rule='SUBSYSTEM=="input", KERNEL=="event*", ATTRS{idVendor}=="2ca3", TAG+="uaccess"'
if [[ $(cat "$udev" 2>/dev/null) != "$rule" ]]; then
  echo "USB レシーバーのボタンを読めるようにします (管理者の権限が必要です)。"
  if echo "$rule" | sudo tee "$udev" >/dev/null; then
    sudo udevadm control --reload
    sudo udevadm trigger --subsystem-match=input || true
  else
    echo "設定できませんでした。Bluetooth での接続には影響しません。"
  fi
fi

reload
systemctl --user enable dji-vibe-mic.service
systemctl --user restart dji-vibe-mic.service
enable_plugin || echo "Omarchy のシェルに追加できませんでした。ログイン後に omarchy plugin enable nktn.dji-vibe-mic を実行してください。"
echo "導入しました。マイクを Bluetooth で接続し、ボタンを 1 回押すと調整が始まります。"
echo "状態と操作は、バーのマイクのアイコンか、Omarchy メニューの Setup > DJI Mic にあります。"
