"""画面锚点 / OCR 语义锚点测试（不依赖真实屏幕与游戏）"""
import cv2
import numpy as np
import pytest

from core import anchors

TEMPLATE_ORIGINS = {
    'login_button': (859, 687),
    'game_app_tile': (171, 332),
    'launch_button': (1409, 893),
    'lobby_hud': (900, 895),
    'popup_continue': (910, 1005),
    'topnav_teqinchu': (800, 34),
}


def _base_frame():
    rng = np.random.default_rng(0)
    return rng.integers(180, 220, (anchors.BASE_HEIGHT, anchors.BASE_WIDTH), dtype=np.uint8)


def _paste_template(gray, name, origin=None):
    template = anchors._load_template(name)
    x, y = origin or TEMPLATE_ORIGINS[name]
    h, w = template.shape[:2]
    gray[y:y + h, x:x + w] = template
    return x, y, w, h


def test_template_specs_files_exist_and_dimensions_match():
    expected_sizes = {
        'login_button': (202, 36),
        'game_app_tile': (166, 57),
        'launch_button': (260, 50),
        'lobby_hud': (180, 120),
        'popup_continue': (100, 50),
        'topnav_teqinchu': (90, 45),
    }
    anchors.clear_template_cache()
    for name, size in expected_sizes.items():
        template = anchors._load_template(name)
        h, w = template.shape[:2]
        assert (w, h) == size
        assert anchors.TEMPLATE_SPECS[name]['file'].endswith('.png')


