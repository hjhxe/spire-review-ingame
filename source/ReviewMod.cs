using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using System.Threading;
using System.Threading.Tasks;
using Godot;
using MegaCrit.Sts2.Core.Modding;
using MegaCrit.Sts2.Core.Nodes;
using MegaCrit.Sts2.Core.Nodes.Screens.GameOverScreen;
using MegaCrit.Sts2.Core.Nodes.Screens.Overlays;
using MegaCrit.Sts2.Core.Runs;
using MegaCrit.Sts2.Core.Saves;

namespace SpireReviewInGame;

[ModInitializer(nameof(Init))]
public static class Entry
{
    public static void Init()
    {
        // RefreshButtons loads and caches Continue's DTO during game startup.
        // Install the read observer before that first menu is constructed.
        var directory = Path.Combine(System.Environment.GetFolderPath(
            System.Environment.SpecialFolder.LocalApplicationData), "SpireReview");
        ReviewDiagnostics.Begin(directory);
        RunJournal? journal = null;
        try { journal = new RunJournal(directory); }
        catch (Exception error)
        {
            ReviewDiagnostics.Mark("journal_failed");
            GD.PushWarning("[SpireReview] 主线操作录制启动失败：" + error.Message);
        }
        Callable.From(() => { _ = Attach(directory, journal); }).CallDeferred();
    }

    private static async Task Attach(string dataDirectory, RunJournal? journal)
    {
        bool attached = false;
        try
        {
            if (Engine.GetMainLoop() is not SceneTree tree)
                return;
            for (var i = 0; i < 120 && NGame.Instance is null; i++)
                await tree.ToSignal(tree, SceneTree.SignalName.ProcessFrame);
            if (NGame.Instance is not { } game)
                return;
            await game.GameStartupComplete;
            var folder = Path.GetDirectoryName(typeof(Entry).Assembly.Location)
                ?? throw new InvalidOperationException("找不到复盘 Mod 文件夹。");
            RoomActionRecorder? rooms = null;
            try
            {
                if (journal != null) rooms = new RoomActionRecorder();
            }
            catch (Exception error)
            {
                RunJournal.ReportError("房间操作录制启动失败，" + error.Message);
            }
            ReplayCheckpointRecorder? checkpoints = null;
            try
            {
                checkpoints = new ReplayCheckpointRecorder(Path.Combine(dataDirectory, "checkpoints"), typeof(GodotFileIo));
            }
            catch (Exception error)
            {
                RunJournal.ReportError("房间存档录制启动失败，" + error.Message);
            }
            RewardActionRecorder? rewards = null;
            try
            {
                if (journal != null) rewards = new RewardActionRecorder();
            }
            catch (Exception error)
            {
                RunJournal.ReportError("奖励动作录制启动失败，" + error.Message);
            }
            DecisionRecorder? decisions = null;
            try
            {
                var advisor = typeof(SpireAdvisor.Net.AdvisorClient).Assembly.Location;
                var configured = SpireAdvisor.Entry.Server?.ModelsDir
                    ?? Path.Combine(dataDirectory, "..", "SpireAdvisor", "models");
                decisions = new DecisionRecorder(dataDirectory,
                    AdvisorModelPaths.Capture(Path.GetDirectoryName(advisor)!, configured));
            }
            catch (Exception error)
            {
                GD.PushWarning("[SpireReview] AI 结果录制启动失败：" + error.Message);
            }
            CombatActionRecorder? combatActions = null;
            try
            {
                combatActions = new CombatActionRecorder(dataDirectory);
            }
            catch (Exception error)
            {
                RunJournal.ReportError("战斗动作录制启动失败，" + error.Message);
            }
            PracticeSandbox.Install();
            try
            {
                PracticeCardSelector.InstallCardRewardBypassPatch();
            }
            catch (Exception error)
            {
                GD.PushWarning("[SpireReview] 卡牌奖励快进补丁安装失败：" + error.Message);
            }
            var view = new ReviewView(tree, new ReviewWorker(folder), checkpoints);
            tree.ProcessFrame += view.Tick;
            tree.Root.TreeExiting += () =>
            {
                tree.ProcessFrame -= view.Tick;
                view.Dispose();
                checkpoints?.Dispose();
                rewards?.Dispose();
                decisions?.Dispose();
                combatActions?.Dispose();
                rooms?.Dispose();
                journal?.Dispose();
                PracticeSandbox.Uninstall();
            };
            attached = true;
            ReviewDiagnostics.Mark("ready");
            GD.Print("[SpireReview] Game review overlay ready (F4).");
        }
        catch (Exception error)
        {
            GD.PushError("[SpireReview] " + error);
        }
        finally
        {
            if (!attached)
            {
                ReviewDiagnostics.Mark("attach_failed");
                journal?.Dispose();
            }
        }
    }
}

internal sealed class ReviewWorker : IDisposable
{
    private static readonly JsonSerializerOptions Options = new() { PropertyNameCaseInsensitive = true };
    private readonly string _bridge;
    private readonly string _python;
    private readonly CancellationTokenSource _lifetime = new();
    private CancellationTokenSource? _analysisCancellation;
    private Task<Report>? _activeAnalysis;
    private Report? _preview;
    private volatile string? _priorityPath;
    public volatile string Progress = "";
    public bool ParallelFloors { get; set; } = System.Environment.GetEnvironmentVariable("SPIRE_REVIEW_WORKERS") == "2";
    public string BridgePath => _bridge;
    public string PythonPath => _python;

    public ReviewWorker(string folder)
    {
        _bridge = Path.Combine(folder, "bridge", "bridge.py");
        var pathFile = Path.Combine(folder, "bridge", "python.path");
        _python = File.Exists(pathFile) ? File.ReadAllText(pathFile).Trim() : "python.exe";
    }

    public Task<RunIndex> GetRuns(int limit) => Task.Run(async () =>
    {
        var index = await Run<RunIndex>("list", null, runLimit: limit);
        index.LoadedLimit = limit;
        return index;
    });
    public Task<Report> Analyze(string path, bool refresh, string? deepSource = null, bool aiow = false,
        string? expectedModel = null)
    {
        if (_activeAnalysis is { IsCompleted: false })
            throw new InvalidOperationException("上一局仍在分析。");
        _analysisCancellation?.Dispose();
        _analysisCancellation = new CancellationTokenSource();
        var token = _analysisCancellation.Token;
        Interlocked.Exchange(ref _preview, null);
        // Toggling acceleration while browsing never changes an active job.
        var workers = ParallelFloors && deepSource == null && !aiow ? 2 : 1;
        return _activeAnalysis = Task.Run(() => Run<Report>("analyze", path, refresh, token, deepSource, workers, aiow: aiow, expectedModel: expectedModel));
    }

    public void CancelAnalysis() => _analysisCancellation?.Cancel();

    public static async Task<Report?> ReadSaved(string run, int format, int revision, string bucket = "battle-inventory", bool aiow = false)
    {
        // The list supplies a storage key, never an arbitrary filesystem path.
        if (aiow != (bucket == RunChoice.AiowBucket)) return null;
        string? folder = bucket switch
        {
            "original" when format is 12 or 13 or 17 => "",
            "legacy-0143" when format == 22 => bucket,
            RunChoice.AiowBucket or "journal-0150/24" when format == 24 => bucket,
            "journal-0150" when format == 23 => bucket,
            "battle-inventory" => bucket,
            _ => null
        };
        // Rebuild old summed recommendations from the recording when replay is available.
        if (folder == null || (format == 23 && revision > 0)) return null;
        try
        {
            await using var input = new FileStream(run, FileMode.Open, System.IO.FileAccess.Read,
                FileShare.ReadWrite | FileShare.Delete, bufferSize: 16384, useAsync: true);
            var hash = Convert.ToHexString(await SHA256.HashDataAsync(input).ConfigureAwait(false)).ToLowerInvariant();
            var path = Path.Combine(System.Environment.GetFolderPath(
                System.Environment.SpecialFolder.LocalApplicationData), "SpireReview", "reports", folder, hash + ".json");
            var report = await ReadPreview(path, CancellationToken.None).ConfigureAwait(false);
            if (report is null || report.FloorPreview || format <= 0 || report.CacheFormat != format ||
                string.IsNullOrEmpty(report.SavedAt) ||
                report.Points is null || report.Decisions is null ||
                report.Model is null || report.Warnings is null || !report.MatchesEngine(aiow, hash) ||
                !report.Decisions.Any(row => row.Pwin.HasValue && !string.IsNullOrEmpty(row.Model) && row.Model != "Advisor 对局日志"))
                return null;
            if (revision > 0 && report.ReplayRevision != revision)
            {
                if (format != 24) return null;
                // Keep the old chart and estimates, but never attach current
                // battle results to an older replay implementation.
                report.OldReplay = true;
            }
            report.FromCache = true;
            return report;
        }
        catch (IOException) { return null; }
        catch (UnauthorizedAccessException) { return null; }
    }

    public Report? TakePreview() => Interlocked.Exchange(ref _preview, null);

    public void Prefer(int floor, string source)
    {
        if (_priorityPath is not { } path)
            return;
        try { File.WriteAllText(path, $"{floor} {source}"); }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }

    private async Task<T> Run<T>(string command, string? run, bool refresh = false,
        CancellationToken cancellation = default, string? deepSource = null, int workers = 1, int runLimit = 0, bool aiow = false,
        string? expectedModel = null)
    {
        // Listing can run alongside an analysis. Only the latter owns Progress.
        if (run is not null) Progress = "正在读取录制…";
        var scratch = Path.Combine(System.Environment.GetFolderPath(
            System.Environment.SpecialFolder.LocalApplicationData), "SpireReview", "game-cache");
        var job = Directory.CreateDirectory(Path.Combine(scratch, Guid.NewGuid().ToString("N")));
        var output = Path.Combine(job.FullName, "report.json");
        var preview = Path.Combine(job.FullName, "preview.json");
        var priority = Path.Combine(job.FullName, "priority.txt");
        var cancel = Path.Combine(job.FullName, "cancel");
        var stopping = false;
        var displayedPreview = false;
        var elapsed = Stopwatch.StartNew();
        string status = "fail";
        int? exitCode = null;
        ReviewDiagnostics.Mark(command + "_start");
        try
        {
            var start = new ProcessStartInfo
            {
                FileName = _python, UseShellExecute = false, CreateNoWindow = true,
                RedirectStandardOutput = true, RedirectStandardError = true,
                StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8,
                WorkingDirectory = Path.GetDirectoryName(_bridge) ?? "",
            };
            start.ArgumentList.Add("-B");
            start.ArgumentList.Add("-u");
            start.ArgumentList.Add(_bridge);
            start.ArgumentList.Add(command);
            start.ArgumentList.Add("--output");
            start.ArgumentList.Add(output);
            if (command == "list")
            {
                start.ArgumentList.Add("--run-limit");
                start.ArgumentList.Add(runLimit.ToString(CultureInfo.InvariantCulture));
            }
            if (run is not null)
            {
                start.Environment["SPIRE_REVIEW_WORKERS"] = workers.ToString(CultureInfo.InvariantCulture);
                start.Environment["SPIRE_REVIEW_PRIORITY"] = "normal";
                start.ArgumentList.Add("--run");
                start.ArgumentList.Add(run);
                start.ArgumentList.Add("--progressive");
                start.ArgumentList.Add("--floor-preview");
                start.ArgumentList.Add("--desktop-replay");
                start.ArgumentList.Add("--preview");
                start.ArgumentList.Add(preview);
                start.ArgumentList.Add("--priority");
                start.ArgumentList.Add(priority);
                start.ArgumentList.Add("--cancel");
                start.ArgumentList.Add(cancel);
                if (aiow)
                {
                    start.ArgumentList.Add("--engine");
                    start.ArgumentList.Add("aiow");
                }
                if (refresh)
                    start.ArgumentList.Add("--refresh");
                if (!string.IsNullOrEmpty(deepSource))
                {
                    start.ArgumentList.Add("--deep");
                    start.ArgumentList.Add(deepSource);
                }
                _priorityPath = priority;
            }
            start.Environment["PYTHONIOENCODING"] = "utf-8";
            AdvisorModelPaths.Apply(start);
            using var deadline = CancellationTokenSource.CreateLinkedTokenSource(_lifetime.Token);
            deadline.CancelAfter(aiow ? TimeSpan.FromMinutes(30) : TimeSpan.FromSeconds(60));
            using var process = new Process { StartInfo = start };
            process.OutputDataReceived += (_, args) =>
            {
                if (run is not null && !string.IsNullOrWhiteSpace(args.Data))
                    Progress = args.Data;
            };
            process.Start();
            process.BeginOutputReadLine();
            var stderr = process.StandardError.ReadToEndAsync();
            try
            {
                var exit = process.WaitForExitAsync(deadline.Token);
                if (run is not null)
                {
                    DateTime lastPreview = default;
                    while (!exit.IsCompleted)
                    {
                        await Task.WhenAny(exit, Task.Delay(180, deadline.Token)).ConfigureAwait(false);
                        deadline.Token.ThrowIfCancellationRequested();
                        if (cancellation.IsCancellationRequested && !stopping)
                        {
                            // Let Python close the detached replay process before a new job starts.
                            File.WriteAllText(cancel, "stop");
                            stopping = true;
                            deadline.CancelAfter(TimeSpan.FromSeconds(120));
                        }
                        var timestamp = File.GetLastWriteTimeUtc(preview);
                        if (timestamp == lastPreview || !File.Exists(preview))
                            continue;
                        var partial = await ReadPreview(preview, deadline.Token).ConfigureAwait(false);
                        if (partial is null || !partial.MatchesEngine(aiow, preview: true) ||
                            (expectedModel != null && expectedModel != partial.ReportModelHash))
                            continue;
                        lastPreview = timestamp;
                        Interlocked.Exchange(ref _preview, partial);
                        // A floor list alone says nothing about recording readiness.
                        if (!displayedPreview && !partial.FloorPreview)
                        {
                            displayedPreview = true;
                            if (!stopping)
                                deadline.CancelAfter(TimeSpan.FromMinutes(aiow ? 30 : 15));
                        }
                    }
                }
                await exit.ConfigureAwait(false);
            }
            catch (OperationCanceledException)
            {
                status = cancellation.IsCancellationRequested ? "cancel" : "timeout";
                if (!process.HasExited)
                {
                    try { process.Kill(entireProcessTree: true); }
                    catch (InvalidOperationException) when (process.HasExited) { }
                    await process.WaitForExitAsync().ConfigureAwait(false);
                }
                throw new InvalidOperationException(displayedPreview || aiow
                    ? $"复盘计算已停止或超时。最后进度：{Progress}"
                    : $"60 秒内未收到录制结果。最后进度：{Progress}");
            }
            exitCode = process.ExitCode;
            var error = (await stderr.ConfigureAwait(false)).Trim();
            if (process.ExitCode != 0 || !File.Exists(output))
            {
                var last = error.Split('\n', StringSplitOptions.RemoveEmptyEntries).LastOrDefault();
                throw new InvalidOperationException(last ?? "本地分析没有返回结果。");
            }
            cancellation.ThrowIfCancellationRequested();
            await using var stream = new FileStream(output, FileMode.Open, System.IO.FileAccess.Read,
                FileShare.ReadWrite | FileShare.Delete, bufferSize: 16384, useAsync: true);
            var result = await JsonSerializer.DeserializeAsync<T>(stream, Options).ConfigureAwait(false)
                ?? throw new InvalidOperationException("复盘数据为空。");
            if (result is Report report && (!report.MatchesEngine(aiow) ||
                (expectedModel != null && expectedModel != report.ReportModelHash)))
                throw new InvalidOperationException("复盘结果与所选报告不匹配。");
            status = "ok";
            return result;
        }
        finally
        {
            ReviewDiagnostics.Mark(command + "_" + (cancellation.IsCancellationRequested ? "cancel" : status),
                exitCode, elapsed.ElapsedMilliseconds);
            if (run is not null)
                _priorityPath = null;
            foreach (var file in job.EnumerateFiles())
            {
                try { file.Delete(); }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
            }
            try { job.Delete(); }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }
    }

    private static async Task<Report?> ReadPreview(string path, CancellationToken token)
    {
        try
        {
            await using var file = new FileStream(path, FileMode.Open, System.IO.FileAccess.Read,
                FileShare.ReadWrite | FileShare.Delete, bufferSize: 16384, useAsync: true);
            return await JsonSerializer.DeserializeAsync<Report>(file, Options, token).ConfigureAwait(false);
        }
        catch (IOException) { return null; }
        catch (JsonException) { return null; }
    }

