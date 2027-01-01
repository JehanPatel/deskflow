using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;

namespace DeskFlow.Sidecar;

internal sealed class Recorder : IDisposable
{
    private const int WH_KEYBOARD_LL = 13;
    private const int WH_MOUSE_LL = 14;
    private const int WM_KEYDOWN = 0x0100;
    private const int WM_SYSKEYDOWN = 0x0104;
    private const int WM_LBUTTONDOWN = 0x0201;
    private const int WM_RBUTTONDOWN = 0x0204;
    private const int WM_MBUTTONDOWN = 0x0207;
    private const uint WM_QUIT = 0x0012;

    private const int VK_SHIFT = 0x10;
    private const int VK_CONTROL = 0x11;
    private const int VK_MENU = 0x12; // Alt
    private const int VK_CAPITAL = 0x14; // Caps Lock
    private const int VK_LWIN = 0x5B;
    private const int VK_RWIN = 0x5C;

    private delegate IntPtr LowLevelProc(int nCode, IntPtr wParam, IntPtr lParam);

    [StructLayout(LayoutKind.Sequential)]
    private struct POINT { public int X; public int Y; }

    [StructLayout(LayoutKind.Sequential)]
    private struct MSLLHOOKSTRUCT
    {
        public POINT pt;
        public uint mouseData;
        public uint flags;
        public uint time;
        public IntPtr dwExtraInfo;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct KBDLLHOOKSTRUCT
    {
        public uint vkCode;
        public uint scanCode;
        public uint flags;
        public uint time;
        public IntPtr dwExtraInfo;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct MSG
    {
        public IntPtr hwnd;
        public uint message;
        public IntPtr wParam;
        public IntPtr lParam;
        public uint time;
        public POINT pt;
    }

    [DllImport("user32.dll", SetLastError = true)]
    private static extern IntPtr SetWindowsHookEx(int idHook, LowLevelProc lpfn, IntPtr hMod, uint dwThreadId);

    [DllImport("user32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool UnhookWindowsHookEx(IntPtr hhk);

    [DllImport("user32.dll")]
    private static extern IntPtr CallNextHookEx(IntPtr hhk, int nCode, IntPtr wParam, IntPtr lParam);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern IntPtr GetModuleHandle(string? lpModuleName);

    [DllImport("user32.dll")]
    private static extern int GetMessage(out MSG lpMsg, IntPtr hWnd, uint wMsgFilterMin, uint wMsgFilterMax);

    [DllImport("user32.dll")]
    private static extern bool TranslateMessage(ref MSG lpMsg);

    [DllImport("user32.dll")]
    private static extern IntPtr DispatchMessage(ref MSG lpMsg);

    [DllImport("user32.dll")]
    private static extern bool PostThreadMessage(uint idThread, uint msg, IntPtr wParam, IntPtr lParam);

    [DllImport("kernel32.dll")]
    private static extern uint GetCurrentThreadId();

    [DllImport("user32.dll")]
    private static extern short GetAsyncKeyState(int vKey);

    [DllImport("user32.dll")]
    private static extern short GetKeyState(int nVirtKey);

    [DllImport("user32.dll")]
    private static extern IntPtr GetForegroundWindow();

    [DllImport("user32.dll")]
    private static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);

    [DllImport("user32.dll")]
    private static extern IntPtr GetKeyboardLayout(uint idThread);

    [DllImport("user32.dll")]
    private static extern int ToUnicodeEx(uint wVirtKey, uint wScanCode, byte[] lpKeyState,
        [Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pwszBuff, int cchBuff, uint wFlags, IntPtr dwhkl);

    private readonly JsonRpcTransport _transport;
    private readonly Action<Action> _enqueueUia;
    private readonly Inspector _inspector;

    private Thread? _hookThread;
    private uint _hookThreadId;
    private IntPtr _mouseHook = IntPtr.Zero;
    private IntPtr _keyboardHook = IntPtr.Zero;
    private LowLevelProc? _mouseProc;
    private LowLevelProc? _keyboardProc;
    private volatile bool _isRecording;

    public bool IsRecording => _isRecording;

    public Recorder(JsonRpcTransport transport, Action<Action> enqueueUia, Inspector inspector)
    {
        _transport = transport;
        _enqueueUia = enqueueUia;
        _inspector = inspector;
    }

    public void Start()
    {
        if (_isRecording) return;
        _isRecording = true;

        var ready = new ManualResetEventSlim(false);
        _hookThread = new Thread(() =>
        {
            _hookThreadId = GetCurrentThreadId();
            _mouseProc = MouseHookCallback;
            _keyboardProc = KeyboardHookCallback;

            using var proc = Process.GetCurrentProcess();
            using var mod = proc.MainModule;
            IntPtr hMod = GetModuleHandle(mod?.ModuleName);

            _mouseHook = SetWindowsHookEx(WH_MOUSE_LL, _mouseProc, hMod, 0);
            _keyboardHook = SetWindowsHookEx(WH_KEYBOARD_LL, _keyboardProc, hMod, 0);

            if (_mouseHook == IntPtr.Zero || _keyboardHook == IntPtr.Zero)
            {
                Log.Warn($"SetWindowsHookEx failed (mouse={_mouseHook}, keyboard={_keyboardHook}, err={Marshal.GetLastWin32Error()})");
            }

            ready.Set();

            while (_isRecording && GetMessage(out var msg, IntPtr.Zero, 0, 0) > 0)
            {
                TranslateMessage(ref msg);
                DispatchMessage(ref msg);
            }

            if (_mouseHook != IntPtr.Zero) { UnhookWindowsHookEx(_mouseHook); _mouseHook = IntPtr.Zero; }
            if (_keyboardHook != IntPtr.Zero) { UnhookWindowsHookEx(_keyboardHook); _keyboardHook = IntPtr.Zero; }
        })
        {
            IsBackground = true,
            Name = "DeskFlow.HookPump",
        };
        _hookThread.Start();
        ready.Wait(TimeSpan.FromSeconds(2));
        Log.Info("Recording started");
    }

    public void Stop()
    {
        if (!_isRecording) return;
        _isRecording = false;
        if (_hookThreadId != 0)
        {
            PostThreadMessage(_hookThreadId, WM_QUIT, IntPtr.Zero, IntPtr.Zero);
        }
        _hookThread?.Join(TimeSpan.FromSeconds(2));
        _hookThread = null;
        _hookThreadId = 0;
        Log.Info("Recording stopped");
    }

    private IntPtr MouseHookCallback(int nCode, IntPtr wParam, IntPtr lParam)
    {
        if (nCode >= 0 && _isRecording)
        {
            int msg = wParam.ToInt32();
            string? button = msg switch
            {
                WM_LBUTTONDOWN => "left",
                WM_RBUTTONDOWN => "right",
                WM_MBUTTONDOWN => "middle",
                _ => null,
            };

            if (button is not null)
            {
                var info = Marshal.PtrToStructure<MSLLHOOKSTRUCT>(lParam);
                int x = info.pt.X;
                int y = info.pt.Y;
                string ts = DateTimeOffset.UtcNow.ToString("O");

                _enqueueUia(() =>
                {
                    try
                    {
                        var element = _inspector.InspectPoint(x, y);
                        _transport.SendNotification("event.click", new Dictionary<string, object?>
                        {
                            ["timestamp"] = ts,
                            ["button"] = button,
                            ["click_count"] = 1,
                            ["x"] = x,
                            ["y"] = y,
                            ["element"] = element,
                        });
                    }
                    catch (Exception ex)
                    {
                        Log.Warn($"event.click emit failed: {ex.Message}");
                    }
                });
            }
        }
        return CallNextHookEx(_mouseHook, nCode, wParam, lParam);
    }

    private IntPtr KeyboardHookCallback(int nCode, IntPtr wParam, IntPtr lParam)
    {
        if (nCode >= 0 && _isRecording)
        {
            int msg = wParam.ToInt32();
            if (msg == WM_KEYDOWN || msg == WM_SYSKEYDOWN)
            {
                var kb = Marshal.PtrToStructure<KBDLLHOOKSTRUCT>(lParam);
                int vk = (int)kb.vkCode;
                uint scan = kb.scanCode;
                string ts = DateTimeOffset.UtcNow.ToString("O");

                bool ctrl = (GetAsyncKeyState(VK_CONTROL) & 0x8000) != 0;
                bool alt = (GetAsyncKeyState(VK_MENU) & 0x8000) != 0;
                bool shift = (GetAsyncKeyState(VK_SHIFT) & 0x8000) != 0;
                bool win = (GetAsyncKeyState(VK_LWIN) & 0x8000) != 0 || (GetAsyncKeyState(VK_RWIN) & 0x8000) != 0;

                // Skip standalone modifier presses
                if (vk is not (VK_CONTROL or VK_SHIFT or VK_MENU or VK_LWIN or VK_RWIN or 0xA0 or 0xA1 or 0xA2 or 0xA3 or 0xA4 or 0xA5))
                {
                    string keyName = VirtualKeyToName(vk);
                    string? ch = TryVkToChar((uint)vk, scan, shift);

                    var modifiers = new List<string>();
                    if (ctrl) modifiers.Add("ctrl");
                    if (alt) modifiers.Add("alt");
                    if (win) modifiers.Add("win");
                    if (shift) modifiers.Add("shift");

                    _enqueueUia(() =>
                    {
                        try
                        {
                            var focused = _inspector.InspectFocusedElement();
                            bool isPassword = focused?.IsPassword ?? false;
                            var appCtx = focused?.AppContext ?? new AppContextDto();

                            if (ctrl || alt || win)
                            {
                                var keys = new List<string>(modifiers) { keyName.ToLowerInvariant() };
                                _transport.SendNotification("event.hotkey", new Dictionary<string, object?>
                                {
                                    ["timestamp"] = ts,
                                    ["keys"] = keys,
                                    ["is_password"] = isPassword,
                                    ["app_context"] = appCtx,
                                });
                            }
                            else
                            {
                                _transport.SendNotification("event.key", new Dictionary<string, object?>
                                {
                                    ["timestamp"] = ts,
                                    ["vk_code"] = vk,
                                    ["key"] = keyName,
                                    ["char"] = isPassword ? null : ch,
                                    ["is_password"] = isPassword,
                                    ["modifiers"] = modifiers,
                                    ["app_context"] = appCtx,
                                });
                            }
                        }
                        catch (Exception ex)
                        {
                            Log.Warn($"event.key emit failed: {ex.Message}");
                        }
                    });
                }
            }
        }
        return CallNextHookEx(_keyboardHook, nCode, wParam, lParam);
    }

    private static string? TryVkToChar(uint vk, uint scan, bool shift)
    {
        var state = new byte[256];
        bool caps = (GetKeyState(VK_CAPITAL) & 0x0001) != 0;
        if (shift) state[VK_SHIFT] = 0x80;
        if (caps) state[VK_CAPITAL] = 0x01;
        if ((GetAsyncKeyState(VK_CONTROL) & 0x8000) != 0) state[VK_CONTROL] = 0x80;
        if ((GetAsyncKeyState(VK_MENU) & 0x8000) != 0) state[VK_MENU] = 0x80;

        IntPtr fg = GetForegroundWindow();
        uint fgThread = fg != IntPtr.Zero ? GetWindowThreadProcessId(fg, out _) : 0;
        IntPtr layout = GetKeyboardLayout(fgThread);

        var sb = new StringBuilder(8);
        // Flag 0x04 preserves OS dead-key state (Windows 10 1607+).
        int rc = ToUnicodeEx(vk, scan, state, sb, sb.Capacity, 0x04, layout);
        if (rc > 0)
        {
            var text = sb.ToString(0, Math.Min(rc, sb.Length));
            if (text.Length > 0 && !char.IsControl(text[0]))
            {
                return text;
            }
        }

        // Safe fallback for plain ASCII if ToUnicodeEx returns 0/negative on unusual hook contexts.
        if (vk == 0x20) return " ";
        if (vk is >= 0x41 and <= 0x5A)
        {
            char c = (char)vk;
            return (shift ^ caps) ? c.ToString() : char.ToLowerInvariant(c).ToString();
        }
        if (vk is >= 0x30 and <= 0x39 && !shift)
        {
            return ((char)vk).ToString();
        }
        return null;
    }

    private static string VirtualKeyToName(int vk) => vk switch
    {
        0x08 => "Backspace",
        0x09 => "Tab",
        0x0D => "Enter",
        0x1B => "Escape",
        0x20 => "Space",
        0x21 => "PageUp",
        0x22 => "PageDown",
        0x23 => "End",
        0x24 => "Home",
        0x25 => "Left",
        0x26 => "Up",
        0x27 => "Right",
        0x28 => "Down",
        0x2E => "Delete",
        >= 0x70 and <= 0x7B => $"F{vk - 0x6F}",
        >= 0x30 and <= 0x39 => ((char)vk).ToString(),
        >= 0x41 and <= 0x5A => ((char)vk).ToString(),
        _ => $"VK_{vk:X2}",
    };

    public void Dispose() => Stop();
}
