#!/usr/bin/env python3
"""termvideo — play any video/gif in the terminal in color.

Default mode: every cell is a real character (picked by pixel brightness,
dark -> light) painted in the pixel's own color on a black background.
--blocks mode: "▀" half-blocks, two pixels per cell (smoother, not text-like).

Usage:
    python termvideo.py video.mp4
    python termvideo.py anim.gif --loop
    python termvideo.py video.mp4 --audio --fps 24
    python termvideo.py video.mp4 --width 100
    python termvideo.py video.mp4 --blocks
    python termvideo.py video.mp4 --chars " .:-=+*#%@"
    python termvideo.py video.mp4 --window            (pygame window with glow)
    python termvideo.py video.mp4 --window --font-size 6 --glow 1.2 --brightness 1.3

Window controls (borderless window): drag with the left mouse button to move,
drag an edge or a corner to resize (also: mouse wheel, + / -), T always on top,
SPACE pause, F / F11 fullscreen, ESC / Q quit.
Use --frame (or  frame on  in settings.py) to get a normal title bar back.

Export:  python termvideo.py video.mp4 --export out.mp4   (uses the saved settings)

Window-mode settings (density, window height, brightness, glow) live in
termvideo_settings.json. Edit them with the separate program  settings.py  -
a running window picks the changes up within a second.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time


def _fatal(msg):
    """pythonw has no console: show the problem in a message box instead of dying silently."""
    try:
        if sys.stderr is not None:
            print(msg, file=sys.stderr)
        elif os.name == "nt":
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, str(msg)[-1500:], "termvideo", 0x10)
    finally:
        sys.exit(1)


try:
    import cv2
    import numpy as np
except Exception as _e:
    _fatal("termvideo needs OpenCV and NumPy.\nRun:  py -m pip install -r requirements.txt\n\n" + repr(_e))


def enable_ansi_on_windows():
    """Turn on ANSI/VT escape sequence support in the Windows console."""
    if os.name != "nt":
        return
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        for handle_id in (-11, -12):  # stdout, stderr
            handle = kernel32.GetStdHandle(handle_id)
            mode = ctypes.c_ulong()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                kernel32.SetConsoleMode(handle, mode.value | 0x0004)
    except Exception:
        os.system("")  # old trick, also enables VT mode


# Pre-built escape strings for every 0..255 value (much faster than formatting per cell)
FG = [f"\x1b[38;2;{i}" for i in range(256)]
BG = [f"\x1b[48;2;{i}" for i in range(256)]
NUM = [f";{i}" for i in range(256)]


def frame_to_ansi(frame_rgb: np.ndarray) -> bytes:
    """frame_rgb: (H, W, 3) uint8, H must be even. Returns ANSI string for H/2 rows."""
    h, w, _ = frame_rgb.shape
    top = frame_rgb[0::2]
    bot = frame_rgb[1::2]
    lines = []
    for y in range(h // 2):
        t = top[y].tolist()
        b = bot[y].tolist()
        parts = []
        prev_t = prev_b = None
        for x in range(w):
            tr = t[x]
            br = b[x]
            s = ""
            if tr != prev_t:
                s += FG[tr[0]] + NUM[tr[1]] + NUM[tr[2]] + "m"
                prev_t = tr
            if br != prev_b:
                s += BG[br[0]] + NUM[br[1]] + NUM[br[2]] + "m"
                prev_b = br
            parts.append(s + "▀")
        lines.append("".join(parts))
    return ("\x1b[H" + "\x1b[0m\r\n".join(lines) + "\x1b[0m").encode("utf-8")


DEFAULT_RAMP = " .'`,:;-~+=*i1tfLCG08#%@"


def make_lut(ramp: str) -> np.ndarray:
    """gray 0..255 -> index into ramp"""
    idx = (np.arange(256) / 255.0 * (len(ramp) - 1)).round().astype(np.int32)
    return idx


def frame_to_ascii(frame_rgb: np.ndarray, ramp: str, lut: np.ndarray, boost: float,
                   cutoff: int = 0) -> bytes:
    """One character per pixel: glyph = brightness, color = pixel color (brightened)."""
    h, w, _ = frame_rgb.shape
    f = frame_rgb.astype(np.float32)
    gray = (0.299 * f[..., 0] + 0.587 * f[..., 1] + 0.114 * f[..., 2]).astype(np.uint8)
    glyph_idx = lut[gray]
    glyph_idx[f.max(axis=2) <= cutoff] = 0          # (near-)black stays empty
    # make colors bright so they stay readable on black: scale so the max channel -> 255
    mx = np.maximum(f.max(axis=2, keepdims=True), 1.0)
    col = np.clip(f * (255.0 / mx) ** boost + 0, 0, 255).astype(np.uint8)
    glyph_l = glyph_idx.tolist()
    col_l = col.tolist()
    lines = []
    for y in range(h):
        gr = glyph_l[y]
        cr = col_l[y]
        parts = []
        prev = None
        for x in range(w):
            g = gr[x]
            if g == 0:                  # background: just a space, no color needed
                parts.append(" ")
                continue
            c = cr[x]
            if c != prev:
                parts.append(FG[c[0]] + NUM[c[1]] + NUM[c[2]] + "m" + ramp[g])
                prev = c
            else:
                parts.append(ramp[g])
        lines.append("".join(parts))
    return ("\x1b[H\x1b[0m" + "\x1b[0m\r\n".join(lines) + "\x1b[0m").encode("utf-8")


def fit_size_ascii(src_w, src_h, max_cols, max_rows, force_width=None):
    """One cell = one sample; a terminal cell is ~2x taller than wide."""
    if force_width:
        cols = force_width
        rows = max(1, int(round(cols * src_h / src_w * 0.5)))
        return cols, rows
    scale = min(max_cols / src_w, max_rows / (src_h * 0.5))
    return max(2, int(src_w * scale)), max(1, int(src_h * 0.5 * scale))


def fit_size(src_w, src_h, max_cols, max_rows, force_width=None):
    """Pick output pixel size. One cell = 1 px wide, 2 px tall."""
    if force_width:
        cols = force_width
        px_h = int(round(cols * src_h / src_w))
        rows = max(1, px_h // 2)
        return cols, rows * 2
    max_px_h = max_rows * 2
    scale = min(max_cols / src_w, max_px_h / src_h)
    cols = max(2, int(src_w * scale))
    px_h = max(2, int(src_h * scale))
    px_h -= px_h % 2
    return cols, px_h


def start_audio(path):
    if shutil.which("ffplay") is None:
        print("ffplay not found (install ffmpeg) — playing without sound", file=sys.stderr)
        return None
    extra = {"creationflags": 0x08000000} if os.name == "nt" else {}   # CREATE_NO_WINDOW
    return subprocess.Popen(
        ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", path],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        **extra,
    )


def play(args):
    cap = cv2.VideoCapture(args.path)
    if not cap.isOpened():
        sys.exit(f"Cannot open: {args.path}")

    src_fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    if src_fps <= 1 or src_fps > 240:
        src_fps = 30.0
    fps = args.fps or src_fps
    src_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    src_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

    term = shutil.get_terminal_size((120, 40))
    if args.blocks:
        cols, px_h = fit_size(src_w, src_h, term.columns, term.lines - 1, args.width)
    else:
        cols, px_h = fit_size_ascii(src_w, src_h, term.columns, term.lines - 1, args.width)
    ramp = args.chars
    lut = make_lut(ramp)
    cutoff = args.black_cutoff if args.black_cutoff is not None else \
        load_settings().get("black_cutoff", DEFAULTS["black_cutoff"])
    out = sys.stdout.buffer

    enable_ansi_on_windows()
    out.write(b"\x1b[?1049h\x1b[?25l\x1b[2J")  # alt screen, hide cursor, clear
    out.flush()

    audio = None
    try:
        while True:
            if args.audio:
                audio = start_audio(args.path)
            start = time.perf_counter()
            frame_idx = 0          # frames read from the file
            shown = 0
            dropped = 0
            while True:
                ok, frame = cap.read()
                if not ok:
                    break
                # where should we be on the clock right now?
                due = frame_idx / src_fps
                now = time.perf_counter() - start
                frame_idx += 1
                # only show frames at the target fps
                if shown / fps > due + 1e-9 and fps < src_fps:
                    continue
                if now - due > 0.1:        # we're late — drop the frame
                    dropped += 1
                    continue
                small = cv2.resize(frame, (cols, px_h), interpolation=cv2.INTER_AREA)
                rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
                if args.blocks:
                    out.write(frame_to_ansi(rgb))
                else:
                    out.write(frame_to_ascii(rgb, ramp, lut, args.boost, cutoff))
                out.flush()
                shown += 1
                delay = due - (time.perf_counter() - start)
                if delay > 0:
                    time.sleep(delay)
            if audio:
                audio.terminate()
            if not args.loop:
                break
            cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
    except KeyboardInterrupt:
        pass
    finally:
        if audio:
            audio.terminate()
        out.write(b"\x1b[0m\x1b[?25h\x1b[?1049l")  # reset, show cursor, leave alt screen
        out.flush()
        cap.release()


# ----------------------------------------------------------------------------
# Window mode (pygame): tiny colored glyphs + glow, like the "ASCII art" demos
# ----------------------------------------------------------------------------

def compose_text_image(gi, col, atlas):
    """gi: (rows, cols) glyph indexes, col: (rows, cols, 3) uint8 colors,
    atlas: (n_chars, ch, cw) uint8 glyph coverage (0..255).
    Returns (rows*ch, cols*cw, 3) uint8 image."""
    rows, cols = gi.shape
    n, ch, cw = atlas.shape
    mask = atlas[gi]                                            # (rows, cols, ch, cw)
    img = (mask[..., None].astype(np.uint16) * col[:, :, None, None, :]) // 255
    img = img.astype(np.uint8).transpose(0, 2, 1, 3, 4)          # (rows, ch, cols, cw, 3)
    return np.ascontiguousarray(img.reshape(rows * ch, cols * cw, 3))


def add_glow(img, strength):
    """Cheap bloom: blur a downscaled copy and add it back."""
    if strength <= 0:
        return img
    h, w = img.shape[:2]
    small = cv2.resize(img, (max(1, w // 4), max(1, h // 4)), interpolation=cv2.INTER_AREA)
    small = cv2.GaussianBlur(small, (0, 0), 2.0)
    big = cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR)
    return cv2.addWeighted(img, 1.0, big, float(strength), 0)


SETTINGS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "termvideo_settings.json")
DENSITY_SIZES = [18, 15, 13, 11, 10, 9, 8, 7, 6, 5]    # glyph size in px: density 1 = sparse ... 10 = dense
DEFAULTS = {"font_size": 8, "brightness": 1.0, "glow": 0.8, "height": 0,   # height 0 = auto
            "black_cutoff": 16,      # pixels this dark (0-255) or darker stay empty / pure black
            "frame": 0,              # window mode: 1 = normal title bar, 0 = borderless
            "ontop": 0,              # window mode: 1 = always on top of other windows
            "intro": 1,              # window mode: 1 = smooth appearance animation
            "japanese": 0,           # window mode / export: 1 = draw with Japanese characters
            "charset": "kanji"}      # which kind when japanese is on: kanji | katakana | hiragana | mix


def load_settings():
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_settings(d):
    try:
        with open(SETTINGS_FILE, "w", encoding="utf-8") as fh:
            json.dump(d, fh, indent=2)
    except Exception:
        pass


def nearest_idx(values, v):
    return min(range(len(values)), key=lambda i: abs(values[i] - v))


def build_atlas(pygame, ramp, font_size):
    """Render every ramp character to a small coverage bitmap."""
    names = "consolas,couriernew,dejavusansmono,liberationmono,monospace"
    font = pygame.font.SysFont(names, font_size)
    cw, ch = font.size("M")
    atlas = np.zeros((len(ramp), ch, cw), dtype=np.uint8)
    for i, c in enumerate(ramp):
        if c == " ":
            continue
        glyph = font.render(c, True, (255, 255, 255))
        # draw on an opaque black surface so brightness == glyph coverage
        canvas = pygame.Surface((cw, ch))
        canvas.fill((0, 0, 0))
        canvas.blit(glyph, (0, 0))
        arr = pygame.surfarray.array3d(canvas).max(axis=2).T    # (ch, cw)
        atlas[i] = arr
    if atlas.max() == 0:
        sys.exit("Could not render the font (all glyphs empty). Try --font-size 10")
    return atlas, cw, ch


JP_KINDS = ("kanji", "katakana", "hiragana", "mix")
CHARSETS = ("ascii",) + JP_KINDS
JP_FONTS = ("msgothic,meiryo,yugothic,msmincho,yumin,notosansmonocjkjp,notosanscjkjp,notosansjp,"
            "takaoexgothic,ipagothic,ipaexgothic,hiraginokakugothicpro")
JP_POOLS = {
    "katakana": "アイウエオカキクケコサシスセソタチツテトナニヌネノハヒフヘホマミムメモヤユヨラリルレロワヲン"
                "ガギグゲゴザジズゼゾダヂヅデドバビブベボパピプペポー・ッャュョ",
    "hiragana": "あいうえおかきくけこさしすせそたちつてとなにぬねのはひふへほまみむめもやゆよらりるれろわをん"
                "がぎぐげござじずぜぞだぢづでどばびぶべぼぱぴぷぺぽ",
    "kanji": "一二三十人入八九力七丁又工口山川木月日火水土王大小中上下刀千子女円止手今夕心文方本田目白石立北出皿矢"
             "生用耳糸羽虫車金雨青雲音海草星風書魚森語読鳥電道馬魔鬱鑑驚龍難競護響騒纏麗籠贅讃霧離願",
}
JP_POOLS["mix"] = JP_POOLS["katakana"] + JP_POOLS["kanji"]
_JP_CACHE = {}


def jp_font_available(pygame):
    try:
        return pygame.font.match_font(JP_FONTS) is not None
    except Exception:
        return False


def build_jp_glyphs(pygame, charset, font_size, count=28):
    """Japanese glyph set: square cells; characters are picked and ordered by how much ink they
    have (measured from the real font), so the picture gets a smooth dark -> light gradient.
    Returns (atlas, cw, ch, ramp) or None when the font can't draw Japanese."""
    key = (charset, font_size)
    if key in _JP_CACHE:
        return _JP_CACHE[key]
    result = None
    try:
        size = max(6, int(round(font_size * 1.4)))        # full-width glyphs need more room
        font = pygame.font.SysFont(JP_FONTS, size)
        side = max(4, font.size("日")[0])
        cw = ch = side

        def cell(c):
            glyph = font.render(c, True, (255, 255, 255))
            canvas = pygame.Surface((cw, ch))
            canvas.fill((0, 0, 0))
            canvas.blit(glyph, ((cw - glyph.get_width()) // 2, (ch - glyph.get_height()) // 2))
            return pygame.surfarray.array3d(canvas).max(axis=2).T.astype(np.uint8)

        tofu = [cell("\uE000"), cell("\uFFFF")]           # what a missing glyph looks like
        cands = []
        for c in JP_POOLS[charset]:
            a = cell(c)
            if any(np.array_equal(a, t) for t in tofu):
                continue
            cov = float(a.mean()) / 255.0
            if cov > 0.01:
                cands.append((cov, c, a))
        if len(cands) >= 8:
            cands.sort(key=lambda x: x[0])
            picks = np.linspace(0, len(cands) - 1, min(count, len(cands))).round().astype(int)
            chosen, seen = [], set()
            for i in picks:
                if cands[i][1] not in seen:
                    seen.add(cands[i][1])
                    chosen.append(cands[i])
            ramp = " " + "".join(c for _, c, _ in chosen)
            atlas = np.zeros((len(ramp), ch, cw), dtype=np.uint8)
            for j, (_, _, a) in enumerate(chosen):
                atlas[j + 1] = a
            result = (atlas, cw, ch, ramp)
    except Exception as e:
        run_log(f"japanese glyphs failed: {e!r}")
    _JP_CACHE[key] = result
    return result


def effective_charset(cfg):
    """'ascii' unless the japanese switch is on."""
    return cfg["charset"] if cfg["japanese"] else "ascii"


def build_glyph_set(pygame, charset, font_size, ascii_ramp):
    """-> (atlas, cw, ch, ramp). Falls back to ASCII if the system has no Japanese font."""
    if charset != "ascii" and charset in JP_POOLS:
        res = build_jp_glyphs(pygame, charset, font_size)
        if res:
            return res
        run_log(f"charset '{charset}': no usable Japanese font found - using ASCII "
                "(Windows normally has MS Gothic / Meiryo)")
    atlas, cw, ch = build_atlas(pygame, ascii_ramp, font_size)
    return atlas, cw, ch, ascii_ramp


def num(v, lo, hi, default):
    try:
        return min(hi, max(lo, float(v)))
    except (TypeError, ValueError):
        return default


def resolve_cfg(args):
    """Settings: command line > settings file > defaults. Returns (cfg, wanted_height)."""
    saved = load_settings()

    def pick(cli, key):
        return cli if cli is not None else saved.get(key)

    cfg = {
        "font_size": int(num(pick(args.font_size, "font_size"), 3, 40, DEFAULTS["font_size"])),
        "brightness": num(pick(args.brightness, "brightness"), 0.1, 3.0, DEFAULTS["brightness"]),
        "glow": num(pick(args.glow, "glow"), 0.0, 3.0, DEFAULTS["glow"]),
        "black_cutoff": num(pick(args.black_cutoff, "black_cutoff"), 0, 100, DEFAULTS["black_cutoff"]),
        "frame": int(num(pick(args.frame, "frame"), 0, 1, DEFAULTS["frame"])),
        "japanese": int(num(pick(args.japanese, "japanese"), 0, 1, DEFAULTS["japanese"])),
        "charset": (lambda v: v if v in JP_KINDS else DEFAULTS["charset"])(
            str(pick(args.charset, "charset") or DEFAULTS["charset"]).lower()),
        "ontop": int(num(pick(args.ontop, "ontop"), 0, 1, DEFAULTS["ontop"])),
        "intro": int(num(pick(args.intro, "intro"), 0, 1, DEFAULTS["intro"])),
    }
    if args.charset:                                  # --charset X on the command line decides by itself
        cfg["japanese"] = 0 if args.charset == "ascii" else 1
        if args.charset in JP_KINDS:
            cfg["charset"] = args.charset
    height = int(num(args.height if args.height else saved.get("height"), 0, 4320, 0))
    return cfg, height


def render_glyph_image(frame_bgr, cols, rows, atlas, lut, boost, glow, brightness, cutoff, reveal=None):
    """One video frame -> RGB image made of colored glyphs (used by window mode and export)."""
    small = cv2.resize(frame_bgr, (cols, rows), interpolation=cv2.INTER_AREA)
    rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
    f = rgb.astype(np.float32)
    gray = (0.299 * f[..., 0] + 0.587 * f[..., 1] + 0.114 * f[..., 2]).astype(np.uint8)
    gi = lut[gray]
    mx = np.maximum(f.max(axis=2, keepdims=True), 1.0)
    gi[mx[..., 0] <= cutoff] = 0                    # (near-)black stays pure black
    col = np.clip(f * (255.0 / mx) ** boost, 0, 255)
    if reveal is not None:                            # appearance animation: per-cell fade-in
        col = col * reveal[..., None]
    col = col.astype(np.uint8)
    img = add_glow(compose_text_image(gi, col, atlas), glow)
    if abs(brightness - 1.0) > 1e-3:
        img = cv2.convertScaleAbs(img, alpha=brightness)
    return img


RUN_LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "termvideo_last_run.log")
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff")


def run_log(msg, reset=False):
    """Tiny diagnostic log of the last window-mode run (why did it close?)."""
    try:
        with open(RUN_LOG, "w" if reset else "a", encoding="utf-8") as fh:
            fh.write(time.strftime("%H:%M:%S  ") + msg + "\n")
    except Exception:
        pass


IS_WIN = os.name == "nt"
EDGE = 10                      # px: grab zone at the window edges / corners
MIN_W, MIN_H = 160, 120


_USER32 = None


def _user32():
    global _USER32
    if _USER32 is not None:
        return _USER32
    import ctypes
    from ctypes import wintypes
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                               ctypes.c_int, ctypes.c_int, wintypes.UINT]
    u.SetWindowPos.restype = wintypes.BOOL
    u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    u.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    u.GetAsyncKeyState.argtypes = [ctypes.c_int]
    u.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    u.GetWindowLongW.restype = ctypes.c_long
    u.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
    u.SetWindowLongW.restype = ctypes.c_long
    u.SetLayeredWindowAttributes.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_ubyte, wintypes.DWORD]
    u.SetLayeredWindowAttributes.restype = wintypes.BOOL
    _USER32 = u
    return u


