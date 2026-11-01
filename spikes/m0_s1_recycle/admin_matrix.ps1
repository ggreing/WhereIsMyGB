<#
.SYNOPSIS
    M0-S1 spike, ADMIN part: recycle behaviour on volumes/locations that need elevation to create.

.DESCRIPTION
    NOT run automatically. Run it yourself from an ELEVATED Windows PowerShell 5.1 prompt:

        powershell -ExecutionPolicy Bypass -File .\admin_matrix.ps1 -PythonExe <venv>\Scripts\python.exe

    <venv> must have pywin32 and send2trash installed (same pins as the non-admin run:
    pywin32==312, Send2Trash==2.1.0).

    What it builds (all temporary, all removed again in finally blocks):
      * VHDX volumes made with diskpart (works on Windows Home, no Hyper-V module needed):
          ntfs      NTFS, drive letter                       (control)
          fat32     FAT32, drive letter
          exfat     exFAT, drive letter
          nuke      NTFS, drive letter, NukeOnDelete=1 on THIS volume's BitBucket key only
          maxcap    NTFS, drive letter, MaxCapacity=1 (MB) on THIS volume's BitBucket key only
          mnt       NTFS, mounted into an empty folder (no drive letter)
      * an SMB share (New-SmbShare -Temporary) on a work folder, used via \\localhost\<share>
        and via a mapped drive letter (net use)
    For every location it creates 'stadv-s1-dummy-*' files and directory trees and runs probe.py
    with each method (ifo, send2trash, shfileop) plus ifo with the full DESIGN sink (--sink-mode design).
    MaxCapacity also gets an eviction test (does recycling B push an older A out of the bin?).

    Caveats:
      * A VHD attaches as DRIVE_FIXED. FAT32/exFAT here therefore do NOT reproduce a REMOVABLE USB
        stick. Pass a USB folder via -ExtraTargets to cover that case.
      * Elevated HKCU is the hive of the ELEVATED account. If you elevate with different admin
        credentials, the BitBucket keys and the Recycle Bin SID are those of that account (the probe
        is consistent with that, because it runs in the same elevated session).
      * NoRecycleFiles is intentionally NOT tested: it is a global Explorer policy, setting it would
        affect every volume of the account while the test runs.
      * Windows may pop an AutoPlay / "format this disk" notification while a VHD is being prepared.
        Ignore it; the script formats the volume itself.

    Output: a summary table on the console and -OutFile (JSON with every probe result).
#>
#Requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)] [string] $PythonExe,
    [string] $Probe = (Join-Path $PSScriptRoot 'probe.py'),
    [string] $WorkDir = (Join-Path $env:TEMP ('stadv-s1-admin-' + [guid]::NewGuid().ToString('N').Substring(0, 8))),
    [string] $OutFile = (Join-Path $PSScriptRoot 'results_admin.json'),
    [string[]] $ExtraTargets = @(),
    [int] $VhdSizeMB = 128
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# --------------------------------------------------------------------------------------------
# 0. Guard rails
# --------------------------------------------------------------------------------------------
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host 'REFUSING: this script must run in an ELEVATED PowerShell (Run as administrator).' -ForegroundColor Red
    exit 2
}
if (-not (Test-Path -LiteralPath $PythonExe)) { throw "PythonExe not found: $PythonExe" }
if (-not (Test-Path -LiteralPath $Probe)) { throw "probe.py not found: $Probe" }
if ($WorkDir -match '(?i)\\OneDrive') { throw "WorkDir must not be inside OneDrive: $WorkDir" }

$SID = $identity.User.Value
$ShareName = 'stadv-s1-share'
$BitBucketRoot = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume'

$state = [ordered]@{
    vhds          = New-Object System.Collections.ArrayList   # @{name; path; letter; mount; guid}
    regBackups    = New-Object System.Collections.ArrayList   # @{key; existed; values}
    shareCreated  = $false
    mappedLetter  = $null
    folderMounts  = New-Object System.Collections.ArrayList
}
$results = New-Object System.Collections.ArrayList
$cleanupLog = New-Object System.Collections.ArrayList
$oldOutEnc = [Console]::OutputEncoding
$oldPyEnc = $env:PYTHONIOENCODING

