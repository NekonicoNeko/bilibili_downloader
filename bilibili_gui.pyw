#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""B站下载器图形界面（Python 3.10+，仅使用标准库 tkinter）。

本文件是 bilibili_downloader.py 的前端，不改变后端下载、去重、命名规则。
Windows 可以直接双击本 .pyw 文件打开，不弹出命令行窗口。
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk

ROOT = Path(__file__).resolve().parent
BACKEND = ROOT / 'bilibili_downloader.py'
TASK_DIR = ROOT / '.bilibili_tasks'
VIDEO_PATTERN = re.compile(r'(?i)(?<![a-zA-Z0-9])(?:BV[0-9a-zA-Z]{10}|av\d+)(?![a-zA-Z0-9])')
PARTS_PATTERN = re.compile(r'[0-9]+(?:\s*,\s*[0-9]+)*')

TYPE_LABELS = {
    '合并音视频（默认）': 'merged',
    '仅视频（无声音）': 'video',
    '仅音频（不转 MP3）': 'audio',
    '三种都下载': 'all',
}
QUALITY_LABELS = {
    '自动最高可用（默认）': None,
    '最高可用（文件名标注）': 'highest',
    '最高画质严格检查': 'highest-strict',
    '最低可用': 'lowest',
    '8K': '8k',
    '4K': '4k',
    '2K（须存在 1440P 流）': '2k',
    '1080P 60 帧': '1080p60fps',
    '1080P 高码率': '1080phigh',
    '1080P': '1080p',
    '720P': '720p',
    '480P': '480p',
    '360P': '360p',
    '全部画质': 'all',
}


def extract_unique_ids(text: str) -> list[str]:
    """允许粘贴多个 AV/BV 或网页链接；按第一次出现的顺序去重。"""
    output: list[str] = []
    seen: set[str] = set()
    for item in VIDEO_PATTERN.findall(text):
        video_id = ('BV' + item[2:]) if item[:2].lower() == 'bv' else ('av' + str(int(item[2:])))
        if video_id.lower() not in seen:
            output.append(video_id)
            seen.add(video_id.lower())
    return output


def validate_parts(value: str) -> str:
    spec = value.strip()
    if not spec:
        return ''
    if not PARTS_PATTERN.fullmatch(spec):
        raise ValueError('分 P 格式不正确。填写 1,3,5，或者留空下载所有分 P。')
    numbers = [int(x.strip()) for x in spec.split(',')]
    if not numbers or min(numbers) < 1:
        raise ValueError('分 P 编号必须从 1 开始。')
    return ','.join(str(i) for i in numbers)


def make_args(task: str, target: str, *, mode: str = 'normal',
              kind: str = 'merged', quality: str | None = None,
              includes: tuple[str, ...] = (), parts: str = '') -> list[str]:
    """无 tkinter 依赖的参数组装，方便逐项自检。"""
    commands = {'video': 'download', 'batch': 'download-txt', 'user': 'download-user',
                'list': 'download-list'}
    if task not in commands:
        raise ValueError('未知下载任务。')
    if mode not in {'normal', 'easy', 'hard'}:
        raise ValueError('未知模式。')
    if kind not in {'merged', 'video', 'audio', 'all'}:
        raise ValueError('未知媒体类型。')
    if quality is not None and quality not in {
        'highest', 'highest-strict', 'lowest', '8k', '4k', '2k', '1080p60fps',
        '1080phigh', '1080p', '720p', '480p', '360p', 'all',
    }:
        raise ValueError('未知画质。')
    if any(x not in {'bulletcomm', 'info', 'cover', 'comments'} for x in includes):
        raise ValueError('未知附加文件类型。')
    result = [commands[task], target]
    if mode == 'easy':
        result.append('--easymode')
    elif mode == 'hard':
        result.append('--hardmode')
    else:
        result.extend(['--type', kind])
        if quality:
            result.extend(['--quality', quality])
        if includes:
            result.extend(['--include', *includes])
    checked_parts = validate_parts(parts)
    if checked_parts:
        result.extend(['--P', checked_parts])
    return result


def get_console_python() -> str:
    """.pyw 常由 pythonw.exe 启动；子进程优先使用 python.exe 以捕获日志。"""
    current = Path(sys.executable)
    if current.name.lower() == 'pythonw.exe':
        sibling = current.with_name('python.exe')
        if sibling.exists():
            return str(sibling)
    return sys.executable