def win_hwnd(pygame):
    try:
        return pygame.display.get_wm_info()["window"]
    except Exception:
        return None


def win_cursor():
    from ctypes import wintypes, byref
    pt = wintypes.POINT()
    _user32().GetCursorPos(byref(pt))
    return pt.x, pt.y


def win_rect(hwnd):
    from ctypes import wintypes, byref
    r = wintypes.RECT()
    _user32().GetWindowRect(hwnd, byref(r))
    return r.left, r.top, r.right, r.bottom


def win_set_pos(hwnd, x, y, w, h, size=True):
    flags = 0x0004 | 0x0010                      # SWP_NOZORDER | SWP_NOACTIVATE
    if not size:
        flags |= 0x0001                          # SWP_NOSIZE
    _user32().SetWindowPos(hwnd, None, int(x), int(y), int(w), int(h), flags)


def win_lbutton_down():
    return bool(_user32().GetAsyncKeyState(0x01) & 0x8000)


def timer_resolution(on):
    """1 ms sleeps while dragging (Windows' default timer is ~15 ms)."""
    if not IS_WIN:
        return
    try:
        import ctypes
        (ctypes.windll.winmm.timeBeginPeriod if on else ctypes.windll.winmm.timeEndPeriod)(1)
    except Exception:
        pass


