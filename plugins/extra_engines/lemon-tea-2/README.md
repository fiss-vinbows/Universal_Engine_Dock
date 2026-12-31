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
2. **「エンジンの登録…」→「公開エンジンを組み立てる…」を開き、lemon-tea-2 の「組み立てる」を押す**
   黒い画面が開き、配布元からソースを取得して組み立てます。「できました」と出れば完了なので、その画面を閉じます。
   (このフォルダの `build.bat` をダブルクリックしても同じです)
3. **思考エンジンで `lemon-tea-2` を選ぶ**

## うまくいかない時

| 症状 | 対処 |
|---|---|
| 「g++ がありません」と出る | 手順1をしてから、もう一度「組み立てる」を押す |
| ソースを取得できない | [この版の zip](https://github.com/citrus610/lemon-tea-2/archive/edc3915b67863ed4c2fb10ad3fa218ac0a46889d.zip) をブラウザで取得し、展開せずにこのフォルダ(「エンジンの登録…」→「公開エンジンを組み立てる…」の「フォルダを開く」)へ置いて「組み立てる」を押す |
| `lto-wrapper` の warning が出る | 問題ない。最後に「できました」と出ていれば使える |
| 「置き換えられません」と出る | エンジンを使っている画面(シミュレーターなど)を閉じてから、もう一度押す。だめなら Universal Engine Dock を閉じ、`build.bat` をダブルクリックする |
| 一覧に出ない | このフォルダに `lemon-tea-2.exe` があるか確かめ、「エンジンの登録…」→「公開エンジンを組み立てる…」を開き直す |

できた exe は組み立てた PC の CPU に合わせてあります。ほかの PC では動かないことがあるので、その PC で組み立て直してください。

Universal Engine Dock を新しい版にした時は、新しい版の「エンジンの登録…」→「公開エンジンを組み立てる…」でもう一度組み立てます。
同じ PC なら、前の版の `lemon-tea-2.exe` を同じ場所へ写しても使えます。

## 中身

- `bridge/main.cpp`: Universal Engine Dock とやり取りする部分。配布元の `tbp/main.cpp` の代わりに使う。
  配布元のものは、`start` に `randomizer` が無いと落ち、読みが浅いうちに `suggest` を受け取ると終了する。読みの進め方は配布元の `Search::think` に沿う
- `build.bat`・`build.ps1`: 配布元のソース(動作を確かめた版 edc3915)を `upstream/` に取得し、組み立てて、手を返すか確かめる
- `LICENSE`: lemon-tea-2 のライセンス文
