"""
Цветофильтр для всего экрана (Windows) через Magnification API.
Ядро: Magnification API, матрицы и пресеты. Используется интерфейсом (color_app.py).
"""
import ctypes
import math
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


def red_green(boost, rest_sat):
    """Цвет живёт только на оси красный-зелёный (разница R-G).
    Где R и G примерно равны (синее, белое, серое, жёлтое) картинка серая.
    boost - сила цвета, rest_sat - насыщенность всего остального."""
    m = channel_saturation(rest_sat, rest_sat, rest_sat)
    m[0][0] += boost   # выход R += boost * (R - G)
    m[1][0] -= boost
    m[0][1] -= boost   # выход G -= boost * (R - G)
    m[1][1] += boost
    return m


def channel_gain(r=1.0, g=1.0, b=1.0):
    """Умножает каждый канал на своё число."""
    m = identity()
    m[0][0], m[1][1], m[2][2] = r, g, b
    return m


def from_rows(rows):
    """3x3 в привычной записи 'выход = M * вход' -> наша матрица 5x5."""
    m = identity()
    for out in range(3):
        for inp in range(3):
            m[inp][out] = rows[out][inp]
    return m


# Симуляция дальтонизма (приближённые матрицы)
PROTANOPIA = from_rows([[0.567, 0.433, 0.0], [0.558, 0.442, 0.0], [0.0, 0.242, 0.758]])
DEUTERANOPIA = from_rows([[0.625, 0.375, 0.0], [0.7, 0.3, 0.0], [0.0, 0.3, 0.7]])
TRITANOPIA = from_rows([[0.95, 0.05, 0.0], [0.0, 0.433, 0.567], [0.0, 0.475, 0.525]])


def night(warm):
    """Тёплый ночной режим: убирает синий и немного зелёный."""
    return channel_gain(1.0, 1.0 - 0.35 * warm, 1.0 - 0.75 * warm)


def brightness_contrast(bright, contrast):
    """bright от -0.5 до 0.5, contrast от 0 до 2 (1 = без изменений)."""
    m = identity()
    for i in range(3):
        m[i][i] = contrast
        m[4][i] = bright + 0.5 * (1 - contrast)
    return m


def hue_rotate(deg):
    """Поворот всех оттенков по кругу."""
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    return from_rows([
        [0.213 + c * 0.787 - s * 0.213, 0.715 - c * 0.715 - s * 0.715, 0.072 - c * 0.072 + s * 0.928],
        [0.213 - c * 0.213 + s * 0.143, 0.715 + c * 0.285 + s * 0.140, 0.072 - c * 0.072 - s * 0.283],
        [0.213 - c * 0.213 - s * 0.787, 0.715 - c * 0.715 + s * 0.715, 0.072 + c * 0.928 + s * 0.072],
    ])


def tint(gains):
    """Чёрно-белое, окрашенное в один цвет (как старые мониторы)."""
    return matmul(saturation(0.0), channel_gain(*gains))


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
    ("Красный и зелёный", [("boost", "Сила цвета", 200, 100, 1000),
                           ("rest", "Насыщенность остального", 0, 0, 100)],
     lambda p: red_green(p["boost"] / 100, p["rest"] / 100)),
    ("Сепия", [("amount", "Сила", 100, 0, 100)],
     lambda p: lerp(identity(), SEPIA, p["amount"] / 100)),
    ("Инверсия", [],
     lambda p: invert()),
    ("Протанопия", [("amount", "Сила", 100, 0, 100)],
     lambda p: lerp(identity(), PROTANOPIA, p["amount"] / 100)),
    ("Дейтеранопия", [("amount", "Сила", 100, 0, 100)],
     lambda p: lerp(identity(), DEUTERANOPIA, p["amount"] / 100)),
    ("Тританопия", [("amount", "Сила", 100, 0, 100)],
     lambda p: lerp(identity(), TRITANOPIA, p["amount"] / 100)),
    ("Ночной режим", [("warm", "Тепло", 50, 0, 100)],
     lambda p: night(p["warm"] / 100)),
    ("Яркость и контраст", [("bright", "Яркость", 0, -50, 50),
                            ("contrast", "Контраст", 100, 0, 200)],
     lambda p: brightness_contrast(p["bright"] / 100, p["contrast"] / 100)),
    ("Сдвиг оттенков", [("deg", "Угол", 120, 0, 360, "°")],
     lambda p: hue_rotate(p["deg"])),
    ("Зелёный терминал", [("amount", "Сила", 100, 0, 100)],
     lambda p: lerp(identity(), tint((0.25, 1.0, 0.3)), p["amount"] / 100)),
    ("Янтарный монитор", [("amount", "Сила", 100, 0, 100)],
     lambda p: lerp(identity(), tint((1.0, 0.72, 0.12)), p["amount"] / 100)),
]


# ---------- Шейдерные пресеты (работают через color_shader.py) ----------
# (название, id режима в шейдере, параметры). Значения передаются в шейдер как есть.
FX = [
    ("scan", "Строки (скан-линии)", 0, 0, 100),
    ("vig", "Виньетка", 0, 0, 100),
    ("pixel", "Пикселизация", 1, 1, 20, "px"),
]

SHADER_PRESETS = [
    ("Красный и зелёный", "rg_blue",
     [("boost", "Сила цвета", 130, 100, 300),
      ("rest", "Насыщенность остального", 0, 0, 100),
      ("thresh", "Порог синего", 5, 0, 50)] + FX),
    ("Один оттенок", "one_hue",
     [("hue", "Оттенок", 0, 0, 360, "°"),
      ("width", "Ширина оттенка", 30, 5, 90, "°"),
      ("boost", "Сила цвета", 150, 100, 300),
      ("rest", "Насыщенность остального", 0, 0, 100)] + FX),
    ("Эффекты", "fx",
     [("scan", "Строки (скан-линии)", 40, 0, 100),
      ("vig", "Виньетка", 40, 0, 100),
      ("pixel", "Пикселизация", 1, 1, 20, "px")]),
]