    public void Dispose()
    {
        _lifetime.Cancel();
        _lifetime.Dispose();
    }
}

internal sealed partial class ReviewView : IDisposable
{
    private static readonly Color Gold = new("dfbd79"), Ink = new("e9e1cd"), Muted = new("b3ad9d"),
        Line = new("595046"), Panel = new("171a21"), Inner = new("20242d"), Mark = new("edd39c"),
        Red = new("f2a18d"), Green = new("a9cfac"),
        ResultBlue = new("c7d7e5"), HighestGreen = new("b3e1bc"), AiPurple = new("c7a2ff");
    private readonly SceneTree _tree;
    private readonly ReviewWorker _worker;
    private readonly ReplayCheckpointRecorder? _checkpoints;
    private readonly CanvasLayer _layer;
    private readonly Button _open;
    private readonly Control _overlay;
    private Control? _activeDialog;
    private readonly ScrollContainer _runs;
    private readonly Button _analyze;
    private readonly Button _reanalyze;
    private readonly Button _refresh;
    private readonly Label _captureStatus;
    private readonly Label _mainStatus;
    private readonly Label _backgroundStatus;
    private readonly Button _diagnose;
    private readonly Label _headline;
    private readonly Label _chartCaption;
    private readonly Label _pointCount;
    private readonly Button _previousPoint;
    private readonly Button _nextPoint;
    private readonly Label _details;
    private readonly Button _viewBattle;
    private readonly VBoxContainer _comparison;
    private readonly CombatScheduler _combatPanel;
    private readonly PracticeTriggerBar _practiceBar;
    private readonly ScrollContainer _detailScroll;
    private readonly Label _notes;
    private readonly Control _chart;
    private readonly ItemList _items;
    private readonly Label _itemsHeader;
    private readonly MenuButton _scopeMenu;
    private readonly OptionButton _sort;
    private static readonly (string Category, string Label)[] ScopeOptions =
    {
        ("fight", "战斗"), ("route", "路线选择"), ("rest", "火堆"), ("shop", "商店"),
        ("event", "事件"), ("card", "选卡"), ("ancient", "先古"),
    };
    private readonly HashSet<string> _scope = new(ScopeOptions.Select(option => option.Category));
    private readonly List<Button> _tabs = new();
    private readonly Font _font;
    private const string AiFirstChoice = "AI 一选";
    private const string AiSuffix = " - " + AiFirstChoice;
    private Task<RunIndex>? _listTask;
    private Task<Report>? _reportTask;
    // Owns both the report and its battles, even while a different report is visible.
    private RunChoice? _analysisRun;
    private Report? _analysisPreview;
    private RunChoice? _pendingAnalysis;
    private bool _pendingRefresh;
    private bool _deepAnalysis;
    private readonly Dictionary<string, string> _analysisIssues = new(StringComparer.OrdinalIgnoreCase);
    private Task<Report?>? _readTask;
    private RunChoice? _readRun;
    private bool _readMayAnalyze;
    private bool _analysisBlocked;
    private readonly Dictionary<string, Report> _saved = new(StringComparer.OrdinalIgnoreCase);
    private string? _reviewedRun;
    private RunIndex _index = new();
    private List<RunChoice> _visibleRuns = new();
    private Report? _report;
    private IReadOnlyList<Position> _points = Array.Empty<Position>();
    private readonly List<string?> _targets = new();
    private string? _positionId;
    private ComparisonState? _comparisonState;
    private int _pointIndex = -1;
    private bool _previousF4;
    private bool _previousEscape;
    private readonly Button _zoom;
    private int _selectedRun = -1;
    private Tab _tab;
    private enum Tab { Curve, Battles, Rating }
    private readonly record struct ListScroll(string? Anchor, double Offset, double Value);

    public ReviewView(SceneTree tree, ReviewWorker worker, ReplayCheckpointRecorder? checkpoints)
    {
        _tree = tree;
        _worker = worker;
        _checkpoints = checkpoints;
        _font = CreateFont();
        _layer = new CanvasLayer { Layer = 115, Name = "SpireReviewInGame" };
        _tree.Root.AddChild(_layer);
        _layer.AddToGroup(PracticeSandbox.ReviewInputGroup);
        _open = Button("尖塔复盘  F4");
        _layer.AddChild(_open);
        _open.SetAnchorsAndOffsetsPreset(Control.LayoutPreset.TopRight);
        _open.OffsetLeft = -196;
        _open.OffsetRight = -28;
        _open.OffsetTop = 76;
        _open.OffsetBottom = 120;
        _open.Pressed += Toggle;

        _overlay = new Control { Visible = false, MouseFilter = Control.MouseFilterEnum.Stop };
        _layer.AddChild(_overlay);
        Fill(_overlay);
        var dim = new ColorRect { Color = new Color(0.02f, 0.025f, 0.03f, 0.82f), MouseFilter = Control.MouseFilterEnum.Ignore };
        _overlay.AddChild(dim);
        Fill(dim);

        var shell = new PanelContainer { MouseFilter = Control.MouseFilterEnum.Stop };
        _overlay.AddChild(shell);
        shell.AnchorLeft = .035f;
        shell.AnchorTop = .065f;
        shell.AnchorRight = .965f;
        shell.AnchorBottom = .935f;
        shell.OffsetLeft = shell.OffsetTop = shell.OffsetRight = shell.OffsetBottom = 0;
        shell.AddThemeStyleboxOverride("panel", Box(Panel, Gold, 2, 19));
        var layout = Vertical(shell, 12);
        var header = Row(layout, 12);
        var title = Label("尖塔复盘", 32, Gold);
        title.SizeFlagsHorizontal = Control.SizeFlags.ExpandFill;
        header.AddChild(title);
        _diagnose = Button("安装自检");
        _diagnose.Visible = false;
        _diagnose.Pressed += OpenDiagnostics;
        header.AddChild(_diagnose);
        _versionButton = Button("");
        header.AddChild(_versionButton);
        var settings = Button("");
        settings.CustomMinimumSize = new Vector2(42, 34);
        settings.TooltipText = settings.AccessibilityName = "设置";
        settings.Draw += () => DrawGear(settings);
        header.AddChild(settings);
        // The CJK full-width mark has asymmetric side bearings in the game font.
        var help = Button("?");
        help.Alignment = HorizontalAlignment.Center;
        help.CustomMinimumSize = settings.CustomMinimumSize;
        help.TooltipText = "常见问题与分析说明";
        help.AddThemeFontSizeOverride("font_size", 19);
        header.AddChild(help);
        var close = Button("关闭  Esc");
        header.AddChild(close);
        close.Pressed += Toggle;

        var columns = Row(layout, 16);
        columns.SizeFlagsVertical = Control.SizeFlags.ExpandFill;
        var sidebar = Surface(columns, SidebarWidth, expand: false);
        sidebar.SizeFlagsVertical = Control.SizeFlags.ExpandFill;
        var left = Vertical(sidebar, 7);
        (_refresh, _runs) = MountRunList(left);
        _captureStatus = Label("尚未读取对局。", 14, Muted, wrap: true);
        left.AddChild(_captureStatus);
        var reviewActions = Row(left, 8);
        _analyze = Button("打开这局");
        _reanalyze = Button("重新分析");
        _analyze.SizeFlagsHorizontal = _reanalyze.SizeFlagsHorizontal = Control.SizeFlags.ExpandFill;
        reviewActions.AddChild(_analyze);
        reviewActions.AddChild(_reanalyze);
        // A shorter disabled style enlarges the list and moves its last rows between clicks.
        foreach (var button in new[] { _refresh, _analyze, _reanalyze })
            button.CustomMinimumSize = new Vector2(button.CustomMinimumSize.X, button.GetCombinedMinimumSize().Y);
        _analyze.Pressed += () => Analyze();
        _reanalyze.Pressed += () => Analyze(refresh: true);

        // Keep the report's minimum height independent of the run list on short windows.
        var reportArea = new ScrollContainer
        {
            HorizontalScrollMode = ScrollContainer.ScrollMode.Disabled,
            SizeFlagsHorizontal = Control.SizeFlags.ExpandFill,
            SizeFlagsVertical = Control.SizeFlags.ExpandFill
        };
        columns.AddChild(reportArea);
        var main = Vertical(reportArea, 10);
        main.SizeFlagsHorizontal = Control.SizeFlags.ExpandFill;
        main.SizeFlagsVertical = Control.SizeFlags.ExpandFill;
        _headline = Label("选择一局开始复盘", 25, Gold);
        main.AddChild(_headline);
        _mainStatus = Label("", 16, Muted, wrap: true);
        main.AddChild(_mainStatus);
        _backgroundStatus = Label("", 16, Muted, wrap: true);
        main.AddChild(_backgroundStatus);
        _backgroundStatus.Visible = false;
        _notes = Label("", 15, Mark, wrap: true);
        _notes.Visible = false;
        main.AddChild(_notes);
        // Hidden labels miss VBox layout. Give them the actual wrap width before first display.
        main.Resized += () =>
        {
            if (!_backgroundStatus.Visible)
                _backgroundStatus.Size = new Vector2(main.Size.X, 0);
            if (!_notes.Visible)
                _notes.Size = new Vector2(main.Size.X, 0);
        };

        var tabs = Row(main, 8);
        foreach (var (label, tab) in new (string, Tab)[]
        {
            ("整局复盘", Tab.Curve), ("战斗复盘", Tab.Battles), ("评价", Tab.Rating),
        })
        {
            var button = Button(label);
            button.ToggleMode = true;
            button.Pressed += () => Switch(tab);
            tabs.AddChild(button);
            _tabs.Add(button);
        }

        var chartArea = Vertical(main, 3);
        var plotHeader = Row(chartArea, 4);
        _chartCaption = Label("", 16, Muted);
        _chartCaption.SizeFlagsHorizontal = Control.SizeFlags.ExpandFill;
        plotHeader.AddChild(_chartCaption);
        _previousPoint = Button("←");
        _nextPoint = Button("→");
        _previousPoint.CustomMinimumSize = _nextPoint.CustomMinimumSize = new Vector2(40, 34);
        _previousPoint.TooltipText = "上一个节点（键盘 ←）";
        _nextPoint.TooltipText = "下一个节点（键盘 →）";
        _previousPoint.Shortcut = ArrowShortcut(Key.Left);
        _nextPoint.Shortcut = ArrowShortcut(Key.Right);
        _previousPoint.Pressed += () => StepPoint(-1);
        _nextPoint.Pressed += () => StepPoint(1);
        _pointCount = Label("", 16, Muted);
        _pointCount.CustomMinimumSize = new Vector2(76, 0);
        _pointCount.HorizontalAlignment = HorizontalAlignment.Center;
        plotHeader.AddChild(_previousPoint);
        plotHeader.AddChild(_pointCount);
        plotHeader.AddChild(_nextPoint);
        _zoom = Button("放大曲线");
        _zoom.ToggleMode = true;
        plotHeader.AddChild(_zoom);
        _chart = new Control
        {
            CustomMinimumSize = new Vector2(100, 174), MouseFilter = Control.MouseFilterEnum.Stop,
        };
        chartArea.AddChild(_chart);
        _zoom.Toggled += _ => _chart.QueueRedraw();
        _chart.Draw += DrawChart;
        _chart.Resized += _chart.QueueRedraw;
        _chart.GuiInput += PlotInput;

        var information = Row(main, 12);
        information.SizeFlagsVertical = Control.SizeFlags.ExpandFill;
        var rankingSurface = Surface(information, 210);
        var ranking = Vertical(rankingSurface, 5);
        var listHeader = Row(ranking, 6);
        _itemsHeader = Label("楼层操作", 20, Gold);
        _itemsHeader.SizeFlagsHorizontal = Control.SizeFlags.ExpandFill;
        listHeader.AddChild(_itemsHeader);
        _scopeMenu = new MenuButton { Text = "范围 ▾", Flat = false };
        _scopeMenu.AddThemeFontOverride("font", _font);
        _scopeMenu.AddThemeFontSizeOverride("font_size", 16);
        var scopePopup = _scopeMenu.GetPopup();
        scopePopup.AddThemeFontOverride("font", _font);
        scopePopup.AddThemeFontSizeOverride("font_size", 16);
        scopePopup.HideOnCheckableItemSelection = false;
        for (var i = 0; i < ScopeOptions.Length; i++)
        {
            scopePopup.AddCheckItem(ScopeOptions[i].Label, i);
            scopePopup.SetItemChecked(i, true);
        }
        scopePopup.IdPressed += id =>
        {
            var index = (int)id;
            var category = ScopeOptions[index].Category;
            var enabled = !scopePopup.IsItemChecked(index);
            if (enabled)
                _scope.Add(category);
            else
                _scope.Remove(category);
            SyncScopeMenu();
            RefreshReviewList();
        };
        listHeader.AddChild(_scopeMenu);
        _sort = new OptionButton();
        _sort.AddThemeFontOverride("font", _font);
        _sort.AddThemeFontSizeOverride("font_size", 16);
        _sort.AddItem("按楼层");
        _sort.AddItem("按胜率变化");
        _sort.AddItem("按选择损失（恶手排行）");
        _sort.TooltipText = "胜率变化按本局结果计算。若能确认有更好的选项，但无法确定哪项最佳，按保守损失上榜。无法确认实选落后或估值不完整时不上榜。";
        _sort.ItemSelected += _ => RefreshReviewList(orderChanged: true);
        listHeader.AddChild(_sort);
        _items = ListWidget();
        ranking.AddChild(_items);
        _items.SizeFlagsVertical = Control.SizeFlags.ExpandFill;
        _items.ItemSelected += index => ShowListItem(index, userSelected: true);
        var detailSurface = Surface(information, 216);
        var detail = Vertical(detailSurface, 5);
        var detailHeader = Row(detail, 8);
        var detailTitle = Label("节点详情", 20, Gold);
        detailTitle.SizeFlagsHorizontal = Control.SizeFlags.ExpandFill;
        detailHeader.AddChild(detailTitle);
        _viewBattle = Button("查看本场战斗");
        _viewBattle.Visible = false;
        _viewBattle.Pressed += () =>
        {
            _reveal = true;
            Switch(Tab.Battles);
        };
        detailHeader.AddChild(_viewBattle);
        _detailScroll = new ScrollContainer { HorizontalScrollMode = ScrollContainer.ScrollMode.Disabled };
        _detailScroll.SizeFlagsVertical = Control.SizeFlags.ExpandFill;
        detail.AddChild(_detailScroll);
        var content = Vertical(_detailScroll, 6);
        content.SizeFlagsHorizontal = Control.SizeFlags.ExpandFill;
        _details = Label("点曲线或左侧一条记录查看。", 17, Ink, wrap: true);
        content.AddChild(_details);
        _comparison = Vertical(content, 6);
        _combatPanel = new CombatScheduler(_worker.BridgePath, _worker.PythonPath)
        {
            Parallel = File.Exists(ParallelBattlePath)
        };
        MountQueue(header);
        MountReportMenu(header);
        MountLab(main, tabs, chartArea, information, sidebar, reportArea);
        MountRating(main);
        // Keep the practice controls outside the battle panel, which is rebuilt on every selection.
        _practiceBar = new PracticeTriggerBar(
            main, _worker.BridgePath, _worker.PythonPath,
            PreparePractice, Button, Label, Gold, Muted, Line);

        LoadUpdates();
        BuildSettings(settings);
        BuildUpdates();
        BuildHelp(help);
        Switch(Tab.Curve);
        UpdateActions();
    }

    private static void DrawGear(Button button)
    {
        // Draw the outline directly so it does not depend on the game's font.
        var center = button.Size / 2;
        var color = button.ButtonPressed ? Gold : button.IsHovered() ? Mark : Ink;
        var outline = new Vector2[8 * 4 + 1];
        for (var i = 0; i < 8; i++)
        {
            var angle = i * Mathf.Tau / 8;
            outline[i * 4] = center + Vector2.FromAngle(angle - .25f) * 7.5f;
            outline[i * 4 + 1] = center + Vector2.FromAngle(angle - .14f) * 10;
            outline[i * 4 + 2] = center + Vector2.FromAngle(angle + .14f) * 10;
            outline[i * 4 + 3] = center + Vector2.FromAngle(angle + .25f) * 7.5f;
        }
        outline[^1] = outline[0];
        button.DrawPolyline(outline, color, 1.7f, true);
        button.DrawArc(center, 3.3f, 0, Mathf.Tau, 32, color, 1.7f, true);
    }

