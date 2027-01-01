using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
using FlaUI.Core.AutomationElements;
using FlaUI.Core.Definitions;
using FlaUI.UIA3;

namespace DeskFlow.Sidecar;

internal sealed class Inspector
{
    private const uint PROCESS_QUERY_LIMITED_INFORMATION = 0x1000;
    private const uint TOKEN_QUERY = 0x0008;
    private const int TokenElevation = 20;

    [StructLayout(LayoutKind.Sequential)]
    private struct TOKEN_ELEVATION { public int TokenIsElevated; }

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern IntPtr OpenProcess(uint dwDesiredAccess, bool bInheritHandle, int dwProcessId);

    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool OpenProcessToken(IntPtr ProcessHandle, uint DesiredAccess, out IntPtr TokenHandle);

    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool GetTokenInformation(IntPtr TokenHandle, int TokenInformationClass,
        out TOKEN_ELEVATION TokenInformation, int TokenInformationLength, out int ReturnLength);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool CloseHandle(IntPtr hObject);
    private static readonly Regex GuidLikeRegex = new(
        @"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}|^[0-9]{7,}$)",
        RegexOptions.Compiled);

    private readonly UIA3Automation _automation;

    public Inspector(UIA3Automation automation)
    {
        _automation = automation;
    }

    public ElementInfoDto InspectPoint(int x, int y)
    {
        AutomationElement? element = null;
        try
        {
            element = _automation.FromPoint(new System.Drawing.Point(x, y));
        }
        catch (Exception ex)
        {
            Log.Warn($"FromPoint({x}, {y}) failed: {ex.Message}");
        }

        if (element is null)
        {
            return new ElementInfoDto
            {
                Bounds = new BoundsDto { X = x, Y = y, Width = 0, Height = 0 },
            };
        }

        return DescribeElement(element);
    }

    public ElementInfoDto? InspectFocusedElement()
    {
        try
        {
            var focused = _automation.FocusedElement();
            return focused is null ? null : DescribeElement(focused);
        }
        catch (Exception ex)
        {
            Log.Warn($"InspectFocusedElement failed: {ex.Message}");
            return null;
        }
    }

    public AppContextDto GetAppContext(AutomationElement element)
    {
        var topWindow = FindTopLevelWindow(element);
        string windowTitle = SafeGet(() => topWindow?.Name ?? string.Empty, string.Empty);
        int pid = SafeGet(() => topWindow?.Properties.ProcessId.ValueOrDefault ?? element.Properties.ProcessId.ValueOrDefault, 0);
        string processName = string.Empty;
        bool isElevated = false;
        if (pid > 0)
        {
            try
            {
                processName = Process.GetProcessById(pid).ProcessName;
            }
            catch
            {
                processName = string.Empty;
            }
            isElevated = IsProcessElevated(pid);
        }

        return new AppContextDto
        {
            ProcessName = processName,
            WindowTitle = windowTitle,
            Url = null,
            IsElevated = isElevated,
        };
    }

