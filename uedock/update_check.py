"""新しい版が公開されているかを、起動した時に裏で調べる。

- GitHub の「最新のリリース」の番号を読むだけ(下書きと試験版は対象にならない)。ダウンロードや入れ替えはしない
- 送るのは番号の問い合わせだけで、使っている版・設定・ログなどは送らない
- 調べるのは1日1回まで。その間は、前に調べた番号(config/update_check.json)で判断する
- つながらない・読めない時は何も出さない(次に起動した時にまた調べる)
- 「バージョン情報…」でオフにでき、オフの間は通信しない

起動の処理(uedock/app.py)からだけ始める。メイン画面を作っただけでは通信しない(テストで通信しないため)。
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path

from PySide6 import QtCore

from .paths import config_dir
from .version import GITHUB_URL, VERSION

LATEST_API_URL = GITHUB_URL.replace("https://github.com/", "https://api.github.com/repos/") + "/releases/latest"
CHECK_INTERVAL_S = 24 * 60 * 60
TIMEOUT_S = 10
MAX_BYTES = 1_000_000  # 返事を読む上限(ふつうは数KB)
_VERSION = re.compile(r"v?(\d{1,6})\.(\d{1,6})\.(\d{1,6})")


def parse_version(text: object) -> tuple[int, int, int] | None:
    """"v0.2.0" や "0.2.0" を比べられる形にする。違う形なら None。"""
    match = _VERSION.fullmatch(text.strip()) if isinstance(text, str) else None
    return None if match is None else (int(match[1]), int(match[2]), int(match[3]))


def newer_version(latest: object, current: str = VERSION) -> str | None:
    """latest が今の版より新しければ、その番号("0.2.1" の形)。そうでなければ None。"""
    new, now = parse_version(latest), parse_version(current)
    if new is None or now is None or new <= now:
        return None
    return ".".join(map(str, new))


def fetch_latest() -> str:
    """公開されている最新の版の番号を GitHub から読む。つながらない・読めない時は例外を出す。"""
    request = urllib.request.Request(LATEST_API_URL, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "Universal-Engine-Dock",  # GitHub の API は User-Agent が無いと断る
    })
    with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
        tag = json.loads(response.read(MAX_BYTES))["tag_name"]
    if parse_version(tag) is None:
        raise ValueError(f"版の番号として読めません: {tag!r}")
    return tag


# ---- 設定と、前に調べた結果 ----


def settings_path() -> Path:
    return config_dir() / "update_check.json"


def _load() -> dict:
    try:
        data = json.loads(settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(**values: object) -> None:
    data = _load() | values
    try:
        settings_path().parent.mkdir(parents=True, exist_ok=True)
        settings_path().write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass  # 書けない場所に置かれていても、起動の邪魔をしない


def load_enabled() -> bool:
    return _load().get("enabled") is not False


def save_enabled(on: bool) -> None:
    _save(enabled=bool(on))


def recent_result(now: float) -> str | None:
    """1日以内に調べた番号。無ければ(時計が戻った時も)None。"""
    data = _load()
    checked, latest = data.get("checked_at"), data.get("latest")
    if type(checked) not in (int, float) or not 0 <= now - checked < CHECK_INTERVAL_S:
        return None
    return latest if parse_version(latest) is not None else None


class UpdateChecker(QtCore.QObject):
    """裏のスレッドで調べ、新しい版があれば found で番号を知らせる(知らせるのは画面のスレッド)。"""

    found = QtCore.Signal(str)
    _fetched = QtCore.Signal(str)

    def __init__(self, parent: QtCore.QObject | None = None, fetch: Callable[[], str] | None = None) -> None:
        super().__init__(parent)
        self._fetch = fetch_latest if fetch is None else fetch
        self._thread: threading.Thread | None = None
        # 設定のファイルを書くのは画面のスレッドだけにする(オン・オフの保存とぶつからないように)
        self._fetched.connect(self._on_fetched, QtCore.Qt.ConnectionType.QueuedConnection)

    def start(self) -> None:
        if not load_enabled() or self._thread is not None:
            return
        latest = recent_result(time.time())
        if latest is not None:
            self._tell(latest)
            return
        # daemon にして、返事を待っている間でもすぐ終了できるようにする
        self._thread = threading.Thread(target=self._run, name="update-check", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            self._fetched.emit(self._fetch())
        except Exception:  # noqa: BLE001  つながらない・返事の形が違う・画面が先に閉じた。どれも知らせる必要はない
            pass

    def _on_fetched(self, latest: str) -> None:
        _save(checked_at=int(time.time()), latest=latest)
        if load_enabled():  # 調べている間にオフにされたら出さない
            self._tell(latest)

    def _tell(self, latest: str) -> None:
        version = newer_version(latest)
        if version is not None:
            self.found.emit(version)
