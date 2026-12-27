# Read explicitly selected, small UTF-8 receipts in PowerShell 7.
# Keep each source and its result together, including any failure.
[CmdletBinding()]
param(
    [Parameter(Mandatory, Position = 0)]
    [string[]] $Path
)

$utf8 = [System.Text.UTF8Encoding]::new($false, $true)
$failed = 0
foreach ($name in $Path) {
    try {
        $file = [IO.Path]::GetFullPath($name, $PWD.ProviderPath)
        $content = $utf8.GetString([IO.File]::ReadAllBytes($file))
        if ($content.StartsWith([char]0xFEFF)) { $content = $content.Substring(1) }
        $row = [ordered]@{ file = $name; ok = $true; text = $content }
    }
    catch [IO.IOException], [UnauthorizedAccessException], [ArgumentException], [NotSupportedException] {
        $failed++
        $row = [ordered]@{ file = $name; ok = $false; error = $_.Exception.GetBaseException().GetType().Name }
    }
    $row | ConvertTo-Json -Compress
}
if ($failed) { throw "$failed file(s) could not be read as UTF-8." }
