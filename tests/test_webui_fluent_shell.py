"""WebUI Microsoft Fluent 2 外壳的源码契约（不启浏览器）。

真实渲染由无头浏览器逐页截图验收；这里锁住结构性的约定：Fluent 主题外壳、
顶部导航（NavigationView Top 模式）、Fluent 组件类名、Fluent System Icons 内联图标，
以及不再引入蔚蓝档案素材。
"""

from pathlib import Path

WEBUI = Path(__file__).resolve().parents[1] / "edream" / "webui"


def _read(name: str) -> str:
    return (WEBUI / name).read_text(encoding="utf-8")


def test_shell_uses_fluent_theme():
    html = _read("index.html")
    assert '<div class="fx-theme fx-shell app">' in html
    assert 'href="fluent.css"' in html
    assert 'href="style.css"' in html
    assert 'name="color-scheme" content="light dark"' in html
    # 不再加载 BA 素材与点击光效
    for legacy in ("ba/ba.css", "ba/ba-variants.css", "ba-effects-upstream.js", "brand-logo/generator.js", "data-ba-effects"):
        assert legacy not in html
    assert not (WEBUI / "ba").exists()


def test_main_navigation_is_top_navigation_view():
    html = _read("index.html")
    assert '<nav class="fx-nav" id="nav" aria-label="主导航">' in html
    for route in ("dashboard", "chat", "settings", "plugins", "logs"):
        assert f'data-route="{route}"' in html
    # 0.4.6 起配置 / 预设 / 管理员收进「设置」中心，导航不再单列
    for route in ("config", "presets", "admins"):
        assert f'data-route="{route}"' not in html
    js = _read("app.js")
    assert "aria-current" in js
    assert "classList.toggle('active'" not in js


def test_settings_center_tabs_and_legacy_hashes():
    js = _read("app.js")
    for tab in ("platforms", "models", "presets", "admins", "config"):
        assert f"key: '{tab}'" in js
    # 旧 hash 仍然能用：落到设置中心对应的页签
    assert "LEGACY_SETTINGS_HASHES = { config: 'config', presets: 'presets', admins: 'admins' }" in js
    assert "renderPlatforms" in js and "renderModels" in js


def test_templates_use_fluent_components():
    js = _read("app.js")
    for legacy in ("btn-primary", 'class="card"', "card-head", "switch-track", "config-layout"):
        assert legacy not in js
    for token in ("fx-button", "fx-card", "fx-input", "fx-split", "fx-switch", "fx-nav"):
        assert token in js or token in _read("index.html")
    # BA 类名清零
    assert "ba-button" not in js and "ba-panel" not in js and "ba-input" not in js


def test_fluent_tokens_follow_microsoft_tokens():
    css = _read("fluent.css")
    # 官方 brandWeb 品牌色阶与中性色 alias 令牌
    for token in (
        "--brand-80: #0f6cbd;",
        "--colorNeutralForeground1: #242424;",
        "--colorNeutralBackground1: #ffffff;",
        "--colorNeutralStroke1: #d1d1d1;",
        "--colorBrandBackground: #0f6cbd;",
    ):
        assert token in css
    # 官方 borderRadius：控件 4px / 浮层 8px
    assert "--borderRadiusMedium: 4px;" in css
    assert "--borderRadiusXLarge: 8px;" in css
    # 官方阴影 ramp 与字体栈（Segoe UI + 中文回落 Microsoft YaHei UI）
    for token in ("--shadow2:", "--shadow4:", "--shadow16:", "--shadow64:"):
        assert token in css
    assert '"Segoe UI Variable"' in css and '"Microsoft YaHei UI"' in css
    # 官方动效时长与曲线
    assert "--durationFaster: 100ms;" in css and "--curveEasyEase:" in css
    # 深色主题跟随系统
    assert "@media (prefers-color-scheme: dark)" in css
    # 无障碍：减少动态效果
    assert "@media (prefers-reduced-motion: reduce)" in css


def test_icons_are_fluent_system_icons():
    html = _read("index.html")
    for symbol in ("i-dashboard", "i-chat", "i-config", "i-plugin", "i-logs", "i-add", "i-delete"):
        assert f'<symbol id="{symbol}"' in html
    # 单色 Fluent 图标用 currentColor，跟随主题前景色
    assert 'fill="currentColor"' in html


def test_brand_icon_is_launcher_tray_icon():
    """左上角品牌图标与 favicon 使用启动器 / 托盘同一套忆梦应用图标。"""
    html = _read("index.html")
    assert '<img class="brand-mark" src="app-icon.png"' in html
    assert 'class="brand-mark" aria-hidden="true">忆</span>' not in html
    assert '<link rel="icon" type="image/png" href="app-icon.png">' in html
    icon = WEBUI / "app-icon.png"
    assert icon.is_file() and icon.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    # 与启动器 / 托盘图标是同一张图（防止两边各改各的）
    launcher_icon = WEBUI.parents[1] / "launcher" / "assets" / "app.png"
    assert icon.read_bytes() == launcher_icon.read_bytes()
