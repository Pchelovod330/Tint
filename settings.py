#!/usr/bin/env python3
"""termvideo settings - a small command-line program.

Type a setting number (or a command) to change window-mode options.
Every setting has a live example next to it that changes with the value.
Changes are saved to termvideo_settings.json and a running player window
picks them up within a second - no restart needed.
"""
import os
import re
import shlex
import shutil
import subprocess
import sys
import unicodedata

import cv2
import numpy as np

from termvideo import (DEFAULT_RAMP, DEFAULTS, DENSITY_SIZES, JP_FONTS, JP_KINDS, SETTINGS_FILE,
                       build_jp_glyphs, enable_ansi_on_windows, load_settings, make_lut, save_settings)

HERE = os.path.dirname(os.path.abspath(__file__))
PLAYER = os.path.join(HERE, "termvideo.py")

HELP = """
Commands
  1 / density     glyph density, 1-10      (higher = smaller glyphs, more detail)
  2 / height      window height in px      (200-2160, or 0 / auto = automatic)
  3 / brightness  brightness in percent    (10-300, 100 = normal)
  4 / glow        glow strength            (0-3, 0 = off)
  5 / black       black cutoff, 0-100      (pixels this dark or darker stay empty / pure
                                            black; 0 = every pixel gets a symbol)
  6 / frame       title bar on / off       (off = borderless window: drag it with the
                                            left mouse button, resize by its edges/corners)
  7 / ontop       always on top on / off   (keeps the window above all other windows;
                                            also toggled with the T key in the window)
  8 / intro       appearance animation     (on / off: the picture fades and dissolves in)
  9 / japanese    Japanese characters      (on / off: draw the picture with Japanese characters
                                            instead of ASCII symbols; window mode and export)
 10 / charset     which Japanese characters (kanji, katakana, hiragana or mix; used when
                                            japanese is on - turning it off keeps your choice)

  You can type a number and then the value, or everything at once:
      density 8   brightness 130   glow 1.2   height 900   black 25   frame on   ontop on   intro off   japanese on   charset katakana

  play <file>     start the player in a window (you can drag a file in here)
  stop            close the player started from here
  export <in> [out]
                  convert a video into a glyph video file (MP4) using the settings above;
                  default output name: <in>_ascii.mp4 (sound is kept if ffmpeg is installed)
  preview on|off  show / hide the live examples (turn them off if the colors look broken)
  reset           restore default settings
  help            show this text
  quit            exit this program (a running player keeps playing)
"""

STATE = {"preview": True, "proc": None}

RESET = "\x1b[0m"
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def fg(c):
    return f"\x1b[38;2;{int(c[0])};{int(c[1])};{int(c[2])}m"


def bg(c):
    return f"\x1b[48;2;{int(c[0])};{int(c[1])};{int(c[2])}m"


def visible_len(text):
    """Printed width: Japanese characters take two terminal cells."""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in ANSI_RE.sub("", text))


def nearest_idx(values, v):
    return min(range(len(values)), key=lambda i: abs(values[i] - v))


def get_cfg():
    s = load_settings()
    cfg = dict(DEFAULTS)
    for key in cfg:
        if key in s:
            try:
                if key == "charset":
                    cfg[key] = str(s[key]) if str(s[key]) in JP_KINDS else DEFAULTS["charset"]
                else:
                    cfg[key] = float(s[key]) if key in ("brightness", "glow") else int(float(s[key]))
            except (TypeError, ValueError):
                pass
    return cfg


# ----------------------------------------------------------------------------
# Live examples (the same rules the player uses: ramp by brightness, color from the pixel)
# ----------------------------------------------------------------------------

def apply_brightness(color, b):
    """Same idea as the player: scale the color; above 100% it also gets bolder/whiter."""
    c = np.clip(np.asarray(color, dtype=np.float32) * b, 0, 255)
    over = max(0.0, b - 1.0)
    return np.clip(c + (255 - c) * min(1.0, over) * 0.35, 0, 255)


