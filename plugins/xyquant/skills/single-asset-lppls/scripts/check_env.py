"""Check the client environment before importing the calculation entry point."""
import platform
import struct
import sys
from pathlib import Path


def main():
    print("当前 Python {}，{} 位".format(platform.python_version(), struct.calcsize("P") * 8))
    if sys.version_info[:3] != (3, 10, 20) or struct.calcsize("P") != 8:
        print("请按《首次使用.md》创建并激活 Python 3.10.20 的 64 位环境。")
        return 1
    from importlib.metadata import PackageNotFoundError, version

    requirements = Path(__file__).with_name("requirements.txt")
    issues = []
    for line in requirements.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        package, expected = line.split("==")
        try:
            installed = version(package)
        except PackageNotFoundError:
            installed = "缺失"
        if installed != expected:
            issues.append("{} 需要 {}，当前{}".format(package, expected, installed))
    if issues:
        print("\n".join(issues))
    else:
        try:
            import review
            import openpyxl
        except (ImportError, OSError, ValueError) as error:
            print("依赖加载失败：{}".format(error))
        else:
            print("依赖版本及加载检查通过。可以提交收盘价文件或运行随包示例。")
            return 0
    print("请在技能目录执行 python -m pip install -r scripts/requirements.txt 并重新检查。")
    return 1


if __name__ == "__main__":
    sys.exit(main())
