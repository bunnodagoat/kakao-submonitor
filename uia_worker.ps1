$ErrorActionPreference = "Stop"

# Ensure UTF-8 (no BOM) over stdin/stdout so Korean text is never garbled by CP949
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[Console]::InputEncoding = $utf8NoBom
[Console]::OutputEncoding = $utf8NoBom
$OutputEncoding = $utf8NoBom

Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

function Write-JsonLine {
    param([Parameter(Mandatory=$true)]$Object)
    $json = $Object | ConvertTo-Json -Compress -Depth 6
    [Console]::Out.WriteLine($json)
    [Console]::Out.Flush()
}

function Safe-Int {
    param($Value)
    try {
        if ($null -eq $Value -or [double]::IsNaN($Value) -or [double]::IsInfinity($Value)) {
            return 0
        }
        return [int][Math]::Round([double]$Value)
    } catch {
        return 0
    }
}

Write-JsonLine @{ ready = $true }

while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line) {
        break
    }
    if ([string]::IsNullOrWhiteSpace($line)) {
        continue
    }

    try {
        $req = $line | ConvertFrom-Json
        if ($req.cmd -eq "quit") {
            break
        }
        $hwndVal = [long]$req.hwnd
        $maxItems = 120
        if ($null -ne $req.max_items -and [int]$req.max_items -gt 0) {
            $maxItems = [int]$req.max_items
        }
        if ($hwndVal -eq 0) {
            Write-JsonLine @{ ok = $false; total = 0; items = @(); error = "Invalid HWND" }
            continue
        }

        $root = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$hwndVal)
        if ($null -eq $root) {
            Write-JsonLine @{ ok = $false; total = 0; items = @(); error = "Element not found" }
            continue
        }

        $all = $root.FindAll(
            [System.Windows.Automation.TreeScope]::Descendants,
            [System.Windows.Automation.Condition]::TrueCondition
        )
        $targets = New-Object System.Collections.Generic.List[System.Windows.Automation.AutomationElement]
        if ($all.Count -eq 0) {
            # Include the root element itself when querying a leaf control or restricted desktop tree
            $targets.Add($root)
        } else {
            $startIdx = 0
            if ($all.Count -gt $maxItems) {
                $startIdx = $all.Count - $maxItems
            }
            for ($i = $startIdx; $i -lt $all.Count; $i++) {
                $targets.Add($all.Item($i))
            }
        }
        $total = $targets.Count

        $items = @()
        foreach ($el in $targets) {
            $name = ""
            $val = ""
            $txt = ""
            $ctype = ""
            $rx = 0; $ry = 0; $rw = 0; $rh = 0

            try {
                $cur = $el.Current
                $name = [string]($cur.Name)
                $ctype = [string]($cur.ControlType.ProgrammaticName)
                $rect = $cur.BoundingRectangle
                $rx = Safe-Int $rect.X
                $ry = Safe-Int $rect.Y
                $rw = Safe-Int $rect.Width
                $rh = Safe-Int $rect.Height
            } catch {}

            try {
                $vp = $null
                if ($el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$vp) -and $null -ne $vp) {
                    $val = [string]($vp.Current.Value)
                }
            } catch {}

            try {
                $tp = $null
                if ($el.TryGetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern, [ref]$tp) -and $null -ne $tp) {
                    $docText = [string]($tp.DocumentRange.GetText(2000))
                    $txt = $docText
                }
            } catch {}

            if (-not [string]::IsNullOrWhiteSpace($name) -or -not [string]::IsNullOrWhiteSpace($val) -or -not [string]::IsNullOrWhiteSpace($txt)) {
                $items += @{
                    control_type = $ctype
                    name = $name
                    value = $val
                    text = $txt
                    x = $rx
                    y = $ry
                    w = $rw
                    h = $rh
                }
            }
        }

        Write-JsonLine @{
            ok = $true
            total = $total
            items = $items
            error = ""
        }
    } catch {
        $errMsg = $_.Exception.Message
        if ($null -ne $_.Exception.InnerException) {
            $errMsg = "$errMsg | $($_.Exception.InnerException.Message)"
        }
        Write-JsonLine @{ ok = $false; total = 0; items = @(); error = $errMsg }
    }
}
