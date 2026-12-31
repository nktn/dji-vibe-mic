// 選択画面の枠の動き。元アプリの Beat.swift の BeatHighlight.sample を移植したもの。

function ease(u) {
  return u * u * (3 - 2 * u)
}

// { at: 何番目の位置か (小数), width, height: 枠の大きさの割合, fill: 進み具合, opacity }。
// 切り替わりの間は枠が縮んで隣へ滑る。その間は選べない。
function highlight(windows, elapsed, selected, reduced) {
  if (windows.length === 0) return null
  if (selected >= 0) return { at: selected, width: 1, height: 1, fill: 1, opacity: 1 }
  for (var i = 0; i < windows.length; i++) {
    var low = windows[i][0], high = windows[i][1]
    if (low <= elapsed && elapsed < high)
      return { at: i, width: 1, height: 1, fill: reduced ? 1 : (elapsed - low) / (high - low), opacity: 1 }
  }
  if (reduced) return null
  for (var j = 1; j < windows.length; j++) {
    var start = windows[j - 1][1], next = windows[j][0]
    if (start <= elapsed && elapsed < next) {
      var u = (elapsed - start) / (next - start)
      var pinch = Math.pow(Math.sin(Math.PI * u), 2)
      return { at: j - 1 + ease(u), width: 1 - 0.42 * pinch, height: 1 - 0.27 * pinch,
               fill: 1 - ease(u), opacity: 1 - 0.37 * pinch }
    }
  }
  var first = windows[0][0], last = windows[windows.length - 1][1]
  if (first - 136 <= elapsed && elapsed < first) {
    var a = ease((first - elapsed) / 136)
    return { at: 0, width: 1 - 0.5 * a, height: 1 - 0.4 * a, fill: 0, opacity: (1 - a) * (1 - a) }
  }
  if (last <= elapsed && elapsed < last + 164) {
    var b = ease((elapsed - last) / 164)
    return { at: windows.length - 1, width: 1 - 0.64 * b, height: 1 - 0.5 * b, fill: 1, opacity: (1 - 0.6 * b) * (1 - b) }
  }
  return null
}

if (typeof module !== "undefined") module.exports = { highlight: highlight }
