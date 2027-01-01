# Each file named must carry a signature Windows itself accepts, in
# Solecraft AB's name and with a timestamp: without one it would stop being
# valid when the certificate does, a few days later. Run by
# tools/win_sign.py and by release.yml on the installed uninstaller.
$bad = 0
foreach ($f in $args) {
  $s = Get-AuthenticodeSignature -LiteralPath $f
  $who = if ($s.SignerCertificate) { $s.SignerCertificate.Subject } else { "nobody" }
  $why = @()
  if ($s.Status -ne "Valid") { $why += "$($s.Status): $($s.StatusMessage)" }
  if ($who -notmatch '(^|, )O=Solecraft AB(,|$)') { $why += "signed by $who" }
  if (-not $s.TimeStamperCertificate) { $why += "no timestamp" }
  if ($why) { Write-Output "::error::$f - $($why -join '; ')"; $bad++ }
  else { Write-Output "$f - valid, $who, timestamped" }
}
if (-not $args) { Write-Output "::error::no file named"; $bad++ }
exit [int]($bad -gt 0)
