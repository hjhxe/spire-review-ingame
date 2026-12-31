using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;

namespace SpireReviewInGame;

// Shared by the live recorder and the standalone .NET Framework diagnostic.
// The configured path replaces the default, just as in Advisor's managed server.
internal static class AdvisorModelPaths
{
#if NET9_0_OR_GREATER
    // Capture the running Advisor's resolved paths once. Child processes have
    // different working directories and may see an edited config before restart.
    private static string? _liveDirs;
    private static string? _game;
    internal static string[] LiveDirectories { get; private set; } = Array.Empty<string>();

    internal static string[] Capture(string mod, string configured)
    {
        var paths = Candidates(mod, configured);
        LiveDirectories = paths;
        _liveDirs = System.Text.Json.JsonSerializer.Serialize(paths);
        if (string.Equals(Path.GetFileName(mod), "SpireAdvisor", StringComparison.OrdinalIgnoreCase) &&
            string.Equals(Directory.GetParent(mod)?.Name, "mods", StringComparison.OrdinalIgnoreCase))
            _game = Directory.GetParent(mod)?.Parent?.FullName;
        return paths;
    }

    internal static void Apply(System.Diagnostics.ProcessStartInfo start)
    {
        if (_liveDirs != null) start.Environment["SPIRE_REVIEW_MODEL_DIRS"] = _liveDirs;
        if (_game != null) start.Environment["SPIRE_REVIEW_GAME"] = _game;
    }
#endif

    internal static string[] Candidates(string mod, string configured)
    {
        var roots = new[] { mod, Path.Combine(mod, ".."), Path.Combine(mod, "..", "..") }
            .Select(Path.GetFullPath).ToArray();
        var server = roots.FirstOrDefault(p => File.Exists(Path.Combine(p, "server", "advisor_server.py")));
        var paths = new List<string>();
        try { paths.Add(Path.GetFullPath(configured)); }
        catch (Exception e) when (e is ArgumentException || e is NotSupportedException || e is PathTooLongException) { }
        paths.Add(Path.Combine(roots[0], "models"));
        if (server != null) paths.Add(Path.Combine(server, "models"));
        paths.AddRange(roots.Skip(1).Select(root => Path.Combine(root, "models")));
        return paths.Distinct(StringComparer.OrdinalIgnoreCase).ToArray();
    }
}
