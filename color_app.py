"""
Интерфейс цветофильтра. Запуск: python color_app.py
Установка библиотек: pip install -r requirements.txt
Все файлы проекта должны лежать в одной папке:
color_app.py, color_core.py, color_hotkeys.py, color_shader.py
"""
import json
import queue
import subprocess
import sys
from pathlib import Path

import customtkinter as ctk

import color_core as core
from color_hotkeys import HotkeyListener, MOD_ALT, MOD_CONTROL, VK_LEFT, VK_RIGHT

BG = "#0f1115"
CARD = "#181b22"
CARD_HOVER = "#232733"
SHADER_CARD = "#1b2233"
SHADER_HOVER = "#27304a"
TRACK = "#2a2f3b"
ACCENT = "#7c5cff"
ACCENT_HOVER = "#8f74ff"
TEXT = "#e6e8ee"
MUTED = "#8a90a0"
ERROR = "#ff6b6b"

HK_TOGGLE, HK_NEXT, HK_PREV = 1, 2, 3
HINT = "Ctrl+Alt+F вкл/выкл  ·  Ctrl+Alt+←/→ пресеты"

# Все пункты списка: ("matrix", название, параметры, функция-матрица)
#                  или ("shader", название, параметры, id режима шейдера)
ITEMS = ([("matrix", name, params, build) for name, params, build in core.PRESETS]
         + [("shader", name, params, mode) for name, mode, params in core.SHADER_PRESETS])


def short_name(name):
    return name.split(" (")[0]


class ShaderRunner:
    """Запускает color_shader.py отдельным процессом и шлёт ему настройки."""

    def __init__(self):
        folder = Path(__file__).resolve().parent
        self.script = folder / "color_shader.py"
        self.log_path = folder / "color_shader.log"
        self.proc = None

    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def send(self, mode, params, enabled=True):
        if not self.running():
            self._start()
        message = json.dumps({"mode": mode, "params": params, "enabled": enabled})
        try:
            self.proc.stdin.write(message + "\n")
            self.proc.stdin.flush()
        except (OSError, ValueError):
            pass

    def _start(self):
        python = Path(sys.executable).with_name("python.exe")
        exe = str(python if python.exists() else sys.executable)
        log = open(self.log_path, "w", encoding="utf-8")
        self.proc = subprocess.Popen(
            [exe, str(self.script)], stdin=subprocess.PIPE, stdout=log, stderr=log,
            text=True, encoding="utf-8", creationflags=0x08000000)  # CREATE_NO_WINDOW
        log.close()

    def stop(self):
        if self.proc is None:
            return
        try:
            self.proc.stdin.close()
            self.proc.terminate()
        except (OSError, ValueError):
            pass
        self.proc = None

    def crash_message(self):
        """Если шейдер неожиданно завершился, вернёт последнюю строку лога."""
        if self.proc is not None and self.proc.poll() is not None:
            self.proc = None
            try:
                lines = self.log_path.read_text(encoding="utf-8", errors="replace").strip().splitlines()
            except OSError:
                lines = []
            return lines[-1] if lines else "процесс завершился без сообщений"
        return None


