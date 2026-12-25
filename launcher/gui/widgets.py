"""可复用 GUI 组件：状态卡、日志视图、配置表单。

只依赖 PySide6 与 launcher.core；样式全部引用 style.py 的令牌/QSS，
按钮、勾选框与导航等 Fluent 部件来自 launcher.gui.fluent。
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (
    QButtonGroup,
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
from launcher.gui.fluent import FluentButton, FluentCheckBox

TOOLBAR_BUTTON_HEIGHT = style.BUTTON_HEIGHT_COMPACT


def _fill_numeric(widget: QWidget, value: object) -> tuple[bool, float]:
    """把配置值填进数值控件；返回（是否被控件范围夹紧, 控件显示值）。

    QSpinBox / QDoubleSpinBox 会把越界值静默夹紧到范围内，直接读回就会把用户
    配置改掉；调用方据此保留原值并提示。
    """
    widget.setValue(value)
    shown = float(widget.value())
    return abs(shown - float(value)) > 1e-9, shown


class StatusCard(QFrame):
    """控制台概览卡：服务状态 / 版本 / 端口 / WebUI 地址，右侧由主窗口放操作按钮。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("panel")
        self.setMinimumWidth(560)

        self._card_layout = QHBoxLayout(self)
        self._card_layout.setContentsMargins(20, 16, 20, 16)
        self._card_layout.setSpacing(24)

        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        title = QLabel("服务概览")
        title.setObjectName("panelTitle")
        layout.addWidget(title)

        grid = QWidget(self)
        grid_layout = QGridLayout(grid)
        grid_layout.setContentsMargins(0, 0, 0, 0)
        grid_layout.setHorizontalSpacing(24)
        grid_layout.setVerticalSpacing(10)
        grid_layout.setColumnStretch(0, 1)
        grid_layout.setColumnStretch(1, 1)

        self._values: dict[str, QLabel] = {}
        self._shown: dict[str, str] = {}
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
        self._card_layout.addLayout(layout, 1)

    def content_layout(self) -> QHBoxLayout:
        """卡片内容区：左侧概览、右侧操作按钮。"""
        return self._card_layout

    def set_data(self, *, status: str, port: int, webui_address: str, version: str) -> None:
        """更新四个展示字段；版本是核心版本（启动器版本留在关于页）。

        状态每 500ms 刷新一次：只有值真的变了才 setText，否则会清掉用户选中的文本。
        """
        self._set_value("status", status)
        self._set_value("version", version)
        self._set_value("port", str(port))
        self._set_value("address", webui_address)

    def _set_value(self, key: str, text: str) -> None:
        if self._shown.get(key) == text:
            return
        self._shown[key] = text
        self._values[key].setText(text)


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

            self._auto_scroll_check = FluentCheckBox("自动滚动")
            self._auto_scroll_check.setChecked(True)
            self._auto_scroll_check.toggled.connect(self.set_auto_scroll)
            header.addWidget(self._auto_scroll_check)

            clear_button = FluentButton("清空视图", variant="secondary", compact=True)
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
        self._timeout_clamped: tuple[float, float] | None = None  # (原值, 控件显示值)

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
        self._enabled = FluentCheckBox("启用", self)
        remove = FluentButton("删除", variant="secondary", danger=True, compact=True)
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
        clamped, shown = _fill_numeric(self._timeout, float(server.timeout))
        self._timeout_clamped = (float(server.timeout), shown) if clamped else None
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
        timeout = float(self._timeout.value())
        if self._timeout_clamped is not None and timeout == self._timeout_clamped[1]:
            timeout = self._timeout_clamped[0]  # 用户没动过：保留原值，不写回夹紧后的值
        return MCPServerConfig(
            name=self._name.text().strip(),
            enabled=self._enabled.isChecked(),
            transport=self._transport.currentData(),
            command=self._command.text().strip(),
            args=[line.strip() for line in self._args.toPlainText().splitlines() if line.strip()],
            env=env,
            url=self._url.text().strip(),
            timeout=timeout,
        )

    def clamped_timeout(self) -> float | None:
        """超时被控件范围夹紧时返回原值（界面据此提示），否则 None。"""
        return self._timeout_clamped[0] if self._timeout_clamped is not None else None


