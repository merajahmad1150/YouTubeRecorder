# =====================================================================================================
#  YouTube Recorder - one-line installer for a new Windows PC
#
#    irm https://raw.githubusercontent.com/merajahmad1150/YouTubeRecorder/main/install.ps1 | iex
#
#  What it does: asks WHERE to install, checks what is missing and shows it, installs it all INSIDE that folder
#  (Python via uv, packages, FFmpeg, face model), and offers a Desktop shortcut. Nothing is installed anywhere else.
# =====================================================================================================
function Install-YouTubeRecorder {
    $ErrorActionPreference = 'Stop'
    $ProgressPreference    = 'SilentlyContinue'     # makes downloads much faster in Windows PowerShell 5.1
    try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch {}
    $Owner = 'merajahmad1150'; $Repo = 'YouTubeRecorder'; $Branch = 'main'

    function Say($msg, $color = 'Gray') { Write-Host ("[{0}] {1}" -f (Get-Date -Format 'HH:mm:ss'), $msg) -ForegroundColor $color }

    try {
        Write-Host ""
        Write-Host "  ==========================================================" -ForegroundColor Cyan
        Write-Host "   YouTube Recorder - installer" -ForegroundColor Cyan
        Write-Host "   github.com/$Owner/$Repo" -ForegroundColor DarkCyan
        Write-Host "  ==========================================================" -ForegroundColor Cyan
        Write-Host ""
        if ($env:OS -ne 'Windows_NT') { throw "This installer is for Windows." }

        # ---- 1. where to install
        if (Test-Path 'D:\') { $default = 'D:\Tools\YouTubeRecorder' } else { $default = Join-Path $env:USERPROFILE 'Tools\YouTubeRecorder' }
        $answer = Read-Host "Where should it be installed? Press Enter for  $default"
        if ([string]::IsNullOrWhiteSpace($answer)) { $dest = $default } else { $dest = $answer.Trim().Trim('"') }
        $dest = [IO.Path]::GetFullPath($dest)
        $drive = [IO.Path]::GetPathRoot($dest)
        if (-not (Test-Path $drive)) { throw "The drive $drive does not exist." }
        if ((Test-Path $dest) -and (Get-ChildItem $dest -Force -ErrorAction SilentlyContinue | Select-Object -First 1)) {
            $go = Read-Host "$dest is not empty. Update the program files there and keep your settings, logs and recordings? [Y/n]"
            if ($go -match '^[nN]') { Say "Stopped - nothing was changed." 'Yellow'; return }
        }
        New-Item -ItemType Directory -Force -Path $dest | Out-Null
        Say "Install folder: $dest" 'Green'

        # ---- 2. keep everything inside that folder
        $env:UV_CACHE_DIR          = Join-Path $dest '.uv_cache'
        $env:UV_PYTHON_INSTALL_DIR = Join-Path $dest '.uv_python'
        $env:UV_INSTALL_DIR        = Join-Path $dest 'runtime\uv'
        $env:UV_NO_MODIFY_PATH     = '1'
        $env:PYTHONUTF8            = '1'

        # ---- 3. uv (installs Python for us - no Python needed on the new PC)
        $uv = $null
        $found = Get-Command uv -ErrorAction SilentlyContinue
        if ($found) { $uv = $found.Source }
        elseif (Test-Path (Join-Path $env:UV_INSTALL_DIR 'uv.exe')) { $uv = Join-Path $env:UV_INSTALL_DIR 'uv.exe' }
        else {
            Say "Installing uv (Astral) into $env:UV_INSTALL_DIR ..."
            Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
            $uv = Join-Path $env:UV_INSTALL_DIR 'uv.exe'
            if (-not (Test-Path $uv)) { throw "uv did not install correctly." }
        }
        Say "uv: $uv" 'Green'

        # ---- 4. the program files from GitHub
        $tmp = Join-Path $dest '.tmp'
        New-Item -ItemType Directory -Force -Path $tmp | Out-Null
        $zip = Join-Path $tmp 'repo.zip'
        Say "Downloading the program from GitHub ..."
        Invoke-WebRequest -UseBasicParsing -Uri "https://github.com/$Owner/$Repo/archive/refs/heads/$Branch.zip" -OutFile $zip
        $x = Join-Path $tmp 'x'
        if (Test-Path $x) { Remove-Item $x -Recurse -Force }
        Expand-Archive -Path $zip -DestinationPath $x -Force
        $src = Get-ChildItem $x -Directory | Select-Object -First 1
        Copy-Item -Path (Join-Path $src.FullName '*') -Destination $dest -Recurse -Force
        Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
        Say "Program files copied." 'Green'

        # ---- 5. Python 3.11 (inside the folder) and hand over to the requirements scan / installer
        Say "Getting Python 3.11 with uv (inside the install folder) ..."
        & $uv python install 3.11
        $py = (& $uv python find 3.11 | Select-Object -First 1)
        if (-not $py -or -not (Test-Path $py)) { throw "Python 3.11 could not be installed." }
        Say "Scanning what this PC has and what is missing ..." 'Cyan'
        & $py (Join-Path $dest 'scripts\bootstrap.py') --install --dest $dest --uv $uv
        if ($LASTEXITCODE -ne 0) { Say "The installer finished with a message above - read it, then run  Check_Requirements.bat  in $dest" 'Yellow' }
        else { Say "All done. Start it with  $dest\Start_YouTubeRecorder.bat  or the Desktop shortcut." 'Green' }
    }
    catch {
        Write-Host ""
        Write-Host "INSTALL STOPPED: $($_.Exception.Message)" -ForegroundColor Red
        Write-Host "Nothing outside the chosen folder was changed. Fix the problem above and paste the one-line command again." -ForegroundColor Yellow
    }
}
Install-YouTubeRecorder
