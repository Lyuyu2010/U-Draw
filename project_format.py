# -*- coding: utf-8 -*-
"""Native project extensions and shared file-dialog filters."""

PROJECT_EXT = ".ud"
LEGACY_PROJECT_EXT = ".pcdraw"
NATIVE_PROJECT_SUFFIXES = (PROJECT_EXT, LEGACY_PROJECT_EXT)
PROJECT_SUFFIXES = (*NATIVE_PROJECT_SUFFIXES, ".zip", ".psd")
PROJECT_SAVE_FILTER = f"U Draw 工程 (*{PROJECT_EXT})"
PROJECT_FILTER = (f"绘画项目 (*{PROJECT_EXT} *{LEGACY_PROJECT_EXT} *.zip *.psd);;"
                  f"U Draw 工程 (*{PROJECT_EXT} *{LEGACY_PROJECT_EXT} *.zip);;"
                  "Photoshop 文件 (*.psd)")