def sample_scene(w, h):
    """A shaded orange sphere on a near-black noisy background (h ~ w / 2 so it looks round)."""
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    dx = (xx - (w - 1) / 2) / (w / 2)
    dy = (yy - (h - 1) / 2) / (h / 2)
    r2 = dx * dx + dy * dy
    inside = r2 < 0.85
    z = np.sqrt(np.clip(0.85 - r2, 0, None))
    light = np.clip(0.15 + 1.1 * (-0.35 * dx - 0.35 * dy + 0.85 * z), 0, 1)
    sphere = np.array([255, 140, 60], np.float32) * light[..., None]
    noise = np.random.default_rng(3).random((h, w, 1)).astype(np.float32) * 12 + 2
    background = noise * np.array([0.7, 0.9, 1.0], np.float32)
    return np.where(inside[..., None], sphere, background)


_JP_RAMPS = {}
_STATIC_RAMPS = {
    "kanji": " 一二十土口日木火金雨魚魔鬱",
    "katakana": " ・ーノヘニトスメマホヌ",
    "hiragana": " ・ひへいくつこそたなぬ",
    "mix": " ・ー一ノ十ニ口日木金雨魚鬱",
}


def jp_ramp(kind):
    """Dark -> light ramp for a Japanese charset, ordered by the real ink coverage of your fonts
    (same code the player uses). Falls back to a fixed list if pygame/fonts are unavailable."""
    if kind not in _JP_RAMPS:
        ramp = None
        try:
            import pygame
            pygame.font.init()
            res = build_jp_glyphs(pygame, kind, 12)
            if res:
                ramp = res[3]
        except Exception:
            ramp = None
        _JP_RAMPS[kind] = ramp or _STATIC_RAMPS[kind]
    return _JP_RAMPS[kind]


def japanese_font_found():
    try:
        import pygame
        pygame.font.init()
        return pygame.font.match_font(JP_FONTS) is not None
    except Exception:
        return True                      # can't tell - don't nag


def glyph_block(img, brightness=1.0, cutoff=0, boost=0.6, ramp=DEFAULT_RAMP, wide=False):
    """Render an RGB float image as colored characters (same rules as the player).
    wide=True: Japanese characters (each takes two terminal cells)."""
    h, w, _ = img.shape
    lut = make_lut(ramp)
    gray = (0.299 * img[..., 0] + 0.587 * img[..., 1] + 0.114 * img[..., 2]).astype(np.uint8)
    gi = lut[gray]
    mx = np.maximum(img.max(axis=2, keepdims=True), 1.0)
    gi[mx[..., 0] <= cutoff] = 0
    col = np.clip(img * (255.0 / mx) ** boost, 0, 255)
    lines = []
    for y in range(h):
        parts, prev = [], None
        for x in range(w):
            g = gi[y, x]
            if g == 0:
                parts.append("  " if wide else " ")
                continue
            c = tuple(int(v) for v in apply_brightness(col[y, x], brightness))
            if c != prev:
                parts.append(fg(c))
                prev = c
            parts.append(ramp[g])
        lines.append("".join(parts) + RESET)
    return lines


