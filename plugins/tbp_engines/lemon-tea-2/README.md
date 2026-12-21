# lemon-tea-2 を Universal Engine Dock で使う

[lemon-tea-2](https://github.com/citrus610/lemon-tea-2)(citrus610 作、MIT License)は、配布元のままでは Universal Engine Dock で動きません。
ここには lemon-tea-2 の本体も exe も入っていません。次の手順で、自分の PC で組み立てます。

必要なもの: 64ビットの Windows 10・11、インターネット接続

## 手順

1. **コンパイラを入れる**(初めての時だけ。空き容量が 1〜2GB ほど要ります)
   スタートメニューで「PowerShell」を開き、次を実行します。

   ```powershell
   winget install --id BrechtSanders.WinLibs.POSIX.UCRT -e
   ```
2. **`build.bat` をダブルクリックする**
   Universal Engine Dock の「プラグイン…」→「フォルダを開く」で開くフォルダの、`tbp_engines/lemon-tea-2/` の中にあります。
   配布元からソースを取得して組み立てます。「できました」と出れば完了です。
3. **Universal Engine Dock を起動し直し**、思考エンジンで `lemon-tea-2` を選ぶ

## うまくいかない時

| 症状 | 対処 |
|---|---|
| 「g++ がありません」と出る | 手順1をしてから、もう一度 `build.bat` を実行する |
| ソースを取得できない | [この版の zip](https://github.com/citrus610/lemon-tea-2/archive/edc3915b67863ed4c2fb10ad3fa218ac0a46889d.zip) をブラウザで取得し、展開せずにこのフォルダへ置いて `build.bat` を実行する |
| `lto-wrapper` の warning が出る | 問題ない。最後に「できました」と出ていれば使える |
| 「置き換えられません」と出る | Universal Engine Dock を閉じてから実行する |
| 一覧に出ない | このフォルダに `lemon-tea-2.exe` があるか確かめ、Universal Engine Dock を起動し直す |

できた exe は組み立てた PC の CPU に合わせてあります。ほかの PC では動かないことがあるので、その PC で組み立て直してください。

Universal Engine Dock を新しい版にした時は、新しい版のフォルダで `build.bat` をもう一度実行します。
同じ PC なら、前の版の `lemon-tea-2.exe` を同じ場所へ写しても使えます。

## 中身

- `bridge/main.cpp`: Universal Engine Dock とやり取りする部分。配布元の `tbp/main.cpp` の代わりに使う。
  配布元のものは、`start` に `randomizer` が無いと落ち、読みが浅いうちに `suggest` を受け取ると終了する。読みの進め方は配布元の `Search::think` に沿う
- `build.bat`・`build.ps1`: 配布元のソース(動作を確かめた版 edc3915)を `upstream/` に取得し、組み立てて、手を返すか確かめる
- `LICENSE`: lemon-tea-2 のライセンス文
