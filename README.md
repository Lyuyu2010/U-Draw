<p align="center">
  <img src="appicon_108.png" width="80" height="80" alt="U Draw 图标">
</p>

# U Draw

U Draw 是一款面向插画、线稿和像素画的开源 Windows 绘画软件。它使用 Python 和 Qt 开发，支持数位板压感、分层绘制和多画布工作区。

**[下载 Windows 64 位安装包](https://github.com/Lyuyu2010/U-Draw/releases/latest)** · **[反馈问题](https://github.com/Lyuyu2010/U-Draw/issues)**

## 可以用它做什么

- **插画和线稿** — 使用 42 支内置笔刷，调节笔尖、压感、网点大小、纹理和散布，也可以保存自定义笔刷。
- **像素画** — 使用独立像素画模式，按像素绘制、选区和变换。普通画布每边支持 256–16,384 像素，像素画布每边支持 8–4,096 像素。
- **分层编辑** — 使用图层组、选区、自由变换和可编辑文字。在多标签页之间切换，或把标签拖出成为独立窗口。
- **参考和辅助工具** — 使用对称绘制、画布旋转、洋葱皮、参考图窗口和带强度调节的线稿滤镜。可自定义快捷键、工具顺序和浅色或深色界面。
- **大画布** — 支持 OpenGL 加速画布显示，并对大区域图层合成使用多线程。可从「编辑 → 设置 → 性能」切换到 CPU 显示。

![U Draw 的画笔库](docs/screenshots/02-brushes.png)

## 工程与文件

- 新工程使用 **`.ud`**，保存后可继续编辑图层。旧版 `.pcdraw` 可以直接打开，用「另存为」转成 `.ud`。
- 可打开和导出 **PSD**。普通像素图层的名称、顺序、位置、显隐和不透明度会导入。部分图层样式、混合模式、调整图层和智能对象会转换或显示兼容提示。
- 支持导入常见位图格式，导出 PNG 和 JPEG。开始页「最近项目」每项右侧的文件夹按钮会在资源管理器中定位该文件。

## 自动保存

在「编辑 → 设置 → 保存」开启自动保存后，先手动保存一次工程。有改动时，程序会按间隔在后台更新该工程。程序意外关闭后，重新打开原文件即可继续编辑最后一次成功保存的状态。

「保留上一版工程」是独立开关，默认关闭。开启后，正常关闭已保存的画布会归档本次编辑前的版本。每个工程最多保留一份带日期时间的 `.ud` 备份，位于工程旁的 `.backups` 文件夹内。

## 从源码运行

建议使用 Windows 64 位和 Python 3.13。

```powershell
git clone https://github.com/Lyuyu2010/U-Draw.git
cd U-Draw
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

如需构建 Windows 安装包，安装 PyInstaller 后依次运行下面两条命令。程序和安装包位于 `dist` 目录。

```powershell
.\.venv\Scripts\python.exe -m pip install pyinstaller
.\.venv\Scripts\python.exe build_exe.py dist
.\.venv\Scripts\python.exe build_installer.py --app-dir "dist/U Draw" --output-dir dist
```

## 开源许可

源码使用 MIT 许可证。随软件分发的第三方运行时、字体和其他组件适用各自的许可。详见 [MIT 许可证](LICENSE) 和 [第三方声明](THIRD-PARTY-NOTICES.md)。
