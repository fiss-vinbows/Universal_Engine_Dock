"""ゲームのウィンドウの検出と大きさの調整(uedock/capture/game_window.py)のテスト。ゲームによらない共通部分を移したもの。"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import tests.config_isolation  # noqa: F401  本番の設定を使わない
from uedock.capture import game_window
from uedock.capture.game_window import (
    CLIENT_SIZE_PRESETS,
    GameWindow,
    SavedWindow,
    WindowEntry,
    content_rect,
    find_game_window,
    load_saved_window,
    load_window_size,
    parse_client_size,
    resized_window_rect,
    save_saved_window,
    save_window_size,
)


def _entry(title: str, exe: str, width: int = 1920, height: int = 1080, hwnd: int = 1) -> WindowEntry:
    return WindowEntry(GameWindow(hwnd, title, 100, 50, width, height), exe)


class TestFindGameWindow(unittest.TestCase):
    def setUp(self) -> None:
        game_window.SAVED_WINDOW_PATH.unlink(missing_ok=True)

    def test_by_title_or_exe_and_the_largest(self) -> None:
        entries = [
            _entry("Universal Engine Dock", "pythonw.exe", hwnd=1),
            _entry("PuyoPuyoTetris2", "puyopuyotetris2.exe", 1280, 720, hwnd=2),
            _entry("ぷよぷよテトリス2", "", 2560, 1440, hwnd=3),
        ]
        self.assertEqual(find_game_window(windows=entries).hwnd, 3)
        self.assertIsNone(find_game_window(windows=entries[:1]), "Universal Engine Dock 自身をゲームのウィンドウと見なした")

    def test_esports_title(self) -> None:
        # ぷよぷよeスポーツの PC 版はタイトルが「Puyo Puyo Champions」のことがある
        self.assertEqual(find_game_window(windows=[_entry("Puyo Puyo Champions", "", hwnd=5)]).hwnd, 5)

    def test_other_programs_are_not_the_game(self) -> None:
        # ブラウザーのタイトルにゲームの名前が入っていて、ブラウザーをゲームと取り違えた(2026-12-31)
        for title, exe in (
            ("ぷよぷよテトリス2 実況 - YouTube - Google Chrome", "chrome.exe"),
            ("Puyo Puyo Champions on Steam", "msedge.exe"),
            ("PuyoPuyoTetris2", "explorer.exe"),  # 同じ名前のフォルダー
            ("PuyoPuyoTetris2 - メモ帳", ""),  # 実行ファイル名を読めなくても、名前を含むだけなら違う
        ):
            with self.subTest(title=title, exe=exe):
                self.assertIsNone(find_game_window(windows=[_entry(title, exe)]))
        for exe in ("puyopuyotetris2.exe", "puyopuyochampions.exe"):
            self.assertIsNotNone(find_game_window(windows=[_entry("別の題名", exe)]))
        # 一覧から自分で選んだ物は、どのプログラムでも使う(ゲームの画面を映すソフトなど)
        saved = SavedWindow(exe="viewer.exe")
        self.assertIsNotNone(find_game_window(saved, [_entry("画面", "viewer.exe")]))

    def test_is_esports_title(self) -> None:
        from uedock.capture.game_window import is_esports_title

        self.assertTrue(is_esports_title("Puyo Puyo Champions"))
        self.assertTrue(is_esports_title("ぷよぷよ™eスポーツ"))
        self.assertFalse(is_esports_title("PuyoPuyoTetris2"))
        self.assertFalse(is_esports_title("ぷよぷよテトリス2"))

    def test_saved_window_is_found(self) -> None:
        entries = [_entry("別の名前", "mygame.exe", hwnd=7)]
        self.assertIsNone(find_game_window(windows=entries))
        save_saved_window(SavedWindow(exe="mygame.exe"))
        self.assertEqual(load_saved_window(), SavedWindow(exe="mygame.exe"))
        self.assertEqual(find_game_window(windows=entries).hwnd, 7, "一覧から選んだウィンドウを次から探せない")

    def test_saved_title_ignores_marks_and_width(self) -> None:
        saved = SavedWindow(title="My Game™")
        self.assertTrue(saved.matches("ｍｙ　ｇａｍｅ", ""))
        self.assertFalse(saved.matches("Other", ""))


class TestContentRect(unittest.TestCase):
    def test_same_ratio_is_scaled_without_margin(self) -> None:
        self.assertEqual(content_rect(1920, 1080, (2560, 1440)), (0.0, 0.0, 0.75))

    def test_letterbox_when_not_16_9(self) -> None:
        # 16:10 のウィンドウでは上下に黒帯
        ox, oy, scale = content_rect(1920, 1200, (1920, 1080))
        self.assertEqual((ox, oy, scale), (0.0, 60.0, 1.0))
        # 横長のウィンドウでは左右に黒帯
        ox, oy, scale = content_rect(2560, 1080, (1920, 1080))
        self.assertEqual((ox, oy, scale), (320.0, 0.0, 1.0))


class TestResizeWindow(unittest.TestCase):
    def test_presets_are_16_9(self) -> None:
        for w, h in CLIENT_SIZE_PRESETS:
            self.assertEqual(w * 9, h * 16)

    def test_border_kept_and_fit_in_work_area(self) -> None:
        rect = resized_window_rect
        # 枠・タイトルバーの分(幅 +14、高さ +45)はそのまま足し、左上は動かさない
        window, client = (100, 50, 1014, 608), (107, 88, 1000, 563)
        self.assertEqual(rect(window, client, (1600, 900)), (100, 50, 1614, 945))
        # 作業領域からはみ出すなら左・上へずらす
        self.assertEqual(rect(window, client, (1920, 1080), (0, 0, 1920, 1040)), (0, 0, 1934, 1125))
        self.assertEqual(rect((1500, 800, 1014, 608), client, (1600, 900), (0, 0, 2560, 1400)), (946, 455, 1614, 945))

    def test_choice_is_saved(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "window_size.json"
            self.assertEqual(load_window_size(path), "1920×1080")
            save_window_size("1600×900", path)
            self.assertEqual(load_window_size(path), "1600×900")

    @unittest.skipUnless(sys.platform == "win32", "Windows だけ")
    def test_resize_sends_size_move_messages(self) -> None:
        """枠のドラッグと同じく、変える前後に WM_ENTERSIZEMOVE・WM_EXITSIZEMOVE を送る(変えるのに失敗しても終わりを送る)。
        送らないと、ぷよぷよeスポーツはクリックされた時に前の大きさへ戻す。"""
        sent: list[tuple[str, int]] = []

        class _User32:
            class SendMessageTimeoutW:  # noqa: N801 - Win32 の名前に合わせる
                argtypes = None

                def __new__(cls, hwnd, message, *_args):  # noqa: ANN001, ANN204
                    sent.append(("message", message))
                    return 1

        def fake_resize(_user32, _hwnd, size):  # noqa: ANN001, ANN202
            sent.append(("resize", 0))
            return size

        def broken_resize(_user32, _hwnd, _size):  # noqa: ANN001, ANN202
            raise OSError("失敗")

        with mock.patch.object(game_window.ctypes, "WinDLL", return_value=_User32()), \
                mock.patch.object(game_window, "_resize_client", fake_resize):
            self.assertEqual(game_window.resize_client(1, (1600, 900)), (1600, 900))
        enter, leave = game_window.WM_ENTERSIZEMOVE, game_window.WM_EXITSIZEMOVE
        self.assertEqual(sent, [("message", enter), ("resize", 0), ("message", leave)])
        sent.clear()
        with mock.patch.object(game_window.ctypes, "WinDLL", return_value=_User32()), \
                mock.patch.object(game_window, "_resize_client", broken_resize), self.assertRaises(OSError):
            game_window.resize_client(1, (1600, 900))
        self.assertEqual(sent, [("message", enter), ("message", leave)])

    def test_parse_client_size(self) -> None:
        self.assertEqual(parse_client_size("1600×900"), (1600, 900))
        self.assertIsNone(parse_client_size("大きい"))


if __name__ == "__main__":
    unittest.main()