    private (VBoxContainer Body, ScrollContainer Scroll, Button Close) BuildDialog(
        Button opener, string heading, Vector2 size, string? note = null, bool fitContent = false)
    {
        var shade = new ColorRect
        {
            Visible = false, Color = new Color(0.02f, 0.025f, 0.03f, .8f),
            MouseFilter = Control.MouseFilterEnum.Stop, MouseForcePassScrollEvents = false
        };
        _overlay.AddChild(shade);
        _overlay.Hidden += shade.Hide;
        Fill(shade);
        var center = new CenterContainer();
        shade.AddChild(center);
        Fill(center);
        var panel = new PanelContainer();
        center.AddChild(panel);
        panel.AddThemeStyleboxOverride("panel", Box(Panel, Gold, 2, 20));

        var layout = Vertical(panel, 12);
        var header = Row(layout, 8);
        var title = Label(heading, 27, Gold);
        title.SizeFlagsHorizontal = Control.SizeFlags.ExpandFill;
        header.AddChild(title);
        var close = Button("关闭  Esc");
        header.AddChild(close);
        close.Pressed += shade.Hide;
        shade.Hidden += () =>
        {
            if (_activeDialog != shade) return;
            _activeDialog = null;
            if (opener.IsVisibleInTree()) opener.GrabFocus();
        };

        var scroll = new ScrollContainer
        {
            HorizontalScrollMode = ScrollContainer.ScrollMode.Disabled,
            SizeFlagsVertical = Control.SizeFlags.ExpandFill, FollowFocus = true
        };
        layout.AddChild(scroll);
        var body = Vertical(scroll, 9);
        body.SizeFlagsHorizontal = Control.SizeFlags.ExpandFill;
        if (note != null) layout.AddChild(Label(note, 15, Muted, wrap: true));
        void Resize()
        {
            var height = Math.Min(size.Y, shade.Size.Y * .9f);
            if (fitContent)
                height = Math.Min(height, layout.GetCombinedMinimumSize().Y + body.GetCombinedMinimumSize().Y + 48);
            panel.CustomMinimumSize = new Vector2(Math.Min(size.X, shade.Size.X * .92f), height);
        }
        shade.Resized += Resize;
        if (fitContent) body.MinimumSizeChanged += Resize;
        void Open()
        {
            _activeDialog?.Hide();
            _activeDialog = shade;
            Resize();
            shade.Show();
            scroll.ScrollVertical = 0;
            close.GrabFocus();
        }
        opener.Pressed += Open;
        return (body, scroll, close);
    }

    // Keep keyboard focus in the dialog while background analysis continues.
    private static void TrapFocus(params Button[] controls)
    {
        for (var i = 0; i < controls.Length; i++)
        {
            var control = controls[i];
            control.FocusPrevious = control.FocusNeighborTop = control.GetPathTo(controls[(i + controls.Length - 1) % controls.Length]);
            control.FocusNext = control.FocusNeighborBottom = control.GetPathTo(controls[(i + 1) % controls.Length]);
            control.FocusNeighborLeft = control.FocusNeighborRight = control.GetPathTo(control);
        }
    }

    private void BuildSettings(Button opener)
    {
        var (body, _, close) = BuildDialog(opener, "设置", new Vector2(680, 750), fitContent: true);
        Button SwitchOption(string name, string description, bool enabled, Action<bool> write)
        {
            var row = Row(Surface(body, 0), 16);
            var text = Vertical(row, 4);
            text.SizeFlagsHorizontal = Control.SizeFlags.ExpandFill;
            text.AddChild(Label(name, 19, Mark));
            text.AddChild(Label(description, 16, Ink, wrap: true));
            var toggle = Button("");
            toggle.AccessibilityName = name;
            toggle.SizeFlagsVertical = Control.SizeFlags.ShrinkCenter;
            toggle.ToggleMode = true;
            toggle.AddThemeColorOverride("font_pressed_color", HighestGreen);
            toggle.AddThemeColorOverride("font_hover_pressed_color", HighestGreen);
            toggle.AddThemeStyleboxOverride("pressed", Box(new Color("23372e"), Green, 1, 7));
            toggle.AddThemeStyleboxOverride("hover_pressed", Box(new Color("23372e"), HighestGreen, 1, 7));
            void Update(bool on) => toggle.Text = on ? "已开启" : "已关闭";
            toggle.SetPressedNoSignal(enabled);
            Update(enabled);
            toggle.Toggled += on =>
            {
                write(on);
                Update(on);
            };
            row.AddChild(toggle);
            return toggle;
        }
        var range = Row(Surface(body, 0), 16);
        var rangeText = Vertical(range, 4);
        rangeText.SizeFlagsHorizontal = Grow;
        rangeText.AddChild(Label("对局范围", 19, Mark));
        rangeText.AddChild(Label("通关、未通关和弃局一起计数，再应用左侧筛选。", 16, Ink, wrap: true));
        var labels = RunFilters.Limits.Select(n => n == 0 ? "全部" : $"最近 {n} 局").ToArray();
        _runLimitMenu = Menu(range, labels, Array.IndexOf(RunFilters.Limits, _filters.RunLimit),
            i => ChangeRunLimit(RunFilters.Limits[i]), 148);
        _runLimitMenu.AccessibilityName = "对局范围";
        _runLimitMenu.TooltipText = "选定后自动刷新，不影响正在进行的分析。";
        _runLimitMenu.FocusMode = Control.FocusModeEnum.All;
        _runLimitMenu.SizeFlagsVertical = Control.SizeFlags.ShrinkCenter;
        var parallel = SwitchOption("整局复盘加速", "同时分析两个楼层，更早看到完整曲线。下次分析生效。",
            _worker.ParallelFloors, value => _worker.ParallelFloors = value);
        var battles = SwitchOption("战斗复盘加速", "同时分析两场战斗。电脑负载过高时，自动改为逐场分析。",
            _combatPanel.Parallel, SetBattleParallel);
        body.AddChild(Label("两项加速可同时开启，会增加 CPU 和内存占用。", 15, Muted, wrap: true));
        var automatic = SwitchOption("自动检查更新", "在主菜单每天检查一次 GitHub 正式版。",
            _updates.Automatic, SetAutomaticUpdates);
        var doctor = Button("安装自检");
        doctor.TooltipText = "打开独立自检程序，检查完成后可复制诊断图片。";
        doctor.Pressed += OpenDiagnostics;
        body.AddChild(doctor);
        TrapFocus(close, _runLimitMenu, parallel, battles, automatic, doctor);
    }

    private void OpenDiagnostics()
    {
        try
        {
            var folder = Path.GetDirectoryName(typeof(Entry).Assembly.Location)!;
            var file = Path.Combine(folder, "SpireReviewDoctor.exe");
            using var process = Process.Start(new ProcessStartInfo(file, "--from game")
                { WorkingDirectory = folder, UseShellExecute = false });
        }
        catch (Exception)
        {
            _activeDialog?.Hide();
            _mainStatus.Text = "自检启动失败，请双击安装包中的「尖塔复盘自检.exe」。";
        }
    }

    private void BuildHelp(Button opener)
    {
        var (body, scroll, close) = BuildDialog(opener, "复盘说明", new Vector2(820, 760), ReviewHelp.Note);
        body.AddChild(Label("基础概念", 20, Gold));
        var concepts = Vertical(Surface(body, 0), 7);
        foreach (var (term, definition) in ReviewHelp.Concepts)
        {
            var line = Row(concepts, 12);
            var name = Label(term, 17, Mark);
            name.CustomMinimumSize = new Vector2(84, 0);
            line.AddChild(name);
            var description = Label(definition, 17, Ink, wrap: true);
            description.SizeFlagsHorizontal = Control.SizeFlags.ExpandFill;
            line.AddChild(description);
        }
        body.AddChild(Label("常见问题", 20, Gold));
        var items = new List<(Button Button, Control Answer)>();
        void Expand(int selected)
        {
            for (var i = 0; i < items.Count; i++)
            {
                var (button, answer) = items[i];
                answer.Visible = i == selected;
                button.Text = (answer.Visible ? "▾  " : "▸  ") + "Q：" + ReviewHelp.Questions[i].Question;
                button.AddThemeColorOverride("font_color", answer.Visible ? Mark : Ink);
            }
        }
        foreach (var item in ReviewHelp.Questions)
        {
            var index = items.Count;
            var question = Button("");
            question.Alignment = HorizontalAlignment.Left;
            question.AutowrapMode = TextServer.AutowrapMode.WordSmart;
            question.AddThemeFontSizeOverride("font_size", 17);
            body.AddChild(question);
            var answer = Vertical(body, 10);
            void AddParagraph(string content, int size, Color color)
            {
                var text = Label(content, size, color, wrap: true);
                text.AddThemeConstantOverride("line_spacing", 3);
                answer.AddChild(text);
            }
            for (var i = 0; i < item.Sections.Length; i++)
            {
                var (text, note) = item.Sections[i];
                AddParagraph(i == 0 ? "A：\n" + text : text, 17, Ink);
                if (note != null) AddParagraph("* " + note, 15, Muted);
            }
            if (item.Example == ReviewHelp.Illustration.AiWeight) AddWeightExample(answer);
            if (item.Example == ReviewHelp.Illustration.ChoiceLoss) AddChoiceLossExample(answer);
            if (item.Example == ReviewHelp.Illustration.Legend) AddComparisonLegend(answer);
            items.Add((question, answer));
            question.Pressed += async () =>
            {
                Expand(answer.Visible ? -1 : index);
                if (!answer.Visible) return;
                // Let wrapped text and the previously open answer finish resizing first.
                await _tree.ToSignal(_tree, SceneTree.SignalName.ProcessFrame);
                if (!GodotObject.IsInstanceValid(answer) || !answer.IsVisibleInTree()) return;
                scroll.EnsureControlVisible(answer);
                scroll.EnsureControlVisible(question);
            };
        }
        TrapFocus(items.Select(item => item.Button).Prepend(close).ToArray());
        opener.Pressed += () => Expand(-1);
    }

    private void AddExampleRow(Node table, params (string Text, Color Color)[] cells)
    {
        var row = Row(table, 12);
        for (var i = 0; i < cells.Length; i++)
        {
            var cell = Label(cells[i].Text, 16, cells[i].Color);
            if (i == 0)
                cell.SizeFlagsHorizontal = Control.SizeFlags.ExpandFill;
            else
            {
                cell.CustomMinimumSize = new Vector2(90, 0);
                cell.HorizontalAlignment = HorizontalAlignment.Right;
            }
            row.AddChild(cell);
        }
    }

    private void AddWeightExample(Node answer)
    {
        answer.AddChild(Label(ReviewHelp.WeightExample, 17, Ink, wrap: true));
        var table = Vertical(Surface(answer, 0), 4);
        AddExampleRow(table, ("选项", Muted), ("AI 权重", Muted), ("预计胜率", Muted));
        AddExampleRow(table, ("锻造 A", Ink), ("70%", Mark), ("80%", Ink));
        AddExampleRow(table, ("锻造 B", Ink), ("30%", Ink), ("83%", HighestGreen));
        answer.AddChild(Label(ReviewHelp.WeightComparison, 17, Ink, wrap: true));
        answer.AddChild(Label(ReviewHelp.WeightConclusion, 17, Mark, wrap: true));
    }

    private void AddChoiceLossExample(Node answer)
    {
        var table = Vertical(Surface(answer, 0), 4);
        AddExampleRow(table, ("选项", Muted), ("预计胜率", Muted));
        AddExampleRow(table, ("休息", Ink), ("80%", Ink));
        AddExampleRow(table, ("锻造 A", Ink), ("78%", Ink));
        AddExampleRow(table, ("锻造 B（实选）", Mark), ("75%", Mark));
        var steps = Label(ReviewHelp.LossSteps, 16, Ink, wrap: true);
        steps.AddThemeConstantOverride("line_spacing", 4);
        answer.AddChild(steps);
        answer.AddChild(Label(ReviewHelp.LossTotal, 17, Mark, wrap: true));
        answer.AddChild(Label(ReviewHelp.LossNote, 16, Ink, wrap: true));
    }

    private void AddComparisonLegend(Node answer)
    {
        var examples = Vertical(Surface(answer, 0), 9);
        var roleWidth = Math.Max(94f, Mathf.Ceil(_font.GetStringSize(
            ReviewHelp.Recommended.Role + AiSuffix, fontSize: 16).X) + 4);
        void Example((string Role, double Win, string Meaning) sample, Color color,
            bool actual = false, bool peak = false, bool ai = false)
        {
            var row = ComparisonLine(examples, actual);
            Control role = ai ? AiLabel(sample.Role, color, child: false) : Label(sample.Role, 16, color);
            role.CustomMinimumSize = new Vector2(roleWidth, 0);
            row.AddChild(role);
            row.AddChild(ComparisonRate(sample.Win, color, peak));
            var meaning = Label(sample.Meaning, 16, Ink, wrap: true);
            meaning.SizeFlagsHorizontal = Control.SizeFlags.ExpandFill;
            row.AddChild(meaning);
            row.AddThemeConstantOverride("separation", 14);
        }
        Example(ReviewHelp.Played, Mark);
        Example(ReviewHelp.Actual, ResultBlue, actual: true);
        Example(ReviewHelp.Best, Muted, peak: true);
        Example(ReviewHelp.Recommended, Ink, ai: true);
        var actualRole = $"[color=#{ResultBlue.ToHtml(false)}]{ReviewHelp.Actual.Role}[/color]";
        var note = new RichTextLabel
        {
            BbcodeEnabled = true, Text = ReviewHelp.LegendNote(actualRole),
            FitContent = true, ScrollActive = false, AutowrapMode = TextServer.AutowrapMode.WordSmart,
            MouseFilter = Control.MouseFilterEnum.Ignore
        };
        note.AddThemeFontOverride("normal_font", _font);
        note.AddThemeFontSizeOverride("normal_font_size", 16);
        note.AddThemeColorOverride("default_color", Ink);
        note.AddThemeConstantOverride("line_separation", 3);
        answer.AddChild(note);
    }

    public void Tick()
    {
        if (!GodotObject.IsInstanceValid(_overlay))
            return;
        var manager = RunManager.Instance;
        var canOpen = NRun.Instance is null || manager is null || manager.HasRunEnded ||
            NOverlayStack.Instance?.Peek() is NGameOverScreen ||
            (PracticeSandbox.IsIsolated && PracticeSandbox.State == PracticeState.Playing);
        _open.Visible = canOpen && !_overlay.Visible;
        if (PracticeBranch.IsFastForwarding)
            return;
        TickUpdates();
        if (!canOpen)
            _overlay.Hide();
        var f4 = Input.IsPhysicalKeyPressed(Key.F4);
        var escape = Input.IsPhysicalKeyPressed(Key.Escape);
        if (canOpen && f4 && !_previousF4)
        {
            ReviewDiagnostics.Mark("f4");
            Toggle();
        }
        if (_overlay.Visible && escape && !_previousEscape && !RunMenuOpen)
        {
            if (_activeDialog is not null) _activeDialog.Hide();
            else if (InLab && _pile != null) CloseInventory();
            else _overlay.Hide();
        }
        _previousF4 = f4;
        _previousEscape = escape;
        if (_overlay.Visible && ActiveProfileNumber != _profile.Number)
            SyncRunProfile();
        CompletePending();
        _combatPanel.Tick();
        var returning = ReturnFromPractice();
        _practiceBar.Tick();
        TickReplayQueue(pauseOnReturn: returning);
        TickLab();
        TickRating();
        if (_listTask is not null && _index.Runs.Count == 0)
            _mainStatus.Text = "正在读取对局…";
        if (_analysisRun is { } active)
        {
            _backgroundStatus.Visible = true;
            _backgroundStatus.Text = _pendingAnalysis is { } next
                ? $"正在停止：{active.Date} {active.Title} · {active.ReportName}，随后分析：{next.Date} {next.Title} · {next.ReportName}"
                : $"正在分析：{active.Date} {active.Title} · {active.ReportName} · " +
                  (_reportTask != null ? _worker.Progress : _paused ? "战斗已暂停" : "战斗复盘") +
                  (_queuedReport is { } queued ? $" · 随后生成 {queued.ReportName}" : "");
        }
    }

    private void Toggle()
    {
        if (_overlay.Visible)
        {
            _overlay.Hide();
            return;
        }
        _overlay.Show();
        ReviewDiagnostics.Mark("menu");
        SyncRunProfile();
        Refresh();
    }

    // A listing may have started before the report was saved. Keep only the
    // new slot identities until that one listing has been consumed.
    private readonly List<(string Path, bool Aiow)> _savedDuringListing = new();

    private void Refresh()
    {
        if (_listTask is not null) return;
        _savedDuringListing.Clear();
        _listTask = _worker.GetRuns(_filters.RunLimit);
        _runCount.Text = "读取中";
        if (_index.Runs.Count == 0)
            _emptyRuns.Text = "正在读取已结束的对局…";
        UpdateActions();
    }

