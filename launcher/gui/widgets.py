"""可复用 GUI 组件：状态卡、日志视图、配置表单。

只依赖 PySide6 与 launcher.core；样式全部引用 style.py 的令牌/QSS。
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from launcher.core.config_editor import ConfigView
from launcher.gui import style


class StatusCard(QFrame):
    """控制台状态卡：服务状态 / 版本 / 端口 / WebUI 地址。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("statusCard")
        self.setMinimumWidth(480)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(12)

        title = QLabel("服务概览")
        title.setObjectName("logTitle")
        layout.addWidget(title)

        grid = QWidget(self)
        grid_layout = QGridLayout(grid)
        grid_layout.setContentsMargins(0, 0, 0, 0)
        grid_layout.setHorizontalSpacing(24)
        grid_layout.setVerticalSpacing(10)
        grid_layout.setColumnStretch(0, 1)
        grid_layout.setColumnStretch(1, 1)

        self._values: dict[str, QLabel] = {}
        pairs = [
            ("服务状态", "status"),
            ("版本", "version"),
            ("端口", "port"),
            ("WebUI 地址", "address"),
        ]
        for index, (label_text, key) in enumerate(pairs):
            row, column = divmod(index, 2)
            cell = QWidget(grid)
            cell_layout = QVBoxLayout(cell)
            cell_layout.setContentsMargins(0, 0, 0, 0)
            cell_layout.setSpacing(4)

            caption = QLabel(label_text)
            caption.setObjectName("cardLabel")
            value = QLabel("—")
            value.setObjectName("cardValue")
            value.setWordWrap(True)
            value.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
            )
            cell_layout.addWidget(caption)
            cell_layout.addWidget(value)
            grid_layout.addWidget(cell, row, column)
            self._values[key] = value

        layout.addWidget(grid)

    def set_data(self, *, status: str, port: int, webui_address: str) -> None:
        """更新四个展示字段；版本由 style.py 统一给出。"""
        self._values["status"].setText(status)
        self._values["version"].setText(style.APP_VERSION)
        self._values["port"].setText(str(port))
        self._values["address"].setText(webui_address)


