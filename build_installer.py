# -*- coding: utf-8 -*-
"""打包安装包：U Draw Setup <版本>.exe

流程：
  1. 确认主程序 exe 已构建（没有就先跑 build_exe.py）
  2. 压缩主程序目录，用 PyInstaller 将其与安装界面打成单文件
  3. 输出到上级目录

用法：  python build_installer.py [--rebuild-app]
"""

import argparse
import os
import subprocess
import sys
import tempfile
import zipfile

from preferences import APP_VERSION

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.dirname(HERE)
def main():
    parser = argparse.ArgumentParser(description="构建 U Draw 安装包")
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

    os.makedirs(output_dir, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="udraw-installer-") as work:
        payload = os.path.join(work, "payload.zip")
        with zipfile.ZipFile(payload, "w", zipfile.ZIP_DEFLATED, compresslevel=5) as archive:
            for root, _dirs, files in os.walk(app_dir):
                for name in files:
                    path = os.path.join(root, name)
                    archive.write(path, os.path.relpath(path, app_dir))
        return package(payload, output_dir)


def package(payload, output_dir):
    ver = APP_VERSION
    with open(os.path.join(HERE, "installer_version.py"), "w", encoding="utf-8") as f:
        f.write("# -*- coding: utf-8 -*-\n"
                '"""构建时自动生成，勿手改。"""\n'
                'APP_VERSION = "%s"\n' % ver)
    name = "U Draw Setup %s" % ver
    ico = os.path.join(HERE, "app_icon.ico")
    if not os.path.isfile(ico):
        import make_app_icon
        ico = os.path.abspath(make_app_icon.main())

    args = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--onefile", "--windowed",
        "--name", name,
        "--icon", ico,
        "--version-file", os.path.join(HERE, "version_info.txt"),
        "--distpath", output_dir,
        "--workpath", os.path.join(HERE, "_build_inst"),
        "--specpath", os.path.join(HERE, "_build_inst"),
        # 安装程序只用 QtWidgets，其余全排掉，别把体积撑起来
        "--exclude-module", "PySide6.QtQml",
        "--exclude-module", "PySide6.QtQuick",
        "--exclude-module", "PySide6.QtQuickWidgets",
        "--exclude-module", "PySide6.QtWebEngineCore",
        "--exclude-module", "PySide6.QtWebEngineWidgets",
        "--exclude-module", "PySide6.QtMultimedia",
        "--exclude-module", "PySide6.QtSql",
        "--exclude-module", "PySide6.QtTest",
        "--exclude-module", "PySide6.QtPdf",
        "--exclude-module", "PySide6.QtCharts",
        "--exclude-module", "PySide6.QtNetwork",
        "--exclude-module", "PySide6.QtOpenGL",
        "--exclude-module", "PySide6.QtOpenGLWidgets",
        "--exclude-module", "PySide6.QtDBus",
        "--exclude-module", "tkinter",
        "--exclude-module", "unittest",
        "--exclude-module", "numpy",
        # 主程序作为数据塞进去（安装时原样复制出去）
        "--add-data", payload + ";.",
        "--add-data", ico + ";.",
        os.path.join(HERE, "installer.py"),
    ]
    print(" ".join(args))
    r = subprocess.run(args, cwd=HERE)
    if r.returncode != 0:
        return r.returncode
    out = os.path.join(output_dir, name + ".exe")
    print("\n安装包完成:", out, os.path.getsize(out) // (1024 * 1024), "MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
