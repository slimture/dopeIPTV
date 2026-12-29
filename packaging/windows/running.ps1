# dopeIPTV's installer (dopeiptv.nsi): the copies of dopeIPTV that run from
# the folder it installs into - the app, and what the app started from its
# own program (the guide's parser) - counted, asked to close, or ended.
#
# Read from WMI, which says which file a process runs for a 64-bit app too.
# The installer is 32-bit, and so is the PowerShell it starts: Get-Process's
# Path read nothing of the 64-bit app, so nothing was ever closed and an
# update stopped on "Error opening file for writing" dopeiptv.exe.
#
# Handed over in the environment, so nothing needs quoting:
#   DOPEIPTV_DIR   the folder installed into
#   DOPEIPTV_MODE  count  - how many run;
#                  gentle - each one with a window asked to close, as its own
#                           close button does (its settings kept, a recording
#                           ended properly), up to 30 s - asked again only
#                           where the first asking reached no window of its
#                           own: refused, or a window the start showed for a
#                           moment; then what is left without a window
#                           (a parser) ended;
#                  now    - every one ended at once (an update: the app has
#                           closed itself already, a silent install).
# It writes how many still run.
$ErrorActionPreference = 'SilentlyContinue'
$dir = ([string]$env:DOPEIPTV_DIR).TrimEnd('\') + '\'
$mode = [string]$env:DOPEIPTV_MODE

function Running {
    @(Get-CimInstance -ClassName Win32_Process -Filter "Name = 'dopeiptv.exe'" |
        Where-Object { $_.ExecutablePath -and
            $_.ExecutablePath.StartsWith($dir, [StringComparison]::OrdinalIgnoreCase) } |
        ForEach-Object { [int]$_.ProcessId })
}

function Windowed($ids) {
    @($ids | Where-Object {
        $p = Get-Process -Id $_
        $p -and $p.MainWindowHandle -ne [IntPtr]::Zero })
}

# Each window is asked once: one that stays open to ask about a recording has
# been answered by the person, and is never asked behind their back.
$asked = @{}
function AskToClose($ids) {
    foreach ($id in $ids) {
        $p = Get-Process -Id $id
        if (-not $p -or $p.MainWindowHandle -eq [IntPtr]::Zero) { continue }
        $window = "$id/$($p.MainWindowHandle)"
        if (-not $asked[$window] -and $p.CloseMainWindow()) { $asked[$window] = $true }
    }
}

if ($dir -eq '\') { Write-Output 0; exit 0 }
$ids = Running
if ($mode -eq 'gentle') {
    $had = Windowed $ids
    AskToClose $had
    $end = (Get-Date).AddSeconds(30)
    while ((Get-Date) -lt $end -and (Windowed $had).Count -gt 0) {
        Start-Sleep -Milliseconds 250
        AskToClose $had
    }
    # One that let go of its window is finishing its close: a moment for it.
    foreach ($id in $had) {
        if ((Windowed @($id)).Count -eq 0) { Wait-Process -Id $id -Timeout 15 }
    }
    $ids = @(Running | Where-Object { (Windowed @($_)).Count -eq 0 })
}
if ($mode -eq 'gentle' -or $mode -eq 'now') {
    foreach ($id in $ids) { Stop-Process -Id $id -Force }
    foreach ($id in $ids) { Wait-Process -Id $id -Timeout 10 }
}
Write-Output (Running).Count
