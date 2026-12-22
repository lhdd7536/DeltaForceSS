"""
多账号管理面板 - 嵌入 MainWindow 的"多账号"标签页。

管理账号列表与 WeGame 配置，按顺序调度多账号自动制造；
另含预约监控（循环执行）与每日 2 点自动补货的看门狗线程。
"""

import re
import subprocess
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog
import threading
import time
import random
import traceback
from datetime import datetime, timedelta
import os
import sys
import win32gui
import win32process
import psutil

# 项目根目录（源码/EXE 模式统一由 utils 定位）
# 先确保 utils 所在目录可导入（直接以脚本方式运行时也成立）
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.utils import project_root, load_yaml, load_ruamel, dump_yaml_rt, jitter_sleep

PROJECT_ROOT = project_root()

import pyautogui
from core import wegame_switcher
from core import replenishment
from core import debug_capture
from core import anchors
from core import foreground_watch
from core import power_control
from core import shutdown_batch


ACCOUNTS_FILE = os.path.join(PROJECT_ROOT, 'data', 'accounts.yaml')
USER_CONFIG_FILE = os.path.join(PROJECT_ROOT, 'user_config.yaml')

# 登录导航锚点超时（秒）。原 wait_before_app / wait_before_space 配置推导值
# 已改为代码内固定常量，不再由 GUI 或 accounts.yaml 控制。
WEGAME_ANCHOR_TIMEOUT = 15.0
GAME_ANCHOR_TIMEOUT = 20.0
MENU_ANCHOR_TIMEOUT = 10.0

# 登录链步骤5：遇到“更新”按钮时点击开始更新并等待。等待时长可由
# accounts.yaml 的 wegame.wait_game_update 配置（秒）；缺失/非法/≤0 回退默认。
GAME_UPDATE_WAIT_DEFAULT = 3600
GAME_UPDATE_POLL_INTERVAL = 3.0
GAME_UPDATE_PROGRESS_LOG_INTERVAL = 30.0

# 关机方式（一次性、仅内存）：''=关闭，'A'=制造完成后，'B'=制造完成且补货完成后
POWER_MODE_LABELS = (
    ('', '关闭自动关机'),
    (shutdown_batch.MODE_A, 'A：制造完成后关机'),
    (shutdown_batch.MODE_B, 'B：制造完成且补货完成后关机'),
)


def _load_yaml(path):
    data = load_ruamel(path)
    return data or {}


def _dump_yaml(path, data):
    dump_yaml_rt(path, data)


def parse_end_time(raw):
    """解析完成时间文本。

    返回 (归一化后的 'HH:MM' 或 '', 错误信息或 None)；空值（含 '—'）表示未设置。
    """
    text = (raw or '').strip().replace('：', ':')
    if text in ('', '—', '-', '--'):
        return '', None
    m = re.fullmatch(r'(\d{1,2}):(\d{1,2})', text)
    if not m:
        return None, '完成时间格式应为 HH:MM（如 08:30），留空表示未设置'
    hh, mm = int(m.group(1)), int(m.group(2))
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return None, '完成时间超出范围（00:00 - 23:59）'
    return f'{hh:02d}:{mm:02d}', None


