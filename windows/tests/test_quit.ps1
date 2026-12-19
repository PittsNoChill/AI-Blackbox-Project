# The way out of the menu: "Quit" lets the gate finish, ends it, and leaves nothing running.
# usage: .\test_quit.ps1 -Exe C:\full\path\ContextGate.exe -Folder C:\full\path\to\a\new\folder
param([string]$Exe, [string]$Folder)
$env:CONTEXT_GATE_NO_PAGE = '1'
Add-Type -AssemblyName System.Windows.Forms
$a = [Reflection.Assembly]::LoadFile($Exe); $any = [Reflection.BindingFlags]'NonPublic,Public,Instance,Static'
if (Test-Path $Folder) { throw 'The folder must be new.' }
New-Item -ItemType Directory -Force $Folder | Out-Null
Set-Content "$Folder\settings.ini" 'ollama=local' -Encoding ascii
$a.GetType('Program').GetField('Home', $any).SetValue($null, $Folder)
$g = [Activator]::CreateInstance($a.GetType('Gate'), [object[]]@($true))
$ok = $false
for ($i = 0; $i -lt 60 -and -not $ok; $i++) { [Windows.Forms.Application]::DoEvents(); Start-Sleep -Milliseconds 500; try { $p = (Get-Content "$Folder\settings.ini" | ? { $_ -match '^running=\d' }) -replace 'running=', ''; $ok = (Invoke-WebRequest "http://127.0.0.1:$p/" -UseBasicParsing -TimeoutSec 2).StatusCode -eq 200 } catch { } }
"page up: $ok"
$n = @(Get-CimInstance Win32_Process | ? { $_.ExecutablePath -like "$Folder*" }).Count
$t = Get-Date; $g.GetType().GetMethod('Quit', $any).Invoke($g, @()); $s = [math]::Round(((Get-Date) - $t).TotalSeconds, 1)
Start-Sleep 1
$left = @(Get-CimInstance Win32_Process | ? { $_.ExecutablePath -like "$Folder*" }).Count
"before Quit: $n program(s); after: $left; took $s s"
if (-not $ok -or $n -lt 1 -or $left) { "FAILED"; exit 1 }
"ALL PASS"
