param([string]$InstallDir, [string]$DesktopExe)
$ErrorActionPreference = 'Stop'
if (!$InstallDir) { $InstallDir = (Read-Host 'Folder containing your installed TOTK totk.exe').Trim('"') }
$InstallDir = (Resolve-Path -LiteralPath $InstallDir).Path
if (!(Test-Path -LiteralPath (Join-Path $InstallDir 'build-cache/work/build/build.ninja'))) {
    throw 'Install the Windows base kit with your 1.2.1 game and TKMM merge first.'
}
$here = $PSScriptRoot
$cache = Join-Path $env:LOCALAPPDATA 'TotK-Native-Coop\tools-a9977944'
[void][IO.Directory]::CreateDirectory($cache)
Add-Type -AssemblyName System.IO.Compression.FileSystem
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$deps = Get-Content -Raw -LiteralPath (Join-Path $here 'dependencies.json') | ConvertFrom-Json
foreach ($name in 'python','asb','oead','mmh3','zstandard') {
    $entry = $deps.$name
    $zip = Join-Path $cache ($name+'.zip')
    if (!(Test-Path -LiteralPath $zip) -or (Get-FileHash -LiteralPath $zip).Hash -ne $entry.sha256) {
        $temp = "$zip.$PID.partial"
        Invoke-WebRequest -UseBasicParsing -Uri $entry.url -OutFile $temp
        if ((Get-FileHash -LiteralPath $temp).Hash -ne $entry.sha256) { throw "Download checksum failed for $name" }
        Move-Item -Force -LiteralPath $temp -Destination $zip
    }
    $dest = Join-Path $cache ($name+'-'+$entry.sha256.Substring(0,10))
    if (!(Test-Path -LiteralPath $dest)) {
        $unique = "$dest.$([Guid]::NewGuid().ToString('N'))"
        [IO.Compression.ZipFile]::ExtractToDirectory($zip, $unique)
        [IO.Directory]::Move($unique, $dest)
    }
    Set-Variable -Name ('dep_'+$name) -Value $dest
}
$asb = (Get-ChildItem -LiteralPath $dep_asb -Directory | Select-Object -First 1).FullName
$runner = "import os,runpy,sys;from pathlib import Path;dll=os.add_dll_directory(str(next(Path(sys.argv[1]).glob('*.data/platlib'))));sys.path[:0]=sys.argv[1:4];del sys.argv[1:4];sys.argv=sys.argv[1:];runpy.run_path(sys.argv[0],run_name='__main__')"
$parameters = @('-B','-c',$runner,$dep_oead,$dep_mmh3,$dep_zstandard,(Join-Path $here 'install.py'),$InstallDir,(Join-Path $here 'host'),$asb)
if ($DesktopExe) { $parameters += @('--desktop',$DesktopExe) }
& (Join-Path $dep_python 'python.exe') @parameters
if ($LASTEXITCODE -ne 0) { throw "Native co-op setup failed ($LASTEXITCODE)." }
