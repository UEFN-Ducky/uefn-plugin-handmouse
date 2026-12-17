"""UI Automation through Windows' own .NET UIAutomationClient, run in PowerShell: nothing to install.

Arguments travel as JSON in an environment variable, never inside the script text, so a window
or element name can't inject code. Password fields are listed by role only: their value is
never read, and nothing under them is walked.
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
from difflib import SequenceMatcher

# ponytail: one PowerShell per call (~0.5 s start); keep a resident process if that becomes the bottleneck
_PS_COMMON = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
Add-Type -Namespace HM -Name Dpi -MemberDefinition '[DllImport("user32.dll")] public static extern System.IntPtr SetThreadDpiAwarenessContext(System.IntPtr c);'
[void][HM.Dpi]::SetThreadDpiAwarenessContext([System.IntPtr](-4))
$A = [System.Windows.Automation.AutomationElement]
$P = [System.Windows.Automation.AutomationElementIdentifiers]
$args0 = $env:HANDMOUSE_UIA_ARGS | ConvertFrom-Json
$root = $A::FromHandle([System.IntPtr][long]$args0.hwnd)
function Pats($e) {
  $out = @()
  foreach ($p in $e.GetSupportedPatterns()) { $out += $p.ProgrammaticName -replace 'Identifiers.Pattern','' -replace 'Pattern$','' }
  $out
}
"""

_PS_LIST = _PS_COMMON + r"""
$walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
$queue = New-Object System.Collections.Queue
$queue.Enqueue(@($root, 0))
$rows = New-Object System.Collections.ArrayList
while ($queue.Count -gt 0 -and $rows.Count -lt $args0.max_count) {
  $item = $queue.Dequeue(); $e = $item[0]; $d = $item[1]
  try {
    $c = $e.Current
    if (-not $c.IsOffscreen -or $d -eq 0) {
      $r = $c.BoundingRectangle
      $pw = [bool]$c.IsPassword
      [void]$rows.Add([ordered]@{ role = ($c.ControlType.ProgrammaticName -replace 'ControlType.',''); name = $c.Name;
        aid = $c.AutomationId; x = [int]$r.X; y = [int]$r.Y; w = [int]$r.Width; h = [int]$r.Height;
        enabled = [bool]$c.IsEnabled; password = $pw; depth = $d; patterns = @(Pats $e) })
      if ($pw) { continue }
    }
    if ($d -lt $args0.max_depth) {
      $ch = $walker.GetFirstChild($e)
      while ($ch -ne $null) { $queue.Enqueue(@($ch, ($d + 1))); $ch = $walker.GetNextSibling($ch) }
    }
  } catch { }
}
ConvertTo-Json -InputObject @($rows) -Depth 4 -Compress
"""

_PS_ACT = _PS_COMMON + r"""
$cond = New-Object System.Windows.Automation.PropertyCondition($P::NameProperty, [string]$args0.name)
$best = $null; $bestD = [double]::MaxValue
foreach ($e in $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)) {
  $c = $e.Current
  if (($c.ControlType.ProgrammaticName -replace 'ControlType.','') -ne $args0.role) { continue }
  $r = $c.BoundingRectangle
  $dx = ($r.X + $r.Width / 2) - $args0.cx; $dy = ($r.Y + $r.Height / 2) - $args0.cy
  $dd = $dx * $dx + $dy * $dy
  if ($dd -lt $bestD) { $best = $e; $bestD = $dd }
}
if ($best -eq $null) { ConvertTo-Json @{ ok = $false; error = 'element is gone' } -Compress; exit }
if ($bestD -gt 10000) { ConvertTo-Json @{ ok = $false; error = 'element moved; look again' } -Compress; exit }
if ($best.Current.IsPassword -and $args0.verb -eq 'set_value') { ConvertTo-Json @{ ok = $false; error = 'password field: needs the person' } -Compress; exit }
$done = ''
switch ($args0.verb) {
  'invoke' {
    $pat = $null
    if ($best.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pat)) { $pat.Invoke(); $done = 'Invoke' }
    elseif ($best.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$pat)) { $pat.Toggle(); $done = 'Toggle' }
    elseif ($best.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pat)) { $pat.Select(); $done = 'Select' }
    elseif ($best.TryGetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern, [ref]$pat)) { $pat.Expand(); $done = 'Expand' }
  }
  'set_value' {
    $pat = $null
    if ($best.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$pat)) { $best.SetFocus(); $pat.SetValue([string]$args0.text); $done = 'SetValue' }
  }
  'focus' { $best.SetFocus(); $done = 'SetFocus' }
}
if ($done) { ConvertTo-Json @{ ok = $true; did = $done } -Compress } else { ConvertTo-Json @{ ok = $false; error = 'the element does not support that' } -Compress }
"""


