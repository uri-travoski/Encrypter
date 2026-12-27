using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Text;
using System.Threading.Tasks;
using System.Windows.Forms;

internal static class Program
{
    [STAThread]
    private static int Main(string[] args)
    {
        // Framework Process creates an autoflushing stdin writer using this
        // encoding. A BOM-free UTF-16 setting emits nothing before raw writes
        // and avoids changing the Windows console code page.
        Console.InputEncoding = new UnicodeEncoding(false, false);
        if (args.Length == 1 && args[0] == "--self-test")
        {
            try { return ReleaseUpdates.SelfTest() && TestSnapshotCli() ? 0 : 1; }
            catch (Exception) { return 1; }
        }

        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        Application.Run(new SnapshotWindow());
        return 0;
    }

    private static bool TestSnapshotCli()
    {
        string version = typeof(Program).Assembly.GetName().Version.ToString(3);
        Result check = SnapshotCli.Run(new[] { "--version" }, null);
        if (check.Code != 0 || check.Output.Trim() != "encrypter " + version)
            return false;

        string root = Path.Combine(Path.GetTempPath(), "Encrypter check " + Guid.NewGuid().ToString("N"));
        string source = Path.Combine(root, "original folder");
        Directory.CreateDirectory(source);
        try
        {
            const string password = "test p\u00e4ssword \u03a9";
            const string filename = "t\u00e9st data.txt";
            const string contents = "Encrypter test fixture.";
            File.WriteAllText(Path.Combine(source, filename), contents);
            string vault = Path.Combine(root, "encrypted snapshot");
            string kit = Path.Combine(root, "offline kit");
            string restored = Path.Combine(root, "restored folder");
            string recovered = Path.Combine(root, "recovered folder");
            return SnapshotCli.Run(new[] { "create", source, vault, kit }, password).Code == 0
                && SnapshotCli.Run(new[] { "verify", vault }, password).Code == 0
                && SnapshotCli.Run(new[] { "verify", vault }, "incorrect").Code != 0
                && SnapshotCli.Run(new[] { "restore", vault, restored }, password).Code == 0
                && SnapshotCli.Run(new[] { "recover", vault, recovered, kit }, null).Code == 0
                && File.ReadAllText(Path.Combine(restored, filename)) == contents
                && File.ReadAllText(Path.Combine(recovered, filename)) == contents
                && File.ReadAllText(Path.Combine(source, filename)) == contents;
        }
        finally
        {
            Directory.Delete(root, true);
        }
    }

}

internal sealed class Result
{
    internal int Code;
    internal string Output;
    internal string Error;
}

internal static class SnapshotCli
{
    internal static Result Run(string[] args, string password)
    {
        string executable = Path.Combine(Application.StartupPath, "vault.exe");
        if (!File.Exists(executable))
            throw new IOException("The snapshot CLI is missing.");

        using (var process = new Process())
        {
            process.StartInfo = new ProcessStartInfo
            {
                FileName = executable,
                Arguments = string.Join(" ", Array.ConvertAll(args, Quote)),
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardInput = true,
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                StandardOutputEncoding = Encoding.UTF8,
                StandardErrorEncoding = Encoding.UTF8
            };
            process.Start();
            Task<string> output = process.StandardOutput.ReadToEndAsync();
            Task<string> error = process.StandardError.ReadToEndAsync();
            IOException inputError = null;
            try
            {
                // The CLI reads UTF-8 directly from the pipe.
                using (Stream input = process.StandardInput.BaseStream)
                {
                    if (password != null)
                    {
                        byte[] bytes = Encoding.UTF8.GetBytes(password);
                        try
                        {
                            input.Write(bytes, 0, bytes.Length);
                            input.WriteByte(10);
                        }
                        finally { Array.Clear(bytes, 0, bytes.Length); }
                    }
                }
            }
            catch (IOException failure) { inputError = failure; }

            process.WaitForExit();
            if (inputError != null && process.ExitCode == 0)
                throw inputError;
            return new Result
            {
                Code = process.ExitCode,
                Output = output.GetAwaiter().GetResult(),
                Error = error.GetAwaiter().GetResult()
            };
        }
    }

