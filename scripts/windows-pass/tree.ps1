# TESTING BRANCH ONLY. What UI Automation sees in a window, without going into the page.   tree.ps1 HWND
if ($env:RUNNER_ENVIRONMENT -ne "github-hosted") { exit 1 }
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$A = [System.Windows.Automation.AutomationElement]
$root = $A::FromHandle([IntPtr][int64]$args[0])
function Get-Words($e) {
  $c = $e.Current; $v = ""
  try { $v = $e.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value } catch {}
  "{0} id='{1}' class='{2}' name='{3}' value='{4}' focus={5} off={6}" -f $c.ControlType.ProgrammaticName.Replace("ControlType.", ""), $c.AutomationId, $c.ClassName, $c.Name, $v, $c.HasKeyboardFocus, $c.IsOffscreen
}
$script:n = 0
function Show-Tree($e, $deep) {
  if ($script:n -gt 400 -or $deep -gt 14) { return }
  $script:n++
  ("  " * $deep) + (Get-Words $e)
  if ($e.Current.ControlType.ProgrammaticName -eq "ControlType.Document") { return }
  $w = [System.Windows.Automation.TreeWalker]::ControlViewWalker
  $c = $w.GetFirstChild($e)
  while ($c) { Show-Tree $c ($deep + 1); $c = $w.GetNextSibling($c) }
}
Show-Tree $root 0
"---- every Edit, in the order FindAll gives them"
$edit = New-Object System.Windows.Automation.PropertyCondition($A::ControlTypeProperty, [System.Windows.Automation.ControlType]::Edit)
foreach ($e in $root.FindAll("Descendants", $edit)) {
  Get-Words $e
  $p = $e; $line = @()
  for ($i = 0; $i -lt 32 -and $p; $i++) { $p = [System.Windows.Automation.TreeWalker]::ControlViewWalker.GetParent($p); if ($p) { $line += $p.Current.ControlType.ProgrammaticName.Replace("ControlType.", "") + "#" + $p.Current.AutomationId } }
  "    under: " + ($line -join " < ")
}