class BilibiliGUI:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title('B站视频下载器')
        self.root.geometry('880x760')
        self.root.minsize(770, 720)

        self.messages: queue.Queue[tuple] = queue.Queue()
        self.process: subprocess.Popen[str] | None = None
        self.busy = False
        self.stop_requested = False
        self.closing = False
        self.running_action = ''
        self.settings_window: tk.Toplevel | None = None
        self.controls: list[tk.Widget] = []
        self.session_controls: list[tk.Widget] = []

        self.video_var = tk.StringVar()
        self.txt_var = tk.StringVar()
        self.uid_var = tk.StringVar()
        self.list_var = tk.StringVar()
        self.kind_var = tk.StringVar(value=next(iter(TYPE_LABELS)))
        self.quality_var = tk.StringVar(value=next(iter(QUALITY_LABELS)))
        self.mode_var = tk.StringVar(value='normal')
        self.parts_var = tk.StringVar()
        self.bullet_var = tk.BooleanVar(value=False)
        self.info_var = tk.BooleanVar(value=False)
        self.cover_var = tk.BooleanVar(value=False)
        self.comment_var = tk.BooleanVar(value=False)
        self.status_var = tk.StringVar(value='准备就绪')
        self.resume_info_var = tk.StringVar(value='')
        self.resume_available = False
        self.env_var = tk.StringVar(value='')
        self.cookie_var = tk.StringVar(value='')
        self.mode_help_var = tk.StringVar(value='常规下载：按下面所选画质、类型和附加内容保存。')

        self._setup_style()
        self._build_ui()
        self._refresh_environment()
        self._refresh_cookie()
        self._refresh_resume()
        self._update_mode_state()
        self.root.after(120, self._drain_messages)
        self.root.protocol('WM_DELETE_WINDOW', self._on_close)

    def _setup_style(self) -> None:
        style = ttk.Style(self.root)
        available = style.theme_names()
        if os.name == 'nt' and 'vista' in available:
            style.theme_use('vista')
        elif 'clam' in available:
            style.theme_use('clam')
        try:
            self.root.option_add('*Font', '"Microsoft YaHei UI" 10')
        except tk.TclError:
            pass
        style.configure('Heading.TLabel', font=('Microsoft YaHei UI', 16, 'bold'))
        style.configure('Subtle.TLabel', foreground='#666666')
        style.configure('Start.TButton', font=('Microsoft YaHei UI', 11, 'bold'), padding=(18, 9))
        style.configure('Main.TLabelframe', padding=(12, 10))

    def _register(self, widget: tk.Widget, *, cookie: bool = False) -> tk.Widget:
        (self.session_controls if cookie else self.controls).append(widget)
        return widget

    def _build_ui(self) -> None:
        outer = ttk.Frame(self.root, padding=(17, 12))
        outer.pack(fill='both', expand=True)
        ttk.Label(outer, text='B站视频下载器', style='Heading.TLabel').pack(anchor='w')
        ttk.Label(outer, text='输入视频号、UID 或列表链接，点「开始下载」；中断可恢复。',
                  style='Subtle.TLabel').pack(anchor='w', pady=(3, 10))

        frame_input = ttk.LabelFrame(outer, text='① 下载什么', style='Main.TLabelframe')
        frame_input.pack(fill='x', pady=(0, 9))
        self.tabs = ttk.Notebook(frame_input)
        self.tabs.pack(fill='x', padx=2, pady=2)
        self._register(self.tabs)

        tab_video = ttk.Frame(self.tabs, padding=(9, 10))
        tab_batch = ttk.Frame(self.tabs, padding=(9, 10))
        tab_user = ttk.Frame(self.tabs, padding=(9, 10))
        tab_list = ttk.Frame(self.tabs, padding=(9, 10))
        self.tabs.add(tab_video, text='视频号 / 链接')
        self.tabs.add(tab_batch, text='TXT 批量')
        self.tabs.add(tab_user, text='UP 主全部投稿')
        self.tabs.add(tab_list, text='收藏夹 / 合集')

        ttk.Label(tab_video, text='粘贴 BV/AV 号或视频链接。多个视频号可直接一起粘贴：').pack(anchor='w')
        self.video_box = tk.Text(tab_video, height=2, wrap='word', relief='solid', borderwidth=1)
        self.video_box.pack(fill='x', pady=(7, 2))
        self._register(self.video_box)
        ttk.Label(tab_video, text='多个视频自动去重并批量下载；不必自己制作 TXT。',
                  style='Subtle.TLabel').pack(anchor='w', pady=(3, 0))

        row_txt = ttk.Frame(tab_batch)
        row_txt.pack(fill='x')
        ttk.Label(row_txt, text='TXT 文件：').pack(side='left')
        entry_txt = ttk.Entry(row_txt, textvariable=self.txt_var)
        entry_txt.pack(side='left', fill='x', expand=True, padx=(7, 6))
        self._register(entry_txt)
        browse_txt = ttk.Button(row_txt, text='浏览…', command=self._pick_txt)
        browse_txt.pack(side='left')
        self._register(browse_txt)
        ttk.Label(tab_batch, text='TXT 内可放多个 BV/AV 号或链接，自动识别并去重。',
                  style='Subtle.TLabel').pack(anchor='w', pady=(9, 0))

        row_uid = ttk.Frame(tab_user)
        row_uid.pack(fill='x')
        ttk.Label(row_uid, text='UP 主 UID：').pack(side='left')
        entry_uid = ttk.Entry(row_uid, textvariable=self.uid_var)
        entry_uid.pack(side='left', fill='x', expand=True, padx=(7, 0))
        self._register(entry_uid)
        ttk.Label(tab_user, text='自动保存到 download-account\\用户昵称[UID]，已有文件会尽量只补缺失项。',
                  style='Subtle.TLabel').pack(anchor='w', pady=(9, 0))

        row_list = ttk.Frame(tab_list)
        row_list.pack(fill='x')
        ttk.Label(row_list, text='列表链接：').pack(side='left')
        entry_list = ttk.Entry(row_list, textvariable=self.list_var)
        entry_list.pack(side='left', fill='x', expand=True, padx=(7, 0))
        self._register(entry_list)
        ttk.Label(tab_list, text='支持收藏夹、UP 主合集 (season)、视频列表 (series)；单独保存到 download-list。',
                  style='Subtle.TLabel').pack(anchor='w', pady=(9, 0))

        frame_options = ttk.LabelFrame(outer, text='② 下载选项', style='Main.TLabelframe')
        frame_options.pack(fill='x', pady=(0, 9))

        mode_line = ttk.Frame(frame_options)
        mode_line.pack(fill='x')
        ttk.Label(mode_line, text='模式：').pack(side='left', padx=(0, 9))
        for value, text in [('normal', '普通下载'), ('easy', '简单模式'), ('hard', '全量归档')]:
            w = ttk.Radiobutton(mode_line, text=text, variable=self.mode_var,
                                value=value, command=self._update_mode_state)
            w.pack(side='left', padx=(0, 17))
            self._register(w)
        ttk.Label(frame_options, textvariable=self.mode_help_var,
                  style='Subtle.TLabel').pack(anchor='w', pady=(3, 8))

        grid = ttk.Frame(frame_options)
        grid.pack(fill='x')
        grid.columnconfigure(1, weight=1)
        grid.columnconfigure(3, weight=1)
        ttk.Label(grid, text='文件类型：').grid(row=0, column=0, sticky='w', padx=(0, 8), pady=4)
        self.kind_combo = ttk.Combobox(grid, textvariable=self.kind_var,
                                       values=list(TYPE_LABELS), state='readonly')
        self.kind_combo.grid(row=0, column=1, sticky='ew', padx=(0, 12), pady=4)
        ttk.Label(grid, text='视频画质：').grid(row=0, column=2, sticky='w', padx=(0, 8), pady=4)
        self.quality_combo = ttk.Combobox(grid, textvariable=self.quality_var,
                                          values=list(QUALITY_LABELS), state='readonly')
        self.quality_combo.grid(row=0, column=3, sticky='ew', pady=4)
        self._register(self.kind_combo)
        self._register(self.quality_combo)

        line_extra = ttk.Frame(frame_options)
        line_extra.pack(fill='x', pady=(7, 0))
        ttk.Label(line_extra, text='附加保存：').pack(side='left', padx=(0, 8))
        self.include_checkboxes: list[ttk.Checkbutton] = []
        for label, var in [('弹幕 XML', self.bullet_var), ('视频资料 JSON', self.info_var),
                           ('封面图片', self.cover_var), ('评论数据', self.comment_var)]:
            check = ttk.Checkbutton(line_extra, text=label, variable=var)
            check.pack(side='left', padx=(0, 15))
            self.include_checkboxes.append(check)
            self._register(check)

        ttk.Label(frame_options, text='评论保存为 JSON（仅补齐评论中出现的笔记）；头像、配图、表情均只存 URL，不下载图片。',
                  style='Subtle.TLabel').pack(anchor='w', pady=(5, 0))

        line_parts = ttk.Frame(frame_options)
        line_parts.pack(fill='x', pady=(9, 0))
        ttk.Label(line_parts, text='分 P 选择：').pack(side='left', padx=(0, 8))
        parts_entry = ttk.Entry(line_parts, width=19, textvariable=self.parts_var)
        parts_entry.pack(side='left', padx=(0, 10))
        self._register(parts_entry)
        ttk.Label(line_parts, text='留空下载全部；只下指定 P 可填 1,3,5',
                  style='Subtle.TLabel').pack(side='left')

        setup_toolbar = ttk.Frame(outer)
        setup_toolbar.pack(fill='x', pady=(0, 8))
        self.setup_toggle = ttk.Button(setup_toolbar, text='登录 / 安装设置…',
                                       command=self._open_settings)
        self.setup_toggle.pack(side='left')
        ttk.Label(setup_toolbar, textvariable=self.env_var,
                  style='Subtle.TLabel').pack(side='right')

        actions = ttk.Frame(outer)
        self.actions_frame = actions
        actions.pack(fill='x', pady=(0, 9))
        self.start_btn = ttk.Button(actions, text='开始下载', style='Start.TButton',
                                     command=self._start_download)
        self.start_btn.pack(side='left')
        self.resume_btn = ttk.Button(actions, text='恢复未完成任务', command=self._resume_task,
                                     state='disabled')
        self.resume_btn.pack(side='left', padx=(8, 0))
        self.stop_btn = ttk.Button(actions, text='停止任务', command=self._request_stop,
                                    state='disabled')
        self.stop_btn.pack(side='left', padx=(8, 0))
        ttk.Button(actions, text='打开视频文件夹', command=lambda: self._open_folder('download')).pack(
            side='right', padx=(6, 0))
        ttk.Button(actions, text='打开 UP 主文件夹',
                   command=lambda: self._open_folder('download-account')).pack(side='right')
        ttk.Button(actions, text='打开列表文件夹',
                   command=lambda: self._open_folder('download-list')).pack(side='right', padx=(0, 6))

        ttk.Label(outer, textvariable=self.resume_info_var,
                  style='Subtle.TLabel').pack(anchor='w', pady=(0, 8))

        frame_log = ttk.LabelFrame(outer, text='运行日志', style='Main.TLabelframe')
        frame_log.pack(fill='both', expand=True)
        self.log = scrolledtext.ScrolledText(frame_log, height=6, state='disabled',
                                              wrap='word', font=('Consolas', 9),
                                              relief='flat', padx=7, pady=6)
        self.log.pack(fill='both', expand=True)
        footer = ttk.Frame(frame_log)
        footer.pack(fill='x', pady=(5, 0))
        ttk.Label(footer, textvariable=self.status_var).pack(side='left', fill='x', expand=True)
        ttk.Button(footer, text='复制日志', command=self._copy_log).pack(side='right')
        ttk.Button(footer, text='清空日志', command=self._clear_log).pack(side='right', padx=(0, 6))

    def _open_settings(self) -> None:
        if self.settings_window is not None and self.settings_window.winfo_exists():
            self.settings_window.lift()
            self.settings_window.focus_force()
            return
        window = tk.Toplevel(self.root)
        self.settings_window = window
        window.title('登录和安装设置')
        window.geometry('610x310')
        window.resizable(False, False)
        window.transient(self.root)
        window.protocol('WM_DELETE_WINDOW', lambda: self._close_settings())
        content = ttk.Frame(window, padding=18)
        content.pack(fill='both', expand=True)
        ttk.Label(content, text='登录 Cookie（可选）', font=('Microsoft YaHei UI', 11, 'bold')).pack(anchor='w')
        ttk.Label(content, textvariable=self.cookie_var).pack(anchor='w', pady=(8, 7))
        cookie_buttons = ttk.Frame(content)
        cookie_buttons.pack(anchor='w')
        ttk.Button(cookie_buttons, text='导入 Netscape cookies.txt…',
                   command=self._import_cookie,
                   state='disabled' if self.busy else 'normal').pack(side='left', padx=(0, 8))
        ttk.Button(cookie_buttons, text='清除保存的 Cookie',
                   command=self._clear_cookie,
                   state='disabled' if self.busy else 'normal').pack(side='left', padx=(0, 8))
        ttk.Button(cookie_buttons, text='验证登录状态',
                   command=self._verify_cookie,
                   state='disabled' if self.busy else 'normal').pack(side='left')
        ttk.Separator(content).pack(fill='x', pady=(13, 12))
        ttk.Label(content, text='下载依赖（只需安装一次）',
                  font=('Microsoft YaHei UI', 11, 'bold')).pack(anchor='w')
        ttk.Label(content, textvariable=self.env_var).pack(anchor='w', pady=(6, 7))
        dep_buttons = ttk.Frame(content)
        dep_buttons.pack(anchor='w')
        ttk.Button(dep_buttons, text='安装 / 更新 yt-dlp',
                   command=self._install_ytdlp,
                   state='disabled' if self.busy else 'normal').pack(side='left', padx=(0, 8))
        ttk.Button(dep_buttons, text='用 winget 安装 FFmpeg',
                   command=self._install_ffmpeg,
                   state='disabled' if self.busy else 'normal').pack(side='left')
        ttk.Label(content, text='安装任务的运行日志显示在主窗口里。安装 FFmpeg 后可能需要重启界面。',
                  style='Subtle.TLabel').pack(anchor='w', pady=(12, 0))
        ttk.Button(content, text='关闭', command=self._close_settings).pack(anchor='e', pady=(8, 0))

    def _close_settings(self) -> None:
        if self.settings_window is not None:
            if self.settings_window.winfo_exists():
                self.settings_window.destroy()
            self.settings_window = None

    def _pick_txt(self) -> None:
        filename = filedialog.askopenfilename(
            title='选择视频号 TXT 文件', initialdir=str(ROOT),
            filetypes=[('文本文件', '*.txt'), ('所有文件', '*.*')])
        if filename:
            self.txt_var.set(filename)

    def _refresh_cookie(self) -> None:
        cookie = ROOT / '.bilibili_session' / 'cookies.txt'
        self.cookie_var.set('登录 Cookie：已导入（不显示敏感内容）' if cookie.is_file()
                            else '登录 Cookie：未导入（可下载部分公开视频）')

    def _refresh_environment(self) -> None:
        importlib.invalidate_caches()
        try:
            has_ytdlp = importlib.util.find_spec('yt_dlp') is not None
        except (ImportError, ValueError):
            has_ytdlp = False
        has_ffmpeg = bool(shutil.which('ffmpeg') and shutil.which('ffprobe'))
        self.env_var.set(f'下载引擎：{"已安装" if has_ytdlp else "未安装"}  |  '
                         f'FFmpeg：{"已检测到" if has_ffmpeg else "未检测到"}')

    def _update_mode_state(self) -> None:
        mode = self.mode_var.get()
        descriptions = {
            'normal': '常规下载：按下面所选画质、类型和附加内容保存。',
            'easy': '简单模式：默认最高画质的合并视频；文件名无 ID/画质；不保存附加资料。',
            'hard': '全量归档：所有画质 × 三种文件类型 + 弹幕、资料、封面、评论。',
        }
        self.mode_help_var.set(descriptions.get(mode, ''))
        for widget in [self.kind_combo, self.quality_combo, *self.include_checkboxes]:
            widget.configure(state='disabled' if self.busy or mode != 'normal'
                             else ('readonly' if isinstance(widget, ttk.Combobox) else 'normal'))
        for widget in self.controls:
            if widget in [self.kind_combo, self.quality_combo, *self.include_checkboxes]:
                continue
            if widget is self.tabs:
                widget.state(['disabled'] if self.busy else ['!disabled'])
            elif widget is self.video_box:
                widget.configure(state='disabled' if self.busy else 'normal')
            else:
                widget.configure(state='disabled' if self.busy else 'normal')
        for widget in self.session_controls:
            widget.configure(state='disabled' if self.busy else 'normal')
        self.start_btn.configure(state='disabled' if self.busy else 'normal')
        self.resume_btn.configure(state='normal' if self.resume_available and not self.busy else 'disabled')
        self.stop_btn.configure(state='normal' if self.busy else 'disabled')

    def _write_log(self, message: str) -> None:
        self.log.configure(state='normal')
        self.log.insert('end', message + '\n')
        self.log.see('end')
        self.log.configure(state='disabled')

    def _clear_log(self) -> None:
        self.log.configure(state='normal')
        self.log.delete('1.0', 'end')
        self.log.configure(state='disabled')

    def _copy_log(self) -> None:
        body = self.log.get('1.0', 'end-1c')
        if body:
            self.root.clipboard_clear()
            self.root.clipboard_append(body)
            self.status_var.set('运行日志已复制。')

    def _open_folder(self, name: str) -> None:
        folder = ROOT / name
        folder.mkdir(parents=True, exist_ok=True)
        try:
            if os.name == 'nt':
                os.startfile(str(folder))  # type: ignore[attr-defined]
            elif sys.platform == 'darwin':
                subprocess.Popen(['open', str(folder)])
            else:
                subprocess.Popen(['xdg-open', str(folder)])
        except Exception as exc:
            messagebox.showerror('打开失败', f'无法打开文件夹：\n{folder}\n{exc}')

    def _make_temp_ids(self, ids: list[str]) -> Path:
        temp_dir = ROOT / '.bilibili_gui_tmp'
        temp_dir.mkdir(exist_ok=True)
        fd, name = tempfile.mkstemp(prefix='ids-', suffix='.txt', dir=str(temp_dir), text=True)
        result = Path(name)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as handle:
                handle.write('\n'.join(ids) + '\n')
        except BaseException:
            result.unlink(missing_ok=True)
            raise
        return result

    def _find_unfinished_task(self) -> dict | None:
        """Only read local checkpoint metadata; never read or expose Cookie values."""
        if not TASK_DIR.is_dir():
            return None
        try:
            paths = sorted(TASK_DIR.glob('*.json'), key=lambda p: p.stat().st_mtime,
                           reverse=True)
        except OSError:
            return None
        for path in paths:
            try:
                doc = json.loads(path.read_text(encoding='utf-8'))
                ids = doc.get('ids')
                cursor = doc.get('cursor')
                if (doc.get('version') == 3 and isinstance(ids, list)
                        and isinstance(cursor, int) and 0 <= cursor < len(ids)
                        and doc.get('status') != 'completed'
                        and re.fullmatch(r'[0-9a-f]{20}', doc.get('id', ''))
                        and path.name == doc['id'] + '.json'):
                    return doc
            except (OSError, ValueError, TypeError, AttributeError):
                continue
        return None

    def _refresh_resume(self) -> None:
        task = self._find_unfinished_task()
        self.resume_available = task is not None
        if task:
            cursor = task['cursor']
            ids = task['ids']
            kind = '上次触发风控而停止' if task.get('status') == 'blocked' else '上次中断'
            self.resume_info_var.set(
                f'可恢复：{task.get("label") or "下载任务"} | '
                f'第 {cursor + 1}/{len(ids)} 条（{kind}）')
        else:
            self.resume_info_var.set('任务中断后进度自动保存；可用「恢复未完成任务」继续。')
        if hasattr(self, 'resume_btn'):
            self.resume_btn.configure(state='normal' if self.resume_available and not self.busy
                                      else 'disabled')

    def _resume_task(self) -> None:
        if self.busy:
            return
        task = self._find_unfinished_task()
        if task is None:
            self._refresh_resume()
            messagebox.showinfo('没有未完成任务', '没有找到可恢复的任务进度。')
            return
        if not BACKEND.is_file():
            messagebox.showerror('缺少主程序', '找不到 bilibili_downloader.py。')
            return
        if task.get('status') == 'blocked':
            if not messagebox.askyesno('此前触发限流 / 风控',
                '上次任务因为 B站返回限流/风控信号而停止。\n\n'
                '请确认访问已恢复，再手动恢复任务。\n'
                '如果仍被限制，程序会再次立即终止。\n\n现在继续吗？'):
                return
        description = f'断点恢复：{task.get("label") or task["id"]}'
        self._run_command([get_console_python(), '-u', str(BACKEND),
                           'resume', task['id']],
                          action='download', description=description)

    def _start_download(self) -> None:
        if self.busy:
            return
        if not BACKEND.is_file():
            messagebox.showerror('缺少主程序', '找不到 bilibili_downloader.py。\n'
                                 '请把图形界面和主程序放在同一个文件夹。')
            return

        tmp: Path | None = None
        try:
            selected_tab = self.tabs.index('current')
            if selected_tab == 0:
                ids = extract_unique_ids(self.video_box.get('1.0', 'end'))
                if not ids:
                    raise ValueError('请先输入 BV/AV 号或 B 站视频链接。')
                if len(ids) == 1:
                    task, target = 'video', ids[0]
                else:
                    task, target = 'batch', ''
            elif selected_tab == 1:
                task = 'batch'
                target = self.txt_var.get().strip().strip('"')
                if not target or not Path(target).is_file():
                    raise ValueError('请先选择存在的 TXT 文件。')
            elif selected_tab == 2:
                task = 'user'
                target = self.uid_var.get().strip()
                if not re.fullmatch(r'[0-9]+', target) or int(target) <= 0:
                    raise ValueError('请填写正确的数字 UID。')
            else:
                task = 'list'
                target = self.list_var.get().strip()
                if not target:
                    raise ValueError('请粘贴收藏夹 / 合集 / 视频列表的完整链接。')
                # The backend validates allowed B站 hosts and URL shapes.
                if not (target.lower().startswith(('http://', 'https://', 'ml', 'www.', 'space.'))
                        or 'bilibili.com' in target.lower()):
                    raise ValueError('请填写 B站列表链接，或 ml 开头的收藏夹 ID。')

            mode = self.mode_var.get()
            kind = TYPE_LABELS[self.kind_var.get()]
            quality = QUALITY_LABELS[self.quality_var.get()]
            extras = tuple(name for name, enabled in (
                ('bulletcomm', self.bullet_var.get()),
                ('info', self.info_var.get()), ('cover', self.cover_var.get()),
                ('comments', self.comment_var.get())) if enabled)
            # 在创建临时 TXT 之前先验证全部参数。
            checked = make_args(task, target or 'placeholder', mode=mode, kind=kind,
                                quality=quality, includes=extras, parts=self.parts_var.get())
            if selected_tab == 0 and len(ids) > 1:
                tmp = self._make_temp_ids(ids)
                checked[1] = str(tmp)
            description = {'video': '单视频下载', 'batch': '批量视频下载',
                           'user': 'UP 主投稿归档', 'list': '收藏夹 / 合集归档'}[task]
            if selected_tab == 0 and len(ids) > 1:
                description += f'（{len(ids)} 个不重复视频）'
        except (ValueError, KeyError, OSError) as exc:
            if tmp:
                tmp.unlink(missing_ok=True)
            messagebox.showwarning('请检查输入', str(exc))
            return

        importlib.invalidate_caches()
        try:
            has_ytdlp = importlib.util.find_spec('yt_dlp') is not None
        except (ImportError, ValueError):
            has_ytdlp = False
        if not has_ytdlp:
            if tmp:
                tmp.unlink(missing_ok=True)
            if messagebox.askyesno('缺少下载引擎', '尚未安装 yt-dlp，无法开始下载。\n\n'
                                     '现在安装 yt-dlp 吗？安装后再点一次「开始下载」。'):
                self._install_ytdlp()
            return

        use_merged = mode in {'easy', 'hard'} or kind in {'merged', 'all'}
        if use_merged and not (shutil.which('ffmpeg') and shutil.which('ffprobe')):
            if not messagebox.askyesno('未检测到 FFmpeg',
                                       '合并音视频需要 FFmpeg。当前没有检测到它，下载可能失败。\n\n'
                                       '要继续尝试下载吗？\n（也可以先点「安装 FFmpeg」。）'):
                if tmp:
                    tmp.unlink(missing_ok=True)
                return

        self._run_command([get_console_python(), '-u', str(BACKEND), *checked],
                          action='download', description=description, temp_file=tmp)

    def _import_cookie(self) -> None:
        if self.busy or not BACKEND.is_file():
            return
        source = filedialog.askopenfilename(
            title='选择 Netscape 格式的 cookies.txt', initialdir=str(ROOT),
            filetypes=[('Cookie/TXT', '*.txt'), ('所有文件', '*.*')])
        if source:
            self._run_command([get_console_python(), '-u', str(BACKEND), 'session',
                               'set', source], action='cookie', description='导入 Cookie')

    def _clear_cookie(self) -> None:
        if self.busy or not BACKEND.is_file():
            return
        if messagebox.askyesno('清除 Cookie', '确定删除本地保存的登录 Cookie 吗？'):
            self._run_command([get_console_python(), '-u', str(BACKEND), 'session',
                               'clear'], action='cookie', description='清除 Cookie')

    def _verify_cookie(self) -> None:
        if self.busy or not BACKEND.is_file():
            return
        self._run_command([get_console_python(), '-u', str(BACKEND), 'session',
                           'verify'], action='cookie', description='验证 B站账号登录状态')

    def _install_ytdlp(self) -> None:
        if not self.busy:
            self._run_command([get_console_python(), '-u', '-m', 'pip', 'install', '-U',
                               'yt-dlp'], action='install', description='安装/更新 yt-dlp')

    def _install_ffmpeg(self) -> None:
        if self.busy:
            return
        winget = shutil.which('winget') if os.name == 'nt' else None
        if not winget:
            messagebox.showinfo('安装 FFmpeg', '当前未检测到 Windows winget。\n\n'
                                '可以打开 https://ffmpeg.org/download.html 下载适合 Windows 的版本，'
                                '然后将 ffmpeg.exe 和 ffprobe.exe 所在的文件夹加入 PATH。')
            return
        if messagebox.askyesno('安装 FFmpeg', '将使用 Windows 软件包管理器 winget 安装 FFmpeg。\n'
                                '此操作可能弹出系统安装授权提示。\n\n现在安装吗？'):
            self._run_command([winget, 'install', '--id', 'Gyan.FFmpeg', '-e',
                               '--accept-package-agreements', '--accept-source-agreements'],
                              action='ffmpeg', description='安装 FFmpeg')

    def _run_command(self, cmd: list[str], *, action: str, description: str,
                     temp_file: Path | None = None) -> None:
        if self.busy:
            if temp_file:
                temp_file.unlink(missing_ok=True)
            return
        self.busy = True
        self.stop_requested = False
        self.running_action = action
        self.status_var.set('正在运行：' + description)
        self._write_log('\n' + '=' * 54)
        self._write_log('开始：' + description)
        self._write_log('=' * 54)
        self._update_mode_state()
        self._close_settings()
        threading.Thread(target=self._worker, args=(cmd, action, temp_file), daemon=True).start()

    def _worker(self, command: list[str], action: str, tmp: Path | None) -> None:
        code: int | None = None
        error = ''
        try:
            flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
            if os.name == 'nt':
                flags |= subprocess.CREATE_NEW_PROCESS_GROUP
            env = os.environ.copy()
            env['PYTHONIOENCODING'] = 'utf-8:replace'
            env['PYTHONUNBUFFERED'] = '1'
            process = subprocess.Popen(
                command, cwd=str(ROOT), stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                text=True, encoding='utf-8', errors='replace', bufsize=1,
                creationflags=flags, env=env,
                start_new_session=(os.name != 'nt'))
            self.process = process
            if self.stop_requested:
                self._terminate_process(process)
            assert process.stdout is not None
            for line in process.stdout:
                self.messages.put(('line', line.rstrip('\r\n')))
            code = process.wait()
        except Exception as exc:
            error = f'无法启动或运行：{type(exc).__name__}: {exc}'
        finally:
            self.process = None
            if tmp is not None:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
            self.messages.put(('finished', action, code, error))

    @staticmethod
    def _terminate_process(process: subprocess.Popen[str]) -> None:
        if process.poll() is not None:
            return
        try:
            if os.name == 'nt':
                subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                               capture_output=True, timeout=8,
                               creationflags=subprocess.CREATE_NO_WINDOW)
            else:
                os.killpg(process.pid, signal.SIGTERM)
        except (OSError, subprocess.SubprocessError):
            try:
                process.kill()
            except OSError:
                pass

    def _request_stop(self) -> None:
        if not self.busy or self.stop_requested:
            return
        if not messagebox.askyesno('停止任务', '确定要停止当前任务吗？\n'
                                   '已经下载完成的文件会保留，未完成的文件可以之后继续处理。'):
            return
        self.stop_requested = True
        self.status_var.set('正在停止任务…')
        self._write_log('正在停止任务…')
        process = self.process
        if process is not None:
            threading.Thread(target=self._terminate_process, args=(process,), daemon=True).start()

    def _drain_messages(self) -> None:
        for _ in range(250):
            try:
                msg = self.messages.get_nowait()
            except queue.Empty:
                break
            if msg[0] == 'line':
                self._write_log(msg[1])
            elif msg[0] == 'finished':
                _, action, code, error = msg
                if error:
                    self._write_log('错误：' + error)
                if self.stop_requested:
                    status = '任务已停止。已完成的文件仍保留。'
                elif code == 3 and action == 'download':
                    status = '检测到限流/风控，已立即停止整批任务；已保存进度，稍后可手动恢复。'
                elif code == 0 and not error:
                    status = '完成！' if action == 'download' else '操作成功。'
                else:
                    status = f'任务结束（退出码：{code}），有失败项，请查看日志。'
                self._write_log(status)
                self.status_var.set(status)
                self.busy = False
                self.stop_requested = False
                self.running_action = ''
                self._refresh_environment()
                self._refresh_cookie()
                self._refresh_resume()
                self._update_mode_state()
                if action == 'ffmpeg' and code == 0:
                    messagebox.showinfo('FFmpeg 已安装', '安装命令已成功结束。\n'
                                        '如仍显示未检测到，请关闭窗口后重新打开，'
                                        '让程序读取新的 PATH。')
                if self.closing:
                    self.root.destroy()
                    return
        self.root.after(120, self._drain_messages)

    def _on_close(self) -> None:
        if not self.busy:
            self.root.destroy()
            return
        if messagebox.askyesno('关闭下载器', '任务还在进行。\n要停止任务并退出吗？'):
            self.closing = True
            self.stop_requested = True
            process = self.process
            if process is not None:
                threading.Thread(target=self._terminate_process, args=(process,), daemon=True).start()
            self.status_var.set('正在停止任务并关闭…')


def main() -> None:
    root = tk.Tk()
    try:
        BilibiliGUI(root)
        root.mainloop()
    except Exception as exc:
        try:
            messagebox.showerror('界面运行失败', f'{type(exc).__name__}: {exc}')
        except Exception:
            pass
        raise


if __name__ == '__main__':
    main()