    private static bool IsProcessElevated(int pid)
    {
        IntPtr hProc = IntPtr.Zero;
        IntPtr hToken = IntPtr.Zero;
        try
        {
            hProc = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid);
            if (hProc == IntPtr.Zero)
            {
                // Access denied on a known running process often indicates UIPI / elevated integrity.
                return false;
            }
            if (!OpenProcessToken(hProc, TOKEN_QUERY, out hToken))
            {
                return false;
            }
            int size = Marshal.SizeOf<TOKEN_ELEVATION>();
            if (GetTokenInformation(hToken, TokenElevation, out var elevation, size, out _))
            {
                return elevation.TokenIsElevated != 0;
            }
            return false;
        }
        catch
        {
            return false;
        }
        finally
        {
            if (hToken != IntPtr.Zero) CloseHandle(hToken);
            if (hProc != IntPtr.Zero) CloseHandle(hProc);
        }
    }

    public ElementInfoDto DescribeElement(AutomationElement element)
    {
        string name = SafeGet(() => element.Name ?? string.Empty, string.Empty).Trim();
        string automationId = SafeGet(() => element.AutomationId ?? string.Empty, string.Empty).Trim();
        string className = SafeGet(() => element.ClassName ?? string.Empty, string.Empty).Trim();
        ControlType controlTypeEnum = SafeGet(() => element.ControlType, ControlType.Unknown);
        string controlType = controlTypeEnum == ControlType.Unknown ? string.Empty : controlTypeEnum.ToString();
        bool isPassword = SafeGet(() => element.Properties.IsPassword.ValueOrDefault, false);

        var rect = SafeGet(() => element.BoundingRectangle, System.Drawing.Rectangle.Empty);
        var bounds = new BoundsDto
        {
            X = rect.X,
            Y = rect.Y,
            Width = Math.Max(0, rect.Width),
            Height = Math.Max(0, rect.Height),
        };

        var topWindow = FindTopLevelWindow(element);
        var appContext = GetAppContext(element);
        var selectors = BuildRankedSelectors(element, topWindow, automationId, controlType, name, className, bounds);

        return new ElementInfoDto
        {
            AppContext = appContext,
            Name = name,
            AutomationId = automationId,
            ControlType = controlType,
            ClassName = className,
            IsPassword = isPassword,
            Bounds = bounds,
            Selectors = selectors,
        };
    }

    private List<SelectorDto> BuildRankedSelectors(
        AutomationElement element,
        AutomationElement? topWindow,
        string automationId,
        string controlType,
        string name,
        string className,
        BoundsDto bounds)
    {
        var list = new List<SelectorDto>();

        void Add(string strategy, string value, double score)
        {
            if (string.IsNullOrWhiteSpace(value)) return;
            var existing = list.FirstOrDefault(s => s.Strategy == strategy && s.Value == value);
            if (existing is not null)
            {
                if (score > existing.Score) existing.Score = score;
                return;
            }
            list.Add(new SelectorDto { Strategy = strategy, Value = value, Score = score });
        }

        if (!string.IsNullOrWhiteSpace(automationId))
        {
            double score = GuidLikeRegex.IsMatch(automationId) ? 0.50 : 0.95;
            Add("automation_id", automationId, score);
        }

        if (!string.IsNullOrWhiteSpace(controlType) && !string.IsNullOrWhiteSpace(name))
        {
            string escapedName = name.Replace("\"", "\\\"");
            Add("control_type+name", $"{controlType}[name=\"{escapedName}\"]", 0.85);
        }

        if (!string.IsNullOrWhiteSpace(name))
        {
            Add("name", name, 0.70);
        }

        if (!string.IsNullOrWhiteSpace(className) && !string.IsNullOrWhiteSpace(controlType))
        {
            Add("class_name+control_type", $"{className}::{controlType}", 0.55);
        }

        string uiaPath = BuildUiaPath(element, topWindow);
        if (!string.IsNullOrWhiteSpace(uiaPath))
        {
            Add("uia_path", uiaPath, 0.45);
        }

        if (topWindow is not null)
        {
            var winRect = SafeGet(() => topWindow.BoundingRectangle, System.Drawing.Rectangle.Empty);
            if (winRect.Width > 0 && winRect.Height > 0 && bounds.Width > 0 && bounds.Height > 0)
            {
                double cx = bounds.X + bounds.Width / 2.0;
                double cy = bounds.Y + bounds.Height / 2.0;
                double rx = Math.Clamp((cx - winRect.X) / winRect.Width, 0.0, 1.0);
                double ry = Math.Clamp((cy - winRect.Y) / winRect.Height, 0.0, 1.0);
                Add("bounds_ratio", $"{rx:F4},{ry:F4}", 0.25);
            }
        }

        return list.OrderByDescending(s => s.Score).ToList();
    }

    private AutomationElement? FindTopLevelWindow(AutomationElement element)
    {
        try
        {
            var walker = _automation.TreeWalkerFactory.GetControlViewWalker();
            var desktop = _automation.GetDesktop();
            var current = element;
            int guard = 0;
            while (current is not null && guard++ < 32)
            {
                var parent = walker.GetParent(current);
                if (parent is null || parent.Equals(desktop))
                {
                    return current;
                }
                current = parent;
            }
            return current;
        }
        catch
        {
            return null;
        }
    }

    private string BuildUiaPath(AutomationElement element, AutomationElement? topWindow)
    {
        try
        {
            var walker = _automation.TreeWalkerFactory.GetControlViewWalker();
            var desktop = _automation.GetDesktop();
            var segments = new List<string>();
            var current = element;
            int depth = 0;

            while (current is not null && depth++ < 12)
            {
                if (topWindow is not null && current.Equals(topWindow))
                {
                    segments.Add("Window");
                    break;
                }

                var parent = walker.GetParent(current);
                if (parent is null || parent.Equals(desktop))
                {
                    segments.Add("Window");
                    break;
                }

                string ct = SafeGet(() => current.ControlType.ToString(), "Element");
                int index = 0;
                try
                {
                    var sibling = walker.GetFirstChild(parent);
                    int sibGuard = 0;
                    while (sibling is not null && sibGuard++ < 64)
                    {
                        if (sibling.Equals(current)) break;
                        if (SafeGet(() => sibling.ControlType.ToString(), "") == ct)
                        {
                            index++;
                        }
                        sibling = walker.GetNextSibling(sibling);
                    }
                }
                catch
                {
                    index = 0;
                }

                segments.Add($"{ct}[{index}]");
                current = parent;
            }

            segments.Reverse();
            return string.Join("/", segments);
        }
        catch
        {
            return string.Empty;
        }
    }

    private static T SafeGet<T>(Func<T> getter, T fallback)
    {
        try
        {
            return getter();
        }
        catch
        {
            return fallback;
        }
    }
}
