# Claude Code statusLine command. Keep only subscription limit fields on disk.
$ErrorActionPreference = 'Stop'
$payload = [Console]::In.ReadToEnd() | ConvertFrom-Json
$limits = @{}
$parts = @('Claude')
foreach ($key in @('five_hour', 'seven_day')) {
    $window = $payload.rate_limits.$key
    if ($null -ne $window.used_percentage) {
        $limits[$key] = @{used_percentage = $window.used_percentage; resets_at = $window.resets_at}
        $parts += "${key}: $($window.used_percentage)% used"
    }
}
$dir = Join-Path $env:LOCALAPPDATA 'CodexUsage'
$dest = Join-Path $dir 'claude-usage.json'
$tmp = Join-Path $dir ([Guid]::NewGuid().ToString() + '.tmp')
try {
    [IO.File]::WriteAllText($tmp, (ConvertTo-Json -InputObject $limits -Compress))
    if ([IO.File]::Exists($dest)) {
        [IO.File]::Replace($tmp, $dest, [NullString]::Value)
    } else {
        [IO.File]::Move($tmp, $dest)
    }
} finally {
    [IO.File]::Delete($tmp)
}
$parts -join ' | '
