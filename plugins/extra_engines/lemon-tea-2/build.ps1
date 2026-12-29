# lemon-tea-2 を配布元から取得し、Universal Engine Dock で動く形に組み立てる。
# 使い方は README.md。取得済みの zip を使う時は、このフォルダに置くか -Zip で指定する
param([string]$Zip = "")

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"  # 進み具合の表示でダウンロードが遅くなるのを避ける
$Commit = "edc3915b67863ed4c2fb10ad3fa218ac0a46889d"  # 動作を確かめた版。ほかの版では組み立てられないことがある
$Url = "https://github.com/citrus610/lemon-tea-2/archive/$Commit.zip"
$Needed = @("bot", "lib\avec.h", "lib\hash.h", "lib\nlohmann", "LICENSE")

function Stop-Build([string]$Message) {
    Write-Host ""
    Write-Host "組み立てられませんでした: $Message" -ForegroundColor Red
    exit 1
}

function Find-Compiler {
    # 入れた直後は、開いてあった画面に PATH が伝わっていないことがあるので読み直す
    $env:Path = @($env:Path, [Environment]::GetEnvironmentVariable("Path", "User"),
                  [Environment]::GetEnvironmentVariable("Path", "Machine")) -join ";"
    $found = Get-Command g++.exe -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($found) { return $found.Source }
    $pattern = Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Packages\BrechtSanders.WinLibs*\mingw64\bin\g++.exe"
    $found = Get-ChildItem $pattern -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($found) { return $found.FullName }
    return $null
}

Set-Location -LiteralPath $PSScriptRoot
try {
    Write-Host "[1/4] コンパイラ(g++)を探しています"
    $gxx = Find-Compiler
    if (-not $gxx) {
        Stop-Build "g++ がありません。次のコマンドで入れてから、もう一度実行してください。`n  winget install --id BrechtSanders.WinLibs.POSIX.UCRT -e"
    }
    $env:Path = (Split-Path $gxx) + ";" + $env:Path
    Write-Host "  $gxx"

    Write-Host "[2/4] lemon-tea-2 のソースを用意しています"
    if ((Test-Path "upstream\bot\search.cpp") -and -not $Zip) {
        Write-Host "  取得済みのものを使います(取り直す時は upstream フォルダを消す)"
    }
    else {
        if (-not $Zip) {
            $local = Get-ChildItem "lemon-tea-2-*.zip" | Select-Object -First 1
            if ($local) { $Zip = $local.FullName }
        }
        $work = Join-Path ([IO.Path]::GetTempPath()) ("lemon-tea-2-" + [Guid]::NewGuid().ToString("N"))
        New-Item -ItemType Directory $work | Out-Null
        try {
            if (-not $Zip) {
                Write-Host "  $Url"
                $Zip = Join-Path $work "source.zip"
                [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
                Invoke-WebRequest -UseBasicParsing $Url -OutFile $Zip
            }
            Expand-Archive -LiteralPath $Zip -DestinationPath "$work\x"
            $top = Get-ChildItem "$work\x" -Directory | Select-Object -First 1
            if (-not $top -or -not (Test-Path -LiteralPath "$($top.FullName)\bot\search.cpp")) {
                Stop-Build "zip の中に lemon-tea-2 のソースが見つかりません: $Zip"
            }
            # 使うものだけを写す(同梱の ppt-sync.exe などは使わない)
            if (Test-Path "upstream") { Remove-Item "upstream" -Recurse -Force }
            New-Item -ItemType Directory "upstream\lib" -Force | Out-Null
            foreach ($item in $Needed) {
                Copy-Item -LiteralPath "$($top.FullName)\$item" -Destination "upstream\$item" -Recurse
            }
        }
        finally { Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue }
    }

    Write-Host "[3/4] 組み立てています(1分ほどかかることがあります)"
    # この PC の CPU に合わせる。BMI2 が無ければ、配布元の別の処理を使う
    $macros = "" | & $gxx -march=native -dM -E -x c++ -
    $options = @("-std=c++20", "-O3", "-flto=1", "-s", "-static", "-DNDEBUG", "-march=native", "-Iupstream", "-w")
    if ($macros -match "__BMI2__") { $options += "-DUSE_PEXT" }
    $sources = Get-ChildItem "upstream\bot\*.cpp" | ForEach-Object { "upstream/bot/" + $_.Name }
    & $gxx @options @sources "bridge/main.cpp" -o "new.exe"
    if ($LASTEXITCODE -ne 0) { Stop-Build "コンパイルに失敗しました(上の表示を確かめてください)" }

    Write-Host "[4/4] 手を返すか確かめています"
    $OutputEncoding = New-Object Text.ASCIIEncoding
    $row = "[" + ((@("null") * 10) -join ",") + "]"
    $board = "[" + ((@($row) * 40) -join ",") + "]"
    $answer = @(
        '{"type":"rules"}',
        ('{"type":"start","hold":null,"queue":["T","I","O","S","Z","J"],"combo":0,"back_to_back":false,"board":' + $board + '}'),
        '{"type":"suggest"}', '{"type":"quit"}'
    ) | & ".\new.exe"
    if (-not ($answer -match '"moves":\[\{')) { Stop-Build "できた exe が手を返しません" }
    try { Move-Item "new.exe" "lemon-tea-2.exe" -Force }
    catch { Stop-Build "lemon-tea-2.exe を置き換えられません。Universal Engine Dock を閉じてから、もう一度実行してください" }

    Write-Host ""
    Write-Host "できました: $PSScriptRoot\lemon-tea-2.exe" -ForegroundColor Green
    Write-Host "この画面を閉じて、Universal Engine Dock の思考エンジンで lemon-tea-2 を選んでください(一覧に無い時は「追加エンジン…」を開き直す)。"
}
catch { Stop-Build $_.Exception.Message }
finally { if (Test-Path "new.exe") { Remove-Item "new.exe" -Force -ErrorAction SilentlyContinue } }