def clear_layered(pygame):
    """After the fade-in: drop the 'layered' window style (it makes moving the window slower)."""
    if not IS_WIN:
        return
    try:
        hwnd = win_hwnd(pygame)
        u = _user32()
        ex = u.GetWindowLongW(hwnd, -20)                      # GWL_EXSTYLE
        if ex & 0x00080000:                                   # WS_EX_LAYERED
            u.SetWindowLongW(hwnd, -20, ex & ~0x00080000)
    except Exception:
        pass


def hit_zone(cur, rect):
    """(left, top, right, bottom) edge flags for the cursor position inside the window rect."""
    x, y = cur
    l, t, r, b = rect
    return (x < l + EDGE, y < t + EDGE, x >= r - EDGE, y >= b - EDGE)


def set_cursor_for_zone(pygame, zone):
    try:
        left, top, right, bottom = zone
        if (left and top) or (right and bottom):
            c = pygame.SYSTEM_CURSOR_SIZENWSE
        elif (right and top) or (left and bottom):
            c = pygame.SYSTEM_CURSOR_SIZENESW
        elif left or right:
            c = pygame.SYSTEM_CURSOR_SIZEWE
        elif top or bottom:
            c = pygame.SYSTEM_CURSOR_SIZENS
        else:
            c = pygame.SYSTEM_CURSOR_ARROW
        pygame.mouse.set_system_cursor(c)
    except Exception:
        pass


