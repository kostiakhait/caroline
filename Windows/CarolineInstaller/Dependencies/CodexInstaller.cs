using System.Formats.Tar;
using System.IO.Compression;

namespace CarolineInstaller.Dependencies;

/// <summary>
/// Downloads the Codex app-server (OpenAI's agent runtime, the engine behind Caroline's
/// "OpenAI" answer source -- see backend-py/app/engines/codex_engine.py) into
/// AppPaths.CodexDir.
///
/// Ships as the upstream release's own "package" tar.gz, NOT the bare standalone exe --
/// confirmed live (2026-09-22) that codex-app-server.exe alone is not enough: its default
/// "code mode" tool-calling path spawns a SEPARATE sibling process, codex-code-mode-host.exe,
/// only present in this package archive. Missing it doesn't error visibly -- the model just
/// silently narrates a plausible-looking tool result instead of a real one (see the incident
/// this fixes). The package also ships codex-path/rg.exe and codex-resources/*.exe, whatever
/// else Codex's own tools may need; extracted preserving the archive's own relative layout
/// so codex-app-server.exe finds every sibling exactly where it itself expects to find them,
/// rather than us guessing at a flattened one.
///
/// Mirrored on our own server with a pinned hash, same convention as every other dependency
/// (see AppPaths.DependencyMirrorBaseUrl). Bumping the version is a deliberate act: upload the
/// new archive to the mirror, then change Version and ExpectedSha256 together.
///
/// A normal fatal step like every other dependency (see Program.cs) -- nothing installs
/// partially. Idempotent: does nothing if AppPaths.CodexExe already exists at the pinned
/// version (see VersionMarker).
///
/// A new version over an old one is two steps (2026-11-29, seen live with 0.155.1 -> 0.172.0: a running Caroline's backend
/// holds codex-app-server.exe, and replacing it before the stop failed the update with E16): InstallAsync, while Caroline
/// still runs, downloads, verifies and extracts into PreparedDir; FinishPreparedAsync, after the stop, moves it in place.
/// A first install (nothing there, nothing running it) is finished at once.
/// </summary>
internal static class CodexInstaller
{
    // openai/codex release rust-v0.172.0, codex-app-server-package-x86_64-pc-windows-msvc.tar.gz (hash = the release's own
    // codex-package_SHA256SUMS). 0.155.1's model list lacked the current models the Codex model ladder chooses from (2026-11-28).
    private const string Version = "0.172.0";
    private const string ArchiveFileName = $"codex-app-server-package-{Version}-win-x64.tar.gz";
    private const string ExpectedSha256 = "3375f63216cbc9584c8244aeef3ec21d89374b57c1174b958cbfdb931ebfc4b7";

    private static string VersionMarker => Path.Combine(AppPaths.CodexDir, "version.txt");

    // The extracted new version waiting for FinishPreparedAsync; its own marker names the version it holds.
    private static string PreparedDir => AppPaths.CodexDir + ".new";
    private static string PreparedMarker => Path.Combine(PreparedDir, "version.txt");

    public static bool IsInstalled() =>
        File.Exists(AppPaths.CodexExe) && File.Exists(VersionMarker) && File.ReadAllText(VersionMarker).Trim() == Version;

    private static bool IsPrepared() =>
        File.Exists(PreparedMarker) && File.ReadAllText(PreparedMarker).Trim() == Version;

