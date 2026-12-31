# -*- mode: python ; coding: utf-8 -*-
# Universal Engine Dock の PyInstaller 設定。
# ビルド: tools/build_exe.py を実行する(dist/UniversalEngineDock/ に UniversalEngineDock.exe と必要ファイルを揃える)。

from PyInstaller.utils.hooks import collect_data_files

block_cipher = None

# 仮想コントローラー(uedock/virtual_controller.py)が使う vgamepad の ViGEmClient.dll(64bit だけ)。
# ドライバーのインストーラー(msi)は同梱しない(利用者が配布元から入れる)
VGAMEPAD_DLL = collect_data_files("vgamepad", includes=["win/vigem/client/x64/*.dll"])

a = Analysis(
    ["launcher.py"],
    pathex=["."],
    binaries=[],
    # 読み取り専用データ。認識の見本画像は Path(__file__) と resource_root() の両方から読むので、元と同じ場所に置く
    datas=[
        ("uedock/games/puyo/vision/templates/*.png", "uedock/games/puyo/vision/templates"),
        ("uedock/games/tetris/vision/templates/*.png", "uedock/games/tetris/vision/templates"),
        ("assets/opening_6moves.json", "assets"),
        ("assets/cold_clear_beginner.json", "assets"),
        ("assets/icon.ico", "assets"),
    ] + VGAMEPAD_DLL,
    # プラグイン(exe の隣の plugins/)が使う本体のモジュール。exe の中から import できるように入れておく
    hiddenimports=["uedock.plugin_api", "uedock.game_mode", "uedock.extension", "uedock.virtual_controller", "uedock.key_relay",
                   "uedock.character_select", "uedock.games.puyo.chain_watch",
                   "vgamepad"],
    hookspath=[],
    runtime_hooks=[],
    # PySide6.QtNetwork は使っていない。PySide6 の __init__.py に名前があるので、除かないと付いてきて、作った PC の PATH にある
    # ほかのソフト(Git・PHP など)の OpenSSL(libssl-3-x64.dll・libcrypto-3-x64.dll)まで配布物に入る
    excludes=["tkinter", "matplotlib", "scipy", "pandas", "PySide6.QtNetwork"],
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="UniversalEngineDock",
    icon="assets/icon.ico",
    version="build/version_info.txt",  # tools/build_exe.py が書く
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,  # コンソールを出さない(start.bat の pythonw と同じ)
    disable_windowed_traceback=False,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    name="UniversalEngineDock",
)
