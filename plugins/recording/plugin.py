"""録画プラグイン: 支援モードの間、ゲームの画面を情報パネル・ガイドごと動画(recordings/)に残す切り替えをメイン画面に出す。

振り返り・練習用(不具合の調査用のログ出力とは別)。Universal Engine Dock の表示は画面の取り込みに写らないので、
録ったゲームの画面に自分で重ねて書き出す(uedock/recording.py)。音は入れない。
"""

from uedock.plugin_api import FEATURE_RECORDING, Plugin

PLUGIN = Plugin(
    id="recording",
    name="録画",
    description="支援モードの間、ゲームの画面を情報パネル・ガイドごと動画に残します(振り返り用。recordings/ に mp4 で保存。音は入りません)",
    features=frozenset({FEATURE_RECORDING}),
)
