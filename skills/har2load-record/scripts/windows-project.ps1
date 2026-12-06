# Internal companion to windows-project.cjs. Only -MoveManifest mutates a name.
param([switch]$MoveManifest)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Assert-Component($name, $kind) {
    $flags = [IO.File]::GetAttributes($name)
    if ($flags -band ([IO.FileAttributes]::ReparsePoint -bor [IO.FileAttributes]::Device)) { throw 'TYPE' }
    $isDir = [bool]($flags -band [IO.FileAttributes]::Directory)
    if ($isDir -ne ($kind -eq 'directory')) { throw 'TYPE' }
}

function Assert-Volume($root) {
    if ($root -notmatch '\A[A-Za-z]:\\\z') { throw 'VOLUME' }
    $drive = [IO.DriveInfo]::new($root)
    if ($drive.DriveType -ne 'Fixed' -or $drive.DriveFormat -ne 'NTFS') { throw 'VOLUME' }
    # A drive letter alone can be a SUBST alias. Require a mounted volume
    # root, then let Node compare the final canonical path and file identity.
    $exe = [IO.Path]::Combine([Environment]::SystemDirectory, 'mountvol.exe')
    $mounted = & $exe $root /L
    if ($LASTEXITCODE -ne 0 -or $mounted -isnot [string] -or
        $mounted.Trim() -notmatch '\A\\\\\?\\Volume\{[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\}\\\z') {
        throw 'VOLUME'
    }
}

function Assert-LocalChain($entry) {
    $name = $entry.path
    $root = [IO.Path]::GetPathRoot($name)
    if ($name -eq $root -or $entry.kind -cnotin 'file', 'directory') { throw 'VOLUME' }
    Assert-Volume $root
    $chain = [Collections.Generic.Stack[string]]::new()
    for ($p = $name; $p -ne $root; $p = [IO.Path]::GetDirectoryName($p)) { $chain.Push($p) }
    Assert-Component $root 'directory'
    while ($chain.Count) {
        $p = $chain.Pop()
        $kind = if ($chain.Count) { 'directory' } else { $entry.kind }
        Assert-Component $p $kind
    }
}

function Get-ManifestTarget([string]$source) {
    if ($source -cnotmatch '\A[A-Za-z]:\\(?:[^<>:"/|?*\\\x00-\x1f]+\\)+manifest\.json\z' -or
        ![string]::Equals([IO.Path]::GetFullPath($source), $source, [StringComparison]::Ordinal)) { throw 'NAME' }
    $stage = [IO.Path]::GetDirectoryName($source)
    if ([IO.Path]::GetFileName($stage) -cnotmatch '\A\.finish-[A-Za-z0-9]{6}\z') { throw 'STAGE' }
    $parentDir = [IO.Path]::GetDirectoryName($stage)
    foreach ($dir in $parentDir, $stage) { Assert-LocalChain @{ path = $dir; kind = 'directory' } }
    Assert-Component $source 'file'
    return [IO.Path]::Combine($parentDir, 'manifest.json')
}

function Move-Manifest([string]$source) {
    $dest = Get-ManifestTarget $source
    try {
        # Two-argument Move, never Move-Item, Copy, Replace, link or an overwrite.
        [IO.File]::Move($source, $dest)
        $result = 'MOVED'
    } catch {
        # ERROR_FILE_EXISTS / ERROR_ALREADY_EXISTS, not sharing or access errors.
        $cause = $_.Exception.GetBaseException()
        if ($cause -isnot [IO.IOException] -or $cause.HResult -notin 0x80070050, 0x800700B7) { throw }
        $result = 'EXISTS'
    }
    Assert-LocalChain @{ path = $dest; kind = 'file' }
    [Console]::Write($result)
}

try {
    $bytes = [Convert]::FromBase64String([Console]::In.ReadToEnd())
    $entries = ConvertFrom-Json -InputObject ([Text.Encoding]::UTF8.GetString($bytes))
    if ($MoveManifest) { Move-Manifest $entries.source; exit 0 }
    $checked = 0
    foreach ($entry in $entries) { Assert-LocalChain $entry; $checked++ }
    if (!$checked) { throw 'EMPTY' }
    [Console]::Write("PROJECT:$checked")
} catch { exit 1 }
