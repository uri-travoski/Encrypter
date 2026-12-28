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
    private readonly TabControl pages = new TabControl();
    private readonly Label status = new Label { Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleLeft };
    private readonly ProgressBar progress = new ProgressBar { Style = ProgressBarStyle.Marquee, Width = 120 };
    private readonly Button updateCheck = ActionButton("Check for updates", 190);
    private bool running;
    private Version pendingUpdate;

    private readonly Panel header = new Panel { Dock = DockStyle.Top, Height = 60, BackColor = Color.White };
    private readonly Panel workspace = new Panel { Dock = DockStyle.Fill, AutoScroll = true };
    private readonly Panel sidebar = new Panel { Dock = DockStyle.Left, Width = 250, BackColor = Color.White };
    private readonly Panel card = new Panel { BackColor = Color.White };
    private readonly TextBox search = new TextBox { AccessibleName = "Search vaults", BorderStyle = BorderStyle.None };
    private readonly ListBox vaults = new ListBox { BorderStyle = BorderStyle.None, HorizontalScrollbar = true };
    private readonly List<string> folders = new List<string>();
    private readonly List<TextBox> snapshotInputs = new List<TextBox>();
    private readonly List<TextBox> secrets = new List<TextBox>();
    private readonly Button[] navigation = new Button[3];
    private readonly Button toggle = ActionButton("\u2630", 40);
    private bool? sidebarVisible;
    private int currentPage;

    private static Button ActionButton(string title, int width)
    {
        var button = new Button {
            Text = title, Width = width, Height = 38, FlatStyle = FlatStyle.Flat,
            BackColor = Color.White, UseMnemonic = false, Cursor = Cursors.Hand
        };
        button.FlatAppearance.BorderColor = Color.FromArgb(217, 226, 236);
        button.FlatAppearance.MouseOverBackColor = Color.FromArgb(237, 243, 249);
        return button;
    }

    private Label Caption(string text, int size, bool bold, bool centered)
    {
        return new Label {
            Text = text, UseMnemonic = false, AutoEllipsis = true,
            Font = new Font(Font.FontFamily, size, bold ? FontStyle.Bold : FontStyle.Regular, GraphicsUnit.Pixel),
            TextAlign = centered ? ContentAlignment.MiddleCenter : ContentAlignment.MiddleLeft,
            ForeColor = bold ? Color.FromArgb(21, 36, 58) : Color.FromArgb(82, 100, 119)
        };
    }

    private static void Place(Control parent, Control child, int x, int y, int width, int height)
    {
        child.SetBounds(x, y, width, height);
        parent.Controls.Add(child);
    }

    private void AddVaultActions(Control parent, int x, int y)
    {
        var create = ActionButton("+  New Vault", 110);
        create.Click += delegate { ShowTools(0, null); };
        var open = ActionButton("Open Vault", 110);
        open.Click += delegate {
            using (var picker = new FolderBrowserDialog { Description = "Open encrypted snapshot", ShowNewFolderButton = false })
                if (picker.ShowDialog(this) == DialogResult.OK)
                    SelectFolder(picker.SelectedPath);
        };
        Place(parent, create, x, y, 110, 38);
        Place(parent, open, x + 116, y, 110, 38);
    }

    private void SelectFolder(string path)
    {
        if (!folders.Exists(item => String.Equals(item, path, StringComparison.OrdinalIgnoreCase)))
            folders.Add(path);
        search.Clear();
        FilterFolders();
        vaults.SelectedIndex = folders.FindIndex(item => String.Equals(item, path, StringComparison.OrdinalIgnoreCase));
        Navigate(0);
    }

    private void FilterFolders()
    {
        vaults.Items.Clear();
        foreach (string folder in folders)
            if (folder.IndexOf(search.Text.Trim(), StringComparison.OrdinalIgnoreCase) >= 0)
                vaults.Items.Add(folder);
        if (vaults.Items.Count > 0)
            vaults.SelectedIndex = 0;
        else
            Navigate(0);
    }

    private void LayoutWorkspace()
    {
        sidebar.Visible = currentPage == 0 && (sidebarVisible ?? ClientSize.Width >= 745);
        card.Left = Math.Max(0, (workspace.ClientSize.Width - card.Width) / 2);
        card.Top = Math.Max(0, (workspace.ClientSize.Height - card.Height) / 2);
    }

    private void ClearCard()
    {
        foreach (var secret in secrets)
            secret.Clear();
        card.Controls.Remove(pages);
        card.Controls.Remove(updateCheck);
        while (card.Controls.Count > 0)
            card.Controls[0].Dispose();
    }

    private void Navigate(int index)
    {
        currentPage = index;
        ClearCard();
        toggle.Visible = index == 0;
        for (int i = 0; i < navigation.Length; i++)
        {
            navigation[i].BackColor = i == index ? Color.White : navigation[i].Parent.BackColor;
            navigation[i].ForeColor = i == index ? Color.FromArgb(20, 84, 174) : ForeColor;
            navigation[i].FlatAppearance.BorderSize = i == index ? 1 : 0;
        }
        if (index == 0)
            ShowVault();
        else
        {
            card.Size = new Size(620, index == 1 ? 275 : 215);
            Place(card, Caption(navigation[index].Text, 24, true, false), 28, 24, 560, 36);
            if (index == 1)
            {
                Place(card, Caption("Local", 14, true, false), 28, 72, 120, 26);
                Place(card, Caption("Local snapshots", 16, true, false), 28, 110, 560, 26);
                Place(card, Caption("Verify or restore an existing Encrypter snapshot with its password or recovery kit.", 14, false, false), 28, 139, 560, 44);
                var tools = ActionButton("Open snapshot tools", 180);
                tools.Click += delegate { ShowTools(1, vaults.SelectedItem as string); };
                Place(card, tools, 28, 195, 180, 38);
            }
            else
            {
                Place(card, Caption("Updates", 16, true, false), 28, 75, 560, 25);
                Place(card, Caption("Encrypter " + typeof(Program).Assembly.GetName().Version.ToString(3), 14, false, false), 28, 103, 560, 25);
                Place(card, updateCheck, 28, 147, 190, 38);
            }
        }
        LayoutWorkspace();
    }

    private void ShowVault()
    {
        card.Size = new Size(504, 300);
        var badge = new Panel { BackColor = Color.FromArgb(233, 242, 255) };
        badge.Paint += delegate(object sender, PaintEventArgs e) {
            e.Graphics.SmoothingMode = System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
            using (var pen = new Pen(Color.FromArgb(38, 100, 190), 3))
                e.Graphics.DrawPolygon(pen, new[] { new Point(24,32), new Point(42,32), new Point(48,38),
                    new Point(72,38), new Point(72,65), new Point(24,65) });
        };
        using (var circle = new System.Drawing.Drawing2D.GraphicsPath())
        {
            circle.AddEllipse(0, 0, 96, 96);
            badge.Region = new Region(circle);
        }
        Place(card, badge, 204, 26, 96, 96);
        string folder = vaults.SelectedItem as string;
        if (folder == null)
        {
            bool filtered = search.Text.Trim().Length > 0;
            Place(card, Caption(filtered ? "No matching vaults" : "Add your first vault", 30, true, true), 14, 135, 476, 42);
            if (filtered)
            {
                var clear = ActionButton("Clear search", 130);
                clear.Click += delegate { search.Clear(); };
                Place(card, clear, 187, 210, 130, 38);
                return;
            }
            Place(card, Caption("Create an encrypted snapshot or open an existing one.", 14, false, true), 12, 185, 480, 26);
            AddVaultActions(card, 139, 228);
            return;
        }
        Place(card, Caption(new DirectoryInfo(folder).Name, 30, true, true), 14, 135, 476, 42);
        Place(card, Caption(folder, 14, false, true), 12, 185, 480, 26);
        string[] actions = { "Verify", "Restore", "Recover" };
        for (int i = 0; i < actions.Length; i++)
        {
            int operation = i + 1;
            var action = ActionButton(actions[i], 110);
            action.Click += delegate { ShowTools(operation, folder); };
            Place(card, action, 79 + i * 118, 228, 110, 38);
        }
    }

    private void ShowTools(int operation, string folder)
    {
        if (currentPage != 1)
            Navigate(1);
        ClearCard();
        card.Size = new Size(650, 422);
        Place(card, Caption("Local snapshots", 24, true, false), 24, 16, 400, 40);
        var back = ActionButton("Back", 90);
        back.Click += delegate { Navigate(1); };
        Place(card, back, 534, 16, 90, 38);
        foreach (var input in snapshotInputs)
            input.Text = folder ?? "";
        pages.SelectedIndex = operation;
        Place(card, pages, 24, 72, 602, 328);
        LayoutWorkspace();
    }

    internal SnapshotWindow()
    {
        Text = "Encrypter";
        ClientSize = new Size(1120, 720);
        MinimumSize = new Size(690, 575);
        StartPosition = FormStartPosition.CenterScreen;
        Font = new Font("Segoe UI", 10);
        BackColor = Color.FromArgb(245, 247, 250);
        ForeColor = Color.FromArgb(36, 50, 71);
        Icon = System.Drawing.Icon.ExtractAssociatedIcon(Application.ExecutablePath);

        var footer = new Panel { Dock = DockStyle.Bottom, Height = 38, BackColor = Color.White, Padding = new Padding(14, 8, 14, 8) };
        progress.Dock = DockStyle.Right;
        progress.Visible = false;
        footer.Controls.Add(status);
        footer.Controls.Add(progress);
        Controls.Add(workspace);
        Controls.Add(sidebar);
        Controls.Add(header);
        Controls.Add(footer);
        workspace.Controls.Add(card);
        card.SizeChanged += delegate {
            using (var shape = new System.Drawing.Drawing2D.GraphicsPath())
            {
                shape.AddArc(0, 0, 38, 38, 180, 90);
                shape.AddArc(card.Width - 38, 0, 38, 38, 270, 90);
                shape.AddArc(card.Width - 38, card.Height - 38, 38, 38, 0, 90);
                shape.AddArc(0, card.Height - 38, 38, 38, 90, 90);
                shape.CloseFigure();
                card.Region = new Region(shape);
            }
        };
        toggle.AccessibleName = "Toggle vault sidebar";
        toggle.Click += delegate { sidebarVisible = !sidebar.Visible; LayoutWorkspace(); };
        Place(header, toggle, 14, 11, 40, 38);
        Place(header, Caption("Encrypter", 15, true, false), 64, 10, 110, 40);
        var nav = new Panel { BackColor = Color.FromArgb(238, 242, 247) };
        Place(header, nav, (header.Width - 356) / 2, 8, 356, 44);
        header.Resize += delegate { nav.Left = (header.Width - nav.Width) / 2; };
        string[] titles = { "Vaults", "Backups & Restore", "Settings" };
        int left = 3;
        for (int i = 0; i < titles.Length; i++)
        {
            int index = i;
            int width = i == 1 ? 166 : 92;
            navigation[i] = ActionButton(titles[i], width);
            navigation[i].Click += delegate { Navigate(index); };
            Place(nav, navigation[i], left, 3, width, 38);
            left += width;
        }
        Place(sidebar, Caption("Vaults", 16, true, false), 12, 15, 226, 26);
        AddVaultActions(sidebar, 12, 52);
        var searchBox = new Panel { BorderStyle = BorderStyle.FixedSingle };
        Place(sidebar, searchBox, 12, 102, 226, 38);
        Place(searchBox, search, 8, 9, 208, 22);
        var placeholder = Caption("Search vaults", 14, false, false);
        Place(searchBox, placeholder, 8, 5, 208, 26);
        placeholder.BringToFront();
        placeholder.Click += delegate { search.Focus(); };
        search.Enter += delegate { placeholder.Hide(); };
        search.Leave += delegate { placeholder.Visible = search.Text.Length == 0; };
        search.TextChanged += delegate { FilterFolders(); };
        Place(sidebar, vaults, 12, 155, 226, sidebar.Height - 170);
        vaults.Anchor = AnchorStyles.Top | AnchorStyles.Bottom | AnchorStyles.Left;
        vaults.SelectedIndexChanged += delegate { Navigate(0); };
        workspace.Resize += delegate { LayoutWorkspace(); };
        pages.SelectedIndexChanged += delegate { foreach (var secret in secrets) secret.Clear(); };
        Navigate(0);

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
        FormClosed += delegate { pages.Dispose(); updateCheck.Dispose(); };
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
        updateCheck.Text = "Check for updates";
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
        if (tab != "Create")
            snapshotInputs.Add(paths[0].Input);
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

    private TextBox PasswordField(string name)
    {
        var input = new TextBox { UseSystemPasswordChar = true, Dock = DockStyle.Fill, AccessibleName = name };
        secrets.Add(input);
        return input;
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
        workspace.Enabled = false;
        header.Enabled = false;
        progress.Visible = true;
        status.Text = "Working...";

        try
        {
            Result result = await Task.Run(() => SnapshotCli.Run(args.ToArray(), secret));
            if (result.Code == 0)
            {
                SelectFolder(args[operation == "create" ? 2 : 1]);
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
            workspace.Enabled = true;
            header.Enabled = true;
            if (pendingUpdate != null)
            {
                Version latest = pendingUpdate;
                pendingUpdate = null;
                OfferUpdate(latest);
            }
        }
    }
}
