// Runs in Windows PowerShell outside the private Python runtime.
using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;

public sealed class Shutdown : Form {
    [DllImport("kernel32.dll")] static extern uint WaitForSingleObject(IntPtr handle, uint ms);
    [DllImport("kernel32.dll")] static extern bool TerminateProcess(IntPtr handle, uint code);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr hwnd);
    [DllImport("kernel32.dll")] static extern long GetTickCount64();

    readonly IntPtr[] processes;
    readonly string setup = Environment.GetEnvironmentVariable("EMPREMOTE_SETUP");
    readonly Timer timer = new Timer { Interval = 100 };
    readonly Label step = new Label { Dock = DockStyle.Top, Height = 36 };
    readonly ListBox list = new ListBox { Dock = DockStyle.Fill, HorizontalScrollbar = true };
    readonly Button force = new Button { Text = "Force Quit", Dock = DockStyle.Bottom, Height = 36 };
    readonly StreamReader input = new StreamReader(Console.OpenStandardInput());
    Task<string> read;
    object[] rows = new object[0];
    int current;
    Process installer;
    IntPtr wizard;
    bool finished;

    public static void Run(IntPtr[] handles) {
        Application.SetUnhandledExceptionMode(UnhandledExceptionMode.ThrowException);
        Application.EnableVisualStyles();
        Application.Run(new Shutdown(handles));
    }

    Shutdown(IntPtr[] handles) {
        processes = handles;
        Text = "Closing EmpRemote";
        Font = SystemFonts.MessageBoxFont;
        ClientSize = new Size(500, 230);
        MinimumSize = new Size(400, 200);
        Padding = new Padding(12);
        StartPosition = FormStartPosition.CenterScreen;
        ControlBox = false;
        Controls.AddRange(new Control[] { list, step, force });
        force.Click += Confirm;
        FormClosing += (s,e) => e.Cancel = !finished;
        read = input.ReadLineAsync();
        step.Text = "Stopping background work";
        timer.Tick += RefreshState;
        Shown += (s,e) => { Activate(); Console.WriteLine("Ready"); timer.Start(); };
    }

    void Confirm(object sender, EventArgs args) {
        timer.Stop();
        var answer = MessageBox.Show(this,
            "Unsaved changes and in-progress writes may be lost. Force EmpRemote to quit?",
            "Force Quit", MessageBoxButtons.YesNo, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2);
        if (answer == DialogResult.Yes) {
            foreach (var handle in processes)
                if (WaitForSingleObject(handle, 0) == 258) TerminateProcess(handle, 1);
        }
        timer.Start();
    }

    protected override void WndProc(ref Message m) {
        if (m.Msg == 0x8001) wizard = m.WParam;
        base.WndProc(ref m);
    }

    void Finish() {
        timer.Stop();
        finished = true;
        Close();
    }

    void RefreshState(object sender, EventArgs args) {
        if (installer != null) {
            if (IsWindowVisible(wizard)) Finish();
            else if (installer.HasExited) {
                timer.Stop();
                MessageBox.Show(this, "Setup exited before showing its window. Exit code " + installer.ExitCode,
                    "EmpRemote setup", MessageBoxButtons.OK, MessageBoxIcon.Error);
                Finish();
            }
            return;
        }
        while (read != null && read.IsCompleted) {
            var line = read.Result;
            if (line == null) { read = null; break; }
            var state = new JavaScriptSerializer().Deserialize<object[]>(line);
            step.Text = (string)state[0];
            rows = (object[])state[1];
            read = input.ReadLineAsync();
        }
        while (current < processes.Length && WaitForSingleObject(processes[current], 0) == 0) {
            current++;
            read = null;
            step.Text = "Waiting for packaged launcher";
            rows = new object[] { new object[] { "EmpRemote launcher", GetTickCount64() } };
        }
        if (current == processes.Length) {
            if (String.IsNullOrEmpty(setup)) { Finish(); return; }
            timer.Stop();
            force.Visible = false;
            list.Items.Clear();
            step.Text = "Starting verified installer";
            Refresh();
            installer = Process.Start(new ProcessStartInfo(setup, "/EmpRemoteWindow=" + Handle.ToInt64()) {
                UseShellExecute = true, ErrorDialog = true, ErrorDialogParentHandle = Handle
            });
            timer.Start();
            return;
        }
        list.BeginUpdate();
        // Preserve scrolling when many workers are draining at once.
        long now = GetTickCount64();
        for (int i = 0; i < rows.Length; i++) {
            var row = (object[])rows[i];
            long seconds = (now - Convert.ToInt64(row[1])) / 1000;
            string text = String.Format("{0:00}:{1:00}   {2}", seconds / 60, seconds % 60, row[0]);
            if (i == list.Items.Count) list.Items.Add(text);
            else if ((string)list.Items[i] != text) list.Items[i] = text;
        }
        while (list.Items.Count > rows.Length) list.Items.RemoveAt(list.Items.Count - 1);
        list.EndUpdate();
    }
}
