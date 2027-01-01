using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;

namespace SpireReviewInGame;

internal sealed partial class ReviewView
{
    // Successful results are keyed by (report, floor, starting turn).
    // Keep the matching inventory too, independently of the active scheduler.
    private readonly Dictionary<string, Dictionary<int, RecordedFight>> _inventories = new();
    private readonly Dictionary<string, string> _sessionInputs = new();
    private readonly Dictionary<string, string> _inventoryErrors = new();
    private bool _sessionOpen;

    // Explicitly queue a second report without cancelling the current report
    // or its remaining battle jobs. Choosing a different recording to analyze
    // still uses the existing cancel-and-drain flow.
    private RunChoice? _queuedReport;
    private bool CanQueueReport(RunChoice? run) =>
        run is { SupportsAiow: true } && _analysisRun is { } owner && owner.Path == run.Path &&
        owner.Key != run.Key && !_saved.ContainsKey(run.Key);

    private void StartQueuedReport()
    {
        if (_queuedReport is not { } next || _analysisRun != null || _pendingAnalysis != null ||
            _reportTask != null || _combatPanel.Busy || _analysisBlocked) return;
        _queuedReport = null;
        if (_readRun?.Key == next.Key)
        {
            _readTask = null;
            _readRun = null;
        }
        StartAnalysis(next, false);
    }

    private Dictionary<int, RecordedFight>? RecordedFor(string? path) =>
        path == null ? null : _queueRun == path ? _recorded : _inventories.GetValueOrDefault(path);

    private string InventoryError(string? path) =>
        path == null ? "" : _queueRun == path ? _scanError : _inventoryErrors.GetValueOrDefault(path, "");

    private bool NeedsBattles(string path, Report report)
    {
        // AIow produces both battle modes during report generation. The
        // background SpireNet queue must never start against an AIow report.
        if (RunChoice.IsAiow(path) || report.OldReplay) return false;
        var recorded = RecordedFor(path);
        return Battles(report).Any(b => recorded == null || (recorded.ContainsKey(b.Floor) &&
            (!_resultsAB.ContainsKey((path, b.Floor, 1)) ||
             (!report.Legacy && !_resultsAB.ContainsKey((path, b.Floor, 0))))));
    }

    private void OwnBattles(RunChoice run, Report report)
    {
        if (run.Aiow)
        {
            ReadBattlesOnly(run.Key, report);
            return;
        }
        if (!NeedsBattles(run.Key, report)) return;
        _analysisRun = run;
        _analysisPreview = report;
        _queueDirty = _dirty = true;
    }

    private void StopBattleWork()
    {
        _combatPanel.DropOtherRun(null);
        _scanCancel?.Cancel();
        _scanCancel?.Dispose();
        _scanCancel = null;
        _scan = null;
        _recorded = null;
        _scanError = "";
        _diffRequested.Clear();
        _queueRun = null;
        _paused = _cacheScanned = false;
        _jobs = Array.Empty<int>();
        _autoInfo.Hide();
        _pause.Hide();
    }

    private void TickReplayQueue(bool pauseOnReturn = false)
    {
        if (!_overlay.Visible)
        {
            if (_sessionOpen)
            {
                _sessionOpen = false;
                CancelBrowseRead();
                StopBattleWork();
                // Practice temporarily borrows the overlay. Keep the origin's
                // results so that returning to a hand never loses its context.
                if (_practiceOrigin == null)
                {
                    _inventories.Clear();
                    _inventoryErrors.Clear();
                    _resultsAB.Clear();
                    _errorsAB.Clear();
                    _dirty = true;
                    _sessionInputs.Clear();
                    _saved.Clear();
                    if (_reviewedRun != null && _report is { SavedAt.Length: > 0 })
                        _saved[_reviewedRun] = _report;
                }
            }
            if (_analysisRun != null && _reportTask == null && _pendingAnalysis == null) EndAnalysis();
            return;
        }

        if (!_sessionOpen || pauseOnReturn)
        {
            _sessionOpen = true;
            if (_report != null && _reviewedRun != null && _reviewedRun != _analysisRun?.Key &&
                _index.Runs.Find(r => r.Path == RunChoice.FilePath(_reviewedRun)) is { } recording)
            {
                var selected = recording.ForReport(_useAiow);
                CheckSessionInputs(selected);
                if (CanStart && !selected.SupportsAiow) OwnBattles(selected, _report);
                else if (_browsePath != selected.Key) ReadBattlesOnly(selected.Key, _report);
                UpdateActions();
            }
        }
        FinishBrowseRead();
        if (_pendingAnalysis != null) return;

        // Legacy comparisons remain on demand when the user opens a battle.
        if (CanStart && InLab && _report?.Legacy == true && _floor > 0 &&
            _reviewedRun == _run && SelectedRun is { } opened && opened.Key == _run &&
            RecordedFor(_run)?.ContainsKey(_floor) == true &&
            !_errorsAB.ContainsKey((_run, _floor, 0)) && !_resultsAB.ContainsKey((_run, _floor, 0)))
        {
            _analysisRun = opened;
            _analysisPreview = _report;
            UpdateActions();
        }

        if (_analysisRun is not { } owner) return;
        if (owner.Aiow)
        {
            if (_reportTask == null && !_combatPanel.Busy)
            {
                StopBattleWork();
                EndAnalysis();
            }
            return;
        }
        var report = _analysisPreview is { FloorPreview: false } current ? current : null;
        if (report == null && (owner.Legacy || !owner.ReplayAvailable)) return;
        bool pending = TickBattleJobs(owner.Path, report, report?.Legacy ?? owner.Legacy, pauseOnReturn);
        if (!pending && _reportTask == null)
        {
            StopBattleWork();
            EndAnalysis();
        }
    }

