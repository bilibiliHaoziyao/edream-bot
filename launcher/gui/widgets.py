"""可复用 GUI 组件：状态卡、日志视图、配置表单。

只依赖 PySide6 与 launcher.core；样式全部引用 style.py 的令牌/QSS。
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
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

from launcher.core.config_editor import (
    FIELD_SPECS,
    MCP_GROUP,
    MCP_TRANSPORTS,
    ConfigView,
    FieldSpec,
    MCPServerConfig,
)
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


class MCPServerCard(QFrame):
    """单个 MCP 服务器的编辑卡片：名称 / 传输方式 / 命令 / 参数 / 环境变量 / 端点 / 超时。"""

    remove_requested = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("serverCard")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(12)
        title = QLabel("名称", self)
        title.setObjectName("serverTitle")
        self._name = QLineEdit(self)
        self._name.setPlaceholderText("只能包含字母、数字、下划线、连字符")
        self._enabled = QCheckBox("启用", self)
        remove = QPushButton("删除", self)
        remove.setProperty("variant", "danger")
        remove.clicked.connect(lambda: self.remove_requested.emit(self))
        head.addWidget(title)
        head.addWidget(self._name, 1)
        head.addWidget(self._enabled)
        head.addWidget(remove)
        layout.addLayout(head)

        self._form = QFormLayout()
        self._form.setContentsMargins(0, 0, 0, 0)
        self._form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self._form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self._form.setHorizontalSpacing(16)
        self._form.setVerticalSpacing(8)

        self._transport = QComboBox(self)
        for value, label in MCP_TRANSPORTS:
            self._transport.addItem(label, value)
        self._timeout = QDoubleSpinBox(self)
        self._timeout.setDecimals(2)
        self._timeout.setRange(0.0, 3600.0)
        self._timeout.setSingleStep(1.0)
        self._command = QLineEdit(self)
        self._command.setPlaceholderText("stdio 方式必填，例如 npx")
        self._args = QPlainTextEdit(self)
        self._args.setObjectName("configText")
        self._args.setPlaceholderText("每行一个参数")
        self._args.setMinimumHeight(72)
        self._env = QPlainTextEdit(self)
        self._env.setObjectName("configText")
        self._env.setPlaceholderText("每行一个，格式 KEY=VALUE")
        self._env.setMinimumHeight(72)
        self._url = QLineEdit(self)
        self._url.setPlaceholderText("sse / http 方式必填")

        self._form.addRow("传输方式", self._transport)
        self._form.addRow("超时（秒）", self._timeout)
        self._form.addRow("命令", self._command)
        self._form.addRow("参数", self._args)
        self._form.addRow("环境变量", self._env)
        self._form.addRow("端点地址", self._url)
        layout.addLayout(self._form)

        self._transport.currentIndexChanged.connect(self._sync_transport)
        self._sync_transport()

    def _sync_transport(self) -> None:
        stdio = self._transport.currentData() == "stdio"
        for widget in (self._command, self._args, self._env):
            self._form.setRowVisible(widget, stdio)
        self._form.setRowVisible(self._url, not stdio)

    def set_server(self, server: MCPServerConfig) -> None:
        self._name.setText(server.name)
        self._enabled.setChecked(server.enabled)
        index = self._transport.findData(server.transport)
        if index < 0:
            self._transport.addItem(server.transport, server.transport)
            index = self._transport.findData(server.transport)
        self._transport.setCurrentIndex(index)
        self._command.setText(server.command)
        self._args.setPlainText("\n".join(server.args))
        self._env.setPlainText("\n".join(f"{key}={value}" for key, value in server.env.items()))
        self._url.setText(server.url)
        self._timeout.setValue(float(server.timeout))
        self._sync_transport()

    def server(self) -> MCPServerConfig:
        """读回卡片内容；环境变量格式错误在此抛出，其余规则交给模型校验。"""
        env: dict[str, str] = {}
        for line in self._env.toPlainText().splitlines():
            text = line.strip()
            if not text:
                continue
            key, sep, value = text.partition("=")
            if not sep or not key.strip():
                raise ValueError(f"环境变量「{text}」格式应为 KEY=VALUE")
            env[key.strip()] = value
        return MCPServerConfig(
            name=self._name.text().strip(),
            enabled=self._enabled.isChecked(),
            transport=self._transport.currentData(),
            command=self._command.text().strip(),
            args=[line.strip() for line in self._args.toPlainText().splitlines() if line.strip()],
            env=env,
            url=self._url.text().strip(),
            timeout=float(self._timeout.value()),
        )


class MCPServersEditor(QWidget):
    """MCP 服务器列表：动态增删卡片，读回时逐个校验。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._cards: list[MCPServerCard] = []

        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(10)

        self._add_button = QPushButton("添加 MCP 服务器", self)
        self._add_button.setProperty("variant", "secondary")
        self._add_button.clicked.connect(self._on_add)
        self._layout.addWidget(self._add_button)

    def load(self, servers: list[MCPServerConfig]) -> None:
        for card in list(self._cards):
            self._drop(card)
        for server in servers:
            self._append(server)

    def _append(self, server: MCPServerConfig) -> None:
        card = MCPServerCard(self)
        card.set_server(server)
        card.remove_requested.connect(self._drop)
        self._cards.append(card)
        self._layout.insertWidget(self._layout.count() - 1, card)

    def _drop(self, card: MCPServerCard) -> None:
        if card in self._cards:
            self._cards.remove(card)
        card.setParent(None)
        card.deleteLater()

    def _on_add(self) -> None:
        self._append(MCPServerConfig())

    def servers(self) -> list[MCPServerConfig]:
        result: list[MCPServerConfig] = []
        names: set[str] = set()
        for index, card in enumerate(self._cards, start=1):
            try:
                server = card.server()
                server.validate()
            except ValueError as exc:
                raise ValueError(f"第 {index} 个 MCP 服务器：{exc}") from exc
            if server.name in names:
                raise ValueError(f"第 {index} 个 MCP 服务器：名称「{server.name}」重复")
            names.add(server.name)
            result.append(server)
        return result