    private void ChangeRunLimit(int limit)
    {
        if (limit == _filters.RunLimit) return;
        _filters.RunLimit = limit;
        if (!_index.Covers(limit)) Refresh();
        ChangeFilters();
    }

    private RunChoice? SelectedRecording => _selectedRun >= 0 && _selectedRun < _visibleRuns.Count
        ? _visibleRuns[_selectedRun] : null;

    private RunChoice? SelectedRun
    {
        get
        {
            if (SelectedRecording is not { } run || !run.SupportsAiow) return SelectedRecording;
            if (RunChoice.FilePath(_reviewedRun) == run.Path) return run.ForReport(_useAiow);
            // Prefer an existing report if only AIow has been generated.
            return run.SavedFormat == 0 && !_saved.ContainsKey(run.Key) &&
                (run.AiowSavedFormat == 24 || _saved.ContainsKey(run.ForReport(true).Key)) ? run.ForReport(true) : run;
        }
    }
    private void ChooseReport(bool aiow)
    {
        if (SelectedRecording is not { SupportsAiow: true } run || run.Path != RunChoice.FilePath(_reviewedRun)) return;
        if (aiow != _useAiow) Browse(run.ForReport(aiow));
    }

    // Only the curve tab can consume this temporary view. Battle scheduling,
    // practice, ratings and completed-report caching still require a real report.
    private Report? FloorOverview => _report is null && _analysisRun is { } run && run.Key == _reviewedRun &&
        _analysisPreview is { FloorPreview: true } preview ? preview : null;
    private bool SelectedRunOnPage => _selectedRun >= _pageStart && _selectedRun < _pageStart + _pageSize;

    // A choice-only task cannot fill in missing combat recommendations.
    private string? RecommendationProgress()
    {
        if (_reviewedRun is not { } path) return null;
        if (_pendingAnalysis?.Key == path || _queuedReport?.Key == path) return "等待计算…";
        if (!_deepAnalysis && _analysisRun?.Key == path && _reportTask is { IsCompleted: false })
            return _pendingAnalysis is null ? "正在计算推荐…" : "正在停止…";
        return _analysisIssues.GetValueOrDefault(path);
    }

    private void ApplyRunFilters()
    {
        _visibleRuns = _filters.Match(_index.Runs, _profile);
        _selectedRun = _visibleRuns.FindIndex(r => r.Path == RunChoice.FilePath(_reviewedRun));
        if (_selectedRun < 0)
        {
            // A filter is not a request to open or analyze the first match. Detach
            // a hidden read, leaving any explicitly started analysis running.
            if (_reviewedRun is not null)
            {
                CancelBrowseRead();
                _readTask = null;
                _readRun = null;
                _reviewedRun = null;
                _report = null;
                _headline.Text = "选择一局开始复盘";
                _mainStatus.TooltipText = "";
                _notes.Visible = false;
                Switch(_tab);
            }
            _selectedRun = _visibleRuns.Count == 0 ? -1 : 0;
        }
        ShowFilteredRuns();
        if (_reviewedRun is null)
            _mainStatus.Text = _visibleRuns.Count == 0 ? _emptyRuns.Text : "点击左侧的一局打开复盘。";
        else if (SelectedRun is { UnsupportedReason.Length: > 0 } unavailable)
            _mainStatus.Text = unavailable.UnsupportedReason;
    }

    private bool CanStart => _analysisRun == null && _pendingAnalysis == null && _queuedReport == null && !_analysisBlocked;
    private bool ViewingOtherRun => _pendingAnalysis != null ||
        (_analysisRun != null && _analysisRun.Key != _reviewedRun);

    private void Browse(RunChoice? requested = null)
    {
        if ((requested ?? SelectedRun) is not { } run) return;
        bool sameRecording = RunChoice.FilePath(_reviewedRun) == run.Path;
        bool passive = requested != null || run.Aiow;
        if (_reviewedRun == run.Key && (_readTask != null || _analysisRun?.Key == run.Key)) return;
        if (_reviewedRun == run.Key && _report != null &&
            (!CanStart || !NeedsBattles(run.Key, _report))) return;
        CancelBrowseRead();
        if (_analysisRun?.Key != run.Key) CheckSessionInputs(run);
        _reviewedRun = run.Key;
        _readTask = null;
        _readRun = null;
        _report = null;
        _headline.Text = run.Title + "  ·  " + run.Result;
        _mainStatus.Text = "正在读取这局…";
        _mainStatus.TooltipText = "";
        _notes.Text = "";
        _notes.Visible = false;
        // Bind in-memory data before painting the tab. No intermediate empty rating.
        if (!string.IsNullOrEmpty(run.UnsupportedReason))
        {
            Switch(_tab);
            _mainStatus.Text = run.UnsupportedReason;
        }
        else if (_queuedReport?.Key == run.Key)
        {
            _mainStatus.Text = $"完成当前分析后生成 {run.ReportName}。";
            Switch(_tab, sameRecording ? _positionId : null, preserveListScroll: sameRecording);
        }
        else if (_analysisRun?.Key == run.Key && _analysisPreview is { } preview)
            Display(preview, preserveSelection: sameRecording);
        else if (_saved.TryGetValue(run.Key, out var saved))
            ShowSaved(run, saved, CanStart && !passive);
        else
        {
            Switch(_tab, sameRecording ? _positionId : null, preserveListScroll: sameRecording);
            _readRun = run;
            // Remember the intent at click time. Finishing A during the read
            // must not silently turn a look at B into a request to analyze B.
            _readMayAnalyze = CanStart && !passive && (!run.SupportsAiow || run.ReportFormat == 0);
            _readTask = ReviewWorker.ReadSaved(run.Path, run.ReportFormat,
                !run.Legacy && (run.ReplayAvailable || run.ReportFormat == 24) ? _index.ReplayRevision : 0,
                run.ReportBucket, run.Aiow);
        }
        UpdateActions();
    }

    private void ShowSaved(RunChoice run, Report saved, bool mayAnalyze)
    {
        if (mayAnalyze && CanStart && !run.SupportsAiow)
            OwnBattles(run, saved);
        else if (_analysisRun?.Key != run.Key && _pendingAnalysis?.Key != run.Key)
            ReadBattlesOnly(run.Key, saved);
        Display(saved, preserveSelection: RunChoice.FilePath(_run) == run.Path);
    }

    private void Analyze(bool refresh = false)
    {
        if (!SelectedRunOnPage || SelectedRun is not { } run || _pendingAnalysis != null)
            return;
        if (!string.IsNullOrEmpty(run.UnsupportedReason))
        {
            _mainStatus.Text = run.UnsupportedReason;
            UpdateActions();
            return;
        }
        if (_analysisBlocked || _analysisRun?.Key == run.Key) return;
        if (_reviewedRun != run.Key)
        {
            Browse();
            if (_analysisRun == null || _analysisRun.Key == run.Key) return;
        }
        if (!refresh && (CanQueueReport(run) || _queuedReport?.Key == run.Key))
        {
            _queuedReport = _queuedReport?.Key == run.Key ? null : run;
            _dirty = true;
            UpdateActions();
            return;
        }
        _queuedReport = null;
        CancelBrowseRead();
        _readTask = null;
        _readRun = null;
        if (_analysisRun != null)
        {
            _pendingAnalysis = run;
            _pendingRefresh = refresh;
            if (_report is null) _mainStatus.Text = "等待计算…";
            _dirty = true;
            StopBattleWork();
            if (_reportTask != null) _worker.CancelAnalysis();
            StartPendingIfReady();
        }
        else
            StartAnalysis(run, refresh);
        UpdateActions();
    }

    private void StartPendingIfReady()
    {
        if (_pendingAnalysis is not { } next || _reportTask != null || _combatPanel.Busy) return;
        _pendingAnalysis = null;
        EndAnalysis();
        StartAnalysis(next, _pendingRefresh);
    }

    private void EndAnalysis()
    {
        _analysisRun = null;
        _analysisPreview = null;
        _backgroundStatus.Visible = false;
        _dirty = true;
        UpdateActions();
    }

    private void StartAnalysis(RunChoice run, bool refresh)
    {
        _analysisIssues.Remove(run.Key);
        var saved = _saved.GetValueOrDefault(run.Key);
        if (!refresh && saved != null)
        {
            OwnBattles(run, saved);
            if (_reviewedRun == run.Key && _report != saved) Display(saved);
            UpdateActions();
            return;
        }
        if (refresh) ForgetBattles(run.Key);
        _analysisRun = run;
        _analysisPreview = saved;
        _reportTask = _worker.Analyze(run.Path, refresh || run.SupportsAiow && saved == null && run.ReportFormat > 0,
            aiow: run.Aiow);
        if (_reviewedRun == run.Key) _dirty = true;
        if (_reviewedRun == run.Key && _report is null)
            _mainStatus.Text = "正在分析这局…";
        UpdateActions();
    }

    private void CompletePending()
    {
        if (_reportTask is not null && _worker.TakePreview() is { } preview)
        {
            _analysisPreview = preview;
            if (!preview.FloorPreview) _queueDirty = true;
            if (_reviewedRun == _analysisRun?.Key)
                Display(preview, preserveSelection: _report is not null || _positionId != null);
        }
        if (_listTask is { IsCompleted: true } list)
        {
            _listTask = null;
            try
            {
                var received = list.GetAwaiter().GetResult();
                // Coalesce rapid changes. Reuse a wider response, and follow
                // a narrower one with at most one read for the current range.
                if (received.Covers(_filters.RunLimit) || !_index.Covers(_filters.RunLimit))
                {
                    _index = received;
                    foreach (var slot in _savedDuringListing)
                        _index.RecordSaved(slot.Path, slot.Aiow);
                }
                _savedDuringListing.Clear();
                if (!_index.Covers(_filters.RunLimit)) Refresh();
                LoadRunChoices();
                ApplyRunFilters();
                var recording = _index.Recording ? "静默录制已开启。" : "静默录制未开启。";
                string journal = RunJournal.Error is not null ? "主线录制异常" : "主线录制已开启";
                _captureStatus.Text = journal + " · " + recording + "\n" + (_checkpoints?.Status ?? "房间存档录制启动失败。");
                _captureStatus.TooltipText = RunJournal.Error ?? "记录游戏确认的操作和实际读档位置，保留核对局面所需的独立副本。";
                if (_report is not null)
                    Display(_report, preserveSelection: true);
            }
            catch (Exception error)
            {
                _runCount.Text = $"{_visibleRuns.Count} 局";
                if (_index.Runs.Count == 0)
                {
                    _runCount.Text = "";
                    _emptyRuns.Text = "无法读取对局，请点击上方「安装自检」。";
                }
                ShowError(error);
            }
            UpdateActions();
        }
        if (_readTask is { IsCompleted: true } read)
        {
            var run = _readRun!;
            var mayAnalyze = _readMayAnalyze;
            _readTask = null;
            _readRun = null;
            try
            {
                var saved = read.GetAwaiter().GetResult();
                if (saved is not null)
                {
                    _saved[run.Key] = saved;
                    _analysisIssues.Remove(run.Key);
                }
                if (_reviewedRun == run.Key)
                {
                    // A newer live preview always wins over a slower disk read.
                    if (_analysisRun?.Key == run.Key && _analysisPreview is { } live)
                        Display(live, preserveSelection: _report is not null || _positionId != null);
                    else if (saved is not null)
                        ShowSaved(run, saved, mayAnalyze);
                    else if (CanStart && mayAnalyze)
                        StartAnalysis(run, false);
                    else if (run.SupportsAiow && run.ReportFormat > 0 && _analysisRun?.Key != run.Key)
                    {
                        _analysisIssues[run.Key] = run.NeedsCardRebuild
                            ? "旧版 SpireNet 报告合并了同名手牌的推荐权重。新版会按单张计算，保留旧版文件。"
                            : "保存的报告版本或内容无法核对。其他报告不受影响。";
                    }
                    else if (_report is null)
                        _mainStatus.Text = _analysisRun?.Key == run.Key
                            ? "正在分析这局…" : "这局还没有分析结果。";
                }
            }
            catch (Exception error) { ShowError(error); }
            UpdateActions();
        }
        if (_reportTask is { IsCompleted: true } analysis)
        {
            var finished = _analysisRun!;
            var next = _pendingAnalysis;
            var deep = _deepAnalysis;
            _deepAnalysis = false;
            _reportTask = null;
            if (_reviewedRun == finished.Key || (next is not null && _reviewedRun == next.Key)) _dirty = true;
            _backgroundStatus.Visible = false;
            bool completed = false;
            try
            {
                var result = analysis.GetAwaiter().GetResult();
                _saved[finished.Key] = result;
                if (finished.SupportsAiow && result is { SavedAt.Length: > 0, CacheFormat: 24 })
                {
                    _index.RecordSaved(finished.Path, finished.Aiow);
                    if (_listTask != null) _savedDuringListing.Add((finished.Path, finished.Aiow));
                }
                _analysisPreview = result;
                _queueDirty = true;
                if (_reviewedRun == finished.Key)
                    Display(result, preserveSelection: _report is not null || _positionId != null);
                completed = true;
            }
            catch (OperationCanceledException)
            {
                if (!deep) _analysisIssues[finished.Key] = "分析已停止";
                if (_reviewedRun == finished.Key)
                    _mainStatus.Text = "分析已停止。";
            }
            catch (Exception error)
            {
                _diagnose.Visible = true;
                if (!deep) _analysisIssues[finished.Key] = "计算失败，请重试";
                if (_report is null && _reviewedRun == finished.Key)
                    _mainStatus.Text = "计算失败，可点击上方「安装自检」。";
                if (next is not null && _reviewedRun == next.Key && _report is null)
                    _mainStatus.Text = "这局还没有分析结果。";
                _analysisBlocked = next is not null;
                _pendingAnalysis = null;
                _backgroundStatus.Visible = true;
                _backgroundStatus.Text = $"{finished.Date} {finished.Title} · {finished.ReportName} 分析失败：{error.Message}" +
                    (next is null ? "" : "；未开始另一局，请重开游戏后再试。");
                GD.PushWarning("[SpireReview] " + error.Message);
            }
            if (!completed)
            {
                StopBattleWork();
                _analysisPreview = null;
                if (_reviewedRun == finished.Key)
                {
                    if (finished.SupportsAiow && _saved.TryGetValue(finished.Key, out var prior))
                    {
                        Display(prior, preserveSelection: true);
                        ReadBattlesOnly(finished.Key, prior);
                    }
                    else if (_report is null) Switch(_tab);
                    else if (_tab == Tab.Curve && _report.Points.Any(p => p.Id == _positionId && p.HasMenuPreview))
                        Switch(_tab, _positionId, preserveListScroll: true);
                }
                if (_pendingAnalysis == null) _analysisRun = null;
            }
            else if (next == null && !_combatPanel.Busy && !NeedsBattles(finished.Key, _analysisPreview!))
            {
                StopBattleWork();
                EndAnalysis();
                if (finished.Aiow && _reviewedRun == finished.Key && _overlay.Visible)
                    ReadBattlesOnly(finished.Key, _saved[finished.Key]);
            }
            UpdateActions();
        }
        StartPendingIfReady();
        StartQueuedReport();
    }

    private void ShowError(Exception error)
    {
        _diagnose.Visible = true;
        _mainStatus.Text = "打开失败：" + error.Message;
        GD.PushWarning("[SpireReview] " + error.Message);
    }

