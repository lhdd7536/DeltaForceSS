"""核心业务包：单账号制造与多账号辅助逻辑。

- utils — 共享工具（路径/休眠/编码/YAML/点击）
- config_store — 配置加载与全局状态
- vision — 截图与图像处理
- ocr — OCR 识别与文本匹配
- automator — 单账号制造业务流程
- wegame_switcher — WeGame 窗口管理
- replenishment — 制造材料补货
- debug_capture — 独立调试截图捕获
- anchors — 登录链画面锚点（模板 / ROI / OCR 语义锚点）
- foreground_watch — 登录链前台切换事件监听
- tesseract_runtime — pytesseract 子进程 CREATE_NO_WINDOW 补丁（防止控制台窗口抢前台）
"""

from core.tesseract_runtime import patch_pytesseract_no_console

patch_pytesseract_no_console()