def test_match_template_finds_each_template_in_search_window():
    anchors.clear_template_cache()
    for name in TEMPLATE_ORIGINS:
        gray = _base_frame()
        x, y, w, h = _paste_template(gray, name)
        result = anchors.match_template(name, gray)
        assert result.ok, f'{name}: {result.detail}'
        assert result.bbox == (x, y, w, h)
        assert result.center == (x + w // 2, y + h // 2)
        assert result.score > 0.999


def test_login_ready_handles_dark_background_and_requires_visible_button():
    gray = _base_frame()
    _paste_template(gray, 'login_button')
    assert anchors.check_login_button(gray).ok
    assert anchors.check_login_ready(gray).ok
    assert not anchors.check_account_list_open(gray).ok

    # 回放 2026-12-15 00:00 的真实情况：下拉列表已收起，但登录背景本身很暗，
    # ROI 暗像素占比达到 0.712（以前误判为“列表未收起”）。登录按钮完整可见
    # 时应判就绪；这也说明暗像素占比不能再作为“已收起”的判定条件。
    dark = np.full_like(gray, 10)
    _paste_template(dark, 'login_button')
    assert anchors.account_list_dark_ratio(dark) > 0.70
    assert anchors.check_login_ready(dark).ok
    assert not anchors.check_account_list_open(dark).ok

    # 下拉列表展开：ROI 变黑且遮住登录按钮上部，登录按钮模板低分 -> 不就绪。
    open_gray = _base_frame()
    x, y, w, h = anchors.ACCOUNT_LIST_ROI
    open_gray[y:y + h, x:x + w] = 10
    assert anchors.account_list_dark_ratio(open_gray) > anchors.ACCOUNT_LIST_OPEN_RATIO
    assert anchors.check_account_list_open(open_gray).ok
    assert not anchors.check_login_ready(open_gray).ok


def test_detect_game_state_prioritises_popup_and_distinguishes_lobby():
    lobby_gray = _base_frame()
    _paste_template(lobby_gray, 'lobby_hud')
    state = anchors.detect_game_state(lobby_gray)
    assert state.state == 'lobby'
    assert state.lobby_score > 0.99
    assert state.popup_score < 0.88

    popup_gray = _base_frame()
    _paste_template(popup_gray, 'popup_continue')
    state = anchors.detect_game_state(popup_gray)
    assert state.state == 'popup'
    assert state.popup_score > 0.99
    assert state.lobby_score < 0.88

    unknown_gray = _base_frame()
    assert anchors.detect_game_state(unknown_gray).state == 'unknown'


def _ocr_data(texts, lefts, tops, widths, heights, confs):
    return {
        'text': [''] + list(texts),
        'left': ['0'] + list(lefts),
        'top': ['0'] + list(tops),
        'width': ['0'] + list(widths),
        'height': ['0'] + list(heights),
        'conf': ['-1'] + list(confs),
    }


def test_find_text_anchor_coarse_scan_then_refine_merges_tokens(monkeypatch):
    calls = []

    def fake_image_to_data(image, lang=None, config=None, output_type=None):
        calls.append(config)
        if '--psm 11' in config:
            # 整屏粗扫只识别到“烽火”，与抓到的截图一致。
            return _ocr_data(['烽火'], [100], [200], [40], [20], [95])
        if '--psm 6' in config:
            # 局部放大 2 倍后，同一行的 token 被拆成“烽火”“地”“带”，需要合并。
            return _ocr_data(
                ['烽火', '地', '带'], [60, 156, 190], [76, 76, 76],
                [90, 30, 30], [40, 40, 40], [95, 90, 90])
        raise AssertionError(f'意外的 OCR 配置: {config}')

    monkeypatch.setattr(anchors.pytesseract, 'image_to_data', fake_image_to_data)
    gray = _base_frame()

    hit = anchors.find_text_anchor(gray, verbose=False)

    assert hit is not None
    assert hit.text == '烽火地带'
    assert hit.score == 100.0
    # 粗扫候选 (100,200) 的局部裁剪从 (70,160) 开始；放大 2 倍后的三 token
    # 合并后 bbox 为 x=100..180, y=198..218。
    assert hit.bbox == (100, 198, 80, 20)
    assert hit.center == (140, 208)
    assert len(calls) == 2
    assert '--psm 11' in calls[0]
    assert '--psm 6' in calls[1]


def test_find_text_anchor_returns_none_when_no_candidate(monkeypatch):
    calls = []

    def fake_image_to_data(image, lang=None, config=None, output_type=None):
        calls.append(config)
        return _ocr_data([], [], [], [], [], [])

    monkeypatch.setattr(anchors.pytesseract, 'image_to_data', fake_image_to_data)
    gray = _base_frame()

    assert anchors.find_text_anchor(gray, verbose=False) is None
    # 1.0× 没找到候选，再试 1.5×；两次粗扫都没有结果。
    assert len(calls) == 2


def test_find_text_anchor_skips_fragments_covered_by_confirmed_hit(monkeypatch):
    """“烽火地带”被拆成多个粗扫碎片时，首个候选确认后其余碎片不再重复放大 OCR。"""
    calls = []

    def fake_image_to_data(image, lang=None, config=None, output_type=None):
        calls.append(config)
        if '--psm 11' in config:
            return _ocr_data(['烽火', '地', '带'], [100, 146, 168], [200, 196, 196],
                             [40, 21, 19], [20, 36, 36], [95, 93, 76])
        if '--psm 6' in config:
            return _ocr_data(
                ['烽火', '地', '带'], [60, 156, 190], [76, 76, 76],
                [90, 30, 30], [40, 40, 40], [95, 90, 90])
        raise AssertionError(f'意外的 OCR 配置: {config}')

    monkeypatch.setattr(anchors.pytesseract, 'image_to_data', fake_image_to_data)
    hit = anchors.find_text_anchor(_base_frame(), verbose=False)

    assert hit is not None
    assert hit.text == '烽火地带'
    assert hit.score == 100.0
    assert len(calls) == 2
    assert sum('--psm 6' in c for c in calls) == 1


def _orange_button_frame():
    """合成深色背景上的橙色按钮（与真实按钮同尺寸同位置），返回 (BGR, 灰度)。"""
    bgr = np.full((anchors.BASE_HEIGHT, anchors.BASE_WIDTH, 3), 30, dtype=np.uint8)
    bgr[893:943, 1409:1669] = (47, 159, 255)  # BGR 橙色
    return bgr, cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)


def _fake_ocr(texts, confs=None, lefts=None):
    confs = confs if confs is not None else [95] * len(texts)
    lefts = lefts if lefts is not None else [10 + 30 * i for i in range(len(texts))]
    return _ocr_data(
        list(texts), lefts, [5] * len(texts), [20] * len(texts), [20] * len(texts), confs)


