using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
using FlaUI.Core.AutomationElements;
using FlaUI.Core.Definitions;
using FlaUI.Core.Input;
using FlaUI.Core.WindowsAPI;
using FlaUI.UIA3;

namespace DeskFlow.Sidecar;

internal sealed class Player
{
    [DllImport("user32.dll")]
    private static extern bool SetForegroundWindow(IntPtr hWnd);

    [DllImport("user32.dll")]
    private static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

    private const int SW_RESTORE = 9;

    private static readonly Regex ControlTypeNameRegex = new(
        @"^(?<ct>[A-Za-z]+)\[name=""(?<name>.*)""\]$",
        RegexOptions.Compiled);

    private readonly UIA3Automation _automation;

    public Player(UIA3Automation automation)
    {
        _automation = automation;
    }

    public object CheckSelector(List<SelectorDto> selectors, string? windowTitle, int timeoutMs)
    {
        var (element, matched, count) = FindElementWithFallback(selectors, windowTitle, timeoutMs, firstOnly: false);
        if (element is null)
        {
            return new Dictionary<string, object?>
            {
                ["found"] = false,
                ["matched_selector"] = null,
                ["bounds"] = null,
                ["match_count"] = 0,
            };
        }

        var rect = element.BoundingRectangle;
        return new Dictionary<string, object?>
        {
            ["found"] = true,
            ["matched_selector"] = matched,
            ["bounds"] = new BoundsDto
            {
                X = rect.X,
                Y = rect.Y,
                Width = Math.Max(0, rect.Width),
                Height = Math.Max(0, rect.Height),
            },
            ["match_count"] = count,
        };
    }

    public object ExecuteStep(string action, List<SelectorDto> selectors, string? value, string? windowTitle, int timeoutMs)
    {
        var sw = Stopwatch.StartNew();
        var (element, matched, _) = FindElementWithFallback(selectors, windowTitle, timeoutMs, firstOnly: true);

        if (element is null && action != "hotkey")
        {
            throw new RpcException(
                JsonRpcErrorCodes.ElementNotFound,
                $"No element matched any of {selectors.Count} selector(s) in window '{windowTitle ?? "*"}'");
        }

        if (!string.IsNullOrWhiteSpace(windowTitle))
        {
            ActivateWindow(FindWindow(windowTitle));
        }

        switch (action.ToLowerInvariant())
        {
            case "click":
                element!.Click();
                break;
            case "double_click":
                element!.DoubleClick();
                break;
            case "right_click":
                element!.RightClick();
                break;
            case "type":
                element!.Click();
                Keyboard.Type(value ?? string.Empty);
                break;
            case "hotkey":
                PerformHotkey(value ?? string.Empty);
                break;
            case "select":
                if (element!.Patterns.SelectionItem.IsSupported)
                {
                    element.Patterns.SelectionItem.Pattern.Select();
                }
                else
                {
                    element.Click();
                }
                break;
            default:
                throw new RpcException(JsonRpcErrorCodes.ActionFailed, $"Unsupported desktop action: {action}");
        }

        sw.Stop();
        var bounds = new BoundsDto();
        if (element is not null)
        {
            try
            {
                var r = element.BoundingRectangle;
                bounds = new BoundsDto { X = r.X, Y = r.Y, Width = Math.Max(0, r.Width), Height = Math.Max(0, r.Height) };
            }
            catch { }
        }

        return new Dictionary<string, object?>
        {
            ["ok"] = true,
            ["matched_selector"] = matched,
            ["bounds"] = bounds,
            ["elapsed_ms"] = (int)sw.ElapsedMilliseconds,
        };
    }

    private (AutomationElement? Element, SelectorDto? Matched, int Count) FindElementWithFallback(
        List<SelectorDto> selectors,
        string? windowTitle,
        int timeoutMs,
        bool firstOnly)
    {
        var ordered = selectors.OrderByDescending(s => s.Score).ToList();
        var deadline = DateTime.UtcNow.AddMilliseconds(Math.Max(100, timeoutMs));

        do
        {
            var root = FindWindow(windowTitle) ?? _automation.GetDesktop();
            foreach (var selector in ordered)
            {
                var matches = MatchSelector(root, selector, firstOnly);
                if (matches.Length > 0)
                {
                    return (matches[0], selector, matches.Length);
                }
            }

            if (DateTime.UtcNow >= deadline) break;
            Thread.Sleep(150);
        } while (true);

        return (null, null, 0);
    }

    private AutomationElement? FindWindow(string? windowTitle)
    {
        if (string.IsNullOrWhiteSpace(windowTitle)) return null;
        try
        {
            var desktop = _automation.GetDesktop();
            var windows = desktop.FindAllChildren();
            return windows.FirstOrDefault(w =>
            {
                try
                {
                    var name = w.Name ?? string.Empty;
                    return name.Contains(windowTitle, StringComparison.OrdinalIgnoreCase);
                }
                catch { return false; }
            });
        }
        catch
        {
            return null;
        }
    }

    private static void ActivateWindow(AutomationElement? window)
    {
        if (window is null) return;
        try
        {
            var hwnd = window.Properties.NativeWindowHandle.ValueOrDefault;
            if (hwnd != IntPtr.Zero)
            {
                ShowWindow(hwnd, SW_RESTORE);
                SetForegroundWindow(hwnd);
                Thread.Sleep(100);
            }
        }
        catch { }
    }

