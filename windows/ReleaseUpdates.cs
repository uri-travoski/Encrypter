using System;
using System.ComponentModel;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Net;
using System.Runtime.Serialization;
using System.Runtime.Serialization.Json;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Xml;

internal static class ReleaseUpdates
{
    private const string ReleaseEndpoint = "repos/uri-travoski/Encrypter/releases/latest";
    private const string ApiAddress = "https://api.github.com/" + ReleaseEndpoint;
    internal const string ReleasesPage = "https://github.com/uri-travoski/Encrypter/releases";
    internal const string LatestReleasePage = ReleasesPage + "/latest";
    private const int MaxResponseLength = 1024 * 1024;
    private static readonly Regex StableTag = new Regex(@"\Av?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\z",
        RegexOptions.CultureInvariant);

    [DataContract]
    private sealed class Release
    {
        [DataMember(Name = "tag_name", IsRequired = true)]
        public string Tag { get; set; }
        [DataMember(Name = "draft", IsRequired = true)]
        public bool Draft { get; set; }
        [DataMember(Name = "prerelease", IsRequired = true)]
        public bool Prerelease { get; set; }
    }

    private static string LastCheckPath
    {
        get
        {
            return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "Encrypter", "last-release-check");
        }
    }

    internal static bool CheckedRecently()
    {
        try
        {
            long ticks;
            DateTime now = DateTime.UtcNow;
            return long.TryParse(File.ReadAllText(LastCheckPath), NumberStyles.None, CultureInfo.InvariantCulture, out ticks)
                && ticks <= now.Ticks && ticks > now.AddDays(-1).Ticks;
        }
        catch (IOException) { return false; }
        catch (UnauthorizedAccessException) { return false; }
    }

    internal static Version Check()
    {
        Version release = ReadRelease(GetPublicRelease()) ?? ReadRelease(GetAuthorizedRelease());
        if (release != null)
        {
            try
            {
                string saved = LastCheckPath;
                Directory.CreateDirectory(Path.GetDirectoryName(saved));
                File.WriteAllText(saved, DateTime.UtcNow.Ticks.ToString(CultureInfo.InvariantCulture));
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }
        return release;
    }

    private static string GetPublicRelease()
    {
        try
        {
            // The .NET Framework can otherwise use legacy protocol defaults.
            ServicePointManager.SecurityProtocol = SecurityProtocolType.Tls12;
            var request = (HttpWebRequest)WebRequest.Create(ApiAddress);
            request.Method = "GET";
            request.UserAgent = "Encrypter-Windows";
            request.Accept = "application/vnd.github+json";
            request.Headers.Add("X-GitHub-Api-Version", "2022-11-28");
            request.AllowAutoRedirect = false;
            request.Timeout = 7000;
            request.ReadWriteTimeout = 7000;
            using (var response = (HttpWebResponse)request.GetResponse())
            {
                if (response.StatusCode != HttpStatusCode.OK || response.ContentLength > MaxResponseLength)
                    return null;
                using (var reader = new StreamReader(response.GetResponseStream(), Encoding.UTF8))
                {
                    var buffer = new char[MaxResponseLength + 1];
                    int length = reader.ReadBlock(buffer, 0, buffer.Length);
                    return length <= MaxResponseLength ? new string(buffer, 0, length) : null;
                }
            }
        }
        catch (WebException exception)
        {
            if (exception.Response != null)
                exception.Response.Close();
            return null;
        }
        catch (IOException) { return null; }
    }

    private static string FindGitHubCli()
    {
        // Explorer can start Encrypter with an older PATH after GitHub CLI is installed.
        foreach (string variable in new[] { "ProgramW6432", "ProgramFiles", "ProgramFiles(x86)" })
        {
            string programFiles = Environment.GetEnvironmentVariable(variable);
            if (!string.IsNullOrEmpty(programFiles))
            {
                string installed = Path.Combine(programFiles, "GitHub CLI", "gh.exe");
                if (File.Exists(installed))
                    return installed;
            }
        }

        string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        if (!string.IsNullOrEmpty(local))
        {
            string winget = Path.Combine(local, @"Microsoft\WinGet\Links\gh.exe");
            if (File.Exists(winget))
                return winget;
        }

        string paths = Environment.GetEnvironmentVariable("PATH") ?? "";
        foreach (string entry in paths.Split(Path.PathSeparator))
        {
            try
            {
                string directory = entry.Trim().Trim('"');
                if (directory.Length == 0 || !Path.IsPathRooted(directory))
                    continue;
                string executable = Path.Combine(directory, "gh.exe");
                if (File.Exists(executable))
                    return executable;
            }
            catch (ArgumentException) { }
        }
        return null;
    }

    private static string GetAuthorizedRelease()
    {
        string gh = FindGitHubCli();
        if (gh == null)
            return null;
        try
        {
            using (var process = new Process())
            {
                process.StartInfo = new ProcessStartInfo
                {
                    FileName = gh,
                    Arguments = "api --hostname github.com " + ReleaseEndpoint + " --jq {tag_name,draft,prerelease}",
                    UseShellExecute = false,
                    CreateNoWindow = true,
                    RedirectStandardOutput = true,
                    RedirectStandardError = true
                };
                process.StartInfo.EnvironmentVariables["GH_PROMPT_DISABLED"] = "1";
                process.StartInfo.EnvironmentVariables["GH_NO_UPDATE_NOTIFIER"] = "1";
                process.StartInfo.EnvironmentVariables["GH_NO_EXTENSION_UPDATE_NOTIFIER"] = "1";
                process.StartInfo.EnvironmentVariables.Remove("GH_DEBUG");
                process.Start();
                Task<string> output = process.StandardOutput.ReadToEndAsync();
                Task stderr = process.StandardError.BaseStream.CopyToAsync(Stream.Null);
                if (!process.WaitForExit(7000))
                {
                    try { process.Kill(); }
                    catch (InvalidOperationException) { }
                    return null;
                }
                if (process.ExitCode != 0 || !Task.WaitAll(new Task[] { output, stderr }, 1000))
                    return null;
                return output.Result.Length <= MaxResponseLength ? output.Result : null;
            }
        }
        catch (Win32Exception) { return null; }
        catch (IOException) { return null; }
        catch (AggregateException) { return null; }
    }

    internal static bool IsNewer(Version release, Version installed)
    {
        return release != null && release.CompareTo(new Version(installed.Major, installed.Minor, installed.Build)) > 0;
    }

    internal static Version ReadRelease(string json)
    {
        if (string.IsNullOrEmpty(json))
            return null;
        try
        {
            using (var bytes = new MemoryStream(Encoding.UTF8.GetBytes(json)))
            {
                var serializer = new DataContractJsonSerializer(typeof(Release));
                var release = (Release)serializer.ReadObject(bytes);
                if (release == null || release.Draft || release.Prerelease || release.Tag == null
                    || !StableTag.IsMatch(release.Tag))
                    return null;
                Version version;
                return Version.TryParse(release.Tag.TrimStart('v'), out version) ? version : null;
            }
        }
        catch (SerializationException) { return null; }
        catch (XmlException) { return null; }
    }

    internal static bool SelfTest()
    {
        var installed = new Version(1, 1, 0, 0);
        const string stable = "{\"tag_name\":\"v1.10.0\",\"draft\":false,\"prerelease\":false}";
        return IsNewer(ReadRelease(stable), installed)
            && !IsNewer(ReadRelease(stable.Replace("1.10.0", "1.1.0")), installed)
            && !IsNewer(ReadRelease(stable.Replace("1.10.0", "0.99.9")), installed)
            && ReadRelease(stable.Replace("1.10.0", "1.02.1")) == null
            && ReadRelease(stable.Replace("1.10.0", "1.0.1-rc.1")) == null
            && ReadRelease(stable.Replace("1.10.0", "1.0.1.0")) == null
            && ReadRelease(stable.Replace("1.10.0", "1.0.1\\n")) == null
            && ReadRelease(stable.Replace("\"draft\":false", "\"draft\":true")) == null
            && ReadRelease(stable.Replace("\"prerelease\":false", "\"prerelease\":true")) == null
            && ReadRelease("{\"tag_name\":\"v999.0.0\"}") == null
            && ReadRelease("invalid JSON") == null;
    }
}
