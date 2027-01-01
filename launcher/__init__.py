"""慕寒忆梦 Windows 启动器（可选子系统）。

依赖方向：launcher.gui → launcher.core → edream.config。
edream 主包不 import 本包；只有打包启动器时才带入。

0.5.0 起启动器与核心各自独立编号：启动器版本只描述启动器自己，核心版本由核心包
自带（core.json），两者不再相等。
"""

__version__ = "1.1.0.0"

# GitHub 查不到最新核心时退回到这个已知可用的核心版本（与启动器版本无关）。
PINNED_CORE_VERSION = "0.7.3.1"