    private static string Quote(string argument)
    {
        var quoted = new StringBuilder("\"");
        int slashes = 0;
        foreach (char character in argument)
        {
            if (character == '\\')
            {
                slashes++;
                continue;
            }
            quoted.Append('\\', character == '"' ? slashes * 2 + 1 : slashes);
            quoted.Append(character);
            slashes = 0;
        }
        quoted.Append('\\', slashes * 2);
        quoted.Append('"');
        return quoted.ToString();
    }
}

internal enum PathType
{
    Directory,
    File,
    NewDirectory,
    NewFile
}

internal sealed class PathField
{
    internal readonly TextBox Input = new TextBox { Dock = DockStyle.Fill };
    internal readonly string Label;
    internal readonly PathType Type;
    private readonly string suggestion;

    internal PathField(string label, PathType type, string suggestion = "")
    {
        Label = label;
        Type = type;
        this.suggestion = suggestion;
        Input.AccessibleName = label;
    }

    internal string Resolve()
    {
        if (string.IsNullOrWhiteSpace(Input.Text))
            throw new ArgumentException("Enter a path for " + Label.ToLowerInvariant() + ".");
        string path = Path.GetFullPath(Input.Text);
        if (Type == PathType.Directory && !Directory.Exists(path))
            throw new ArgumentException(Label + " must be an existing folder.");
        if (Type == PathType.File && !File.Exists(path))
            throw new ArgumentException(Label + " must be an existing file.");
        if ((Type == PathType.NewDirectory || Type == PathType.NewFile)
            && (Directory.Exists(path) || File.Exists(path)))
            throw new ArgumentException(Label + " already exists. Choose a new name.");
        return path;
    }

    internal void Browse(IWin32Window owner)
    {
        if (Type == PathType.Directory || Type == PathType.NewDirectory)
        {
            using (var dialog = new FolderBrowserDialog
            {
                Description = Type == PathType.NewDirectory ? "Choose a parent for " + Label.ToLowerInvariant() : Label,
                ShowNewFolderButton = false
            })
            {
                if (dialog.ShowDialog(owner) == DialogResult.OK)
                    Input.Text = Type == PathType.NewDirectory ? Path.Combine(dialog.SelectedPath, suggestion) : dialog.SelectedPath;
            }
        }
        else if (Type == PathType.NewFile)
        {
            using (var dialog = new SaveFileDialog
            {
                Title = Label, FileName = suggestion, Filter = "All files|*.*",
                CheckPathExists = true, OverwritePrompt = false, AddExtension = false
            })
            {
                if (dialog.ShowDialog(owner) == DialogResult.OK)
                    Input.Text = dialog.FileName;
            }
        }
        else
        {
            using (var dialog = new OpenFileDialog { Title = Label, CheckFileExists = true, Filter = "All files|*.*" })
            {
                if (dialog.ShowDialog(owner) == DialogResult.OK)
                    Input.Text = dialog.FileName;
            }
        }
    }
}

internal sealed class SnapshotWindow : Form
{
    private readonly TabControl pages = new TabControl { Dock = DockStyle.Fill };
    private readonly Label status = new Label { Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleLeft };
    private readonly ProgressBar progress = new ProgressBar { Style = ProgressBarStyle.Marquee, Width = 120 };
    private readonly Button updateCheck = new Button { Text = "Check for updates...", AutoSize = true, Anchor = AnchorStyles.Right };
    private bool running;
    private Version pendingUpdate;