_PS_AT_POINT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, WindowsBase
Add-Type -Namespace HM -Name Dpi -MemberDefinition '[DllImport("user32.dll")] public static extern System.IntPtr SetThreadDpiAwarenessContext(System.IntPtr c);'
[void][HM.Dpi]::SetThreadDpiAwarenessContext([System.IntPtr](-4))
$args0 = $env:HANDMOUSE_UIA_ARGS | ConvertFrom-Json
$e = [System.Windows.Automation.AutomationElement]::FromPoint((New-Object System.Windows.Point($args0.x, $args0.y)))
$c = $e.Current; $r = $c.BoundingRectangle
ConvertTo-Json -Compress @{ role = ($c.ControlType.ProgrammaticName -replace 'ControlType.',''); name = $(if ($c.IsPassword) { '' } else { $c.Name });
  x = [int]$r.X; y = [int]$r.Y; w = [int]$r.Width; h = [int]$r.Height; password = [bool]$c.IsPassword }
"""


def element_at(x: int, y: int) -> dict | None:
    """The UI element under a screen point (name withheld for password fields), or None."""
    try:
        out = _run_ps(_PS_AT_POINT, {"x": int(x), "y": int(y)}, timeout=10)
    except (RuntimeError, subprocess.TimeoutExpired, ValueError):
        return None
    return out if isinstance(out, dict) else None


def _run_ps(script: str, args: dict, timeout: float = 20) -> object:
    if sys.platform != "win32":
        raise RuntimeError("UI Automation is on Windows only.")
    env = {k: v for k, v in os.environ.items() if k.upper() not in ("PSMODULEPATH",)}
    env["HANDMOUSE_UIA_ARGS"] = json.dumps(args)
    enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                        "-EncodedCommand", enc], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout, env=env, creationflags=0x08000000)  # CREATE_NO_WINDOW
    out = (r.stdout or "").strip()
    if r.returncode != 0 or not out:
        err = (r.stderr or "").strip().splitlines()
        raise RuntimeError("UI Automation failed: " + (err[-1][-300:] if err else f"exit {r.returncode}"))
    return json.loads(out.splitlines()[-1])


# ---------- pure helpers (tested on any OS) ----------

def number(rows: list) -> list[dict]:
    """Give each element an id #1.. and drop empty nameless groups the agent can't name."""
    out = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        useful = [p for p in (r.get("patterns") or []) if p not in ("ScrollItem", "ItemContainer", "Transform")]
        if not r.get("name") and r.get("role") in ("Pane", "Group", "Custom") and not useful:
            continue
        out.append({**r, "id": len(out) + 1, "name": str(r.get("name") or "")[:120]})
    return out


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", " ", str(s or "").lower()).strip()


ROLE_WORDS = {"button": "Button", "field": "Edit", "box": "Edit", "input": "Edit", "text": "Edit",
              "tab": "TabItem", "menu": "MenuItem", "checkbox": "CheckBox", "link": "Hyperlink",
              "item": "ListItem", "tree": "TreeItem", "combo": "ComboBox", "dropdown": "ComboBox"}


def match(elements: list[dict], description: str) -> tuple[dict | None, float]:
    """Best element for a description like 'the Build Verse button'. Returns (element, score 0..1)."""
    words = _norm(description).split()
    role = next((ROLE_WORDS[w] for w in reversed(words) if w in ROLE_WORDS), None)
    want = " ".join(w for w in words if w not in ROLE_WORDS and w not in ("the", "a", "an", "on", "in"))
    if not want:
        return None, 0.0
    best, best_s = None, 0.0
    for el in elements:
        if el.get("password") or not el.get("enabled", True):
            continue
        name = _norm(el.get("name"))
        if not name:
            continue
        if name == want:
            s = 1.0
        elif want in name:
            s = 0.9
        else:
            s = SequenceMatcher(None, name, want).ratio() * 0.8
        if role and el.get("role") == role:
            s += 0.15
        if s > best_s:
            best, best_s = el, s
    return best, round(min(best_s, 1.0), 3)


# ---------- Windows ----------

def list_elements(hwnd: int, max_count: int = 300, max_depth: int = 25) -> dict:
    try:
        rows = _run_ps(_PS_LIST, {"hwnd": int(hwnd), "max_count": int(max_count), "max_depth": int(max_depth)})
    except (RuntimeError, subprocess.TimeoutExpired, ValueError) as exc:
        return {"ok": False, "error": str(exc)}
    rows = rows if isinstance(rows, list) else [rows]
    return {"ok": True, "elements": number(rows)}


def act_on(hwnd: int, el: dict, verb: str, text: str = "") -> dict:
    """invoke | set_value | focus on an element found by list_elements (re-found by name, role and position)."""
    if el.get("password") and verb != "focus":
        return {"ok": False, "error": "Password field: the person types it."}
    args = {"hwnd": int(hwnd), "name": el.get("name", ""), "role": el.get("role", ""), "verb": verb, "text": text,
            "cx": el.get("x", 0) + el.get("w", 0) / 2, "cy": el.get("y", 0) + el.get("h", 0) / 2}
    try:
        out = _run_ps(_PS_ACT, args)
    except (RuntimeError, subprocess.TimeoutExpired, ValueError) as exc:
        return {"ok": False, "error": str(exc)}
    return out if isinstance(out, dict) else {"ok": False, "error": "unexpected reply"}