    private void UpdateActions()
    {
        var selected = SelectedRun;
        var reading = _readTask is not null;
        var waiting = !SelectedRunOnPage || selected is null || _pendingAnalysis is not null ||
            !string.IsNullOrEmpty(selected.UnsupportedReason);
        bool busy = _analysisRun != null;
        bool active = busy && selected?.Key == _analysisRun?.Key;
        bool showing = _report != null && selected?.Key == _reviewedRun;
        _refresh.Disabled = _listTask != null;
        bool reports = selected?.SupportsAiow == true;
        bool complete = showing && (!reports || HasCompletedReport(_reviewedRun!)) &&
            !NeedsBattles(_reviewedRun!, _report!);
        bool queued = selected != null && _queuedReport?.Key == selected.Key;
        bool rebuild = selected is { SupportsAiow: true, ReportFormat: > 0 } && selected.Key == _reviewedRun &&
            !showing && !reading && !active && _analysisIssues.ContainsKey(selected.Key);
        _analyze.Text = active ? "分析中…" : reading ? "读取中…" : queued ? "取消排队" :
            reports && complete ? "已打开" : CanQueueReport(selected) ? "接着生成" :
            busy ? "改为分析这局" : rebuild ? "打开报告" : complete ? "打开这局" : !reports ? "分析这局" :
            showing && HasCompletedReport(_reviewedRun!) ? "补全战斗" : "生成报告";
        _analyze.Disabled = waiting || reading || active || _analysisBlocked || (reports && complete) ||
            (rebuild && !busy && !queued);
        _analyze.TooltipText = queued ? "仅取消排队的报告，当前分析会继续。" :
            CanQueueReport(selected) ? "当前报告和战斗分析全部结束后，自动生成这一份。" : "";
        _reanalyze.Text = reports ? "重新生成" : "重新分析";
        _reanalyze.Disabled = waiting || reading || busy || (!showing && !rebuild) || _analysisBlocked;
        if (rebuild && !queued && _pendingAnalysis == null && !_analysisBlocked)
            _mainStatus.Text = _analysisIssues[selected!.Key] +
                $" 点击左下角的「{(busy ? _analyze.Text : _reanalyze.Text)}」。";
        else if (selected is { SupportsAiow: true } && selected.Key == _reviewedRun && _report == null &&
            !reading && !active && _pendingAnalysis == null && !_analysisBlocked && !_analysisIssues.ContainsKey(selected.Key))
            _mainStatus.Text = queued ? $"完成当前分析后生成 {selected.ReportName}。" :
                $"本局尚无 {selected.ReportName}，点击左下角的「{_analyze.Text}」。";
        UpdateReportMenu(selected);
    }

    private void Display(Report report, bool preserveSelection = false)
    {
        if (report.FloorPreview && report != FloorOverview) return;
        _headline.Text = report.Title + "  ·  " + report.Result;
        var profile = _reviewedRun is null ? "" : "    " + _profile.Label(RunChoice.FilePath(_reviewedRun)!);
        var info = report.Date + profile + "    " + report.Version;
        if (report.FloorPreview)
        {
            _mainStatus.Text = info + $"    楼层概览 · {report.Points.Count} 层";
            // A new run must replace the previous battle and practice controls even before details arrive.
            if (_run != _reviewedRun)
                Switch(_tab);
            else if (_tab == Tab.Curve)
                Switch(_tab, _positionId, preserveListScroll: _positionId != null);
            return;
        }
        _report = report;
        _queueDirty = true;
        _mainStatus.Text = info + "    " + report.Decisions.Count + " 条决策记录";
        if (DateTimeOffset.TryParse(report.SavedAt, CultureInfo.InvariantCulture, DateTimeStyles.None, out var savedAt))
        {
            var stamp = savedAt.ToLocalTime().ToString("yyyy-MM-dd HH:mm", CultureInfo.InvariantCulture);
            _mainStatus.Text += report.FromCache ? $"    本地结果 · {stamp}" : $"    已保存 · {stamp}";
        }
        _mainStatus.TooltipText = report.Model.Count > 0 ? "模型  " + string.Join("、", report.Model) : "";
        if (report.OldReplay)
        {
            _mainStatus.Text += "    旧版重放 · 只读";
            _mainStatus.TooltipText += "\n保留原报告的估值。重放版本已改变，请重新生成这份报告后查看战斗模拟。";
        }
        if (report.Legacy)
        {
            _mainStatus.Text += report.Original ? "    旧版原报告" : "    旧版录制 · 0.14.3";
            _mainStatus.TooltipText += "\n重新分析使用 0.14.3，保留原报告。旧局缺少的战斗操作或画面无法补录。";
        }
        if (report.Journal is { } log)
        {
            _mainStatus.TooltipText += $"\n主线局外操作 {log.Committed} 次，已定位 {log.Matched} 次，未核实 {log.Unverified} 次"
                + $"\n已恢复 {log.Recovered} 个画面，其中重放还原 {log.Replayed} 个。读档后排除 {log.Discarded} 次局外操作"
                + $"\n可核对备选的选择 {log.Valued}/{log.Choices}，操作记录与 Advisor 分歧 {log.Conflicts} 次";
        }
        if (report.CombatActions > 0)
            _mainStatus.TooltipText += $"\n战斗操作 {report.CombatActions} 手，已估值 {report.CombatActions - report.UnvaluedActions} 手";
        _notes.Text = string.Join("  ", report.Warnings.Distinct().Take(2));
        _notes.TooltipText = string.Join("\n", report.Warnings.Distinct());
        _notes.Visible = _notes.Text.Length > 0;
        // TickLab coalesces report and combat updates and waits for open menus
        // to close. Calling Switch here would destroy the active dropdown.
        if (preserveSelection && InLab && _lab.Visible && _run == _reviewedRun)
        {
            _dirty = true;
            return;
        }
        preserveSelection |= Report.IsFloorId(_positionId);
        if (!preserveSelection)
            _sort.Select(0);
        Switch(_tab, preserveSelection ? _positionId : null,
            preserveListScroll: preserveSelection);
    }

    private void Switch(Tab tab, string? selection = null, bool preserveListScroll = false)
    {
        if (_tab != tab) _reportArea.ScrollVertical = 0;
        var overview = FloorOverview;
        // During verification only estimates change. Leave the list alone,
        // including any scrollbar drag, while the player browses it.
        if (overview != null && tab == Tab.Curve && _tab == tab && _run == _reviewedRun &&
            _points.Count == overview.Points.Count && _pointIndex >= 0 &&
            overview.Points[_pointIndex].Id == _positionId && Report.IsFloorId(_positionId))
        {
            UpdateFloorCurve(overview);
            _details.Text = string.Join("\n", ReviewDetails(_points[_pointIndex]));
            return;
        }
        if (_tab == Tab.Curve && tab == Tab.Rating && _run == _reviewedRun)
            selection ??= _positionId;
        if (_tab == Tab.Rating && tab == Tab.Curve && _run == _reviewedRun)
            selection ??= _positionId;
        SwitchLab(tab, ref selection);
        if (overview != null && Report.IsFloorId(_positionId)) selection ??= _positionId;
        var scroll = preserveListScroll ? CaptureListScroll() : default;
        bool keepVisible = false;
        if (_report != null && Report.IsFloorId(selection))
        {
            // One row per floor becomes several operations. Anchor a visible
            // selection at its old height, or keep the independently scrolled top row.
            int index = _targets.IndexOf(selection);
            if (index >= 0)
            {
                var bounds = ListItemBounds(index);
                keepVisible = bounds.End.Y > scroll.Value && bounds.Position.Y < scroll.Value + _items.GetVScrollBar().Page;
                if (keepVisible)
                    scroll = new ListScroll(selection, scroll.Value - bounds.Position.Y, scroll.Value);
            }
            selection = _report.ResolveFloor(selection);
            scroll = scroll with { Anchor = _report.ResolveFloor(scroll.Anchor) };
            _sort.Select(0);
        }
        if (!preserveListScroll)
            _comparisonState = null;
        _tab = tab;
        _positionId = selection;
        for (var i = 0; i < _tabs.Count; i++)
            _tabs[i].SetPressedNoSignal(i == (int)tab);
        _items.Clear();
        _targets.Clear();
        _scopeMenu.Visible = _sort.Visible = tab == Tab.Curve && overview == null;
        _ratingView.Visible = tab == Tab.Rating && (_report != null ||
            (_reviewedRun != null && SelectedRun is { UnsupportedReason.Length: 0 }));
        _points = Array.Empty<Position>();
        _pointIndex = -1;
        UpdatePointButtons();
        ClearComparison();
        _details.Text = "点曲线或左侧一条记录查看。";
        if (InLab) { RenderLab(); return; }
        if (tab == Tab.Rating)
        {
            _practiceBar.Hide();
            _dirty = true;
            RenderRating();
            return;
        }
        _itemsHeader.Text = "楼层操作";
        if (overview != null)
        {
            _itemsHeader.Text = "楼层概览";
            UpdateFloorCurve(overview);
            foreach (var point in _points)
                AddItem($"第 {point.Floor} 层 · {point.ReviewLabel}", point.Id);
            ShowListItem(Math.Max(0, _targets.IndexOf(selection)), revealSelection: !preserveListScroll);
            if (preserveListScroll) RestoreListScroll(scroll);
            return;
        }
        if (_report is not { } report)
        {
            _chartCaption.Text = "先打开一局。";
            _chart.QueueRedraw();
            return;
        }

        _points = report.Points;
        _chartCaption.Text = _points.Any(row => row.Pwin.HasValue)
            ? "虚线表示录制或估值不连续。"
            : "这局没有可画胜率曲线的录制。";
        FillReviewList(revealSelection: !preserveListScroll);
        if (preserveListScroll)
            RestoreListScroll(scroll);
        // The practice bar and warnings can shrink the list after this draw.
        if (keepVisible && selection != null)
            _tree.Connect(SceneTree.SignalName.ProcessFrame, Callable.From(() =>
            {
                if (_report != report || _tab != Tab.Curve || _positionId != selection ||
                    !GodotObject.IsInstanceValid(_items) || !_items.IsVisibleInTree()) return;
                var index = _targets.IndexOf(selection);
                if (index >= 0) RevealListItem(index);
            }), (uint)(GodotObject.ConnectFlags.OneShot | GodotObject.ConnectFlags.Deferred));
        _chart.QueueRedraw();
    }

    private void UpdateFloorCurve(Report overview)
    {
        _points = overview.Points;
        var count = _points.Count(p => p.Pwin.HasValue);
        _chartCaption.Text = count == 0 ? "正在核对各层实战估值…" :
            $"各层首个实战局面 · 已显示 {count}/{_points.Count} 层 · 正在整理操作明细…";
        _chart.QueueRedraw();
    }

    private void SyncScopeMenu()
    {
        var popup = _scopeMenu.GetPopup();
        for (var i = 0; i < ScopeOptions.Length; i++)
            popup.SetItemChecked(i, _scope.Contains(ScopeOptions[i].Category));
        _scopeMenu.Text = _scope.Count == ScopeOptions.Length ? "范围 ▾" : $"范围 {_scope.Count}/{ScopeOptions.Length} ▾";
    }

    private void RefreshReviewList(bool orderChanged = false)
    {
        if (orderChanged)
        {
            _positionId = null;
            FillReviewList();
            _items.GetVScrollBar().Value = 0;
            return;
        }
        var scroll = CaptureListScroll();
        FillReviewList(revealSelection: false, keepHiddenSelection: false);
        RestoreListScroll(scroll);
    }

    private void FillReviewList(bool revealSelection = true, bool keepHiddenSelection = true)
    {
        _items.Clear();
        _targets.Clear();
        var allCategories = _scope.Count == ScopeOptions.Length;
        var order = (ReviewOrder)_sort.Selected;
        _itemsHeader.Text = order switch
        {
            ReviewOrder.Change => "胜率变化",
            ReviewOrder.Loss => "选择损失",
            _ => "楼层操作",
        };
        var rows = _points.Where(point => allCategories || _scope.Contains(point.ReviewCategory));
        foreach (var point in Position.OrderChoices(rows, order))
        {
            var metric = order switch
            {
                ReviewOrder.Change => "  ·  " + Delta(point.Change!.Value),
                ReviewOrder.Loss => "  ·  " + LossText(point, point.ChoiceLoss!.Value),
                _ => "",
            };
            AddItem($"第 {point.Floor} 层 · {point.ReviewLabel}" + metric, point.Id);
        }
        if (!revealSelection && _positionId is { } selection &&
            (keepHiddenSelection || _targets.Contains(selection)) &&
            _points.FirstOrDefault(point => point.Id == selection) is { } selected)
        {
            SelectPosition(selected);
            return;
        }
        if (_targets.Count == 0)
        {
            ClearComparison();
            _details.Text = order switch
            {
                ReviewOrder.Loss => "当前范围暂无可排行的选择。仅列出预计胜率能明确比较且有选择损失的操作。",
                ReviewOrder.Change => "当前范围没有可比较的胜率变化。",
                _ when allCategories => "这局没有录到可显示的操作。",
                _ => "当前范围没有节点。",
            };
            _positionId = null;
            _pointIndex = -1;
            UpdatePointButtons();
            _chart.QueueRedraw();
            return;
        }
        var index = _targets.IndexOf(_positionId);
        ShowListItem(index < 0 ? 0 : index, revealSelection: revealSelection);
    }

    private Rect2 ListItemBounds(int index)
    {
        var bounds = _items.GetItemRect(index, expand: false);
        bounds.Position -= _items.GetThemeStylebox("panel").GetOffset();
        return bounds;
    }

    private ListScroll CaptureListScroll()
    {
        _items.ForceUpdateListSize();
        var value = _items.GetVScrollBar().Value;
        if (value > 0)
        {
            for (var i = 0; i < _targets.Count; i++)
            {
                var bounds = ListItemBounds(i);
                if (bounds.End.Y > value && _targets[i] is { } id)
                    return new ListScroll(id, value - bounds.Position.Y, value);
            }
        }
        return new ListScroll(null, 0, value);
    }

    private void RestoreListScroll(ListScroll saved)
    {
        _items.ForceUpdateListSize();
        var index = saved.Anchor is null ? -1 : _targets.IndexOf(saved.Anchor);
        _items.GetVScrollBar().Value = index >= 0 ? ListItemBounds(index).Position.Y + saved.Offset : saved.Value;
    }

    private void RevealListItem(int index)
    {
        _items.ForceUpdateListSize();
        var scroll = _items.GetVScrollBar();
        var bounds = ListItemBounds(index);
        if (bounds.Position.Y < scroll.Value)
            scroll.Value = bounds.Position.Y;
        else if (bounds.End.Y > scroll.Value + scroll.Page)
            scroll.Value = bounds.End.Y - scroll.Page;
    }

    private void AddItem(string text, string? id, bool disabled = false)
    {
        _items.AddItem(text, selectable: !disabled);
        _targets.Add(id);
    }

    private void ShowListItem(long index, bool userSelected = false, bool revealSelection = false)
    {
        if (index < 0 || index >= _targets.Count)
            return;
        var i = (int)index;
        var id = _targets[i];
        var position = _points.FirstOrDefault(row => row.Id == id);
        if (position is not null)
            SelectPosition(position, userSelected, revealSelection);
    }

    private void StepPoint(int direction)
    {
        if (_activeDialog is not null)
            return;
        var next = _pointIndex + direction;
        if (next >= 0 && next < _points.Count)
            SelectPosition(_points[next], userSelected: true, revealSelection: true);
    }

    private static Shortcut ArrowShortcut(Key key) => new()
    {
        Events = new Godot.Collections.Array { new InputEventKey { Keycode = key } },
    };

    private void UpdatePointButtons()
    {
        _previousPoint.Disabled = _pointIndex <= 0;
        _nextPoint.Disabled = _pointIndex < 0 || _pointIndex >= _points.Count - 1;
        _pointCount.Text = _pointIndex >= 0 ? $"{_pointIndex + 1} / {_points.Count}" : "";
    }

    private void SelectPosition(Position pos, bool userSelected = false, bool revealSelection = false)
    {
        if (userSelected && _report != null && _reportTask is not null && _reviewedRun == _analysisRun?.Key && _pendingAnalysis is null)
            _worker.Prefer(pos.Floor, pos.ReviewSource.Length > 0 ? pos.ReviewSource : pos.Id);
        if (_positionId != pos.Id)
        {
            _comparisonState = null;
            _detailScroll.ScrollVertical = 0;
        }
        ClearComparison();
        _positionId = pos.Id;
        _pointIndex = -1;
        for (var i = 0; i < _points.Count; i++)
        {
            if (_points[i].Id == pos.Id)
            {
                _pointIndex = i;
                break;
            }
        }
        UpdatePointButtons();
        var index = _targets.IndexOf(pos.Id);
        if (index >= 0)
        {
            _items.Select(index);
            if (revealSelection)
                RevealListItem(index);
        }
        else
            _items.DeselectAll();
        if (pos.IsChoice && (pos.ChoiceResults.Count > 0 || pos.HasMenuPreview))
            ShowComparison(pos);
        else
            _details.Text = string.Join("\n", ReviewDetails(pos));
        bool isCombatPoint = pos.ReviewKind == "fight" || (string.IsNullOrEmpty(pos.ReviewKind) && pos.Combat);
        _viewBattle.Visible = isCombatPoint && pos.Floor > 0 && _report is { } report
            && Battles(report).Any(fight => fight.Floor == pos.Floor);
        if (pos.ReviewKind == "floor" || (isCombatPoint && MissingLegacyCombat(pos.Floor)))
            _practiceBar.Hide();
        else
            _practiceBar.ShowForPoint(RunChoice.FilePath(_reviewedRun), pos, isCombatPoint, isCombatStepTab: false);
        _chart.QueueRedraw();
    }

