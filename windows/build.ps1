# Builds ContextGate.exe from the last commit of this repository. See README.md in this folder.
#   .\build.ps1 -Python C:\path\to\Python313
# -Python: a folder with Python 3.13 for Windows, as the installer from python.org makes it
# -Crt:    only if that folder has no vcruntime140.dll: a folder that does
param([Parameter(Mandatory)][string]$Python, [string]$Crt = '', [string]$Repo = '')
$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot; if (-not $Repo) { $Repo = Split-Path $here }; $out = $here; $b = Join-Path $out 'build'
$exe = "$Python\python.exe", "$Python\bin\python.exe" | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $exe -or -not (Test-Path "$Python\lib\os.py")) { throw "No complete Python in $Python" }
if (Test-Path $b) { Remove-Item $b -Recurse -Force }
$gate = New-Item -ItemType Directory -Force "$b\app\gate"; $py = New-Item -ItemType Directory -Force "$b\app\python"

# 1. the gate: exactly the files of the last commit, without tests and results
git -C $Repo archive --format=zip -o "$b\repo.zip" HEAD
if ($LASTEXITCODE) { throw 'Git could not read the repository. Clone it with Git; a downloaded zip is not enough.' }
Expand-Archive "$b\repo.zip" "$b\repo"
Copy-Item "$b\repo\*.py", "$b\repo\word_links.txt", "$b\repo\LICENSE.md" $gate -Exclude '*_test.py', 'main.py'
Copy-Item "$b\repo\ui" $gate -Recurse; Copy-Item "$b\repo\coding_workload" $gate -Recurse; Copy-Item "$b\repo\baseline" $gate -Recurse
Remove-Item "$gate\ui\start.sh", "$gate\ui\stop.sh"
Copy-Item "$here\start_exe.py" $gate

# 2. the few words on the page that are about starting it
$page = [IO.File]::ReadAllText("$gate\ui\page.html"); $js = [IO.File]::ReadAllText("$gate\ui\page.js")
$start = '<details name="help" id="help-start"><summary>Starting and stopping</summary><div><p>Context Gate has an icon next to the clock. Windows may keep it behind the small arrow there.</p>' + "`n" +
  '<ul><li><strong>Closing this window</strong> does not stop it, so your AI apps can go on using it.</li>' + "`n" +
  '<li><strong>Double-click the icon</strong> to open this page again.</li>' + "`n" +
  '<li><strong>Right-click the icon</strong> to choose the local model, start it with Windows, open the data folder, or quit.</li></ul></div></details>'
$new = [regex]::Replace($page, '(?s)<details name="help" id="help-start">.*?</details>', $start.Replace('$', '$$'))
$newJs = $js.Replace('Is its window still open?', 'Look for its icon next to the clock, or start it again.')
if ($new -eq $page -or $newJs -eq $js) { throw 'The page has changed. Check the texts in build.ps1.' }
$utf8 = New-Object Text.UTF8Encoding $false
[IO.File]::WriteAllText("$gate\ui\page.html", $new, $utf8); [IO.File]::WriteAllText("$gate\ui\page.js", $newJs, $utf8)

# 3. Python, only its own library
New-Item -ItemType Directory -Force "$py\bin" | Out-Null
$from = Split-Path $exe
Copy-Item $exe, "$from\python3*.dll" "$py\bin"
Get-ChildItem $from -Filter 'vcruntime140*.dll' | Copy-Item -Destination "$py\bin"
Copy-Item "$Python\DLLs" $py -Recurse -Exclude "tcl*", "tk*", "_tkinter*", "_test*", "_ctypes_test*", "*.ico", "*.cat"
robocopy "$Python\lib" "$py\lib" /E /NFL /NDL /NJH /NJS /NP /XD site-packages test tests idlelib tkinter turtledemo ensurepip lib2to3 __pycache__ pydoc_data venv | Out-Null
if ($Crt) { Copy-Item "$Crt\vcruntime140.dll", "$Crt\vcruntime140_1.dll" "$py\bin" -Force }
if (-not (Test-Path "$py\bin\vcruntime140.dll")) { Write-Warning 'vcruntime140.dll is not in the Python folder. Without it the exe needs the Visual C++ runtime on the PC. Give its folder with -Crt.' }
$version = & $exe -I -c "import sys; print('%d.%d' % sys.version_info[:2])"

