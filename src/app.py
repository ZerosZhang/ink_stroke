"""写字机上位机 —— 输入文字，生成单线 G 代码，预览并可直接发送给 GRBL 机器。"""
from __future__ import annotations

import json
import math
import os
import re
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox

import customtkinter as ctk

from engine import (
    GcodeSettings,
    GlyphEngine,
    LayoutSettings,
    estimate_minutes,
    layout_text_pages,
    park_point,
    path_length,
    strokes_to_gcode,
)
from sender import GrblSender

APP_TITLE = "写字机"
SAMPLE_TEXT = "你好，世界！\nHello, World!\n2026"


def _pill_points(x0, y0, x1, y1, steps=12):
    """生成两端为真正半圆的胶囊形多边形顶点。"""
    r = (y1 - y0) / 2.0
    cy = (y0 + y1) / 2.0
    pts = []
    for i in range(steps + 1):
        a = -math.pi / 2 - (math.pi * i / steps)
        pts.extend((x0 + r + r * math.cos(a), cy + r * math.sin(a)))
    for i in range(steps + 1):
        a = math.pi / 2 - (math.pi * i / steps)
        pts.extend((x1 - r + r * math.cos(a), cy + r * math.sin(a)))
    return pts


class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title(APP_TITLE)
        win_w, win_h = 1180, 820
        scr_w, scr_h = self.winfo_screenwidth(), self.winfo_screenheight()
        pos_x = max(0, (scr_w - win_w) // 2)
        pos_y = max(0, (scr_h - win_h) // 2)
        self.geometry(f"{win_w}x{win_h}+{pos_x}+{pos_y}")
        self.minsize(1000, 700)
        self._font = ("Microsoft YaHei UI", 12)
        self._refresh_job = None
        self._layout = None
        self._layout_settings = None
        self._pages = []
        self._page_index = 0
        self._est_minutes = 0.0
        self._phys_weights = []
        self._total_minutes = 0.0
        self._writing_page_index = None
        self._writing_rows_done = 0
        self._gcode_lines = []
        self._travel = {"X": 300.0, "Y": 300.0, "Z": 300.0}
        self._max_feed = 12000.0  # 100% 速度对应的最大进给，连接后读取 $110/$111
        self._alarm = False
        self._poll_gen = 0
        self._io_lock = threading.RLock()

        try:
            self.engine = GlyphEngine()
        except Exception as exc:
            messagebox.showerror("数据加载失败", f"无法加载字形数据: {exc}")
            raise

        self.sender = GrblSender()
        self._port = "COM8"
        self._build_ui()
        self._update_machine_buttons()
        self.after(60, self._apply_rounded_window)
        self._load_settings()
        self.txt.insert("1.0", SAMPLE_TEXT)
        self.after(200, self.refresh_preview)

    # ---------------- 参数记忆 ----------------
    @property
    def _settings_path(self):
        if getattr(sys, "frozen", False):
            base = os.path.dirname(os.path.abspath(sys.executable))
        else:
            base = os.path.dirname(os.path.abspath(__file__))
        return os.path.join(base, "settings.json")

    def _load_settings(self):
        try:
            with open(self._settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return
        for var, key in (
            (self.v_area_w, "area_w"),
            (self.v_area_h, "area_h"),
            (self.v_font_pct, "font_pct"),
        ):
            if key in data:
                var.set(str(data[key]))
        lines_val = data.get("lines")
        if lines_val is None:
            try:
                lines_val = round(float(data.get("area_h", 250)) / float(data.get("line_h", 10)))
            except Exception:
                lines_val = 25
        try:
            self.v_lines.set(str(max(1, int(lines_val))))
        except Exception:
            pass
        self.v_flip_pages.set(bool(data.get("flip_pages", True)))
        if "start_right" in data:
            self.v_start_right.set(bool(data["start_right"]))
        else:
            self.v_start_right.set(bool(data.get("flip", False)))
        self._sync_flip_visibility()
        if isinstance(data.get("port"), str) and data["port"]:
            self._port = data["port"]
        try:
            pct = int(data.get("speed_pct", 50))
            pct = max(10, min(100, pct))
            self.v_speed_pct.set(pct)
            self.scale_speed.set(pct)
            self._update_speed_text()
        except Exception:
            pass
        try:
            jpct = int(data.get("jitter_pct", 50))
            jpct = max(0, min(100, jpct))
            self.v_jitter_pct.set(jpct)
            self.scale_jitter.set(jpct)
            self._update_jitter_text()
        except Exception:
            pass

    def _save_settings(self):
        data = {
            "area_w": self.v_area_w.get(),
            "area_h": self.v_area_h.get(),
            "lines": self.v_lines.get(),
            "font_pct": self.v_font_pct.get(),
            "speed_pct": self.v_speed_pct.get(),
            "jitter_pct": self.v_jitter_pct.get(),
            "flip_pages": bool(self.v_flip_pages.get()),
            "start_right": bool(self.v_start_right.get()),
            "port": self._port,
        }
        try:
            with open(self._settings_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    # ---------------- UI ----------------
    def _build_ui(self):
        base = "#eef1f5"
        card = "#ffffff"
        self._c_bg = card
        self._c_light = base
        self._c_border = "#d1d5db"
        self._c_primary = "#3b82f6"
        self._c_fg = "#1f2933"
        ctk.set_appearance_mode("light")
        self.configure(fg_color=base)

        main = ctk.CTkFrame(self, fg_color="transparent")
        main.pack(fill=tk.BOTH, expand=True, padx=12, pady=12)
        left = ctk.CTkFrame(main, fg_color="transparent", width=290)
        left.pack(side=tk.LEFT, fill=tk.Y)
        left.pack_propagate(False)
        right = ctk.CTkFrame(main, fg_color="transparent")
        right.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(14, 0))

        # 顶部：连接 + 报警
        self.v_status = tk.StringVar(value="就绪")
        top_bar = ctk.CTkFrame(left, fg_color="transparent")
        top_bar.pack(fill=tk.X, pady=(0, 4))
        self.btn_conn = ctk.CTkButton(
            top_bar, text="连接", command=self.toggle_connect, width=110, height=36,
            corner_radius=6, font=self._font, fg_color="#6b7280", hover_color="#565e6b",
            text_color="#ffffff",
        )
        self.btn_conn.pack(side=tk.LEFT)
        self.btn_alarm = ctk.CTkButton(
            top_bar, text="报警", command=self.clear_alarm, width=110, height=36,
            corner_radius=6, font=self._font, fg_color="#6b7280", hover_color="#565e6b",
            text_color="#ffffff", state=tk.DISABLED,
        )
        self.btn_alarm.pack(side=tk.LEFT, padx=(8, 0))

        # 书写区域卡片
        layout_frame = self._make_card(left, "书写区域")
        self.v_area_w = self._add_spin(layout_frame, 0, 0, "宽 mm", 180.0)
        self.v_area_h = self._add_spin(layout_frame, 0, 1, "高 mm", 250.0)
        self.v_lines = self._add_spin(layout_frame, 1, 0, "行数", 22, 1)
        self.v_font_pct = self._add_spin(layout_frame, 1, 1, "字高 %", 80.0, 5)
        ctk.CTkLabel(layout_frame, text="字体", font=self._font, text_color=self._c_fg).grid(
            row=2, column=0, sticky=tk.W, pady=4
        )
        self.v_font_mode = tk.StringVar(value="单线楷体（内置）")
        font_wrap = ctk.CTkFrame(
            layout_frame, fg_color="#ffffff", border_width=1, border_color=self._c_border,
            corner_radius=8, height=30,
        )
        font_wrap.grid(row=2, column=1, columnspan=3, sticky=tk.EW, padx=(0, 6), pady=4)
        font_wrap.grid_propagate(False)
        self.cbo_font = ctk.CTkOptionMenu(
            font_wrap, variable=self.v_font_mode, values=["单线楷体（内置）"],
            width=10, height=24, corner_radius=0, font=self._font,
            fg_color="#ffffff", button_color="#ffffff", button_hover_color="#eef1f5",
            text_color="#1f2933", dropdown_fg_color="#ffffff", dropdown_hover_color="#eef1f5",
            dropdown_text_color="#1f2933", dropdown_font=self._font,
            command=lambda *_: self.refresh_preview(),
        )
        self.cbo_font.pack(fill=tk.BOTH, expand=True, padx=3, pady=3)

        jitter_row = ctk.CTkFrame(layout_frame, fg_color="transparent")
        jitter_row.grid(row=3, column=0, columnspan=4, sticky=tk.EW, pady=(4, 0))
        ctk.CTkLabel(jitter_row, text="抖动", font=self._font, text_color=self._c_fg).pack(
            side=tk.LEFT, padx=(0, 4)
        )
        self.v_jitter_pct = tk.IntVar(value=50)
        self.scale_jitter = ctk.CTkSlider(
            jitter_row, from_=0, to=100, number_of_steps=100, width=90, height=16,
            corner_radius=8, button_corner_radius=8, command=self._on_jitter_changed,
        )
        self.scale_jitter.set(50)
        self.scale_jitter.pack(side=tk.LEFT)
        self.v_jitter_text = tk.StringVar(value="")
        ctk.CTkLabel(
            jitter_row, textvariable=self.v_jitter_text, width=36, font=self._font,
            text_color=self._c_fg, anchor="w",
        ).pack(side=tk.LEFT, padx=(4, 0))
        self._update_jitter_text()

        flip_row = ctk.CTkFrame(layout_frame, fg_color="transparent")
        flip_row.grid(row=4, column=0, columnspan=4, sticky=tk.EW, pady=(4, 0))
        self.v_flip_pages = tk.BooleanVar(value=True)
        self.chk_flip_pages = ctk.CTkCheckBox(
            flip_row, text="左右翻转", variable=self.v_flip_pages,
            command=self._on_flip_changed, font=self._font, checkbox_width=18,
            checkbox_height=18, corner_radius=5, border_width=2,
        )
        self.chk_flip_pages.pack(side=tk.LEFT)
        self.v_start_right = tk.BooleanVar(value=False)
        self.chk_start_right = ctk.CTkCheckBox(
            flip_row, text="从右页开始", variable=self.v_start_right,
            command=self._on_start_right_changed, font=self._font, checkbox_width=18,
            checkbox_height=18, corner_radius=5, border_width=2,
        )
        self.chk_start_right.pack(side=tk.LEFT, padx=(8, 0))

        btn_row = ctk.CTkFrame(layout_frame, fg_color="transparent")
        btn_row.grid(row=5, column=0, columnspan=4, sticky=tk.W, pady=(8, 0))
        ctk.CTkButton(
            btn_row, text="预览刷新", command=self.refresh_preview, width=96, height=32,
            corner_radius=6, font=self._font, fg_color="#e8ebf0", hover_color="#d7dbe2",
            text_color=self._c_fg,
        ).pack(side=tk.LEFT)
        ctk.CTkButton(
            btn_row, text="插入分页", command=self.insert_page_break, width=96, height=32,
            corner_radius=6, font=self._font, fg_color="#e8ebf0", hover_color="#d7dbe2",
            text_color=self._c_fg,
        ).pack(side=tk.LEFT, padx=(6, 0))

        # 机器操作卡片
        conn_frame = self._make_card(left, "机器操作")
        ctk.CTkLabel(
            conn_frame, text="开始前：手动将笔头移到第一行横线的开头",
            font=("Microsoft YaHei UI", 11), text_color="#6b7280", wraplength=240, justify="left",
        ).pack(anchor=tk.W, pady=(0, 4))

        speed_row = ctk.CTkFrame(conn_frame, fg_color="transparent")
        speed_row.pack(fill=tk.X, pady=(0, 6))
        ctk.CTkLabel(speed_row, text="速度", font=self._font, text_color=self._c_fg).pack(
            side=tk.LEFT, padx=(0, 4)
        )
        self.v_speed_pct = tk.IntVar(value=50)
        self.scale_speed = ctk.CTkSlider(
            speed_row, from_=10, to=100, number_of_steps=90, width=130, height=16,
            corner_radius=8, button_corner_radius=8, command=self._on_speed_changed,
        )
        self.scale_speed.set(50)
        self.scale_speed.pack(side=tk.LEFT)
        self.v_speed_text = tk.StringVar(value="")
        ctk.CTkLabel(
            speed_row, textvariable=self.v_speed_text, width=40, font=self._font,
            text_color=self._c_fg, anchor="w",
        ).pack(side=tk.LEFT, padx=(4, 0))
        self._update_speed_text()

        row2 = ctk.CTkFrame(conn_frame, fg_color="transparent")
        row2.pack(fill=tk.X, pady=(2, 4))
        for col in range(2):
            row2.columnconfigure(col, weight=1, uniform="conn")
        self.btn_send = self._mk_btn(row2, "书写", self.send_job, tk.DISABLED)
        self.btn_send.configure(
            fg_color="#3b82f6", hover_color="#2563eb", text_color="#ffffff", text_color_disabled="#e5edff"
        )
        self.btn_send.grid(row=0, column=0, sticky=tk.EW, padx=2, pady=2)
        self.btn_pause = self._mk_btn(row2, "暂停", self.pause_job, tk.DISABLED)
        self.btn_pause.grid(row=0, column=1, sticky=tk.EW, padx=2, pady=2)
        self.btn_resume = self._mk_btn(row2, "继续", self.resume_job, tk.DISABLED)
        self.btn_resume.grid(row=1, column=0, sticky=tk.EW, padx=2, pady=2)
        self.btn_stop = self._mk_btn(row2, "停止", self.stop_job, tk.DISABLED)
        self.btn_stop.grid(row=1, column=1, sticky=tk.EW, padx=2, pady=2)

        self._progress_frac = 0.0
        self.progress = tk.Canvas(conn_frame, width=240, height=26, bg=card, highlightthickness=0)
        self.progress.pack(fill=tk.X, pady=(6, 2))
        self.progress.bind("<Configure>", lambda e: self._draw_progress())
        self.btn_status = ctk.CTkButton(
            conn_frame, text="查询状态", command=self.show_status, state=tk.DISABLED,
            width=96, height=32, corner_radius=6, font=self._font,
            fg_color="#e8ebf0", hover_color="#d7dbe2", text_color=self._c_fg,
            text_color_disabled="#9ca3af",
        )
        self.btn_status.pack(anchor=tk.W, pady=(2, 4))
        ctk.CTkLabel(
            conn_frame, textvariable=self.v_status, font=("Microsoft YaHei UI", 11),
            text_color="#6b7280", wraplength=240, justify="left", anchor="w",
        ).pack(anchor=tk.W)

        # 右侧：内容视图
        self.content_frame = ctk.CTkFrame(right, fg_color="transparent")
        self.txt = ctk.CTkTextbox(
            self.content_frame, font=("Microsoft YaHei UI", 15), wrap="char",
            corner_radius=12, border_width=1, border_color=self._c_border,
            fg_color="#ffffff", text_color="#111827",
        )
        self.txt.pack(fill=tk.BOTH, expand=True)
        self.txt.bind("<KeyRelease>", self._schedule_preview)

        # 右侧：渲染视图
        self.render_frame = ctk.CTkFrame(
            right, fg_color="#ffffff", corner_radius=12, border_width=1, border_color=self._c_border,
        )
        self.canvas = tk.Canvas(self.render_frame, bg="#ffffff", highlightthickness=0)
        self.canvas.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)
        self.canvas.bind("<Configure>", lambda e: self._draw_preview())

        # 底部悬浮分页栏
        self.page_bar = ctk.CTkFrame(
            self.render_frame, fg_color="#ffffff", corner_radius=18,
            border_width=1, border_color=self._c_border,
        )
        self.btn_prev_page = ctk.CTkButton(
            self.page_bar, text="上一页", command=self.prev_page, width=58, height=24,
            corner_radius=6, fg_color="transparent", hover_color="#e5e7eb",
            text_color="#2563eb", font=("Microsoft YaHei UI", 11),
        )
        self.btn_prev_page.pack(side=tk.LEFT, padx=(4, 1), pady=3)
        self.v_page = tk.StringVar(value="第 1/1 页")
        ctk.CTkLabel(
            self.page_bar, textvariable=self.v_page, font=("Microsoft YaHei UI", 11),
            text_color=self._c_fg,
        ).pack(side=tk.LEFT, padx=4)
        self.btn_next_page = ctk.CTkButton(
            self.page_bar, text="下一页", command=self.next_page, width=58, height=24,
            corner_radius=6, fg_color="transparent", hover_color="#e5e7eb",
            text_color="#2563eb", font=("Microsoft YaHei UI", 11),
        )
        self.btn_next_page.pack(side=tk.LEFT, padx=(1, 4), pady=3)
        self.page_bar.place(relx=0.5, rely=1.0, anchor="s", y=-40)

        self.v_info = tk.StringVar(value="")
        ctk.CTkLabel(
            self.render_frame, textvariable=self.v_info, font=("Microsoft YaHei UI", 11),
            text_color="#6b7280", anchor="w",
        ).pack(anchor=tk.W, padx=8, pady=(0, 6))

        # 顶部悬浮 内容 / 渲染 分段切换
        self.v_view_mode = tk.StringVar(value="内容")
        self.view_bar = ctk.CTkSegmentedButton(
            right, values=["内容", "渲染"], variable=self.v_view_mode,
            command=self._on_view_segment, font=self._font, height=30,
            corner_radius=10, fg_color=base, border_width=0,
            selected_color="#dbeafe", selected_hover_color="#bfdbfe",
            unselected_color=base, unselected_hover_color="#e2e8f0",
            text_color="#1f2933", text_color_disabled="#9ca3af",
        )
        self.view_bar.place(relx=0.5, rely=0.0, anchor="n", y=4)
        self.content_frame.pack(fill=tk.BOTH, expand=True, pady=(46, 0))
        self.v_view = "content"

    def _make_card(self, parent, title):
        card = ctk.CTkFrame(parent, fg_color="#ffffff", corner_radius=12, border_width=1, border_color="#e2e8f0")
        card.pack(fill=tk.X, pady=6)
        ctk.CTkLabel(
            card, text=title, font=("Microsoft YaHei UI", 12, "bold"), text_color="#2563eb",
        ).pack(anchor=tk.W, padx=14, pady=(10, 2))
        body = ctk.CTkFrame(card, fg_color="transparent")
        body.pack(fill=tk.X, padx=14, pady=(0, 12))
        return body

    def _on_view_segment(self, value):
        self.show_view("content" if value == "内容" else "render")

    def show_view(self, name):
        self.v_view = name
        self.v_view_mode.set("内容" if name == "content" else "渲染")
        if name == "content":
            self.render_frame.pack_forget()
            self.content_frame.pack(fill=tk.BOTH, expand=True, pady=(46, 0))
        else:
            self.content_frame.pack_forget()
            self.render_frame.pack(fill=tk.BOTH, expand=True, pady=(46, 0))
            self.update_idletasks()
            self._draw_preview()
        self.view_bar.lift()

    def _mk_btn(self, parent, text, command, state=tk.NORMAL):
        return ctk.CTkButton(
            parent, text=text, command=command, state=state, height=32, width=72,
            corner_radius=6, font=self._font, fg_color="#e8ebf0", hover_color="#d7dbe2",
            text_color="#1f2933", text_color_disabled="#9ca3af",
        )

    def _apply_rounded_window(self):
        try:
            import ctypes

            hwnd = ctypes.windll.user32.GetParent(self.winfo_id()) or self.winfo_id()
            pref = ctypes.c_int(2)  # DWMWCP_ROUND
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref))
        except Exception:
            pass

    def _on_speed_changed(self, value):
        pct = int(round(float(value)))
        if self.v_speed_pct.get() != pct:
            self.v_speed_pct.set(pct)
            self._update_speed_text()
            self._schedule_preview()

    def _on_jitter_changed(self, value):
        pct = int(round(float(value)))
        if self.v_jitter_pct.get() != pct:
            self.v_jitter_pct.set(pct)
            self._update_jitter_text()
            self._schedule_preview()

    def _update_jitter_text(self):
        self.v_jitter_text.set(f"{self.v_jitter_pct.get()}%")

    def _speed_feed(self) -> float:
        return self._max_feed * self.v_speed_pct.get() / 100.0

    def _update_speed_text(self):
        self.v_speed_text.set(f"{self.v_speed_pct.get()}%")
        self._schedule_preview()

    def _set_progress(self, frac):
        self._progress_frac = max(0.0, min(1.0, frac))
        self._draw_progress()

    def _draw_progress(self):
        c = self.progress
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        if w <= 1:
            return
        frac = self._progress_frac
        r = (h - 4) / 2.0
        c.create_polygon(_pill_points(1, 2, w - 1, h - 2), fill="#e5e7eb", outline="#d1d5db")
        if frac > 0:
            fill_w = max(2 * r + 2, w * frac)
            fill_w = min(fill_w, w - 1)
            if fill_w >= 2 * r + 2:
                c.create_polygon(_pill_points(1, 2, fill_w, h - 2), fill="#3b82f6", outline="")
        c.create_text(w // 2, h // 2, text=f"{int(frac * 100)}%", fill="#ffffff" if frac > 0.55 else "#111827", font=self._font)

    def _add_entry(self, parent, row, col, label, default):
        ctk.CTkLabel(parent, text=label, font=self._font, text_color=self._c_fg).grid(
            row=row, column=col * 2, sticky=tk.W, padx=(0, 4), pady=3
        )
        var = tk.StringVar(value=default)
        en = ctk.CTkEntry(
            parent, textvariable=var, width=96, height=30, corner_radius=8,
            border_width=1, border_color=self._c_border, fg_color="#ffffff",
            text_color=self._c_fg, font=self._font,
        )
        en.grid(row=row, column=col * 2 + 1, sticky=tk.W, padx=(0, 6), pady=3)
        en.bind("<KeyRelease>", self._schedule_preview)
        return var

    def _add_spin(self, parent, row, col, label, default, step=0.5):
        ctk.CTkLabel(parent, text=label, font=self._font, text_color=self._c_fg).grid(
            row=row, column=col * 2, sticky=tk.W, padx=(0, 4), pady=3
        )
        var = tk.StringVar(value=str(default))
        en = ctk.CTkEntry(
            parent, textvariable=var, width=64, height=30, corner_radius=8,
            border_width=1, border_color=self._c_border, fg_color="#ffffff",
            text_color=self._c_fg, font=self._font, justify="left",
        )
        en.grid(row=row, column=col * 2 + 1, sticky=tk.W, padx=(0, 6), pady=3)
        en.bind("<KeyRelease>", self._schedule_preview)
        return var

    # ---------------- 参数读取 ----------------
    def _read_settings(self):
        def num(var, name, default, minimum=None):
            raw = var.get().strip()
            try:
                v = float(raw)
            except ValueError:
                raise ValueError(f"“{name}” 不是有效数字: {raw!r}")
            if minimum is not None and v < minimum:
                raise ValueError(f"“{name}” 不能小于 {minimum}")
            return v

        font_pct = num(self.v_font_pct, "字体占比", 80, 10)
        if font_pct > 100:
            raise ValueError("“字体占比”不能大于 100")
        jitter_pct = self.v_jitter_pct.get()
        if jitter_pct < 0 or jitter_pct > 100:
            raise ValueError("抖动百分比应在 0–100 之间")
        area_h = num(self.v_area_h, "高 mm", 250, 5)
        lines_raw = num(self.v_lines, "行数", 25, 1)
        lines = int(round(lines_raw))
        if abs(lines_raw - lines) > 1e-6:
            raise ValueError("“行数”必须是正整数")
        layout = LayoutSettings(
            area_w=num(self.v_area_w, "宽 mm", 180, 5),
            area_h=area_h,
            line_h=area_h / lines,
            font_pct=font_pct,
            jitter=jitter_pct / 100.0,
        )
        pct = self.v_speed_pct.get()
        if pct < 10 or pct > 100:
            raise ValueError("速度百分比应在 10–100 之间")
        feed = self._max_feed * pct / 100.0
        # 抬笔/落笔/书写都用同一个速度；空移（抬着笔移动）按 2.5 倍，封顶最大进给
        travel = min(self._max_feed, feed * 2.5)
        f = f"{feed:.2f}".rstrip("0").rstrip(".")
        gcode = GcodeSettings(
            pen_up=f"G1 Z0 F{f}",
            pen_down=f"G1 Z5 F{f}",
            draw_feed=feed,
            travel_feed=travel,
            rhythm=jitter_pct / 100.0,
        )
        return layout, gcode

    # ---------------- 预览与生成 ----------------
    def insert_page_break(self):
        line_no = int(self.txt.index("insert").split(".")[0])
        lines = self.txt.get("1.0", "end-1c").split("\n")
        idx = min(line_no - 1, len(lines) - 1)
        if lines[idx].strip() == "":
            lines[idx] = "---"
        else:
            lines.insert(idx + 1, "---")
            idx += 1
        self.txt.delete("1.0", "end")
        self.txt.insert("1.0", "\n".join(lines))
        self.txt.mark_set("insert", f"{min(idx + 2, len(lines))}.0")
        self.refresh_preview()

    def _schedule_preview(self, *_):
        if self._refresh_job is not None:
            self.after_cancel(self._refresh_job)
        self._refresh_job = self.after(500, self.refresh_preview)

    def _flip_enabled(self):
        return bool(self.v_flip_pages.get())

    def _start_right_enabled(self):
        return self._flip_enabled() and bool(self.v_start_right.get())

    def _sync_flip_visibility(self):
        if self._flip_enabled():
            if not self.chk_start_right.winfo_manager():
                self.chk_start_right.pack(side=tk.LEFT, padx=(8, 0))
        else:
            if self.chk_start_right.winfo_manager():
                self.chk_start_right.pack_forget()

    def _physical_page_count(self):
        return len(self._pages) + (1 if self._start_right_enabled() else 0)

    def _physical_page(self, phys_index):
        """物理页（0 基）：奇数页正放（左页），偶数页倒放（右页）；从右页开始时第 1 页留空。

        未勾选“左右翻转”时所有页都正放，不插入空白页。
        """
        offset = 1 if self._start_right_enabled() else 0
        ci = phys_index - offset
        if 0 <= ci < len(self._pages):
            return self._pages[ci]
        return None

    def _total_progress_for(self, phys_index, page_frac):
        if not self._phys_weights:
            return page_frac
        idx = max(0, min(phys_index, len(self._phys_weights) - 1))
        before = sum(self._phys_weights[:idx])
        return max(0.0, min(1.0, (before + self._phys_weights[idx] * page_frac) / self._total_minutes))

    def _on_start_right_changed(self):
        self._page_index = 1 if self._start_right_enabled() else 0
        self.refresh_preview()

    def _on_flip_changed(self):
        self._sync_flip_visibility()
        self._page_index = 0
        self.refresh_preview()

    def prev_page(self):
        if self._page_index > 0:
            self._page_index -= 1
            self.refresh_preview()

    def next_page(self):
        if self._page_index + 1 < self._physical_page_count():
            self._page_index += 1
            self.refresh_preview()

    def refresh_preview(self):
        self._refresh_job = None
        try:
            layout, gcode = self._read_settings()
            text = self.txt.get("1.0", "end-1c")
            pages = layout_text_pages(self.engine, text, layout)
        except ValueError as exc:
            self.v_info.set(f"参数错误: {exc}")
            return
        except Exception as exc:
            self.v_info.set(f"生成失败: {exc}")
            return
        self._pages = pages
        offset = 1 if self._start_right_enabled() else 0
        weights = [max(estimate_minutes(p.strokes, gcode), 0.001) for p in pages]
        self._phys_weights = [0.0] * offset + weights
        self._total_minutes = max(sum(self._phys_weights), 0.001)
        total_pages = self._physical_page_count()
        self._page_index = max(0, min(self._page_index, total_pages - 1))
        result = self._physical_page(self._page_index)
        flip = self._flip_enabled() and (self._page_index % 2 == 1)  # 物理偶数页 = 右页，倒放
        self._layout = result
        self._layout_settings = layout
        self._gcode_settings = gcode
        orient = "倒放" if flip else "正放"
        if result is None:
            self._gcode_lines = []
            self._est_minutes = 0.0
            self.v_info.set(f"第 {self._page_index + 1}/{total_pages} 页（{orient}） · 空白页")
        else:
            park_x, park_y = park_point(result.lines, layout.area_h, layout.line_h)
            if flip:
                # 纸张旋转 180° 放置：坐标整体取反，原点仍是笔头所在的第一行横线开头
                flipped_strokes = [[(-x, -y) for x, y in path] for path in result.strokes]
                self._gcode_lines = strokes_to_gcode(flipped_strokes, gcode, -park_x, -park_y)
            else:
                self._gcode_lines = strokes_to_gcode(result.strokes, gcode, park_x, park_y)
            length = path_length(result.strokes)
            minutes = estimate_minutes(result.strokes, gcode)
            self._est_minutes = minutes
            missing = "无" if not result.missing else "".join(sorted(result.missing))
            self.v_info.set(
                f"第 {self._page_index + 1}/{total_pages} 页（{orient}） · 笔画 {len(result.strokes)} 段"
                f" · 路径 {length:.0f} mm · 预计 {minutes:.1f} 分钟 · {result.lines} 行 · 缺字: {missing}"
            )
        self.v_page.set(f"第 {self._page_index + 1}/{total_pages} 页（{orient}）")
        self.btn_prev_page.configure(state=tk.NORMAL if self._page_index > 0 else tk.DISABLED)
        self.btn_next_page.configure(state=tk.NORMAL if self._page_index + 1 < total_pages else tk.DISABLED)
        self._save_settings()
        self._draw_preview()

    def _draw_preview(self):
        self.canvas.delete("all")
        cfg = self._layout_settings
        if not cfg:
            return
        cw, ch = self.canvas.winfo_width(), self.canvas.winfo_height()
        if cw < 20 or ch < 20:
            return
        # 左右两页并排：左页正放，右页倒放（模拟机器上的摆放方向）
        pad = 16
        gap_mm = cfg.area_w * 0.06
        total_w = cfg.area_w * 2 + gap_mm
        total_h = cfg.area_h
        scale = min((cw - 2 * pad) / total_w, (ch - 2 * pad) / total_h)
        page_w = cfg.area_w * scale
        page_h = total_h * scale
        gap = gap_mm * scale
        ox_left = (cw - (2 * page_w + gap)) / 2
        oy = (ch - page_h) / 2
        y_top = cfg.line_h
        max_n = max(0, int(cfg.area_h / cfg.line_h + 1e-6) - 1)
        fs = cfg.line_h * cfg.font_pct / 100.0
        total_pages = self._physical_page_count()
        spread_start = (self._page_index // 2) * 2  # 本屏左页的物理页索引（0 基）

        def draw_page(ox, rotated, content, phys_index):
            def to_canvas(x, y):
                lx = x * scale
                ly = (y_top - y) * scale
                if rotated:
                    return (ox + page_w - lx, oy + page_h - ly)
                return (ox + lx, oy + ly)

            current = phys_index == self._page_index
            self.canvas.create_rectangle(
                ox, oy, ox + page_w, oy + page_h,
                outline="#3b82f6" if current else "#d1d5db", width=2 if current else 1,
            )
            green_rows = self._writing_rows_done if phys_index == self._writing_page_index else 0
            n = 0
            while n <= max_n:
                p1 = to_canvas(0, -n * cfg.line_h)
                p2 = to_canvas(cfg.area_w, -n * cfg.line_h)
                self.canvas.create_line(
                    p1[0], p1[1], p2[0], p2[1],
                    fill="#22c55e" if n < green_rows else "#e5e7eb", width=2 if n < green_rows else 1,
                )
                n += 1
            rx, ry = to_canvas(0, 0)
            self.canvas.create_oval(
                rx - 3, ry - 3, rx + 3, ry + 3,
                fill="#ef4444" if current else "#fca5a5", outline="",
            )
            if content is not None:
                for path in content.strokes:
                    coords = []
                    ay = 0.0
                    for x, y in path:
                        coords.extend(to_canvas(x, y))
                        ay += y
                    ay /= max(len(path), 1)
                    row = int(round((fs * 0.38 - ay) / cfg.line_h))
                    written = green_rows > 0 and 0 <= row < green_rows
                    self.canvas.create_line(
                        *coords, fill="#16a34a" if written else "#2563eb",
                        width=1.2, capstyle=tk.ROUND, joinstyle=tk.ROUND,
                    )

        left_idx = spread_start
        right_idx = spread_start + 1
        left_content = self._physical_page(left_idx) if left_idx < total_pages else None
        right_content = self._physical_page(right_idx) if right_idx < total_pages else None
        draw_page(ox_left, False, left_content, left_idx)
        draw_page(ox_left + page_w + gap, False, right_content, right_idx)
        if oy >= 24:
            cap_font = ("Microsoft YaHei UI", 9)
            self.canvas.create_text(
                ox_left, oy - 6, anchor="sw", text="左页 · 正放", fill="#9ca3af", font=cap_font,
            )
            self.canvas.create_text(
                ox_left + page_w + gap, oy - 6, anchor="sw",
                text="右页 · 倒放" if self._flip_enabled() else "右页 · 正放",
                fill="#9ca3af", font=cap_font,
            )

    # ---------------- 串口 ----------------
    def _pick_port(self):
        """按 上次端口 → COM8 → 其余端口 的顺序逐个探测，返回第一台 GRBL 设备。"""
        ports = self.sender.ports()
        ordered = []
        for preferred in (self._port, "COM8"):
            if preferred in ports and preferred not in ordered:
                ordered.append(preferred)
        ordered += [p for p in ports if p not in ordered]
        for port in ordered:
            if self.sender.probe_grbl(port):
                return port
        return None

    def _set_conn_color(self, connected):
        if connected:
            self.btn_conn.configure(fg_color="#22c55e", hover_color="#16a34a")
        else:
            self.btn_conn.configure(fg_color="#6b7280", hover_color="#565e6b")

    def _set_alarm_visual(self, alarm):
        self._alarm = alarm
        if alarm:
            self.btn_alarm.configure(fg_color="#ef4444", hover_color="#dc2626")
        else:
            self.btn_alarm.configure(fg_color="#6b7280", hover_color="#565e6b")

    def _start_alarm_poll(self):
        self._poll_gen += 1
        gen = self._poll_gen

        def worker():
            while self.sender.connected and gen == self._poll_gen:
                if not self.sender.busy:
                    st = ""
                    try:
                        with self._io_lock:
                            if not self.sender.busy:
                                st = self.sender.query_status(timeout=0.4)
                    except Exception:
                        pass
                    alarm = st.startswith("<Alarm") or "ALARM" in st
                    if gen == self._poll_gen and alarm != self._alarm:
                        self.after(0, lambda a=alarm: self._set_alarm_visual(a) if gen == self._poll_gen else None)
                time.sleep(0.7)

        threading.Thread(target=worker, daemon=True).start()

    def _style_send_button(self, enabled):
        if enabled:
            self.btn_send.configure(
                fg_color="#3b82f6", hover_color="#2563eb", text_color="#ffffff", text_color_disabled="#ffffff",
            )
        else:
            self.btn_send.configure(
                fg_color="#bfdbfe", hover_color="#bfdbfe", text_color="#f8fbff", text_color_disabled="#f8fbff",
            )

    def _update_machine_buttons(self):
        conn = self.sender.connected
        idle_state = tk.NORMAL if conn else tk.DISABLED
        for b in (self.btn_send, self.btn_status, self.btn_alarm):
            b.configure(state=idle_state)
        for b in (self.btn_pause, self.btn_resume, self.btn_stop):
            b.configure(state=tk.DISABLED)
        self._style_send_button(conn)

    def toggle_connect(self):
        if self.sender.connected:
            self._poll_gen += 1
            self.sender.disconnect()
            self._set_conn_color(False)
            self._set_alarm_visual(False)
            self._update_machine_buttons()
            self.v_status.set("已断开连接")
            return
        if not self.sender.available():
            messagebox.showerror("缺少依赖", "未安装 pyserial，无法直接发送。\n请执行：pip install pyserial\n或者保存 G 代码后用 Candle 执行。")
            return
        self.v_status.set("正在查找 GRBL 设备...")
        self.update_idletasks()
        port = self._pick_port()
        if not port:
            ports = self.sender.ports()
            self.v_status.set("未找到 GRBL 设备")
            detail = "、".join(ports) if ports else "无可用串口"
            messagebox.showerror("未找到机器", f"未在任何串口上检测到 GRBL 设备（检测过的串口：{detail}）。\n\n请确认机器已通电、USB 线已连接，且串口没有被 Candle 等其他软件占用。")
            return
        baud = 115200
        try:
            self.sender.connect(port, baud)
        except Exception as exc:
            self.v_status.set("连接失败")
            messagebox.showerror("连接失败", f"无法打开 {port}: {exc}\n\n请确认机器已通电，且串口没有被 Candle 等其他软件占用。")
            return
        if port != self._port:
            self._port = port
            self._save_settings()
        self._set_conn_color(True)
        self._set_alarm_visual(False)
        self._update_machine_buttons()
        self._start_alarm_poll()
        try:
            with self._io_lock:
                settings = self.sender.send_line("$$")
            for axis, code in (("X", "$130"), ("Y", "$131"), ("Z", "$132")):
                m = re.search(re.escape(code) + r"=([\d.]+)", settings)
                if m:
                    self._travel[axis] = float(m.group(1))
            rates = []
            for code in ("$110", "$111"):
                m = re.search(re.escape(code) + r"=([\d.]+)", settings)
                if m:
                    rates.append(float(m.group(1)))
            if rates:
                self._max_feed = min(rates)
                self._update_speed_text()
        except Exception:
            pass
        self.v_status.set(f"已连接 {port} @ {baud}。把笔头移到第一行横线开头后点“书写”")

    def show_status(self):
        if not self.sender.connected:
            messagebox.showinfo("未连接", "请先连接机器。")
            return
        try:
            with self._io_lock:
                st = self.sender.query_status()
        except Exception as exc:
            messagebox.showerror("查询失败", str(exc))
            return
        if not st:
            self.v_status.set("查询状态超时")
            return
        m = re.search(r"MPos:([-\d.]+),([-\d.]+),([-\d.]+)", st)
        parts = st.strip("<>").split("|")
        state = parts[0] if parts else ""
        self._set_alarm_visual(state.lower().startswith("alarm"))
        if m:
            x, y, z = m.group(1), m.group(2), m.group(3)
            self.v_status.set(f"状态 {state} · X={x} Y={y} Z={z}")
        else:
            self.v_status.set(st)

    def clear_alarm(self):
        if not self.sender.connected:
            return
        try:
            with self._io_lock:
                resp = self.sender.send_line("$X")
        except Exception as exc:
            messagebox.showerror("清除报警失败", str(exc))
            return
        self.v_status.set(f"已发送 $X 清除报警 → {resp}")
        if "ok" in resp.lower():
            self._set_alarm_visual(False)

    def _ask_next_page(self, page_no, total):
        dlg = ctk.CTkToplevel(self)
        dlg.title("换纸")
        dlg.transient(self)
        dlg.resizable(False, False)
        dlg.configure(fg_color="#eef1f5")
        result = {"ok": False}
        ctk.CTkLabel(
            dlg,
            text=(
                f"第 {page_no}/{total} 页书写完成。\n"
                "请换纸并旋转到对应方向，把笔头移到第一行横线开头，\n"
                "然后点击“继续”。"
            ),
            font=self._font, text_color="#1f2933", justify="left",
        ).pack(padx=20, pady=(18, 12))
        row = ctk.CTkFrame(dlg, fg_color="transparent")
        row.pack(pady=(0, 16))

        def close(v):
            result["ok"] = v
            dlg.destroy()

        ctk.CTkButton(
            row, text="继续", command=lambda: close(True), width=90, height=34, corner_radius=6,
            font=self._font, fg_color="#3b82f6", hover_color="#2563eb", text_color="#ffffff",
        ).pack(side=tk.LEFT, padx=6)
        ctk.CTkButton(
            row, text="取消", command=lambda: close(False), width=90, height=34, corner_radius=6,
            font=self._font, fg_color="#e8ebf0", hover_color="#d7dbe2", text_color="#1f2933",
        ).pack(side=tk.LEFT, padx=6)
        dlg.protocol("WM_DELETE_WINDOW", lambda: close(False))
        dlg.update_idletasks()
        x = self.winfo_rootx() + (self.winfo_width() - dlg.winfo_width()) // 2
        y = self.winfo_rooty() + (self.winfo_height() - dlg.winfo_height()) // 2
        dlg.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        dlg.grab_set()
        self.wait_window(dlg)
        return result["ok"]

    def send_job(self, confirm=True):
        if not self.sender.connected:
            messagebox.showinfo("未连接", "请先在上方选择串口并点击“连接”。")
            return
        if self.sender.busy:
            return
        self.refresh_preview()
        if not self._gcode_lines or not self._layout or not self._layout.strokes:
            messagebox.showwarning("没有内容", "当前没有可发送的笔画。")
            return
        if confirm and self._layout.missing:
            if not messagebox.askokcancel("有缺字", "以下字符没有字形会被跳过：\n" + "".join(sorted(self._layout.missing)) + "\n\n继续发送？"):
                return
        xs = [p[0] for s in self._layout.strokes for p in s]
        ys = [p[1] for s in self._layout.strokes for p in s]
        if xs and ys:
            max_x = max(xs)
            depth_y = max(abs(min(ys)), abs(max(ys)))
            if max_x > self._travel["X"] or depth_y > self._travel["Y"]:
                messagebox.showerror(
                    "超出机器行程",
                    f"路径范围 X≤{max_x:.1f}、Y 向下 {depth_y:.1f} mm，超过机器行程 "
                    f"X={self._travel['X']:.0f} Y={self._travel['Y']:.0f}。\n"
                    "请减小纸张尺寸或字号后再试。",
                )
                return
        if confirm and not messagebox.askokcancel(
            "开始写字",
            "请确认：笔头已移到第一行横线开头、处于自然抬起状态。",
        ):
            return

        self._set_busy(True)
        self._writing_page_index = self._page_index
        self._writing_rows_done = 0
        self._set_progress(self._total_progress_for(self._page_index, 0.0))
        self._draw_preview()
        self.v_status.set("设置原点…")
        self.update_idletasks()
        try:
            with self._io_lock:
                resp = self.sender.send_line("G92 X0 Y0 Z0")
        except Exception as exc:
            self._set_busy(False)
            self._writing_page_index = None
            self._draw_preview()
            messagebox.showerror("设置原点失败", str(exc))
            return
        if "error" in resp.lower() or "ALARM" in resp:
            self._set_busy(False)
            self._writing_page_index = None
            self._draw_preview()
            messagebox.showerror("设置原点失败", f"固件返回: {resp}\n（若机器报警，先点“报警”按钮清除）")
            return
        self.v_status.set("准备发送…")

        def on_progress(done, total):
            self.after(0, lambda: self._on_progress(done, total))

        def on_done(ok, msg):
            self.after(0, lambda: self._on_done(ok, msg))

        self.sender.send_job(self._gcode_lines, on_progress, on_done)

    def _on_progress(self, done, total):
        frac = done / total if total else 0.0
        total_frac = self._total_progress_for(self._page_index, frac)
        self._set_progress(total_frac)
        if self._writing_page_index is not None and self._layout and self._layout.lines > 0:
            rows = self._layout.lines
            rows_done = min(rows, int(frac * rows) + 1) if frac > 0 else 0
            if rows_done != self._writing_rows_done:
                self._writing_rows_done = rows_done
                if self.v_view == "render":
                    self._draw_preview()
        remaining = max(0.0, self._total_minutes * (1.0 - total_frac))
        self.v_status.set(f"正在书写… 预计还需 {remaining:.1f} 分钟")

    def _on_done(self, ok, msg):
        self._set_busy(False)
        self._writing_page_index = None
        self._writing_rows_done = 0
        self._draw_preview()
        self.v_status.set(msg)
        if ok:
            self._set_progress(1.0)
            total_pages = self._physical_page_count()
            if self._page_index + 1 < total_pages:
                self.v_status.set(f"第 {self._page_index + 1}/{total_pages} 页完成，请换纸并旋转后点击“继续”")
                if self._ask_next_page(self._page_index + 1, total_pages):
                    self._page_index += 1
                    self.refresh_preview()
                    self.send_job(confirm=False)
                else:
                    self.v_status.set(
                        f"已停在第 {self._page_index + 1}/{total_pages} 页，换好纸后点“下一页”和“书写”继续"
                    )
            else:
                self.v_status.set(msg)
                messagebox.showinfo("完成", msg)
        else:
            messagebox.showwarning("已停止", msg)

    def _set_busy(self, busy):
        conn = self.sender.connected
        idle_state = tk.NORMAL if conn and not busy else tk.DISABLED
        for b in (self.btn_send, self.btn_status, self.btn_alarm):
            b.configure(state=idle_state)
        run_state = tk.NORMAL if conn and busy else tk.DISABLED
        for b in (self.btn_pause, self.btn_resume, self.btn_stop):
            b.configure(state=run_state)
        self.btn_conn.configure(state=tk.DISABLED if busy else tk.NORMAL)
        self._style_send_button(conn and not busy)

    def pause_job(self):
        self.sender.feed_hold()
        self.v_status.set("已暂停（机器保持当前位置）")

    def resume_job(self):
        self.sender.cycle_resume()
        self.v_status.set("继续书写…")

    def stop_job(self):
        self.sender.soft_reset()
        self.v_status.set("正在停止并复位机器…")

    def on_close(self):
        try:
            self._save_settings()
            if self.sender.busy:
                self.sender.soft_reset()
            self.sender.disconnect()
        finally:
            self.destroy()


if __name__ == "__main__":
    app = App()
    app.protocol("WM_DELETE_WINDOW", app.on_close)
    app.mainloop()
