# 尖塔复盘一键安装：下载 GitHub 最新安装包并调用其中的 install.py。
# 用法（Win+R）：powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://github.com/hjhxe/spire-review-ingame/releases/latest/download/install.ps1 | iex"
$ErrorActionPreference = 'Stop'
try { & "$env:SystemRoot\System32\chcp.com" 65001 | Out-Null } catch { }
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch { }

$repo = 'hjhxe/spire-review-ingame'
$headers = @{ 'User-Agent' = 'SpireReviewInstaller' }

function Find-Python {
    if ($env:SPIRE_REVIEW_PYTHON) {
        return @{ exe = $env:SPIRE_REVIEW_PYTHON; args = @() }
    }
    foreach ($candidate in @(@{ exe = 'python'; args = @() }, @{ exe = 'py'; args = @('-3.11') })) {
        if (-not (Get-Command $candidate.exe -ErrorAction SilentlyContinue)) { continue }
        & $candidate.exe @($candidate.args) -c "import sys, numpy, torch; sys.exit(0 if sys.version_info >= (3, 11) else 1)" 2>$null
        if ($LASTEXITCODE -eq 0) { return $candidate }
    }
    throw '没有找到带 numpy 和 torch 的 Python 3.11+。请先安装，或设置环境变量 SPIRE_REVIEW_PYTHON 指向 python.exe。'
}

try {
    $release = Invoke-RestMethod -Uri "https://api.github.com/repos/$repo/releases/latest" -Headers $headers
    $tag = $release.tag_name
    $asset = $release.assets | Where-Object { $_.name -like 'SpireReview-InGame-*.zip' } | Select-Object -First 1
    if (-not $asset) { throw "最新版本 $tag 没有安装包。" }
    $checksum = $release.assets | Where-Object { $_.name -eq ($asset.name + '.sha256') } | Select-Object -First 1

    $work = Join-Path $env:TEMP ('SpireReview-' + $tag)
    if (Test-Path $work) { Remove-Item $work -Recurse -Force }
    New-Item -ItemType Directory -Path $work | Out-Null
    $zip = Join-Path $work $asset.name
    Write-Host ("正在下载 {0}（{1:N1} MB）…" -f $asset.name, ($asset.size / 1MB))
    Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $zip -UseBasicParsing

    if ($checksum) {
        $raw = Invoke-WebRequest -Uri $checksum.browser_download_url -UseBasicParsing
        $text = if ($raw.Content -is [byte[]]) { [Text.Encoding]::ASCII.GetString($raw.Content) } else { [string]$raw.Content }
        $expected = $text.Trim().Split()[0].ToLower()
        $actual = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLower()
        if ($actual -ne $expected) { throw "安装包校验失败：期望 $expected，实际 $actual。" }
        Write-Host '安装包校验通过。'
    }

    $extract = Join-Path $work 'package'
    Expand-Archive -Path $zip -DestinationPath $extract -Force
    $packageRoot = Join-Path $extract 'SpireReviewInGame'
    if (-not (Test-Path (Join-Path $packageRoot 'install.py'))) { throw '安装包结构不正确：缺少 install.py。' }

    $python = Find-Python
    Write-Host ("开始安装 {0}（请确认游戏已完全退出）…" -f $tag)
    Push-Location $packageRoot
    try {
        & $python.exe @($python.args) -B install.py
        $code = $LASTEXITCODE
    } finally {
        Pop-Location
    }
    if ($code -ne 0) { throw "安装没有完成（退出码 $code），请按上面的提示处理后重试。" }
    Write-Host ''
    Write-Host ("安装完成：{0}" -f $tag) -ForegroundColor Green
} catch {
    Write-Host ''
    Write-Host ('安装失败：' + $_.Exception.Message) -ForegroundColor Red
} finally {
    Write-Host ''
    Read-Host '按回车关闭窗口'
}