class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode("dark")
        self.title("Цветофильтр")
        self.geometry("480x800")
        self.resizable(False, False)
        self.configure(fg_color=BG)

        core.init()
        self.shader = ShaderRunner()
        self.current = 0
        self.enabled = True
        self.values = {}   # (индекс пункта, ключ параметра) -> значение
        self.buttons = []

        self._build_header()
        self._build_presets()
        self._build_panel()
        self._build_status()

        self.hotkeys = HotkeyListener({
            HK_TOGGLE: (MOD_CONTROL | MOD_ALT, ord("F"), "Ctrl+Alt+F"),
            HK_NEXT: (MOD_CONTROL | MOD_ALT, VK_RIGHT, "Ctrl+Alt+→"),
            HK_PREV: (MOD_CONTROL | MOD_ALT, VK_LEFT, "Ctrl+Alt+←"),
        })
        self.hotkeys.start()

        self.select(0)
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(80, self._poll)
        self.after(700, self._report_hotkeys)

    # ---------- построение интерфейса ----------
    def _build_header(self):
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.pack(fill="x", padx=24, pady=(22, 6))
        ctk.CTkLabel(head, text="Цветофильтр", text_color=TEXT,
                     font=ctk.CTkFont(size=26, weight="bold")).pack(anchor="w")
        ctk.CTkLabel(head, text="Матричные фильтры видишь только ты, в демке цвета обычные",
                     text_color=MUTED, font=ctk.CTkFont(size=12)).pack(anchor="w", pady=(2, 0))

    def _build_presets(self):
        holder = ctk.CTkScrollableFrame(self, fg_color="transparent", height=250)
        holder.pack(fill="x", padx=14, pady=(6, 0))
        holder.grid_columnconfigure((0, 1), weight=1)
        for i, (kind, name, _, _) in enumerate(ITEMS):
            is_shader = kind == "shader"
            btn = ctk.CTkButton(
                holder, text=("◆ " if is_shader else "") + short_name(name),
                height=42, corner_radius=12,
                fg_color=SHADER_CARD if is_shader else CARD,
                hover_color=SHADER_HOVER if is_shader else CARD_HOVER,
                text_color=TEXT, font=ctk.CTkFont(size=14),
                command=lambda i=i: self.select(i))
            btn.grid(row=i // 2, column=i % 2, padx=5, pady=5, sticky="ew")
            self.buttons.append(btn)
        ctk.CTkLabel(self, text="◆ шейдер (GPU): точнее, но нагружает видеокарту",
                     text_color=MUTED, font=ctk.CTkFont(size=11)).pack(anchor="w", padx=26, pady=(4, 0))

    def _build_panel(self):
        self.panel = ctk.CTkScrollableFrame(self, fg_color=CARD, corner_radius=16, height=250)
        self.panel.pack(fill="x", padx=24, pady=(10, 6))
        self.panel_body = None

    def _build_status(self):
        self.status = ctk.CTkLabel(self, text=HINT, text_color=MUTED, font=ctk.CTkFont(size=12))
        self.status.pack(pady=(2, 10))

    def set_status(self, text, error=False):
        self.status.configure(text=text or HINT, text_color=ERROR if error else MUTED)

    # ---------- логика ----------
    def select(self, index):
        self.current = index
        self.enabled = True
        for i, btn in enumerate(self.buttons):
            if i == index:
                btn.configure(fg_color=ACCENT, hover_color=ACCENT_HOVER)
            elif ITEMS[i][0] == "shader":
                btn.configure(fg_color=SHADER_CARD, hover_color=SHADER_HOVER)
            else:
                btn.configure(fg_color=CARD, hover_color=CARD_HOVER)
        self._rebuild_panel()
        self.apply()

    def _rebuild_panel(self):
        if self.panel_body is not None:
            self.panel_body.destroy()
        body = ctk.CTkFrame(self.panel, fg_color="transparent")
        body.pack(fill="x")
        self.panel_body = body

        kind, name, params, _ = ITEMS[self.current]
        title = short_name(name) + ("  ·  шейдер" if kind == "shader" else "")
        ctk.CTkLabel(body, text=title, text_color=TEXT,
                     font=ctk.CTkFont(size=16, weight="bold")).pack(anchor="w", padx=14, pady=(12, 2))
        if kind == "shader":
            ctk.CTkLabel(body, text="Снимает экран и обрабатывает каждый пиксель. Лучше в оконном режиме игр.",
                         text_color=MUTED, font=ctk.CTkFont(size=11), wraplength=380,
                         justify="left").pack(anchor="w", padx=14)

        if not params:
            ctk.CTkLabel(body, text="Для этого пресета настроек нет", text_color=MUTED,
                         font=ctk.CTkFont(size=13)).pack(anchor="w", padx=14, pady=(4, 14))
            return

        for key, label, default, lo, hi, *rest in params:
            unit = rest[0] if rest else "%"
            value = self.values.get((self.current, key), default)
            row = ctk.CTkFrame(body, fg_color="transparent")
            row.pack(fill="x", padx=14, pady=(8, 0))
            ctk.CTkLabel(row, text=label, text_color=MUTED,
                         font=ctk.CTkFont(size=13)).pack(side="left")
            value_label = ctk.CTkLabel(row, text=f"{round(value)}{unit}", text_color=TEXT,
                                       font=ctk.CTkFont(size=13, weight="bold"))
            value_label.pack(side="right")

            slider = ctk.CTkSlider(
                body, from_=lo, to=hi, number_of_steps=int(hi - lo),
                fg_color=TRACK, progress_color=ACCENT,
                button_color=ACCENT, button_hover_color=ACCENT_HOVER,
                command=lambda v, k=key, lbl=value_label, u=unit: self.on_slider(k, v, lbl, u))
            slider.set(value)
            slider.pack(fill="x", padx=14, pady=(4, 4))
        ctk.CTkFrame(body, fg_color="transparent", height=10).pack()

    def on_slider(self, key, value, label, unit):
        value = round(value)
        self.values[(self.current, key)] = value
        label.configure(text=f"{value}{unit}")
        self.apply()

    def apply(self):
        kind, _, params, payload = ITEMS[self.current]
        values = {key: self.values.get((self.current, key), default)
                  for key, _label, default, *_rest in params}
        try:
            if not self.enabled:
                core.apply_matrix(core.identity())
                if self.shader.running():
                    self.shader.send("fx", {}, enabled=False)
                self.set_status("Фильтр выключен  ·  Ctrl+Alt+F чтобы включить")
                return
            if kind == "matrix":
                self.shader.stop()
                core.apply_matrix(payload(values))
            else:
                core.apply_matrix(core.identity())  # чтобы два фильтра не накладывались
                self.shader.send(payload, values)
            self.set_status("")
        except OSError as e:
            self.set_status(f"Не удалось применить фильтр: {e}", error=True)

    def _poll(self):
        """Забирает горячие клавиши и следит за шейдерным процессом."""
        try:
            while True:
                hotkey = self.hotkeys.queue.get_nowait()
                if hotkey == HK_TOGGLE:
                    self.enabled = not self.enabled
                    self.apply()
                elif hotkey == HK_NEXT:
                    self.select((self.current + 1) % len(ITEMS))
                elif hotkey == HK_PREV:
                    self.select((self.current - 1) % len(ITEMS))
        except queue.Empty:
            pass
        message = self.shader.crash_message()
        if message:
            self.set_status(f"Шейдер остановился: {message}", error=True)
        self.after(80, self._poll)

    def _report_hotkeys(self):
        if self.hotkeys.failed:
            self.set_status("Не удалось занять: " + ", ".join(self.hotkeys.failed)
                            + " (сочетание занято другой программой)", error=True)

    def on_close(self):
        self.hotkeys.stop()
        self.shader.stop()
        core.shutdown()  # возвращает нормальные цвета
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