class MCPServersEditor(QWidget):
    """MCP 服务器列表：动态增删卡片，读回时逐个校验。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._cards: list[MCPServerCard] = []

        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(10)

        self._add_button = FluentButton("添加 MCP 服务器", variant="secondary", compact=True)
        self._add_button.clicked.connect(self._on_add)
        self._layout.addWidget(self._add_button, 0, Qt.AlignmentFlag.AlignLeft)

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

    def clamped_fields(self) -> list[str]:
        """超时被控件范围夹紧（已保留原值）的服务器，界面据此提示。"""
        result: list[str] = []
        for index, card in enumerate(self._cards, start=1):
            original = card.clamped_timeout()
            if original is not None:
                result.append(f"第 {index} 个 MCP 服务器的超时（原值 {original}）")
        return result


class ConfigForm(QWidget):
    """启动器配置表单：控件与分组全部由 config_editor.FIELD_SPECS 生成。

    布局是分类设置外壳：左侧浅青分类栏，右侧浅灰内框里的白色分组。
    所有分组的控件同时存在（隐藏的分组不占布局高度），所以 load / apply_to
    与当前显示的分类无关。
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._fields: dict[str, QWidget] = {}
        self._groups: dict[str, QFrame] = {}
        self._tabs: dict[str, QPushButton] = {}
        self._clamped: dict[str, tuple[object, float]] = {}

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        shell = QFrame(self)
        shell.setObjectName("optionsShell")
        shell_layout = QHBoxLayout(shell)
        shell_layout.setContentsMargins(0, 0, 0, 0)
        shell_layout.setSpacing(0)

        # 分类栏：窗口矮时自身可滚动（表单区另有一个滚动区）
        nav_scroll = QScrollArea(shell)
        nav_scroll.setObjectName("optionsNav")
        nav_scroll.setWidgetResizable(True)
        nav_scroll.setFrameShape(QFrame.Shape.NoFrame)
        nav_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        nav_scroll.setFixedWidth(196)
        nav_palette = nav_scroll.viewport().palette()
        nav_palette.setColor(QPalette.ColorRole.Base, QColor(style.BACKGROUND_2))
        nav_scroll.viewport().setPalette(nav_palette)

        nav = QWidget(nav_scroll)
        nav_layout = QVBoxLayout(nav)
        nav_layout.setContentsMargins(0, 0, 0, 14)
        nav_layout.setSpacing(0)
        tab_group = QButtonGroup(self)
        tab_group.setExclusive(True)

        scroll = QScrollArea(shell)
        scroll.setObjectName("configScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        # 表单随宽度伸缩，不横向滚动（高度可滚动的控件会让 Qt 多画一条无用的横条）
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        host = QWidget(scroll)
        host.setObjectName("configHost")
        host.setMinimumWidth(560)
        pane = QVBoxLayout(host)
        pane.setContentsMargins(10, 10, 10, 10)
        pane.setSpacing(8)

        groups: dict[str, list[FieldSpec]] = {}
        for spec in FIELD_SPECS:
            groups.setdefault(spec.group, []).append(spec)

        for group_name, specs in groups.items():
            group_layout = self._add_group(pane, group_name)
            tab = QPushButton(group_name, nav)
            tab.setObjectName("optionsTab")
            tab.setProperty("fx", "pivot")
            tab.setCheckable(True)
            tab.setCursor(Qt.CursorShape.PointingHandCursor)
            tab.clicked.connect(
                lambda _checked=False, name=group_name: self._show_group(name)
            )
            tab_group.addButton(tab)
            nav_layout.addWidget(tab)
            self._tabs[group_name] = tab

            form = self._new_form(group_layout)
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
                group_layout.addWidget(caption)
                self._servers = MCPServersEditor(self)
                group_layout.addWidget(self._servers)
                servers_hint = QLabel(
                    "stdio 以子进程启动命令；sse / http 连接远程端点。保存后需重启服务。",
                    self,
                )
                servers_hint.setObjectName("fieldHint")
                servers_hint.setWordWrap(True)
                group_layout.addWidget(servers_hint)
            group_layout.addStretch(1)

        nav_layout.addStretch(1)

        nav_scroll.setWidget(nav)
        scroll.setWidget(host)
        shell_layout.addWidget(nav_scroll)
        shell_layout.addWidget(scroll, 1)
        root.addWidget(shell, 1)

        self._show_group(next(iter(groups), ""))

    def _add_group(self, layout: QVBoxLayout, text: str) -> QVBoxLayout:
        """一个分类面板：浅灰内框 + 白色分组 + 青色竖条标题。"""
        panel = QFrame(self)
        panel.setObjectName("optionsPanel")
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(8, 8, 8, 8)
        panel_layout.setSpacing(0)

        group = QFrame(panel)
        group.setObjectName("optionGroup")
        group_layout = QVBoxLayout(group)
        group_layout.setContentsMargins(18, 16, 18, 16)
        group_layout.setSpacing(12)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(8)
        bar = QFrame(group)
        bar.setObjectName("optionBar")
        bar.setFixedSize(3, 18)
        title = QLabel(text, group)
        title.setObjectName("groupTitle")
        head.addWidget(bar, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addWidget(title)
        head.addStretch(1)
        group_layout.addLayout(head)

        panel_layout.addWidget(group)
        layout.addWidget(panel)
        self._groups[text] = panel
        return group_layout

    def _show_group(self, name: str) -> None:
        for key, panel in self._groups.items():
            panel.setVisible(key == name)
            self._tabs[key].setChecked(key == name)

    @staticmethod
    def _new_form(layout: QVBoxLayout) -> QFormLayout:
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setLabelAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(10)
        layout.addLayout(form)
        return form

    def _build_widget(self, spec: FieldSpec) -> QWidget:
        if spec.kind == "bool":
            widget: QWidget = FluentCheckBox(self)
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
        """把磁盘视图填入表单；被控件范围夹紧的数值记下来，保存时保留原值。"""
        self._clamped.clear()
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
                clamped, shown = _fill_numeric(widget, value)
                if clamped:
                    self._clamped[spec.view_key] = (value, shown)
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
            elif spec.kind in ("int", "float"):
                value = widget.value()
                entry = self._clamped.get(spec.view_key)
                if entry is not None and float(value) == entry[1]:
                    value = entry[0]  # 用户没动过：保留原值，不静默写回夹紧后的值
            elif spec.kind == "multiline":
                value = widget.toPlainText()
            else:
                value = widget.text().strip()
            setattr(view, spec.view_key, value)
        view.mcp_servers = self._servers.servers()
        return view

    def clamped_fields(self) -> list[str]:
        """被控件范围夹紧、已保留原值的字段（保存后由界面提示用户）。"""
        result: list[str] = []
        for spec in FIELD_SPECS:
            entry = self._clamped.get(spec.view_key)
            if entry is not None:
                result.append(f"{spec.label}（原值 {entry[0]}）")
        return result + self._servers.clamped_fields()
