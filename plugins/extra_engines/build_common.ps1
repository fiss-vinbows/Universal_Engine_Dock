# lys/build.ps1・ghoti/build.ps1 の共通部分。これだけを実行しても何も起きない

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"  # 進み具合の表示でダウンロードが遅くなるのを避ける

function Stop-Build([string]$Message) {
    Write-Host ""
    Write-Host "組み立てられませんでした: $Message" -ForegroundColor Red
    exit 1
}

# コマンドを探す。入れた直後は、開いてあった画面に PATH が伝わっていないことがあるので読み直す
function Find-Tool([string]$Name, [string]$Pattern) {
    $env:Path = @($env:Path, [Environment]::GetEnvironmentVariable("Path", "User"),
                  [Environment]::GetEnvironmentVariable("Path", "Machine")) -join ";"
    $found = Get-Command $Name -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($found) { return $found.Source }
    $found = Get-ChildItem $Pattern -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($found) { return $found.FullName }
    return $null
}

# 配布元(GitHub)の決まった版から、使うフォルダ・ファイルだけを $Target に取り出す。
# このフォルダに <リポジトリ名>-*.zip があれば、取得せずにそれを使う
function Get-Upstream([string]$Owner, [string]$Repo, [string]$Commit, [string[]]$Needed, [string]$Target) {
    $url = "https://github.com/$Owner/$Repo/archive/$Commit.zip"
    $downloaded = $null
    $zip = Get-ChildItem "$Repo-*.zip" | Select-Object -First 1 | ForEach-Object { $_.FullName }
    if (-not $zip) {
        Write-Host "  $url"
        $zip = $downloaded = Join-Path $PWD.ProviderPath "download.zip"
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        try { Invoke-WebRequest -UseBasicParsing $url -OutFile $zip }
        catch { Stop-Build "ソースを取得できません($url): $($_.Exception.Message)" }
    }
    else { Write-Host "  $zip を使います" }
    Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem
    $archive = [IO.Compression.ZipFile]::OpenRead($zip)
    try {
        $hits = @{}
        foreach ($entry in $archive.Entries) {
            # zip の中は <リポジトリ名>-<版>/ から始まる
            $path = $entry.FullName -replace "^[^/]+/", ""
            $top = $Needed | Where-Object { $path -eq $_ -or $path.StartsWith("$_/") } | Select-Object -First 1
            if (-not $top -or $path.EndsWith("/") -or $path.Contains("..")) { continue }
            # .NET は PowerShell の今のフォルダを知らないので、絶対パスで渡す
            $dest = Join-Path $PWD.ProviderPath (Join-Path $Target $path)
            New-Item -ItemType Directory (Split-Path $dest) -Force | Out-Null
            [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $dest, $true)
            $hits[$top] = $true
        }
    }
    finally {
        $archive.Dispose()
        if ($downloaded) { Remove-Item -LiteralPath $downloaded -Force -ErrorAction SilentlyContinue }
    }
    $missing = $Needed | Where-Object { -not $hits[$_] }
    if ($missing) { Stop-Build "zip の中に $Repo のソースが見つかりません: $($missing -join ', ')" }
}

# 配布元のソースの一部を書き換える。書き換える所が見つからなければ止める(黙って違うものを組み立てない)
function Edit-Source([string]$Path, [string]$Pattern, [string]$New) {
    $file = Join-Path $PWD.ProviderPath $Path
    $text = [IO.File]::ReadAllText($file)
    $edited = [regex]::Replace($text, $Pattern, { param($m) $New }.GetNewClosure())
    if ($edited -ceq $text) { Stop-Build "配布元のソースに、直す所が見つかりません: $Path" }
    [IO.File]::WriteAllText($file, $edited)  # UTF-8(BOM なし)
}

# upstream/ を用意する。前に用意したものが同じ版ならそのまま使う
function Initialize-Upstream([string]$Version, [scriptblock]$Create) {
    $mark = "upstream\version.txt"
    if ((Test-Path $mark) -and (Get-Content $mark -TotalCount 1) -eq $Version) {
        Write-Host "  取得済みのものを使います(取り直す時は upstream フォルダを消す)"
        return
    }
    if (Test-Path "upstream") { Remove-Item "upstream" -Recurse -Force }
    & $Create
    Set-Content $mark $Version -Encoding ASCII  # 全部できてから書く(途中で止まったものを次に使わない)
}

# できた new.exe が手を返すか確かめ、<名前>.exe にする
function Complete-Build([string]$Name, [string[]]$Arguments = @()) {
    Write-Host "[4/4] 手を返すか確かめています"
    $OutputEncoding = New-Object Text.ASCIIEncoding
    $field = '["......","......","......","......","......","......","......","......","......","......","......","......","RG...."]'
    $self = '{"field":' + $field + ',"queue":["RG","BY","RR"],"attack":0}'
    $answer = @(('{"mode":"battle","self":' + $self + ',"enemy":' + $self + '}'), 'quit') | & ".\new.exe" @Arguments
    if (-not ($answer -match '"axis":\[')) { Stop-Build "できた exe が手を返しません($answer)" }
    try { Move-Item "new.exe" "$Name.exe" -Force }
    catch { Stop-Build "$Name.exe を置き換えられません。Universal Engine Dock を閉じてから、もう一度実行してください" }
    Write-Host ""
    Write-Host "できました: $($PWD.ProviderPath)\$Name.exe" -ForegroundColor Green
    Write-Host "この画面を閉じて、Universal Engine Dock の思考エンジンで $Name を選んでください(一覧に無い時は「追加エンジン…」を開き直す)。"
}
