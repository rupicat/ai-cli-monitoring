// Exercise the watcher's native event path with one controlled Windows accessibility provider.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Automation.Peers;
using System.Windows.Controls;
using System.Windows.Interop;
using System.Windows.Threading;

internal class ApprovalFixture
{
    private class Panel : StackPanel {
        protected override AutomationPeer OnCreateAutomationPeer() { return new PanelPeer(this); }
    }
    private class PanelPeer : FrameworkElementAutomationPeer {
        public PanelPeer(Panel panel) : base(panel) { }
        protected override string GetClassNameCore() { return ((Panel)Owner).Name; }
        protected override AutomationControlType GetAutomationControlTypeCore() { return AutomationControlType.Group; }
    }
    private class Sidebar : Panel {
        protected override AutomationPeer OnCreateAutomationPeer() { return new SidebarPeer(this); }
    }
    private class SidebarPeer : PanelPeer {
        public SidebarPeer(Sidebar panel) : base(panel) { }
        protected override string GetClassNameCore() { return "app-shell-left-panel"; }
    }
    private class Nav : Button {
        protected override AutomationPeer OnCreateAutomationPeer() { return new NavPeer(this); }
    }
    private class NavPeer : ButtonAutomationPeer {
        public NavPeer(Button button) : base(button) { }
        protected override string GetClassNameCore() { return "sidebar-item"; }
    }

    [DllImport("user32.dll")]
    private static extern void NotifyWinEvent(uint kind, IntPtr hwnd, int objectId, int childId);

    [STAThread]
    public static int Main(string[] args)
    {
        if (args.Length == 1) {
            uint owner = uint.Parse(args[0]);
            int code = 1;
            var worker = new Thread(() => code = CodexApprovalWatch.Run(() => new HashSet<uint> { owner }));
            worker.SetApartmentState(ApartmentState.MTA);
            worker.Start();
            worker.Join();
            return code;
        }

        var root = new Panel();
        AutomationProperties.SetAutomationId(root, "root");
        var group = new Sidebar();
        root.Children.Add(group);
        var list = new ListBox();
        group.Children.Add(list);
        var row = new ListBoxItem { Content = new Nav { Content = "Row test" } };
        AutomationProperties.SetName(row, "Row test");
        list.Items.Add(row);
        var badgeGroup = new StackPanel();
        badgeGroup.Children.Add(new Nav { Content = "Badge test" });
        var badgeRow = new ListBoxItem { Content = badgeGroup };
        list.Items.Add(badgeRow);
        var badge = new TextBlock { Text = "!" };
        AutomationProperties.SetName(badge, "승인 필요");
        var window = new Window { Content = root, Title = "Approval watcher check", Width = 260, Height = 140, ShowActivated = false };
        var expected = new[] { "", "Row test", "", "Badge test", "" };
        int step = 0;
        var start = new ProcessStartInfo(Assembly.GetExecutingAssembly().Location, Process.GetCurrentProcess().Id.ToString()) {
            UseShellExecute = false, CreateNoWindow = true, RedirectStandardInput = true, RedirectStandardOutput = true
        };
        var timeout = new DispatcherTimer { Interval = TimeSpan.FromSeconds(15) };
        timeout.Tick += (s, e) => window.Close();
        using (var watcher = new Process { StartInfo = start }) {
            watcher.OutputDataReceived += (s, e) => {
                if (e.Data == null) return;
                window.Dispatcher.BeginInvoke(new Action(() => {
                    string title = Encoding.UTF8.GetString(Convert.FromBase64String(e.Data));
                    if (step >= expected.Length || title != expected[step]) { window.Close(); return; }
                    Console.WriteLine("Step {0}: {1}", step, title.Length == 0 ? "(clear)" : title);
                    step++;
                    switch (step) {
                        case 1:
                            // Hook before paint, without a subsequent WinEvent.
                            watcher.StandardInput.WriteLine("status");
                            watcher.StandardInput.Flush();
                            var paint = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(600) };
                            paint.Tick += (sender, args2) => {
                                paint.Stop();
                                AutomationProperties.SetName(row, "Row test Needs approval");
                            };
                            paint.Start();
                            return;
                        case 2: AutomationProperties.SetName(row, "Row test"); break;
                        case 3: badgeGroup.Children.Add(badge); break;
                        case 4: badgeGroup.Children.Remove(badge); break;
                        default: window.Close(); return;
                    }
                    window.UpdateLayout();
                    // Publish the same client name/reorder notifications used by the Chromium sidebar.
                    NotifyWinEvent(step <= 2 ? 0x800cU : 0x8004U, new WindowInteropHelper(window).Handle, -4, 0);
                }));
            };
            window.ContentRendered += (s, e) => {
                watcher.Start();
                watcher.BeginOutputReadLine();
                timeout.Start();
            };
            window.ShowDialog();
            timeout.Stop();
            watcher.StandardInput.Close();
            if (!watcher.WaitForExit(3000)) { watcher.Kill(); watcher.WaitForExit(); }
            if (step != expected.Length || watcher.ExitCode != 0) {
                Console.Error.WriteLine("Expected step {0} of {1}; watcher exit {2}", step, expected.Length, watcher.ExitCode);
                return 1;
            }
        }
        return 0;
    }
}
