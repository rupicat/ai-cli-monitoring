// Detect approval markers in the Codex conversation sidebar.
using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows.Automation;

internal static class CodexApprovalWatch
{
    private delegate bool EnumWindow(IntPtr window, IntPtr data);
    private delegate void WinEvent(IntPtr hook, uint kind, IntPtr window, int objectId, int childId, uint thread, uint time);
    [DllImport("user32.dll")] private static extern bool EnumWindows(EnumWindow callback, IntPtr data);
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr window);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr window, out uint pid);
    [DllImport("user32.dll")] private static extern IntPtr GetAncestor(IntPtr window, uint flags);
    [DllImport("user32.dll")] private static extern IntPtr SetWinEventHook(uint first, uint last, IntPtr module, WinEvent callback, uint pid, uint thread, uint flags);
    [DllImport("user32.dll")] private static extern bool UnhookWinEvent(IntPtr hook);
    [DllImport("user32.dll", SetLastError = true)] private static extern uint MsgWaitForMultipleObjects(uint count, IntPtr[] handles, bool waitAll, uint timeout, uint wakeMask);

    [StructLayout(LayoutKind.Sequential)]
    private struct Message {
        public IntPtr Window;
        public uint Id;
        public UIntPtr WParam;
        public IntPtr LParam;
        public uint Time;
        public int X, Y;
        public uint Private;
    }
    [DllImport("user32.dll")] private static extern bool PeekMessage(out Message message, IntPtr window, uint first, uint last, uint remove);
    [DllImport("user32.dll")] private static extern bool TranslateMessage(ref Message message);
    [DllImport("user32.dll")] private static extern IntPtr DispatchMessage(ref Message message);

    private const int RecycleExitCode = 75;
    private const long RecycleMemory = 384L * 1024 * 1024;
    private static readonly ManualResetEvent Changed = new ManualResetEvent(true);
    private static readonly Dictionary<uint, IntPtr> Hooks = new Dictionary<uint, IntPtr>();
    private static readonly Dictionary<IntPtr, AutomationElement> Windows = new Dictionary<IntPtr, AutomationElement>();
    private static readonly WinEvent OnWindowEvent = WindowChanged;
    private static volatile bool stopping;
    private static int refreshWindows = 1;
    private static readonly PropertyCondition ListItem = new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.ListItem);
    private static readonly PropertyCondition Button = new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Button);
    private static readonly string[] ApprovalLabels = { "승인 필요", "Needs approval", "Approval required" };
    private static readonly Condition ApprovalStatus = new OrCondition(ApprovalLabels.Select(text =>
        (Condition)new PropertyCondition(AutomationElement.NameProperty, text, PropertyConditionFlags.IgnoreCase)).ToArray());

    [MTAThread]
    public static int Main()
    {
        return Run(CodexProcesses);
    }

    internal static int Run(Func<HashSet<uint>> getProcesses)
    {
        Console.OutputEncoding = new UTF8Encoding(false);
        var commands = new Thread(() => {
            // The permission hook can precede the actual card. Recheck once after the UI settles.
            using (var followup = new Timer(_ => Changed.Set(), null, Timeout.Infinite, Timeout.Infinite)) {
                string line;
                while ((line = Console.ReadLine()) != null) {
                    if (line == "status") followup.Change(1200, Timeout.Infinite);
                    else Interlocked.Exchange(ref refreshWindows, 1);
                    Changed.Set();
                }
            }
            stopping = true;
            Changed.Set();
        });
        commands.IsBackground = true;
        commands.Start();
        var handles = new[] { Changed.SafeWaitHandle.DangerousGetHandle() };
        using (var process = Process.GetCurrentProcess())
        try {
            var memoryCheck = Stopwatch.StartNew();
            string previous = null;
            while (!stopping) {
                // Out-of-context WinEvents are delivered on the registering thread's message queue.
                uint wake = MsgWaitForMultipleObjects(1, handles, false, uint.MaxValue, 0x04ff /* QS_ALLINPUT */);
                if (wake == uint.MaxValue) throw new Win32Exception();
                PumpMessages();
                if (!Changed.WaitOne(0)) continue;
                if (stopping) break;
                Thread.Sleep(180);
                PumpMessages();
                Changed.Reset();
                if (stopping) break;
                if (Interlocked.Exchange(ref refreshWindows, 0) != 0) UpdateWindows(getProcesses());
                var titles = ReadApprovedTitles();
                if (memoryCheck.ElapsedMilliseconds >= 5000) {
                    memoryCheck.Restart();
                    process.Refresh();
                    if (process.PrivateMemorySize64 >= RecycleMemory) return RecycleExitCode;
                }
                string snapshot = string.Join(",", titles.OrderBy(title => title, StringComparer.Ordinal)
                    .Select(title => Convert.ToBase64String(Encoding.UTF8.GetBytes(title))).ToArray());
                if (snapshot == previous) continue;
                previous = snapshot;
                Console.WriteLine(snapshot);
            }
            return 0;
        } catch (OutOfMemoryException) {
            return RecycleExitCode;
        } finally {
            foreach (IntPtr hook in Hooks.Values) UnhookWinEvent(hook);
        }
    }

    private static void PumpMessages()
    {
        Message message;
        while (PeekMessage(out message, IntPtr.Zero, 0, 0, 1)) {
            TranslateMessage(ref message);
            DispatchMessage(ref message);
        }
    }

    private static void WindowChanged(IntPtr hook, uint kind, IntPtr window, int objectId, int childId, uint thread, uint time)
    {
        // Chromium reports web accessibility changes on a renderer child of the app window.
        // Ignore focus, scrolling and caret movement. Reading UIA here would reenter the callback.
        if (window == IntPtr.Zero || (objectId != -4 && objectId != 0)) return;
        switch (kind) {
            case 0x8000: case 0x8001: case 0x8002: case 0x8003: case 0x8004: // create/destroy/show/hide/reorder
            case 0x800a: case 0x800c: case 0x800d: case 0x8019: // state/name/description/live region
                if (Windows.ContainsKey(GetAncestor(window, 2 /* GA_ROOT */))) Changed.Set();
                break;
        }
    }

    private static HashSet<uint> CodexProcesses()
    {
        var ids = new HashSet<uint>();
        foreach (Process process in Process.GetProcessesByName("ChatGPT")) {
            using (process) {
                try {
                    if (process.MainModule.FileName.IndexOf(@"\OpenAI.Codex_", StringComparison.OrdinalIgnoreCase) >= 0)
                        ids.Add((uint)process.Id);
                } catch (Win32Exception) { }
                  catch (InvalidOperationException) { }
            }
        }
        return ids;
    }

    private static void UpdateWindows(HashSet<uint> processes)
    {
        var found = new Dictionary<IntPtr, uint>();
        EnumWindows((window, data) => {
            uint pid;
            if (IsWindowVisible(window) && GetWindowThreadProcessId(window, out pid) != 0 && processes.Contains(pid))
                found.Add(window, pid);
            return true;
        }, IntPtr.Zero);
        var owners = new HashSet<uint>(found.Values);
        foreach (uint pid in Hooks.Keys.Where(pid => !owners.Contains(pid)).ToArray()) {
            UnhookWinEvent(Hooks[pid]);
            Hooks.Remove(pid);
        }
        foreach (uint pid in owners.Where(pid => !Hooks.ContainsKey(pid))) {
            IntPtr hook = SetWinEventHook(0x8000, 0x8019, IntPtr.Zero, OnWindowEvent, pid, 0, 0 /* WINEVENT_OUTOFCONTEXT */);
            if (hook == IntPtr.Zero) throw new InvalidOperationException("Could not watch Codex window events.");
            Hooks.Add(pid, hook);
        }
        Windows.Clear();
        foreach (var window in found.Keys) Windows.Add(window, null);
    }

    private static AutomationElement FindSidebar(IntPtr window)
    {
        var shell = Windows[window];
        if (shell == null) {
            var root = AutomationElement.FromHandle(window);
            shell = root.FindFirst(TreeScope.Descendants,
                new PropertyCondition(AutomationElement.AutomationIdProperty, "root"));
            Windows[window] = shell;
            if (shell == null) return null;
        }
        foreach (AutomationElement panel in shell.FindAll(TreeScope.Children,
                 new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Group))) {
            if ((panel.Current.ClassName ?? "").Split(' ').Contains("app-shell-left-panel", StringComparer.Ordinal))
                return panel;
        }
        return null;
    }

    private static HashSet<string> ReadApprovedTitles()
    {
        var titles = new HashSet<string>(StringComparer.Ordinal);
        // Batch the lightweight row properties into one cross-process UIA request.
        var cache = new CacheRequest { AutomationElementMode = AutomationElementMode.None };
        cache.Add(AutomationElement.NameProperty);
        cache.Add(AutomationElement.ItemStatusProperty);
        foreach (IntPtr window in Windows.Keys.ToArray()) {
            try {
                var sidebar = FindSidebar(window);
                if (sidebar == null) continue;
                AutomationElementCollection rows;
                using (cache.Activate())
                    rows = sidebar.FindAll(TreeScope.Descendants, ListItem);
                // Most rows have no badge. Keep only cached strings for those rows, not live UIA handles.
                var candidates = new HashSet<string>(StringComparer.Ordinal);
                foreach (AutomationElement row in rows) {
                    string name = row.Cached.Name ?? "";
                    if (IsApprovalLabel(row.Cached.ItemStatus) || ApprovalSuffix(name) != null)
                        candidates.Add(name);
                }
                foreach (string name in candidates) {
                    var match = new AndCondition(ListItem, new PropertyCondition(AutomationElement.NameProperty, name));
                    foreach (AutomationElement row in sidebar.FindAll(TreeScope.Descendants, match)) {
                        try {
                            string title = ReadApprovalTitle(row);
                            if (title != null) titles.Add(title);
                        } catch (ElementNotAvailableException) { }
                          catch (COMException) { }
                    }
                }
                // Some Codex UI versions expose the status on a child instead of in the row's accessible name.
                foreach (AutomationElement marker in sidebar.FindAll(TreeScope.Descendants, ApprovalStatus)) {
                    try {
                        if (marker.Current.IsOffscreen || marker.Current.ControlType == ControlType.Button) continue;
                        AutomationElement approvalRow = FindListItem(marker, sidebar);
                        if (approvalRow == null) continue;
                        string title = ReadNavigationTitle(approvalRow);
                        if (title != null && !IsApprovalLabel(title)) titles.Add(title);
                    } catch (ElementNotAvailableException) { }
                      catch (COMException) { }
                }
            } catch (ElementNotAvailableException) { Windows[window] = null; }
              catch (COMException) { Windows[window] = null; }
        }
        return titles;
    }

    private static bool IsApprovalLabel(string text)
    {
        return ApprovalLabels.Contains((text ?? "").Trim(), StringComparer.OrdinalIgnoreCase);
    }

    private static AutomationElement FindListItem(AutomationElement element, AutomationElement limit)
    {
        var walker = TreeWalker.ControlViewWalker;
        for (var ancestor = walker.GetParent(element); ancestor != null && !Automation.Compare(ancestor, limit);
             ancestor = walker.GetParent(ancestor)) {
            if (ancestor.Current.ControlType == ControlType.ListItem)
                return ancestor;
        }
        return null;
    }

    private static string ApprovalSuffix(string name)
    {
        return ApprovalLabels.FirstOrDefault(suffix => name.TrimEnd().EndsWith(suffix, StringComparison.OrdinalIgnoreCase));
    }

    private static string ReadApprovalTitle(AutomationElement row)
    {
        string name = (row.Current.Name ?? "").Trim();
        if (IsApprovalLabel(row.Current.ItemStatus))
            return ReadNavigationTitle(row);

        string approval = ApprovalSuffix(name);
        if (approval == null) return null;
        string title = name.Substring(0, name.Length - approval.Length).TrimEnd();
        if (title.Length == 0) return null;

        var condition = new AndCondition(Button, new PropertyCondition(AutomationElement.NameProperty, title));
        return row.FindFirst(TreeScope.Descendants, condition) != null ? title : null;
    }

    private static string ReadNavigationTitle(AutomationElement row)
    {
        // Status text must be paired with a conversation button inside the same list item.
        string matched = null;
        foreach (AutomationElement button in row.FindAll(TreeScope.Descendants, Button)) {
            var classes = (button.Current.ClassName ?? "").Split(' ');
            if (!classes.Contains("sidebar-item", StringComparer.Ordinal)) continue;
            var parentRow = FindListItem(button, row);
            if (parentRow != null) continue;  // The button belongs to a nested conversation row.
            var title = (button.Current.Name ?? "").Trim();
            if (title.Length == 0) continue;
            if (matched != null) return null;
            matched = title;
        }
        return matched;
    }
}
