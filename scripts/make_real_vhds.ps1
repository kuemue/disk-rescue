# Makes three small Windows-made test disks (NTFS on MBR, exFAT on GPT, FAT32 on MBR) for the reader tests.
# Runs on the GitHub Actions Windows runner, which is admin. Every byte on the disks comes from this script:
# no personal data. Output: <out>\<name>.vhd.gz and <out>\<name>.json (the manifest of every file).
param([string]$Out = "$PWD\fixtures-out", [string]$Work = "C:\fx")
$ErrorActionPreference = 'Stop'
New-Item -ItemType Directory -Force $Out, $Work | Out-Null

function Invoke-Diskpart([string[]]$lines) {
    $f = Join-Path $Work 'dp.txt'
    Set-Content -Path $f -Value $lines -Encoding ascii
    $r = diskpart /s $f
    $r | Write-Host
    if ($LASTEXITCODE -ne 0) { throw "diskpart failed ($LASTEXITCODE)" }
}

function Lines([string]$tag, [int]$bytes) {
    # Text that compresses well but differs at every line, so a byte in the wrong place shows.
    $sb = [System.Text.StringBuilder]::new($bytes + 64)
    $i = 0
    while ($sb.Length -lt $bytes) { [void]$sb.Append(('{0} line {1:D8}' -f $tag, $i) + "`n"); $i++ }
    [System.Text.Encoding]::ASCII.GetBytes($sb.ToString().Substring(0, $bytes))
}

$stamp = [datetime]::new(2020, 1, 2, 3, 4, 6, [DateTimeKind]::Utc)   # even seconds: FAT keeps 2 s steps

function Put([string]$root, [string]$rel, [byte[]]$data) {
    $p = Join-Path $root $rel
    New-Item -ItemType Directory -Force (Split-Path $p) | Out-Null
    [System.IO.File]::WriteAllBytes($p, $data)
    (Get-Item -LiteralPath $p).LastWriteTimeUtc = $stamp
}

function Fill-Files([string]$root) {
    Put $root 'readme.txt' (Lines 'readme' 3000)
    Put $root 'Documents\report.txt' (Lines 'report' 40000)
    Put $root 'Documents\big.bin' (Lines 'big' (5MB))
    Put $root 'Documents\tiny.txt' (Lines 'tiny' 200)          # small enough to stay inside the NTFS record
    Put $root 'Documents\empty.txt' ([byte[]]@())
    Put $root ('Long names\' + ('a very long file name ' * 9).Trim() + '.txt') (Lines 'long' 5000)
    Put $root 'deep\one\two\three\four\five\six\seven\bottom.txt' (Lines 'deep' 7000)
    Put $root "Fail Penting $([char]0x6587)$([char]0x4EF6)\nota $([char]0x4E2D).txt" (Lines 'unicode' 4100)
    # Fragmented file: fill the volume with 64 KB files, delete every second one, then write 3 MB.
    $fill = Join-Path $root 'fill'
    New-Item -ItemType Directory -Force $fill | Out-Null
    $chunk = [byte[]]::new(64KB)
    $n = 0
    try {
        while ($n -lt 4000) {
            [System.IO.File]::WriteAllBytes((Join-Path $fill ('f{0:D4}.bin' -f $n)), $chunk); $n++
        }
    } catch { Write-Host "volume full after $n fill files" }
    # The write that hit "disk full" may leave a short file; remove it.
    $last = Join-Path $fill ('f{0:D4}.bin' -f $n)
    if (Test-Path $last) { Remove-Item $last }
    for ($i = 0; $i -lt $n; $i += 2) { Remove-Item (Join-Path $fill ('f{0:D4}.bin' -f $i)) }
    Get-ChildItem $fill | ForEach-Object { $_.LastWriteTimeUtc = $stamp }
    Put $root 'Documents\fragmented.bin' (Lines 'frag' (3MB))
}

$disks = @(
    @{ Name = 'ntfs-mbr';  Style = 'mbr'; Fs = 'ntfs' },
    @{ Name = 'exfat-gpt'; Style = 'gpt'; Fs = 'exfat' },
    @{ Name = 'fat32-mbr'; Style = 'mbr'; Fs = 'fat32' }
)
foreach ($d in $disks) {
    $vhd = Join-Path $Work "$($d.Name).vhd"
    if (Test-Path $vhd) { Remove-Item $vhd }
    Invoke-Diskpart @(
        "create vdisk file=`"$vhd`" maximum=64 type=fixed",
        "select vdisk file=`"$vhd`"",
        "attach vdisk",
        "convert $($d.Style)",
        "create partition primary",
        "format fs=$($d.Fs) quick label=TESTDISK",
        "assign letter=T"
    )
    $root = 'T:\'
    Fill-Files $root
    $ext = (fsutil file queryextents 'T:\Documents\fragmented.bin' | Where-Object { $_ -match 'VCN' }).Count
    Write-Host "$($d.Name): fragmented.bin has $ext extents"
    if ($ext -lt 2) { throw "$($d.Name): fragmented.bin is not fragmented ($ext extents)" }
    $files = Get-ChildItem -LiteralPath $root -Recurse -File -Force -ErrorAction SilentlyContinue |
        Where-Object { $_.FullName -notmatch '^T:\\System Volume Information' } |
        ForEach-Object {
            @{
                path   = $_.FullName.Substring(3)
                size   = $_.Length
                sha256 = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLower()
                mtime  = [long]([DateTimeOffset]$_.LastWriteTimeUtc).ToUnixTimeSeconds()
            }
        }
    $manifest = @{ name = $d.Name; style = $d.Style; fs = $d.Fs; fragmented_extents = $ext; files = @($files) }
    $manifest | ConvertTo-Json -Depth 5 | Set-Content -Path (Join-Path $Out "$($d.Name).json") -Encoding utf8
    Invoke-Diskpart @("select vdisk file=`"$vhd`"", "detach vdisk")
    $src = [System.IO.File]::OpenRead($vhd)
    $dst = [System.IO.File]::Create((Join-Path $Out "$($d.Name).vhd.gz"))
    $gz = [System.IO.Compression.GZipStream]::new($dst, [System.IO.Compression.CompressionLevel]::SmallestSize)
    $src.CopyTo($gz); $gz.Dispose(); $dst.Dispose(); $src.Dispose()
    Write-Host ("{0}: {1:N0} bytes gzipped" -f $d.Name, (Get-Item (Join-Path $Out "$($d.Name).vhd.gz")).Length)
}
