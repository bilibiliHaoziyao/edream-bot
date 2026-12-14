"""WebUI 蔚蓝档案化外壳的源码契约（不启浏览器）。

真实渲染由无头浏览器逐页截图验收；这里锁住结构性的约定：BA 主题外壳、底部图标栏、
BA 组件类名、现场绘制的主标题标志，以及不带字体文件。
"""

from pathlib import Path

WEBUI = Path(__file__).resolve().parents[1] / "edream" / "webui"


def _read(name: str) -> str:
    return (WEBUI / name).read_text(encoding="utf-8")


def test_shell_uses_ba_theme_and_click_effects():
    html = _read("index.html")
    assert 'class="ba-theme ba-shell ba-app-shell app"' in html
    assert 'data-ba-effects="3"' in html
    assert 'href="ba/ba.css"' in html
    assert 'href="ba/ba-variants.css"' in html
    assert 'src="ba/ba-effects-upstream.js"' in html
    assert "ba/brand-logo/generator.js" in html


def test_main_navigation_is_bottom_icon_bar():
    html = _read("index.html")
    assert '<nav class="ba-bottom-nav" id="nav"' in html
    for route in ("dashboard", "chat", "settings", "plugins", "logs"):
        assert f'data-route="{route}"' in html
    # 0.4.6 起配置 / 预设 / 管理员收进「设置」中心，底部导航不再单列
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


def test_templates_use_ba_components():
    js = _read("app.js")
    for legacy in ("btn-primary", 'class="card"', "card-head", "switch-track", "config-layout"):
        assert legacy not in js
    for token in ("ba-button", "ba-panel", "ba-input", "ba-options", "ba-switch"):
        assert token in js


def test_brand_logo_is_drawn_with_system_font():
    html = _read("index.html")
    assert "generateLogo('慕寒', '忆梦'" in html
    generator = (WEBUI / "ba" / "brand-logo" / "generator.js").read_text(encoding="utf-8")
    assert "BA Rounded" in generator and "Microsoft YaHei" in generator
    fonts = [
        path
        for path in (WEBUI / "ba").rglob("*")
        if path.suffix.lower() in {".ttf", ".otf", ".woff", ".woff2"}
    ]
    assert fonts == []
