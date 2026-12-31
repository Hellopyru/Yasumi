#!/usr/bin/env pwsh
<#
.SYNOPSIS
  Sends an iMessage/SMS through Messages.app on macOS.

.DESCRIPTION
  The PowerShell half of the AI bridge. Normally invoked by ai_bridge.py,
  which passes the values through the AI_BRIDGE_PHONE / AI_BRIDGE_MESSAGE
  environment variables (pwsh -File treats any argument starting with "-"
  as a parameter name, so env vars are the safe channel for arbitrary
  message text). It also works standalone:

    pwsh -File ./AI-Bridge.ps1 -PhoneNumber '+15551234567' -Message 'hello' -DryRun

.NOTES
  Real sends go out instantly through Messages.app — there is no draft
  step. Use -DryRun to see what would happen without sending.
#>
param(
    [string]$PhoneNumber = $env:AI_BRIDGE_PHONE,
    [string]$Message     = $env:AI_BRIDGE_MESSAGE,
    [switch]$DryRun
)

# plain stderr + explicit exit code; Write-Error under an ErrorActionPreference
# of Stop would terminate before reaching the intended exit code
function Fail([string]$Reason, [int]$Code) {
    [Console]::Error.WriteLine($Reason)
    exit $Code
}

if ([string]::IsNullOrWhiteSpace($PhoneNumber)) {
    Fail 'No phone number given (use -PhoneNumber or AI_BRIDGE_PHONE).' 2
}
if ([string]::IsNullOrWhiteSpace($Message)) {
    Fail 'No message given (use -Message or AI_BRIDGE_MESSAGE).' 2
}
if ($PhoneNumber -notmatch '^\+?[0-9][0-9\s\-().]{4,18}[0-9]$') {
    Fail "That doesn't look like a phone number: $PhoneNumber" 2
}
if (-not $IsMacOS) {
    Fail 'This bridge sends through Messages.app and only runs on macOS.' 2
}

# Escape a value for use inside an AppleScript double-quoted string literal.
# Backslash first, then quotes; raw line breaks are not legal in AppleScript
# string literals, so fold them to \n escapes.
function ConvertTo-AppleScriptLiteral([string]$s) {
    return $s.Replace('\', '\\').
              Replace('"', '\"').
              Replace("`r`n", '\n').
              Replace("`n", '\n').
              Replace("`r", '\n')
}

$phoneLit = ConvertTo-AppleScriptLiteral $PhoneNumber
$msgLit   = ConvertTo-AppleScriptLiteral $Message

$osa = @"
tell application "Messages"
  set svc to 1st service whose service type = iMessage
  send "$msgLit" to buddy "$phoneLit" of svc
end tell
"@

if ($DryRun) {
    Write-Output "[dry-run] would send `"$Message`" to $PhoneNumber via Messages.app"
    exit 0
}

$out = & osascript -e $osa 2>&1
if ($LASTEXITCODE -ne 0) {
    Fail "Messages.app refused the send: $out" 1
}
Write-Output "Sent `"$Message`" to $PhoneNumber."
