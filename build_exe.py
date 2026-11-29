# -*- coding: utf-8 -*-
"""打包脚本：生成多尺寸 ico，再用 PyInstaller 打成**目录版**（onedir）。

为什么不用单文件版：单文件版每次启动都要把约 172MB 解到 %TEMP%，
启动要 3 秒左右，被强杀还会留垃圾。目录版直接跑，启动 0.6 秒左右。

用法：  python build_exe.py
输出：  上级目录 U Draw/U Draw.exe  +  U Draw/_internal/...
"""

import os
from importlib import metadata
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.dirname(HERE)
APP_EXE = "U Draw.exe"


def build_native_render(work_dir):
    """Build the optional Windows x64 raster helper with the local MSVC toolchain."""
    if sys.platform != "win32" or platform.machine().lower() not in ("amd64", "x86_64"):
        return None
    compiler = shutil.which("cl")
    env_script = None
    if compiler is None:
        vswhere = Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)"))
        vswhere /= "Microsoft Visual Studio/Installer/vswhere.exe"
        if vswhere.is_file():
            installation = subprocess.check_output(
                [str(vswhere), "-latest", "-products", "*", "-requires",
                 "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
                 "-property", "installationPath"],
                text=True, encoding="utf-8", errors="replace").strip()
            if installation:
                env_script = Path(installation) / "VC/Auxiliary/Build/vcvars64.bat"
    if compiler is None and (env_script is None or not env_script.is_file()):
        print("MSVC unavailable: packaging with Qt raster compositing")
        return None
    work = Path(work_dir).resolve()
    work.mkdir(parents=True, exist_ok=True)
    target = work / "udraw_render.dll"
    with tempfile.TemporaryDirectory(prefix="native-render-", dir=work) as directory:
        source = Path(HERE) / "native_render.cpp"
        args = [compiler or "cl", "/nologo", "/LD", "/O2", "/W4", "/MT",
                str(source), "/link", f"/OUT:{target}"]
        if compiler:
            subprocess.run(args, cwd=directory, check=True)
        else:
            script = Path(directory) / "compile.cmd"
            script.write_text(f'@call "{env_script}" >nul\n'
                              '@if errorlevel 1 exit /b 1\n'
                              '@' + subprocess.list2cmdline(args) + '\n', encoding="utf-8")
            subprocess.run([os.environ.get("ComSpec", "cmd.exe"), "/d", "/c", script.name],
                           cwd=directory, check=True)
    return str(target)



