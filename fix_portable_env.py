# -*- coding: utf-8 -*-
"""校准便携 Python 环境中命令行启动器内嵌的绝对路径。

项目整体拷贝/换盘/改名/换机器后，.conda/Scripts/*.exe 里的 shebang
仍指向旧目录，导致 mineru 等命令静默失败。本脚本把它们改指当前目录，
使项目保持可移植。可独立运行，也可由 start.bat / run_chat.py 调用。
"""
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PY_EXE = ROOT / ".conda" / "python.exe"
SCRIPTS_DIR = ROOT / ".conda" / "Scripts"

# distlib 生成的 Windows 启动器在 PE 尾部内嵌 "#!<python.exe 绝对路径>\n"
SHEBANG_RE = re.compile(rb"#![A-Za-z]:[^\r\n]{0,400}?\.conda[\\/]python\.exe\r?\n")


def fix_launchers(verbose: bool = False) -> int:
    """返回被修复的启动器数量。"""
    if not PY_EXE.is_file() or not SCRIPTS_DIR.is_dir():
        return 0
    target = b"#!" + str(PY_EXE).encode("mbcs", "replace") + b"\n"
    fixed = 0
    for path in SCRIPTS_DIR.iterdir():
        if not path.is_file():
            continue
        try:
            data = path.read_bytes()
        except OSError:
            continue
        new_data, count = SHEBANG_RE.subn(lambda _: target, data)
        if count and new_data != data:
            try:
                path.write_bytes(new_data)
                fixed += count
            except OSError as exc:
                if verbose:
                    print("[警告] 无法写入 %s: %s" % (path.name, exc))
    if verbose:
        print("[便携环境] 已校准 %d 个命令行启动器 -> %s" % (fixed, PY_EXE))
    return fixed


def main() -> int:
    fix_launchers(verbose=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