    private void ForgetBattles(string path)
    {
        _inventories.Remove(path);
        _inventoryErrors.Remove(path);
        foreach (var key in _resultsAB.Keys.Where(k => k.path == path).ToArray()) _resultsAB.Remove(key);
        foreach (var key in _errorsAB.Keys.Where(k => k.path == path).ToArray()) _errorsAB.Remove(key);
        _dirty = true;
    }

    // A quick invalidation check on selection, never per frame. Disk hits
    // still undergo the bridge's full identity and replay checks on first use.
    private void CheckSessionInputs(RunChoice run)
    {
        var path = run.Path;
        string? stamp = null;
        try
        {
            var key = new StringBuilder().Append(run.AnalysisEngine).Append('|').Append(_index.ReplayRevision);
            void Add(FileInfo file)
            {
                key.Append('|').Append(file.FullName);
                if (file.Exists) key.Append(':').Append(file.Length).Append(':').Append(file.LastWriteTimeUtc.Ticks);
            }
            IEnumerable<FileInfo> Files(string directory, string pattern) => Directory.Exists(directory)
                ? new DirectoryInfo(directory).EnumerateFiles(pattern).OrderBy(f => f.Name, StringComparer.Ordinal)
                : Array.Empty<FileInfo>();
            Add(new FileInfo(path));
            Add(new FileInfo(Path.Combine(ReviewHome, "combat-actions.jsonl")));
            Add(new FileInfo(Path.Combine(ReviewHome, "run-journal.jsonl")));
            var prefix = Path.GetFileNameWithoutExtension(path) + "-*";
            foreach (var marker in Files(Path.Combine(ReviewHome, "recordings"), prefix + ".journal")) Add(marker);
            var checkpoints = Path.Combine(ReviewHome, "checkpoints");
            if (Directory.Exists(checkpoints))
                foreach (var dir in Directory.EnumerateDirectories(checkpoints, prefix))
                    foreach (var save in Files(dir, "*.save")) Add(save);
            if (!run.Aiow)
                foreach (var dir in AdvisorModelPaths.LiveDirectories)
                    foreach (var model in Files(dir, "*.pt")) Add(model);
            stamp = key.ToString();
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or ArgumentException) { }
        if (stamp == null || (_sessionInputs.TryGetValue(run.Key, out var old) && old != stamp))
        {
            ForgetBattles(run.Key);
            _saved.Remove(run.Key);
        }
        if (stamp != null) _sessionInputs[run.Key] = stamp;
    }

    // A first visit to B during A may read previously saved battle results.
    // Use only the cache query, never the scheduler or a simulation request.
    private sealed record BrowseResults(Dictionary<int, RecordedFight> Recorded, JsonElement Hits);
    private Task<BrowseResults>? _browseRead;
    private CancellationTokenSource? _browseStop;
    private string? _browsePath;

    private void CancelBrowseRead()
    {
        _browseStop?.Cancel();
        _browseStop?.Dispose();
        _browseStop = null;
        _browseRead = null;
        _browsePath = null;
    }

    private void ReadBattlesOnly(string path, Report report)
    {
        bool aiow = RunChoice.IsAiow(path);
        if (report.OldReplay || _inventories.ContainsKey(path) || _browsePath == path ||
            (aiow && report.ReportModelHash is not { Length: 64 })) return;
        string run = RunChoice.FilePath(path)!;
        var jobs = Battles(report).Select(p => p.Floor).ToArray();
        if (jobs.Length == 0) return;
        CancelBrowseRead();
        _browsePath = path;
        _browseStop = new CancellationTokenSource();
        var token = _browseStop.Token;
        _browseRead = Task.Run(async () =>
        {
            var recorded = RecordedFloors(run, token);
            var floors = jobs.Where(recorded.ContainsKey).ToArray();
            if (report.Legacy || floors.Length == 0) return new BrowseResults(recorded, default);
            using var reader = new CombatWorker(_worker.PythonPath, _worker.BridgePath, run, aiow,
                report.BattleModelHash);
            var cache = await reader.Send(0, -1, floors, _ => { }, token).ConfigureAwait(false);
            return new BrowseResults(recorded, cache.GetProperty("hits"));
        }, token);
    }

    private void FinishBrowseRead()
    {
        if (_browseRead is not { IsCompleted: true } read) return;
        var path = _browsePath!;
        CancelBrowseRead();
        if (path != _reviewedRun || path == _analysisRun?.Key) return;
        try
        {
            var result = read.GetAwaiter().GetResult();
            _inventories[path] = result.Recorded;
            _inventoryErrors.Remove(path);
            if (result.Hits.ValueKind == JsonValueKind.Array)
                foreach (var hit in result.Hits.EnumerateArray())
                {
                    int floor = hit.GetProperty("floor").GetInt32();
                    int start = hit.GetProperty("mode").GetString() == "diff" ? 0 : 1;
                    _resultsAB.TryAdd((path, floor, start), hit);
                }
        }
        catch (Exception error)
        {
            _inventoryErrors[path] = error.Message;
            ShowError(error);
        }
        _dirty = true;
        UpdateActions();
    }
}