    private void ClearComparison()
    {
        _comparison.Visible = false;
        _viewBattle.Visible = false;
        _practiceBar.Hide();
        _details.TooltipText = "";
        _details.MouseFilter = Control.MouseFilterEnum.Ignore;
        foreach (var child in _comparison.GetChildren())
        {
            _comparison.RemoveChild(child);
            child.QueueFree();
        }
    }

    private void StartDeepAnalysis(string source)
    {
        if (SelectedRun is not { } run || run.Key != _reviewedRun || ViewingOtherRun || _analysisBlocked || _reportTask != null ||
            _readTask != null || _report is null || _report.OldReplay || _report.SavedAt.Length == 0 ||
            (run.Aiow && (_report.ReportModelHash is not { Length: 64 } || _combatPanel.ManualBusy)))
            return;
        _analysisRun = run;
        _analysisPreview = _report;
        _reportTask = _worker.Analyze(run.Path, false, source, aiow: run.Aiow,
            expectedModel: run.Aiow ? _report.ReportModelHash : null);
        _deepAnalysis = true;
        UpdateActions();
    }

    private void ShowComparison(Position original)
    {
        var (pos, expanded, page, moreOptions, useInitial) = ComparisonState.Resolve(original, _comparisonState);
        bool preview = pos.HasMenuPreview;
        bool calculating = preview && _reportTask != null && !_deepAnalysis &&
            _analysisRun?.Key == _reviewedRun && _pendingAnalysis == null;
        void RefreshBranch(Choice? branch, int nextPage, bool allOptions)
        {
            _comparisonState = new(original.Id, branch?.Action, nextPage, allOptions, useInitial);
            ClearComparison();
            ShowComparison(original);
        }
        Button Link(string text, Action action, Color color)
        {
            var link = Button(text);
            link.CustomMinimumSize = new Vector2(0, 26);
            link.Flat = true;
            link.AddThemeFontSizeOverride("font_size", 15);
            link.AddThemeColorOverride("font_color", color);
            link.AddThemeStyleboxOverride("normal", new StyleBoxEmpty());
            link.AddThemeStyleboxOverride("hover", Box(Inner, Line, 0, 0));
            link.AddThemeStyleboxOverride("pressed", Box(Inner, Line, 0, 0));
            link.Pressed += action;
            return link;
        }
        _comparison.Visible = true;
        _details.Text = $"第 {pos.Floor} 层 · {pos.Stage}";
        if (pos.Effects.Count > 0)
        {
            _details.TooltipText = string.Join("、", pos.Effects);
            _details.MouseFilter = Control.MouseFilterEnum.Pass;
        }
        _comparison.AddChild(Label(preview ? WinMovement(pos) : ComparisonSummary(pos), 17, Mark, wrap: true));
        if (pos.GoldBefore is { } start && pos.GoldAfter is { } end)
            _comparison.AddChild(Label($"金币  {start} → {end}", 15, Muted, wrap: true));
        if (preview && pos.Effects.Count > 0)
            _comparison.AddChild(Label("实际结果  " + string.Join("、", pos.Effects), 15, Ink, wrap: true));
        if (preview && !calculating)
            _comparison.AddChild(Label("本次分析未完成，暂无选项估值。", 15, Muted, wrap: true));
        else if (pos.ReplayStatus.Length > 0)
            _comparison.AddChild(Label(pos.ReplayStatus, 15, Muted, wrap: true));

        void Divider() => _comparison.AddChild(new ColorRect {
            Color = Line, CustomMinimumSize = new Vector2(0, 1),
            MouseFilter = Control.MouseFilterEnum.Ignore
        });
        Divider();
        var header = Row(_comparison, 5);
        Label Cell(BoxContainer row, string text, int width, Color color, int size = 16, bool right = false)
        {
            var label = Label(text, size, color, wrap: true);
            if (width == 0)
                label.SizeFlagsHorizontal = Control.SizeFlags.ExpandFill;
            else
                label.CustomMinimumSize = new Vector2(width, 0);
            if (right)
                label.HorizontalAlignment = HorizontalAlignment.Right;
            row.AddChild(label);
            return label;
        }
        var hasTargets = pos.ChoiceResults.Any(c => c.Targets.Count > 0);
        Cell(header, hasTargets ? "操作与目标" : "选项与结果", 0, Muted, 15);
        Cell(header, "胜率", 74, Muted, 15, true);
        Cell(header, "较实选预期", 82, Muted, 15, true);
        Divider();
        void AddRow(ComparisonRow entry, bool child = false, bool last = false)
        {
            var line = ComparisonLine(_comparison, entry.Actual);
            var color = entry.Played ? Mark : entry.Actual ? ResultBlue : Ink;
            if (child)
                Cell(line, last ? " └" : " ├", 21, Muted, 15);
            // Keep the role and name on separate lines if the fixed rate columns
            // would leave less than a few characters for the name and AI suffix.
            var description = new BoxContainer { SizeFlagsHorizontal = Control.SizeFlags.ExpandFill };
            description.Resized += () =>
            {
                bool stack = line.Size.X < 360;
                if (stack == description.Vertical) return;
                description.Vertical = stack;
                description.AddThemeConstantOverride("separation", stack ? 0 : 5);
            };
            description.AddThemeConstantOverride("separation", 5);
            line.AddChild(description);
            if (entry.Branch is { Targets.Count: > 0 } branch)
            {
                bool open = branch == expanded;
                var toggle = Link((open ? "▾ " : "▸ ") + entry.Role,
                    () => RefreshBranch(open ? null : branch, -1, moreOptions), entry.Played ? Mark : Muted);
                toggle.CustomMinimumSize = new Vector2(78, 26);
                toggle.Alignment = HorizontalAlignment.Left;
                toggle.TooltipText = open ? "收起选牌" : "展开选牌";
                description.AddChild(toggle);
            }
            else
                Cell(description, entry.Role, child ? 63 : 78, entry.Actual || entry.Played ? color : Muted, 15);
            if (entry.Ai)
            {
                var name = AiLabel(entry.Label, color, child);
                name.SizeFlagsHorizontal = Control.SizeFlags.ExpandFill;
                description.AddChild(name);
            }
            else
                Cell(description, entry.Label, 0, color);
            if (calculating)
                Cell(line, "计算中", 74, Muted, 15, true);
            else
                line.AddChild(ComparisonRate(entry.Win, color, entry.Peak, child));
            Cell(line, entry.Delta, 82, color, right: true);
        }
        var rows = ComparisonRows(pos).ToList();
        var hidden = FoldedAlternatives(rows);
        if (expanded != null && hidden.Any(r => r.Branch == expanded))
            moreOptions = true;
        foreach (var entry in rows)
        {
            if (!moreOptions && hidden.Contains(entry))
                continue;
            if (expanded == null || entry.Branch != expanded)
            {
                AddRow(entry);
                continue;
            }
            var children = TargetRows(expanded);
            const int pageSize = ComparisonState.PageSize;
            var pinned = Math.Min(ComparisonState.Pinned, children.Count);
            int others = children.Count - pinned;
            var visible = children.Take(pinned);
            if (page >= 0) visible = visible.Concat(children.Skip(pinned + page * pageSize).Take(pageSize));
            var shown = visible.ToList();
            // Keep the operation pinned when folding, but mark only the deepest visible recommendation.
            AddRow(shown.Any(t => t.Ai) ? entry with { Ai = false } : entry);
            if (expanded.Conditional && expanded.Targets.FirstOrDefault(c => c.Ai) is { } continuation)
                AddRow(new ComparisonRow("└本局分支", "按 AI 首选", continuation.Win,
                    Relative(continuation.Win, expanded.Win), Actual: true));
            for (int i = 0; i < shown.Count; i++) AddRow(shown[i], true, i == shown.Count - 1);
            if (others > 0)
            {
                var footer = Row(_comparison, 9);
                footer.AddChild(Link(page < 0 ? $"　另 {others} 张 ▾" : "　收起 ▴",
                    () => RefreshBranch(expanded, page < 0 ? 0 : -1, moreOptions), Muted));
                if (page >= 0 && others > pageSize)
                {
                    var pages = (others + pageSize - 1) / pageSize;
                    var prev = Link("上一页", () => RefreshBranch(expanded, page - 1, moreOptions), Muted);
                    var next = Link("下一页", () => RefreshBranch(expanded, page + 1, moreOptions), Muted);
                    prev.Disabled = page == 0;
                    next.Disabled = page + 1 >= pages;
                    footer.AddChild(prev);
                    footer.AddChild(Label($"{page + 1}/{pages}", 15, Muted));
                    footer.AddChild(next);
                }
            }
            if (expanded.Conditional)
                _comparison.AddChild(Label("选牌按当时可见局面另算，分支与预期的差值不计入损失。", 14, Muted, wrap: true));
            if (expanded.TargetComparison is "uncertain" or "conservative")
                _comparison.AddChild(Label("目标优劣尚未完全确定，操作预期按 AI 首选计算。", 14, Muted, wrap: true));
        }
        if (hidden.Count > 0)
            _comparison.AddChild(Link(moreOptions ? "收起其他操作 ▴" : $"其他操作 · 另 {hidden.Count} 项 ▾",
                () => RefreshBranch(moreOptions ? pos.PlayedOperation : expanded,
                    moreOptions ? -1 : page, !moreOptions), Muted));
        Divider();
        if (preview) return;
        var samples = pos.ChoiceResults[0].ReplaySamples;
        // With no open branch, show coverage across the node, including unchosen actions.
        var targetCount = expanded?.TargetCount ?? pos.ChoiceResults.Sum(c => c.TargetCount);
        var evaluated = expanded?.Targets.Count ?? pos.ChoiceResults.Sum(c => c.Targets.Count);
        var note = targetCount > 0 ? $"已评估 {evaluated} / {targetCount} 个目标  ·  "
            : samples > 0 ? $"每项模拟 {samples} 次  ·  " : "";
        var bar = Row(_comparison, 5);
        Cell(bar, note + "差值单位为百分点", 0, Muted, 14);
        if (original.Initial != null)
            bar.AddChild(Link(useInitial ? "查看全部选牌结果" : "查看初版", () =>
            {
                _comparisonState = new(original.Id, expanded?.Action, -1, moreOptions, !useInitial);
                ClearComparison();
                ShowComparison(original);
            }, Gold));
        else if (pos.PartialTargets && _report?.OldReplay != true)
        {
            var deep = Button("分析全部选牌");
            deep.TooltipText = "初版完成后，逐一评估这个节点下所有可选的单张卡牌。";
            deep.Disabled = _report?.SavedAt.Length is not > 0 || _report.Original;
            if (_report?.Original == true)
                deep.TooltipText = "请先用 0.14.3 重新分析本局，再分析全部选牌。";
            deep.Pressed += () =>
            {
                if (_reportTask != null || ViewingOtherRun || (_useAiow && _combatPanel.ManualBusy))
                {
                    _mainStatus.Text = "请等待当前分析完成，再点击「分析全部选牌」。";
                    return;
                }
                StartDeepAnalysis(original.ReviewSource);
            };
            bar.AddChild(deep);
        }
    }

    private static HBoxContainer ComparisonLine(Node parent, bool actual)
    {
        if (actual)
        {
            var background = new PanelContainer();
            background.AddThemeStyleboxOverride("panel", Box(new Color("282e38"), Line, 0, 0));
            parent.AddChild(background);
            parent = background;
        }
        return Row(parent, 5);
    }

    private RichTextLabel AiLabel(string text, Color color, bool child)
    {
        var label = new RichTextLabel
        {
            FitContent = true, ScrollActive = false, AutowrapMode = TextServer.AutowrapMode.WordSmart,
            SizeFlagsVertical = Control.SizeFlags.ShrinkCenter, MouseFilter = Control.MouseFilterEnum.Pass,
            TooltipText = child ? "在这个操作的可选卡牌中，AI 最推荐这张牌" : "当前这一步 AI 策略权重最高的操作"
        };
        label.AddThemeFontOverride("normal_font", _font);
        label.AddThemeFontSizeOverride("normal_font_size", 16);
        label.AddThemeColorOverride("default_color", color);
        // Keep names literal, even if an option contains markup-like characters.
        label.AddText(text);
        label.PushColor(AiPurple);
        label.AddText(AiSuffix);
        label.Pop();
        return label;
    }

    private Label ComparisonRate(double? win, Color color, bool peak, bool child = false)
    {
        var value = Label(WinRate(win), 16, peak ? HighestGreen : color, wrap: true);
        value.CustomMinimumSize = new Vector2(74, 0);
        value.HorizontalAlignment = HorizontalAlignment.Right;
        if (peak) MarkHighest(value, child);
        return value;
    }

    private static void MarkHighest(Label label, bool child)
    {
        label.MouseFilter = Control.MouseFilterEnum.Pass;
        label.TooltipText = child ? "在这个操作的可选卡牌中预计胜率最高" : "本节点已评估操作中预计胜率最高";
        label.Draw += () =>
        {
            var color = new Color("a9dfb2");
            var width = Math.Min(label.Size.X, label.GetThemeFont("font").GetStringSize(
                label.Text, fontSize: label.GetThemeFontSize("font_size")).X);
            var center = new Vector2(label.Size.X - width / 2, label.Size.Y + 1);
            var x = Vector2.Right;
            var y = Vector2.Down;
            label.DrawLine(center - x * width / 2, center - x * 5, color);
            label.DrawLine(center + x * 5, center + x * width / 2, color);
            label.DrawColoredPolygon(new[] { center - x * 3, center - y * 3, center + x * 3, center + y * 3 }, color);
        };
    }

    private static string Delta(double change) => Math.Abs(change) is > 0 and < 0.0001
        ? (change > 0 ? "上升" : "下降") + "不足 0.01 个百分点"
        : $"{change * 100:+0.00;-0.00;0.00} 个百分点";

    private static string LossText(Position pos, double loss)
    {
        var text = loss is > 0 and < 0.0001 ? "不足 0.01 个百分点" : $"{loss * 100:0.00} 个百分点";
        if (pos.Comparison == "conservative" || pos.PlayedOperation?.TargetComparison == "conservative")
            return text + "（保守）";
        return text;
    }

    private static string WinRate(double? value) => value is { } win ? $"{win * 100:0.00}%" : "—";

    private IEnumerable<string> ReviewDetails(Position pos)
    {
        yield return $"第 {pos.Floor} 层 · {pos.Stage}";
        yield return "";
        if (pos.ReviewKind == "floor")
        {
            if (pos.Pwin.HasValue)
                yield return $"本层首个实战局面 · 预计通关率 {Percent(pos.Pwin)}";
            if (pos.Effects.Count > 0)
            {
                yield return "本层结算";
                foreach (var item in pos.Effects) yield return item;
            }
            yield break;
        }
        if (pos.Battle is { } battle)
        {
            var potionUse = string.Join("、", (ActualPotions(pos) ?? battle.PotionsUsed).Select(name => $"{name}被使用"));
            yield return $"血量  {Hp(battle.StartHp, "缺记录")} → {Hp(battle.Actual, "缺结算记录")}" +
                (potionUse.Length > 0 ? $"  ·  {potionUse}" : "");
            yield return $"通关率  {Percent(battle.Before)} → {Percent(battle.ActualWin)}" +
                (pos.Change is { } change ? $"  ·  {Delta(change)}" : "");
            yield return $"战后血量  预测 {Hp(battle.Predicted, "无估计")}  ·  实际 {Hp(battle.Actual, "缺结算记录")}";
            if (pos.Reloaded)
                yield return "按读档后完成的战斗计算。";
            yield break;
        }
        if (pos.ReviewLabel.Length == 0)
        {
            yield return $"当时的预计通关率  {Percent(pos.Pwin)}";
            yield break;
        }
        yield return WinMovement(pos);
        if (pos.GoldBefore is { } goldBefore && pos.GoldAfter is { } goldAfter)
            yield return (pos.ReviewKind == "shop" ? "本次购物金币  " : "金币  ") + $"{goldBefore} → {goldAfter}";
        if (pos.ReviewKind == "shop")
            yield return pos.ShopPurchases.Count == 0 ? "本次没有记录到成交。" : "本次成交  " + string.Join("、", pos.ShopPurchases);
        if (pos.Effects.Count > 0)
            yield return "实际结果  " + string.Join("、", pos.Effects);
        if (pos.ReplayStatus.Length > 0)
            yield return "备选说明  " + pos.ReplayStatus;
    }