# --------------------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------------------
function Invoke-DiskPart([string[]] $Lines) {
    $f = Join-Path $WorkDir ('diskpart-' + [guid]::NewGuid().ToString('N').Substring(0, 6) + '.txt')
    [IO.File]::WriteAllLines($f, $Lines, (New-Object Text.ASCIIEncoding))
    $out = & diskpart.exe /s $f
    $rc = $LASTEXITCODE
    Remove-Item -LiteralPath $f -Force
    if ($rc -ne 0) { throw "diskpart failed (rc=$rc):`n$($Lines -join "`n")`n$($out -join "`n")" }
    return $out
}

function Get-FreeLetter {
    $used = @([IO.DriveInfo]::GetDrives() | ForEach-Object { $_.Name.Substring(0, 1).ToUpper() })
    $used += @($state.vhds | Where-Object { $_.letter } | ForEach-Object { $_.letter.Substring(0, 1) })
    if ($state.mappedLetter) { $used += $state.mappedLetter.Substring(0, 1) }
    foreach ($l in 'Z', 'Y', 'X', 'W', 'V', 'U', 'T', 'S', 'R', 'Q', 'P') {
        if ($used -notcontains $l) { return "${l}:" }
    }
    throw 'no free drive letter'
}

function Get-VolumeGuid([string] $MountPoint) {
    # MountPoint like 'X:\' or 'C:\path\mnt\'
    $g = (& mountvol.exe $MountPoint /L | Out-String).Trim()
    if ($g -notmatch '\{[0-9a-fA-F-]+\}') { throw "cannot resolve volume GUID for $MountPoint : $g" }
    return $Matches[0]
}

function New-TestVhd([string] $Name, [string] $Fs, [string] $Letter, [string] $MountFolder) {
    $path = Join-Path $WorkDir "stadv-s1-$Name.vhdx"
    $entry = [ordered]@{ name = $Name; path = $path; letter = $Letter; mount = $MountFolder; guid = $null; attached = $false }
    [void]$state.vhds.Add($entry)      # registered BEFORE creation so finally can always clean up
    $assign = if ($MountFolder) { "assign mount=`"$MountFolder`"" } else { "assign letter=$($Letter.Substring(0,1))" }
    Invoke-DiskPart @(
        "create vdisk file=`"$path`" maximum=$VhdSizeMB type=expandable",
        "select vdisk file=`"$path`"",
        'attach vdisk',
        'create partition primary',
        "format fs=$Fs quick label=STADVS1",
        $assign
    ) | Out-Null
    $entry.attached = $true
    if ($MountFolder) { [void]$state.folderMounts.Add($MountFolder) }
    Start-Sleep -Seconds 2
    $mp = if ($MountFolder) { $MountFolder.TrimEnd('\') + '\' } else { "$Letter\" }
    $entry.guid = Get-VolumeGuid $mp
    return $entry
}

function Set-BitBucketValue([string] $Guid, [string] $ValueName, [int] $Value) {
    $key = Join-Path $BitBucketRoot $Guid
    # Only ever write the key of a volume this script just created. A fresh VHD has no BitBucket
    # key yet; if one exists, the GUID is not ours (or was reused) -> refuse instead of modifying it.
    if (-not ($state.vhds | Where-Object { $_.guid -eq $Guid })) { throw "refusing: $Guid is not a volume created by this script" }
    if (Test-Path -LiteralPath $key) { throw "refusing: BitBucket key already exists for $Guid (not touching existing volume settings)" }
    $backup = [ordered]@{ key = $key; existed = (Test-Path -LiteralPath $key); values = @{} }
    if ($backup.existed) {
        $props = Get-ItemProperty -LiteralPath $key
        foreach ($n in 'NukeOnDelete', 'MaxCapacity') {
            if ($props.PSObject.Properties.Name -contains $n) { $backup.values[$n] = $props.$n }
        }
    }
    [void]$state.regBackups.Add($backup)  # registered BEFORE the write
    if (-not $backup.existed) { New-Item -Path $key -Force | Out-Null }
    New-ItemProperty -LiteralPath $key -Name $ValueName -PropertyType DWord -Value $Value -Force | Out-Null
}

function New-DummyFile([string] $Path, [int] $Size = 64) {
    $dir = Split-Path -Parent $Path
    if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    $bytes = New-Object byte[] $Size
    for ($i = 0; $i -lt $Size; $i++) { $bytes[$i] = 120 }
    [IO.File]::WriteAllBytes($Path, $bytes)
    return $Path
}

function New-DummyTree([string] $Root) {
    New-DummyFile (Join-Path $Root 'stadv-s1-dummy-a.txt') | Out-Null
    New-DummyFile (Join-Path $Root 'stadv-s1-dummy-sub\stadv-s1-dummy-b.txt') | Out-Null
    New-DummyFile (Join-Path $Root 'stadv-s1-dummy-sub\stadv-s1-dummy-c.bin') 4096 | Out-Null
    return $Root
}

function Invoke-Probe([string] $Scenario, [string] $Case, [string] $Method, [string] $Target, [string] $SinkMode = 'observe') {
    $args2 = @($Probe, '--method', $Method, '--target', $Target)
    if ($Method -eq 'ifo') { $args2 += @('--sink-mode', $SinkMode) }
    $raw = & $PythonExe @args2
    $json = $null
    try { $json = ($raw -join "`n") | ConvertFrom-Json } catch { $json = $null }
    $verdict = if ($json) { $json.verdict } else { 'probe-crashed' }
    $flags = ''
    $newlyNull = ''
    if ($json -and $json.op -and ($json.op.PSObject.Properties.Name -contains 'events')) {
        $flags = (@($json.op.events | Where-Object { $_.event -eq 'PreDeleteItem' } | ForEach-Object { $_.flags }) -join ',')
        $newlyNull = (@($json.op.events | Where-Object { $_.event -eq 'PostDeleteItem' } | ForEach-Object { $_.psiNewlyCreated_is_null }) -join ',')
    }
    $row = [ordered]@{
        scenario = $Scenario; case = $Case; method = $Method; sink = $(if ($Method -eq 'ifo') { $SinkMode } else { '' })
        verdict = $verdict; pre_flags = $flags; post_newly_null = $newlyNull; raw = $json
    }
    [void]$results.Add($row)
    # leftovers (refused) are removed right away; recycled items live in the temp volume's bin
    if (Test-Path -LiteralPath $Target) { Remove-Item -LiteralPath $Target -Recurse -Force -ErrorAction SilentlyContinue }
    Write-Host ('{0,-10} {1,-14} {2,-10} {3,-8} -> {4}  pre={5}' -f $Scenario, $Case, $Method, $row.sink, $verdict, $flags)
    return $row
}

function Invoke-Matrix([string] $Scenario, [string] $BaseDir) {
    $cases = @(@('ifo', 'observe'), @('send2trash', ''), @('shfileop', ''), @('ifo', 'design'))
    foreach ($c in $cases) {
        $tag = $c[0].Substring(0, 1) + $(if ($c[1] -eq 'design') { 'd' } else { '' }) + [guid]::NewGuid().ToString('N').Substring(0, 6)
        $f = New-DummyFile (Join-Path $BaseDir "stadv-s1-dummy-$Scenario-f-$tag.txt")
        Invoke-Probe $Scenario 'file' $c[0] $f $c[1] | Out-Null
        $d = New-DummyTree (Join-Path $BaseDir "stadv-s1-dummy-$Scenario-d-$tag")
        Invoke-Probe $Scenario 'dir tree' $c[0] $d $c[1] | Out-Null
    }
}

# --------------------------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------------------------
try {
    [Console]::OutputEncoding = [Text.Encoding]::UTF8
    $env:PYTHONIOENCODING = 'utf-8'
    New-Item -ItemType Directory -Path $WorkDir -Force | Out-Null
    Write-Host "WorkDir: $WorkDir   SID: $SID"

    # ---- VHD volumes -------------------------------------------------------------------------
    $ntfs = New-TestVhd 'ntfs' 'ntfs' (Get-FreeLetter) $null
    $fat32 = New-TestVhd 'fat32' 'fat32' (Get-FreeLetter) $null
    $exfat = New-TestVhd 'exfat' 'exfat' (Get-FreeLetter) $null
    $nuke = New-TestVhd 'nuke' 'ntfs' (Get-FreeLetter) $null
    $maxcap = New-TestVhd 'maxcap' 'ntfs' (Get-FreeLetter) $null
    $mntDir = Join-Path $WorkDir 'mnt'
    New-Item -ItemType Directory -Path $mntDir -Force | Out-Null
    $mnt = New-TestVhd 'mnt' 'ntfs' $null $mntDir

    Set-BitBucketValue $nuke.guid 'NukeOnDelete' 1
    Set-BitBucketValue $maxcap.guid 'MaxCapacity' 1   # MB

    Invoke-Matrix 'vhd-ntfs' "$($ntfs.letter)\"
    Invoke-Matrix 'vhd-fat32' "$($fat32.letter)\"
    Invoke-Matrix 'vhd-exfat' "$($exfat.letter)\"
    Invoke-Matrix 'nuke' "$($nuke.letter)\"
    Invoke-Matrix 'mnt-folder' $mntDir

    # ---- MaxCapacity: too-big item, and eviction of an older item --------------------------
    $mc = "$($maxcap.letter)\"
    $big = New-DummyFile (Join-Path $mc 'stadv-s1-dummy-maxcap-big-2MB.bin') (2 * 1024 * 1024)
    Invoke-Probe 'maxcap' 'file 2MB>cap' 'ifo' $big 'observe' | Out-Null
    $big = New-DummyFile (Join-Path $mc 'stadv-s1-dummy-maxcap-big2-2MB.bin') (2 * 1024 * 1024)
    Invoke-Probe 'maxcap' 'file 2MB>cap' 'ifo' $big 'design' | Out-Null
    $big = New-DummyFile (Join-Path $mc 'stadv-s1-dummy-maxcap-big3-2MB.bin') (2 * 1024 * 1024)
    Invoke-Probe 'maxcap' 'file 2MB>cap' 'shfileop' $big | Out-Null
    $a = New-DummyFile (Join-Path $mc 'stadv-s1-dummy-maxcap-A-600KB.bin') (600 * 1024)
    $rowA = Invoke-Probe 'maxcap' 'evict: A 600K' 'ifo' $a 'design'
    $aR = $null
    if ($rowA.raw -and $rowA.raw.new_bin_entries) {
        $e = @($rowA.raw.new_bin_entries | Where-Object { $_.matches_target })[0]
        if ($e) { $aR = Join-Path $e.bin_dir ('$R' + $e.i_file.Substring(2)) }
    }
    $b = New-DummyFile (Join-Path $mc 'stadv-s1-dummy-maxcap-B-600KB.bin') (600 * 1024)
    $rowB = Invoke-Probe 'maxcap' 'evict: B 600K' 'ifo' $b 'design'
    $evicted = if ($aR) { -not (Test-Path -LiteralPath $aR) } else { $null }
    [void]$results.Add([ordered]@{ scenario = 'maxcap'; case = 'A still in bin after B?'; method = '-'; sink = '';
            verdict = $(if ($null -eq $evicted) { 'n/a (A not recycled)' } elseif ($evicted) { 'A EVICTED (permanently gone)' } else { 'A kept' });
            pre_flags = ''; post_newly_null = ''; raw = @{ a_r_path = $aR } })

    # ---- SMB share (loopback) and mapped drive ------------------------------------------
    $srv = Get-Service -Name LanmanServer -ErrorAction SilentlyContinue
    if ($srv -and $srv.Status -eq 'Running') {
        $shareDir = Join-Path $WorkDir 'smbshare'
        New-Item -ItemType Directory -Path $shareDir -Force | Out-Null
        if (Get-SmbShare -Name $ShareName -ErrorAction SilentlyContinue) { throw "refusing: SMB share '$ShareName' already exists (not ours)" }
        $state.shareCreated = $true   # set first so finally always tries to remove it
        New-SmbShare -Name $ShareName -Path $shareDir -FullAccess $identity.Name -Temporary | Out-Null
        Start-Sleep -Seconds 1
        Invoke-Matrix 'smb-unc' "\\localhost\$ShareName"
        $ml = Get-FreeLetter
        & net.exe use $ml "\\localhost\$ShareName" /persistent:no | Out-Null
        # record the letter only when WE mapped it, so finally never deletes someone else's mapping
        if ($LASTEXITCODE -eq 0) { $state.mappedLetter = $ml; Invoke-Matrix 'smb-mapped' "$ml\" }
        else { Write-Warning "net use $ml failed; mapped-drive case skipped" }
    }
    else {
        Write-Warning 'LanmanServer (Server service) not running: SMB cases skipped (the script does not start services).'
    }

    # ---- user supplied locations (e.g. a real removable USB stick) ----------------------
    $i = 0
    foreach ($t in $ExtraTargets) {
        $i++
        if (-not (Test-Path -LiteralPath $t -PathType Container)) { Write-Warning "skip ExtraTarget (not a folder): $t"; continue }
        Invoke-Matrix "extra$i" $t
    }
}
catch {
    Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red
    [void]$cleanupLog.Add("main error: $($_.Exception.Message)")
}
finally {
    # ---- 1. mapped drive
    if ($state.mappedLetter) {
        try { & net.exe use $state.mappedLetter /delete /y | Out-Null; [void]$cleanupLog.Add("net use $($state.mappedLetter) /delete rc=$LASTEXITCODE") }
        catch { [void]$cleanupLog.Add("net use delete FAILED: $_") }
    }
    # ---- 2. SMB share
    if ($state.shareCreated) {
        try {
            if (Get-SmbShare -Name $ShareName -ErrorAction SilentlyContinue) { Remove-SmbShare -Name $ShareName -Force }
            [void]$cleanupLog.Add("share $ShareName removed")
        }
        catch { [void]$cleanupLog.Add("Remove-SmbShare FAILED: $_") }
    }
    # ---- 3. registry: restore BitBucket values exactly as found
    foreach ($bk in $state.regBackups) {
        try {
            if (-not $bk.existed) {
                if (Test-Path -LiteralPath $bk.key) { Remove-Item -LiteralPath $bk.key -Recurse -Force }
                [void]$cleanupLog.Add("removed key $($bk.key)")
            }
            else {
                foreach ($n in 'NukeOnDelete', 'MaxCapacity') {
                    if ($bk.values.ContainsKey($n)) {
                        New-ItemProperty -LiteralPath $bk.key -Name $n -PropertyType DWord -Value $bk.values[$n] -Force | Out-Null
                    }
                    else {
                        Remove-ItemProperty -LiteralPath $bk.key -Name $n -ErrorAction SilentlyContinue
                    }
                }
                [void]$cleanupLog.Add("restored key $($bk.key)")
            }
        }
        catch { [void]$cleanupLog.Add("registry restore FAILED for $($bk.key): $_") }
    }
    # ---- 4. folder mount points
    foreach ($m in $state.folderMounts) {
        try { & mountvol.exe ($m.TrimEnd('\') + '\') /D | Out-Null; [void]$cleanupLog.Add("mountvol /D $m rc=$LASTEXITCODE") }
        catch { [void]$cleanupLog.Add("mountvol /D FAILED: $_") }
    }
    # ---- 5. detach + delete VHDs
    foreach ($v in $state.vhds) {
        if (Test-Path -LiteralPath $v.path) {
            try {
                Invoke-DiskPart @("select vdisk file=`"$($v.path)`"", 'detach vdisk') | Out-Null
                [void]$cleanupLog.Add("detached $($v.name)")
            }
            catch { [void]$cleanupLog.Add("detach $($v.name): $($_.Exception.Message.Split("`n")[0])") }
            try { Remove-Item -LiteralPath $v.path -Force; [void]$cleanupLog.Add("deleted $($v.path)") }
            catch { [void]$cleanupLog.Add("DELETE FAILED $($v.path): $_  (detach it in Disk Management, then delete)") }
        }
    }
    # ---- 6. work dir (only contains dummies, the share folder and the empty mount folder)
    try {
        if (Test-Path -LiteralPath $WorkDir) { Remove-Item -LiteralPath $WorkDir -Recurse -Force }
        [void]$cleanupLog.Add("removed $WorkDir")
    }
    catch { [void]$cleanupLog.Add("could not remove ${WorkDir}: $_") }

    [Console]::OutputEncoding = $oldOutEnc
    $env:PYTHONIOENCODING = $oldPyEnc

    # ---- summary
    $report = [ordered]@{
        spike = 'M0-S1 admin matrix'; sid = $SID; time = (Get-Date).ToString('o')
        volumes = @($state.vhds | ForEach-Object { [ordered]@{ name = $_.name; letter = $_.letter; mount = $_.mount; guid = $_.guid } })
        results = $results; cleanup = $cleanupLog
    }
    try { $report | ConvertTo-Json -Depth 12 | Out-File -LiteralPath $OutFile -Encoding utf8 } catch { Write-Warning "could not write ${OutFile}: $_" }

    Write-Host ''
    Write-Host '==================== SUMMARY ====================' -ForegroundColor Cyan
    $results | ForEach-Object { [pscustomobject]@{ Scenario = $_.scenario; Case = $_.case; Method = $_.method; Sink = $_.sink; Verdict = $_.verdict; PreFlags = $_.pre_flags; NewlyNull = $_.post_newly_null } } |
        Format-Table -AutoSize | Out-String -Width 220 | Write-Host
    Write-Host '-------------------- cleanup --------------------' -ForegroundColor Cyan
    $cleanupLog | ForEach-Object { Write-Host "  $_" }
    $bad = @($results | Where-Object { $_.verdict -eq 'permanent' -and $_.sink -ne 'design' })
    $designLeak = @($results | Where-Object { $_.verdict -eq 'permanent' -and $_.sink -eq 'design' })
    Write-Host ("permanent deletions without the design sink: {0}" -f $bad.Count)
    Write-Host ("permanent deletions WITH the design sink (must be 0, or file-only post-hoc alarms): {0}" -f $designLeak.Count) -ForegroundColor $(if ($designLeak.Count) { 'Yellow' } else { 'Green' })
    Write-Host "full results: $OutFile"
}
