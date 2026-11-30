"""
Шейдерный режим (v2, экспериментальный). Обычно запускается из color_app.py,
но для проверки можно запустить отдельно: python color_shader.py --demo
(остановить: Ctrl+C в консоли).

Как работает:
  1. dxcam снимает экран (DXGI Desktop Duplication).
  2. Кадр попадает в видеокарту, шейдер применяет правила к каждому пикселю.
  3. Результат рисуется в прозрачном для мыши окне поверх экрана.
  4. Это окно исключено из захвата (SetWindowDisplayAffinity), иначе картинка
     снимала бы сама себя. Нужна Windows 10 версии 2004 или новее.

Управление: приложение шлёт строки JSON в stdin:
  {"mode": "rg_blue", "params": {"boost": 130}, "enabled": true}
Когда stdin закрывается (приложение закрыто), шейдер сам завершается.
"""
import json
import struct
import sys
import threading
import time
import traceback
from ctypes import wintypes
import ctypes

if sys.platform != "win32":
    sys.exit("Этот скрипт работает только на Windows.")

try:
    import dxcam
    import glfw
    import moderngl
except ImportError as e:
    sys.exit(f"Не хватает библиотеки: {e}. Выполни: pip install -r requirements.txt")


VERT = """
#version 330
in vec2 in_pos;
out vec2 uv;
void main() {
    uv = in_pos * 0.5 + 0.5;
    gl_Position = vec4(in_pos, 0.0, 1.0);
}
"""

FRAG = """
#version 330
uniform sampler2D tex;
uniform vec2 u_res;
uniform int u_mode;      // 0 - только эффекты, 1 - красный и зелёный, 2 - один оттенок
uniform float u_boost;   // сила цвета выбранных оттенков
uniform float u_rest;    // насыщенность всего остального
uniform float u_thresh;  // порог синего (режим 1)
uniform float u_hue;     // оттенок в градусах (режим 2)
uniform float u_width;   // ширина оттенка в градусах (режим 2)
uniform float u_scan;    // скан-линии
uniform float u_vig;     // виньетка
uniform float u_pixel;   // размер пикселя

in vec2 uv;
out vec4 fragColor;

vec3 rgb2hsv(vec3 c) {
    vec4 K = vec4(0.0, -1.0 / 3.0, 2.0 / 3.0, -1.0);
    vec4 p = mix(vec4(c.bg, K.wz), vec4(c.gb, K.xy), step(c.b, c.g));
    vec4 q = mix(vec4(p.xyw, c.r), vec4(c.r, p.yzx), step(p.x, c.r));
    float d = q.x - min(q.w, q.y);
    float e = 1.0e-10;
    return vec3(abs(q.z + (q.w - q.y) / (6.0 * d + e)), d / (q.x + e), q.x);
}

void main() {
    vec2 uvs = uv;
    if (u_pixel > 1.0) {
        vec2 cells = u_res / u_pixel;
        uvs = (floor(uv * cells) + 0.5) / cells;
    }
    vec3 c = texture(tex, vec2(uvs.x, 1.0 - uvs.y)).bgr;  // кадр приходит как BGRA

    float lum = dot(c, vec3(0.299, 0.587, 0.114));
    vec3 grey = mix(vec3(lum), c, u_rest);
    vec3 boosted = clamp(vec3(lum) + (c - vec3(lum)) * u_boost, 0.0, 1.0);

    if (u_mode == 1) {
        // Красный и зелёный остаются цветными, где есть синий, там серый
        float blueness = max(0.0, c.b - min(c.r, c.g));
        float g = smoothstep(u_thresh, u_thresh + 0.08, blueness);
        c = mix(boosted, grey, g);
    } else if (u_mode == 2) {
        // Цветным остаётся только выбранный оттенок
        vec3 hsv = rgb2hsv(c);
        float dist = abs(fract(hsv.x - u_hue / 360.0 + 0.5) - 0.5) * 360.0;
        float keep = 1.0 - smoothstep(u_width, u_width + 20.0, dist);
        keep *= smoothstep(0.08, 0.25, hsv.y);
        c = mix(grey, boosted, keep);
    }

    // Эффекты
    float s = 0.5 + 0.5 * sin(gl_FragCoord.y * 3.14159265);
    c *= 1.0 - u_scan * (1.0 - s);
    c *= 1.0 - u_vig * smoothstep(0.3, 0.85, distance(uv, vec2(0.5)));

    fragColor = vec4(clamp(c, 0.0, 1.0), 1.0);
}
"""

# ---------- Окно поверх экрана ----------
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020   # клики проходят сквозь окно
WS_EX_TOOLWINDOW = 0x00000080    # нет в панели задач и Alt+Tab
WS_EX_NOACTIVATE = 0x08000000    # окно не забирает фокус
WDA_EXCLUDEFROMCAPTURE = 0x11

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetLayeredWindowAttributes.argtypes = [wintypes.HWND, wintypes.COLORREF, wintypes.BYTE, wintypes.DWORD]
user32.SetLayeredWindowAttributes.restype = wintypes.BOOL
user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
user32.SetWindowDisplayAffinity.restype = wintypes.BOOL


