"""
Интерфейс цветофильтра. Запуск: python color_app.py
Нужен один пакет: pip install customtkinter
Файл color_core.py должен лежать рядом.
"""
import customtkinter as ctk

import color_core as core

BG = "#0f1115"
CARD = "#181b22"
CARD_HOVER = "#232733"
TRACK = "#2a2f3b"
ACCENT = "#7c5cff"
ACCENT_HOVER = "#8f74ff"
TEXT = "#e6e8ee"
MUTED = "#8a90a0"


def short_name(name):
    return name.split(" (")[0]


class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode("dark")
        self.title("Цветофильтр")
        self.geometry("460x680")
        self.resizable(False, False)
        self.configure(fg_color=BG)

        core.init()
        self.current = 0
        self.values = {}  # (индекс пресета, ключ параметра) -> значение
        self.buttons = []

        self._build_header()
        self._build_presets()
        self._build_panel()
        self._build_status()

        self.select(0)
        self.protocol("WM_DELETE_WINDOW", self.on_close)

    # ---------- построение интерфейса ----------
    def _build_header(self):
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.pack(fill="x", padx=24, pady=(22, 8))
        ctk.CTkLabel(head, text="Цветофильтр", text_color=TEXT,
                     font=ctk.CTkFont(size=26, weight="bold")).pack(anchor="w")
        ctk.CTkLabel(head, text="Фильтр видишь только ты, в демке и записи цвета обычные",
                     text_color=MUTED, font=ctk.CTkFont(size=12)).pack(anchor="w", pady=(2, 0))

    def _build_presets(self):
        grid = ctk.CTkFrame(self, fg_color="transparent")
        grid.pack(fill="x", padx=19, pady=(8, 0))
        grid.grid_columnconfigure((0, 1), weight=1)
        for i, (name, _, _) in enumerate(core.PRESETS):
            btn = ctk.CTkButton(
                grid, text=short_name(name), height=44, corner_radius=12,
                fg_color=CARD, hover_color=CARD_HOVER, text_color=TEXT,
                font=ctk.CTkFont(size=14), command=lambda i=i: self.select(i))
            btn.grid(row=i // 2, column=i % 2, padx=5, pady=5, sticky="ew")
            self.buttons.append(btn)

    def _build_panel(self):
        self.panel = ctk.CTkFrame(self, fg_color=CARD, corner_radius=16)
        self.panel.pack(fill="x", padx=24, pady=(14, 8))

    def _build_status(self):
        self.status = ctk.CTkLabel(self, text="", text_color=MUTED, font=ctk.CTkFont(size=12))
        self.status.pack(pady=(0, 10))

    # ---------- логика ----------
    def select(self, index):
        self.current = index
        for i, btn in enumerate(self.buttons):
            if i == index:
                btn.configure(fg_color=ACCENT, hover_color=ACCENT_HOVER)
            else:
                btn.configure(fg_color=CARD, hover_color=CARD_HOVER)
        self._rebuild_panel()
        self.apply()

    def _rebuild_panel(self):
        for w in self.panel.winfo_children():
            w.destroy()
        name, params, _ = core.PRESETS[self.current]
        ctk.CTkLabel(self.panel, text=short_name(name), text_color=TEXT,
                     font=ctk.CTkFont(size=16, weight="bold")).pack(anchor="w", padx=18, pady=(16, 4))

        if not params:
            ctk.CTkLabel(self.panel, text="Для этого пресета настроек нет", text_color=MUTED,
                         font=ctk.CTkFont(size=13)).pack(anchor="w", padx=18, pady=(0, 18))
            return

        for key, label, default, lo, hi in params:
            value = self.values.get((self.current, key), default)
            row = ctk.CTkFrame(self.panel, fg_color="transparent")
            row.pack(fill="x", padx=18, pady=(8, 0))
            ctk.CTkLabel(row, text=label, text_color=MUTED,
                         font=ctk.CTkFont(size=13)).pack(side="left")
            value_label = ctk.CTkLabel(row, text=f"{round(value)}%", text_color=TEXT,
                                       font=ctk.CTkFont(size=13, weight="bold"))
            value_label.pack(side="right")

            slider = ctk.CTkSlider(
                self.panel, from_=lo, to=hi, number_of_steps=int(hi - lo),
                fg_color=TRACK, progress_color=ACCENT,
                button_color=ACCENT, button_hover_color=ACCENT_HOVER,
                command=lambda v, k=key, lbl=value_label: self.on_slider(k, v, lbl))
            slider.set(value)
            slider.pack(fill="x", padx=18, pady=(4, 6))
        ctk.CTkFrame(self.panel, fg_color="transparent", height=10).pack()

    def on_slider(self, key, value, label):
        value = round(value)
        self.values[(self.current, key)] = value
        label.configure(text=f"{value}%")
        self.apply()

    def apply(self):
        _, params, build = core.PRESETS[self.current]
        current = {key: self.values.get((self.current, key), default)
                   for key, _, default, _, _ in params}
        try:
            core.apply_matrix(build(current))
            self.status.configure(text="", text_color=MUTED)
        except OSError as e:
            self.status.configure(text=f"Не удалось применить фильтр: {e}", text_color="#ff6b6b")

    def on_close(self):
        core.shutdown()  # возвращает нормальные цвета
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
