# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller の設定.

    pyinstaller packaging/desk-buddy.spec --noconfirm --distpath dist --workpath build

（packaging/build.ps1 が一式まとめて実行する）

作るもの（dist/desk-buddy/ に 1 フォルダ = onedir）:
    desk-buddy.exe        本体。ウィンドウなし。`python -m desk_buddy` と同じ引数
    desk-buddy-hook.exe   Claude Code のフック用。`tools/cc_hook_emit.py` と同じ動作

onedir にしている理由: onefile は起動のたびに一時フォルダへ展開するので遅く、
ウイルス対策ソフトに誤検知されやすい。常駐ソフトなので起動の軽さを取る。
"""

import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).resolve().parent
SRC = ROOT / "src"
TOOLS = ROOT / "tools"
BUILD = ROOT / "build"


def _make_icon() -> str:
    """スプライト idle.png の 1 コマ目から .ico を作る（マゼンタは透過）。"""
    from PIL import Image

    sheet = Image.open(ROOT / "assets" / "sprites" / "idle.png").convert("RGBA")
    frame = sheet.crop((0, 0, 32, 32))
    px = frame.load()
    for y in range(frame.height):
        for x in range(frame.width):
            if px[x, y][:3] == (255, 0, 255):  # マスコット窓の透過キー色
                px[x, y] = (0, 0, 0, 0)
    # ドット絵なので補間せず整数倍に拡大する
    big = frame.resize((256, 256), Image.NEAREST)
    BUILD.mkdir(exist_ok=True)
    path = BUILD / "desk-buddy.ico"
    big.save(path, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    return str(path)


ICON = _make_icon()

# ---- 本体 ---------------------------------------------------------------
main_a = Analysis(
    [str(SRC / "desk_buddy" / "__main__.py")],
    pathex=[str(SRC)],
    binaries=[],
    # 紫のマスコットのスプライト。実行時は resources.assets_dir() が探す
    datas=[(str(ROOT / "assets" / "sprites" / "*.png"), "assets/sprites")],
    hiddenimports=collect_submodules("watchdog") + ["PIL.ImageTk"],
    # 開発機に入っている無関係のパッケージを巻き込まないよう明示的に外す
    excludes=[
        "pytest", "pystray", "unittest", "pydoc", "doctest", "psutil",
        "numpy", "yaml", "charset_normalizer", "scipy", "pandas", "matplotlib", "IPython",
    ],
    noarchive=False,
)
main_pyz = PYZ(main_a.pure)

main_exe = EXE(
    main_pyz,
    main_a.scripts,
    [],
    exclude_binaries=True,
    name="desk-buddy",
    icon=ICON,
    # 常駐アプリなのでコンソールは出さない。ログは %USERPROFILE%\.desk-buddy\desk-buddy.log へ
    # （__main__._setup_logging が stderr 無しのときにファイルへ逃がす）
    console=False,
    upx=False,
)

# ---- フック用 -------------------------------------------------------------
# Claude Code から毎回起動されるので、標準ライブラリ + cc_hook_emit だけに絞る。
# tkinter / Pillow / sqlite3 などを入れると起動が遅くなる。
hook_a = Analysis(
    [str(SRC / "desk_buddy" / "hook_emit.py")],
    pathex=[str(TOOLS)],
    binaries=[],
    datas=[],
    # hook_emit が実行時に `import cc_hook_emit` する（静的には見つからない）
    hiddenimports=["cc_hook_emit"],
    excludes=[
        "tkinter", "_tkinter", "PIL", "sqlite3", "_sqlite3", "watchdog", "pytest",
        "unittest", "pydoc", "doctest", "email", "http", "xml", "ctypes", "asyncio",
        "desk_buddy",
    ],
    noarchive=False,
)
hook_pyz = PYZ(hook_a.pure)

hook_exe = EXE(
    hook_pyz,
    hook_a.scripts,
    [],
    exclude_binaries=True,
    name="desk-buddy-hook",
    icon=ICON,
    # console=True にしている。実際に試した結果:
    #   console=False でも、親が stdin をパイプで渡せば読める（実測）。ただしウィンドウ
    #   サブシステムの exe は cmd.exe / シェル経由で起動されると「終わるのを待たれない」
    #   ため、フックが終わる前にシェルが戻り、stdin を渡し終える前に切れるおそれがある。
    #   コンソール版なら常に同期で動き、終了コード 0 も確実に返る。
    # 代償は、親がウィンドウ非表示（windowsHide）で起動しないとコンソールが一瞬見えること。
    # Claude Code は非表示で起動する想定だが、見えるようなら README の注意書きが必要。
    console=True,
    upx=False,
)

# 2 つの exe で 1 つのフォルダを共有する（python312.dll などを 1 組で済ませる）
coll = COLLECT(
    main_exe,
    main_a.binaries,
    main_a.datas,
    hook_exe,
    hook_a.binaries,
    hook_a.datas,
    strip=False,
    upx=False,
    name="desk-buddy",
)