    /// <summary>Runs while Caroline still runs: downloads, verifies and extracts. Nothing installed yet: put in place at
    /// once. An older version in place (her backend may be running it): left in PreparedDir for FinishPreparedAsync.</summary>
    public static async Task InstallAsync(Downloader downloader,
        Action<string> onStatus, Action<DownloadProgress> onProgress, CancellationToken ct)
    {
        if (IsInstalled())
        {
            Logger.Log($"CodexInstaller: already installed at {AppPaths.CodexExe}");
            return;
        }

        if (!IsPrepared())
        {
            var archivePath = Path.Combine(AppPaths.Root, ArchiveFileName);
            onStatus("Downloading OpenAI support (Codex)…");
            await downloader.DownloadAsync($"{AppPaths.DependencyMirrorBaseUrl}/{ArchiveFileName}", archivePath, ExpectedSha256,
                p => onProgress(p), ct);

            onStatus("Preparing OpenAI support (Codex)…");
            await Task.Run(() =>
            {
                if (Directory.Exists(PreparedDir)) Directory.Delete(PreparedDir, recursive: true);
                Directory.CreateDirectory(PreparedDir);
                using (var fileStream = File.OpenRead(archivePath))
                using (var gzipStream = new GZipStream(fileStream, CompressionMode.Decompress))
                {
                    TarFile.ExtractToDirectory(gzipStream, PreparedDir, overwriteFiles: true);
                }
                // Written last: a marker means the whole archive is there.
                File.WriteAllText(PreparedMarker, Version);
                File.Delete(archivePath);
            }, ct);
        }

        if (File.Exists(AppPaths.CodexExe))
        {
            Logger.Log($"CodexInstaller: {Version} prepared in {PreparedDir}; put in place after Caroline is stopped");
            return;
        }
        await Task.Run(MovePreparedIntoPlace, ct);
    }

    /// <summary>After Caroline is stopped: puts a version InstallAsync prepared in place. Local only, never downloads. Fatal
    /// on failure like the rest of the step: the old version is replaced entry by entry, and a half-replaced Codex must not
    /// be left looking installed (the marker is written last, so the next run does it again).</summary>
    public static async Task FinishPreparedAsync(Action<string> onStatus, CancellationToken ct)
    {
        if (!IsPrepared()) return;
        onStatus("Installing OpenAI support (Codex)…");
        await Task.Run(() =>
        {
            StopProcessesRunningFrom(AppPaths.CodexDir);
            MovePreparedIntoPlace();
        }, ct);
    }

    private static void MovePreparedIntoPlace()
    {
        Directory.CreateDirectory(AppPaths.CodexDir);
        File.Delete(VersionMarker);
        // Move each extracted entry into place individually (not a directory swap -- AppPaths.CodexDir may already exist,
        // e.g. left over from a prior failed attempt) so a partial prior state never blocks a clean reinstall.
        foreach (var entry in Directory.GetFileSystemEntries(PreparedDir))
        {
            if (string.Equals(entry, PreparedMarker, StringComparison.OrdinalIgnoreCase)) continue;
            var dest = Path.Combine(AppPaths.CodexDir, Path.GetFileName(entry));
            if (Directory.Exists(dest)) Directory.Delete(dest, recursive: true);
            else if (File.Exists(dest)) File.Delete(dest);
            if (Directory.Exists(entry)) Directory.Move(entry, dest);
            else File.Move(entry, dest);
        }
        Directory.Delete(PreparedDir, recursive: true);

        if (!File.Exists(AppPaths.CodexExe))
        {
            throw new InvalidOperationException($"Codex install verification failed: {AppPaths.CodexExe} not found after extracting.");
        }
        File.WriteAllText(VersionMarker, Version);
        Logger.Log($"CodexInstaller: {Version} installed to {AppPaths.CodexExe}");
    }

    /// <summary>Stops every process whose executable lies under `dir` (codex-app-server and the helpers it spawns). Normally
    /// Autostart.StopRunningClientAsync already did; this covers an update where Caroline herself was not replaced.</summary>
    internal static void StopProcessesRunningFrom(string dir)
    {
        var root = Path.GetFullPath(dir).TrimEnd(Path.DirectorySeparatorChar) + Path.DirectorySeparatorChar;
        foreach (var proc in System.Diagnostics.Process.GetProcesses())
        {
            string? path;
            try { path = proc.MainModule?.FileName; }
            catch { continue; } // another user's or a protected process: not ours
            if (path is null || !path.StartsWith(root, StringComparison.OrdinalIgnoreCase)) continue;
            try
            {
                Logger.Log($"CodexInstaller: stopping pid={proc.Id} ({path}) to replace Codex");
                proc.Kill(entireProcessTree: true);
                proc.WaitForExit(8000);
            }
            catch (Exception ex)
            {
                Logger.Log($"CodexInstaller: couldn't stop pid={proc.Id}: {ex.Message}");
            }
        }
    }
}