class LogView(QFrame):
    """只读日志视图；compact 模式用于控制台尾部预览。"""

    def __init__(
        self,
        *,
        compact: bool = False,
        tail_limit: int = 2000,
        with_controls: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("logFrame")
        self._auto_scroll = True

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        if with_controls:
            header = QHBoxLayout()
            header.setContentsMargins(0, 0, 0, 0)
            header.setSpacing(12)

            title = QLabel("实时日志")
            title.setObjectName("logTitle")
            header.addWidget(title)
            header.addStretch(1)

            self._auto_scroll_check = QCheckBox("自动滚动")
            self._auto_scroll_check.setChecked(True)
            self._auto_scroll_check.toggled.connect(self.set_auto_scroll)
            header.addWidget(self._auto_scroll_check)

            clear_button = QPushButton("清空视图")
            clear_button.setProperty("variant", "secondary")
            clear_button.clicked.connect(self.clear_view)
            header.addWidget(clear_button)
            layout.addLayout(header)
        else:
            self._auto_scroll_check = None
            title = QLabel("日志尾部预览")
            title.setObjectName("logTitle")
            layout.addWidget(title)

        # QPlainTextEdit 才有 setMaximumBlockCount（日志环形截断）；QTextEdit 没有。
        self._edit = QPlainTextEdit(self)
        self._edit.setObjectName("logView")
        self._edit.setReadOnly(True)
        self._edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self._edit.setMaximumBlockCount(tail_limit)
        self._edit.setPlaceholderText("暂无日志输出")
        layout.addWidget(self._edit, 1)

        if compact:
            self.setMinimumHeight(120)

    @property
    def auto_scroll_enabled(self) -> bool:
        return self._auto_scroll

    def set_auto_scroll(self, enabled: bool) -> None:
        self._auto_scroll = bool(enabled)
        if self._auto_scroll_check is not None:
            self._auto_scroll_check.setChecked(self._auto_scroll)

    def set_lines(self, lines: list[str]) -> None:
        """整体替换视图内容（用于首屏载入或重新进入日志页）。"""
        self._edit.setPlainText("\n".join(lines))
        if self._auto_scroll:
            bar = self._edit.verticalScrollBar()
            bar.setValue(bar.maximum())

    def append_line(self, line: str) -> None:
        """追加单行；关闭自动滚动时保留当前滚动位置。"""
        bar = self._edit.verticalScrollBar()
        previous = bar.value()
        self._edit.appendPlainText(line)  # QPlainTextEdit 用 appendPlainText，无 append()
        if self._auto_scroll:
            bar.setValue(bar.maximum())
        else:
            bar.setValue(previous)

    def clear_view(self) -> None:
        """只清空视图，不触碰 LogBuffer。"""
        self._edit.clear()


class ConfigForm(QWidget):
    """ConfigView 十字段表单；LLM / 服务 / 人格 / QQ 四组，可纵向滚动。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._fields: dict[str, QWidget] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        scroll = QScrollArea(self)
        scroll.setObjectName("configScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        host = QWidget(scroll)
        host.setObjectName("configHost")
        host.setMinimumWidth(560)
        form_layout = QVBoxLayout(host)
        form_layout.setContentsMargins(22, 18, 22, 18)
        form_layout.setSpacing(14)

        self._add_group(form_layout, "LLM")
        llm = QFormLayout()
        llm.setContentsMargins(0, 0, 0, 0)
        llm.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        llm.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        llm.setHorizontalSpacing(16)
        llm.setVerticalSpacing(10)
        self._add_text(llm, "provider", "接口协议")
        self._add_text(llm, "base_url", "接口地址")
        self._add_text(llm, "api_key", "API 密钥", password=True)
        self._add_text(llm, "model", "模型名称")
        form_layout.addLayout(llm)

        self._add_group(form_layout, "服务")
        service = QFormLayout()
        service.setContentsMargins(0, 0, 0, 0)
        service.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        service.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        service.setHorizontalSpacing(16)
        service.setVerticalSpacing(10)
        self._add_text(service, "webui_host", "监听地址")
        self._add_spin(service, "webui_port", "WebUI 端口", 1, 65535)
        self._add_text(service, "webui_token", "访问令牌", password=True)
        form_layout.addLayout(service)

        self._add_group(form_layout, "人格")
        persona = QFormLayout()
        persona.setContentsMargins(0, 0, 0, 0)
        persona.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        persona.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        persona.setHorizontalSpacing(16)
        persona.setVerticalSpacing(10)
        self._add_text(persona, "persona_name", "人格名称")
        form_layout.addLayout(persona)

        self._add_group(form_layout, "QQ")
        qq = QFormLayout()
        qq.setContentsMargins(0, 0, 0, 0)
        qq.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        qq.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        qq.setHorizontalSpacing(16)
        qq.setVerticalSpacing(10)
        self._add_check(qq, "qq_official_enabled", "官方机器人")
        self._add_check(qq, "qq_onebot_enabled", "OneBot 适配器")
        form_layout.addLayout(qq)

        hint = QLabel("密钥与令牌仅在本地配置中保存，输入框不回显内容。")
        hint.setObjectName("fieldHint")
        hint.setWordWrap(True)
        form_layout.addWidget(hint)
        form_layout.addStretch(1)

        scroll.setWidget(host)
        root.addWidget(scroll, 1)

    @staticmethod
    def _add_group(layout: QVBoxLayout, text: str) -> None:
        label = QLabel(text)
        label.setObjectName("groupTitle")
        layout.addWidget(label)

    def _add_text(
        self,
        layout: QFormLayout,
        key: str,
        label: str,
        *,
        password: bool = False,
    ) -> None:
        edit = QLineEdit(self)
        if password:
            edit.setEchoMode(QLineEdit.EchoMode.Password)
        layout.addRow(label, edit)
        self._fields[key] = edit

    def _add_spin(
        self,
        layout: QFormLayout,
        key: str,
        label: str,
        minimum: int,
        maximum: int,
    ) -> None:
        spin = QSpinBox(self)
        spin.setRange(minimum, maximum)
        layout.addRow(label, spin)
        self._fields[key] = spin

    def _add_check(self, layout: QFormLayout, key: str, label: str) -> None:
        check = QCheckBox(self)
        layout.addRow(label, check)
        self._fields[key] = check

    def load(self, view: ConfigView) -> None:
        """把磁盘视图填入表单。"""
        self._fields["provider"].setText(view.provider)
        self._fields["base_url"].setText(view.base_url)
        self._fields["api_key"].setText(view.api_key)
        self._fields["model"].setText(view.model)
        self._fields["persona_name"].setText(view.persona_name)
        self._fields["webui_host"].setText(view.webui_host)
        self._fields["webui_port"].setValue(int(view.webui_port))
        self._fields["webui_token"].setText(view.webui_token)
        self._fields["qq_official_enabled"].setChecked(view.qq_official_enabled)
        self._fields["qq_onebot_enabled"].setChecked(view.qq_onebot_enabled)

    def apply_to(self, view: ConfigView) -> ConfigView:
        """把表单值写回传入的视图，保留调用方先 load 得到的其它字段。"""
        view.provider = self._fields["provider"].text().strip()
        view.base_url = self._fields["base_url"].text().strip()
        view.api_key = self._fields["api_key"].text().strip()
        view.model = self._fields["model"].text().strip()
        view.persona_name = self._fields["persona_name"].text().strip()
        view.webui_host = self._fields["webui_host"].text().strip()
        view.webui_port = int(self._fields["webui_port"].value())
        view.webui_token = self._fields["webui_token"].text().strip()
        view.qq_official_enabled = bool(
            self._fields["qq_official_enabled"].isChecked()
        )
        view.qq_onebot_enabled = bool(
            self._fields["qq_onebot_enabled"].isChecked()
        )
        return view