def density_example(cfg):
    n = nearest_idx(DENSITY_SIZES, cfg["font_size"]) + 1             # 1..10
    if cfg["japanese"]:                                              # square cells: as many rows as columns
        cols = int(round(4 + 0.55 * (n - 1)))
        return glyph_block(sample_scene(cols, cols), cfg["brightness"], cfg["black_cutoff"],
                           ramp=jp_ramp(cfg["charset"]), wide=True)
    cols = int(round(8 + 1.2 * (n - 1)))
    rows = max(4, cols // 2)
    return glyph_block(sample_scene(cols, rows), cfg["brightness"], cfg["black_cutoff"])


def brightness_example(cfg):
    b = cfg["brightness"]
    base = (255, 150, 70)
    text = "The quick brown fox  @#%&"
    line1 = "".join(fg(apply_brightness(base, b)) + ch for ch in text) + RESET
    demo = ".:-=+*#%@"
    line2 = "".join(fg(apply_brightness(np.array(base) * ((i + 1) / len(demo)), b)) + ch * 2
                    for i, ch in enumerate(demo)) + RESET
    filled = int(round(min(b, 3.0) / 3.0 * 25))
    line3 = fg((200, 200, 200)) + "#" * filled + fg((90, 90, 90)) + "-" * (25 - filled) + RESET
    return [line1, line2, line3]


FONT5 = {
    "G": [".###.", "#....", "#.###", "#...#", ".###."],
    "L": ["#....", "#....", "#....", "#....", "#####"],
    "O": [".###.", "#...#", "#...#", "#...#", ".###."],
    "W": ["#...#", "#...#", "#.#.#", "##.##", "#...#"],
}


def glow_example(cfg, px):
    glow = cfg["glow"]
    word = "GLOW"
    mask = np.zeros((5, len(word) * 6 - 1), np.float32)
    for i, ch in enumerate(word):
        for y, row in enumerate(FONT5[ch]):
            for x, c in enumerate(row):
                if c == "#":
                    mask[y, i * 6 + x] = 1.0
    padv, padh = 1, 3
    canvas = np.zeros((5 + 2 * padv, mask.shape[1] + 2 * padh), np.float32)
    canvas[padv:padv + 5, padh:padh + mask.shape[1]] = mask
    halo = np.zeros_like(canvas)
    if glow > 0:
        blur = cv2.GaussianBlur(canvas, (0, 0), 0.5 + 0.5 * glow)
        halo = np.clip(blur * (0.7 + 0.5 * glow), 0, 1) ** 1.3
    tint = np.array([60, 190, 255], np.float32)
    lines = []
    for y in range(canvas.shape[0]):
        parts = []
        for x in range(canvas.shape[1]):
            h = float(halo[y, x])
            if canvas[y, x] > 0.5:
                bgc = bg(tint * min(h, 0.6) * 0.6) if h > 0.04 else ""
                parts.append(bgc + fg((255, 255, 255)) + "█" * px + RESET)
            elif h > 0.04:
                parts.append(bg(tint * h * 0.6) + " " * px + RESET)
            else:
                parts.append(" " * px)
        lines.append("".join(parts))
    return lines


def black_example(cfg):
    cutoff = cfg["black_cutoff"]
    n = 40
    vmax = 100.0
    lut = make_lut(DEFAULT_RAMP)
    line1, marker = [], [" "] * n
    for i in range(n):
        v = i * vmax / (n - 1)
        if v <= cutoff:
            line1.append(" ")
        else:
            line1.append(fg((225, 225, 225)) + DEFAULT_RAMP[lut[int(v)]])
    pos = min(n - 1, int(round(cutoff / vmax * (n - 1))))
    marker[pos] = "^"
    scale = "0" + " " * (n - 5) + "100"
    return ["".join(line1) + RESET, "".join(marker), scale[:n]]


def height_example(cfg):
    h = cfg["height"]
    if not h:
        return [fg((170, 170, 170)) + "automatic size" + RESET]
    frac = min(1.0, h / 1080.0)
    filled = int(round(frac * 20))
    return [fg((120, 200, 255)) + "█" * filled + fg((70, 70, 70)) + "░" * (20 - filled) + RESET
            + f" {h}px of 1080"]


def frame_example(cfg):
    if cfg["frame"]:
        return [fg((200, 200, 200)) + "┌─ video.mp4 ── ─ □ x ┐  title bar" + RESET]
    return [fg((120, 200, 255)) + "┌────────────────────┐" + RESET + "  borderless"]


def ontop_example(cfg):
    other = fg((110, 110, 110)) + "▒▒▒▒▒▒▒▒▒▒" + RESET
    if cfg["ontop"]:
        return [other[:-len(RESET)] + fg((120, 255, 160)) + "▓▓▓▓▓▓" + RESET + "  above all windows"]
    return [other + fg((110, 110, 110)) + "  behind other windows" + RESET]


def intro_example(cfg):
    if cfg["intro"]:
        return ["".join(fg((c, c, c)) + ch * 3 for c, ch in ((70, "░"), (130, "▒"), (190, "▓"), (255, "█")))
                + RESET + "  fades in"]
    return [fg((255, 255, 255)) + "████████████" + RESET + "  instantly"]


def japanese_example(cfg):
    if cfg["japanese"]:
        word = {"kanji": "日本語", "katakana": "ビデオ", "hiragana": "ひらがな", "mix": "日本語ビデオ"}[cfg["charset"]]
        return [fg((255, 170, 90)) + " ".join(word) + RESET + fg((150, 150, 150)) + "  instead of ASCII" + RESET]
    return [fg((150, 150, 150)) + "ASCII symbols  " + RESET + fg((255, 170, 90)) + ".:-=+*#%@" + RESET]


def charset_example(cfg):
    ramp = jp_ramp(cfg["charset"])
    n = len(ramp)
    dim = 1.0 if cfg["japanese"] else 0.35
    chars = "".join(fg((np.array([255, 170, 90]) * (0.25 + 0.75 * i / max(1, n - 1)) * dim)) + ch
                    for i, ch in enumerate(ramp) if i > 0)
    return [chars + RESET + ("" if cfg["japanese"] else fg((120, 120, 120)) + "  (japanese is off)" + RESET)]


def build_rows(cfg, glow_px):
    dens = nearest_idx(DENSITY_SIZES, cfg["font_size"]) + 1
    rows = [
        (["1) density     %d / 10  (%d px)" % (dens, cfg["font_size"]), "   more = smaller glyphs, more detail"],
         density_example(cfg)),
        (["2) height      " + ("auto" if not cfg["height"] else f"{cfg['height']} px")], height_example(cfg)),
        (["3) brightness  %d%%" % round(cfg["brightness"] * 100), "   100% = normal"], brightness_example(cfg)),
        (["4) glow        " + ("off" if cfg["glow"] <= 0 else f"{cfg['glow']:.1f}"), "   0 = off"],
         glow_example(cfg, glow_px)),
        (["5) black       %d" % cfg["black_cutoff"], "   darker than this stays black"], black_example(cfg)),
        (["6) frame       " + ("on (title bar)" if cfg["frame"] else "off (borderless)")], frame_example(cfg)),
        (["7) ontop       " + ("on" if cfg["ontop"] else "off")], ontop_example(cfg)),
        (["8) intro       " + ("on" if cfg["intro"] else "off")], intro_example(cfg)),
        (["9) japanese    " + ("on" if cfg["japanese"] else "off")], japanese_example(cfg)),
        (["10) charset    " + cfg["charset"]], charset_example(cfg)),
    ]
    return rows


def show(cfg):
    if not STATE["preview"]:
        show_plain(cfg)
        return
    cols = shutil.get_terminal_size((120, 40)).columns
    glow_px = 2 if cols >= 104 else 1
    rows = build_rows(cfg, glow_px)
    left_w = 40
    widest = max(visible_len(line) for _, right in rows for line in right)
    side_by_side = cols >= left_w + widest + 2
    out = []
    if sys.stdout.isatty():
        out.append("\x1b[2J\x1b[H")
    out.append("  termvideo settings   (type 'help' for all commands)")
    out.append("")
    for left, right in rows:
        if side_by_side:
            for i in range(max(len(left), len(right))):
                l = ("  " + left[i]) if i < len(left) else ""
                r = right[i] if i < len(right) else ""
                out.append(l.ljust(left_w) + r)
        else:                                   # narrow terminal: example under the setting
            out.extend("  " + l for l in left[:1])
            out.extend("      " + r for r in right)
    out.append("")
    print("\n".join(out))


def show_plain(cfg):
    dens = nearest_idx(DENSITY_SIZES, cfg["font_size"]) + 1
    height = "auto" if not cfg["height"] else f"{cfg['height']} px"
    glow = "off" if cfg["glow"] <= 0 else f"{cfg['glow']:.1f}"
    print()
    print("  Current settings")
    print("  ----------------")
    print(f"  1) density     {dens:>2} / 10   (glyph size {cfg['font_size']} px)")
    print(f"  2) height      {height}")
    print(f"  3) brightness  {int(round(cfg['brightness'] * 100))}%")
    print(f"  4) glow        {glow}")
    print(f"  5) black       {cfg['black_cutoff']}      (darker than this stays pure black)")
    print(f"  6) frame       {'on (title bar)' if cfg['frame'] else 'off (borderless window)'}")
    print(f"  7) ontop       {'on (above all windows)' if cfg['ontop'] else 'off'}")
    print(f"  8) intro       {'on (smooth appearance)' if cfg['intro'] else 'off'}")
    print(f"  9) japanese    {'on' if cfg['japanese'] else 'off'}")
    print(f" 10) charset     {cfg['charset']}  (kanji / katakana / hiragana / mix)")
    print()


# ----------------------------------------------------------------------------
# Parsing and commands
# ----------------------------------------------------------------------------

def parse_density(text):
    n = int(text)
    if not 1 <= n <= 10:
        raise ValueError("density must be between 1 and 10")
    return {"font_size": DENSITY_SIZES[n - 1]}


def parse_height(text):
    if text.lower() in ("auto", "0"):
        return {"height": 0}
    n = int(text)
    if not 200 <= n <= 2160:
        raise ValueError("height must be between 200 and 2160 (or 0 / auto)")
    return {"height": n}


def parse_brightness(text):
    n = float(text.rstrip("%"))
    if not 10 <= n <= 300:
        raise ValueError("brightness must be between 10 and 300 (percent)")
    return {"brightness": round(n / 100, 2)}


def parse_glow(text):
    g = float(text)
    if not 0 <= g <= 3:
        raise ValueError("glow must be between 0 and 3")
    return {"glow": round(g, 2)}


def parse_black(text):
    n = int(text)
    if not 0 <= n <= 100:
        raise ValueError("black cutoff must be between 0 and 100")
    return {"black_cutoff": n}


def parse_charset(text):
    v = text.lower().strip()
    aliases = {"kana": "katakana", "jp": "kanji", "japanese": "kanji", "hieroglyphs": "kanji"}
    v = aliases.get(v, v)
    if v not in JP_KINDS:
        raise ValueError("charset must be kanji, katakana, hiragana or mix")
    return {"charset": v}


def onoff(key):
    def parse(text):
        v = text.lower()
        if v in ("on", "1", "yes", "y", "true"):
            return {key: 1}
        if v in ("off", "0", "no", "n", "false"):
            return {key: 0}
        raise ValueError(f"{key} must be on or off")
    return parse


SETTINGS = {
    "1": ("density", parse_density, "Density 1-10: "),
    "2": ("height", parse_height, "Window height in px (or auto): "),
    "3": ("brightness", parse_brightness, "Brightness in percent (100 = normal): "),
    "4": ("glow", parse_glow, "Glow strength 0-3 (0 = off): "),
    "5": ("black", parse_black, "Black cutoff 0-100 (higher = more black): "),
    "6": ("frame", onoff("frame"), "Title bar on or off: "),
    "7": ("ontop", onoff("ontop"), "Always on top, on or off: "),
    "8": ("intro", onoff("intro"), "Appearance animation, on or off: "),
    "9": ("japanese", onoff("japanese"), "Japanese characters, on or off: "),
    "10": ("charset", parse_charset, "Characters (kanji, katakana, hiragana, mix): "),
}
NAMES = {name: key for key, (name, _, _) in SETTINGS.items()}
NAMES["titlebar"] = "6"
NAMES["top"] = "7"
NAMES["animation"] = "8"
NAMES["jp"] = "9"
NAMES["kind"] = "10"


def apply_change(key, raw):
    name, parser, _ = SETTINGS[key]
    try:
        change = parser(raw.strip())
    except ValueError as e:
        msg = str(e)
        if msg.startswith("could not convert") or msg.startswith("invalid literal"):
            msg = f"'{raw}' is not a valid number"
        print(f"  Error: {msg}")
        return False
    cfg = get_cfg()
    cfg.update(change)
    save_settings(cfg)
    return True


def start_player(path, state):
    path = path.strip().strip('"').strip("'")
    if not path:
        print("  Error: no file given. Example:  play C:\\videos\\clip.mp4")
        return
    if not os.path.isfile(path):
        print(f"  Error: file not found: {path}")
        return
    if state.get("proc") and state["proc"].poll() is None:
        state["proc"].terminate()
    exe = sys.executable
    if os.name == "nt":
        pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")   # no extra console window
        if os.path.isfile(pyw):
            exe = pyw
    cmd = [exe, PLAYER, path, "--window", "--loop"]
    if shutil.which("ffplay"):
        cmd.append("--audio")
    state["proc"] = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print("  Player started. Change settings here and watch the window update.")


def run_export(arg):
    try:
        tokens = [t.strip('"').strip("'") for t in shlex.split(arg, posix=False)]
    except ValueError:
        tokens = [arg.strip().strip('"')]
    if not tokens:
        tokens = [input("  Video file to convert (drag it here): ").strip().strip('"')]
    src = tokens[0]
    if not src or not os.path.isfile(src):
        print(f"  Error: file not found: {src}")
        return
    base, _ = os.path.splitext(src)
    out = tokens[1] if len(tokens) > 1 else base + "_ascii.mp4"
    print("  Using the current settings (change them first if you want a different look).")
    result = subprocess.run([sys.executable, PLAYER, src, "--export", out])
    if result.returncode != 0:
        print("  Export failed - see the message above.")


def stop_player(state):
    proc = state.get("proc")
    if proc and proc.poll() is None:
        proc.terminate()
        print("  Player closed.")
    else:
        print("  No player is running from this program.")


def main():
    enable_ansi_on_windows()
    show(get_cfg())
    while True:
        try:
            line = input("settings> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not line:
            continue
        parts = line.split(None, 1)
        cmd = parts[0].lower()
        arg = parts[1] if len(parts) > 1 else ""

        if cmd in ("quit", "exit", "q"):
            break
        if cmd in ("help", "?", "h"):
            print(HELP)
        elif cmd in ("show", "s", "list", "ls"):
            show(get_cfg())
        elif cmd == "preview":
            if arg.lower() in ("on", "off"):
                STATE["preview"] = arg.lower() == "on"
                show(get_cfg())
            else:
                print("  Usage: preview on   or   preview off")
        elif cmd in ("reset", "r"):
            save_settings(dict(DEFAULTS))
            show(get_cfg())
            print("  Settings reset to defaults.")
        elif cmd in ("play", "p"):
            start_player(arg or input("  Video file (drag it here): "), STATE)
        elif cmd in ("export", "convert", "e"):
            run_export(arg)
        elif cmd in ("stop", "x"):
            stop_player(STATE)
        elif cmd in SETTINGS or cmd in NAMES:
            key = cmd if cmd in SETTINGS else NAMES[cmd]
            raw = arg or input("  " + SETTINGS[key][2])
            if apply_change(key, raw):
                show(get_cfg())                      # the examples update right away
                print("  Saved - a running player window updates within a second.")
                if key in ("9", "10") and get_cfg()["japanese"] and not japanese_font_found():
                    print("  Warning: no Japanese font found on this computer - the player will "
                          "fall back to ASCII.")
        else:
            print(f"  Unknown command: {cmd}   (type 'help')")


if __name__ == "__main__":
    main()