    private static string WinMovement(Position pos)
    {
        var label = pos.ReviewKind == "shop" ? "离店胜率变化" : "胜率变化";
        return $"{label}  {WinRate(pos.ReviewBefore)} → {WinRate(pos.Pwin)}" +
            (pos.Change is { } change ? $"  ·  {Delta(change)}" : "");
    }

    private static string ComparisonSummary(Position pos)
    {
        var played = pos.PlayedOperation;
        var loss = pos.ChoiceLoss is { } gap ? LossText(pos, gap)
            : pos.Comparison == "uncertain" || played?.TargetComparison == "uncertain" ? "暂无法确定优劣"
            : "暂无完整估值";
        var summary = $"{WinMovement(pos)}\n选择损失  {loss}";
        if (played is { TargetCount: > 0 })
        {
            static string Amount(double? v) => v is null ? "未确定" : v is > 0 and < .0001 ? "<0.01" : $"{v * 100:0.00}";
            var card = played.TargetComparison == "uncertain" ? "暂无法确定优劣" : Amount(played.VerifiedTargetLoss);
            summary += $"\n操作 {Amount(pos.OperationLoss)}　·　选牌 {card}";
        }
        return summary;
    }

    private readonly record struct ComparisonRow(string Role, string Label, double? Win, string Delta,
        bool Played = false, bool Actual = false, Choice? Branch = null, bool Peak = false, bool Ai = false);

    private static HashSet<ComparisonRow> FoldedAlternatives(IEnumerable<ComparisonRow> rows) =>
        rows.Where(r => !r.Played && !r.Actual).Skip(2).Where(r => !r.Ai).ToHashSet();

    private static string Relative(double? win, double? baseline)
    {
        if (win is null || baseline is null) return "—";
        var diff = (win.Value - baseline.Value) * 100;
        return Math.Abs(diff) is > 0 and < .01 ? (diff < 0 ? "降幅<0.01" : "涨幅<0.01")
            : $"{diff:+0.00;-0.00;0.00}";
    }

    private static Choice? UniqueHighest(List<Choice> choices)
    {
        if (choices.Count < 2 || choices.Any(c => c.Win is not (>= 0 and <= 1))) return null;
        var best = choices.MaxBy(c => c.Win)!;
        return choices.Count(c => WinRate(c.Win) == WinRate(best.Win)) == 1 ? best : null;
    }

    private static IEnumerable<ComparisonRow> ComparisonRows(Position pos)
    {
        if (pos.HasMenuPreview)
        {
            // The action menu is known. No predicted outcomes, deltas or ordering by value yet.
            foreach (var item in pos.PreviewChoices!.OrderByDescending(c => c.Played))
                yield return new(item.Played ? "实选" : "备选", item.Label, null, "—", Played: item.Played, Ai: item.Ai);
            yield break;
        }
        var played = pos.PlayedOperation;
        var peak = pos.ReplayStatus.Length == 0 ? UniqueHighest(pos.ChoiceResults) : null;
        if (played != null)
        {
            yield return new(played.Targets.Count > 0 ? "实选" : "实选预期", played.DisplayLabel,
                played.Win, "—", Played: true, Branch: played, Peak: played == peak, Ai: played.Ai);
            var baseline = played.Targets.FirstOrDefault(t => t.Played)?.Win ?? played.Win;
            if (pos.ReviewKind == "choice" && pos.Pwin.HasValue &&
                (!baseline.HasValue || WinRate(baseline) != WinRate(pos.Pwin)))
            {
                var result = pos.RewardsLabel.Length > 0 ? pos.RewardsLabel : string.Join("、", pos.Effects);
                yield return new("└实际结果", result.Length > 0 ? result : "本局结算", pos.Pwin,
                    Relative(pos.Pwin, baseline), Actual: true);
            }
        }
        foreach (var option in pos.ChoiceResults.Where(c => !c.Played).OrderByDescending(c => c.Win))
            yield return new(option.Targets.Count > 0 ? "备选" : "备选预期", option.DisplayLabel,
                option.Win, Relative(option.Win, played?.Win), Branch: option, Peak: option == peak, Ai: option.Ai);
    }

    private static List<ComparisonRow> TargetRows(Choice option)
    {
        var actual = option.Targets.FirstOrDefault(t => t.Played);
        var markTarget = option.Ai && option.Targets.Count(t => t.Ai) == 1;
        var peak = option.TargetComparison == "stable" && option.Targets.Count == option.TargetCount &&
            option.ValidTargets ? UniqueHighest(option.Targets) : null;
        return option.Targets.OrderByDescending(t => t.Played).ThenByDescending(t => t.Ai)
            .ThenByDescending(t => t.Win).Select(t => new ComparisonRow(
                t.Played ? "实选" : "备选", t.DisplayLabel, t.Win,
                t.Played ? "—" : Relative(t.Win, actual?.Win), t.Played, Peak: t == peak, Ai: markTarget && t.Ai)).ToList();
    }

    private static string? GapBetween(Position before, Position after)
    {
        if (!before.Pwin.HasValue || !after.Pwin.HasValue)
            return "这里有节点缺少胜率估值。";
        if (before.Continuity != after.Continuity)
            return "这里的录制不连续。";
        return before.Model != after.Model ? "这里换了胜率模型。" : null;
    }

    private (double Low, double High) Limits()
    {
        var values = _points.Where(row => row.Pwin.HasValue).Select(row => row.Pwin!.Value).ToArray();
        if (!_zoom.ButtonPressed || values.Length == 0)
            return (0, 1);
        return (Math.Max(0, Math.Floor(values.Min() * 20) / 20 - .025),
            Math.Min(1, Math.Ceiling(values.Max() * 20) / 20 + .025));
    }

    private const float PlotLeft = 48;
    private const float PlotRight = 13;
    private float X(int i)
    {
        var span = Math.Max(1f, _chart.Size.X - PlotLeft - PlotRight);
        return PlotLeft + (_points.Count == 1 ? span / 2 : i * span / Math.Max(1, _points.Count - 1));
    }

    private void DrawChart()
    {
        bool overview = FloorOverview != null;
        if (!_chart.Visible || _points.Count == 0 || (!overview && !_points.Any(row => row.Pwin.HasValue)))
            return;
        var (low, high) = Limits();
        var span = Math.Max(1, _chart.Size.Y - 38);
        float Y(double value) => 10 + (float)((high - value) / Math.Max(.001, high - low)) * span;
        for (var i = 0; i <= 4; i++)
        {
            var value = high - i * (high - low) / 4;
            var y = Y(value);
            _chart.DrawLine(new Vector2(PlotLeft, y), new Vector2(_chart.Size.X - PlotRight, y), Line);
            _chart.DrawString(_font, new Vector2(0, y + 5), $"{value * 100:0}%", fontSize: 14, modulate: Muted);
        }
        Position? previous = null;
        var previousX = 0f;
        var previousY = 0f;
        var missed = false;
        for (var i = 0; i < _points.Count; i++)
        {
            var item = _points[i];
            var x = X(i);
            if (item.Id == _positionId)
                _chart.DrawLine(new Vector2(x, 9), new Vector2(x, _chart.Size.Y - 28), Muted, 1);
            if (item.Pwin is not { } value)
            {
                missed = true;
                continue;
            }
            var y = Y(value);
            if (previous is not null)
            {
                var from = new Vector2(previousX, previousY);
                var to = new Vector2(x, y);
                if (!missed && GapBetween(previous, item) is null)
                    _chart.DrawLine(from, to, Gold, 2.4f, true);
                else if (!overview)
                    _chart.DrawDashedLine(from, to, Muted, 1.6f, 4f, false, true);
            }
            if (item.Id == _positionId)
                _chart.DrawCircle(new Vector2(x, y), 5, Mark);
            else if (overview)
                _chart.DrawCircle(new Vector2(x, y), 2.6f, Gold);
            previous = item;
            previousX = x;
            previousY = y;
            missed = false;
        }
        var marks = Math.Min(8, _points.Count);
        for (var i = 0; i < marks; i++)
        {
            var index = marks == 1 ? 0 : (int)Math.Round(i * (_points.Count - 1d) / (marks - 1));
            _chart.DrawString(_font, new Vector2(Math.Min(X(index) - 5, _chart.Size.X - 44), _chart.Size.Y - 8),
                $"{_points[index].Floor} 层", fontSize: 14, modulate: Muted);
        }
    }

    private void PlotInput(InputEvent input)
    {
        if (_points.Count == 0 || input is not InputEventMouseButton
            { Pressed: true, ButtonIndex: MouseButton.Left } click)
            return;
        var fraction = Mathf.Clamp((click.Position.X - PlotLeft) /
            Math.Max(1, _chart.Size.X - PlotLeft - PlotRight), 0f, 1f);
        SelectPosition(_points[(int)Math.Round(fraction * (_points.Count - 1))],
            userSelected: true, revealSelection: true);
        _chart.AcceptEvent();
    }

    private static string Percent(double? value) => value.HasValue ? $"{value.Value * 100:0.0}%" : "—";
    private static string Number(double? value) => value.HasValue ? value.Value.ToString("0.#", CultureInfo.InvariantCulture) : "—";
    private static string Hp(double? value, string fallback) => value.HasValue ? Number(value) + " HP" : fallback;
    private static Font CreateFont()
    {
        const string path = "res://themes/fonts/zhs/source_han_serif_sc_medium_shared.tres";
        if (ResourceLoader.Exists(path) && ResourceLoader.Load<Font>(path) is { } font)
            return font;
        return new SystemFont { FontNames = new[] { "Microsoft YaHei UI", "Microsoft YaHei", "SimSun" } };
    }

    private static void Fill(Control control) => control.SetAnchorsAndOffsetsPreset(Control.LayoutPreset.FullRect);
    private static StyleBoxFlat Box(Color bg, Color border, int stroke, float padding)
    {
        var box = new StyleBoxFlat { BgColor = bg, BorderColor = border };
        box.SetBorderWidthAll(stroke);
        box.SetCornerRadiusAll(8);
        box.SetContentMarginAll(padding);
        return box;
    }

    private Label Label(string text, int size, Color color, bool wrap = false)
    {
        var label = new Label { Text = text, MouseFilter = Control.MouseFilterEnum.Ignore };
        if (wrap)
            label.AutowrapMode = TextServer.AutowrapMode.WordSmart;
        else
        {
            label.ClipText = true;
            label.TextOverrunBehavior = TextServer.OverrunBehavior.TrimEllipsis;
        }
        label.AddThemeFontOverride("font", _font);
        label.AddThemeFontSizeOverride("font_size", size);
        label.AddThemeColorOverride("font_color", color);
        return label;
    }

    private Button Button(string text)
    {
        var button = new Button { Text = text, CustomMinimumSize = new Vector2(86, 34) };
        button.AddThemeFontOverride("font", _font);
        button.AddThemeFontSizeOverride("font_size", 16);
        button.AddThemeColorOverride("font_color", Ink);
        button.AddThemeColorOverride("font_hover_color", Mark);
        button.AddThemeColorOverride("font_pressed_color", Gold);
        button.AddThemeStyleboxOverride("normal", Box(Inner, Line, 1, 7));
        button.AddThemeStyleboxOverride("hover", Box(Inner, Gold, 1, 7));
        button.AddThemeStyleboxOverride("pressed", Box(new Color("343025"), Gold, 1, 7));
        return button;
    }

    private ItemList ListWidget()
    {
        var list = new ItemList { AutoHeight = false, CustomMinimumSize = new Vector2(100, 110) };
        list.AddThemeFontOverride("font", _font);
        list.AddThemeFontSizeOverride("font_size", 16);
        list.AddThemeColorOverride("font_color", Ink);
        list.AddThemeColorOverride("font_selected_color", Mark);
        list.AddThemeStyleboxOverride("panel", Box(Inner, Line, 0, 7));
        list.AddThemeStyleboxOverride("selected", Box(new Color("373124"), Gold, 1, 3));
        list.AddThemeStyleboxOverride("selected_focus", Box(new Color("373124"), Gold, 1, 3));
        list.AddThemeConstantOverride("v_separation", 10);
        return list;
    }

    private static PanelContainer Surface(Node parent, int minWidth, bool expand = true)
    {
        var panel = new PanelContainer { CustomMinimumSize = new Vector2(minWidth, 0) };
        if (expand) panel.SizeFlagsHorizontal = Control.SizeFlags.ExpandFill;
        panel.AddThemeStyleboxOverride("panel", Box(Inner, Line, 1, 10));
        parent.AddChild(panel);
        return panel;
    }

    private static HBoxContainer Row(Node parent, int separation)
    {
        var row = new HBoxContainer();
        row.AddThemeConstantOverride("separation", separation);
        parent.AddChild(row);
        return row;
    }

    private static VBoxContainer Vertical(Node parent, int separation)
    {
        var column = new VBoxContainer();
        column.AddThemeConstantOverride("separation", separation);
        parent.AddChild(column);
        return column;
    }

    public void Dispose()
    {
        _tree.Root.SizeChanged-=OnOverviewResize;
        _updateCancellation?.Cancel();
        _updateCancellation?.Dispose();
        CancelBrowseRead();
        _scanCancel?.Cancel();
        _combatPanel.Dispose();
        _worker.Dispose();
    }
}

internal sealed class RunIndex
{
    [JsonIgnore] public int? LoadedLimit { get; set; }
    public bool Covers(int limit) => LoadedLimit is int loaded &&
        (loaded == 0 || Runs.Count < loaded || (limit > 0 && limit <= loaded));

    public Dictionary<string, string> Characters { get; set; } = new();
    [JsonPropertyName("cache_format")] public int CacheFormat { get; set; }
    [JsonPropertyName("replay_revision")] public int ReplayRevision { get; set; }
    public bool Recording { get; set; }
    public List<RunChoice> Runs { get; set; } = new();

    public void RecordSaved(string path, bool aiow)
    {
        // ForReport can be a temporary copy. Update the actual indexed row so
        // the disk reader still knows the location after the panel closes.
        if (Runs.Find(r => r.Path == path) is not { SupportsAiow: true } row) return;
        if (aiow)
        {
            row.AiowSavedFormat = 24;
            row.AiowSavedBucket = RunChoice.AiowBucket;
        }
        else
        {
            row.SavedFormat = 24;
            row.SavedBucket = "journal-0150/24";
        }
    }
}

internal sealed class RunChoice
{
    internal const string AiowBucket = "journal-0150/aiow/24";
    [JsonPropertyName("aiow_saved_bucket")] public string AiowSavedBucket { get; set; } = "";
    [JsonPropertyName("aiow_saved_format")] public int AiowSavedFormat { get; set; }
    public bool SupportsAiow => AnalysisEngine == "0.15.0" && UnsupportedReason.Length == 0;
    [JsonIgnore] public bool Aiow { get; private set; }
    public bool NeedsCardRebuild => !Aiow && SavedFormat == 23 && ReplayAvailable;
    public string ReportName => Aiow ? "AIow 报告" : "SpireNet 报告";
    public int ReportFormat => Aiow ? AiowSavedFormat : SavedFormat;
    public string ReportBucket => Aiow ? AiowSavedBucket : SavedBucket;

    // A queued report keeps its identity when the player changes the selection.
    // Only Path crosses a filesystem or worker boundary. '|' cannot occur in a Windows path.
    private const string AiowPrefix = "aiow|";
    public string Key => Aiow ? AiowPrefix + Path : Path;
    public static bool IsAiow(string? key) => key?.StartsWith(AiowPrefix, StringComparison.Ordinal) == true;
    public static string? FilePath(string? key) => IsAiow(key) ? key![AiowPrefix.Length..] : key;
    public RunChoice ForReport(bool aiow)
    {
        if (aiow == Aiow) return this;
        var copy = (RunChoice)MemberwiseClone();
        copy.Aiow = aiow;
        return copy;
    }

    public string Character { get; set; } = "";
    public string Outcome { get; set; } = "";
    [JsonPropertyName("analysis_engine")] public string AnalysisEngine { get; set; } = "";
    [JsonPropertyName("saved_bucket")] public string SavedBucket { get; set; } = "";
    [JsonPropertyName("saved_format")] public int SavedFormat { get; set; }
    public bool Legacy => AnalysisEngine == "0.14.3";
    [JsonPropertyName("replay_available")] public bool ReplayAvailable { get; set; }
    public string Path { get; set; } = "";
    public string Title { get; set; } = "";
    public string Date { get; set; } = "";
    public string Result { get; set; } = "";
    public bool Captured { get; set; }
    [JsonPropertyName("unsupported_reason")] public string UnsupportedReason { get; set; } = "";
}

internal sealed class JournalSummary
{
    public int Committed { get; set; }
    public int Matched { get; set; }
    public int Unverified { get; set; }
    public int Replayed { get; set; }
    public int Recovered { get; set; }
    public int Discarded { get; set; }
    public int Conflicts { get; set; }
    public int Choices { get; set; }
    public int Valued { get; set; }
}