class AccountPanel(ttk.Frame):
    """多账号管理面板"""

    def __init__(self, parent, main_window):
        super().__init__(parent)
        self.main_window = main_window
        self.stop_event = main_window.stop_event
        self.scheduler_thread = None
        self._schedule_thread = None
        self._schedule_lock = threading.Lock()
        self._user_stop = False
        self.next_cycle_time = None
        self._cycle_has_failure = False
        self._retry_count = 0
        self._max_retries = 3
        # 账号/完成时间被 GUI 修改后置位，预约监控据此重算下次执行时间
        self._schedule_dirty = False
        # 自动关机（A 制造完成后 / B 制造完成且补货完成后）：一次性预约、批次与系统计划。
        self._power = power_control.ShutdownController()
        self._power_round_seq = 0
        self._power_round_id = None
        self._power_attempt_reports = {}
        self._power_attempt_accounts = []
        self._power_attempt_error = False
        self._power_auto_closed = threading.Event()
        self._power_cancel_running = False
        # 关机方式（'' / 'A' / 'B'）与当前关机批次（core.shutdown_batch.ShutdownBatch）
        self._power_mode = ''
        self._shutdown_batch = None
        self._batch_lock = threading.RLock()
        # 批次内正在执行的任务：None / 'replenish' / 'manufacture'
        self._batch_job = None
        self._batch_timer_thread = None
        self._batch_timer_wake = threading.Event()

        self.accounts = []
        self._load_accounts()
        self._auto_run_hour = self._load_auto_hour()
        # 补货配置
        self._auto_replenish = self._load_auto_replenish()
        self._replenish_after_cycle = False
        self._build_ui()

    # ── 数据加载/保存 ──────────────────────────────────

    def _load_accounts(self):
        """从 data/accounts.yaml 加载账号和 WeGame 配置"""
        try:
            cfg = _load_yaml(ACCOUNTS_FILE)
            self.accounts = cfg.get('accounts', [])
            self.wegame_cfg = cfg.get('wegame', {})
        except Exception:
            self.accounts = []
            self.wegame_cfg = {}

    def _save_accounts(self):
        """保存账号和 WeGame 配置到 data/accounts.yaml"""
        data = {
            'accounts': self.accounts,
            'wegame': self.wegame_cfg,
        }
        os.makedirs(os.path.dirname(ACCOUNTS_FILE), exist_ok=True)
        _dump_yaml(ACCOUNTS_FILE, data)
        # 通知预约监控重新计算下次执行时间（完成时间可能已改变）
        self._schedule_dirty = True

    def _load_auto_hour(self):
        """从 user_config.yaml 加载自动执行截止小时"""
        try:
            cfg = _load_yaml(USER_CONFIG_FILE)
            return int(cfg.get('auto_run_until_hour', 10))
        except Exception:
            return 10

    def _load_auto_replenish(self):
        """从 user_config.yaml 加载自动补货配置"""
        try:
            cfg = _load_yaml(USER_CONFIG_FILE)
            return cfg.get('auto_replenish', {'enabled': False, 'threshold': 3, 'quantity': 3})
        except Exception:
            return {'enabled': False, 'threshold': 3, 'quantity': 3}

    def _save_user_config(self):
        """保存 auto_run_until_hour 与 auto_replenish 到 user_config.yaml"""
        try:
            cfg = _load_yaml(USER_CONFIG_FILE)
            cfg['auto_run_until_hour'] = self._auto_run_hour
            cfg['auto_replenish'] = {
                'enabled': self._replenish_var.get(),
                'threshold': int(self._replenish_threshold_var.get()),
                'quantity': int(self._replenish_qty_var.get()),
            }
            _dump_yaml(USER_CONFIG_FILE, cfg)
        except Exception as e:
            print(f'[多账号] 保存 auto_run_until_hour 失败: {e}')

    def _refresh_list(self):
        """刷新 Treeview 显示"""
        for row in self.tree.get_children():
            self.tree.delete(row)
        for i, acc in enumerate(self.accounts, 1):
            enabled = '是' if acc.get('enabled', True) else '否'
            pos = acc.get('click_pos', [0, 0])
            pos_str = f'{pos[0]}, {pos[1]}'
            end_time = acc.get('estimated_end', '') or ''
            scroll = acc.get('scroll_before_click', 0)
            self.tree.insert('', tk.END, values=(i, acc.get('name', ''), pos_str, scroll, enabled, end_time),
                             tags=('disabled',) if not acc.get('enabled', True) else ())

    # ── 构建界面 ───────────────────────────────────────

    def _build_ui(self):
        # ── 账号列表 ──
        list_frame = ttk.LabelFrame(self, text='账号列表', padding=4)
        list_frame.pack(fill=tk.BOTH, expand=True, pady=(0, 4))

        columns = ('#', '名称', '坐标', '滚轮', '启用', '完成时间')
        self.tree = ttk.Treeview(list_frame, columns=columns, show='headings',
                                 height=8, selectmode='browse')
        self.tree.heading('#', text='#')
        self.tree.heading('名称', text='名称')
        self.tree.heading('坐标', text='坐标')
        self.tree.heading('滚轮', text='滚轮')
        self.tree.heading('启用', text='启用')
        self.tree.heading('完成时间', text='完成时间')
        self.tree.column('#', width=30, anchor=tk.CENTER)
        self.tree.column('名称', width=120)
        self.tree.column('坐标', width=110, anchor=tk.CENTER)
        self.tree.column('滚轮', width=50, anchor=tk.CENTER)
        self.tree.column('启用', width=50, anchor=tk.CENTER)
        self.tree.column('完成时间', width=80, anchor=tk.CENTER)
        self.tree.tag_configure('disabled', foreground='gray')

        scrollbar = ttk.Scrollbar(list_frame, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        # 双击编辑
        self.tree.bind('<Double-1>', lambda e: self._edit_account())

        # ── 账号操作按钮 ──
        btn_frame = ttk.Frame(self)
        btn_frame.pack(fill=tk.X, pady=(0, 4))
        ttk.Button(btn_frame, text='+ 添加', command=self._add_account).pack(side=tk.LEFT, padx=(0, 2))
        ttk.Button(btn_frame, text='编辑', command=self._edit_account).pack(side=tk.LEFT, padx=2)
        ttk.Button(btn_frame, text='删除', command=self._delete_account).pack(side=tk.LEFT, padx=2)
        ttk.Button(btn_frame, text='↑ 上移', command=self._move_up).pack(side=tk.LEFT, padx=2)
        ttk.Button(btn_frame, text='↓ 下移', command=self._move_down).pack(side=tk.LEFT, padx=2)
        ttk.Button(btn_frame, text='启用/禁用', command=self._toggle_enabled).pack(side=tk.LEFT, padx=2)

        # ── 控制区 ──
        ctrl_frame = ttk.LabelFrame(self, text='控制面板', padding=4)
        ctrl_frame.pack(fill=tk.X, pady=(0, 4))

        ctrl_row = ttk.Frame(ctrl_frame)
        ctrl_row.pack(fill=tk.X, pady=2)
        self.btn_start = ttk.Button(ctrl_row, text='▶ 启动全部', command=self._start_scheduler)
        self.btn_start.pack(side=tk.LEFT, padx=(0, 4))
        self.btn_stop = ttk.Button(ctrl_row, text='⏹ 停止', command=self._stop_scheduler, state=tk.DISABLED)
        self.btn_stop.pack(side=tk.LEFT, padx=4)

        self.loop_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(ctrl_row, text='循环执行', variable=self.loop_var, command=self._on_loop_toggle).pack(side=tk.LEFT, padx=(10, 4))

        ttk.Label(ctrl_row, text='循环间隔(秒):').pack(side=tk.LEFT, padx=(10, 2))
        self.loop_interval_var = tk.StringVar(value=str(self.wegame_cfg.get('loop_interval', 28800)))
        ttk.Entry(ctrl_row, width=7, textvariable=self.loop_interval_var).pack(side=tk.LEFT)

        ttk.Label(ctrl_row, text='自动执行至时:').pack(side=tk.LEFT, padx=(10, 2))
        self.auto_hour_var = tk.StringVar(value=str(self._auto_run_hour))
        auto_spin = ttk.Spinbox(ctrl_row, from_=0, to=23, width=3,
                                textvariable=self.auto_hour_var, command=self._on_auto_hour_changed)
        auto_spin.pack(side=tk.LEFT)
        auto_spin.bind('<FocusOut>', lambda e: self._on_auto_hour_changed())
        auto_spin.bind('<Return>', lambda e: self._on_auto_hour_changed())

        self.next_cycle_label = ttk.Label(ctrl_row, text='', foreground='gray')
        self.next_cycle_label.pack(side=tk.LEFT, padx=(10, 0))

        # 当前运行状态
        self.status_label = ttk.Label(ctrl_frame, text='就绪', foreground='gray')
        self.status_label.pack(anchor=tk.W, pady=(2, 0))

        # ── 自动补货配置（第二行） ──
        ctrl_row2 = ttk.Frame(ctrl_frame)
        ctrl_row2.pack(fill=tk.X, pady=(0, 2))
        self._replenish_var = tk.BooleanVar(value=self._auto_replenish.get('enabled', False))
        ttk.Checkbutton(ctrl_row2, text='每日2点自动补货',
                        variable=self._replenish_var,
                        command=self._on_replenish_toggle).pack(side=tk.LEFT, padx=(0, 4))

        ttk.Label(ctrl_row2, text='阈值:').pack(side=tk.LEFT, padx=(4, 2))
        self._replenish_threshold_var = tk.StringVar(
            value=str(self._auto_replenish.get('threshold', 3)))
        ttk.Spinbox(ctrl_row2, from_=1, to=99, width=3,
                    textvariable=self._replenish_threshold_var,
                    command=self._save_user_config).pack(side=tk.LEFT)

        ttk.Label(ctrl_row2, text='补货量:').pack(side=tk.LEFT, padx=(4, 2))
        self._replenish_qty_var = tk.StringVar(
            value=str(self._auto_replenish.get('quantity', 3)))
        ttk.Spinbox(ctrl_row2, from_=1, to=99, width=3,
                    textvariable=self._replenish_qty_var,
                    command=self._save_user_config).pack(side=tk.LEFT)

        ttk.Button(ctrl_row2, text='手动补货',
                   command=self._start_replenish_cycle).pack(side=tk.LEFT, padx=(8, 0))

        # ── 关机方式：A 制造完成后 / B 制造完成且补货完成后（一次性，不写配置） ──
        ctrl_row3 = ttk.Frame(ctrl_frame)
        ctrl_row3.pack(fill=tk.X, pady=(0, 2))
        self._power_mode_var = tk.StringVar(value=POWER_MODE_LABELS[0][1])
        self.power_mode_box = ttk.Combobox(
            ctrl_row3, textvariable=self._power_mode_var, state='readonly',
            values=[label for _, label in POWER_MODE_LABELS], width=30)
        self.power_mode_box.pack(side=tk.LEFT, padx=(0, 4))
        self.power_mode_box.bind(
            '<<ComboboxSelected>>', lambda _event: self._on_power_mode_change())
        self.power_status_label = ttk.Label(ctrl_row3, text='', foreground='gray')
        self.power_status_label.pack(side=tk.LEFT, padx=(6, 4))
        self.btn_cancel_shutdown = ttk.Button(
            ctrl_row3, text='取消关机', command=self._cancel_power_shutdown)

        # ── WeGame 配置（按阶段分组，支持滚动） ──
        wg_outer = ttk.LabelFrame(self, text='WeGame 配置', padding=4)
        wg_outer.pack(fill=tk.BOTH, expand=True, pady=(0, 4))

        # 可滚动画布
        wg_canvas = tk.Canvas(wg_outer, borderwidth=0, highlightthickness=0)
        wg_scrollbar = ttk.Scrollbar(wg_outer, orient=tk.VERTICAL, command=wg_canvas.yview)
        wg_inner = ttk.Frame(wg_canvas)
        wg_inner.bind('<Configure>', lambda e: wg_canvas.configure(scrollregion=wg_canvas.bbox('all')))
        wg_canvas.create_window((0, 0), window=wg_inner, anchor='nw')
        wg_canvas.configure(yscrollcommand=wg_scrollbar.set)

        wg_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        wg_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        # 鼠标滚轮绑定（进入区域时启用，离开时禁用，避免干扰其他区域）
        def _on_mousewheel(event):
            wg_canvas.yview_scroll(int(-1 * (event.delta / 120)), 'units')
        wg_canvas.bind('<Enter>', lambda e: wg_canvas.bind_all('<MouseWheel>', _on_mousewheel))
        wg_canvas.bind('<Leave>', lambda e: wg_canvas.unbind_all('<MouseWheel>'))

        self._wg_vars = {}
        self._wait_vars = {}

        def _add_coord_row(parent, step, label, key, default):
            """添加一行坐标配置"""
            row = ttk.Frame(parent)
            row.pack(fill=tk.X, pady=1)
            ttk.Label(row, text=f'步骤{step} {label}:', width=14).pack(side=tk.LEFT)
            val = self.wegame_cfg.get(key, default)
            x_var = tk.StringVar(value=str(val[0]))
            y_var = tk.StringVar(value=str(val[1]))
            self._wg_vars[key] = (x_var, y_var)
            ttk.Entry(row, width=6, textvariable=x_var).pack(side=tk.LEFT, padx=1)
            ttk.Label(row, text=',').pack(side=tk.LEFT)
            ttk.Entry(row, width=6, textvariable=y_var).pack(side=tk.LEFT, padx=1)
            ttk.Button(row, text='获取',
                       command=lambda vx=x_var, vy=y_var: self._capture_position(vx, vy)
                       ).pack(side=tk.LEFT, padx=(4, 0))

        def _add_wait_row(parent, label, key, default):
            """添加一行等待时长配置"""
            row = ttk.Frame(parent)
            row.pack(fill=tk.X, pady=1)
            ttk.Label(row, text=label, width=14).pack(side=tk.LEFT)
            var = tk.StringVar(value=str(self.wegame_cfg.get(key, default)))
            self._wait_vars[key] = var
            ttk.Entry(row, width=6, textvariable=var).pack(side=tk.LEFT, padx=1)
            ttk.Label(row, text='秒').pack(side=tk.LEFT)

        wg_inner.columnconfigure(0, weight=1)
        wg_inner.columnconfigure(1, weight=1)

        # ── WeGame 路径（顶部整行，显眼） ──
        path_row = ttk.Frame(wg_inner)
        path_row.grid(row=0, column=0, columnspan=2, sticky='ew', pady=(0, 2))
        ttk.Label(path_row, text='WeGame 路径:', width=14).pack(side=tk.LEFT)
        self.wegame_path_var = tk.StringVar(value=self.wegame_cfg.get('wegame_path', ''))
        ttk.Entry(path_row, width=56, textvariable=self.wegame_path_var).pack(side=tk.LEFT, padx=1)
        ttk.Label(path_row, text='(留空自动检测)', foreground='gray').pack(side=tk.LEFT, padx=(6, 0))

        # ── 登录阶段（步骤 1-3），左侧 ──
        phase1 = ttk.LabelFrame(wg_inner, text='登录阶段（步骤 1-3）', padding=4)
        phase1.grid(row=1, column=0, sticky='nsew', padx=2, pady=2)
        _add_coord_row(phase1, '1', '账号管理', 'switch_account_btn_pos', [60, 60])
        ttk.Label(phase1, text='步骤2 点击账号:  从上方账号列表中选择').pack(anchor=tk.W, pady=1)
        _add_coord_row(phase1, '3', '登录按钮', 'login_btn_pos', [960, 640])

        # ── 启动阶段（步骤 4-5），左侧（登录下方） ──
        phase2 = ttk.LabelFrame(wg_inner, text='启动阶段（步骤 4-5）', padding=4)
        phase2.grid(row=2, column=0, sticky='nsew', padx=2, pady=2)
        _add_coord_row(phase2, '4', '三角洲应用', 'game_app_pos', [150, 400])
        _add_coord_row(phase2, '5', '启动按钮', 'launch_btn_pos', [960, 800])
        _add_wait_row(phase2, '     游戏更新等待:', 'wait_game_update', GAME_UPDATE_WAIT_DEFAULT)

        # ── 导航阶段（步骤 6-9），右侧 ──
        phase3 = ttk.LabelFrame(wg_inner, text='导航阶段（步骤 6-9）', padding=4)
        phase3.grid(row=1, column=1, rowspan=2, sticky='nsew', padx=2, pady=2)
        _add_coord_row(phase3, '6', '烽火地带', 'mode_btn_pos', [511, 835])
        _add_wait_row(phase3, '     游戏加载等待:', 'wait_game_launch', 80)
        ttk.Label(phase3, text='步骤7 按空格:  (自动执行，跳过开场动画)').pack(anchor=tk.W, pady=1)
        ttk.Label(phase3, text='步骤8 按 Tab:  (自动执行)').pack(anchor=tk.W, pady=1)
        _add_coord_row(phase3, '9', '特勤处入口', 'dash_entry_pos', [600, 350])
        ttk.Label(phase3, text='步骤10 自动制造:  (自动执行一轮制造检测)').pack(anchor=tk.W, pady=1)
        ttk.Label(phase3, text='步骤11 自动退出:  (taskkill 强制结束)').pack(anchor=tk.W, pady=1)

        # 保存按钮
        save_row = ttk.Frame(wg_inner)
        save_row.grid(row=3, column=0, columnspan=2, sticky='e', pady=(4, 0))
        ttk.Button(save_row, text='保存配置', command=self._save_wg_config).pack(side=tk.RIGHT)

        # 初始化列表
        self._refresh_list()
        # 启动下次执行时间刷新
        self._poll_next_cycle()

    # ── 账号管理 ───────────────────────────────────────

    def _add_account(self):
        """添加账号"""
        dialog = _AccountDialog(self, title='添加账号')
        if dialog.result:
            name, click_pos, scroll, estimated_end = dialog.result
            self.accounts.append({
                'name': name,
                'click_pos': click_pos,
                'scroll_before_click': scroll,
                'enabled': True,
                'estimated_end': estimated_end,
            })
            self._save_accounts()
            self._refresh_list()

    def _edit_account(self):
        """编辑选中的账号"""
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo('提示', '请先选择一个账号')
            return
        idx = self.tree.index(sel[0])
        acc = self.accounts[idx]

        dialog = _AccountDialog(self, title='编辑账号',
                                name=acc['name'],
                                click_pos=acc.get('click_pos', [0, 0]),
                                scroll_before_click=acc.get('scroll_before_click', 0),
                                estimated_end=acc.get('estimated_end', ''))
        if dialog.result:
            name, click_pos, scroll, estimated_end = dialog.result
            self.accounts[idx]['name'] = name
            self.accounts[idx]['click_pos'] = click_pos
            self.accounts[idx]['scroll_before_click'] = scroll
            self.accounts[idx]['estimated_end'] = estimated_end
            self._save_accounts()
            self._refresh_list()

    def _delete_account(self):
        """删除选中的账号"""
        sel = self.tree.selection()
        if not sel:
            return
        idx = self.tree.index(sel[0])
        name = self.accounts[idx].get('name', '')
        if messagebox.askyesno('确认', f'确定删除账号 "{name}"？'):
            del self.accounts[idx]
            self._save_accounts()
            self._refresh_list()

    def _move_up(self):
        sel = self.tree.selection()
        if not sel:
            return
        idx = self.tree.index(sel[0])
        if idx <= 0:
            return
        self.accounts[idx], self.accounts[idx - 1] = self.accounts[idx - 1], self.accounts[idx]
        self._save_accounts()
        self._refresh_list()
        self.tree.selection_set(self.tree.get_children()[idx - 1])

    def _move_down(self):
        sel = self.tree.selection()
        if not sel:
            return
        idx = self.tree.index(sel[0])
        if idx >= len(self.accounts) - 1:
            return
        self.accounts[idx], self.accounts[idx + 1] = self.accounts[idx + 1], self.accounts[idx]
        self._save_accounts()
        self._refresh_list()
        self.tree.selection_set(self.tree.get_children()[idx + 1])

    def _toggle_enabled(self):
        """切换选中账号的启用/禁用状态"""
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo('提示', '请先选择一个账号')
            return
        idx = self.tree.index(sel[0])
        self.accounts[idx]['enabled'] = not self.accounts[idx].get('enabled', True)
        status = '启用' if self.accounts[idx]['enabled'] else '禁用'
        print(f'[多账号] 账号 "{self.accounts[idx]["name"]}" 已{status}')
        self._save_accounts()
        self._refresh_list()

    # ── 自动执行时段 ────────────────────────────────────

    def _on_auto_hour_changed(self):
        """保存 auto_run_until_hour 到 user_config.yaml"""
        try:
            val = int(self.auto_hour_var.get())
            self._auto_run_hour = max(0, min(23, val))
            self.auto_hour_var.set(str(self._auto_run_hour))
            self._save_user_config()
            print(f'[多账号] 自动执行截止时已设为 {self._auto_run_hour} 时')
        except ValueError:
            pass

    def _on_replenish_toggle(self):
        """自动补货勾选切换时记录日志并保存"""
        enabled = self._replenish_var.get()
        if enabled:
            print('[多账号] 每日2点自动补货已启用')
        else:
            print('[多账号] 每日自动补货已禁用')
        self._save_user_config()

    # ── WeGame 配置 ────────────────────────────────────

    def _save_wg_config(self):
        """保存 WeGame 配置（全部坐标字段 + 等待时长）"""
        try:
            # 保存所有坐标字段
            coord_keys = [
                'switch_account_btn_pos', 'login_btn_pos', 'game_app_pos',
                'launch_btn_pos', 'mode_btn_pos', 'dash_entry_pos',
            ]
            for key in coord_keys:
                if key in self._wg_vars:
                    x_var, y_var = self._wg_vars[key]
                    self.wegame_cfg[key] = [int(x_var.get()), int(y_var.get())]

            # 保存等待时长
            for key in self._wait_vars:
                try:
                    self.wegame_cfg[key] = int(self._wait_vars[key].get())
                except ValueError:
                    pass

            self.wegame_cfg['loop_interval'] = int(self.loop_interval_var.get())
            # exit_method 不在 GUI 显示（无退出阶段），保留 yaml 原值，可手动编辑 accounts.yaml
            self.wegame_cfg['wegame_path'] = self.wegame_path_var.get()
            self._save_accounts()
            print('[多账号] WeGame 配置已保存')
        except ValueError:
            messagebox.showerror('错误', '坐标必须为数字')

    def _capture_position(self, entry_x, entry_y):
        """3 秒后捕获鼠标位置（不阻塞 GUI）"""
        def capture():
            for i in range(3, 0, -1):
                self.status_label.config(text=f'捕获中: {i} 秒后将鼠标移到目标位置...', foreground='blue')
                jitter_sleep(1)
            x, y = pyautogui.position()
            self.after(0, lambda: entry_x.set(str(x)))
            self.after(0, lambda: entry_y.set(str(y)))
            self.after(0, lambda: self.status_label.config(text=f'已捕获: ({x}, {y})', foreground='green'))

        threading.Thread(target=capture, daemon=True).start()

    # ── 调度控制 ───────────────────────────────────────

    @property
    def _is_running(self):
        return self.scheduler_thread is not None and self.scheduler_thread.is_alive()

    @property
    def _is_monitoring(self):
        return self._schedule_thread is not None and self._schedule_thread.is_alive()

    def _begin_power_round(self):
        """为一项新任务准备关机绑定；返回轮次/批次 ID，被阻止时返回 None。"""
        ctl = power_control.ShutdownController
        state = self._power_snapshot().state
        batch = self._shutdown_batch
        if state == ctl.BOUND and batch is not None:
            # 本批次先跑了补货（补货时已绑定）；制造的仍是同一个批次 id
            return self._power_round_id
        if state not in (ctl.IDLE, ctl.ARMED):
            print(f'[关机] 当前状态（{state}）不允许启动新的任务')
            return None
        self._power_round_seq += 1
        round_id = self._power_round_seq
        bound = self._power.begin_round(round_id)
        self._power_round_id = round_id
        if batch is not None:
            batch.batch_id = round_id
        self._power_attempt_reports = {}
        self._power_attempt_accounts = []
        self._power_attempt_error = False
        if bound:
            print(f'[关机] 本批次已绑定关机预约（批次 {round_id}），重试仍属于本批次')
        return round_id

    # ── 循环执行（预约监控） ─────────────────────────────

    def _on_loop_toggle(self):
        """循环执行复选框切换：启动/停止预约监控"""
        if self.loop_var.get():
            state = self._power_snapshot().state
            ctl = power_control.ShutdownController
            if state in (ctl.BOUND, ctl.SCHEDULING, ctl.SCHEDULED):
                print('[关机] 已预约本轮结束后关机，不能继续开启下一轮预约监控')
                self.loop_var.set(False)
                return
            if self._is_running:
                print('[多账号] 当前正在执行，预约将在本轮完成后生效')
                return
            if self._is_monitoring:
                return
            self._start_schedule_monitor()
        else:
            self._stop_schedule_monitor()
            self._abort_batch_without_manufacture('已取消循环执行，批次没有制造来源')

    def _replenish_watchdog(self):
        """2 点定时器：休眠到每天 2:00，检查补货条件"""
        while not self._user_stop:
            now = datetime.now()
            next_2am = now.replace(hour=2, minute=0, second=0, microsecond=0)
            if now >= next_2am:
                next_2am += timedelta(days=1)
            sleep_seconds = (next_2am - now).total_seconds()

            # 可中断休眠到下次 2:00
            if self._wait_check(sleep_seconds):
                return

            # 读取最新配置
            self._auto_replenish = self._load_auto_replenish()
            if not self._auto_replenish.get('enabled', False):
                print('[补货] 自动补货未启用，跳过')
                self._void_shutdown_batch_replenish()
                continue

            print(f'[补货] 2:00 定时触发，检查调度状态...')
            self._handle_replenish_due()

    def _schedule_monitor_thread(self):
        """预约监控：等待 → 弹窗确认 → 启动一轮 → 重复"""
        try:
            while (self.loop_var.get() and not self._user_stop
                   and not self._power_auto_closed.is_set()):
                self._load_accounts()
                accounts = [a for a in self.accounts if a.get('enabled', True)]
                if not accounts:
                    print('[多账号] 没有已启用的账号，预约监控退出')
                    break

                # 计算下次执行时间
                next_ts = self._calc_next_cycle_time(accounts)
                remaining = max(0, next_ts - time.time())
                self.next_cycle_time = next_ts

                if remaining > 1:
                    print(f'[多账号] 预约等待：距下次执行还有 {remaining:.0f} 秒')
                    self.after(0, lambda: self.status_label.config(text='预约等待中...', foreground='orange'))
                    # 可中断等待，同时检测循环执行是否被取消
                    interval = 0.5
                    waited = 0
                    while waited < remaining:
                        if (self._user_stop or not self.loop_var.get()
                                or self._power_auto_closed.is_set()):
                            return
                        if self._schedule_dirty:
                            break
                        jitter_sleep(interval)
                        waited += interval
                    if self._schedule_dirty:
                        # 完成时间/账号列表在 GUI 中被修改，重新计算
                        self._schedule_dirty = False
                        print('[多账号] 账号配置已变更，重新计算下次执行时间')
                        continue
                elif remaining > 0:
                    jitter_sleep(1)

                if (self._user_stop or not self.loop_var.get()
                        or self._power_auto_closed.is_set()):
                    return

                # 弹窗确认（auto_run_until_hour 之前自动执行，不弹窗）
                now_hour = datetime.now().hour
                if now_hour <= self._auto_run_hour:
                    print(f'[多账号] {self._auto_run_hour} 时前自动执行，跳过弹窗')
                elif not self._confirm_next_cycle():
                    self._abort_batch_without_manufacture('已取消本轮预约制造')
                    break

                # 到点：交给统一入口。存在关机批次时由批次状态机决定顺序
                self._handle_manufacture_due()

                # 这一轮到点是交给了关机批次，还是普通一轮？
                # 若批次是“本轮已经开跑之后才选”的，则本轮不属于它，不能卡在等批次里。
                batch_now = self._shutdown_batch
                round_claims_batch = (batch_now is not None
                                      and batch_now.manufacture_state != 'waiting_due')

                # 等待本轮（含自动重试链）结束
                while self._is_running:
                    if (self._user_stop or not self.loop_var.get()
                            or self._power_auto_closed.is_set()):
                        return
                    jitter_sleep(1)

                if self._user_stop:
                    return

                # 本轮属于关机批次：之后只等批次结束（等 T_C、2:00 补货或最终关机），
                # 期间不再用 estimated_end 计算/启动下一轮制造。
                if round_claims_batch and self._shutdown_batch is not None:
                    if not self._wait_until_batch_finished():
                        return
                    continue
        finally:
            self.next_cycle_time = None
            self.after(0, lambda: self.status_label.config(text='预约已停止', foreground='gray'))
            with self._schedule_lock:
                self._schedule_thread = None

    def _get_next_run_time(self, accounts):
        """取所有账号中最晚完成时间 + 1 分钟，返回 datetime，失败返回 None"""
        now = datetime.now()
        latest = None
        for acc in accounts:
            est = acc.get('estimated_end', '') or ''
            if est and est != '—':
                try:
                    t = datetime.strptime(est, '%H:%M')
                    dt = now.replace(hour=t.hour, minute=t.minute, second=0)
                    if latest is None or dt > latest:
                        latest = dt
                except ValueError:
                    pass
        if latest is not None:
            latest += timedelta(minutes=1)
            if latest <= now:
                latest += timedelta(days=1)
        return latest

    def _calc_next_cycle_time(self, accounts):
        """计算下次执行时间戳（降级用固定间隔）"""
        next_dt = self._get_next_run_time(accounts)
        if next_dt:
            return next_dt.timestamp()
        return time.time() + int(self.wegame_cfg.get('loop_interval', 28800))

    def _start_schedule_monitor(self):
        """启动预约监控线程"""
        if self._is_monitoring:
            return
        if self._power_snapshot().state not in (
                power_control.ShutdownController.IDLE,
                power_control.ShutdownController.ARMED):
            print('[关机] 当前关机状态不允许启动预约监控')
            return
        self._power_auto_closed.clear()
        self._user_stop = False
        self.stop_event.clear()
        self._schedule_dirty = False
        self._schedule_thread = threading.Thread(target=self._schedule_monitor_thread, daemon=True)
        self._schedule_thread.start()

        if not hasattr(self, '_replenish_watchdog_thread') or not self._replenish_watchdog_thread.is_alive():
            self._replenish_watchdog_thread = threading.Thread(
                target=self._replenish_watchdog, daemon=True)
            self._replenish_watchdog_thread.start()
        print('[多账号] 预约监控已启动')
        self.after(0, lambda: self.status_label.config(text='预约监控中...', foreground='blue'))

    def _stop_schedule_monitor(self):
        """停止预约监控（loop_var 已由复选框置 False，监控线程自行退出）"""
        with self._schedule_lock:
            if self._schedule_thread:
                print('[多账号] 预约监控已停止')
            self._schedule_thread = None

    # ── 手动启动 ─────────────────────────────────────────

    def _start_one_cycle(self, round_id=None):
        """内部启动一轮制造（被预约监控调用）。重试传入原 round_id，不重新绑定。"""
        is_new_round = round_id is None
        if is_new_round:
            if self._power_auto_closed.is_set():
                print('[关机] 上一轮已终结自动任务，不再自动开始下一轮')
                return False
            batch = self._shutdown_batch
            if batch is not None and batch.manufacture_state not in (
                    'waiting_due', 'due'):
                print('[关机] 本批次只认一轮制造，不再启动下一轮')
                return False
            round_id = self._begin_power_round()
            if round_id is None:
                return False
            if batch is not None and not batch.on_manufacture_started():
                print('[关机] 批次状态不允许启动制造')
                return False
        self._power_round_id = round_id
        if is_new_round:
            self._user_stop = False
            self.stop_event.clear()
            if self._shutdown_batch is not None:
                self._batch_job = 'manufacture'
        self._set_ui_running(True)
        self.scheduler_thread = threading.Thread(target=self._run_one_cycle, daemon=True)
        self.scheduler_thread.start()
        return True

    def _start_scheduler(self):
        """手动启动全部：立即执行一轮，停止预约监控"""
        if self._is_running:
            return
        if self.main_window.worker_thread and self.main_window.worker_thread.is_alive():
            messagebox.showinfo('提示', '单账号模式正在运行，请先停止')
            return
        if not self.accounts:
            messagebox.showinfo('提示', '请先添加账号')
            return
        if self._power_snapshot().state not in (
                power_control.ShutdownController.IDLE,
                power_control.ShutdownController.ARMED):
            print('[关机] 当前关机状态禁止启动新的制造轮')
            return

        # 保存当前配置
        self._save_wg_config()
        # 停止预约监控（取消勾选，让监控线程自行退出）
        if self._is_monitoring:
            self.loop_var.set(False)

        self._power_auto_closed.clear()
        self._user_stop = False
        self.stop_event.clear()
        if not self._start_one_cycle():
            return

        # 启动补货看门狗（守护线程；是否补货由触发时的 auto_replenish.enabled 决定）
        self._replenish_watchdog_thread = threading.Thread(
            target=self._replenish_watchdog, daemon=True)
        self._replenish_watchdog_thread.start()
        print('=== 多账号调度已启动 ===')

    def _stop_scheduler(self):
        print('[多账号] 正在停止...')
        self._user_stop = True
        self.stop_event.set()
        self.status_label.config(text='正在停止...', foreground='orange')

    def _set_ui_running(self, running):
        self._refresh_power_ui()
        if running:
            self.btn_start.config(state=tk.DISABLED)
        else:
            can_start = self._power_snapshot().state in (
                power_control.ShutdownController.IDLE,
                power_control.ShutdownController.ARMED)
            self.btn_start.config(state=tk.NORMAL if can_start else tk.DISABLED)
        self.btn_stop.config(state=tk.NORMAL if running else tk.DISABLED)

    @staticmethod
    def _get_game_update_wait_seconds(wg_cfg):
        """读取 wegame.wait_game_update；缺失/非数字/≤0 回退默认 3600 秒。"""
        default = GAME_UPDATE_WAIT_DEFAULT
        try:
            value = int(wg_cfg.get('wait_game_update', default))
        except (TypeError, ValueError):
            return default
        return value if value > 0 else default

    def _wait_for_game_update_ready(self, name, timeout):
        """登录链步骤5：点击“更新”之后等待更新结束。

        返回 ('launch', None) = 按钮已恢复“启动”，调用方应点击一次启动；
        返回 ('window', hwnd) = 更新完成后游戏已自动启动，调用方直接进入步骤6；
        返回 None = 用户停止或等待超时，调用方按导航失败处理。

        每轮检查停止信号、游戏窗口是否已出现、按钮是否恢复“启动”。更新期间
        按钮显示“更新/更新中/暂停”等任何其他状态都只继续等，不重复点击。
        """
        started = time.monotonic()
        last_log_time = started
        print(f'{name}: [更新] 已点击更新，等待游戏更新完成（最长 {timeout} 秒；'
              f'按钮恢复“启动”或游戏窗口出现后继续）...')
        while True:
            if self._user_stop:
                print(f'{name}: [更新] 用户停止，放弃等待游戏更新')
                return None
            hwnd = wegame_switcher.find_window(
                wegame_switcher.GAME_CLASS, wegame_switcher.GAME_TITLE)
            elapsed = time.monotonic() - started
            if hwnd:
                print(f'{name}: [更新] 游戏窗口已出现（已等 {elapsed:.1f} 秒），'
                      f'视为更新完成并自动启动，不再点击启动')
                return 'window', hwnd
            try:
                result = anchors.detect_launch_button_state()
            except Exception as exc:
                result = anchors.LaunchButtonStateResult('unknown', f'检测异常: {exc}')
            now = time.monotonic()
            elapsed = now - started
            if result.ok and result.state == 'launch':
                print(f'{name}: [更新] 按钮已恢复“启动”（已等 {elapsed:.1f} 秒）；'
                      f'{result.detail}')
                return 'launch', None
            if elapsed >= timeout:
                print(f'{name}: [更新] 等待游戏更新超时（{timeout} 秒、'
                      f'已等 {elapsed:.1f} 秒）；最后结果：{result.detail}')
                debug_capture.snapshot(
                    'anchor_timeout', phase='timeout',
                    extra={'account': name, 'anchor': 'game_update',
                           'elapsed': round(elapsed, 2), 'detail': result.detail})
                return None
            if now - last_log_time >= GAME_UPDATE_PROGRESS_LOG_INTERVAL:
                print(f'{name}: [更新] 正在等待游戏更新（已等 {elapsed:.0f}/'
                      f'{timeout} 秒）；最后结果：{result.detail}')
                last_log_time = now
            jitter_sleep(GAME_UPDATE_POLL_INTERVAL)

    def _login_and_navigate(self, account, wg_cfg, skip_step9=False, wegame_hwnd=None):
        """步骤 1-9：完整登录导航流程，成功后返回 True。skip_step9=True 时不点击特勤处（补货用）

        登录链各等待点使用画面锚点轮询（core/anchors.py），不再“睡够固定秒数就动作”。
        WeGame/游戏内锚点超时使用代码内固定常量；锚点超时直接返回 False，不继续执行
        后续点击。wait_game_launch 是窗口出现 + 窗口可见的最晚预算，不再强制睡满；
        窗口可见后立即轮询 OCR 语义锚点。

        步骤4后等待的是“启动/更新按钮”的状态：按钮为“更新”时点击一次开始更新，
        等待更新完成（按钮恢复“启动”或游戏自行启动）后继续原启动流程。更新等待
        时长由 wg_cfg['wait_game_update'] 控制（默认 3600 秒）。

        wegame_hwnd 为 activate_wegame() 返回的 WeGame 主窗口句柄；步骤 1 点击前后
        用它识别“同 PID 的 no_active_wnd 窗口占着前台，首击只激活主窗口”的情况。
        """
        name = account.get('name', '未知')
        foreground_watch.set_game_hwnd(None)
        ui_anchor_timeout = WEGAME_ANCHOR_TIMEOUT
        game_anchor_timeout = GAME_ANCHOR_TIMEOUT
        menu_anchor_timeout = MENU_ANCHOR_TIMEOUT

        def _capture(label):
            """登录链关键点捕获：等待结束后、动作前（只由 debug_capture 开关决定是否落盘）"""
            debug_capture.snapshot(
                label, phase='before',
                extra={'account': name, 'skip_step9': skip_step9})

        def _wait(label, timeout, check):
            return self._wait_for_anchor(name, label, timeout, check)

        # 步骤 0：等待 WeGame 登录界面的橙色“登录”按钮（刚启动/置前可能还在加载）
        if not _wait('WeGame 登录按钮', ui_anchor_timeout, anchors.check_login_button):
            return False

        _capture('login_00_start')

        # 步骤 1：点击切换账号按钮（可选）
        switch_btn = wg_cfg.get('switch_account_btn_pos')
        if switch_btn:
            if not self._click_switch_account_and_wait_panel(
                    name, switch_btn, wegame_hwnd, ui_anchor_timeout):
                return False

        _capture('login_02_before_click_account')

        # 步骤 2：点击账号（scroll_before_click > 0 时先在同一位置向下滚动）
        click_pos = account.get('click_pos', [400, 300])
        scroll_times = int(account.get('scroll_before_click', 0) or 0)
        if scroll_times > 0:
            print(f'{name}: 步骤2 账号列表滚轮 {scroll_times} 次后点击 {click_pos}')
            wegame_switcher.scroll_then_click(click_pos, scroll_times)
        else:
            print(f'{name}: 步骤2 点击账号 {click_pos}')
            wegame_switcher.click_account(click_pos)

        if not _wait('登录界面就绪（登录按钮可见、账号列表已收起）',
                     ui_anchor_timeout, anchors.check_login_ready):
            return False

        _capture('login_03_before_click_login')

        # 步骤 3：点击登录按钮
        login_pos = wg_cfg.get('login_btn_pos', [960, 640])
        print(f'{name}: 步骤3 点击登录 {login_pos}')
        wegame_switcher.click_login(login_pos)

        # 步骤 4：等 WeGame 游戏入口出现 → 点击三角洲行动应用
        if not _wait('WeGame 三角洲行动入口', ui_anchor_timeout, anchors.check_game_app_tile):
            return False
        # 以前台进程为依据：若 GameInputSvc 抢前台则杀进程
        try:
            fg_hwnd = win32gui.GetForegroundWindow()
            _, fg_pid = win32process.GetWindowThreadProcessId(fg_hwnd)
            fg_title = win32gui.GetWindowText(fg_hwnd)
            fg_proc = psutil.Process(fg_pid)
            fg_name = fg_proc.name()
            print(f'{name}: 点击三角洲应用前前台进程 [PID={fg_pid}] {fg_name} - "{fg_title}"')
            if 'gameinput' in fg_name.lower():
                print(f'{name}: GameInputSvc 抢前台，自动杀进程...')
                wegame_switcher._hide_cmd('taskkill /f /im GameInputSvc.exe >nul 2>&1')
                jitter_sleep(1)
        except Exception as e:
            print(f'{name}: 获取前台进程信息失败: {e}')
        jitter_sleep(0.5)
        _capture('login_04_before_click_app')
        game_pos = wg_cfg.get('game_app_pos', [150, 400])
        wegame_switcher.click_game_app(game_pos)

        button_state = _wait('WeGame 启动/更新按钮', ui_anchor_timeout,
                             anchors.detect_launch_button_state)
        if button_state is None:
            return False

        # 步骤 5：按钮为“启动”直接点击；为“更新”时先点击一次开始更新，
        # 等更新完成（按钮恢复“启动”或游戏自行启动）后再继续原启动流程。
        launch_pos = wg_cfg.get('launch_btn_pos', [960, 800])
        prefound_hwnd = None
        if button_state.state == 'update':
            _capture('login_05_before_click_update')
            print(f'{name}: 步骤5 检测到“更新”按钮，点击开始更新 {launch_pos}')
            wegame_switcher.click_launch_btn(launch_pos)
            wait_update = self._get_game_update_wait_seconds(wg_cfg)
            outcome = self._wait_for_game_update_ready(name, wait_update)
            if outcome is None:
                return False
            kind, prefound_hwnd = outcome
            if kind == 'window':
                # 更新完成后游戏已自动启动：不再点击 WeGame 上的启动按钮。
                launch_start = time.monotonic()
            else:
                _capture('login_05_before_click_launch')
                print(f'{name}: 步骤5 更新完成，点击启动 {launch_pos}')
                wegame_switcher.click_launch_btn(launch_pos)
                launch_start = time.monotonic()
        else:
            _capture('login_05_before_click_launch')
            print(f'{name}: 步骤5 点击启动 {launch_pos}')
            wegame_switcher.click_launch_btn(launch_pos)
            launch_start = time.monotonic()

        # 步骤 6：等待游戏加载 → 点击烽火地带模式
        # wait_game_launch 是窗口出现 + 窗口可见的最晚预算，不再强制睡满：
        # ① 轮询直到窗口出现；② 只用 IsWindowVisible 等窗口显示（1s 轮询）；
        # ③ 可见且确认前台后，立即开始 OCR 语义锚点轮询，命中即点击。
        wait_launch = int(wg_cfg.get('wait_game_launch', 80))
        load_deadline = launch_start + wait_launch + game_anchor_timeout
        print(f'{name}: 等待游戏加载（最长 {wait_launch} 秒）...')
        hwnd = prefound_hwnd
        if hwnd:
            print(f'{name}: 游戏已随更新完成自动启动，跳过等待窗口出现，直接等待窗口可见...')
        else:
            while time.monotonic() - launch_start < wait_launch:
                if self._user_stop:
                    print(f'{name}: 用户停止')
                    return False
                hwnd = wegame_switcher.find_window(wegame_switcher.GAME_CLASS, wegame_switcher.GAME_TITLE)
                if hwnd:
                    elapsed = time.monotonic() - launch_start
                    print(f'{name}: 游戏窗口已出现（耗时 {elapsed:.1f} 秒），等待窗口可见...')
                    break
                elapsed = int(time.monotonic() - launch_start)
                if elapsed > 0 and elapsed % 10 == 0:
                    print(f'{name}: 等待游戏启动 {elapsed}/{wait_launch} 秒...')
                jitter_sleep(1)

        if not hwnd:
            print(f'{name}: 游戏窗口未找到，跳过')
            return False
        foreground_watch.set_game_hwnd(hwnd)

        # 就绪即走：窗口还不可见时只做廉价的 IsWindowVisible 轮询（1s），
        # 不再用“睡满 wait_launch 配额”代替加载判断。
        if not win32gui.IsWindowVisible(hwnd):
            print(f'{name}: 游戏窗口尚不可见，1s 轮询等待显示...')
        while not win32gui.IsWindowVisible(hwnd):
            if self._user_stop:
                print(f'{name}: 用户停止')
                return False
            if time.monotonic() >= load_deadline:
                print(f'{name}: 等待游戏窗口可见超时（已等 '
                      f'{time.monotonic() - launch_start:.1f}s）')
                debug_capture.snapshot(
                    'anchor_timeout', phase='timeout',
                    extra={'account': name, 'anchor': 'game_window_visible'})
                return False
            jitter_sleep(1)
        print(f'{name}: 游戏窗口已可见（耗时 {time.monotonic() - launch_start:.1f} 秒），'
              f'开始检测“烽火地带”模式位置')

        # 必须确认游戏窗口确实在前台。OCR 需 2–3 秒，期间 WeGame 的弹窗可能把前台
        # 抢走；若直接使用 OCR 开始时的截图结果点击，就会点到 WeGame 页面。
        if not self._ensure_game_foreground(name, hwnd, game_anchor_timeout):
            return False

        def _check_mode_label():
            if not self._game_is_foreground(hwnd):
                print(f'{name}: [锚点] 等待模式期间游戏失去前台（当前：{self._foreground_description()}），'
                      f'尝试重新置前')
                if not wegame_switcher.bring_to_foreground(hwnd) or not self._game_is_foreground(hwnd):
                    return anchors.AnchorResult(
                        'mode_label', False, 0.0,
                        f'前台不是游戏窗口，重新置前未成功（当前前台：{self._foreground_description()}）')
            # 等待期间未命中很常见（加载中每轮都无候选），静默 OCR 细节，
            # 由 _wait_for_anchor 按 10s 节流汇总打印“未命中”，命中时仍打印 result.detail。
            result = anchors.check_mode_label(verbose=False)
            # OCR 耗时约 2–3 秒；这期间前台可能被 WeGame 的宣传弹窗抢走。
            # 必须作废旧截图上的命中结果，否则会用过期坐标点击到 WeGame 页面。
            if result.ok and not self._game_is_foreground(hwnd):
                print(f'{name}: [锚点] OCR 完成后前台已切换为 {self._foreground_description()}，'
                      f'本次“{result.detail}”作废')
                return anchors.AnchorResult(
                    'mode_label', False, 0.0,
                    f'OCR 完成后前台已不是游戏窗口（当前：{self._foreground_description()}），结果作废')
            return result

        # 步骤 6：用 OCR 语义锚点在整屏找“烽火地带”，不依赖固定位置模板。
        # OCR 结果在点击前还要再验前台；若被切走，丢弃本轮结果重新等待/OCR。
        mode_pos = None
        for mode_attempt in range(1, 4):
            remaining = load_deadline - time.monotonic()
            if remaining <= 0:
                print(f'{name}: [锚点] 游戏加载/模式检测总超时 '
                      f'（{wait_launch}s + {game_anchor_timeout:.0f}s）')
                return False
            # 加载画面未就绪时 OCR 每次会花 2–4s；失败后再等 1s 即可，不必每 0.5s 轮询。
            mode_anchor = self._wait_for_anchor(
                name, '烽火地带 OCR 标签（前台=游戏窗口）', remaining,
                _check_mode_label, interval=1.0)
            if mode_anchor is None:
                return False
            mode_pos = mode_anchor.center
            if mode_pos is None:
                print(f'{name}: [锚点] OCR 命中但没有可用坐标，步骤6失败')
                return False
            if not self._game_is_foreground(hwnd):
                print(f'{name}: [锚点] OCR 命中后前台已切换（{self._foreground_description()}），'
                      f'丢弃本次结果并重试（第 {mode_attempt}/3 次）')
                mode_pos = None
                continue
            print(f'{name}: 步骤6 通过 OCR 锚点锁定烽火地带 {mode_pos}（bbox={mode_anchor.bbox}，'
                  f'第 {mode_attempt} 次尝试）')
            _capture('login_06_before_click_mode')
            if not self._game_is_foreground(hwnd):
                print(f'{name}: [锚点] 调试截图后前台已切换（{self._foreground_description()}），'
                      f'不点击并重试（第 {mode_attempt}/3 次）')
                mode_pos = None
                continue
            # 只需点击一次“烽火地带”；之后直接进入大厅状态轮询（无需等待后再次点击）。
            wegame_switcher.click_game_mode(mode_pos)
            print(f'{name}: 步骤6 已点击烽火地带 {mode_pos}')
            if not self._game_is_foreground(hwnd):
                print(f'{name}: [锚点] 点击后前台已切换（{self._foreground_description()}），'
                      f'转入状态等待')
            break
        else:
            print(f'{name}: [锚点] 步骤6 连续 3 次在点击前失去游戏前台，放弃该账号')
            return False
        if mode_pos is None:
            return False

        # 步骤 7：等模式切换后的状态（大厅 HUD / 活动弹窗），弹窗出现时先按空格关闭
        if not self._wait_for_game_lobby(name, game_anchor_timeout, hwnd=hwnd):
            return False
        _capture('login_07_before_tab')

        # 步骤 8：按 Tab 打开主菜单，并等待“特勤处”顶部导航锚点
        if not self._tab_and_wait_main_menu(name, menu_anchor_timeout, hwnd=hwnd):
            return False

        _capture('login_08_before_step9')

        # 步骤 9：点击特勤处（补货时跳过，由 replenishment 流程自行导航）
        if not skip_step9:
            dash_pos = wg_cfg.get('dash_entry_pos', [600, 350])
            print(f'{name}: 步骤9 点击特勤处 {dash_pos}')
            wegame_switcher.click_dash_entry(dash_pos)
        else:
            print(f'{name}: 步骤9 跳过（补货模式）')
        return True

    def _wait_check(self, seconds):
        """等待指定秒数，期间检查停止信号，返回 True=应停止"""
        interval = 0.5
        elapsed = 0
        while elapsed < seconds:
            if self._user_stop:
                return True
            jitter_sleep(interval)
            elapsed += interval
        return False

    def _game_is_foreground(self, hwnd):
        """当前前台是否为目标游戏窗口（同 hwnd 或同 PID；与 bring_to_foreground 判定一致）。"""
        try:
            fg_hwnd = win32gui.GetForegroundWindow()
            if not fg_hwnd:
                return False
            if fg_hwnd == hwnd:
                return True
            _, fg_pid = win32process.GetWindowThreadProcessId(fg_hwnd)
            _, target_pid = win32process.GetWindowThreadProcessId(hwnd)
            return bool(fg_pid) and fg_pid == target_pid
        except Exception:
            return False

    def _get_foreground_hwnd(self):
        """当前前台窗口的 hwnd；获取失败时返回 0。"""
        try:
            return int(win32gui.GetForegroundWindow() or 0)
        except Exception:
            return 0

    def _foreground_description(self):
        """前台窗口的调试描述：hwnd/pid/进程/类名/标题/visible/iconic。"""
        try:
            fg_hwnd = win32gui.GetForegroundWindow()
            if not fg_hwnd:
                return '<无前台窗口>'
            _, fg_pid = win32process.GetWindowThreadProcessId(fg_hwnd)
            try:
                fg_title = win32gui.GetWindowText(fg_hwnd)
            except Exception:
                fg_title = ''
            try:
                fg_class = win32gui.GetClassName(fg_hwnd)
            except Exception:
                fg_class = '?'
            try:
                fg_visible = bool(win32gui.IsWindowVisible(fg_hwnd))
                fg_iconic = bool(win32gui.IsIconic(fg_hwnd))
            except Exception:
                fg_visible = None
                fg_iconic = None
            try:
                fg_name = psutil.Process(fg_pid).name()
            except Exception:
                fg_name = '?'
            return (f'hwnd=0x{int(fg_hwnd):X} PID={fg_pid} {fg_name} - "{fg_title}" '
                    f'class={fg_class} visible={fg_visible} iconic={fg_iconic}')
        except Exception as exc:
            return f'<获取失败: {exc}>'

    def _click_switch_account_and_wait_panel(self, name, switch_pos, wegame_hwnd, timeout):
        """步骤 1：点击“切换账号”并等待账号下拉面板展开。

        实测点击前的前台窗口可能是同一 wegame.exe 进程的另一个窗口
        （#32770 "no_active_wnd"）——bring_to_foreground 仅比较 PID，会把它
        误判为 WeGame 主窗口已置前。这种状态下第一次点击只会激活 WeGame
        主窗口，不会展开下拉面板。若观察到“点击前前台不是主窗口、点击后
        变成主窗口”，先确认面板确实未展开，再补点一次，避免把整个超时
        预算都花在一次只用于激活窗口的点击上。
        """
        fg_before = self._get_foreground_hwnd()
        if wegame_hwnd is not None and fg_before != wegame_hwnd:
            print(f'{name}: 步骤1 点击前 WeGame 主窗口不在前台'
                  f'（当前：{self._foreground_description()}）；'
                  f'若本次点击只激活主窗口，将在面板未展开时补点一次')
        print(f'{name}: 步骤1 点击切换账号 {switch_pos}')
        wegame_switcher.click_account_management(switch_pos)
        fg_after = self._get_foreground_hwnd()
        activation_only = (
            wegame_hwnd is not None
            and fg_before != wegame_hwnd
            and fg_after == wegame_hwnd
        )
        if activation_only:
            # click_account_management 已等 1s；再给面板一点渲染时间，
            # 只有确认未展开才补点，避免把刚展开的面板点关。
            opened = self._check_account_list_open_quiet()
            if opened is not None and not opened.ok:
                jitter_sleep(1.0)
                opened = self._check_account_list_open_quiet()
            if opened is None or not opened.ok:
                print(f'{name}: 第 1 次点击只把 WeGame 主窗口切到前台、面板未展开'
                      f'（点击前前台={fg_before}，点击后前台={fg_after}），补点一次切换账号')
                wegame_switcher.click_account_management(switch_pos)
        return self._wait_for_anchor(
            name, '账号下拉面板展开', timeout,
            anchors.check_account_list_open) is not None

    @staticmethod
    def _check_account_list_open_quiet():
        """补点前检查面板是否已经展开；检测异常按“未展开”处理（不留悬空异常）。"""
        try:
            return anchors.check_account_list_open()
        except Exception:
            return None

    def _target_window_state(self, hwnd):
        """目标游戏窗口的 visible/iconic 状态（置前日志用）。"""
        try:
            visible = bool(win32gui.IsWindowVisible(hwnd))
            iconic = bool(win32gui.IsIconic(hwnd))
            return f'hwnd=0x{int(hwnd):X} visible={visible} iconic={iconic}'
        except Exception as exc:
            return f'hwnd={hwnd} <状态获取失败: {exc}>'

    def _ensure_game_foreground(self, name, hwnd, timeout):
        """反复尝试把游戏窗口置前并验证；失败/超时返回 False，不执行 OCR。"""
        started = time.monotonic()
        if self._game_is_foreground(hwnd):
            print(f'{name}: [锚点] 游戏窗口已在前台，无需置前（耗时 0.00s）')
            return True
        attempts = 0
        print(f'{name}: [锚点] 等待游戏窗口保持前台（超时 {timeout:.1f}s）')
        while True:
            if self._user_stop:
                print(f'{name}: [锚点] 用户停止，放弃置前游戏窗口')
                return False
            attempts += 1
            print(f'{name}: [锚点] 第 {attempts} 次置前开始：'
                  f'调用前前台={self._foreground_description()}；'
                  f'目标 {self._target_window_state(hwnd)}')
            ok = wegame_switcher.bring_to_foreground(hwnd)
            is_fg = self._game_is_foreground(hwnd)
            elapsed = time.monotonic() - started
            after = self._foreground_description()
            print(f'{name}: [锚点] 第 {attempts} 次置前结束：'
                  f'bring_ok={ok} 前台是游戏={is_fg} 已耗时 {elapsed:.2f}s；'
                  f'调用后前台={after}')
            if ok and is_fg:
                print(f'{name}: [锚点] 游戏窗口已置前：第 {attempts} 次、耗时 {elapsed:.2f}s')
                return True
            print(f'{name}: [锚点] 第 {attempts} 次置前失败/前台校验未通过'
                  f'（已等 {elapsed:.1f}s）；当前前台：{after}')
            if elapsed >= timeout:
                print(f'{name}: [锚点] 游戏窗口置前超时（{timeout:.1f}s），'
                      f'不做 OCR、不点击模式')
                debug_capture.snapshot(
                    'anchor_timeout', phase='timeout',
                    extra={'account': name, 'anchor': 'game_foreground',
                           'elapsed': round(elapsed, 2), 'attempts': attempts,
                           'foreground': after})
                return False
            jitter_sleep(1)

    def _detect_game_state_for(self, hwnd):
        """只在游戏窗口为前台时做大厅/弹窗判定；否则返回 unknown，避免误读其他窗口。"""
        if hwnd is not None and not self._game_is_foreground(hwnd):
            return anchors.GameStateResult(
                'unknown', 0.0, 0.0,
                f'前台不是游戏窗口，跳过状态判定（当前前台：{self._foreground_description()}）')
        try:
            return anchors.detect_game_state()
        except Exception as exc:
            return anchors.GameStateResult('unknown', 0.0, 0.0, f'检测异常: {exc}')

    def _wait_for_anchor(self, name, label, timeout, check, interval=0.5):
        """轮询画面锚点直到命中 / 超时 / 用户停止；返回 AnchorResult 或 None。

        check 为无参可调用对象，每次调用会重新抓屏并返回 AnchorResult。
        初次未命中与之后最多每 10 秒输出一次简短原因（命中/超时始终打印）；
        interval 为未命中后的轮询间隔（秒，带 ±20% 抖动）；超时只返回 None
        （并保存一张 timeout 调试截图），由调用方决定失败退出。
        """
        started = time.monotonic()
        last_log_time = 0.0
        attempts = 0
        print(f'{name}: [锚点] 开始等待「{label}」（超时 {timeout:.1f}s）')
        while True:
            if self._user_stop:
                print(f'{name}: [锚点] 用户停止，放弃等待「{label}」')
                return None
            attempts += 1
            try:
                result = check()
            except Exception as exc:
                result = anchors.AnchorResult(label, False, 0.0, f'检测异常: {exc}')
            now = time.monotonic()
            elapsed = now - started
            if result.ok:
                print(f'{name}: [锚点] 命中「{label}」：第 {attempts} 次、耗时 {elapsed:.2f}s；'
                      f'{result.detail}')
                return result
            if elapsed >= timeout:
                print(f'{name}: [锚点] 超时「{label}」：{timeout:.1f}s、尝试 {attempts} 次；'
                      f'最后结果：{result.detail}')
                debug_capture.snapshot(
                    'anchor_timeout', phase='timeout',
                    extra={'account': name, 'anchor': label,
                           'elapsed': round(elapsed, 2), 'detail': result.detail})
                return None
            if attempts == 1 or now - last_log_time >= 10.0:
                print(f'{name}: [锚点] 等待「{label}」未命中（已等 {elapsed:.1f}s，'
                      f'第 {attempts} 次）：{result.detail}')
                last_log_time = now
            jitter_sleep(interval)

    def _wait_for_game_lobby(self, name, timeout, hwnd=None, max_popup_presses=3):
        """点击模式后轮询状态：大厅 HUD 或活动弹窗。

        - 大厅：要求连续两次判定为 lobby 才返回 True；
        - 弹窗：每识别到一次按一次空格（最多 max_popup_presses 次），然后继续等大厅；
        - unknown：继续轮询；到 timeout 仍未确认大厅则返回 False（不继续后续动作）。
        """
        started = time.monotonic()
        last_log_time = 0.0
        last_foreground_attempt = 0.0
        lobby_streak = 0
        presses = 0
        print(f'{name}: [锚点] 开始等待模式切换后的状态（大厅 HUD 或活动弹窗，'
              f'超时 {timeout:.1f}s，最多空格 {max_popup_presses} 次）')
        while True:
            if self._user_stop:
                print(f'{name}: [锚点] 用户停止，放弃等待大厅')
                return False
            now = time.monotonic()
            if hwnd is not None and not self._game_is_foreground(hwnd):
                state = anchors.GameStateResult(
                    'unknown', 0.0, 0.0,
                    f'前台不是游戏窗口，暂停状态判定（当前前台：{self._foreground_description()}）')
                if now - last_foreground_attempt >= 1.0:
                    last_foreground_attempt = now
                    print(f'{name}: [锚点] 等待大厅期间前台不是游戏窗口，尝试重新置前：'
                          f'{self._foreground_description()}')
                    wegame_switcher.bring_to_foreground(hwnd)
            else:
                state = self._detect_game_state_for(hwnd)
            now = time.monotonic()
            elapsed = now - started
            if state.state == 'lobby':
                lobby_streak += 1
                if lobby_streak >= 2:
                    print(f'{name}: [锚点] 大厅已就绪（耗时 {elapsed:.2f}s）：{state.detail}')
                    return True
                print(f'{name}: [锚点] 大厅 HUD 首次命中，稍后复核：{state.detail}')
                jitter_sleep(0.35)
                continue
            lobby_streak = 0
            if state.state == 'popup' and presses < max_popup_presses:
                presses += 1
                print(f'{name}: [锚点] 检测到活动弹窗（已等 {elapsed:.2f}s）：{state.detail}；'
                      f'按空格继续（第 {presses}/{max_popup_presses} 次）')
                wegame_switcher.press_space()
                last_log_time = time.monotonic()
                continue
            if elapsed >= timeout:
                print(f'{name}: [锚点] 等待大厅超时（{timeout:.1f}s）：{state.detail}；'
                      f'已按空格 {presses} 次')
                debug_capture.snapshot(
                    'anchor_timeout', phase='timeout',
                    extra={'account': name, 'anchor': 'login_07_lobby_or_popup',
                           'elapsed': round(elapsed, 2), 'state': state.state,
                           'detail': state.detail, 'popup_presses': presses})
                return False
            if now - last_log_time >= 2.0:
                print(f'{name}: [锚点] 尚未确认大厅（已等 {elapsed:.1f}s，'
                      f'空格已按 {presses} 次）：{state.detail}')
                last_log_time = now
            jitter_sleep(0.5)

    def _tab_and_wait_main_menu(self, name, timeout, hwnd=None, max_attempts=2):
        """按 Tab 后用“特勤处”导航锚点确认主菜单；弹窗晚出现时关闭并重试。"""
        def _check_menu():
            if hwnd is not None and not self._game_is_foreground(hwnd):
                return anchors.AnchorResult(
                    'topnav_teqinchu', False, 0.0,
                    f'前台不是游戏窗口，跳过菜单锚点（当前前台：{self._foreground_description()}）')
            return anchors.check_topnav_teqinchu()

        for attempt in range(1, max_attempts + 1):
            print(f'{name}: 步骤8 按 Tab（第 {attempt}/{max_attempts} 次）')
            wegame_switcher.press_tab()
            result = self._wait_for_anchor(
                name, '主菜单顶部“特勤处”标签', timeout, _check_menu)
            if result is not None:
                return True
            if self._user_stop:
                return False
            state = self._detect_game_state_for(hwnd)
            print(f'{name}: [锚点] Tab 后未确认主菜单，当前状态={state.state}：{state.detail}')
            if attempt >= max_attempts:
                break
            if state.state == 'popup':
                if not self._wait_for_game_lobby(name, max(timeout * 2.0, 20.0), hwnd=hwnd):
                    return False
            elif state.state == 'lobby':
                continue  # Tab 可能未生效；状态仍是大厅，重试一次
            else:
                return False
        print(f'{name}: [锚点] Tab 后仍未确认主菜单，步骤8失败')
        return False

    def _poll_next_cycle(self):
        """每秒刷新下次执行时间显示（使用监控线程计算的时间）"""
        next_str = None
        if self.next_cycle_time:
            next_dt = datetime.fromtimestamp(self.next_cycle_time)
            next_str = next_dt.strftime('%H:%M:%S')
        self.next_cycle_label.config(text=f'下次执行: {next_str}' if next_str else '')
        self._refresh_power_ui()
        self.after(1000, self._poll_next_cycle)

    # ── 自动关机（A/B 关机方式与界面胶水） ──────────────

    def _power_snapshot(self):
        return self._power.snapshot()

    def power_blocks_other_work(self):
        """单账号启动等入口在预约等待/已订阅关机时禁止启动。"""
        return self._power_snapshot().state != power_control.ShutdownController.IDLE

    @staticmethod
    def _power_mode_label(mode):
        for code, label in POWER_MODE_LABELS:
            if code == mode:
                return label
        return POWER_MODE_LABELS[0][1]

    @staticmethod
    def _power_mode_from_label(label):
        for code, text in POWER_MODE_LABELS:
            if text == label:
                return code
        return None

    def _prepare_power_close(self):
        """关闭窗口前阻止迟到结果；已经交给 Windows 的计划明确保留。"""
        before = self._power_snapshot().state
        self._power_auto_closed.set()
        self._power.close()
        with self._batch_lock:
            self._shutdown_batch = None
            self._power_mode = ''
            self._batch_job = None
        self._wake_batch_timer()
        after = self._power_snapshot()
        if after.state == power_control.ShutdownController.SCHEDULED:
            print('[关机] 关闭程序不会取消已建立的 Windows 关机计划；'
                  '如需撤销必须在关闭前点击“取消关机”')
        elif before in (power_control.ShutdownController.ARMED,
                        power_control.ShutdownController.BOUND):
            print('[关机] 程序关闭，尚未提交给 Windows 的预约已撤销')

    def _refresh_power_ui(self):
        """主线程刷新；只读控制器快照，不执行任何系统命令。"""
        snap = self._power_snapshot()
        state = snap.state
        ctl = power_control.ShutdownController
        if state == ctl.IDLE and self._power_mode != '':
            # 取消/失败/完成后不保留旧的选择
            self._power_mode = ''
        self._power_mode_var.set(self._power_mode_label(self._power_mode))
        self.power_mode_box.config(
            state=tk.DISABLED if state in (ctl.SCHEDULING, ctl.SCHEDULED) else 'readonly')

        if state == ctl.ARMED:
            extra = '（本轮需制造 + 2:00 补货）' if self._power_mode == shutdown_batch.MODE_B else ''
            self.power_status_label.config(text='等待下一轮开始' + extra, foreground='blue')
        elif state == ctl.BOUND:
            if self._power_mode == shutdown_batch.MODE_B:
                text = '已预约：制造完成且 2:00 补货完成后 5 分钟关机'
            else:
                text = '已预约：制造完成后 5 分钟关机'
            self.power_status_label.config(text=text, foreground='blue')
        elif state == ctl.SCHEDULING:
            self.power_status_label.config(text='正在向 Windows 提交关机计划...', foreground='orange')
        elif state == ctl.SCHEDULED and snap.target is not None:
            now = datetime.now()
            seconds = max(0, int((snap.target - now).total_seconds()))
            if seconds <= 0:
                remain = '即将关机'
            else:
                hours, rest = divmod(seconds, 3600)
                minutes = rest // 60
                remain = f'剩余 {hours} 小时 {minutes} 分钟' if hours else f'剩余 {minutes} 分钟'
            date_str = snap.target.strftime('%m-%d %H:%M')
            self.power_status_label.config(
                text=f'已计划关机: {date_str}（{remain}）', foreground='red')
        else:
            self.power_status_label.config(text='', foreground='gray')

        if state == ctl.SCHEDULED:
            if self.btn_cancel_shutdown.winfo_manager() != 'pack':
                self.btn_cancel_shutdown.pack(side=tk.LEFT, padx=(4, 0))
            self.btn_cancel_shutdown.config(
                state=tk.DISABLED if self._power_cancel_running else tk.NORMAL)
        else:
            if self.btn_cancel_shutdown.winfo_manager() == 'pack':
                self.btn_cancel_shutdown.pack_forget()

        # 运行中的启停状态由 _set_ui_running 管理；空闲时按预约状态禁用启动。
        if not self._is_running:
            can_start = state in (ctl.IDLE, ctl.ARMED)
            self.btn_start.config(state=tk.NORMAL if can_start else tk.DISABLED)

    # ── 关机批次（A / B 两种关机方式） ─────────────────

    def _on_power_mode_change(self):
        """下拉选择关机方式：关闭 / A：制造完成后 / B：制造完成且补货完成后。"""
        ctl = power_control.ShutdownController
        label = self._power_mode_var.get()
        mode = self._power_mode_from_label(label)
        if mode is None:
            self._refresh_power_ui()
            return
        state = self._power_snapshot().state
        if mode == self._power_mode:
            return

        if mode == '':
            if state in (ctl.ARMED, ctl.BOUND):
                self._cancel_shutdown_reservation()
            elif state in (ctl.SCHEDULING, ctl.SCHEDULED):
                print('[关机] 关机计划已提交或正在提交，不能用切换方式取消，请使用“取消关机”')
            else:
                self._power_mode = ''
            self._refresh_power_ui()
            return

        if state == ctl.IDLE:
            if not self._power.arm_next_round():
                print(f'[关机] 当前状态（{state}）不能新增预约')
                self._refresh_power_ui()
                return
            self._start_new_shutdown_batch(mode)
        elif state == ctl.ARMED:
            # 尚未绑定本轮：允许在 A/B 之间改选（撤旧预约后重新武装）
            if not self._power.cancel_reservation():
                self._refresh_power_ui()
                return
            self._shutdown_batch = None
            self._wake_batch_timer()
            if not self._power.arm_next_round():
                self._power_mode = ''
                self._refresh_power_ui()
                return
            self._start_new_shutdown_batch(mode)
        else:
            print('[关机] 本轮已绑定关机预约或已计划关机，不能切换关机方式；请先取消')
        self._refresh_power_ui()

    def _start_new_shutdown_batch(self, mode):
        """选 A/B 成功后建立批次计划；此时控制器仍为 armed，首项任务启动时才绑定。"""
        try:
            enabled = bool(self._load_auto_replenish().get('enabled', False))
            batch = shutdown_batch.ShutdownBatch(
                mode, now=datetime.now(), replenish_enabled=enabled)
        except Exception as e:
            print(f'[关机] 创建关机批次失败：{e}')
            self._power_mode = ''
            self._shutdown_batch = None
            return None
        with self._batch_lock:
            self._shutdown_batch = batch
            self._batch_job = None
            self._power_mode = mode
        if mode == shutdown_batch.MODE_B:
            if batch.replenish_at is not None:
                print(f'[关机] 已选择 B（制造完成且补货完成后关机）：'
                      f'本批 02:00 补货 {batch.replenish_at:%m-%d %H:%M}')
            else:
                print('[关机] 已选择 B：自动补货未启用，本批没有补货义务')
        else:
            print('[关机] 已选择 A（制造完成后关机）')
        self._ensure_batch_timer()
        return batch

    def _cancel_shutdown_reservation(self):
        """撤销尚未提交的关机预约并解除批次；正在执行的任务不会被打断。"""
        ctl = power_control.ShutdownController
        state = self._power_snapshot().state
        if state not in (ctl.ARMED, ctl.BOUND):
            return False
        if not self._power.cancel_reservation():
            return False
        with self._batch_lock:
            self._shutdown_batch = None
            self._power_mode = ''
            self._batch_job = None
        self._wake_batch_timer()
        print('[关机] 已撤销尚未提交的关机预约（正在执行的任务继续，之后按原流程调度）')
        return True

    def _wake_batch_timer(self):
        self._batch_timer_wake.set()

    def _ensure_batch_timer(self):
        """按需启动批次截止定时器线程（没有 deadline 时只等事件唤醒）。"""
        with self._batch_lock:
            if self._shutdown_batch is None:
                self._batch_timer_wake.set()
                return
            alive = (self._batch_timer_thread is not None
                     and self._batch_timer_thread.is_alive())
            if not alive:
                self._batch_timer_thread = threading.Thread(
                    target=self._shutdown_batch_timer_loop, daemon=True,
                    name='shutdown-batch-timer')
                self._batch_timer_thread.start()
            else:
                self._batch_timer_wake.set()

    def _shutdown_batch_timer_loop(self):
        """等到批次状态机的下一个截止时刻（当前只用于“下一轮预约时间”）。"""
        while True:
            with self._batch_lock:
                batch = self._shutdown_batch
                if batch is None:
                    self._batch_timer_thread = None
                    return
                deadline = batch.next_deadline()
            if deadline is None:
                self._batch_timer_wake.wait()
                self._batch_timer_wake.clear()
                continue
            delay = (deadline - datetime.now()).total_seconds()
            if delay > 0:
                self._batch_timer_wake.wait(delay)
                self._batch_timer_wake.clear()
                continue
            with self._batch_lock:
                batch = self._shutdown_batch
                if batch is None:
                    continue
                if batch.manufacture_state != 'waiting_complete':
                    continue
                if not batch.on_manufacture_completed():
                    continue
                print('[关机] 已到下一轮预约时间，本轮制造视为完成，继续检查关机条件')
                self._pump_shutdown_batch_locked()

    def _pump_shutdown_batch_locked(self, *, ignore_running=False):
        """按状态机推进一步（调用方需持有 _batch_lock）。

        返回 'started' / 'finished' / 'waiting' / 'idle'，供调用方决定 UI 收尾。
        """
        batch = self._shutdown_batch
        if batch is None:
            return 'idle'
        if self._batch_job is not None:
            return 'waiting'
        # 普通（非批次）任务还在跑时不要并发启动批次任务；从任务 finally 里
        # 推进时（本线程即旧任务线程）由调用方传 ignore_running=True 跳过此检查。
        if not ignore_running and self._is_running:
            return 'waiting'
        action = batch.next_action()
        if action == shutdown_batch.ACTION_START_REPLENISH:
            if self._start_batch_replenish_locked(batch):
                return 'started'
            return 'waiting'
        if action == shutdown_batch.ACTION_START_MANUFACTURE:
            if self._start_one_cycle():
                return 'started'
            print('[关机] 启动本轮制造失败，批次按失败结束（不关机）')
            batch.on_manufacture_failed()
            self._finish_shutdown_batch_locked(batch, reason='启动制造失败')
            return 'finished'
        if action == shutdown_batch.ACTION_FINISH:
            self._finish_shutdown_batch_locked(batch)
            return 'finished'
        return 'waiting'

    def _start_batch_replenish_locked(self, batch):
        """启动属于关机批次的一次补货（允许 ARMED/BOUND；手动补货入口不变）。"""
        state = self._power_snapshot().state
        ctl = power_control.ShutdownController
        if state == ctl.ARMED:
            round_id = self._begin_power_round()
            if round_id is None:
                return False
        elif state != ctl.BOUND:
            print(f'[关机] 当前状态（{state}）不允许启动批次补货')
            return False
        if not batch.on_replenish_started():
            print('[关机] 批次状态不允许启动补货')
            return False
        self._batch_job = 'replenish'
        self._user_stop = False
        self.stop_event.clear()
        print('[补货] 关机批次：开始补货（完成后继续制造/关机）')
        self._set_ui_running(True)
        self.scheduler_thread = threading.Thread(
            target=self._run_replenish_cycle, daemon=True)
        self.scheduler_thread.start()
        return True

    def _finish_shutdown_batch_locked(self, batch, reason=''):
        """批次终结：只在这里结算一次关机控制器。"""
        success = batch.succeeded()
        self._batch_job = None
        try:
            result = self._power.finish_round(
                batch.batch_id, success=success, reason=reason)
        except Exception as exc:
            print(f'[关机] 批次结算异常: {exc}')
            result = None
        if result is not None and result.handled:
            # 先置自动结束事件，再清批次，避免预约监控在提交期间又开始下一轮。
            self._power_auto_closed.set()
            self._shutdown_batch = None
            self._power_mode = ''
            self._batch_timer_wake.set()
            self._replenish_after_cycle = False
            if result.scheduled:
                print(f'[关机] 本批条件已全部满足，Windows 已接受关机计划：'
                      f'{result.target:%Y-%m-%d %H:%M:%S}（完成时刻 + 5 分钟）')
            else:
                print(f'[关机] 未安排关机：{result.message}')
            self.after(0, lambda r=result: self._on_power_result_ui(r))
        else:
            self._shutdown_batch = None
            self._power_mode = ''
            self._batch_timer_wake.set()
            print('[关机] 批次已结束，但关机预约未处理（可能已被取消）')
            self.after(0, self._on_scheduler_stopped)

    def _handle_manufacture_due(self):
        """预约监控到点：无关机批次时启动普通一轮；有批次时交给状态机。"""
        with self._batch_lock:
            batch = self._shutdown_batch
            if batch is None:
                self._start_one_cycle()
                return
            if batch.on_manufacture_due():
                print('[多账号] 已到下一轮预约时间，交由关机批次处理')
            self._pump_shutdown_batch_locked()

    def _handle_replenish_due(self):
        """2:00 自动补货到点：B 批次纳入批次；否则沿用原规则。"""
        with self._batch_lock:
            batch = self._shutdown_batch
            if batch is not None:
                if batch.replenish_state in ('waiting', 'due'):
                    batch.on_replenish_due()
                    print('[补货] 2:00 到点：已纳入关机批次，按批次顺序处理')
                    self._pump_shutdown_batch_locked()
                else:
                    print('[关机] 本轮已预约/已计划自动关机，跳过本次自动补货')
                return

            if (self._power_auto_closed.is_set()
                    or self._power_snapshot().state != power_control.ShutdownController.IDLE):
                print('[关机] 本轮已预约/已计划自动关机，跳过本次自动补货')
                return
            if self._is_running:
                print('[补货] 制造进行中，等制造完成后补货')
                self._replenish_after_cycle = True
            else:
                print('[补货] 直接开始补货')
                self._start_replenish_cycle()

    def _void_shutdown_batch_replenish(self):
        """自动补货未启用时：B 批次不再等这次 2:00 补货。"""
        with self._batch_lock:
            batch = self._shutdown_batch
            if batch is None:
                return
            if batch.void_replenish():
                print('[补货] 自动补货未启用：本批次不再等待 2:00 补货')
                self._pump_shutdown_batch_locked()

    def _abort_batch_without_manufacture(self, reason):
        """循环执行被取消/弹窗拒绝：还没有制造轮的批次无法完成 → 不关机并清理。"""
        with self._batch_lock:
            batch = self._shutdown_batch
            if batch is None:
                return
            if batch.manufacture_state not in ('waiting_due', 'due'):
                return
            ctl = power_control.ShutdownController
            state = self._power_snapshot().state
            if state == ctl.ARMED:
                self._power.cancel_reservation()
                self._shutdown_batch = None
                self._power_mode = ''
                self._batch_timer_wake.set()
                print(f'[关机] {reason}：已撤销本批关机预约（不关机）')
            else:
                batch.on_manufacture_failed()
                self._finish_shutdown_batch_locked(batch, reason=reason)

    def _wait_until_batch_finished(self):
        """预约监控交出本轮后只等批次终结/取消，不再计算下一轮。

        返回 False 表示用户停止或取消循环执行（监控应退出）；
        批次结束（`_power_auto_closed`）或被取消（批次为 None）返回 True。
        """
        while not self._power_auto_closed.is_set():
            if self._user_stop or not self.loop_var.get():
                return False
            if self._shutdown_batch is None:
                return True
            jitter_sleep(1)
        return True

    def _cancel_power_shutdown(self):
        snap = self._power_snapshot()
        if self._power_cancel_running:
            return
        if snap.state != power_control.ShutdownController.SCHEDULED:
            self._refresh_power_ui()
            return
        self._power_cancel_running = True
        self._refresh_power_ui()
        print('[关机] 正在取消 Windows 关机计划...')

        def worker():
            result = self._power.cancel_shutdown()
            self.after(0, lambda r=result: self._on_power_cancel_finished(r))

        threading.Thread(target=worker, daemon=True).start()

    def _on_power_cancel_finished(self, result):
        self._power_cancel_running = False
        if result.ok:
            print('[关机] Windows 关机计划已取消')
            self.status_label.config(text='已取消自动关机', foreground='gray')
        else:
            print(f'[关机] 取消失败，关机计划可能仍生效：{result.message}')
            messagebox.showerror(
                '取消关机失败',
                'Windows 未确认取消关机，计划可能仍然生效。\n\n'
                f'{result.message}\n\n请立即保存工作，并可再次尝试取消。')
        self._refresh_power_ui()

    def _on_power_result_ui(self, result):
        """一轮终结且关机决策完成后，回主线程收尾界面。"""
        self.loop_var.set(False)
        with self._schedule_lock:
            self._schedule_thread = None
        self._on_scheduler_stopped()
        if result.scheduled:
            when = f'{result.target:%H:%M}' if result.target else '稍后'
            self.status_label.config(text=f'已计划 {when} 自动关机', foreground='red')
        else:
            print(f'[关机] 未安排关机：{result.message}')
            self.status_label.config(text='自动关机未生效', foreground='orange')

    def _confirm_next_cycle(self):
        """在主线程弹窗确认是否继续下一轮循环"""
        result = [False]
        event = threading.Event()

        def ask():
            self.main_window.bring_to_front()
            result[0] = messagebox.askyesno(
                '预约制造',
                '下次执行时间已到，是否开始自动制造？\n\n'
                '确认后将自动启动 WeGame 并执行多账号制造。'
            )
            event.set()

        self.after(0, ask)
        event.wait()
        return result[0]

    def _start_foreground_watch(self):
        """开启前台切换事件记录（与 debug_capture 同开关，失败不影响流程）。"""
        try:
            foreground_watch.start()
        except Exception as exc:
            print(f'[前台监听] 启动失败: {exc}')

    def _stop_foreground_watch(self):
        """停止前台切换事件记录（未启动时静默）。"""
        try:
            foreground_watch.stop()
        except Exception as exc:
            print(f'[前台监听] 停止失败: {exc}')

    def _run_one_cycle(self):
        """在工作线程中运行一轮多账号制造，遍历所有已启用账号后结束"""
        self._power_attempt_reports = {}
        self._power_attempt_accounts = []
        self._power_attempt_error = False
        try:
            self._load_accounts()
            accounts = [a for a in self.accounts if a.get('enabled', True)]
            self._power_attempt_accounts = list(accounts)
            wg_cfg = self.wegame_cfg

            if not accounts:
                print('[多账号] 没有已启用的账号')
                return

            self._cycle_has_failure = False
            self._start_foreground_watch()

            for account_index, account in enumerate(accounts):
                if self._user_stop:
                    print('[多账号] 用户已停止')
                    return

                name = account.get('name', '未知')
                print(f'=== {name}: 开始 ===')
                self.after(0, lambda n=name: self.status_label.config(text=f'{n}: 登录中...', foreground='blue'))

                # 激活 WeGame
                wegame_hwnd = wegame_switcher.activate_wegame(wg_cfg.get('wegame_path', ''))
                if not wegame_hwnd:
                    print(f'{name}: 无法找到/启动 WeGame，跳过')
                    self.after(0, lambda n=name: self.status_label.config(text=f'{n}: WeGame 不可用', foreground='red'))
                    self._cycle_has_failure = True
                    continue

                # 等待 WeGame 界面稳定（刚启动/还原后需要时间渲染）
                print(f'{name}: WeGame 已激活，等待界面稳定...')
                if self._wait_check(3):
                    print('[多账号] 用户已停止')
                    return

                # 输出前台进程调试信息
                try:
                    fg_hwnd = win32gui.GetForegroundWindow()
                    _, fg_pid = win32process.GetWindowThreadProcessId(fg_hwnd)
                    fg_title = win32gui.GetWindowText(fg_hwnd)
                    fg_proc = psutil.Process(fg_pid)
                    print(f'{name}: 前台进程 [PID={fg_pid}] {fg_proc.name()} - "{fg_title}"')
                except Exception as e:
                    print(f'{name}: 获取前台进程信息失败: {e}')

                # 步骤 1-9：登录 + 导航到特勤处
                if not self._login_and_navigate(account, wg_cfg, wegame_hwnd=wegame_hwnd):
                    print(f'{name}: 导航失败，跳过')
                    self.after(0, lambda n=name: self.status_label.config(text=f'{n}: 导航失败', foreground='red'))
                    self._cycle_has_failure = True
                    continue

                # ── 步骤 10：启动制造（完整一轮 dash_page，启动即走） ──
                print(f'{name}: 步骤10 启动制造（执行一轮完整检测，不等完成）')
                self.after(0, lambda n=name: self.status_label.config(text=f'{n}: 启动制造中...', foreground='blue'))

                self.stop_event.clear()

                # 捕获 dash_page 返回的剩余时间，用于估计完成时间
                latest_remain_times = [0, 0, 0, 0]

                def _capture_callback(remain_times, wait_list):
                    # 送入 status_queue 的元组目前没有被 MainWindow 消费
                    # （_poll_loop 只识别 None 哨兵），保留供后续扩展
                    nonlocal latest_remain_times
                    latest_remain_times = remain_times
                    self.main_window.status_queue.put((remain_times, wait_list))

                import main as auto_module
                try:
                    report = auto_module.main(
                        stop_event=self.stop_event,
                        status_callback=_capture_callback,
                        single_cycle=True
                    )
                    self._power_attempt_reports[account_index] = report
                except Exception as e:
                    print(f'{name}: 制造异常: {e}')
                    self._power_attempt_error = True

                # 计算预计完成时间（取各部门最短剩余时间；下标 0 为 tech，予以排除）
                valid_times = [t for t in latest_remain_times[1:] if t > 0]
                min_remain = min(valid_times) if valid_times else 0
                if min_remain > 0:
                    est_end = datetime.now() + timedelta(seconds=min_remain)
                    account['estimated_end'] = est_end.strftime('%H:%M')
                    print(f'{name}: 制造启动，预计完成 {account["estimated_end"]}')
                else:
                    account['estimated_end'] = '—'
                    print(f'{name}: 无需制造')
                self._save_accounts()
                self.after(0, self._refresh_list)

                if self._user_stop:
                    print('[多账号] 用户已停止')
                    self._exit_game(wg_cfg.get('exit_method', 'taskkill'))
                    return

                # 步骤 11：退出游戏（不等制造完成）
                print(f'{name}: 步骤11 退出游戏')
                self._exit_game(wg_cfg.get('exit_method', 'taskkill'))
                if self._user_stop:
                    print('[多账号] 用户已停止')
                    return

                # 退出 WeGame，下个账号循环会重新启动全新 WeGame
                print(f'{name}: 退出 WeGame，为下个账号做准备...')
                wegame_switcher.exit_wegame()
                if self._wait_check(3):
                    print('[多账号] 用户已停止')
                    return

                print(f'{name}: 完成')
                est = account.get('estimated_end', '')
                hint = f'{name}: 已完成' + (f'，预计 {est}' if est and est != '—' else '')
                self.after(0, lambda h=hint: self.status_label.config(text=h, foreground='green'))

            # 检查账号间完成时间差异：最早最晚相差超过 8h 说明部分账号制造失败
            end_times = []
            for acc in accounts:
                est = acc.get('estimated_end', '') or ''
                if est and est != '—':
                    try:
                        t = datetime.strptime(est, '%H:%M')
                        end_times.append(t.hour * 60 + t.minute)
                    except ValueError:
                        pass
            if len(end_times) >= 2:
                diff = max(end_times) - min(end_times)
                if diff > 720:  # 跨天修正（如 22:00~06:00）
                    diff = 1440 - diff
                if diff > 480:
                    print(f'[多账号] 完成时间差 {diff//60}h{diff%60}m 超过 8h，判定有账号制造失败')
                    self._cycle_has_failure = True

            # 所有账号处理完毕，退出 WeGame
            print('[多账号] 本轮制造完成，退出 WeGame')
            wegame_switcher.exit_wegame()

        except Exception as e:
            print(f'[多账号] 调度异常: {e}')
            self._cycle_has_failure = True
            self._power_attempt_error = True
        finally:
            self._stop_foreground_watch()
            # 预约模式下：有账号失败则自动重试（最多 _max_retries 次）
            if (self._cycle_has_failure and self._is_monitoring and self.loop_var.get()
                    and not self._user_stop):
                self._retry_count += 1
                if self._retry_count <= self._max_retries:
                    print(f'[多账号] 有账号失败，自动重试第 {self._retry_count}/{self._max_retries} 轮...')
                    self.after(0, lambda: self.status_label.config(
                        text=f'自动重试 {self._retry_count}/{self._max_retries}', foreground='orange'))
                    self._start_one_cycle(round_id=self._power_round_id)
                    return
                else:
                    print(f'[多账号] 重试 {self._max_retries} 次后仍有失败，停止重试')
            else:
                self._retry_count = 0

            # 只在这条重试链真正终结时结算一次。绑定本轮时，无论结算结果
            # 如何都不再启动下一轮或补货；未绑定/已撤销则完全沿用原流程。
            success = (not self._cycle_has_failure and not self._power_attempt_error
                       and not self._user_stop)
            if success:
                worker = getattr(self.main_window, 'worker_thread', None)
                if worker is not None and worker.is_alive():
                    print('[关机] 单账号任务仍在运行，无法确认可以安全关机')
                    success = False
            problems = []
            for index, acc in enumerate(self._power_attempt_accounts):
                name = acc.get('name', '未知')
                report = self._power_attempt_reports.get(index)
                status = getattr(report, 'status', None)
                started = '、'.join(getattr(report, 'started', ()) or ()) or '无'
                if status == 'ok':
                    print(f'[关机] {name}: 制造步骤正常（本轮启动: {started}）')
                else:
                    why = getattr(report, 'reason', '') or '无结果'
                    print(f'[关机] {name}: 制造步骤未正常完成（{why}），本轮不安排关机')
                    problems.append(f'{name}: {why}')
            if problems:
                success = False

            # 只处理“以本批次启动的制造轮”；勾选关机时已在运行的那一轮不追溯。
            batch = self._shutdown_batch if self._batch_job == 'manufacture' else None
            if batch is not None:
                # 本轮脚本已结束，之后交给关机批次状态机：
                # 等“下一轮预约时间”当作制造完成 / 等 2:00 补货 / 最后预约关机。
                with self._batch_lock:
                    self._batch_job = None
                    if success:
                        try:
                            next_ts = self._calc_next_cycle_time(self._power_attempt_accounts)
                            complete_at = datetime.fromtimestamp(next_ts)
                        except Exception as exc:
                            print(f'[关机] 计算下一轮预约时间失败（{exc}），视为本轮制造完成')
                            complete_at = datetime.now()
                        if batch.on_manufacture_script_succeeded(complete_at):
                            print(f'[关机] 本轮制造脚本完成；下一轮预约时间 '
                                  f'{complete_at:%m-%d %H:%M:%S} 视为制造完成')
                        else:
                            print('[关机] 批次状态异常：无法登记本轮制造完成时刻')
                        self._ensure_batch_timer()
                        self._batch_timer_wake.set()
                        outcome = self._pump_shutdown_batch_locked(ignore_running=True)
                        if outcome not in ('started', 'finished'):
                            self.after(0, self._on_scheduler_stopped)
                    else:
                        batch.on_manufacture_failed()
                        self._finish_shutdown_batch_locked(
                            batch, reason='；'.join(problems) or '本轮制造未正常完成')
                return

            # 以下为无活动关机批次的原有路径
            power_result = self._power.finish_round(
                self._power_round_id, success=success,
                reason='；'.join(problems))
            if power_result.handled:
                self._power_auto_closed.set()
                self._replenish_after_cycle = False
                if power_result.scheduled:
                    print(f'[关机] 本轮运行已结束，Windows 已接受关机计划：'
                          f'{power_result.target:%Y-%m-%d %H:%M:%S}（结束时间 + 5 分钟）')
                else:
                    print(f'[关机] 未安排关机：{power_result.message}')
                self.after(0, lambda r=power_result: self._on_power_result_ui(r))
                return

            # 制造完成后检查是否有补货待执行
            if self._replenish_after_cycle:
                self._replenish_after_cycle = False
                if (self._power_auto_closed.is_set()
                        or self._power_snapshot().state != power_control.ShutdownController.IDLE):
                    print('[补货] 已预约自动关机，跳过本轮结束后的补货')
                    self.after(0, self._on_scheduler_stopped)
                else:
                    print('[补货] 制造循环结束，开始执行补货循环')
                    self._run_replenish_cycle()
            else:
                self.after(0, self._on_scheduler_stopped)

            # 批次可能是本轮已经开跑之后才选的（本轮不属于它）。若它已有
            # 待办（如 2:00 补货已到点），在本轮结束后接着推进它。
            if self._shutdown_batch is not None and self._batch_job is None:
                with self._batch_lock:
                    self._pump_shutdown_batch_locked(ignore_running=True)

    def _start_replenish_cycle(self):
        """启动补货循环"""
        if self._is_running:
            return
        if self._power_snapshot().state != power_control.ShutdownController.IDLE:
            print('[关机] 自动关机预约/计划生效期间不启动补货')
            return
        self._power_auto_closed.clear()
        self._user_stop = False
        self.stop_event.clear()
        self._set_ui_running(True)
        self.scheduler_thread = threading.Thread(target=self._run_replenish_cycle, daemon=True)
        self.scheduler_thread.start()
        print('=== 补货循环已启动 ===')


    def _run_replenish_cycle(self):
        """补货循环：遍历所有启用账号，登录 -> 补货 -> 退出"""
        failed = False
        try:
            self._load_accounts()
            accounts = [a for a in self.accounts if a.get('enabled', True)]
            wg_cfg = self.wegame_cfg

            if not accounts:
                print('[补货] 没有已启用的账号')
                failed = True
                return

            self._start_foreground_watch()

            # 读取阈值和补货量
            threshold = int(self._replenish_threshold_var.get())
            qty = int(self._replenish_qty_var.get())

            # 从 config.yaml 加载补货坐标
            config = load_yaml(os.path.join(PROJECT_ROOT, 'config.yaml'))
            replenish_coords = config['replenish_coords']

            for account in accounts:
                if self._user_stop:
                    print('[补货] 用户已停止')
                    return

                name = account.get('name', '未知')
                print(f'=== 补货 {name}: 开始 ===')
                self.after(0, lambda n=name: self.status_label.config(
                    text=f'{n}: 登录中（补货）...', foreground='blue'))

                # 激活 WeGame
                wegame_hwnd = wegame_switcher.activate_wegame(wg_cfg.get('wegame_path', ''))
                if not wegame_hwnd:
                    print(f'{name}: 无法找到/启动 WeGame，跳过')
                    failed = True
                    self.after(0, lambda n=name: self.status_label.config(
                        text=f'{n}: WeGame 不可用', foreground='red'))
                    continue

                if self._wait_check(3):
                    return

                # 步骤 1-8：登录导航（跳过步骤9点击特勤处，由补货流程自行导航）
                if not self._login_and_navigate(
                        account, wg_cfg, skip_step9=True, wegame_hwnd=wegame_hwnd):
                    print(f'{name}: 导航失败，跳过')
                    failed = True
                    self.after(0, lambda n=name: self.status_label.config(
                        text=f'{n}: 导航失败', foreground='red'))
                    continue

                # 步骤 9-17：执行补货
                print(f'{name}: 执行补货...')
                self.after(0, lambda n=name: self.status_label.config(
                    text=f'{n}: 补货中...', foreground='blue'))
                try:
                    replenishment.do_replenish_materials(replenish_coords, threshold, qty)
                except Exception as e:
                    print(f'{name}: 补货异常: {e}')
                    failed = True

                # 退出游戏
                print(f'{name}: 退出游戏')
                self._exit_game(wg_cfg.get('exit_method', 'taskkill'))
                if self._user_stop:
                    return

                # 退出 WeGame
                wegame_switcher.exit_wegame()
                if self._wait_check(3):
                    return

                print(f'{name}: 补货完成')
                self.after(0, lambda n=name: self.status_label.config(
                    text=f'{n}: 补货完成', foreground='green'))

            print('[补货] 所有账号补货完毕')
            wegame_switcher.exit_wegame()

        except Exception as e:
            print(f'[补货] 异常: {e}')
            failed = True
        finally:
            self._stop_foreground_watch()
            self._finish_replenish_job(not failed and not self._user_stop)

    def _finish_replenish_job(self, success):
        """补货线程 finally：批次内通知状态机并继续；批次外保持原 UI 收尾。"""
        with self._batch_lock:
            was_batch_job = (self._batch_job == 'replenish')
            if was_batch_job:
                self._batch_job = None
            batch = self._shutdown_batch
            if was_batch_job and batch is not None and batch.replenish_state == 'running':
                batch.on_replenish_finished(bool(success))
                if success:
                    print('[补货] 关机批次的补货已完成')
                else:
                    print('[关机] 本批补货未成功，批次结束且不安排关机')
                outcome = self._pump_shutdown_batch_locked(ignore_running=True)
                if outcome not in ('started', 'finished'):
                    self.after(0, self._on_scheduler_stopped)
                return
            # 手动补货 / 批次已被取消或终结：沿用原来的 UI 收尾
            self.after(0, self._on_scheduler_stopped)
            # 批次可能是这次补货已经开跑之后才选的（这次补货不属于它）；
            # 若它有已到点的待办，接着推进。
            if batch is not None and self._batch_job is None:
                self._pump_shutdown_batch_locked(ignore_running=True)

    def _exit_game(self, exit_method):
        """退出游戏（带超时强制结束，可被停止信号中断）"""
        try:
            existed = wegame_switcher.is_window_exist(
                wegame_switcher.GAME_CLASS, wegame_switcher.GAME_TITLE)
            print(f'[退出游戏] 方法={exit_method}, 窗口存在={existed}')

            wegame_switcher.exit_game(exit_method)

            # 轮询等待游戏退出，期间检查停止信号
            elapsed = 0
            timeout = 30
            while elapsed < timeout:
                if self._user_stop:
                    print('[多账号] 停止信号，跳过退出等待')
                    return

                if not wegame_switcher.is_window_exist(
                    wegame_switcher.GAME_CLASS, wegame_switcher.GAME_TITLE
                ):
                    print(f'[退出游戏] 窗口已关闭（耗时 {elapsed:.0f} 秒）')
                    return
                if elapsed % 5 == 0:
                    print(f'[退出游戏] 等待窗口关闭... {elapsed:.0f}/{timeout} 秒')
                jitter_sleep(1)
                elapsed += 1
            # 超时强制结束
            print(f'[退出游戏] 等待 {timeout} 秒超时，强制执行 taskkill')
            wegame_switcher.exit_game('taskkill')
            still_exist = wegame_switcher.is_window_exist(
                wegame_switcher.GAME_CLASS, wegame_switcher.GAME_TITLE)
            print(f'[退出游戏] taskkill 后窗口仍然存在={still_exist}')
        except Exception as e:
            print(f'[退出游戏] 异常: {e}')

    def _on_scheduler_stopped(self):
        """调度线程结束"""
        if self._batch_job is not None:
            # 批次状态机已经启动了下一项任务，不要把界面改回停止状态
            return
        self._set_ui_running(False)
        if self._is_monitoring:
            self.status_label.config(text='预约等待中...', foreground='orange')
            print('[多账号] 本轮制造完成，等待下次执行')
        else:
            self.status_label.config(text='已停止', foreground='gray')
            print('=== 多账号调度已停止 ===')
        self.main_window._refresh_recipe_display()


# ── 账号添加/编辑对话框 ──────────────────────────────

class _AccountDialog(tk.Toplevel):
    """添加/编辑账号的模态对话框"""

    def __init__(self, parent, title='账号', name='', click_pos=None, scroll_before_click=0,
                 estimated_end=''):
        super().__init__(parent)
        self.title(title)
        self.resizable(False, False)
        self.result = None

        self._click_pos = click_pos or [0, 0]
        self._scroll_before_click = scroll_before_click
        # '—' 表示"无需制造"，在界面中显示为空（未设置）
        self._estimated_end = '' if estimated_end in (None, '—', '-') else str(estimated_end)

        frame = ttk.Frame(self, padding=12)
        frame.pack(fill=tk.BOTH, expand=True)

        # 名称
        ttk.Label(frame, text='名称:').grid(row=0, column=0, sticky=tk.W, pady=4)
        self.name_var = tk.StringVar(value=name)
        ttk.Entry(frame, width=24, textvariable=self.name_var).grid(row=0, column=1, columnspan=2, pady=4)

        # 坐标
        ttk.Label(frame, text='点击坐标:').grid(row=1, column=0, sticky=tk.W, pady=4)
        self.x_var = tk.StringVar(value=str(self._click_pos[0]))
        ttk.Entry(frame, width=8, textvariable=self.x_var).grid(row=1, column=1, sticky=tk.W, pady=4)
        ttk.Label(frame, text=',').grid(row=1, column=1, pady=4, padx=(50, 0))
        self.y_var = tk.StringVar(value=str(self._click_pos[1]))
        ttk.Entry(frame, width=8, textvariable=self.y_var).grid(row=1, column=2, sticky=tk.W, pady=4)

        ttk.Button(frame, text='获取鼠标位置',
                   command=self._capture).grid(row=2, column=0, columnspan=3, pady=4)

        self.capture_status = ttk.Label(frame, text='', foreground='gray')
        self.capture_status.grid(row=3, column=0, columnspan=3, pady=(0, 4))

        # 向下滚轮次数（第4个账号需要滚1次，第5个需要滚2次）
        ttk.Label(frame, text='向下滚轮次数:').grid(row=4, column=0, sticky=tk.W, pady=4)
        self.scroll_var = tk.StringVar(value=str(self._scroll_before_click))
        ttk.Spinbox(frame, from_=0, to=10, width=8, textvariable=self.scroll_var).grid(row=4, column=1, sticky=tk.W, pady=4)

        # 预计完成时间（HH:MM，留空表示未设置）
        ttk.Label(frame, text='完成时间:').grid(row=5, column=0, sticky=tk.W, pady=4)
        self.end_var = tk.StringVar(value=self._estimated_end)
        self.end_entry = ttk.Entry(frame, width=8, textvariable=self.end_var)
        self.end_entry.grid(row=5, column=1, sticky=tk.W, pady=4)

        end_btns = ttk.Frame(frame)
        end_btns.grid(row=5, column=2, sticky=tk.W, pady=4)
        ttk.Button(end_btns, text='当前时间', width=8,
                   command=self._set_now).pack(side=tk.LEFT)
        ttk.Button(end_btns, text='清空', width=6,
                   command=lambda: self.end_var.set('')).pack(side=tk.LEFT, padx=(4, 0))

        ttk.Label(frame, text='格式 HH:MM（如 08:30），留空表示未设置；循环执行按此时间计算下次启动',
                  foreground='gray', wraplength=320, justify=tk.LEFT).grid(
            row=6, column=0, columnspan=3, sticky=tk.W, pady=(0, 4))

        # 按钮
        btn_row = ttk.Frame(frame)
        btn_row.grid(row=7, column=0, columnspan=3, pady=(8, 0))
        ttk.Button(btn_row, text='确定', command=self._ok).pack(side=tk.LEFT, padx=4)
        ttk.Button(btn_row, text='取消', command=self.destroy).pack(side=tk.LEFT, padx=4)

        # 模态
        self.grab_set()
        self.wait_window()

    def _set_now(self):
        """填入当前时间（HH:MM）"""
        self.end_var.set(datetime.now().strftime('%H:%M'))

    def _capture(self):
        """3 秒后捕获鼠标位置"""
        def capture():
            for i in range(3, 0, -1):
                self.capture_status.config(text=f'将在 {i} 秒后捕获，请移动鼠标...')
                jitter_sleep(1)
            x, y = pyautogui.position()
            self.after(0, lambda: self.x_var.set(str(x)))
            self.after(0, lambda: self.y_var.set(str(y)))
            self.after(0, lambda: self.capture_status.config(text=f'已捕获: ({x}, {y})', foreground='green'))

        threading.Thread(target=capture, daemon=True).start()

    def _ok(self):
        name = self.name_var.get().strip()
        if not name:
            messagebox.showerror('错误', '请输入名称', parent=self)
            return
        try:
            x = int(self.x_var.get())
            y = int(self.y_var.get())
            scroll = int(self.scroll_var.get())
        except ValueError:
            messagebox.showerror('错误', '坐标和滚轮次数必须为数字', parent=self)
            return

        # 解析完成时间（HH:MM，留空/—表示未设置）
        estimated_end, err = parse_end_time(self.end_var.get())
        if err:
            messagebox.showerror('错误', err, parent=self)
            return

        self.result = (name, [x, y], scroll, estimated_end)
        self.destroy()
