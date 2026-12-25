# lys を Universal Engine Dock で使う

[lys](https://github.com/citrus610/lys)(citrus610 作、MIT License)は、配布元のままでは Universal Engine Dock で動きません。
ここには lys の本体も exe も入っていません。次の手順で、自分の PC で組み立てます。

必要なもの: 64ビットの Windows 10・11、インターネット接続

## 手順

1. **コンパイラを入れる**(初めての時だけ。空き容量が 1〜2GB ほど要ります)
   スタートメニューで「PowerShell」を開き、次を実行します。

   ```powershell
   winget install --id BrechtSanders.WinLibs.POSIX.UCRT -e
   ```
2. **`build.bat` をダブルクリックする**
   Universal Engine Dock の「プラグイン…」→「フォルダを開く」で開くフォルダの、`puyo_engines/lys/` の中にあります。
   配布元からソースを取得して組み立てます。「できました」と出れば完了です。
3. **Universal Engine Dock を起動し直し**、ぷよの思考エンジンで `lys` を選ぶ

## うまくいかない時

| 症状 | 対処 |
|---|---|
| 「g++ がありません」と出る | 手順1をしてから、もう一度 `build.bat` を実行する |
| ソースを取得できない | [この版の zip](https://github.com/citrus610/lys/archive/c44b1eb62db117aaf115a74c0daaec1f098dc12a.zip) をブラウザで取得し、展開せずにこのフォルダへ置いて `build.bat` を実行する |
| `lto-wrapper` の warning が出る | 問題ない。最後に「できました」と出ていれば使える |
| 「置き換えられません」と出る | Universal Engine Dock を閉じてから実行する |
| 一覧に出ない | このフォルダに `lys.exe` があるか確かめ、Universal Engine Dock を起動し直す |

できた exe は組み立てた PC の CPU に合わせてあります。ほかの PC では動かないことがあるので、その PC で組み立て直してください。

## 中身

- `bridge/main.cpp`: Universal Engine Dock とやり取りする部分。手の選び方は lys のまま変えていない。補っているのは次の2つ
  - lys は組ぷよが3組見えていないと考えない。2組しか見えない時は、3組目を全10通り補って考えさせ、多く選ばれた手を使う
  - lys は考えている途中で標準出力に文字を書く。通信が壊れるので、標準エラーへ付け替える
- `build.bat`・`build.ps1`: 配布元のソース(動作を確かめた版 c44b1eb)を `upstream/` に取得し、組み立てて、手を返すか確かめる。
  共通の処理は1つ上のフォルダの `build_common.ps1`
- `LICENSE`: lys のライセンス文