    internal SnapshotWindow()
    {
        Text = "Encrypter";
        ClientSize = new Size(680, 380);
        MinimumSize = new Size(545, 395);
        StartPosition = FormStartPosition.CenterScreen;
        AutoScaleMode = AutoScaleMode.Dpi;
        Font = SystemFonts.MessageBoxFont;
        Icon = System.Drawing.Icon.ExtractAssociatedIcon(Application.ExecutablePath);

        var body = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 1, RowCount = 3, Padding = new Padding(16) };
        body.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        body.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        body.RowStyles.Add(new RowStyle(SizeType.Absolute, 38));
        var heading = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 2, AutoSize = true };
        heading.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        heading.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        heading.Controls.Add(new Label
        {
            Text = "Encrypted snapshots", AutoSize = true,
            Font = new Font(Font.FontFamily, 18, FontStyle.Bold), Margin = new Padding(3, 0, 3, 12)
        }, 0, 0);
        heading.Controls.Add(updateCheck, 1, 0);
        body.Controls.Add(heading, 0, 0);
        body.Controls.Add(pages, 0, 1);
        var footer = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 2 };
        footer.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        footer.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        footer.Controls.Add(status, 0, 0);
        footer.Controls.Add(progress, 1, 0);
        progress.Visible = false;
        body.Controls.Add(footer, 0, 2);
        Controls.Add(body);

        AddPage("Create", "Create an encrypted copy and save the recovery kit separately. The source stays in place.",
            "Create snapshot", true,
            new PathField("Source folder", PathType.Directory),
            new PathField("New snapshot folder", PathType.NewDirectory, "EncryptedVault"),
            new PathField("New recovery kit file", PathType.NewFile, "RecoveryKit.encrypter"));
        AddPage("Verify", "Check the snapshot for damage.",
            "Verify snapshot", true, new PathField("Snapshot folder", PathType.Directory));
        AddPage("Restore", "Restore files with your password into a new folder.",
            "Restore files", true,
            new PathField("Snapshot folder", PathType.Directory),
            new PathField("New output folder", PathType.NewDirectory, "Restored"));
        AddPage("Recover", "Restore files with your recovery kit into a new folder.",
            "Recover files", false,
            new PathField("Snapshot folder", PathType.Directory),
            new PathField("New output folder", PathType.NewDirectory, "Recovered"),
            new PathField("Recovery kit file", PathType.File));

        updateCheck.Click += async delegate { await CheckForUpdates(true); };
        Shown += async delegate { await CheckForUpdates(false); };
        FormClosing += delegate(object sender, FormClosingEventArgs args)
        {
            if (running)
            {
                args.Cancel = true;
                status.Text = "Wait for the current operation before closing.";
            }
        };
    }

    private async Task CheckForUpdates(bool manual)
    {
        if (!updateCheck.Enabled)
            return;
        updateCheck.Enabled = false;
        updateCheck.Text = "Checking for updates...";
        Version latest = null;
        bool checkedRecently = false;
        try
        {
            latest = await Task.Run(() =>
            {
                if (!manual && ReleaseUpdates.CheckedRecently())
                {
                    checkedRecently = true;
                    return null;
                }
                return ReleaseUpdates.Check();
            });
        }
        catch (Exception)
        {
            // Update checks do not prevent offline snapshot operations.
        }
        if (IsDisposed || Disposing)
            return;
        updateCheck.Enabled = true;
        updateCheck.Text = "Check for updates...";
        if (checkedRecently)
            return;

        Version installed = typeof(Program).Assembly.GetName().Version;
        if (ReleaseUpdates.IsNewer(latest, installed))
        {
            if (running)
                pendingUpdate = latest;
            else
                OfferUpdate(latest);
        }
        else if (manual && latest == null)
        {
            OpenReleasePage("Encrypter could not check releases automatically. If the repository is private, sign in to GitHub with an account that has access. Open the releases page?",
                ReleaseUpdates.ReleasesPage);
        }
        else if (manual)
        {
            MessageBox.Show(this, "No newer release was found.", "Encrypter updates", MessageBoxButtons.OK, MessageBoxIcon.Information);
        }
    }

    private void OfferUpdate(Version latest)
    {
        OpenReleasePage("Encrypter " + latest.ToString(3) + " is available. Open the GitHub release page to review and download it?",
            ReleaseUpdates.LatestReleasePage);
    }

    private void OpenReleasePage(string message, string url)
    {
        DialogResult answer = MessageBox.Show(this, message, "Encrypter updates",
            MessageBoxButtons.YesNo, MessageBoxIcon.Information, MessageBoxDefaultButton.Button2);
        if (answer != DialogResult.Yes)
            return;
        try
        {
            Process.Start(new ProcessStartInfo { FileName = url, UseShellExecute = true });
        }
        catch (System.ComponentModel.Win32Exception)
        {
            status.Text = "Encrypter could not open your web browser.";
        }
    }

    private void AddPage(string tab, string description, string action, bool needsPassword, params PathField[] paths)
    {
        var page = new TabPage(tab) { AutoScroll = true };
        var fields = new TableLayoutPanel { ColumnCount = 3, AutoSize = true, Dock = DockStyle.Top, Padding = new Padding(12) };
        fields.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        fields.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        fields.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        var hint = new Label { Text = description, AutoSize = true, MaximumSize = new Size(500, 0), Margin = new Padding(3, 3, 3, 14) };
        fields.Controls.Add(hint, 0, 0);
        fields.SetColumnSpan(hint, 3);
        int row = 1;
        foreach (PathField field in paths)
        {
            PathField selected = field;
            var browse = new Button { Text = field.Type == PathType.NewDirectory ? "Choose parent..." : "Browse...", AutoSize = true };
            browse.Click += delegate { selected.Browse(this); };
            AddRow(fields, row++, field.Label, field.Input, browse);
        }

        TextBox password = null;
        TextBox confirmation = null;
        if (needsPassword)
        {
            password = PasswordField("Password");
            AddRow(fields, row++, "Password", password, null);
            if (tab == "Create")
            {
                confirmation = PasswordField("Confirm password");
                AddRow(fields, row++, "Confirm password", confirmation, null);
            }
        }

        var submit = new Button { Text = action, AutoSize = true, Margin = new Padding(3, 12, 3, 3), Anchor = AnchorStyles.Right };
        submit.Click += async delegate { await RunOperation(tab.ToLowerInvariant(), action, paths, password, confirmation); };
        fields.Controls.Add(submit, 1, row);
        fields.SetColumnSpan(submit, 2);
        page.Controls.Add(fields);
        pages.TabPages.Add(page);
    }

    private static TextBox PasswordField(string name)
    {
        return new TextBox { UseSystemPasswordChar = true, Dock = DockStyle.Fill, AccessibleName = name };
    }

    private static void AddRow(TableLayoutPanel fields, int row, string name, Control input, Control browse)
    {
        fields.Controls.Add(new Label { Text = name, AutoSize = true, Anchor = AnchorStyles.Left }, 0, row);
        fields.Controls.Add(input, 1, row);
        if (browse != null)
            fields.Controls.Add(browse, 2, row);
        else
            fields.SetColumnSpan(input, 2);
    }

    private async Task RunOperation(string operation, string action, PathField[] paths, TextBox password, TextBox confirmation)
    {
        if (running)
            return;
        var args = new List<string> { operation };
        string secret = password == null ? null : password.Text;
        try
        {
            foreach (PathField field in paths)
                args.Add(field.Resolve());
            if (secret != null && (secret.Length == 0 || Encoding.UTF8.GetByteCount(secret) > 4096
                || secret.IndexOfAny(new[] { '\r', '\n', '\0' }) >= 0))
                throw new ArgumentException("Enter a password on one line, up to 4,096 UTF-8 bytes.");
            if (confirmation != null && secret != confirmation.Text)
                throw new ArgumentException("The passwords do not match.");
        }
        catch (Exception error)
        {
            status.Text = error.Message;
            return;
        }

        if (password != null)
            password.Clear();
        if (confirmation != null)
            confirmation.Clear();
        running = true;
        pages.Enabled = false;
        progress.Visible = true;
        status.Text = "Working...";

        try
        {
            Result result = await Task.Run(() => SnapshotCli.Run(args.ToArray(), secret));
            if (result.Code == 0)
            {
                switch (operation)
                {
                    case "create": status.Text = "Snapshot verified. The original folder stays in place."; break;
                    case "verify": status.Text = "Snapshot verification passed."; break;
                    case "restore": status.Text = "Files restored."; break;
                    default: status.Text = "Files recovered."; break;
                }
            }
            else
            {
                status.Text = "The operation reported a failure.";
                string details = result.Error.Trim();
                if (details.Length > 1600)
                    details = details.Substring(0, 1600) + "...";
                MessageBox.Show(this, details.Length == 0 ? status.Text : details, action, MessageBoxButtons.OK, MessageBoxIcon.Warning);
            }
        }
        catch (Exception error)
        {
            status.Text = "Encrypter could not run the snapshot command.";
            MessageBox.Show(this, error.Message, action, MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
        finally
        {
            running = false;
            progress.Visible = false;
            pages.Enabled = true;
            if (pendingUpdate != null)
            {
                Version latest = pendingUpdate;
                pendingUpdate = null;
                OfferUpdate(latest);
            }
        }
    }
}
