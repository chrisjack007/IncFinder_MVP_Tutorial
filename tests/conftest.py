"""Expose the seven independent modules for direct function tests."""  # 让独立用例直接访问本版七模块。

import sys  # 当前测试进程的模块查找表。
from pathlib import Path  # 从本文件位置定位工程目录。

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))  # 优先查找同一份工程下的脚本，无需安装旧包。
