#Requires -Version 7.0

[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [ValidateSet("install", "import", "status")]
    [string]$Command,

    [string]$DotfilesRoot = (Split-Path -Parent $PSScriptRoot),
    [string]$CopilotHome = (Join-Path $HOME ".copilot"),
    [string]$ProjectsRoot = "Q:\"
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$CopilotRepo = Join-Path $DotfilesRoot "copilot"
$ExtensionsDirectoryName = "extensions"
$ExternalSkillsFile = Join-Path $CopilotRepo "external-skills"
$ToolOwnedSkillsFile = Join-Path $CopilotRepo "tool-owned-skills"
$PrivateMcpSource = Join-Path $ProjectsRoot "config/copilot/mcp-config.json"
$PrivateMcpDestination = Join-Path $CopilotHome "mcp-config.json"
$MaxLinkExpansions = 40
$PathComparison = if ($IsWindows) {
    [StringComparison]::OrdinalIgnoreCase
} else {
    [StringComparison]::Ordinal
}
$PathComparer = if ($IsWindows) {
    [StringComparer]::OrdinalIgnoreCase
} else {
    [StringComparer]::Ordinal
}

function Write-Green([string]$Message) {
    Write-Host $Message -ForegroundColor Green
}

function Write-Yellow([string]$Message) {
    Write-Host $Message -ForegroundColor Yellow
}

function Write-Red([string]$Message) {
    Write-Host $Message -ForegroundColor Red
}

function Get-NormalizedPath([string]$Path) {
    return [IO.Path]::GetFullPath($Path).TrimEnd(
        [IO.Path]::DirectorySeparatorChar,
        [IO.Path]::AltDirectorySeparatorChar
    )
}

function Test-PathWithin([string]$Path, [string]$Root) {
    $normalizedPath = Get-NormalizedPath $Path
    $normalizedRoot = Get-NormalizedPath $Root
    return $normalizedPath.Equals($normalizedRoot, $PathComparison) -or
        $normalizedPath.StartsWith(
            $normalizedRoot + [IO.Path]::DirectorySeparatorChar,
            $PathComparison
        )
}

function Get-ExistingItem([string]$Path) {
    return Get-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
}

function Get-LinkTarget([string]$Path) {
    $item = Get-ExistingItem $Path
    if ($null -eq $item -or [string]::IsNullOrEmpty($item.LinkType)) {
        return $null
    }

    $target = @($item.Target)[0]
    if (-not [IO.Path]::IsPathRooted($target)) {
        $target = Join-Path (Split-Path -Parent $Path) $target
    }
    return Get-NormalizedPath $target
}

function Resolve-LinkPath([string]$Path) {
    $resolved = Get-NormalizedPath $Path
    $visitedStates = [Collections.Generic.HashSet[string]]::new($PathComparer)

    for ($pass = 0; $pass -lt $MaxLinkExpansions; $pass++) {
        if (-not $visitedStates.Add($resolved)) {
            throw "Link cycle detected while resolving: $Path"
        }
        $root = [IO.Path]::GetPathRoot($resolved)
        $current = $root
        $changed = $false
        $relative = $resolved.Substring($root.Length)
        $parts = @($relative -split '[\\/]' | Where-Object { $_ })

        foreach ($part in $parts) {
            $candidate = Join-Path $current $part
            $target = Get-LinkTarget $candidate
            if ($null -ne $target) {
                $current = $target
                $changed = $true
            } else {
                $current = $candidate
            }
        }

        $next = Get-NormalizedPath $current
        if (-not $changed) {
            return $next
        }
        if ($visitedStates.Contains($next)) {
            throw "Link cycle detected while resolving: $Path"
        }
        $resolved = $next
    }

    throw "Could not resolve link path after $MaxLinkExpansions expansions: $Path"
}

function Assert-MainCheckout {
    $paths = @(& git -C $DotfilesRoot rev-parse --path-format=absolute --git-dir --git-common-dir)
    if ($LASTEXITCODE -ne 0) {
        throw "Could not identify the Git checkout at $DotfilesRoot"
    }
    $gitDirectory = Resolve-LinkPath $paths[0]
    $commonDirectory = Resolve-LinkPath $paths[1]
    if (-not $gitDirectory.Equals($commonDirectory, $PathComparison)) {
        throw "Refusing to sync from a linked worktree; run sync-copilot in the main checkout."
    }
}

function Remove-EmptyParents([string]$Path, [string]$StopAt) {
    $current = Split-Path -Parent $Path
    $stop = Get-NormalizedPath $StopAt

    while ($current -and -not (Get-NormalizedPath $current).Equals($stop, $PathComparison)) {
        $children = @(Get-ChildItem -LiteralPath $current -Force -ErrorAction SilentlyContinue)
        if ($children.Count -ne 0) {
            break
        }
        Remove-Item -LiteralPath $current
        $current = Split-Path -Parent $current
    }
}

function New-SymbolicLink([string]$Source, [string]$Destination, [switch]$SkipRealDestination) {
    $sourcePath = Get-NormalizedPath $Source
    $item = Get-ExistingItem $Destination

    if ($null -ne $item) {
        $target = Get-LinkTarget $Destination
        if ($null -ne $target) {
            if ($target.Equals($sourcePath, $PathComparison)) {
                return $false
            }
            Remove-Item -LiteralPath $Destination -Force
        } elseif ($SkipRealDestination) {
            Write-Yellow "  skip $Destination (real file or directory, not replacing)"
            return $false
        } else {
            $backup = "$Destination.pre-dotfiles-sync"
            if ($null -ne (Get-ExistingItem $backup)) {
                throw "Cannot back up $Destination because $backup already exists"
            }
            Move-Item -LiteralPath $Destination -Destination $backup
            Write-Yellow "  backed up existing $Destination"
        }
    }

    $parent = Split-Path -Parent $Destination
    New-Item -ItemType Directory -Path $parent -Force | Out-Null
    try {
        New-Item -ItemType SymbolicLink -Path $Destination -Target $sourcePath -ErrorAction Stop | Out-Null
    } catch {
        throw "Could not create symbolic link $Destination -> $sourcePath. Enable Windows Developer Mode or run PowerShell as Administrator. $($_.Exception.Message)"
    }
    return $true
}

function Test-DisabledSkill([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        return $false
    }

    $content = Get-Content -LiteralPath $Path -Raw
    if ($content -notmatch '(?ms)\A---[ \t]*\r?\n(?<frontmatter>.*?)^---[ \t]*\r?$') {
        return $false
    }
    return $Matches.frontmatter -match '(?m)^disabled:[ \t]*true[ \t]*\r?$'
}

function Get-ToolOwnedSkillInstaller([string]$Name) {
    if (-not (Test-Path -LiteralPath $ToolOwnedSkillsFile -PathType Leaf)) {
        return $null
    }
    foreach ($rawLine in Get-Content -LiteralPath $ToolOwnedSkillsFile) {
        $fields = @(($rawLine -replace '#.*$', '').Trim() -split '\s+', 2)
        if ($fields.Count -eq 2 -and $fields[0] -eq $Name) {
            return $fields[1]
        }
    }
    return $null
}

function Get-PortableFiles([string]$Root) {
    $files = [Collections.Generic.List[string]]::new()

    $instructions = Join-Path $Root "copilot-instructions.md"
    if ($null -ne (Get-ExistingItem $instructions)) {
        $files.Add("copilot-instructions.md")
    }

    $agents = Join-Path $Root "agents"
    if (Test-Path -LiteralPath $agents -PathType Container) {
        Get-ChildItem -LiteralPath $agents -Filter "*.agent.md" -Force |
            Where-Object { -not $_.PSIsContainer } |
            ForEach-Object { $files.Add((Join-Path "agents" $_.Name)) }
    }

    $skills = Join-Path $Root "skills"
    if (Test-Path -LiteralPath $skills -PathType Container) {
        Get-ChildItem -LiteralPath $skills -Directory -Force | ForEach-Object {
            $skill = Join-Path $_.FullName "SKILL.md"
            if ($null -ne (Get-ExistingItem $skill)) {
                $files.Add((Join-Path (Join-Path "skills" $_.Name) "SKILL.md"))
            }
        }
    }

    $docs = Join-Path $Root "docs"
    if (Test-Path -LiteralPath $docs -PathType Container) {
        Get-ChildItem -LiteralPath $docs -Force |
            Where-Object { -not $_.PSIsContainer } |
            ForEach-Object { $files.Add((Join-Path "docs" $_.Name)) }
    }

    return @($files | Sort-Object -Unique)
}

function Prune-RemovedLinks([string[]]$ExpectedFiles) {
    $expected = [Collections.Generic.HashSet[string]]::new($PathComparer)
    foreach ($relativePath in $ExpectedFiles) {
        [void]$expected.Add($relativePath)
    }

    foreach ($relativePath in Get-PortableFiles $CopilotHome) {
        if ($expected.Contains($relativePath)) {
            continue
        }

        $destination = Join-Path $CopilotHome $relativePath
        $target = Get-LinkTarget $destination
        if ($null -ne $target -and (Test-PathWithin $target $CopilotRepo)) {
            Remove-Item -LiteralPath $destination -Force
            Remove-EmptyParents $destination $CopilotHome
            Write-Yellow "  removed $($relativePath.Replace('\', '/'))"
        }
    }
}

function Link-TreeIntoExtensionsDirectory(
    [string]$Source,
    [string]$Destination,
    [string]$SafePrefix,
    [string]$Label
) {
    $destinationItem = Get-ExistingItem $Destination
    if ($null -ne $destinationItem -and $null -ne (Get-LinkTarget $Destination)) {
        Remove-Item -LiteralPath $Destination -Force
        $destinationItem = $null
    }
    if ($null -ne $destinationItem -and -not $destinationItem.PSIsContainer) {
        Write-Yellow "  skip $Label (exists, not a directory)"
        return
    }
    New-Item -ItemType Directory -Path $Destination -Force | Out-Null

    $seen = [Collections.Generic.HashSet[string]]::new($PathComparer)
    foreach ($entry in Get-ChildItem -LiteralPath $Source -Force) {
        if ($entry.Name -in @(".git", ".github", ".gitignore", ".gitattributes", "node_modules")) {
            continue
        }
        [void]$seen.Add($entry.Name)
        [void](New-SymbolicLink $entry.FullName (Join-Path $Destination $entry.Name))
    }

    foreach ($entry in Get-ChildItem -LiteralPath $Destination -Force) {
        if ($seen.Contains($entry.Name)) {
            continue
        }
        $target = Get-LinkTarget $entry.FullName
        if ($null -ne $target -and (Test-PathWithin $target $SafePrefix)) {
            Remove-Item -LiteralPath $entry.FullName -Force
            Write-Yellow "  removed $Label/$($entry.Name)"
        }
    }

    Write-Green "  linked $Label ($($seen.Count) entries)"
}

function Remove-UnlistedManagedExtensionDirectories(
    [string]$DestinationRoot,
    [string]$SafePrefix,
    [string[]]$Keep,
    [string]$LabelPrefix
) {
    if (-not (Test-Path -LiteralPath $DestinationRoot -PathType Container)) {
        return
    }

    $kept = [Collections.Generic.HashSet[string]]::new($PathComparer)
    foreach ($name in $Keep) {
        [void]$kept.Add($name)
    }

    foreach ($directory in Get-ChildItem -LiteralPath $DestinationRoot -Directory -Force) {
        if ($null -ne (Get-LinkTarget $directory.FullName) -or $kept.Contains($directory.Name)) {
            continue
        }

        $entries = @(Get-ChildItem -LiteralPath $directory.FullName -Force)
        if ($entries.Count -eq 0) {
            continue
        }

        $safe = $true
        foreach ($entry in $entries) {
            $target = Get-LinkTarget $entry.FullName
            if ($null -eq $target -or -not (Test-PathWithin $target $SafePrefix)) {
                $safe = $false
                break
            }
        }
        if ($safe) {
            Remove-Item -LiteralPath $directory.FullName -Recurse -Force
            Write-Yellow "  removed $LabelPrefix/$($directory.Name)"
        }
    }
}

function Install-Extensions {
    $sourceRoot = Join-Path $CopilotRepo $ExtensionsDirectoryName
    if (-not (Test-Path -LiteralPath $sourceRoot -PathType Container)) {
        return
    }

    $destinationRoot = Join-Path $CopilotHome $ExtensionsDirectoryName
    New-Item -ItemType Directory -Path $destinationRoot -Force | Out-Null
    $kept = [Collections.Generic.List[string]]::new()

    foreach ($source in Get-ChildItem -LiteralPath $sourceRoot -Directory -Force) {
        $kept.Add($source.Name)
        Link-TreeIntoExtensionsDirectory `
            $source.FullName `
            (Join-Path $destinationRoot $source.Name) `
            $CopilotRepo `
            "extensions/$($source.Name)"
    }

    Remove-UnlistedManagedExtensionDirectories $destinationRoot $CopilotRepo @($kept) "extensions"
}

function Expand-HomePath([string]$Path) {
    if ($Path.StartsWith('$PROJECTS/')) {
        return Join-Path $ProjectsRoot $Path.Substring(10)
    }
    if ($Path -eq "~") {
        return $HOME
    }
    if ($Path.StartsWith("~/") -or $Path.StartsWith("~\")) {
        return Join-Path $HOME $Path.Substring(2)
    }
    return $Path
}

# A name already taken by a repo skill or an earlier root is never linked and
# fails the install, so one source can't shadow another. Links into a present
# root are pruned once their skill is removed or disabled, like repo skills.
function Install-ExternalSkills {
    if (-not (Test-Path -LiteralPath $ExternalSkillsFile -PathType Leaf)) {
        return $true
    }
    $destinationRoot = Join-Path $CopilotHome "skills"
    $linked = 0
    $collisions = 0
    $claimed = [Collections.Generic.HashSet[string]]::new($PathComparer)
    $repoSkills = Join-Path $CopilotRepo "skills"
    if (Test-Path -LiteralPath $repoSkills -PathType Container) {
        foreach ($directory in Get-ChildItem -LiteralPath $repoSkills -Directory -Force) {
            if (Test-Path -LiteralPath (Join-Path $directory.FullName "SKILL.md") -PathType Leaf) {
                [void]$claimed.Add($directory.Name)
            }
        }
    }

    foreach ($rawLine in Get-Content -LiteralPath $ExternalSkillsFile) {
        $line = ($rawLine -replace '#.*$', '').Trim()
        if (-not $line) {
            continue
        }

        $root = Expand-HomePath $line
        if (-not (Test-Path -LiteralPath $root -PathType Container)) {
            Write-Yellow "  skip external skills: $line (not checked out)"
            continue
        }

        $expected = [Collections.Generic.HashSet[string]]::new($PathComparer)
        foreach ($directory in Get-ChildItem -LiteralPath $root -Directory -Force) {
            $skill = Join-Path $directory.FullName "SKILL.md"
            if (-not (Test-Path -LiteralPath $skill -PathType Leaf)) {
                continue
            }
            if (-not $claimed.Add($directory.Name)) {
                Write-Red "  conflict: skill $($directory.Name) in $root is already provided by another source; not linked"
                $collisions++
                continue
            }
            if (Test-DisabledSkill $skill) {
                Write-Yellow "  skip $($directory.Name) (disabled: true)"
                continue
            }

            [void]$expected.Add((Get-NormalizedPath $skill))
            $destination = Join-Path (Join-Path $destinationRoot $directory.Name) "SKILL.md"
            if (New-SymbolicLink $skill $destination -SkipRealDestination) {
                Write-Green "  linked skills/$($directory.Name)/SKILL.md -> $root/$($directory.Name)"
                $linked++
            }
        }

        if (-not (Test-Path -LiteralPath $destinationRoot -PathType Container)) {
            continue
        }
        foreach ($directory in Get-ChildItem -LiteralPath $destinationRoot -Directory -Force) {
            $installed = Join-Path $directory.FullName "SKILL.md"
            $target = Get-LinkTarget $installed
            if ($null -eq $target -or -not (Test-PathWithin $target $root) -or $expected.Contains($target)) {
                continue
            }
            Remove-Item -LiteralPath $installed -Force
            Remove-EmptyParents $installed $CopilotHome
            Write-Yellow "  removed skills/$($directory.Name)/SKILL.md"
        }
    }

    if ($linked -gt 0) {
        Write-Host "External skills: $linked linked"
    }
    return $collisions -eq 0
}

function Configure-Blackbird {
    & (Join-Path $DotfilesRoot "script\configure-blackbird.ps1") off `
        -DotfilesRoot $DotfilesRoot `
        -CopilotHome $CopilotHome
}

function Get-PrivateMcpStatus {
    if (-not (Test-Path -LiteralPath $PrivateMcpSource -PathType Leaf)) {
        return "unavailable"
    }

    $destination = Get-ExistingItem $PrivateMcpDestination
    if ($null -eq $destination) {
        return "missing"
    }

    if ($null -ne (Get-LinkTarget $PrivateMcpDestination)) {
        $actual = Resolve-LinkPath $PrivateMcpDestination
        $expected = Resolve-LinkPath $PrivateMcpSource
        if ($actual.Equals($expected, $PathComparison)) {
            return "linked"
        }
        return "wrong-link"
    }

    if (-not $destination.PSIsContainer) {
        $sourceHash = (Get-FileHash -LiteralPath $PrivateMcpSource -Algorithm SHA256).Hash
        $destinationHash = (Get-FileHash -LiteralPath $PrivateMcpDestination -Algorithm SHA256).Hash
        if ($sourceHash -eq $destinationHash) {
            return "not-linked"
        }
    }

    return "divergent"
}

function Install-PrivateMcpConfig {
    $status = Get-PrivateMcpStatus
    switch ($status) {
        "unavailable" {
            Write-Yellow "  private MCP unavailable: $PrivateMcpSource"
            return $true
        }
        "linked" {
            Write-Green "  private MCP linked"
            return $true
        }
        "divergent" {
            Write-Red "  private MCP conflict: $PrivateMcpDestination differs; left untouched"
            return $false
        }
        { $_ -in @("missing", "not-linked", "wrong-link") } {
            if ($null -ne (Get-ExistingItem $PrivateMcpDestination)) {
                Remove-Item -LiteralPath $PrivateMcpDestination -Force
            }
            [void](New-SymbolicLink $PrivateMcpSource $PrivateMcpDestination)
            Write-Green "  linked mcp-config.json -> $PrivateMcpSource"
            return $true
        }
    }
}

function Install-CopilotConfig {
    Assert-MainCheckout
    Write-Host "Installing copilot config: $CopilotRepo -> $CopilotHome"
    New-Item -ItemType Directory -Path $CopilotHome -Force | Out-Null
    $installed = [Collections.Generic.List[string]]::new()
    $skipped = [Collections.Generic.List[string]]::new()

    foreach ($relativePath in Get-PortableFiles $CopilotRepo) {
        $source = Join-Path $CopilotRepo $relativePath
        if ($relativePath -like "skills\*\SKILL.md" -and (Test-DisabledSkill $source)) {
            $skipped.Add($relativePath)
            continue
        }

        $installed.Add($relativePath)
        $destination = Join-Path $CopilotHome $relativePath
        if (New-SymbolicLink $source $destination) {
            Write-Green "  linked $($relativePath.Replace('\', '/'))"
        }
    }

    Prune-RemovedLinks @($installed)
    Install-Extensions
    $externalSkillsInstalled = Install-ExternalSkills
    Configure-Blackbird
    $privateMcpInstalled = Install-PrivateMcpConfig

    if ($skipped.Count -gt 0) {
        Write-Host
        Write-Yellow "Skipped (disabled: true):"
        foreach ($relativePath in $skipped) {
            Write-Yellow "  $($relativePath.Replace('\', '/'))"
        }
    }

    if (-not $externalSkillsInstalled) {
        Write-Red "Copilot install incomplete: rename the conflicting external skill and re-run."
    }
    if (-not $privateMcpInstalled) {
        Write-Red "Copilot install incomplete: resolve the private MCP conflict and re-run."
    }
    if (-not ($externalSkillsInstalled -and $privateMcpInstalled)) {
        throw "Copilot install incomplete."
    }
}

function Import-CopilotConfig {
    Assert-MainCheckout
    Write-Host "Importing copilot config: $CopilotHome -> $CopilotRepo"
    foreach ($relativePath in Get-PortableFiles $CopilotHome) {
        $parts = $relativePath -split '[\\/]'
        if ($parts.Count -eq 3 -and $parts[0] -eq "skills" -and $parts[2] -eq "SKILL.md") {
            $installer = Get-ToolOwnedSkillInstaller $parts[1]
            if ($installer) {
                Write-Yellow "  skip $($parts -join '/') (installed by $installer)"
                continue
            }
        }

        $source = Join-Path $CopilotHome $relativePath
        $destination = Join-Path $CopilotRepo $relativePath
        $realSource = Resolve-LinkPath $source
        if ($relativePath -eq "copilot-instructions.md" -and
            (Test-PathWithin $realSource (Join-Path $CopilotHome ".dotfiles"))) {
            Write-Yellow "  skip copilot-instructions.md (generated by configure-blackbird)"
            continue
        }

        if (-not (Test-PathWithin $realSource $CopilotHome)) {
            if (Test-PathWithin $realSource $CopilotRepo) {
                Write-Yellow "  skip $($relativePath.Replace('\', '/')) (already linked)"
            } else {
                Write-Yellow "  skip $($relativePath.Replace('\', '/')) (external source: $realSource)"
            }
            continue
        }

        New-Item -ItemType Directory -Path (Split-Path -Parent $destination) -Force | Out-Null
        Copy-Item -LiteralPath $source -Destination $destination -Force
        $suffix = "$PID-$([Guid]::NewGuid().ToString('N'))"
        $temporaryLink = "$source.dotfiles-link-$suffix"
        $temporaryOriginal = "$source.dotfiles-original-$suffix"
        try {
            [void](New-SymbolicLink $destination $temporaryLink)
            Move-Item -LiteralPath $source -Destination $temporaryOriginal
            try {
                Move-Item -LiteralPath $temporaryLink -Destination $source
            } catch {
                Move-Item -LiteralPath $temporaryOriginal -Destination $source
                throw
            }
            Remove-Item -LiteralPath $temporaryOriginal -Force
        } finally {
            if ($null -ne (Get-ExistingItem $temporaryLink)) {
                Remove-Item -LiteralPath $temporaryLink -Force
            }
        }
        Write-Green "  imported $($relativePath.Replace('\', '/'))"
    }
}

function Get-CopilotConfigStatus {
    $status = Get-PrivateMcpStatus
    switch ($status) {
        "unavailable" {
            Write-Yellow "private MCP: unavailable ($PrivateMcpSource)"
        }
        "linked" {
            Write-Green "private MCP: linked"
        }
        "missing" {
            Write-Red "private MCP: missing destination"
            return $false
        }
        "divergent" {
            Write-Red "private MCP: divergent destination"
            return $false
        }
        "not-linked" {
            Write-Red "private MCP: destination matches but is not linked"
            return $false
        }
        "wrong-link" {
            Write-Red "private MCP: linked to the wrong source"
            return $false
        }
    }
    return $true
}

if (-not $Command) {
    throw "Usage: script\sync-copilot.ps1 {install|import|status}"
}

switch ($Command) {
    "install" { Install-CopilotConfig }
    "import" { Import-CopilotConfig }
    "status" {
        if (-not (Get-CopilotConfigStatus)) {
            exit 1
        }
    }
}
