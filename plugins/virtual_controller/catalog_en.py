"""仮想コントローラーのプラグインの英語の訳(日本語の文言 → 英語)。"{}" は f-string の値の入る所(uedock/i18n.py の Catalog)。"""

ENTRIES: dict[str, str] = {
    # プラグインの一覧
    '仮想コントローラー': 'Virtual controller',
    'ゲームからはつながったコントローラーに見える、仮想のコントローラーを使えるようにします(2人目の操作・キーボードからの中継。ViGEmBus ドライバーが要ります)':
        'Adds a virtual controller that games see as a connected controller (for the second player and keyboard relay; requires the ViGEmBus driver)',
    # メイン画面
    '仮想コントローラー…': 'Virtual controller…',
    # 画面
    '仮想コントローラー: {}': 'Virtual controller: {}',
    '使えます': 'Ready',
    '仮想コントローラーのプラグインが無効です': 'The virtual controller plugin is disabled',
    '部品(vgamepad)を読み込めません': 'Cannot load the vgamepad component',
    'ViGEmBus ドライバーが入っていません': 'The ViGEmBus driver is not installed',
    'ドライバーの配布元を開く': 'Open driver download page',
    '確かめ直す': 'Check again',
    'ViGEmBus ドライバーを入れてください(配布元の ViGEmBus_…_x64.msi など)。入れた後は Universal Engine Dock を起動し直します。'
    'ViGEmBus は開発が終わっていますが、今の Windows でも使えます':
        'Install the ViGEmBus driver (e.g. ViGEmBus_…_x64.msi from the download page), then restart Universal Engine Dock. '
        'ViGEmBus is no longer developed, but it still works on current Windows',
    'ゲームの参加の画面で、その側の START を押すと、仮想コントローラーがその側に割り当てられます。'
    'つないだコントローラーは、閉じるまで外しません(プラグインを無効にした時は外れます。有効に戻したら割り当て直してください)':
        'Press START for a side on the game\'s join screen to assign the virtual controller to that side. '
        'A connected controller stays connected until you close the app (disabling the plugin disconnects it; assign it again after re-enabling)',
    '3秒後に押す(その間にゲームのウィンドウをクリックしておく)': 'Press after 3 seconds (click the game window in the meantime)',
    'つないでいます': 'Connected',
    'つないでいません': 'Not connected',
    'つなぐ': 'Connect',
    '使用中: {}(中継は止まっています)': 'In use by: {} (relay paused)',
    '使用中: {}': 'In use by: {}',
    'なし': 'none',
    'キーボードからの中継': 'keyboard relay',
    '試しに押す': 'test press',
    '試しに押す:': 'Test press:',
    'キーボードから中継する': 'Relay from keyboard',
    '(なし)': '(none)',
    '十字キー左': 'D-pad left',
    '十字キー右': 'D-pad right',
    '十字キー上': 'D-pad up',
    '十字キー下': 'D-pad down',
    '中継: 動いています(ゲームのウィンドウが前面の時だけ。割り当てたキーはゲームに届きません)':
        'Relay: running (only while the game window is in front; assigned keys do not reach the game)',
    '中継: 止まっています': 'Relay: stopped',
    '中継: {}': 'Relay: {}',
    'つなげませんでした: {}': 'Could not connect: {}',
    '{} はほかの機能が使用中です({})': '{} is in use by another feature ({})',
    '押せませんでした: {}': 'Could not press: {}',
    '{} は {} で使っています': '{} is already used by {}',
    'このボタンは割り当てられません: {}': 'This button cannot be assigned: {}',
    'キーボードのフックを付けられません(エラー {})': 'Cannot install the keyboard hook (error {})',
    'Windows でしか使えません': 'Only available on Windows',
    '保存して閉じる': 'Save and close',
    '保存せずに閉じる': 'Close without saving',
    '中継の設定を変えました。「保存して閉じる」で反映します': 'Relay settings changed. Click "Save and close" to apply them',
    '変えた設定を保存せずに閉じますか?': 'Close without saving the changed settings?',
    # 上のバーとクリックで押すパッド
    'その他': 'More',
    'ほかのボタン(B・X・Y・LB・RB・START・BACK)のパッドを開きます': 'Opens a pad with the other buttons (B, X, Y, LB, RB, START, BACK)',
    '押す側(1P / 2P)を切り替えます': 'Switches the side to press (1P / 2P)',
    '仮想コントローラーの {}': 'Virtual controller {}',
    'クリックで押すパッド': 'click pad',
    # キーの名前
    'テンキー{}': 'Numpad {}',
    '左Shift': 'Left Shift',
    '右Shift': 'Right Shift',
    '左Ctrl': 'Left Ctrl',
    '右Ctrl': 'Right Ctrl',
}
