"""Shared CJK font discovery for matplotlib-based charts."""

from pathlib import Path

from matplotlib import font_manager


def find_cjk_font() -> str | None:
    """Find a CJK-capable font available on this system."""
    # 1. Hardcoded common paths
    candidates = [
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "C:\\Windows\\Fonts\\msyh.ttc",
        "C:\\Windows\\Fonts\\simhei.ttf",
        "C:\\Windows\\Fonts\\simsun.ttc",
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/System/Library/Fonts/STHeiti Light.ttc",
        "/Library/Fonts/Arial Unicode.ttf",
    ]
    for path in candidates:
        if Path(path).exists():
            return path

    # 2. Search matplotlib's own font list for CJK fonts
    cjk_keywords = ["CJK", "WenQuanYi", "Noto Sans", "SimHei", "SimSun", "Microsoft YaHei"]
    for f in font_manager.fontManager.ttflist:
        for kw in cjk_keywords:
            if kw.lower() in f.name.lower():
                return f.fname

    return None


CHART_FONT_PATH = find_cjk_font()
