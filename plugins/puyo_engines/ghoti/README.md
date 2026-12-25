# ghoti を Universal Engine Dock で使う

[ghoti](https://github.com/morioprog/ghoti)(morioprog 作、MIT License)は、配布元のままでは Universal Engine Dock で動きません。
ここには ghoti の本体も exe も入っていません。次の手順で、自分の PC で組み立てます。

必要なもの: 64ビットの Windows 10・11、AVX2 と BMI2 に対応した CPU、インターネット接続

## 手順

1. **Rust を入れる**(初めての時だけ。空き容量が数 GB 要ります)
   [Rust の公式サイト](https://www.rust-lang.org/ja/tools/install)のインストーラーを実行します。
   途中で Visual Studio の C++ の部品を入れるか聞かれたら、入れてください(組み立てに使います)。
2. **`build.bat` をダブルクリックする**
   Universal Engine Dock の「プラグイン…」→「フォルダを開く」で開くフォルダの、`puyo_engines/ghoti/` の中にあります。
   配布元からソースを取得して組み立てます。「できました」と出れば完了です。
3. **Universal Engine Dock を起動し直し**、ぷよの思考エンジンで `ghoti` を選ぶ

## うまくいかない時

| 症状 | 対処 |
|---|---|
| 「Rust がありません」と出る | 手順1をしてから、もう一度 `build.bat` を実行する |
| `linker link.exe not found` と出る | Visual Studio の「C++ によるデスクトップ開発」を入れてから、もう一度実行する |
| ソースを取得できない | [ghoti の zip](https://github.com/morioprog/ghoti/archive/15df3f72d68b49a591d4b8dbec58adeb397a69da.zip) と [puyoai.rs の zip](https://github.com/morioprog/puyoai.rs/archive/8520a350cd9b3a6712e75922f25b3cf58148f9a4.zip) をブラウザで取得し、展開せずにこのフォルダへ置いて `build.bat` を実行する |
| 「置き換えられません」と出る | Universal Engine Dock を閉じてから実行する |
| 一覧に出ない | このフォルダに `ghoti.exe` があるか確かめ、Universal Engine Dock を起動し直す |

できた exe は組み立てた PC の CPU に合わせてあります。ほかの PC では動かないことがあるので、その PC で組み立て直してください。

## 知っておくこと

- 同じ局面でも、答えが変わることがあります。見えていない先のツモを乱数で補い、多数決で決めるエンジンだからです。
- 時間とともにおじゃまのレートが上がること(マージンタイム)は知りません。いつも70点で1個として考えます。

## 中身

- `bridge/`: Universal Engine Dock とやり取りする部分。手の選び方は ghoti のまま変えていない
  - `compat_simd.rs`: 配布元が使う、開発版の Rust にしか無い機能の代わり
- `build.bat`・`build.ps1`: 配布元のソース(動作を確かめた版 ghoti 15df3f7、puyoai.rs 8520a35)を `upstream/` に取得し、
  今の安定版の Rust で組み立てられるように数か所を直して組み立て、手を返すか確かめる。直す所は `build.ps1` に書いてある。
  共通の処理は1つ上のフォルダの `build_common.ps1`
- `LICENSE`: ghoti のライセンス文。`LICENSE-puyoai-core`: ghoti が使う puyoai.rs のライセンス文