    private AutomationElement[] MatchSelector(AutomationElement root, SelectorDto selector, bool firstOnly)
    {
        var cf = _automation.ConditionFactory;
        AutomationElement[] Query(FlaUI.Core.Conditions.ConditionBase cond)
        {
            if (firstOnly)
            {
                var hit = root.FindFirstDescendant(cond);
                return hit is null ? Array.Empty<AutomationElement>() : new[] { hit };
            }
            return root.FindAllDescendants(cond);
        }

        try
        {
            switch (selector.Strategy)
            {
                case "automation_id":
                    return Query(cf.ByAutomationId(selector.Value));

                case "name":
                    return Query(cf.ByName(selector.Value));

                case "control_type+name":
                {
                    var m = ControlTypeNameRegex.Match(selector.Value);
                    if (!m.Success) return Array.Empty<AutomationElement>();
                    if (!Enum.TryParse<ControlType>(m.Groups["ct"].Value, true, out var ct))
                        return Array.Empty<AutomationElement>();
                    string unescaped = m.Groups["name"].Value.Replace("\\\"", "\"");
                    return Query(cf.ByControlType(ct).And(cf.ByName(unescaped)));
                }

                case "class_name+control_type":
                {
                    var parts = selector.Value.Split("::", 2);
                    if (parts.Length != 2) return Array.Empty<AutomationElement>();
                    if (!Enum.TryParse<ControlType>(parts[1], true, out var ct))
                        return Array.Empty<AutomationElement>();
                    return Query(cf.ByClassName(parts[0]).And(cf.ByControlType(ct)));
                }

                case "uia_path":
                {
                    var resolved = ResolveUiaPath(root, selector.Value);
                    return resolved is null ? Array.Empty<AutomationElement>() : new[] { resolved };
                }

                case "bounds_ratio":
                {
                    var parts = selector.Value.Split(',');
                    if (parts.Length != 2) return Array.Empty<AutomationElement>();
                    if (!double.TryParse(parts[0], System.Globalization.CultureInfo.InvariantCulture, out double rx))
                        return Array.Empty<AutomationElement>();
                    if (!double.TryParse(parts[1], System.Globalization.CultureInfo.InvariantCulture, out double ry))
                        return Array.Empty<AutomationElement>();
                    var r = root.BoundingRectangle;
                    if (r.Width <= 0 || r.Height <= 0) return Array.Empty<AutomationElement>();
                    int px = (int)(r.X + r.Width * rx);
                    int py = (int)(r.Y + r.Height * ry);
                    var hit = _automation.FromPoint(new System.Drawing.Point(px, py));
                    return hit is null ? Array.Empty<AutomationElement>() : new[] { hit };
                }

                default:
                    return Array.Empty<AutomationElement>();
            }
        }
        catch
        {
            return Array.Empty<AutomationElement>();
        }
    }

    private AutomationElement? ResolveUiaPath(AutomationElement root, string path)
    {
        if (string.IsNullOrWhiteSpace(path)) return null;
        var segments = path.Split('/', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
        if (segments.Length == 0) return null;

        var walker = _automation.TreeWalkerFactory.GetControlViewWalker();
        AutomationElement? current = root;
        int startIndex = string.Equals(segments[0], "Window", StringComparison.OrdinalIgnoreCase) ? 1 : 0;

        for (int i = startIndex; i < segments.Length; i++)
        {
            if (current is null) return null;
            var seg = segments[i];
            var m = Regex.Match(seg, @"^(?<ct>[A-Za-z]+)\[(?<idx>\d+)\]$");
            if (!m.Success) return null;

            string expectedCt = m.Groups["ct"].Value;
            int targetIdx = int.Parse(m.Groups["idx"].Value, System.Globalization.CultureInfo.InvariantCulture);

            int seen = 0;
            AutomationElement? found = null;
            var child = walker.GetFirstChild(current);
            int guard = 0;
            while (child is not null && guard++ < 256)
            {
                string ct = string.Empty;
                try { ct = child.ControlType.ToString(); } catch { }
                if (string.Equals(ct, expectedCt, StringComparison.OrdinalIgnoreCase))
                {
                    if (seen == targetIdx)
                    {
                        found = child;
                        break;
                    }
                    seen++;
                }
                child = walker.GetNextSibling(child);
            }

            current = found;
        }

        return current;
    }

    private static void PerformHotkey(string combo)
    {
        if (string.IsNullOrWhiteSpace(combo)) return;
        var parts = combo.Split('+', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
        var keys = new List<VirtualKeyShort>();
        foreach (var p in parts)
        {
            var vk = p.ToLowerInvariant() switch
            {
                "ctrl" or "control" => VirtualKeyShort.CONTROL,
                "alt" => VirtualKeyShort.ALT,
                "shift" => VirtualKeyShort.SHIFT,
                "win" => VirtualKeyShort.LWIN,
                "enter" or "return" => VirtualKeyShort.RETURN,
                "tab" => VirtualKeyShort.TAB,
                "esc" or "escape" => VirtualKeyShort.ESCAPE,
                "space" => VirtualKeyShort.SPACE,
                "backspace" => VirtualKeyShort.BACK,
                "delete" or "del" => VirtualKeyShort.DELETE,
                _ when p.Length == 1 && char.IsLetterOrDigit(p[0]) =>
                    Enum.TryParse<VirtualKeyShort>($"KEY_{char.ToUpperInvariant(p[0])}", out var k) ? k : (VirtualKeyShort)0,
                _ => Enum.TryParse<VirtualKeyShort>(p.ToUpperInvariant(), out var k) ? k : (VirtualKeyShort)0,
            };
            if (vk != 0) keys.Add(vk);
        }

        if (keys.Count > 0)
        {
            Keyboard.TypeSimultaneously(keys.ToArray());
        }
    }
}