def set_topmost(pygame, on):
    """Keep the window above all other windows (Windows)."""
    if not IS_WIN:
        return
    hwnd = win_hwnd(pygame)
    if hwnd:
        # HWND_TOPMOST = -1, HWND_NOTOPMOST = -2; SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
        import ctypes
        _user32().SetWindowPos(hwnd, ctypes.c_void_p(-1 if on else -2), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)


def set_window_opacity(pygame, value):
    """0.0 .. 1.0 through the Win32 layered-window API. Returns False if it can't be done.
    (Deliberately NOT pygame._sdl2.Window: its short-lived wrapper objects can leave a dangling
    pointer inside the SDL window and crash the process later.)"""
    if not IS_WIN:
        return False
    try:
        hwnd = win_hwnd(pygame)
        if not hwnd:
            return False
        u = _user32()
        ex = u.GetWindowLongW(hwnd, -20)                      # GWL_EXSTYLE
        if not ex & 0x00080000:                               # WS_EX_LAYERED
            u.SetWindowLongW(hwnd, -20, ex | 0x00080000)
        u.SetLayeredWindowAttributes(hwnd, 0, int(255 * max(0.0, min(1.0, value))), 2)   # LWA_ALPHA
        return True
    except Exception:
        return False


INTRO_SECONDS = 1.0
FADE_SECONDS = 0.4
_reveal_cache = {}