class ConfigForm(QWidget):
    """启动器配置表单：控件与分组全部由 config_editor.FIELD_SPECS 生成。"""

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

        groups: dict[str, list[FieldSpec]] = {}
        for spec in FIELD_SPECS:
            groups.setdefault(spec.group, []).append(spec)

        for group_name, specs in groups.items():
            self._add_group(form_layout, group_name)
            form = self._new_form(form_layout)
            for spec in specs:
                widget = self._build_widget(spec)
                form.addRow(spec.label, widget)
                if spec.hint:
                    hint = QLabel(spec.hint, self)
                    hint.setObjectName("fieldHint")
                    hint.setWordWrap(True)
                    form.addRow("", hint)
            if group_name == MCP_GROUP:
                caption = QLabel("MCP 服务器", self)
                caption.setObjectName("cardLabel")
                form_layout.addWidget(caption)
                self._servers = MCPServersEditor(self)
                form_layout.addWidget(self._servers)
                servers_hint = QLabel(
                    "stdio 以子进程启动命令；sse / http 连接远程端点。保存后需重启服务。",
                    self,
                )
                servers_hint.setObjectName("fieldHint")
                servers_hint.setWordWrap(True)
                form_layout.addWidget(servers_hint)

        hint = QLabel("密钥与令牌仅在本地配置中保存，输入框不回显内容。", self)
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

    @staticmethod
    def _new_form(layout: QVBoxLayout) -> QFormLayout:
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(10)
        layout.addLayout(form)
        return form

    def _build_widget(self, spec: FieldSpec) -> QWidget:
        if spec.kind == "bool":
            widget: QWidget = QCheckBox(self)
        elif spec.kind == "select":
            combo = QComboBox(self)
            for value, label in spec.options:
                combo.addItem(label, value)
            widget = combo
        elif spec.kind == "int":
            spin = QSpinBox(self)
            low = int(spec.minimum) if spec.minimum is not None else 0
            high = int(spec.maximum) if spec.maximum is not None else 2_147_483_647
            spin.setRange(low, high)
            widget = spin
        elif spec.kind == "float":
            dspin = QDoubleSpinBox(self)
            low = float(spec.minimum) if spec.minimum is not None else 0.0
            high = float(spec.maximum) if spec.maximum is not None else 1_000_000_000.0
            dspin.setDecimals(2)
            dspin.setRange(low, high)
            dspin.setSingleStep(0.1)
            widget = dspin
        elif spec.kind == "multiline":
            edit = QPlainTextEdit(self)
            edit.setObjectName("configText")
            edit.setMinimumHeight(120)
            widget = edit
        else:
            line = QLineEdit(self)
            if spec.kind == "secret":
                line.setEchoMode(QLineEdit.EchoMode.Password)
            widget = line
        if spec.hint:
            widget.setToolTip(spec.hint)
        self._fields[spec.view_key] = widget
        return widget

    def load(self, view: ConfigView) -> None:
        """把磁盘视图填入表单。"""
        for spec in FIELD_SPECS:
            widget = self._fields[spec.view_key]
            value = getattr(view, spec.view_key)
            if spec.kind == "bool":
                widget.setChecked(bool(value))
            elif spec.kind == "select":
                index = widget.findData(value)
                if index < 0:
                    widget.addItem(str(value), value)
                    index = widget.findData(value)
                widget.setCurrentIndex(index)
            elif spec.kind in ("int", "float"):
                widget.setValue(value)
            elif spec.kind == "multiline":
                widget.setPlainText(str(value))
            else:
                widget.setText(str(value))
        self._servers.load(view.mcp_servers)

    def apply_to(self, view: ConfigView) -> ConfigView:
        """把表单值写回传入的视图；MCP 服务器内容不合法时抛 ValueError。"""
        for spec in FIELD_SPECS:
            widget = self._fields[spec.view_key]
            if spec.kind == "bool":
                value: object = widget.isChecked()
            elif spec.kind == "select":
                value = widget.currentData()
            elif spec.kind == "int":
                value = int(widget.value())
            elif spec.kind == "float":
                value = float(widget.value())
            elif spec.kind == "multiline":
                value = widget.toPlainText()
            else:
                value = widget.text().strip()
            setattr(view, spec.view_key, value)
        view.mcp_servers = self._servers.servers()
        return view
