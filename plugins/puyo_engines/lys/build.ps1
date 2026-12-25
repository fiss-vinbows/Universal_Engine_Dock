# lys を配布元から取得し、Universal Engine Dock で動く形に組み立てる。使い方は README.md
Set-Location -LiteralPath $PSScriptRoot
. "$PSScriptRoot\..\build_common.ps1"
$Commit = "c44b1eb62db117aaf115a74c0daaec1f098dc12a"  # 動作を確かめた版

try {
    Write-Host "[1/4] コンパイラ(g++)を探しています"
    $gxx = Find-Tool "g++.exe" "$env:LOCALAPPDATA\Microsoft\WinGet\Packages\BrechtSanders.WinLibs*\mingw64\bin\g++.exe"
    if (-not $gxx) {
        Stop-Build "g++ がありません。次のコマンドで入れてから、もう一度実行してください。`n  winget install --id BrechtSanders.WinLibs.POSIX.UCRT -e"
    }
    $env:Path = (Split-Path $gxx) + ";" + $env:Path
    Write-Host "  $gxx"

    Write-Host "[2/4] lys のソースを用意しています"
    Initialize-Upstream $Commit { Get-Upstream "citrus610" "lys" $Commit @("ai", "core", "lib", "LICENSE") "upstream" }

    Write-Host "[3/4] 組み立てています(1分ほどかかることがあります)"
    # -march=native は使わない: Windows 版の GCC はスタックの32バイト整列を保証せず、AVX の命令で落ちる(2026-12-23 に確認)。
    # この PC の CPU に BMI2 があれば、それだけを足す(無ければ配布元の別の処理になる)
    $options = @("-std=c++20", "-O3", "-msse4", "-flto=auto", "-s", "-static", "-DNDEBUG", "-DUNICODE", "-w")
    $macros = "" | & $gxx -march=native -dM -E -x c++ -
    if ($macros -match "__BMI2__") { $options += @("-mbmi2", "-DPEXT") }
    $sources = Get-ChildItem "upstream\core\*.cpp", "upstream\ai\*.cpp" | ForEach-Object { "upstream/$($_.Directory.Name)/$($_.Name)" }
    & $gxx @options @sources "bridge/main.cpp" -o "new.exe"
    if ($LASTEXITCODE -ne 0) { Stop-Build "コンパイルに失敗しました(上の表示を確かめてください)" }

    Complete-Build "lys"
}
catch { Stop-Build $_.Exception.Message }
finally { if (Test-Path "new.exe") { Remove-Item "new.exe" -Force -ErrorAction SilentlyContinue } }
