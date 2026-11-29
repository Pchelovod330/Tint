"""
Цветофильтр для всего экрана (Windows) через Magnification API.
Пресеты с настраиваемыми параметрами, консольное меню.
Эффект живёт, пока скрипт запущен. Закрыл скрипт - экран вернулся в норму.
"""
import ctypes
import sys
from ctypes import wintypes

if sys.platform != "win32":
    sys.exit("Этот скрипт работает только на Windows.")


# ---------- Magnification API ----------
class MAGCOLOREFFECT(ctypes.Structure):
    # float[5][5] в памяти = 25 float подряд, по строкам
    _fields_ = [("transform", ctypes.c_float * 25)]


_mag = ctypes.WinDLL("Magnification.dll")
_mag.MagInitialize.restype = wintypes.BOOL
_mag.MagUninitialize.restype = wintypes.BOOL
_mag.MagSetFullscreenColorEffect.argtypes = [ctypes.POINTER(MAGCOLOREFFECT)]
_mag.MagSetFullscreenColorEffect.restype = wintypes.BOOL


def init():
    if not _mag.MagInitialize():
        raise ctypes.WinError()


def shutdown():
    _mag.MagUninitialize()


def apply_matrix(m):
    """m - матрица 5x5. Строки = входные каналы R,G,B,A,1;
    столбцы = выходные каналы R,G,B,A,сдвиг."""
    flat = [float(m[r][c]) for r in range(5) for c in range(5)]
    effect = MAGCOLOREFFECT()
    effect.transform = (ctypes.c_float * 25)(*flat)
    if not _mag.MagSetFullscreenColorEffect(ctypes.byref(effect)):
        raise ctypes.WinError()


# ---------- Матричная математика ----------
LUMA = (0.299, 0.587, 0.114)  # вклад R, G, B в яркость


def identity():
    return [[1.0 if r == c else 0.0 for c in range(5)] for r in range(5)]


def matmul(a, b):
    """Сначала применяется a, потом b (из-за строчной записи цвета)."""
    return [[sum(a[r][k] * b[k][c] for k in range(5)) for c in range(5)] for r in range(5)]


def lerp(a, b, t):
    """Плавный переход от матрицы a (t=0) к матрице b (t=1)."""
    return [[(1 - t) * a[r][c] + t * b[r][c] for c in range(5)] for r in range(5)]


def channel_saturation(gr, gg, gb):
    """Своя насыщенность для каждого выходного канала.
    Для канала с gain g: выход = яркость + g * (канал - яркость).
    g=1 - как есть, g=0 - серый, g>1 - усиленный цвет.
    Серые и белые пиксели не меняются при любых g."""
    gains = (gr, gg, gb)
    m = identity()
    for i in range(3):
        for j in range(3):
            m[i][j] = (1 - gains[j]) * LUMA[i] + (gains[j] if i == j else 0.0)
    return m


def saturation(s):
    """s=1 - как есть, s=0 - чёрно-белое, s>1 - перенасыщенное."""
    return channel_saturation(s, s, s)


def remove_blue(amount):
    """amount=1: синий не даёт вклада нигде. Чисто синее становится чёрным,
    белое остаётся белым. Синий канал строится только из красного и зелёного."""
    w = LUMA[0] + LUMA[1]
    m = identity()
    m[0][2] = amount * LUMA[0] / w
    m[1][2] = amount * LUMA[1] / w
    m[2][2] = 1 - amount
    return m


def invert():
    m = identity()
    for i in range(3):
        m[i][i] = -1.0
    m[4][0] = m[4][1] = m[4][2] = 1.0
    return m


SEPIA = [
    [0.393, 0.349, 0.272, 0, 0],
    [0.769, 0.686, 0.534, 0, 0],
    [0.189, 0.168, 0.131, 0, 0],
    [0, 0, 0, 1, 0],
    [0, 0, 0, 0, 1],
]


def one_color(channel, boost, rest_sat):
    """Один канал (0=R, 1=G, 2=B) усилен в boost раз, остальное с насыщенностью rest_sat."""
    gains = [rest_sat] * 3
    gains[channel] = boost
    return channel_saturation(*gains)


# ---------- Пресеты ----------
# Параметр: (ключ, подпись, значение по умолчанию в %, минимум, максимум)
SAT = ("sat", "Насыщенность", 100, 0, 300)

PRESETS = [
    ("Обычный (выключить фильтр)", [],
     lambda p: identity()),
    ("Чёрно-белый", [],
     lambda p: saturation(0.0)),
    ("Насыщенность", [("sat", "Насыщенность", 40, 0, 300)],
     lambda p: saturation(p["sat"] / 100)),
    ("Без синего", [("blue", "Насколько убрать синий", 100, 0, 100), SAT],
     lambda p: matmul(remove_blue(p["blue"] / 100), saturation(p["sat"] / 100))),
    ("Сломанный монитор", [("blue", "Насколько убрать синий", 100, 0, 100),
                           ("sat", "Насыщенность", 40, 0, 300)],
     lambda p: matmul(remove_blue(p["blue"] / 100), saturation(p["sat"] / 100))),
    ("Только красный", [("boost", "Сила выделения", 300, 100, 1000),
                        ("rest", "Насыщенность остального", 0, 0, 100)],
     lambda p: one_color(0, p["boost"] / 100, p["rest"] / 100)),
    ("Только зелёный", [("boost", "Сила выделения", 300, 100, 1000),
                        ("rest", "Насыщенность остального", 0, 0, 100)],
     lambda p: one_color(1, p["boost"] / 100, p["rest"] / 100)),
    ("Только синий", [("boost", "Сила выделения", 300, 100, 1000),
                      ("rest", "Насыщенность остального", 0, 0, 100)],
     lambda p: one_color(2, p["boost"] / 100, p["rest"] / 100)),
    ("Сепия", [("amount", "Сила", 100, 0, 100)],
     lambda p: lerp(identity(), SEPIA, p["amount"] / 100)),
    ("Инверсия", [],
     lambda p: invert()),
]

# Последние введённые значения, чтобы не вводить заново
_last = {}


def ask_params(preset_name, params):
    values = {}
    for key, label, default, lo, hi in params:
        default = _last.get((preset_name, key), default)
        raw = input(f"  {label} {lo}-{hi}% [Enter = {default:g}]: ").strip().replace(",", ".")
        try:
            value = float(raw) if raw else default
        except ValueError:
            print("  Не число, оставляю", f"{default:g}")
            value = default
        value = max(lo, min(hi, value))
        _last[(preset_name, key)] = value
        values[key] = value
    return values


def main():
    init()
    try:
        while True:
            print("\n=== Цветофильтр ===")
            for i, (name, _, _) in enumerate(PRESETS, 1):
                print(f"  {i}. {name}")
            print("  q. Выход")
            choice = input("> ").strip().lower()

            if choice == "q":
                break
            if choice.isdigit() and 1 <= int(choice) <= len(PRESETS):
                name, params, build = PRESETS[int(choice) - 1]
                values = ask_params(name, params)
                apply_matrix(build(values))
                print("Применено:", name)
            else:
                print("Не понял, попробуй ещё раз.")
    except (KeyboardInterrupt, EOFError):
        pass
    finally:
        shutdown()  # возвращает нормальные цвета
        print("Фильтр выключен.")


if __name__ == "__main__":
    main()