internal sealed class Report
{
    [JsonPropertyName("report_engine")] public string ReportEngine { get; set; } = "spirenet";
    [JsonPropertyName("report_model_hash")] public string ReportModelHash { get; set; } = "";
    [JsonPropertyName("report_run_hash")] public string ReportRunHash { get; set; } = "";

    internal bool MatchesEngine(bool aiow, string? runHash = null, bool preview = false)
    {
        if (!aiow) return ReportEngine == "spirenet";
        if (ReportEngine != "aiow") return false;
        if (preview) return true;
        return AnalysisEngine == "0.15.0" && CacheFormat == 24 &&
            (runHash == null || ReportRunHash == runHash) &&
            ReportModelHash is { Length: 64 } && ReportModelHash.All(c => char.IsAsciiHexDigitLower(c)) &&
            Decisions != null && Decisions.All(row => row != null && !row.LiveResult &&
                (row.Pwin == null && row.Top is not { Count: > 0 } ||
                 row.ModelHash == ReportModelHash && row.Model?.StartsWith("AIow ", StringComparison.Ordinal) == true));
    }

    [JsonPropertyName("floor_preview")] public bool FloorPreview { get; set; }
    public static bool IsFloorId(string? id) => id?.StartsWith("floor/", StringComparison.Ordinal) == true;
    public string? ResolveFloor(string? id)
    {
        if (!IsFloorId(id) || !int.TryParse(id.AsSpan(6), out var floor)) return id;
        // A floor without a listable operation can still have a chart anchor.
        return Points.Where(p => p.Floor == floor).OrderByDescending(p => p.ReviewLabel.Length > 0)
            .FirstOrDefault()?.Id ?? Points.Where(p => p.ReviewLabel.Length > 0)
            .MinBy(p => Math.Abs((long)p.Floor - floor))?.Id;
    }
    [JsonPropertyName("analysis_engine")] public string AnalysisEngine { get; set; } = "";
    public bool Original => CacheFormat is 12 or 13 or 17;
    public bool Legacy => Original || CacheFormat == 22 || AnalysisEngine == "0.14.3";
    [JsonPropertyName("journal")] public JournalSummary? Journal { get; set; }
    [JsonPropertyName("cache_format")] public int CacheFormat { get; set; }
    [JsonPropertyName("room_replay_revision")] public int ReplayRevision { get; set; }
    public string Title { get; set; } = "";
    public string Result { get; set; } = "";
    public string Date { get; set; } = "";
    public string Version { get; set; } = "";
    [JsonPropertyName("saved_at")] public string SavedAt { get; set; } = "";
    [JsonPropertyName("from_cache")] public bool FromCache { get; set; }
    [JsonIgnore] public bool OldReplay { get; set; }
    internal string? BattleModelHash => ReportEngine == "aiow" ? ReportModelHash : Legacy ? null :
        Decisions.FirstOrDefault(row => row.ModelHash is { Length: > 0 })?.ModelHash;
    [JsonPropertyName("combat_actions")] public int CombatActions { get; set; }
    [JsonPropertyName("unvalued_actions")] public int UnvaluedActions { get; set; }
    public List<string> Model { get; set; } = new();
    public List<Position> Points { get; set; } = new();
    public List<Position> Decisions { get; set; } = new();
    public List<string> Warnings { get; set; } = new();
    public string Character { get; set; } = "";

}

internal enum ReviewOrder { Floor, Change, Loss }

internal sealed class Position
{
    public string Id { get; set; } = "";
    public string Kind { get; set; } = "";
    public string Encounter { get; set; } = "";
    public string Stage { get; set; } = "";
    [JsonPropertyName("review_label")] public string ReviewLabel { get; set; } = "";
    [JsonPropertyName("review_source")] public string ReviewSource { get; set; } = "";
    [JsonPropertyName("review_kind")] public string ReviewKind { get; set; } = "";
    [JsonPropertyName("review_category")] public string ReviewCategory { get; set; } = "";
    [JsonPropertyName("review_before")] public double? ReviewBefore { get; set; }
    public string Comparison { get; set; } = "";
    [JsonPropertyName("conservative_loss")] public double? ConservativeLoss { get; set; }
    [JsonPropertyName("replay_status")] public string ReplayStatus { get; set; } = "";
    [JsonPropertyName("shop_purchases")] public List<string> ShopPurchases { get; set; } = new();
    public List<string> Effects { get; set; } = new();
    [JsonPropertyName("rewards_label")] public string RewardsLabel { get; set; } = "";
    [JsonPropertyName("gold_before")] public int? GoldBefore { get; set; }
    [JsonPropertyName("gold_after")] public int? GoldAfter { get; set; }
    public Battle? Battle { get; set; }
    [JsonIgnore] public double? Change => Pwin - ReviewBefore;
    [JsonIgnore] public bool IsChoice => ReviewKind is "choice" or "route";

    // Null means the comparison is unavailable. A verified tie or best play has zero loss.
    [JsonIgnore] public double? OperationLoss
    {
        get
        {
            if (!IsChoice || ReplayStatus.Length != 0 || ChoiceResults.Count == 0 ||
                (ChoiceResults.Count == 1 && ChoiceResults[0].Targets.Count == 0) ||
                ReviewBefore is not (>= 0 and <= 1) || Pwin is not (>= 0 and <= 1))
                return null;
            if (ReviewKind == "choice" && (Comparison is not ("stable" or "conservative") || ChoiceResults[0].ReplaySamples <= 0 ||
                ChoiceResults.Any(option => option.ReplaySamples != ChoiceResults[0].ReplaySamples)))
                return null;
            double? played = null;
            double best = 0;
            foreach (var option in ChoiceResults)
            {
                if (option.Win is not (>= 0 and <= 1))
                    return null;
                best = Math.Max(best, option.Win.Value);
                if (!option.Played)
                    continue;
                if (played.HasValue || (ReviewKind == "route" && option.Win != Pwin))
                    return null;
                played = option.Win;
            }
            if (ReviewKind == "choice" && Comparison == "conservative")
                return played.HasValue && ChoiceResults.Count >= 3 && ConservativeLoss is > 0 and <= 1 &&
                    ConservativeLoss.Value <= best - played.Value + 1e-12 ? ConservativeLoss : null;
            return best - played;
        }
    }

    [JsonPropertyName("initial")] public Position? Initial { get; set; }
    [JsonIgnore] public bool PartialTargets => ChoiceResults.Any(c => c.TargetCount > c.Targets.Count);
    [JsonIgnore] public Choice? PlayedOperation => ChoiceResults.FirstOrDefault(c => c.Played);
    [JsonIgnore] public double? ChoiceLoss
    {
        get
        {
            if (OperationLoss is not { } operation || PlayedOperation is not { } played)
                return null;
            if (played.TargetCount == 0)
                return operation;
            if (!played.ValidTargets)
                return null;
            // Keep an established operation loss even when the target ranking is unresolved.
            if (played.TargetComparison == "uncertain")
                return operation > 0 ? operation : null;
            return played.VerifiedTargetLoss is { } target ? operation + target : null;
        }
    }

    public Position InitialView()
    {
        if (Initial is null) return this;
        var view = (Position)MemberwiseClone();
        view.ChoiceResults = Initial.ChoiceResults;
        view.Comparison = Initial.Comparison;
        view.ConservativeLoss = Initial.ConservativeLoss;
        return view;
    }

    public static IEnumerable<Position> OrderChoices(IEnumerable<Position> points, ReviewOrder order)
    {
        var rows = points.Where(point => point.ReviewLabel.Length > 0);
        return order switch
        {
            ReviewOrder.Change => rows.Where(point => point.Change.HasValue).OrderBy(point => point.Change),
            ReviewOrder.Loss => rows.Where(point => point.ChoiceLoss > 0).OrderByDescending(point => point.ChoiceLoss),
            _ => rows,
        };
    }
    public string Session { get; set; } = "";
    public int? Serial { get; set; }
    [JsonPropertyName("decision_verb")] public string? Verb { get; set; }
    [JsonPropertyName("choice_status")] public string? ChoiceStatus { get; set; }
    [JsonPropertyName("choice_result")] public string? ChoiceResult { get; set; }
    [JsonPropertyName("room_reloaded")] public bool RoomReloaded { get; set; }
    public string Continuity { get; set; } = "";
    public string Model { get; set; } = "";
    [JsonPropertyName("model_hash")] public string? ModelHash { get; set; }
    public string Chosen { get; set; } = "";
    public int Floor { get; set; }
    public int Round { get; set; }
    public int Won { get; set; }
    public bool Combat { get; set; }
    public bool Automatic { get; set; }
    public bool Reconstructed { get; set; }
    public string? Observation { get; set; }
    [JsonPropertyName("queued_execution")] public bool QueuedExecution { get; set; }
    [JsonPropertyName("live_result")] public bool LiveResult { get; set; }
    [JsonPropertyName("combat_seq")] public int? CombatSequence { get; set; }
    [JsonPropertyName("combat_attempt")] public string CombatAttempt { get; set; } = "";
    public bool Reloaded { get; set; }
    public double? Hp { get; set; }
    [JsonPropertyName("max_hp")] public double? MaxHp { get; set; }
    public double? Pwin { get; set; }
    [JsonPropertyName("choice_before_pwin")] public double? ChoiceBeforePwin { get; set; }
    [JsonPropertyName("action_after_pwin")] public double? ActionAfterPwin { get; set; }
    [JsonPropertyName("action_after_hp")] public double? ActionAfterHp { get; set; }
    [JsonPropertyName("screen_kind")] public string? ScreenKind { get; set; }
    [JsonPropertyName("ancient")] public bool? Ancient { get; set; }
    [JsonPropertyName("route_options")] public List<Choice>? RouteOptions { get; set; }
    [JsonPropertyName("card_options")] public List<Choice>? CardOptions { get; set; }
    public List<Choice> Top { get; set; } = new();
    [JsonPropertyName("choice_results")] public List<Choice> ChoiceResults { get; set; } = new();
    [JsonPropertyName("preview_choices")] public List<Choice>? PreviewChoices { get; set; }
    [JsonIgnore] public bool HasMenuPreview => ReviewKind == "choice" && ChoiceResults.Count == 0 &&
        PreviewChoices is { Count: >= 2 } && PreviewChoices.Count(c => c.Played) == 1;
    public HandContext? Context { get; set; }
}

internal sealed class HandContext
{
    public int? Block { get; set; }
    public int? Energy { get; set; }
    public int? Stars { get; set; }
    public List<string>? Buffs { get; set; }
    public List<EnemyState>? Enemies { get; set; }
    public List<string>? Hand { get; set; }
    public List<string>? Potions { get; set; }
    public BattleInventory? Inventory { get; set; }
}

internal sealed class BattleInventory
{
    public string? RoomType { get; set; }
    public int PlayerTurn { get; set; }
    public string? PlayerPhase { get; set; }
    public bool? CanGainGold { get; set; }
    public bool? Marked { get; set; }
    public List<BattleRelic>? Relics { get; set; }
    public List<PileCard>? Draw { get; set; }
    public List<PileCard>? Discard { get; set; }
    public List<PileCard>? Exhaust { get; set; }
}

internal sealed record RelicStart(bool Spent, int? Amount, bool? AfterRest);
internal sealed record BattleRelic(string Id, string Name, int Pos, int? Counter, string Status, bool Used, bool Melted,
    RelicStart? Start = null, int? TriggerTurn = null, bool Armed = false, bool Lost = false, int? LastArmedTurn = null);
internal sealed record CardModifier(string Id, string Name, int Amount)
{
    public string Label => Amount > 1 ? Name + " " + Amount : Name;
}
internal sealed record PileCard(string Id, string Name, int Count, int Level, int? Pos,
    string Cost, string? Stars, CardModifier? Enchant, CardModifier? Affliction)
{
    public string Title => Level switch { 0 => Name, 1 => Name + "+", _ => Name + "+" + Level };
}

internal sealed class EnemyState
{
    public string Name { get; set; } = "";
    public int? Number { get; set; }
    public string Health { get; set; } = "未记录";
    public int? Block { get; set; }
    public bool Alive { get; set; }
    public List<string>? Buffs { get; set; }
    public List<string>? Intents { get; set; }
}

internal sealed class Battle
{
    public string Id { get; set; } = "";
    public int Floor { get; set; }
    [JsonPropertyName("start_hp")] public double? StartHp { get; set; }
    public double? Before { get; set; }
    [JsonPropertyName("actual_win")] public double? ActualWin { get; set; }
    [JsonPropertyName("potions_used")] public List<string> PotionsUsed { get; set; } = new();
    public double? Predicted { get; set; }
    public double? Actual { get; set; }
}

// Preview updates deserialize fresh Choice objects and can reorder them by win rate.
// No state means "open the played operation"; a null action explicitly closes it.
internal sealed record ComparisonState(string Node, int? Action, int Page, bool MoreOptions, bool UseInitial)
{
    public const int PageSize = 5, Pinned = 3;

    public static (Position Position, Choice? Expanded, int Page, bool MoreOptions, bool UseInitial)
        Resolve(Position original, ComparisonState? state)
    {
        if (state?.Node != original.Id) state = null;
        bool initial = state?.UseInitial == true && original.Initial != null;
        var pos = initial ? original.InitialView() : original;
        var expanded = state is null ? pos.PlayedOperation :
            state.Action is int key ? pos.ChoiceResults.FirstOrDefault(c => c.Action == key) : null;
        if (expanded?.Targets.Count is not > 0) expanded = null;
        int others = (expanded?.Targets.Count ?? 0) - Pinned;
        int page = others > 0 ? Math.Clamp(state?.Page ?? -1, -1, (others - 1) / PageSize) : -1;
        return (pos, expanded, page, state?.MoreOptions ?? false, initial);
    }
}

internal sealed class Choice
{
    public int? Action { get; set; }
    public string Label { get; set; } = "";
    public double? Prob { get; set; }
    [JsonPropertyName("copy_probs")] public List<double?>? CopyProbs { get; set; }
    public double? Win { get; set; }
    public bool Played { get; set; }
    public bool Ai { get; set; }
    public List<Choice> Targets { get; set; } = new();
    [JsonPropertyName("target_count")] public int TargetCount { get; set; }
    [JsonPropertyName("target_comparison")] public string TargetComparison { get; set; } = "";
    [JsonPropertyName("target_loss")] public double? TargetLoss { get; set; }
    public bool Conditional { get; set; }
    [JsonIgnore] public bool ValidTargets => Targets.Count > 0 && Targets.Count <= TargetCount &&
        Targets.Count(t => t.Played) == (Played ? 1 : 0) && Targets.Count(t => t.Ai) == 1 &&
        Targets.All(t => t.Win is >= 0 and <= 1 && t.ReplaySamples > 0 && t.ReplaySamples == Targets[0].ReplaySamples);
    [JsonIgnore] public double? VerifiedTargetLoss
    {
        get
        {
            if (!Played || !ValidTargets)
                return null;
            var best = Targets.Max(t => t.Win!.Value);
            if (!Conditional && (Win is null || Math.Abs(best - Win.Value) > 1e-12))
                return null;
            // A single evaluated card is both the actual and AI pick. Its gap within
            // this set is zero, while the report keeps the original sampling status.
            if (TargetComparison == "uncompared")
                return Targets.Count == 1 && TargetCount > 1 && TargetLoss is null &&
                    (Conditional || Targets[0].ReplaySamples == ReplaySamples) ? 0 : null;
            if (TargetLoss is not (>= 0 and <= 1))
                return null;
            var gap = best - Targets.Single(t => t.Played).Win!.Value;
            return TargetComparison switch
            {
                "stable" when Math.Abs(gap - TargetLoss.Value) <= 1e-12 => TargetLoss,
                "conservative" when TargetLoss > 0 && TargetLoss <= gap + 1e-12 => TargetLoss,
                _ => null
            };
        }
    }
    [JsonPropertyName("replay_samples")] public int ReplaySamples { get; set; }
    [JsonPropertyName("death_samples")] public int DeathSamples { get; set; }
    [JsonPropertyName("gold_gain")] public int? GoldGain { get; set; }
    [JsonIgnore] public string DisplayLabel => DeathSamples > 0 && DeathSamples <= ReplaySamples && Win.HasValue
        ? DeathSamples == ReplaySamples ? $"{Label}（死亡）" : $"{Label}（{DeathSamples}/{ReplaySamples} 次死亡）"
        : GoldGain > 0 ? $"{Label}（+{GoldGain}金）" : Label;
}