def test_launch_button_state_template_hit_is_launch_without_ocr(monkeypatch):
    gray = _base_frame()
    _paste_template(gray, 'launch_button')

    def fail_ocr(*args, **kwargs):
        raise AssertionError('模板命中时不应再跑 OCR')

    monkeypatch.setattr(anchors.pytesseract, 'image_to_data', fail_ocr)
    result = anchors.detect_launch_button_state(gray=gray)
    assert result.ok and result.state == 'launch'
    assert result.label == '启动'


def test_launch_button_state_detects_update_from_orange_button_ocr(monkeypatch):
    bgr, gray = _orange_button_frame()
    calls = []

    def fake_ocr(image, lang=None, config=None, output_type=None):
        calls.append((image.shape[:2], lang, config))
        return _fake_ocr(['更', '新'], confs=[95, 92])

    monkeypatch.setattr(anchors.pytesseract, 'image_to_data', fake_ocr)
    result = anchors.detect_launch_button_state(gray=gray, bgr=bgr)
    assert result.ok and result.state == 'update'
    assert result.label == '更新'
    assert result.label_score == 100.0
    # 橙色掩码定位到的按钮 bbox 应与合成的按钮一致（而不是整块搜索窗）
    assert result.bbox == (1409, 893, 260, 50)
    assert result.center == (1539, 918)
    assert len(calls) == 1
    _, lang, config = calls[0]
    assert lang == 'chi_sim' and '--psm 7' in config
    # OCR 输入为按钮内区放大 2× 的二值图
    inset = anchors.LAUNCH_LABEL_INSET
    assert calls[0][0] == ((50 - 2 * inset) * 2, (260 - 2 * inset) * 2)


@pytest.mark.parametrize('tokens,confs,expected', [
    (['启', '动'], [95, 92], 'launch'),       # 模板失效时的 OCR 兜底
    (['启动'], [95], 'launch'),
    (['更', '新', '中'], [95, 92, 90], 'unknown'),  # 80 分，不能被当成“更新”
    (['启', '动', '中'], [95, 92, 90], 'unknown'),
    (['暂', '停'], [95, 92], 'unknown'),
    (['火', '更', '新'], [95, 92, 90], 'update'),      # 图标等边缘噪声不阻止识别“更新”
    (['立', '即', '更', '新'], [95, 92, 90, 90], 'update'),
    (['暂', '停', '更', '新'], [95, 92, 90, 90], 'unknown'),  # 含进度词不能点
    (['更', '新', '完', '成'], [95, 92, 90, 90], 'unknown'),
    (['更', '新'], [10, 10], 'unknown'),       # 置信度不足
    ([], [], 'unknown'),
])
def test_launch_button_state_label_classification(monkeypatch, tokens, confs, expected):
    bgr, gray = _orange_button_frame()
    monkeypatch.setattr(anchors.pytesseract, 'image_to_data',
                        lambda *a, **k: _fake_ocr(tokens, confs=confs))
    result = anchors.detect_launch_button_state(gray=gray, bgr=bgr)
    assert result.state == expected
    assert result.ok == (expected != 'unknown')


def test_launch_button_state_requires_orange_button(monkeypatch):
    """没有橙色按钮本体时，即使 OCR 能读出“更新”也不能当成可点击按钮。"""
    bgr = np.full((anchors.BASE_HEIGHT, anchors.BASE_WIDTH, 3), 30, dtype=np.uint8)
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)

    def fail_ocr(*args, **kwargs):
        raise AssertionError('没有定位到按钮本体时不应跑 OCR')

    monkeypatch.setattr(anchors.pytesseract, 'image_to_data', fail_ocr)
    result = anchors.detect_launch_button_state(gray=gray, bgr=bgr)
    assert result.state == 'unknown' and not result.ok
    assert '橙色' in result.detail


def test_launch_button_state_ocr_error_returns_unknown(monkeypatch):
    bgr, gray = _orange_button_frame()

    def broken_ocr(*args, **kwargs):
        raise RuntimeError('tesseract 失败')

    monkeypatch.setattr(anchors.pytesseract, 'image_to_data', broken_ocr)
    result = anchors.detect_launch_button_state(gray=gray, bgr=bgr)
    assert result.state == 'unknown' and not result.ok
    assert 'OCR 失败' in result.detail and 'tesseract 失败' in result.detail
