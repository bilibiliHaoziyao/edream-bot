"""阶段二：配置页「+」号收纳与保存前必填校验（源码契约 + 静态断言）。"""

from __future__ import annotations

from pathlib import Path

WEBUI = Path(__file__).resolve().parents[1] / "edream" / "webui"


def _js() -> str:
    return (WEBUI / "app.js").read_text(encoding="utf-8")


def _css() -> str:
    return (WEBUI / "style.css").read_text(encoding="utf-8")


def test_platform_page_uses_add_button_and_modal_picker():
    js = _js()
    # 平台页只保留「已添加」面板 + 右上角「添加平台」，不再把全部类型摊在页面下方
    assert "<h3>可添加的平台</h3>" not in js
    assert "adapters-add-btn" in js
    assert "选择要添加的平台" in js
    assert "adapterTypeCardHTML" in js
    # 添加/编辑都走同一个可复用弹窗与表单挂载函数
    assert "function openConfigModal" in js
    assert "function mountAdapterForm" in js
    assert "function bindFormGuard" in js


def test_models_page_uses_add_button_and_modal_picker():
    js = _js()
    assert "<h3>可添加的模型服务</h3>" not in js
    assert "providers-add-btn" in js
    assert "选择模型服务预设" in js
    assert "providerPresetCardHTML" in js


def test_form_guard_disables_save_until_required_fields_filled():
    js = _js()
    # 必填校验函数存在并在保存前调用
    assert "function adapterProblems" in js
    assert "const providerProblems" in js
    assert "bindFormGuard(form, () => adapterProblems" in js
    assert "bindFormGuard(form, () => providerProblems(modal)" in js
    # 保存按钮在有问题时置灰
    assert "saveBtn.disabled = errors.length > 0" in js
    # 模态框支持 Esc / 遮罩 / 关闭按钮
    assert "if (e.key === 'Escape')" in js
    assert "data-modal-close" in js
    assert "if (e.target === wrap) closeModal();" in js


def test_modal_css_present_and_fluent_tokens_only():
    css = _css()
    assert ".ed-modal {" in css
    assert ".ed-modal__box" in css
    assert ".ed-modal__box--lg" in css
    # Fluent 2 遮罩令牌（colorBackgroundOverlay）
    assert "var(--colorBackgroundOverlay)" in css
    # 不使用旧版卡片类名，保持 Fluent 组件体系
    for legacy in ("btn-primary", "switch-track", "card-head"):
        assert legacy not in _js()


def test_modal_closed_on_route_change():
    js = _js()
    # 切页时关闭残留弹窗，避免遮罩盖住新页面
    assert "clearTimers();\n  closeModal();" in js
