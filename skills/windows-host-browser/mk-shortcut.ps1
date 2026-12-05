$ErrorActionPreference = 'Stop'

$chrome = 'C:\Program Files\Google\Chrome\Application\chrome.exe'
$port = [regex]::Match((Get-ScheduledTask chromedebug).Actions[0].Arguments,
                       'remote-debugging-port=(\d+)').Groups[1].Value
if (-not $port) { throw 'Could not read remote-debugging-port from chromedebug task' }

# The desktop folder name is Cyrillic; WScript.Shell chokes saving there, so
# build the .lnk in an ASCII path and move it.
$desktop = [Environment]::GetFolderPath('Desktop')
$tmpLnk = 'C:\chrome-debug\Agent Chrome.lnk'
$ws = New-Object -ComObject WScript.Shell
$lnk = $ws.CreateShortcut($tmpLnk)
$lnk.TargetPath = $chrome
$lnk.Arguments = "--remote-debugging-port=$port --user-data-dir=C:\chrome-debug"
$lnk.IconLocation = "$chrome,0"
$lnk.WindowStyle = 1
$lnk.Description = 'Open the debug Chrome that agents drive over CDP'
$lnk.Save()
Move-Item -Force -LiteralPath $tmpLnk -Destination (Join-Path $desktop 'Agent Chrome.lnk')
Write-Output "created: $(Join-Path $desktop 'Agent Chrome.lnk') (port $port)"