$parts = @(@("Python $version", 'Copyright (c) 2001 Python Software Foundation. All rights reserved.', 'Python-2.0'), @('OpenSSL', 'Copyright (c) 1998-2026 The OpenSSL Project Authors. Copyright (c) 1995-1998 Eric A. Young, Tim J. Hudson.', 'Apache-2.0'),
  @('libffi', 'Copyright (c) 1996-2025 Anthony Green, Red Hat, Inc and others.', 'MIT'), @('Expat', 'Copyright (c) 1998-2000 Thai Open Source Software Center Ltd and Clark Cooper. Copyright (c) 2001-2025 Expat maintainers.', 'MIT'),
  @('bzip2', 'Copyright (C) 1996-2019 Julian R Seward.', 'bzip2-1.0.6'), @('zlib', 'Copyright (C) 1995-2024 Jean-loup Gailly and Mark Adler.', 'Zlib'),
  @('XZ Utils (liblzma)', 'The XZ Utils authors and contributors.', 'public domain'), @('SQLite', '', 'public domain'), @('LongMemEval (gate\word_links.txt was counted over it)', 'Copyright (c) 2024 Di Wu', 'MIT'), @('Microsoft Visual C++ runtime', 'Copyright (c) Microsoft Corporation.', 'redistributable file of Visual Studio'))
$t = "Context Gate contains these parts made by others. The gate's own license is in gate\LICENSE.md.`r`n`r`n" + (($parts | ForEach-Object { "$($_[0])  -  $($_[2])`r`n    $($_[1])" }) -join "`r`n")
foreach ($l in 'Python-2.0', 'Apache-2.0', 'MIT', 'bzip2-1.0.6', 'Zlib') { $t += "`r`n`r`n" + ('=' * 70) + "`r`n$l`r`n`r`n" + [IO.File]::ReadAllText("$here\licenses\$l.txt") }
[IO.File]::WriteAllText("$b\app\THIRD_PARTY.txt", $t)

# 4. the icon: a gate in a rounded square
Add-Type -AssemblyName System.Drawing
$sizes = 16, 24, 32, 48, 64, 256; $pngs = @()
foreach ($n in $sizes) {
    $bmp = New-Object Drawing.Bitmap $n, $n; $g = [Drawing.Graphics]::FromImage($bmp); $g.SmoothingMode = 'AntiAlias'
    $r = [single]($n * 0.22); $p = New-Object Drawing.Drawing2D.GraphicsPath; $e = [single]($n - 1)
    $p.AddArc(0, 0, 2 * $r, 2 * $r, 180, 90); $p.AddArc($e - 2 * $r, 0, 2 * $r, 2 * $r, 270, 90); $p.AddArc($e - 2 * $r, $e - 2 * $r, 2 * $r, 2 * $r, 0, 90); $p.AddArc(0, $e - 2 * $r, 2 * $r, 2 * $r, 90, 90); $p.CloseFigure()
    $g.FillPath((New-Object Drawing.SolidBrush ([Drawing.Color]::FromArgb(17, 110, 110))), $p)
    $pen = New-Object Drawing.Pen ([Drawing.Color]::White), ([single]($n * 0.1)); $pen.StartCap = $pen.EndCap = 'Round'
    $g.DrawLine($pen, [single]($n * .28), [single]($n * .26), [single]($n * .28), [single]($n * .74)); $g.DrawLine($pen, [single]($n * .72), [single]($n * .26), [single]($n * .72), [single]($n * .74))
    $g.DrawLine($pen, [single]($n * .42), [single]($n * .5), [single]($n * .58), [single]($n * .5))
    $m = New-Object IO.MemoryStream; $bmp.Save($m, [Drawing.Imaging.ImageFormat]::Png); $pngs += , $m.ToArray()
}
$w = New-Object IO.BinaryWriter ([IO.File]::Create("$b\gate.ico")); $w.Write([uint16]0); $w.Write([uint16]1); $w.Write([uint16]$sizes.Count); $at = 6 + 16 * $sizes.Count
for ($i = 0; $i -lt $sizes.Count; $i++) { $s = [byte]($sizes[$i] % 256); $w.Write($s); $w.Write($s); $w.Write([uint16]0); $w.Write([uint16]1); $w.Write([uint16]32); $w.Write([uint32]$pngs[$i].Length); $w.Write([uint32]$at); $at += $pngs[$i].Length }
foreach ($x in $pngs) { $w.Write($x) }; $w.Close()

# 5. one file
Add-Type -AssemblyName System.IO.Compression.FileSystem
[IO.Compression.ZipFile]::CreateFromDirectory("$b\app", "$b\app.zip", 'Optimal', $false)
$fw = "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319"
& "$fw\csc.exe" /nologo /target:winexe /platform:x64 /optimize+ "/win32icon:$b\gate.ico" "/win32manifest:$here\app.manifest" "/resource:$b\app.zip,app.zip" "/out:$out\ContextGate.exe" `
    /r:System.dll /r:System.Core.dll /r:System.Drawing.dll /r:System.Windows.Forms.dll /r:System.IO.Compression.dll /r:System.IO.Compression.FileSystem.dll "$here\ContextGate.cs"
if ($LASTEXITCODE) { throw 'The compiler reported errors.' }
Get-Item "$out\ContextGate.exe" | ForEach-Object { "$($_.FullName)  $([math]::Round($_.Length / 1MB, 1)) MB, from $(git -C $Repo rev-parse --short HEAD)" }
