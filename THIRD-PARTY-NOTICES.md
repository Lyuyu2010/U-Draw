# U Draw 开源许可与第三方组件

U Draw 由宇独立开发，程序源码按 MIT 许可证公开。完整许可及版权声明见 LICENSE。

源码与构建说明
https://github.com/Lyuyu2010/U-Draw

## 运行组件

- CPython 3.13 使用 Python Software Foundation License Version 2。运行库附带的许可原文见 licenses/Python-LICENSE.txt。
  https://docs.python.org/3.13/license.html
- Qt 6、PySide6 和 Shiboken6 使用 Qt 的开源许可。U Draw 使用以独立动态库分发的 LGPL-3.0 开源组件。GNU GPL 和 LGPL 许可原文及构建版本见 licenses 目录。
  https://doc.qt.io/qt-6/licensing.html
  https://doc.qt.io/qtforpython-6/licenses.html
  Qt 源码 https://download.qt.io/archive/qt/
  PySide6 和 Shiboken6 源码 https://code.qt.io/cgit/pyside/pyside-setup.git/
- NumPy 本体采用 BSD-3-Clause。分发的 NumPy 及其内含组件的许可声明见 licenses/NumPy。
  https://numpy.org/about/

- PSD 导入使用 psd-tools（MIT）、Pillow（MIT-CMU）和 attrs（MIT）。高斯模糊也使用 Pillow。许可证原文及随包声明见 licenses 下的相应目录。

## 内置字体

BIZ UDMincho、BIZ UDPGothic、BIZ UDPGothic Bold 和 Shippori Mincho 使用 SIL Open Font License 1.1。完整授权文本和版权声明随字体存放在 assets/fonts 的 OFL 文档中。

## 安装程序

安装包由 Inno Setup 6 编译，界面中文来自社区翻译文件 installer_lang/ChineseSimplified.isl（维护者 Zhenghan Yang，随 Inno Setup 翻译计划发布）。