def make_overlay(hwnd):
    style = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    style |= WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
    user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, style)
    user32.SetLayeredWindowAttributes(hwnd, 0, 255, 0x2)  # LWA_ALPHA
    if not user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE):
        raise RuntimeError(
            "Не удалось исключить окно из захвата. Нужна Windows 10 версии 2004 "
            "или новее. Без этого картинка снимала бы саму себя.")


# ---------- Настройки, которые приходят из приложения ----------
CONFIG = {"mode": "fx", "enabled": False, "params": {}}
LOCK = threading.Lock()
STOP = threading.Event()

MODES = {"fx": 0, "rg_blue": 1, "one_hue": 2}
PERCENT_PARAMS = {"boost", "rest", "thresh", "scan", "vig"}  # приходят в %, в шейдер нужны доли


def stdin_reader():
    for line in sys.stdin:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        with LOCK:
            CONFIG.update(msg)
    STOP.set()  # приложение закрылось


def uniforms_from_config(cfg):
    u = {"u_mode": MODES.get(cfg.get("mode"), 0), "u_boost": 1.0, "u_rest": 0.0,
         "u_thresh": 0.05, "u_hue": 0.0, "u_width": 30.0,
         "u_scan": 0.0, "u_vig": 0.0, "u_pixel": 1.0}
    for key, value in cfg.get("params", {}).items():
        name = "u_" + key
        if name in u:
            u[name] = value / 100.0 if key in PERCENT_PARAMS else float(value)
    return u


def set_uniform(prog, name, value):
    try:
        prog[name].value = value
    except KeyError:
        pass  # компилятор шейдера мог выбросить неиспользуемую переменную


def main():
    if "--demo" in sys.argv:
        CONFIG.update(mode="rg_blue", enabled=True,
                      params={"boost": 130, "rest": 0, "thresh": 5})
    else:
        threading.Thread(target=stdin_reader, daemon=True).start()

    cam = dxcam.create(output_color="BGRA")
    cam.start(target_fps=60, video_mode=True)
    w, h = cam.width, cam.height

    if not glfw.init():
        raise RuntimeError("Не удалось запустить GLFW")
    try:
        glfw.window_hint(glfw.CONTEXT_VERSION_MAJOR, 3)
        glfw.window_hint(glfw.CONTEXT_VERSION_MINOR, 3)
        glfw.window_hint(glfw.OPENGL_PROFILE, glfw.OPENGL_CORE_PROFILE)
        glfw.window_hint(glfw.DECORATED, glfw.FALSE)
        glfw.window_hint(glfw.RESIZABLE, glfw.FALSE)
        glfw.window_hint(glfw.FLOATING, glfw.TRUE)
        glfw.window_hint(glfw.VISIBLE, glfw.FALSE)
        glfw.window_hint(glfw.FOCUSED, glfw.FALSE)
        if hasattr(glfw, "FOCUS_ON_SHOW"):
            glfw.window_hint(glfw.FOCUS_ON_SHOW, glfw.FALSE)

        win = glfw.create_window(w, h, "ColorShader", None, None)
        if not win:
            raise RuntimeError("Не удалось создать окно OpenGL")
        glfw.set_window_pos(win, 0, 0)
        make_overlay(glfw.get_win32_window(win))
        glfw.make_context_current(win)
        glfw.swap_interval(1)

        ctx = moderngl.create_context()
        prog = ctx.program(vertex_shader=VERT, fragment_shader=FRAG)
        quad = ctx.buffer(struct.pack("8f", -1, -1, 1, -1, -1, 1, 1, 1))
        vao = ctx.vertex_array(prog, [(quad, "2f", "in_pos")])
        tex = ctx.texture((w, h), 4)
        tex.filter = (moderngl.NEAREST, moderngl.NEAREST)
        set_uniform(prog, "tex", 0)
        set_uniform(prog, "u_res", (float(w), float(h)))

        visible = False
        while not STOP.is_set() and not glfw.window_should_close(win):
            glfw.poll_events()
            with LOCK:
                cfg = {"mode": CONFIG["mode"], "enabled": CONFIG["enabled"],
                       "params": dict(CONFIG["params"])}

            if not cfg["enabled"]:
                if visible:
                    glfw.hide_window(win)
                    visible = False
                time.sleep(0.05)
                continue

            frame = cam.get_latest_frame()
            if frame is None:
                time.sleep(0.005)
                continue
            if frame.shape[0] != h or frame.shape[1] != w:
                raise RuntimeError("Изменилось разрешение экрана. Перезапусти режим.")

            if not visible:
                glfw.show_window(win)
                visible = True

            tex.write(frame)
            tex.use(0)
            for name, value in uniforms_from_config(cfg).items():
                set_uniform(prog, name, value)
            vao.render(moderngl.TRIANGLE_STRIP)
            glfw.swap_buffers(win)
    finally:
        try:
            cam.stop()
            cam.release()
        except Exception:
            pass
        glfw.terminate()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception:
        traceback.print_exc()
        sys.exit(1)
