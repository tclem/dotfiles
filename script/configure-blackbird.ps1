#Requires -Version 7.0

[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [ValidateSet("on", "off", "status")]
    [string]$Command = "off",

    [string]$DotfilesRoot = (Split-Path -Parent $PSScriptRoot),
    [string]$CopilotHome = (Join-Path $HOME ".copilot")
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$sourceInstructions = Join-Path $DotfilesRoot "copilot\copilot-instructions.md"
$blackbirdInstructionsSource = Join-Path $DotfilesRoot "copilot\blackbird.md"
$generatedDirectory = Join-Path $CopilotHome ".dotfiles"
$onInstructions = Join-Path $generatedDirectory "copilot-instructions.blackbird.md"
$liveInstructions = Join-Path $CopilotHome "copilot-instructions.md"
$skillsRoot = Join-Path $CopilotHome "skills"
$blackbirdSkill = Join-Path $skillsRoot "blackbird"
$filesetSkill = Join-Path $skillsRoot "blackbird-fileset"

function Get-NormalizedPath([string]$Path) {
    return [IO.Path]::GetFullPath($Path).TrimEnd(
        [IO.Path]::DirectorySeparatorChar,
        [IO.Path]::AltDirectorySeparatorChar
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

function Get-ManagedInstructionsTarget {
    $item = Get-ExistingItem $liveInstructions
    if ($null -eq $item) {
        return $null
    }

    $currentTarget = Get-LinkTarget $liveInstructions
    if ($null -eq $currentTarget) {
        throw "Refusing to replace real file: $liveInstructions"
    }

    # Any generated file is managed, including ones from retired modes.
    $isGenerated = (Split-Path -Parent $currentTarget) -eq (Get-NormalizedPath $generatedDirectory) -and
        (Split-Path -Leaf $currentTarget) -like "copilot-instructions.*.md"
    if ($currentTarget -ne (Get-NormalizedPath $sourceInstructions) -and -not $isGenerated) {
        throw "Refusing to replace unexpected link: $liveInstructions -> $currentTarget"
    }
    return $currentTarget
}

function Set-InstructionsLink([string]$Target) {
    $targetPath = Get-NormalizedPath $Target
    $currentTarget = Get-ManagedInstructionsTarget
    if ($currentTarget -eq $targetPath) {
        return
    }
    if ($null -ne $currentTarget) {
        Remove-Item -LiteralPath $liveInstructions -Force
    }

    New-Item -ItemType Directory -Path $CopilotHome -Force | Out-Null
    New-Item -ItemType SymbolicLink -Path $liveInstructions -Target $targetPath -ErrorAction Stop | Out-Null
}

function Write-OnInstructions {
    if (-not (Test-Path -LiteralPath $blackbirdInstructionsSource -PathType Leaf)) {
        throw "Blackbird instructions not found: $blackbirdInstructionsSource"
    }

    $content = Get-Content -LiteralPath $sourceInstructions -Raw
    $section = [regex]::new('(?ms)^## Source-Code Search\r?\n.*?(?=^## |\z)')
    $sections = $section.Matches($content)
    if ($sections.Count -ne 1) {
        throw "Expected exactly one Source-Code Search section in $sourceInstructions"
    }

    $newline = [Environment]::NewLine
    $match = $sections[0]
    $before = $content.Substring(0, $match.Index + $match.Length)
    if (-not $before.EndsWith("$newline$newline")) {
        $before = $before.TrimEnd([char[]]"`r`n") + $newline + $newline
    }
    $insert = (Get-Content -LiteralPath $blackbirdInstructionsSource -Raw).TrimEnd([char[]]"`r`n") +
        $newline + $newline

    New-Item -ItemType Directory -Path $generatedDirectory -Force | Out-Null
    $temporary = "$onInstructions.$PID.tmp"
    try {
        [IO.File]::WriteAllText(
            $temporary,
            $before + $insert + $content.Substring($match.Index + $match.Length),
            [Text.UTF8Encoding]::new($false)
        )
        Move-Item -LiteralPath $temporary -Destination $onInstructions -Force
    } finally {
        Remove-Item -LiteralPath $temporary -Force -ErrorAction SilentlyContinue
    }
}

function Remove-Skill([string]$Path) {
    $item = Get-ExistingItem $Path
    if ($null -eq $item) {
        return
    }

    if ([string]::IsNullOrEmpty($item.LinkType)) {
        Remove-Item -LiteralPath $Path -Recurse -Force
    } else {
        Remove-Item -LiteralPath $Path -Force
    }
}

function Install-BlackbirdSkills {
    if ($null -eq (Get-Command gh -ErrorAction SilentlyContinue)) {
        throw "gh is required but was not found in PATH"
    }

    & gh blackbird skills install --dir $skillsRoot
    if ($LASTEXITCODE -ne 0) {
        throw "gh blackbird skills install failed"
    }
}

function Remove-GeneratedInstructions([string]$Keep = "") {
    if (Test-Path -LiteralPath $generatedDirectory -PathType Container) {
        foreach ($item in Get-ChildItem -LiteralPath $generatedDirectory -Filter "copilot-instructions.*.md" -Force) {
            if ($item.FullName -ne $Keep) {
                Remove-Item -LiteralPath $item.FullName -Force
            }
        }
    }

    if ((Test-Path -LiteralPath $generatedDirectory -PathType Container) -and
        @(Get-ChildItem -LiteralPath $generatedDirectory -Force).Count -eq 0) {
        Remove-Item -LiteralPath $generatedDirectory
    }
}

function Get-InstructionsMode {
    $item = Get-ExistingItem $liveInstructions
    if ($null -eq $item) {
        return "missing"
    }

    $target = Get-LinkTarget $liveInstructions
    if ($null -eq $target) {
        return "real-file"
    }
    if ($target -eq (Get-NormalizedPath $sourceInstructions)) {
        return "off"
    }
    if ($target -eq (Get-NormalizedPath $onInstructions)) {
        if (Test-Path -LiteralPath $onInstructions -PathType Leaf) {
            return "on"
        }
        return "broken-on"
    }
    return "other-link"
}

function Show-Status {
    $instructions = Get-InstructionsMode
    $blackbird = Test-Path -LiteralPath (Join-Path $blackbirdSkill "SKILL.md") -PathType Leaf
    $fileset = Test-Path -LiteralPath (Join-Path $filesetSkill "SKILL.md") -PathType Leaf

    if ($instructions -eq "on" -and $blackbird -and $fileset) {
        Write-Host "Blackbird: on"
        return
    }
    if ($instructions -eq "off" -and -not $blackbird -and -not $fileset) {
        Write-Host "Blackbird: off"
        return
    }

    Write-Host "Blackbird: inconsistent (instructions=$instructions; blackbird=$blackbird; blackbird-fileset=$fileset)"
    exit 1
}

if (-not (Test-Path -LiteralPath $sourceInstructions -PathType Leaf)) {
    throw "Copilot instructions not found: $sourceInstructions"
}

switch ($Command) {
    "on" {
        [void](Get-ManagedInstructionsTarget)
        Write-OnInstructions
        Install-BlackbirdSkills
        Set-InstructionsLink $onInstructions
        Remove-GeneratedInstructions (Get-NormalizedPath $onInstructions)
        Write-Host "Blackbird: on"
    }
    "off" {
        [void](Get-ManagedInstructionsTarget)
        Remove-Skill $blackbirdSkill
        Remove-Skill $filesetSkill
        Set-InstructionsLink $sourceInstructions
        Remove-GeneratedInstructions
        Write-Host "Blackbird: off"
    }
    "status" {
        Show-Status
    }
}