def main():
    # 可选参数：输出目录（默认上级目录）。exe 正在运行时先打到别处再替换。
    out_dir = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else OUT_DIR

    # 切到目录版之后，根目录里那个单文件 exe 就是旧产物了
    legacy = os.path.join(out_dir, APP_EXE)
    if os.path.isfile(legacy):
        try:
            os.remove(legacy)
            print("已删除旧的单文件 exe:", APP_EXE)
        except OSError:
            print("旧单文件 exe 正在运行，删不掉（关掉软件后重跑一次）")

    # 上次「软件正开着」时替换 exe 会留下一个 _old_locked 文件，这里顺手清掉
    for junk in ("U Draw_old_locked.exe", "U Draw.old.exe"):
        path = os.path.join(out_dir, junk)
        if os.path.isfile(path):
            try:
                os.remove(path)
                print("已清理旧 exe:", junk)
            except OSError:
                print("旧 exe 还在运行，暂时删不掉:", junk)

    # 图标由 make_app_icon.py 从 IMG_20261022_194513.png 生成（多尺寸 ico + 内联 png）
    import make_app_icon
    ico = os.path.join(HERE, "app_icon.ico")
    if not os.path.isfile(ico):
        ico = os.path.abspath(make_app_icon.main())
    print("icon:", ico, os.path.getsize(ico), "bytes")

    args = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--onedir", "--windowed",
        "--name", "U Draw",
        "--icon", ico,
        "--version-file", os.path.join(HERE, "version_info.txt"),
        "--distpath", out_dir,
        "--workpath", os.path.join(HERE, "_build"),
        "--specpath", os.path.join(HERE, "_build"),
        "--exclude-module", "PySide6.QtQml",
        "--exclude-module", "PySide6.QtQuick",
        "--exclude-module", "PySide6.QtQuickWidgets",
        "--exclude-module", "PySide6.QtWebEngineCore",
        "--exclude-module", "PySide6.QtWebEngineWidgets",
        "--exclude-module", "PySide6.QtMultimedia",
        "--exclude-module", "PySide6.QtMultimediaWidgets",
        "--exclude-module", "PySide6.QtSql",
        "--exclude-module", "PySide6.QtTest",
        "--exclude-module", "PySide6.QtPdf",
        "--exclude-module", "PySide6.QtCharts",
        "--exclude-module", "PySide6.Qt3DCore",
        "--exclude-module", "PySide6.QtDataVisualization",
        "--exclude-module", "tkinter",
        "--exclude-module", "unittest",
        # sponsor_data 是在函数里 import 的（点「赞助」时才会用到），
        # 说明显写进来，别指望静态分析一定扫得到
        "--hidden-import", "sponsor_data",
        os.path.join(HERE, "main.py"),
    ]
    # Qt 自带的中文翻译（输入框右键菜单、文件框等）要跟着打进包里，
    # 否则单文件 exe 里 QLibraryInfo 指向的目录是空的
    import PySide6
    tr_dir = os.path.join(os.path.dirname(PySide6.__file__), "translations")
    data = []
    for name in ("qtbase_zh_CN.qm", "qt_zh_CN.qm"):
        f = os.path.join(tr_dir, name)
        if os.path.isfile(f):
            data += ["--add-data", f + ";PySide6/translations"]

    welcome_art = os.path.join(HERE, "assets", "udraw-welcome.jpg")
    data += ["--add-data", welcome_art + ";assets"]

    for name in ("LICENSE", "THIRD-PARTY-NOTICES.md"):
        data += ["--add-data", os.path.join(HERE, name) + ";."]
    data += ["--add-data", os.path.join(HERE, "licenses") + ";licenses"]

    # 内置字体及其 OFL 授权原文
    font_dir = os.path.join(HERE, "assets", "fonts")
    if os.path.isdir(font_dir):
        data += ["--add-data", font_dir + ";assets/fonts"]
        print("fonts:", len([f for f in os.listdir(font_dir) if f.lower().endswith((".ttf", ".otf"))]),
              "个")
    from make_brush_thumbs import generate
    work_dir = os.path.join(HERE, "_build")
    os.makedirs(work_dir, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pack-assets-", dir=work_dir) as thumb_assets:
        native_lib = build_native_render(thumb_assets)
        if native_lib:
            data += ["--add-binary", native_lib + ";."]
        python_license = Path(sys.base_prefix) / "LICENSE.txt"
        if not python_license.is_file():
            python_license = Path(sys.base_prefix) / "LICENSE"
        license_dir = Path(thumb_assets) / "runtime-licenses"
        license_dir.mkdir()
        shutil.copyfile(python_license, license_dir / "Python-LICENSE.txt")
        runtimes = ("numpy", "psd-tools", "Pillow", "attrs")
        for package in runtimes:
            dist = metadata.distribution(package)
            for item in dist.files or ():
                if ".dist-info" in item.parts[0] and item.parts[1:2] == ("licenses",):
                    folder = "NumPy" if package == "numpy" else package
                    destination = license_dir / folder / Path(*item.parts[2:])
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(dist.locate_file(item), destination)
        from PySide6.QtCore import qVersion
        (license_dir / "Versions.txt").write_text(
            f"CPython {platform.python_version()}\nQt {qVersion()}\n"
            f"PySide6 {metadata.version('pyside6-essentials')}\n"
            f"Shiboken6 {metadata.version('shiboken6')}\n"
            + "".join(f"{package} {metadata.version(package)}\n" for package in runtimes),
            encoding="utf-8")
        data += ["--add-data", str(license_dir) + ";licenses"]
        print("brush previews:", generate(thumb_assets))
        for folder in ("brush_thumbs", "brush_thumbs_popup"):
            data += ["--add-data", os.path.join(thumb_assets, folder) + ";" + folder]
        args[-1:-1] = data
        print(" ".join(args))
        r = subprocess.run(args, cwd=HERE)
    if r.returncode != 0:
        return r.returncode
    exe = os.path.join(out_dir, "U Draw", APP_EXE)
    if not os.path.isfile(exe):
        print("没找到产物:", exe)
        return 1
    total = 0
    for root, _dirs, files in os.walk(os.path.dirname(exe)):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    print("\n构建完成:", exe)
    print("目录大小: %.0f MB（含 _internal）" % (total / 1024 / 1024))
    return 0


if __name__ == "__main__":
    sys.exit(main())
