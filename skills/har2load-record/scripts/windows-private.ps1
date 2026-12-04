# Internal companion to windows-private.cjs. Only -MoveManifest mutates a name.
param([switch]$MoveManifest)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$systemSid = 'S-1-5-18'
$adminSid = 'S-1-5-32-544'
$installerSid = 'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464'
$currentSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$trusted = @($currentSid, $systemSid, $adminSid)

function Assert-StandardAllow($ace) {
    if ($ace -isnot [Security.AccessControl.CommonAce] -or $ace.AceType -ne 'AccessAllowed' -or
        $ace.IsCallback -or (([int]$ace.AceFlags -band (-bnot 31)) -ne 0)) { throw 'ACL' }
}

function Assert-AncestorGrant($ace, $volumeRoot) {
    if ([int]$ace.AceFlags -band [int][Security.AccessControl.AceFlags]::InheritOnly) { return }
    # Read, traverse, synchronize, read-control, GENERIC_READ / GENERIC_EXECUTE.
    # At the volume root alone allow adding a sibling directory, not deleting
    # a child or setting attributes/ACLs. Every selected child must already exist.
    $readOnly = [int]0xA01200A9
    if ($volumeRoot) { $readOnly = $readOnly -bor 4 }
    if ($ace.AccessMask -band (-bnot $readOnly)) { throw 'ACL' }
}

function Assert-PrivateDescriptor($sd, $role) {
    $leaf = $role -in 'file', 'directory'
    $owners = if ($leaf) { $currentSid } else { $trusted + $installerSid }
    if ($owners -notcontains $sd.Owner.Value -or !$sd.DiscretionaryAcl.Count -or
        !($sd.ControlFlags -band [Security.AccessControl.ControlFlags]::DiscretionaryAclPresent)) { throw 'ACL' }
    $propagates = $false
    foreach ($ace in $sd.DiscretionaryAcl) {
        Assert-StandardAllow $ace
        if ($trusted -contains $ace.SecurityIdentifier.Value) {
            # OI+CI without NO_PROPAGATE: no fallback to the token default DACL.
            if (([int]$ace.AceFlags -band 7) -eq 3 -and $ace.AccessMask -ne 0) { $propagates = $true }
        } elseif ($leaf) { throw 'ACL' }
        elseif ($ace.SecurityIdentifier.Value -ne $installerSid) { Assert-AncestorGrant $ace ($role -eq 'volume') }
    }
    if ($role -eq 'directory' -and !$propagates) { throw 'ACL' }
}

function Assert-Component($name, $role) {
    $flags = [IO.File]::GetAttributes($name)
    if ($flags -band ([IO.FileAttributes]::ReparsePoint -bor [IO.FileAttributes]::Device)) { throw 'TYPE' }
    $isDir = [bool]($flags -band [IO.FileAttributes]::Directory)
    if ($isDir -ne ($role -ne 'file')) { throw 'TYPE' }
    $sections = [Security.AccessControl.AccessControlSections]'Access, Owner'
    $acl = if ($isDir) { [IO.Directory]::GetAccessControl($name, $sections) }
           else { [IO.File]::GetAccessControl($name, $sections) }
    $raw = [Security.AccessControl.RawSecurityDescriptor]::new($acl.GetSecurityDescriptorBinaryForm(), 0)
    Assert-PrivateDescriptor $raw $role
}

function Assert-LocalChain($entry) {
    $name = $entry.path
    $root = [IO.Path]::GetPathRoot($name)
    # Deliberately bounded: no network drives, SUBST aliases or other volumes.
    if ($root -ne [IO.Path]::GetPathRoot([Environment]::SystemDirectory) -or $name -eq $root -or
        $entry.kind -cnotin 'file', 'directory') { throw 'VOLUME' }
    $drive = [IO.DriveInfo]::new($root)
    if ($drive.DriveType -ne 'Fixed' -or $drive.DriveFormat -ne 'NTFS') { throw 'VOLUME' }
    $chain = [Collections.Generic.Stack[string]]::new()
    for ($p = $name; $p -ne $root; $p = [IO.Path]::GetDirectoryName($p)) { $chain.Push($p) }
    Assert-Component $root 'volume'
    while ($chain.Count) {
        $p = $chain.Pop()
        $role = if ($chain.Count) { 'ancestor' } else { $entry.kind }
        Assert-Component $p $role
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

if ($MyInvocation.InvocationName -ne '.') {
    try {
        $bytes = [Convert]::FromBase64String([Console]::In.ReadToEnd())
        $entries = ConvertFrom-Json -InputObject ([Text.Encoding]::UTF8.GetString($bytes))
        if ($MoveManifest) { Move-Manifest $entries.source; exit 0 }
        $checked = 0
        foreach ($entry in $entries) { Assert-LocalChain $entry; $checked++ }
        if (!$checked) { throw 'EMPTY' }
        [Console]::Write("PRIVATE:$checked")
    } catch { exit 1 }
}
