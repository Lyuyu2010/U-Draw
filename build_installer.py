# -*- coding: utf-8 -*-
"""打包安装包：U Draw Setup <版本>.exe（Inno Setup 6）

为什么不用 PyInstaller 单文件了：那种装法运行时要把整包解到 %TEMP% 再执行，
行为上跟「释放器」一模一样，国产杀软很容易报毒。Inno Setup 的安装器本体只有
几百 KB，解压安装由安装器自己完成，误报率低得多，还能正常出现在
「应用和功能」里、支持覆盖升级。

用法：
    python build_installer.py                 # 用上级目录的 U Draw/ 打安装包
    python build_installer.py --rebuild-app   # 先重打主程序再打安装包

需要 Inno Setup 6（https://jrsoftware.org/isdl.php），默认找常见安装路径。
"""

import argparse
import os
import subprocess
import sys

from preferences import APP_VERSION

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.dirname(HERE)
ISS = os.path.join(HERE, "installer.iss")
DEFINES = os.path.join(HERE, "_build_defines.iss")
LANG_FILE = os.path.join(HERE, "installer_lang", "ChineseSimplified.isl")


def find_iscc():
    """找 Inno Setup 的命令行编译器（按用户装 / 全机装的常见位置）。"""
    roots = [
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Inno Setup 6"),
        os.path.join(os.environ.get("ProgramFiles(x86)", ""), "Inno Setup 6"),
        os.path.join(os.environ.get("ProgramFiles", ""), "Inno Setup 6"),
    ]
    for root in roots:
        path = os.path.join(root, "ISCC.exe")
        if root and os.path.isfile(path):
            return path
    for name in ("ISCC.exe", "iscc.exe"):
        for folder in os.environ.get("PATH", "").split(os.pathsep):
            path = os.path.join(folder.strip('"'), name)
            if os.path.isfile(path):
                return path
    return None


def version4(ver):
    """把 3.3.2 / 3.3.2-beta1 这类版本号补成 4 段数字（Windows 版本资源要用）。"""
    numbers = []
    for part in ver.split("-")[0].replace("_", ".").split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        numbers.append(int(digits) if digits else 0)
    while len(numbers) < 4:
        numbers.append(0)
    return ".".join(str(n) for n in numbers[:4])


def write_defines(app_dir, output_dir, ico):
    lines = [
        '#define AppVersion "%s"' % APP_VERSION,
        '#define AppVersion4 "%s"' % version4(APP_VERSION),
        '#define SourceDir "%s"' % app_dir,
        '#define OutputDir "%s"' % output_dir,
        '#define IconFile "%s"' % ico,
    ]
    if os.path.isfile(LANG_FILE):
        lines.append('#define LangFile "%s"' % LANG_FILE)
    with open(DEFINES, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    # 老的单文件安装器（installer.py）留着当后备，版本号也跟着更新，免得过期
    legacy = os.path.join(HERE, "installer_version.py")
    with open(legacy, "w", encoding="utf-8") as f:
        f.write('# -*- coding: utf-8 -*-\n'
                '"""构建时自动生成，勿手改。"""\n'
                'APP_VERSION = "%s"\n' % APP_VERSION)


def main():
    parser = argparse.ArgumentParser(description="构建 U Draw 安装包（Inno Setup）")
    parser.add_argument("--app-dir", default=os.path.join(OUT_DIR, "U Draw"))
    parser.add_argument("--output-dir", default=OUT_DIR)
    parser.add_argument("--rebuild-app", action="store_true")
    options = parser.parse_args()
    app_dir = os.path.abspath(options.app_dir)
    output_dir = os.path.abspath(options.output_dir)
    exe = os.path.join(app_dir, "U Draw.exe")
    if options.rebuild_app or not os.path.isfile(exe):
        if os.path.basename(app_dir) != "U Draw":
            parser.error("自动构建时 --app-dir 必须以 U Draw 结尾")
        result = subprocess.run([sys.executable, os.path.join(HERE, "build_exe.py"),
                                 os.path.dirname(app_dir)], cwd=HERE)
        if result.returncode != 0:
            return result.returncode
    if not os.path.isfile(exe):
        parser.error("没找到主程序：%s（先跑 build_exe.py）" % exe)

    iscc = find_iscc()
    if iscc is None:
        print("没找到 Inno Setup 的 ISCC.exe。装一个 Inno Setup 6 再重试：")
        print("  https://jrsoftware.org/isdl.php")
        return 2

    ico = os.path.join(HERE, "app_icon.ico")
    if not os.path.isfile(ico):
        import make_app_icon
        ico = os.path.abspath(make_app_icon.main())
    os.makedirs(output_dir, exist_ok=True)
    write_defines(app_dir, output_dir, ico)

    print("ISCC:", iscc)
    print("源目录:", app_dir)
    result = subprocess.run([iscc, "/Qp", ISS], cwd=HERE)
    if result.returncode != 0:
        return result.returncode

    out = os.path.join(output_dir, "U Draw Setup %s.exe" % APP_VERSION)
    if not os.path.isfile(out):
        print("编译完成但没看到安装包：", out)
        return 3
    print("\n安装包完成:", out, os.path.getsize(out) // (1024 * 1024), "MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
