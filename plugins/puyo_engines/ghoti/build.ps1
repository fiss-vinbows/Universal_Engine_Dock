# ghoti を配布元から取得し、Universal Engine Dock で動く形に組み立てる。使い方は README.md
Set-Location -LiteralPath $PSScriptRoot
. "$PSScriptRoot\..\build_common.ps1"
$Commit = "15df3f72d68b49a591d4b8dbec58adeb397a69da"      # 動作を確かめた版
$CoreCommit = "8520a350cd9b3a6712e75922f25b3cf58148f9a4"  # ghoti が使う盤面の計算(puyoai.rs)の版

try {
    Write-Host "[1/4] Rust(cargo)を探しています"
    $cargo = Find-Tool "cargo.exe" "$env:USERPROFILE\.cargo\bin\cargo.exe"
    if (-not $cargo) {
        Stop-Build "Rust がありません。https://www.rust-lang.org/ja/tools/install から入れて、もう一度実行してください。"
    }
    Write-Host "  $cargo"

    Write-Host "[2/4] ghoti のソースを用意しています"
    Initialize-Upstream "$Commit $CoreCommit" {
        Get-Upstream "morioprog" "ghoti" $Commit @("cpu", "puyoai", "LICENSE") "upstream"
        Get-Upstream "morioprog" "puyoai.rs" $CoreCommit @("puyoai-core") "upstream"
        # 配布元は2022年の開発版の Rust 用なので、今の安定版で組み立てられるように直す(手の選び方は変えない)
        Edit-Source "upstream\puyoai\Cargo.toml" 'puyoai-core = \{[^}]*\}' 'puyoai-core = { path = "../puyoai-core" }'
        $core = "upstream\puyoai-core\src"
        Copy-Item "bridge\compat_simd.rs" "$core\compat_simd.rs"
        Edit-Source "$core\lib.rs" '(?m)^#!\[feature\([^\r\n]*\r?\n' ''
        Edit-Source "$core\lib.rs" 'pub mod control;' "pub mod compat_simd;`npub mod control;"
        foreach ($name in "field_bit.rs", "field\bit_field.rs") { Edit-Source "$core\$name" '(?m)^use std::simd::\*;' 'use compat_simd::*;' }
        # 序盤のテンプレを exe に埋め込む(配布元は組み立てた時の絶対パスで読むので、フォルダを動かすと起動しなくなる)
        Edit-Source "upstream\cpu\src\opening_matcher\opening_matcher.rs" `
            '(?s)let path = format!\(.*?serde_json::from_reader\(reader\)\?;' `
            'let opener: Opener = serde_json::from_str(include_str!("jsons/opening_vis2.json"))?;'
    }

    Write-Host "[3/4] 組み立てています(数分かかることがあります)"
    $env:CARGO_TARGET_DIR = "$PSScriptRoot\upstream\target"
    $env:RUSTFLAGS = "-C target-cpu=native -A warnings"  # この PC の CPU に合わせる
    & $cargo build --release --locked --manifest-path "bridge\Cargo.toml"
    if ($LASTEXITCODE -ne 0) { Stop-Build "コンパイルに失敗しました(上の表示を確かめてください)" }
    Copy-Item "upstream\target\release\ghoti-bridge.exe" "new.exe"

    Complete-Build "ghoti" @("--think-frame", "9")
}
catch { Stop-Build $_.Exception.Message }
finally {
    if (Test-Path "new.exe") { Remove-Item "new.exe" -Force -ErrorAction SilentlyContinue }
    # 途中のファイルは 200MB ほどになるので残さない
    if (Test-Path "upstream\target") { Remove-Item "upstream\target" -Recurse -Force -ErrorAction SilentlyContinue }
}
