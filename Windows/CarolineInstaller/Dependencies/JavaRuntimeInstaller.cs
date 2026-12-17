using System.IO.Compression;

namespace CarolineInstaller.Dependencies;

/// <summary>
/// Provisions an isolated JRE under AppPaths.JavaDir -- same isolation
/// principle as PythonInstaller (never touches/relies on any
/// Java the machine might already have, nothing added to PATH). Needed for
/// app/signal_channel.py's signal-cli daemon (docs/MESSENGER_INTEGRATIONS_
/// PLAN.md, 2026-10-06) -- signal-cli is a JVM tool with no native Windows
/// build suitable for bundling here.
///
/// Fetched directly from the Eclipse Temurin GitHub release (not mirrored
/// on our own server the way Node/Python are) -- deliberately: a GitHub
/// release ASSET under a specific tag is itself immutable/permanent, the
/// same reasoning get-pip.py's own direct-fetch exception already uses in
/// PythonInstaller, unlike python.org/nodejs.org's own download pages
/// (which is why THOSE are mirrored instead). Hash below was computed
/// directly from this exact release asset, same as every other pinned
/// hash in this installer.
/// </summary>
internal static class JavaRuntimeInstaller
{
    // signal-cli 0.14.9 is compiled for Java 25: on the 17 shipped until 2026-12-02 it did not start at all.
    private const string Version = "25.0.5.1+2";
    private const string DownloadUrl =
        "https://github.com/adoptium/temurin25-binaries/releases/download/jdk-25.0.5.1%2B2/OpenJDK25U-jre_x64_windows_hotspot_25.0.5.1_2.zip";
    private const string ExpectedSha256 = "3260a1b9899f30ac80d737daafc053042c525249f52d066101fbf81d78d73f25";
    // The zip's own single top-level entry -- '+' in the release tag becomes
    // part of this directory name too (confirmed against the real archive).
    private const string InnerDirName = "jdk-25.0.5.1+2-jre";

    private static string VersionMarker => Path.Combine(AppPaths.JavaDir, "version.txt");

    // The extracted new version waiting for FinishPreparedAsync; its own marker names the version it holds.
    private static string PreparedDir => AppPaths.JavaDir + ".new";
    private static string PreparedMarker => Path.Combine(PreparedDir, "version.txt");

    public static bool IsInstalled() =>
        File.Exists(AppPaths.JavaExe) && File.Exists(VersionMarker) && File.ReadAllText(VersionMarker).Trim() == Version;

    private static bool IsPrepared() =>
        File.Exists(PreparedMarker) && File.ReadAllText(PreparedMarker).Trim() == Version;

    /// <summary>Runs while Caroline still runs: downloads, verifies and extracts. Nothing installed yet: put in place at
    /// once. Another version in place (her Signal daemon may be running it): left in PreparedDir for
    /// FinishPreparedAsync.</summary>
    public static async Task InstallAsync(Downloader downloader,
        Action<string> onStatus, Action<DownloadProgress> onProgress, CancellationToken ct)
    {
        if (IsInstalled())
        {
            Logger.Log($"JavaRuntimeInstaller: already installed at {AppPaths.JavaExe}");
            return;
        }

        if (!IsPrepared())
        {
            var zipPath = Path.Combine(AppPaths.Root, "temurin-jre.zip");
            onStatus("Downloading Java runtime…");
            await downloader.DownloadAsync(DownloadUrl, zipPath, ExpectedSha256, p => onProgress(p), ct);

            onStatus("Preparing Java runtime…");
            var extractDir = Path.Combine(AppPaths.RuntimeDir, "java-extract-tmp");
            await Task.Run(() =>
            {
                if (Directory.Exists(extractDir)) Directory.Delete(extractDir, recursive: true);
                ZipFile.ExtractToDirectory(zipPath, extractDir);
                File.Delete(zipPath);

                if (Directory.Exists(PreparedDir)) Directory.Delete(PreparedDir, recursive: true);
                Directory.Move(Path.Combine(extractDir, InnerDirName), PreparedDir);
                Directory.Delete(extractDir, recursive: true);
                // Written last: a marker means the whole archive is there.
                File.WriteAllText(PreparedMarker, Version);
            }, ct);
        }

        if (File.Exists(AppPaths.JavaExe))
        {
            Logger.Log($"JavaRuntimeInstaller: {Version} prepared in {PreparedDir}; put in place after Caroline is stopped");
            return;
        }
        await Task.Run(MovePreparedIntoPlace, ct);
    }

    /// <summary>After Caroline is stopped: puts a version InstallAsync prepared in place. Local only.</summary>
    public static async Task FinishPreparedAsync(Action<string> onStatus, CancellationToken ct)
    {
        if (!IsPrepared()) return;
        onStatus("Installing Java runtime…");
        await Task.Run(() =>
        {
            CodexInstaller.StopProcessesRunningFrom(AppPaths.JavaDir);
            MovePreparedIntoPlace();
        }, ct);
    }

    private static void MovePreparedIntoPlace()
    {
        if (Directory.Exists(AppPaths.JavaDir)) Directory.Delete(AppPaths.JavaDir, recursive: true);
        Directory.Move(PreparedDir, AppPaths.JavaDir);
        if (!File.Exists(AppPaths.JavaExe))
        {
            throw new InvalidOperationException($"Java runtime install verification failed: {AppPaths.JavaExe} not found after extracting.");
        }
        Logger.Log($"JavaRuntimeInstaller: installed Temurin {Version} to {AppPaths.JavaDir}");
    }
}
