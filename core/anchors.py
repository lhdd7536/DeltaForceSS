"""多账号登录链的画面锚点 / 文本锚点检测。

所有坐标均以 1920×1080 为基准；抓屏后若分辨率不同会先缩放到基准尺寸再检测。
模板文件位于 ``assets/anchors/``（源码模式取仓库根，PyInstaller 模式取
``sys._MEIPASS`` 或 EXE 同级的 ``assets/anchors``）。

这里的函数只负责“看一眼并给出判断”，不做等待、不发送键鼠；轮询、超时与
停止信号由调用方（``AccountPanel``）负责。所有检测结果都是 ``AnchorResult`` /
``GameStateResult``，调试输出由本模块与调用方各自打印。
"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass

import cv2
import numpy as np
import pytesseract
from PIL import ImageGrab
from rapidfuzz import fuzz

from core.utils import project_root, resolve_tesseract_path

# 与 replenishment 相同的兜底：直接导入 anchors（如测试）时也能找到内置 Tesseract。
# 之后若 config_store 按用户配置覆盖全局命令，本模块沿用 pytesseract 的全局值。
_resolved_tess = resolve_tesseract_path()
if _resolved_tess:
    pytesseract.pytesseract.tesseract_cmd = _resolved_tess

BASE_WIDTH = 1920
BASE_HEIGHT = 1080
BASE_SIZE = (BASE_WIDTH, BASE_HEIGHT)
DEFAULT_MATCH_THRESHOLD = 0.88
DEFAULT_TEXT_SCORE = 85
MODE_KEYWORD = '烽火地带'

# WeGame 启动按钮区域识别：颜色/形状不变，只有文字在“启动”和“更新”之间变化。
# 橙色掩码用于定位按钮本体，OCR 只负责读出按钮文字。
LAUNCH_BUTTON_LABELS = {'launch': '启动', 'update': '更新'}
LAUNCH_BUTTON_LABEL_SCORE = 90.0
# 按钮显示这些字样时属于更新/启动的进行中或异常状态，不能当成可点击的“更新”。
LAUNCH_BUTTON_BLOCKED_WORDS = (
    '更新中', '正在更新', '启动中', '正在启动', '下载', '暂停', '继续',
    '取消', '停止', '重试', '失败', '完成', '等待',
)
LAUNCH_ORANGE_HSV_LOW = (10, 80, 150)
LAUNCH_ORANGE_HSV_HIGH = (30, 255, 255)
LAUNCH_ORANGE_MIN_AREA = 5000
LAUNCH_LABEL_INSET = 8

# 每个模板的搜索窗口（1920×1080 基准，x, y, w, h）。只在目标附近搜索，
# 避免游戏/WeGame 其他位置出现相同文字或图标时误匹配。
TEMPLATE_SPECS = {
    'login_button': {
        'file': 'wegame_login_button.png',
        'search': (820, 660, 280, 90),
        'threshold': DEFAULT_MATCH_THRESHOLD,
        'description': 'WeGame 登录界面的橙色“登录”按钮',
    },
    'game_app_tile': {
        'file': 'wegame_game_app_tile.png',
        'search': (140, 300, 230, 110),
        'threshold': DEFAULT_MATCH_THRESHOLD,
        'description': 'WeGame 左侧“最近在玩 → 三角洲行动”入口',
    },
    'launch_button': {
        'file': 'wegame_launch_button.png',
        'search': (1360, 850, 360, 130),
        'threshold': DEFAULT_MATCH_THRESHOLD,
        'description': 'WeGame 游戏详情页右下角“⚡启动”按钮',
    },
    'lobby_hud': {
        'file': 'game_lobby_hud.png',
        'search': (860, 860, 260, 180),
        'threshold': DEFAULT_MATCH_THRESHOLD,
        'description': '游戏大厅底部三角图标 + “Tab 开始游戏”提示',
    },
    'popup_continue': {
        'file': 'game_popup_continue.png',
        'search': (880, 980, 180, 90),
        'threshold': DEFAULT_MATCH_THRESHOLD,
        'description': '全屏活动弹窗底部宽键帽 + “继续”提示',
    },
    'topnav_teqinchu': {
        'file': 'game_topnav_teqinchu.png',
        'search': (760, 20, 180, 80),
        'threshold': DEFAULT_MATCH_THRESHOLD,
        'description': '游戏主菜单顶部导航“特勤处”标签',
    },
}

# 账号下拉面板的判定 ROI（1920×1080）。展开时该区域大部分为近黑色；
# 收起时露出橙色按钮/动态登录背景。实测展开约 91% 暗像素，收起约 25–39%。
ACCOUNT_LIST_ROI = (852, 607, 216, 105)
ACCOUNT_LIST_DARK_LEVEL = 45
ACCOUNT_LIST_OPEN_RATIO = 0.75
# 下拉面板展开时会遮住登录按钮上部，登录按钮模板分会从 ~0.99 降到 ~0.2–0.3。
# 光靠暗像素占比无法区分“面板收起 + 深色登录背景”（实测可达 0.71），所以
# “面板展开”必须同时满足：暗像素占比高 + 登录按钮模板分低。
ACCOUNT_LIST_OPEN_BUTTON_SCORE = 0.70


@dataclass(frozen=True)
class AnchorResult:
    """一次模板/区域检测的结果。"""

    name: str
    ok: bool
    score: float
    detail: str
    bbox: tuple | None = None   # (x, y, w, h)，1920×1080 基准
    center: tuple | None = None  # (x, y)


@dataclass(frozen=True)
class TextHit:
    """OCR 文本锚点命中结果。"""

    text: str
    score: float        # fuzz.ratio，0–100
    confidence: float   # 命中片段平均 OCR 置信度
    bbox: tuple
    center: tuple


@dataclass(frozen=True)
class GameStateResult:
    """进入游戏后的二态判定（弹窗优先于大厅）。"""

    state: str          # 'lobby' / 'popup' / 'unknown'
    lobby_score: float
    popup_score: float
    detail: str


@dataclass(frozen=True)
class LaunchButtonStateResult:
    """WeGame 右下角按钮的状态：launch=启动、update=更新、unknown=未确认。"""

    state: str          # 'launch' / 'update' / 'unknown'
    detail: str
    bbox: tuple | None = None
    center: tuple | None = None
    label: str = ''
    label_score: float = 0.0

    @property
    def ok(self):
        """供 _wait_for_anchor 轮询：识别出可处理的按钮状态即视为命中。"""
        return self.state != 'unknown'


# ── 模板加载与匹配 ─────────────────────────────────────

_template_cache: dict[str, np.ndarray] = {}


def _assets_dir():
    """定位 anchors 模板目录（源码 / PyInstaller 兼容）。"""
    candidates = []
    if getattr(sys, 'frozen', False):
        meipass = getattr(sys, '_MEIPASS', None)
        if meipass:
            candidates.append(os.path.join(meipass, 'assets', 'anchors'))
        candidates.append(os.path.join(os.path.dirname(sys.executable), 'assets', 'anchors'))
    else:
        candidates.append(os.path.join(project_root(), 'assets', 'anchors'))
    for candidate in candidates:
        if os.path.isdir(candidate):
            return candidate
    return candidates[0] if candidates else os.path.join(project_root(), 'assets', 'anchors')


def _load_template(name):
    """读取并缓存灰度模板（模板文件名由 TEMPLATE_SPECS 固定，不接受外部路径）。"""
    template = _template_cache.get(name)
    if template is not None:
        return template
    spec = TEMPLATE_SPECS[name]
    path = os.path.join(_assets_dir(), spec['file'])
    data = np.fromfile(path, dtype=np.uint8)
    template = cv2.imdecode(data, cv2.IMREAD_GRAYSCALE)
    if template is None:
        raise FileNotFoundError(f'锚点模板无法读取: {path}')
    _template_cache[name] = template
    return template


def clear_template_cache():
    """测试用：清空模板缓存，便于替换资源目录后重新加载。"""
    _template_cache.clear()


def grab_screen_base():
    """抓取当前主屏并归一化成 1920×1080 基准，返回 (BGR, 灰度)。

    一次抓屏同时给模板/颜色定位和 OCR 使用，避免同一轮内两次抓屏。
    """
    rgb = np.asarray(ImageGrab.grab())
    bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    height, width = bgr.shape[:2]
    if (width, height) != BASE_SIZE:
        interpolation = cv2.INTER_AREA if width > BASE_WIDTH else cv2.INTER_CUBIC
        bgr = cv2.resize(bgr, BASE_SIZE, interpolation=interpolation)
    return bgr, cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)


def grab_screen_gray_base():
    """抓取当前主屏并归一化成 1920×1080 基准灰度图。"""
    return grab_screen_base()[1]


def match_template(name, gray=None):
    """在 TEMPLATE_SPECS[name] 的搜索窗内匹配模板，返回 AnchorResult。

    命中阈值取 spec['threshold']（默认 0.88）。未命中时也会返回最佳匹配的
    bbox / center，便于调试输出。
    """
    spec = TEMPLATE_SPECS[name]
    if gray is None:
        gray = grab_screen_gray_base()
    template = _load_template(name)
    th, tw = template.shape[:2]
    sx, sy, sw, sh = spec['search']
    x0 = max(0, sx)
    y0 = max(0, sy)
    x1 = min(BASE_WIDTH, sx + sw)
    y1 = min(BASE_HEIGHT, sy + sh)
    roi = gray[y0:y1, x0:x1]
    if roi.shape[0] < th or roi.shape[1] < tw:
        return AnchorResult(name, False, 0.0, f'{name}: 搜索窗({x0},{y0},{x1-x0},{y1-y0}) 小于模板({tw}×{th})')
    result = cv2.matchTemplate(roi, template, cv2.TM_CCOEFF_NORMED)
    _, max_value, _, max_loc = cv2.minMaxLoc(result)
    score = float(max_value)
    x = x0 + int(max_loc[0])
    y = y0 + int(max_loc[1])
    threshold = float(spec.get('threshold', DEFAULT_MATCH_THRESHOLD))
    ok = score >= threshold
    detail = (f'{spec["description"]}: score={score:.3f}（阈值 {threshold:.2f}）'
              f' 位置=({x},{y}) 尺寸={tw}×{th}')
    return AnchorResult(name, ok, score, detail, (x, y, tw, th), (x + tw // 2, y + th // 2))


def check_login_button(gray=None):
    """步骤0/3：WeGame 登录界面的橙色“登录”按钮是否可见。"""
    return match_template('login_button', gray)


def check_game_app_tile(gray=None):
    """步骤4：WeGame 左侧“三角洲行动”入口是否可见。"""
    return match_template('game_app_tile', gray)


def check_launch_button(gray=None):
    """步骤5：WeGame 游戏页“启动”按钮是否可见。"""
    return match_template('launch_button', gray)


def _find_launch_button_region(bgr):
    """在启动按钮搜索窗内用橙色掩码定位按钮本体（不依赖文字）。

    返回 (bbox, detail)；未找到足够大的橙色连通域时 bbox 为 None。
    """
    sx, sy, sw, sh = TEMPLATE_SPECS['launch_button']['search']
    x0 = max(0, sx)
    y0 = max(0, sy)
    x1 = min(BASE_WIDTH, sx + sw)
    y1 = min(BASE_HEIGHT, sy + sh)
    roi = bgr[y0:y1, x0:x1]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    lower = np.array(LAUNCH_ORANGE_HSV_LOW, dtype=np.uint8)
    upper = np.array(LAUNCH_ORANGE_HSV_HIGH, dtype=np.uint8)
    mask = cv2.inRange(hsv, lower, upper)
    count, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    best_index = None
    best_area = 0
    for index in range(1, count):
        area = int(stats[index, cv2.CC_STAT_AREA])
        if area > best_area:
            best_area = area
            best_index = index
    if best_index is None or best_area < LAUNCH_ORANGE_MIN_AREA:
        return None, (f'未找到足够大的橙色按钮区域（最大连通域 {best_area} 像素，'
                      f'要求 ≥{LAUNCH_ORANGE_MIN_AREA}）')
    bx = x0 + int(stats[best_index, cv2.CC_STAT_LEFT])
    by = y0 + int(stats[best_index, cv2.CC_STAT_TOP])
    bw = int(stats[best_index, cv2.CC_STAT_WIDTH])
    bh = int(stats[best_index, cv2.CC_STAT_HEIGHT])
    return (bx, by, bw, bh), f'橙色按钮区域 bbox=({bx},{by},{bw},{bh}) 面积={best_area}'


def _ocr_launch_button_label(gray, bbox):
    """OCR 已定位按钮内部的文字，返回 (label, detail)。

    label 只保留规范化的中文，匹配交给调用方；“更新中”等额外文字不会被截断成“更新”。
    """
    bx, by, bw, bh = bbox
    inset = LAUNCH_LABEL_INSET
    x0 = max(0, bx + inset)
    y0 = max(0, by + inset)
    x1 = min(BASE_WIDTH, bx + bw - inset)
    y1 = min(BASE_HEIGHT, by + bh - inset)
    if x1 - x0 < 2 or y1 - y0 < 2:
        return '', '按钮区域过小，无法 OCR'
    roi = gray[y0:y1, x0:x1]
    _, binary = cv2.threshold(roi, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    up = cv2.resize(binary, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
    data = pytesseract.image_to_data(
        up, lang='chi_sim', config='--psm 7', output_type=pytesseract.Output.DICT)
    tokens = []
    for i, raw in enumerate(data.get('text', [])):
        text = _norm_cn(raw)
        if not text:
            continue
        conf = _conf_value(data, i)
        if conf < 20:
            continue
        try:
            left = float(data['left'][i])
        except (KeyError, TypeError, ValueError, IndexError):
            left = 0.0
        tokens.append((left, text))
    tokens.sort(key=lambda item: item[0])
    label = ''.join(text for _, text in tokens)
    if not label:
        return '', 'OCR 未读到按钮文字'
    return label, f'OCR 按钮文字“{label}”（{len(tokens)} 个 token）'


def detect_launch_button_state(gray=None, bgr=None):
    """步骤4后：识别 WeGame 右下角按钮是“启动”还是“更新”。

    顺序：现有“⚡启动”整按钮模板命中即 launch；否则用颜色定位按钮本体，
    再 OCR 按钮文字。先排除带“更新中/暂停/继续/下载/失败”等进度或异常词的
    标签；其余标签与“启动/更新”做相似度比较（fuzz.partial_ratio ≥ 90 才接受，
    可容忍按钮图标被 OCR 成边缘噪声字符），否则 unknown，调用方不会误点。

    灰度/彩色图可显式传入（测试用）；不传时一次抓屏得到两者。只传 gray 时
    仅能做模板匹配，模板未命中返回 unknown（不抓真实屏幕）。
    """
    if gray is None and bgr is None:
        bgr, gray = grab_screen_base()
    elif gray is None:
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)

    launch = check_launch_button(gray)
    if launch.ok:
        return LaunchButtonStateResult(
            'launch', f'启动按钮模板命中：{launch.detail}',
            launch.bbox, launch.center, '启动', 100.0)

    if bgr is None:
        return LaunchButtonStateResult(
            'unknown',
            f'启动按钮模板未命中（score={launch.score:.3f}），且未提供彩色画面无法定位按钮',
            launch.bbox, launch.center)

    region, region_detail = _find_launch_button_region(bgr)
    if region is None:
        return LaunchButtonStateResult(
            'unknown', f'启动按钮模板未命中（score={launch.score:.3f}）；{region_detail}',
            launch.bbox, launch.center)

    bx, by, bw, bh = region
    center = (bx + bw // 2, by + bh // 2)
    try:
        label, ocr_detail = _ocr_launch_button_label(gray, region)
    except Exception as exc:
        return LaunchButtonStateResult(
            'unknown', f'{region_detail}；按钮文字 OCR 失败: {exc}', region, center)

    blocked = next((word for word in LAUNCH_BUTTON_BLOCKED_WORDS if word in label), None)
    best_state = 'unknown'
    best_keyword = ''
    best_score = 0.0
    if label and blocked is None:
        for state, keyword in LAUNCH_BUTTON_LABELS.items():
            score = float(fuzz.partial_ratio(label, keyword))
            if score > best_score:
                best_state, best_keyword, best_score = state, keyword, score
    if blocked is not None:
        return LaunchButtonStateResult(
            'unknown',
            f'{ocr_detail}；含进行中/异常字样“{blocked}”，不当作可点击的启动/更新；'
            f'{region_detail}',
            region, center, label, 0.0)
    if label and best_score >= LAUNCH_BUTTON_LABEL_SCORE:
        return LaunchButtonStateResult(
            best_state,
            f'{ocr_detail} 最接近“{best_keyword}” score={best_score:.1f}'
            f'（阈值 {LAUNCH_BUTTON_LABEL_SCORE:.0f}）；{region_detail}',
            region, center, label, best_score)
    return LaunchButtonStateResult(
        'unknown',
        f'{ocr_detail}；未达到“启动/更新”阈值 {LAUNCH_BUTTON_LABEL_SCORE:.0f}'
        f'（最接近“{best_keyword}” score={best_score:.1f}）；{region_detail}',
        region, center, label, best_score)


def check_topnav_teqinchu(gray=None):
    """步骤8：游戏主菜单顶部“特勤处”标签是否可见。"""
    return match_template('topnav_teqinchu', gray)


# ── 账号下拉面板与登录就绪 ─────────────────────────────

def account_list_dark_ratio(gray=None):
    """返回账号下拉面板 ROI 中灰度 <45 的像素占比。"""
    if gray is None:
        gray = grab_screen_gray_base()
    x, y, w, h = ACCOUNT_LIST_ROI
    roi = gray[y:y + h, x:x + w]
    return float((roi < ACCOUNT_LIST_DARK_LEVEL).mean())


def check_account_list_open(gray=None):
    """步骤2前：账号下拉面板是否已经展开（暗面板 + 登录按钮被遮挡）。"""
    if gray is None:
        gray = grab_screen_gray_base()
    ratio = account_list_dark_ratio(gray)
    button = check_login_button(gray)
    ok = ratio > ACCOUNT_LIST_OPEN_RATIO and button.score < ACCOUNT_LIST_OPEN_BUTTON_SCORE
    detail = (f'账号下拉面板 ROI={ACCOUNT_LIST_ROI}: 暗像素占比={ratio:.3f}'
              f'（展开要求 >{ACCOUNT_LIST_OPEN_RATIO:.2f}）；登录按钮 score={button.score:.3f}'
              f'（列表遮住按钮时应 <{ACCOUNT_LIST_OPEN_BUTTON_SCORE:.2f}）')
    return AnchorResult('account_list_open', ok, ratio, detail,
                        ACCOUNT_LIST_ROI, None)


def check_login_ready(gray=None):
    """步骤3前：登录界面就绪 = 登录按钮完整可见。

    旧版还用“下拉面板 ROI 暗像素占比 <0.50”判断列表收起，但登录背景本身
    可能是深色（实测收起状态该 ROI 暗像素占比 0.712），会造成假超时。
    列表展开时会遮住登录按钮上部，使登录按钮模板分降到 0.18–0.31；因此
    模板命中本身就已证明列表收起。暗像素占比仅保留在调试文字中供观察。
    """
    if gray is None:
        gray = grab_screen_gray_base()
    button = check_login_button(gray)
    panel_ratio = account_list_dark_ratio(gray)
    detail = (f'{button.detail}; 下拉面板暗像素占比={panel_ratio:.3f}'
              f'（仅参考；就绪只要求登录按钮完整可见，列表展开会遮挡按钮导致模板失败）')
    return AnchorResult('login_ready', button.ok, button.score, detail,
                        button.bbox, button.center)


# ── 进入游戏后的两种状态 ─────────────────────────────

def detect_game_state(gray=None):
    """判定进入模式选择后的画面状态：弹窗优先，其次大厅，再次 unknown。"""
    if gray is None:
        gray = grab_screen_gray_base()
    lobby = match_template('lobby_hud', gray)
    popup = match_template('popup_continue', gray)
    if popup.ok:
        state = 'popup'
    elif lobby.ok:
        state = 'lobby'
    else:
        state = 'unknown'
    detail = (f'大厅 HUD score={lobby.score:.3f}（阈值 {DEFAULT_MATCH_THRESHOLD:.2f}）; '
              f'活动弹窗 score={popup.score:.3f}（阈值 {DEFAULT_MATCH_THRESHOLD:.2f}）')
    return GameStateResult(state, lobby.score, popup.score, detail)


# ── OCR 语义锚点（不依赖固定位置）──────────────────────

_ZH_ONLY = re.compile(r'[^\u4e00-\u9fff]')
_COARSE_SCALES = (1.0, 1.5)
_REFINE_SCALE = 2.0
_MAX_COARSE_CANDIDATES = 5


def _norm_cn(text):
    return _ZH_ONLY.sub('', text or '')


def _conf_value(data, i):
    try:
        return float(data['conf'][i])
    except (TypeError, ValueError, IndexError):
        return -1.0


def _coarse_text_candidates(gray, keyword, scale, psm=11):
    """整屏粗扫：返回与 keyword 部分相关的 OCR 片段及基准坐标 bbox。"""
    if scale != 1.0:
        image = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    else:
        image = gray
    data = pytesseract.image_to_data(
        image, lang='chi_sim', config=f'--psm {psm}', output_type=pytesseract.Output.DICT)
    candidates = []
    for i, raw in enumerate(data.get('text', [])):
        text = _norm_cn(raw)
        if not text:
            continue
        conf = _conf_value(data, i)
        if conf < 20:
            continue
        related = (text in keyword) or (keyword in text) or (
            fuzz.partial_ratio(text, keyword) >= 55)
        if not related:
            continue
        x = int(round(data['left'][i] / scale))
        y = int(round(data['top'][i] / scale))
        w = int(round(data['width'][i] / scale))
        h = int(round(data['height'][i] / scale))
        if w <= 0 or h <= 0:
            continue
        candidates.append({'text': text, 'x': x, 'y': y, 'w': w, 'h': h, 'conf': conf})
    return candidates


def _dedupe_candidates(candidates):
    kept = []
    for cand in candidates:
        if any(abs(cand['x'] - old['x']) < 20 and abs(cand['y'] - old['y']) < 20
               for old in kept):
            continue
        kept.append(cand)
    return kept


def _candidate_covered_by_hit(candidate, hit):
    """粗扫候选中心是否落在已确认命中的 bbox 内。

    Tesseract 常把“烽火地带”拆成同一行的多个碎片（如 '烽火'/'地'/'带'）。
    首个候选放大复检确认完整关键词后，其余落在该命中 bbox 内的碎片无需再逐一复检。
    """
    if hit is None or not hit.bbox:
        return False
    hx, hy, hw, hh = hit.bbox
    cx = candidate['x'] + candidate['w'] / 2.0
    cy = candidate['y'] + candidate['h'] / 2.0
    margin = 4
    return hx - margin <= cx <= hx + hw + margin and hy - margin <= cy <= hy + hh + margin


def _refine_text_candidate(gray, candidate, keyword, min_score):
    """以粗扫候选为中心放大复检，合并同一行的 token 后确认完整关键字。"""
    x = candidate['x']
    y = candidate['y']
    w = candidate['w']
    h = candidate['h']
    x0 = max(0, x - 30)
    y0 = max(0, y - 40)
    x1 = min(BASE_WIDTH, x + w + 260)
    y1 = min(BASE_HEIGHT, y + h + 70)
    if x1 <= x0 or y1 <= y0:
        return None
    roi = gray[y0:y1, x0:x1]
    up = cv2.resize(roi, None, fx=_REFINE_SCALE, fy=_REFINE_SCALE,
                    interpolation=cv2.INTER_CUBIC)
    data = pytesseract.image_to_data(
        up, lang='chi_sim', config='--psm 6', output_type=pytesseract.Output.DICT)
    # 只取与粗扫候选同一行（纵向中心落在该带内）的 token，避免把上一行
    # 说明文字（如“交战，搜索，撤离！”）拼进来。
    band_top = y - 4
    band_bottom = y + max(h * 2, h + 16) + 4
    tokens = []
    for i, raw in enumerate(data.get('text', [])):
        text = _norm_cn(raw)
        if not text:
            continue
        conf = _conf_value(data, i)
        if conf < 20:
            continue
        tx = x0 + data['left'][i] / _REFINE_SCALE
        ty = y0 + data['top'][i] / _REFINE_SCALE
        tw = data['width'][i] / _REFINE_SCALE
        th = data['height'][i] / _REFINE_SCALE
        cy = ty + th / 2.0
        if band_top <= cy <= band_bottom:
            tokens.append({'text': text, 'x': tx, 'y': ty, 'w': tw, 'h': th, 'conf': conf})
    tokens.sort(key=lambda item: item['x'])

    # 同一行中相邻的 token 合并成组（Tesseract 常把“烽火地带”拆成
    # “烽火”+“地”+“带”，甚至把“地/带”各自单独输出）。
    groups = []
    for token in tokens:
        if groups and token['x'] <= groups[-1]['right'] + 80:
            group = groups[-1]
            group['tokens'].append(token)
            group['right'] = max(group['right'], token['x'] + token['w'])
        else:
            groups.append({'tokens': [token], 'right': token['x'] + token['w']})

    best = None
    for group in groups:
        parts = group['tokens']
        text = ''.join(part['text'] for part in parts)
        score = fuzz.ratio(text, keyword)
        if score < min_score and keyword in text:
            score = fuzz.partial_ratio(text, keyword)
        if score < min_score:
            continue
        gx = min(part['x'] for part in parts)
        gy = min(part['y'] for part in parts)
        gr = max(part['x'] + part['w'] for part in parts)
        gb = max(part['y'] + part['h'] for part in parts)
        total_chars = sum(len(part['text']) for part in parts)
        confidence = sum(part['conf'] * len(part['text']) for part in parts) / max(1, total_chars)
        width = int(round(gr - gx))
        height = int(round(gb - gy))
        bbox = (int(round(gx)), int(round(gy)), width, height)
        center = (bbox[0] + width // 2, bbox[1] + height // 2)
        hit = TextHit(text, float(score), float(confidence), bbox, center)
        if best is None or (hit.score, hit.confidence) > (best.score, best.confidence):
            best = hit
    return best


def find_text_anchor(gray=None, keyword=MODE_KEYWORD, *, min_score=DEFAULT_TEXT_SCORE,
                     verbose=True):
    """在整屏范围内用 OCR 找关键词（不依赖固定坐标或模板）。

    两级扫描：先整屏 --psm 11；无确认结果时再试 1.5× 放大。命中候选后以它
    为中心放大 2× 用 --psm 6 复检，合并同一行 token，返回 TextHit 或 None。
    """
    if gray is None:
        gray = grab_screen_gray_base()
    for scale in _COARSE_SCALES:
        try:
            candidates = _coarse_text_candidates(gray, keyword, scale)
        except Exception as exc:
            if verbose:
                print(f'[锚点OCR] 粗扫 {scale:.1f}× 失败: {exc}')
            continue
        candidates = _dedupe_candidates(candidates)
        if verbose:
            summary = '; '.join(
                f"'{cand['text']}'@({cand['x']},{cand['y']},{cand['w']},{cand['h']})"
                f' conf={cand["conf"]:.0f}' for cand in candidates[:5])
            print(f'[锚点OCR] 粗扫 {scale:.1f}×: 关键词“{keyword}”相关候选 '
                  f'{len(candidates)} 个' + (f' -> {summary}' if summary else ''))
        confirmed = []
        for cand in candidates[:_MAX_COARSE_CANDIDATES]:
            covering = next((hit for hit in confirmed
                             if _candidate_covered_by_hit(cand, hit)), None)
            if covering is not None:
                if verbose:
                    print(f"[锚点OCR] 候选 {cand['text']!r} 位于已确认命中 "
                          f"bbox={covering.bbox} 内，跳过复检")
                continue
            try:
                hit = _refine_text_candidate(gray, cand, keyword, min_score)
            except Exception as exc:
                if verbose:
                    print(f'[锚点OCR] 候选 {cand["text"]!r} 复检失败: {exc}')
                continue
            if hit is not None:
                confirmed.append(hit)
                if verbose:
                    print(f'[锚点OCR] 复检确认“{hit.text}” score={hit.score:.1f} '
                          f'bbox={hit.bbox} center={hit.center} conf={hit.confidence:.0f}')
            elif verbose:
                print(f'[锚点OCR] 候选 {cand["text"]!r} 放大复检未确认完整“{keyword}”')
        if confirmed:
            best = max(confirmed, key=lambda hit: (hit.score, hit.confidence))
            if verbose:
                print(f'[锚点OCR] 采用命中“{best.text}” bbox={best.bbox} '
                      f'center={best.center} score={best.score:.1f}')
            return best
    if verbose:
        print(f'[锚点OCR] 未确认到关键词“{keyword}”')
    return None


def check_mode_label(gray=None, keyword=MODE_KEYWORD, *, min_score=DEFAULT_TEXT_SCORE,
                     verbose=True):
    """步骤6：用 OCR 找“烽火地带”标签；命中时 center 即动态点击位置。"""
    hit = find_text_anchor(gray, keyword, min_score=min_score, verbose=verbose)
    if hit is None:
        return AnchorResult('mode_label', False, 0.0,
                            f'OCR 未确认到关键词“{keyword}”')
    detail = (f'OCR“{hit.text}” score={hit.score:.1f} bbox={hit.bbox} '
              f'center={hit.center} conf={hit.confidence:.0f}')
    return AnchorResult('mode_label', True, float(hit.score), detail,
                        hit.bbox, hit.center)