def reveal_alpha(rows, cols, p):
    """Per-cell visibility 0..1 for the appearance animation: grows from the center with noise."""
    th = _reveal_cache.get((rows, cols))
    if th is None:
        if len(_reveal_cache) > 8:
            _reveal_cache.clear()
        rng = np.random.default_rng(7)
        noise = rng.random((rows, cols)).astype(np.float32)
        yy, xx = np.mgrid[0:rows, 0:cols].astype(np.float32)
        d = np.hypot((yy - (rows - 1) / 2) / (rows / 2), (xx - (cols - 1) / 2) / (cols / 2)) / 1.4142
        th = (0.55 * d + 0.45 * noise).astype(np.float32)
        _reveal_cache[(rows, cols)] = th
    return np.clip((p * 1.5 - th) * 4.0, 0.0, 1.0)


def export_video(args):
    """Convert a video into a video made of colored glyphs, using the saved settings."""
    try:
        import pygame
    except ImportError:
        sys.exit("pygame is not installed. Run:  py -m pip install pygame")

    cap = cv2.VideoCapture(args.path)
    if not cap.isOpened():
        sys.exit(f"Cannot open: {args.path}")
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    if src_fps <= 1 or src_fps > 240:
        src_fps = 30.0
    out_fps = args.fps or src_fps
    step = max(1.0, src_fps / out_fps)
    src_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    src_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 0

    cfg, wanted_h = resolve_cfg(args)
    out_h = args.export_height or wanted_h or 1080
    pygame.font.init()                               # fonts only - no window is opened
    atlas, cw, ch, ramp = build_glyph_set(pygame, effective_charset(cfg), cfg["font_size"], args.chars)
    lut = make_lut(ramp)
    cols = max(2, int(out_h * src_w / src_h) // cw)
    rows = max(2, out_h // ch)
    width, height = cols * cw, rows * ch
    width += width % 2                               # video codecs want even sizes
    height += height % 2

    out_path = args.export
    ffmpeg = shutil.which("ffmpeg")
    proc = writer = None
    if ffmpeg:
        cmd = [ffmpeg, "-y", "-loglevel", "error",
               "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{width}x{height}", "-r", f"{out_fps:g}",
               "-i", "-", "-i", args.path,
               "-map", "0:v:0", "-map", "1:a:0?",
               "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
               "-c:a", "aac", "-shortest", "-movflags", "+faststart", out_path]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    else:
        print("ffmpeg not found - exporting WITHOUT sound (install it: winget install Gyan.FFmpeg)")
        writer = cv2.VideoWriter(out_path, cv2.VideoWriter_fourcc(*"mp4v"), out_fps, (width, height))
        if not writer.isOpened():
            sys.exit(f"Cannot write: {out_path}")

    print(f"Exporting {os.path.basename(args.path)} -> {out_path}")
    print(f"  {width}x{height}px, {cols}x{rows} glyphs, font {cfg['font_size']}px, {out_fps:g} fps")
    t0 = time.perf_counter()
    idx = 0
    next_keep = 0.0
    written = 0
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            if idx >= next_keep:
                next_keep += step
                img = render_glyph_image(frame, cols, rows, atlas, lut, args.boost,
                                         cfg["glow"], cfg["brightness"], cfg["black_cutoff"])
                if img.shape[1] != width or img.shape[0] != height:
                    img = np.pad(img, ((0, height - img.shape[0]), (0, width - img.shape[1]), (0, 0)))
                if proc:
                    proc.stdin.write(np.ascontiguousarray(img).tobytes())
                else:
                    writer.write(cv2.cvtColor(img, cv2.COLOR_RGB2BGR))
                written += 1
                if written % 10 == 0:
                    el = time.perf_counter() - t0
                    pct = f"{100 * idx / total:5.1f}%" if total else "  ...  "
                    eta = f"  ETA {el / idx * (total - idx):4.0f}s" if total and idx else ""
                    print(f"\r  frame {written}  {pct}  {written / el:5.1f} fps{eta}   ", end="", flush=True)
            idx += 1
    except (KeyboardInterrupt, BrokenPipeError):
        print("\n  Stopped.")
    finally:
        cap.release()
        if proc:
            try:
                proc.stdin.close()
            except Exception:
                pass
            proc.wait()
        if writer:
            writer.release()
    print(f"\n  Done: {out_path}  ({written} frames, {time.perf_counter() - t0:.0f}s)")


def play_window(args):
    try:
        import pygame
    except ImportError:
        sys.exit("pygame is not installed. Run:  py -m pip install pygame")

    run_log(f"start: {args.path}", reset=True)
    cap = cv2.VideoCapture(args.path)
    if not cap.isOpened():
        run_log("cannot open the file")
        sys.exit(f"Cannot open: {args.path}\n\nThe file does not exist or its codec is not supported.\n"
                 "Convert it:  ffmpeg -i input.mkv -c:v libx264 output.mp4")
    still_image = os.path.splitext(args.path)[1].lower() in IMAGE_EXTS
    still_frame = None
    if still_image:
        ok_img, still_frame = cap.read()
        if not ok_img:
            sys.exit(f"Cannot read the picture: {args.path}")
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    if src_fps <= 1 or src_fps > 240:
        src_fps = 30.0
    fps = args.fps or src_fps
    src_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    src_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

    run_log(f"opened {src_w}x{src_h} @ {src_fps:g} fps, frames={int(cap.get(cv2.CAP_PROP_FRAME_COUNT))}, "
            f"image={still_image}; pygame {getattr(pygame, 'ver', '?')}, opencv {cv2.__version__}")
    pygame.init()
    pygame.font.init()
    info = pygame.display.Info()
    desktop_w, desktop_h = info.current_w, info.current_h      # read BEFORE set_mode
    ramp = args.chars
    lut = make_lut(ramp)

    # ---- settings: command line > settings file > defaults ------------------
    cfg, wanted_h = resolve_cfg(args)
    applied_h = wanted_h                                        # 0 = auto

    def window_flags():
        return pygame.RESIZABLE if cfg["frame"] else (pygame.NOFRAME | pygame.RESIZABLE)

    def window_size_for(height):
        height = min(int(height), int(desktop_h * 0.95))
        width = int(height * src_w / src_h)
        if width > int(desktop_w * 0.95):
            width = int(desktop_w * 0.95)
            height = int(width * src_h / src_w)
        return max(width, 200), max(height, 200)

    def apply_topmost():
        set_topmost(pygame, bool(cfg["ontop"]))

    ascii_ramp = args.chars
    atlas, cw, ch, ramp = build_glyph_set(pygame, effective_charset(cfg), cfg["font_size"], ascii_ramp)
    lut = make_lut(ramp)
    layout_state = {}

    def layout(w, h):
        """Fit the video into a w x h window (centered, black bars if needed)."""
        scale = min(w / src_w, h / src_h)
        cols = max(2, int(src_w * scale) // cw)
        rows = max(2, int(src_h * scale) // ch)
        layout_state.update(cols=cols, rows=rows,
                            ox=(w - cols * cw) // 2, oy=(h - rows * ch) // 2)

    screen = pygame.display.set_mode(window_size_for(wanted_h or int(desktop_h * 0.85)),
                                     window_flags())
    windowed_size = screen.get_size()
    fullscreen = False
    layout(*windowed_size)
    pygame.display.set_caption(os.path.basename(args.path))
    apply_topmost()
    run_log(f"window {screen.get_size()}, frame={cfg['frame']}, ontop={cfg['ontop']}, intro={cfg['intro']}")
    window_created_t = time.perf_counter()
    intro = {"pending": bool(cfg["intro"]), "t0": None, "fade": False}
    if intro["pending"]:
        intro["fade"] = set_window_opacity(pygame, 0.0)      # invisible until the first frame

    def rebuild_glyphs():
        nonlocal atlas, cw, ch, ramp, lut
        atlas, cw, ch, ramp = build_glyph_set(pygame, effective_charset(cfg), cfg["font_size"], ascii_ramp)
        lut = make_lut(ramp)
        layout(*screen.get_size())
        run_log(f"glyph set: {effective_charset(cfg)}, font {cfg['font_size']}, cell {cw}x{ch}")

    def apply_height(height):
        nonlocal screen, windowed_size
        run_log(f"set_mode: height {height}, frame={cfg['frame']}")
        screen = pygame.display.set_mode(window_size_for(height or int(desktop_h * 0.85)),
                                         window_flags())
        windowed_size = screen.get_size()
        layout(*windowed_size)
        apply_topmost()

    def toggle_fullscreen():
        nonlocal screen, fullscreen
        fullscreen = not fullscreen
        run_log(f"fullscreen {'on' if fullscreen else 'off'}")
        if fullscreen:
            screen = pygame.display.set_mode((0, 0), pygame.FULLSCREEN)
        else:
            screen = pygame.display.set_mode(windowed_size, window_flags())
        layout(*screen.get_size())
        apply_topmost()

    # ---- live reload of the settings file (written by settings.py) ----------
    def mtime():
        try:
            return os.path.getmtime(SETTINGS_FILE)
        except OSError:
            return 0.0

    last_mtime = mtime()
    last_poll = time.perf_counter()

    def poll_settings():
        """Returns True when something visible changed."""
        nonlocal last_mtime, atlas, cw, ch, applied_h
        m = mtime()
        if m == last_mtime:
            return False
        last_mtime = m
        run_log("settings file changed -> reloading")
        new = load_settings()
        changed = False
        fs = int(num(new.get("font_size"), 3, 40, cfg["font_size"]))
        cs = str(new.get("charset") or cfg["charset"]).lower()
        if cs not in JP_KINDS:
            cs = cfg["charset"]
        jp = int(num(new.get("japanese"), 0, 1, cfg["japanese"]))
        if (fs, jp, cs if jp else "") != (cfg["font_size"], cfg["japanese"], cfg["charset"] if cfg["japanese"] else ""):
            cfg["font_size"], cfg["japanese"], cfg["charset"] = fs, jp, cs
            rebuild_glyphs()
            changed = True
        cfg["charset"] = cs
        for key, lo, hi in (("brightness", 0.1, 3.0), ("glow", 0.0, 3.0), ("black_cutoff", 0, 100)):
            v = num(new.get(key), lo, hi, cfg[key])
            if abs(v - cfg[key]) > 1e-9:
                cfg[key] = v
                changed = True
        ot = int(num(new.get("ontop"), 0, 1, cfg["ontop"]))
        if ot != cfg["ontop"]:
            cfg["ontop"] = ot
            apply_topmost()
        cfg["intro"] = int(num(new.get("intro"), 0, 1, cfg["intro"]))
        fr = int(num(new.get("frame"), 0, 1, cfg["frame"]))
        if fr != cfg["frame"]:
            cfg["frame"] = fr
            if not fullscreen:
                apply_height(screen.get_height())
            changed = True
        h = int(num(new.get("height"), 0, 4320, applied_h))
        if h != applied_h:
            applied_h = h
            if not fullscreen:
                apply_height(h)
            changed = True
        return changed

    def draw(frame):
        cols, rows = layout_state["cols"], layout_state["rows"]
        reveal = None
        if intro["pending"]:
            intro["pending"] = False
            intro["t0"] = time.perf_counter()
        if intro["t0"] is not None:
            el = time.perf_counter() - intro["t0"]
            p = min(1.0, el / INTRO_SECONDS)
            if p < 1.0:
                reveal = reveal_alpha(rows, cols, 1 - (1 - p) ** 3)          # ease-out
            if intro["fade"]:
                f = min(1.0, el / FADE_SECONDS)
                set_window_opacity(pygame, f * f * (3 - 2 * f))              # smoothstep fade
            if p >= 1.0:
                intro["t0"] = None
                run_log(f"intro finished (fade={intro['fade']})")
                if intro["fade"]:
                    set_window_opacity(pygame, 1.0)
                    clear_layered(pygame)
        img = render_glyph_image(frame, cols, rows, atlas, lut, args.boost,
                                 cfg["glow"], cfg["brightness"], cfg["black_cutoff"], reveal)
        surf = pygame.image.frombuffer(img.tobytes(), (cols * cw, rows * ch), "RGB")
        screen.fill((0, 0, 0))
        screen.blit(surf, (layout_state["ox"], layout_state["oy"]))
        pygame.display.flip()

    audio = None
    paused = False
    quit_flag = False
    last_frame = None
    passes = 0
    exit_reason = "unknown"
    first_drawn = False

    def run_drag(hwnd):
        """Move / resize the borderless window in a tight loop (video is paused meanwhile).
        Much smoother than doing it once per video frame."""
        nonlocal screen, windowed_size
        rect, cur = win_rect(hwnd), win_cursor()
        zone = hit_zone(cur, rect)
        resize = any(zone)
        l, t, r, b = rect
        last_paint = 0.0
        timer_resolution(True)
        try:
            while win_lbutton_down():
                cx, cy = win_cursor()
                dx, dy = cx - cur[0], cy - cur[1]
                if not resize:
                    win_set_pos(hwnd, l + dx, t + dy, r - l, b - t, size=False)
                else:
                    zl, zt, zr, zb = zone
                    nl = min(l + dx, r - MIN_W) if zl else l
                    nr = max(r + dx, l + MIN_W) if zr else r
                    nt = min(t + dy, b - MIN_H) if zt else t
                    nb = max(b + dy, t + MIN_H) if zb else b
                    win_set_pos(hwnd, nl, nt, nr - nl, nb - nt)
                    windowed_size = (nr - nl, nb - nt)
                    layout(*windowed_size)
                    if last_frame is not None and time.perf_counter() - last_paint > 0.06:
                        screen = pygame.display.get_surface()      # refresh while resizing
                        draw(last_frame)
                        last_paint = time.perf_counter()
                pygame.event.pump()
                time.sleep(0.004)
        finally:
            timer_resolution(False)
        if resize:
            screen = pygame.display.get_surface()
            layout(*windowed_size)
        try:
            pygame.event.clear(pygame.MOUSEMOTION)                 # drop the flood of queued moves
        except Exception:
            pass

    try:
        while not quit_flag:
            if args.audio:
                audio = start_audio(args.path)
            start = time.perf_counter()
            pause_started = 0.0
            frame_idx = 0
            shown = 0
            last_draw_t = time.perf_counter()
            if still_frame is not None:                  # a picture: show it and wait
                last_frame = still_frame
                paused = True
            while True:
                redraw = False
                motion_seen = False
                for ev in pygame.event.get():
                    if ev.type == pygame.QUIT:
                        quit_flag = True
                        exit_reason = "window closed (QUIT event)"
                    elif ev.type == pygame.VIDEORESIZE and not fullscreen:
                        if ev.w >= 50 and ev.h >= 50:     # ignore the 0x0 size of a minimized window
                            if pygame.version.vernum[0] < 2:
                                screen = pygame.display.set_mode((ev.w, ev.h), window_flags())
                            else:
                                screen = pygame.display.get_surface()
                            windowed_size = (ev.w, ev.h)
                            layout(ev.w, ev.h)
                            redraw = True
                    elif ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1 \
                            and IS_WIN and not fullscreen and not cfg["frame"]:
                        hwnd = win_hwnd(pygame)                 # borderless: move / resize by hand
                        if hwnd:
                            run_log("drag start")
                            run_drag(hwnd)
                            run_log("drag end")
                            redraw = True
                    elif ev.type == pygame.MOUSEMOTION:
                        motion_seen = True
                    elif ev.type == getattr(pygame, "MOUSEWHEEL", -1) and not fullscreen:
                        apply_height(max(200, int(screen.get_height() * (1.08 ** ev.y))))
                        redraw = True                           # mouse wheel resizes the window
                    elif ev.type == pygame.KEYDOWN:
                        k = ev.key
                        if k == pygame.K_ESCAPE:
                            if fullscreen:
                                toggle_fullscreen()
                                redraw = True
                            else:
                                quit_flag = True
                                exit_reason = "Esc key"
                        elif k == pygame.K_q:
                            quit_flag = True
                            exit_reason = "Q key"
                        elif k in (pygame.K_f, pygame.K_F11):
                            toggle_fullscreen()
                            redraw = True
                        elif k == pygame.K_t:
                            cfg["ontop"] = 0 if cfg["ontop"] else 1       # always on top (this session)
                            apply_topmost()
                        elif k in (getattr(pygame, "K_EQUALS", -1), getattr(pygame, "K_PLUS", -1),
                                   getattr(pygame, "K_KP_PLUS", -1)) and not fullscreen:
                            apply_height(int(screen.get_height() * 1.08))
                            redraw = True
                        elif k in (getattr(pygame, "K_MINUS", -1), getattr(pygame, "K_KP_MINUS", -1)) \
                                and not fullscreen:
                            apply_height(max(200, int(screen.get_height() / 1.08)))
                            redraw = True
                        elif k == pygame.K_SPACE and still_frame is None:
                            paused = not paused
                            if paused:
                                pause_started = time.perf_counter()
                            else:
                                start += time.perf_counter() - pause_started
                if quit_flag:
                    break
                if motion_seen and IS_WIN and not fullscreen and not cfg["frame"]:
                    hwnd = win_hwnd(pygame)                     # resize cursor near the edges
                    if hwnd:
                        set_cursor_for_zone(pygame, hit_zone(win_cursor(), win_rect(hwnd)))
                if intro["fade"] and intro["pending"] and time.perf_counter() - window_created_t > 2.0:
                    set_window_opacity(pygame, 1.0)             # no frame yet? never stay invisible
                    clear_layered(pygame)
                    intro["fade"] = False
                if time.perf_counter() - last_poll > 0.4:
                    last_poll = time.perf_counter()
                    if poll_settings():
                        redraw = True
                if still_frame is not None and (not first_drawn or intro["pending"] or intro["t0"] is not None):
                    redraw = True                               # first draw + intro animation
                if redraw and last_frame is not None:
                    draw(last_frame)
                    first_drawn = True
                if paused:
                    time.sleep(0.03)
                    continue

                ok, frame = cap.read()
                if not ok:
                    if frame_idx == 0 and passes == 0:
                        raise SystemExit("Could not read any frame from this file - its codec is "
                                         "probably not supported.\nConvert it:  "
                                         "ffmpeg -i input -c:v libx264 output.mp4")
                    exit_reason = exit_reason if exit_reason != "unknown" else "end of video"
                    break
                due = frame_idx / src_fps
                now = time.perf_counter() - start
                frame_idx += 1
                if shown / fps > due + 1e-9 and fps < src_fps:
                    continue
                # too slow to keep up? skip frames - but always show something every 0.25 s
                if now - due > 0.1 and time.perf_counter() - last_draw_t < 0.25:
                    continue

                last_frame = frame
                draw(frame)
                last_draw_t = time.perf_counter()
                first_drawn = True
                if shown == 0 and passes == 0:
                    run_log("first frame drawn")
                shown += 1
                delay = due - (time.perf_counter() - start)
                if delay > 0:
                    time.sleep(delay)
            if audio:
                audio.terminate()
            if not args.loop:
                break
            passes += 1
            cap.release()                                       # reopen: more reliable than seeking
            cap = cv2.VideoCapture(args.path)
            if not cap.isOpened():
                raise SystemExit(f"Cannot reopen: {args.path}")
    except KeyboardInterrupt:
        exit_reason = "Ctrl+C"
    except BaseException as e:
        exit_reason = f"error: {e!r}"
        raise
    finally:
        run_log("exit: " + exit_reason)
        if audio:
            audio.terminate()
        cap.release()
        pygame.quit()


CRASH_LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "termvideo_crash.log")
_crash_fh = None


def enable_crash_log():
    """If the process dies hard (native crash), Python writes where it happened into a file."""
    global _crash_fh
    try:
        import faulthandler
        _crash_fh = open(CRASH_LOG, "w")
        faulthandler.enable(_crash_fh, all_threads=True)
    except Exception:
        pass


def play_window_safe(args):
    """Under pythonw (no console) errors would vanish: show them in a message box + log file."""
    enable_crash_log()
    try:
        play_window(args)
    except KeyboardInterrupt:
        pass
    except BaseException as e:
        if sys.stderr is not None:
            raise
        import traceback
        msg = e.code if isinstance(e, SystemExit) and isinstance(e.code, str) else traceback.format_exc()
        if isinstance(e, SystemExit) and not isinstance(e.code, str):
            return
        run_log("ERROR: " + str(msg).strip().splitlines()[-1][:300])
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "termvideo_error.log"),
                      "w", encoding="utf-8") as fh:
                fh.write(msg)
        except Exception:
            pass
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, str(msg)[-1500:], "termvideo", 0x10)
        except Exception:
            pass


def main():
    p = argparse.ArgumentParser(description="Play video/gif in the terminal in color")
    p.add_argument("path", help="video or gif file")
    p.add_argument("--loop", action="store_true", help="repeat forever")
    p.add_argument("--audio", action="store_true", help="play sound via ffplay (needs ffmpeg)")
    p.add_argument("--fps", type=float, help="limit fps (lower = lighter for the terminal)")
    p.add_argument("--width", type=int, help="force width in columns")
    p.add_argument("--blocks", action="store_true", help="half-block mode instead of characters")
    p.add_argument("--chars", default=DEFAULT_RAMP,
                   help="characters from dark to light (default: a 21-char ramp)")
    p.add_argument("--black-cutoff", type=int,
                   help="pixels this dark (0-255) or darker stay empty instead of getting a symbol (default 16)")
    p.add_argument("--japanese", action="store_true", default=None,
                   help="window mode / export: draw with Japanese characters (kind: --charset)")
    p.add_argument("--charset", choices=CHARSETS, default=None,
                   help="window mode / export: ascii, kanji, katakana, hiragana or mix "
                        "(anything but ascii also turns the japanese switch on)")
    p.add_argument("--boost", type=float, default=0.6,
                   help="0 = keep real color brightness, 1 = max brightness colors (default 0.6)")
    p.add_argument("--window", action="store_true",
                   help="open a pygame window with small glyphs and glow instead of the terminal")
    p.add_argument("--font-size", type=int, help="window mode: glyph size (smaller = more detail)")
    p.add_argument("--glow", type=float, help="window mode: glow strength, 0 = off")
    p.add_argument("--brightness", type=float, help="window mode: brightness multiplier (1.0 = normal)")
    p.add_argument("--height", type=int, help="window mode: window height in pixels")
    p.add_argument("--frame", action="store_true", default=None,
                   help="window mode: show the normal title bar (default: borderless)")
    p.add_argument("--ontop", action="store_true", default=None,
                   help="window mode: keep the window above all other windows")
    p.add_argument("--intro", action=argparse.BooleanOptionalAction, default=None,
                   help="window mode: smooth appearance animation (--no-intro to disable)")
    p.add_argument("--export", metavar="OUT.mp4",
                   help="convert the video into a glyph video file instead of playing it "
                        "(uses the saved settings; needs pygame, ffmpeg recommended for sound)")
    p.add_argument("--export-height", type=int, help="export: output height in px (default 1080)")
    # never die silently under pythonw: report bad arguments in a message box, ignore extra files
    p.error = lambda msg: _fatal(f"Bad arguments: {msg}\nUsage: python termvideo.py FILE [options]")
    args, extra = p.parse_known_args()
    if args.export:
        export_video(args)
    elif args.window:
        play_window_safe(args)
    else:
        play(args)


if __name__ == "__main__":
    main()
