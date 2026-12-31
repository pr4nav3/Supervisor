# Uses an app the way a screen reader does: its controls by name, through UI Automation. The
# published build has no automation hook, and WebView2 ignores a debugging port on the runner.
#   ui.ps1 PID tree
#   ui.ps1 PID press NAME        the last control of that name (a dialog's comes after the page's)
#   ui.ps1 PID click NAME        with the mouse, as a hand would
#   ui.ps1 PID type NAME TEXT
#   ui.ps1 PID after TEXT NAME   presses the first control of that name below that text
param([int]$Id, [string]$Verb, [string]$Name, [string]$Text)
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Windows.Forms, System.Drawing
$A = [Windows.Automation.AutomationElement]
$S = [Windows.Automation.TreeScope]
$mine = New-Object Windows.Automation.PropertyCondition($A::ProcessIdProperty, $Id)
$all = [Windows.Automation.Condition]::TrueCondition
$found = foreach ($window in $A::RootElement.FindAll($S::Children, $mine)) { $window.FindAll($S::Descendants, $all) }
function Get-Pattern($element, $pattern) { $got = $null; if ($element.TryGetCurrentPattern($pattern::Pattern, [ref]$got)) { $got } }
if ($Verb -eq "tree") {
  foreach ($e in $found) {
    $c = $e.Current; $more = ""
    $t = Get-Pattern $e ([Windows.Automation.TogglePattern]); if ($t) { $more += " [" + $t.Current.ToggleState + "]" }
    $v = Get-Pattern $e ([Windows.Automation.ValuePattern]); if ($v -and $v.Current.Value) { $more += " = " + $v.Current.Value }
    if (-not $c.IsEnabled) { $more += " (disabled)" }
    if ($c.Name -or $more) { $c.ControlType.ProgrammaticName.Replace("ControlType.", "") + ": " + $c.Name + $more }
  }
  exit 0
}
$control = "Button", "Edit", "CheckBox", "ComboBox", "RadioButton", "MenuItem", "ListItem"
if ($Verb -eq "after") {
  $from = -1; for ($i = 0; $i -lt $found.Count; $i++) { if ($found[$i].Current.Name -eq $Name) { $from = $i; break } }
  if ($from -lt 0) { Write-Output "no text '$Name'"; exit 3 }
  $found = $found[$from..($found.Count - 1)] | Where-Object { $_.Current.Name -eq $Text -and $control -contains $_.Current.ControlType.ProgrammaticName.Replace("ControlType.", "") } | Select-Object -First 1
  $Name = $Text; $Verb = "press"
}
$named = @($found | Where-Object { $_.Current.Name -eq $Name -and $control -contains $_.Current.ControlType.ProgrammaticName.Replace("ControlType.", "") })
if (-not $named) { Write-Output "no control named '$Name'"; exit 3 }
$e = $named[-1]
if ($Verb -eq "press") {
  $p = Get-Pattern $e ([Windows.Automation.InvokePattern])
  if ($p) { $p.Invoke(); "invoked"; exit 0 }
  $p = Get-Pattern $e ([Windows.Automation.TogglePattern])
  if ($p) { $p.Toggle(); "toggled to " + $p.Current.ToggleState; exit 0 }
  # A button that opens a dialog says so, and is offered as something to expand.
  $p = Get-Pattern $e ([Windows.Automation.ExpandCollapsePattern])
  if ($p) { $p.Expand(); "expanded"; exit 0 }
  Write-Output ("cannot press a " + $e.Current.ControlType.ProgrammaticName); exit 4
}
$e.SetFocus(); Start-Sleep -Milliseconds 300
if ($Verb -eq "click") {
  Add-Type -Namespace Win -Name Mouse -MemberDefinition '[DllImport("user32.dll")] public static extern void mouse_event(uint flags, uint x, uint y, uint data, UIntPtr extra);'
  $p = $e.GetClickablePoint(); [Windows.Forms.Cursor]::Position = New-Object Drawing.Point([int]$p.X, [int]$p.Y); Start-Sleep -Milliseconds 200
  [Win.Mouse]::mouse_event(2, 0, 0, 0, [UIntPtr]::Zero); Start-Sleep -Milliseconds 60; [Win.Mouse]::mouse_event(4, 0, 0, 0, [UIntPtr]::Zero); "clicked at $p"; exit 0
}
if ($Verb -eq "type") {
  $p = Get-Pattern $e ([Windows.Automation.ValuePattern]); $p.SetValue($Text); "now '" + $p.Current.Value + "'"; exit 0
}
exit 5
