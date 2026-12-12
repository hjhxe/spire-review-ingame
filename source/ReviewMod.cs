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
        Callable.From(() => { _ = Attach(); }).CallDeferred();
    }

    private static async Task Attach()
    {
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
            var dataDirectory = Path.Combine(System.Environment.GetFolderPath(
                System.Environment.SpecialFolder.LocalApplicationData), "SpireReview");
            ReplayCheckpointRecorder? checkpoints = null;
            try
            {
                checkpoints = new ReplayCheckpointRecorder(Path.Combine(dataDirectory, "checkpoints"), typeof(GodotFileIo));
            }
            catch (Exception error)
            {
                GD.PushWarning("[SpireReview] 房间存档录制启动失败：" + error.Message);
            }
            RewardActionRecorder? rewards = null;
            try
            {
                rewards = new RewardActionRecorder(dataDirectory);
            }
            catch (Exception error)
            {
                GD.PushWarning("[SpireReview] 奖励动作录制启动失败：" + error.Message);
            }
            var view = new ReviewView(tree, new ReviewWorker(folder), checkpoints);
            tree.ProcessFrame += view.Tick;
            tree.Root.TreeExiting += () =>
            {
                tree.ProcessFrame -= view.Tick;
                view.Dispose();
                checkpoints?.Dispose();
                rewards?.Dispose();
            };
            GD.Print("[SpireReview] Game review overlay ready (F4).");
        }
        catch (Exception error)
        {
            GD.PushError("[SpireReview] " + error);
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

    public ReviewWorker(string folder)
    {
        _bridge = Path.Combine(folder, "bridge", "bridge.py");
        var pathFile = Path.Combine(folder, "bridge", "python.path");
        _python = File.Exists(pathFile) ? File.ReadAllText(pathFile).Trim() : "python.exe";
    }

    public Task<RunIndex> GetRuns() => Task.Run(() => Run<RunIndex>("list", null));
    public Task<Report> Analyze(string path, bool refresh)
    {
        if (_activeAnalysis is { IsCompleted: false })
            throw new InvalidOperationException("上一局仍在分析。");
        _analysisCancellation?.Dispose();
        _analysisCancellation = new CancellationTokenSource();
        var token = _analysisCancellation.Token;
        Interlocked.Exchange(ref _preview, null);
        return _activeAnalysis = Task.Run(() => Run<Report>("analyze", path, refresh, token));
    }

    public void CancelAnalysis() => _analysisCancellation?.Cancel();

    public static async Task<Report?> ReadSaved(string run, int format, int revision)
    {
        try
        {
            await using var input = File.OpenRead(run);
            var hash = Convert.ToHexString(await SHA256.HashDataAsync(input).ConfigureAwait(false)).ToLowerInvariant();
            var path = Path.Combine(System.Environment.GetFolderPath(
                System.Environment.SpecialFolder.LocalApplicationData), "SpireReview", "reports", hash + ".json");
            var report = await ReadPreview(path, CancellationToken.None).ConfigureAwait(false);
            if (report is null || format <= 0 || report.CacheFormat != format ||
                (revision > 0 && report.ReplayRevision != revision) || string.IsNullOrEmpty(report.SavedAt) ||
                report.Points is null || report.Decisions is null || report.CombatDrops is null ||
                report.Model is null || report.Warnings is null ||
                !report.Decisions.Any(row => row.Pwin.HasValue && !string.IsNullOrEmpty(row.Model) && row.Model != "Advisor 对局日志"))
                return null;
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

    private async Task<T> Run<T>(string command, string? run, bool refresh = false, CancellationToken cancellation = default)
    {
        Progress = command == "list" ? "正在读取对局…" : "正在读取录制…";
        var scratch = Path.Combine(System.Environment.GetFolderPath(
            System.Environment.SpecialFolder.LocalApplicationData), "SpireReview", "game-cache");
        var job = Directory.CreateDirectory(Path.Combine(scratch, Guid.NewGuid().ToString("N")));
        var output = Path.Combine(job.FullName, "report.json");
        var preview = Path.Combine(job.FullName, "preview.json");
        var priority = Path.Combine(job.FullName, "priority.txt");
        var cancel = Path.Combine(job.FullName, "cancel");
        var stopping = false;
        var displayedPreview = false;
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
            if (run is not null)
            {
                start.ArgumentList.Add("--run");
                start.ArgumentList.Add(run);
                start.ArgumentList.Add("--progressive");
                start.ArgumentList.Add("--desktop-replay");
                start.ArgumentList.Add("--preview");
                start.ArgumentList.Add(preview);
                start.ArgumentList.Add("--priority");
                start.ArgumentList.Add(priority);
                start.ArgumentList.Add("--cancel");
                start.ArgumentList.Add(cancel);
                if (refresh)
                    start.ArgumentList.Add("--refresh");
                _priorityPath = priority;
            }
            start.Environment["PYTHONIOENCODING"] = "utf-8";
            using var deadline = CancellationTokenSource.CreateLinkedTokenSource(_lifetime.Token);
            deadline.CancelAfter(TimeSpan.FromSeconds(60));
            using var process = new Process { StartInfo = start };
            process.OutputDataReceived += (_, args) =>
            {
                if (!string.IsNullOrWhiteSpace(args.Data))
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
                        if (partial is null)
                            continue;
                        lastPreview = timestamp;
                        Interlocked.Exchange(ref _preview, partial);
                        if (!displayedPreview)
                        {
                            displayedPreview = true;
                            if (!stopping)
                                deadline.CancelAfter(TimeSpan.FromMinutes(15));
                        }
                    }
                }
                await exit.ConfigureAwait(false);
            }
            catch (OperationCanceledException)
            {
                if (!process.HasExited)
                {
                    try { process.Kill(entireProcessTree: true); }
                    catch (InvalidOperationException) when (process.HasExited) { }
                    await process.WaitForExitAsync().ConfigureAwait(false);
                }
                throw new InvalidOperationException(displayedPreview
                    ? $"复盘计算已停止或超时。最后进度：{Progress}"
                    : $"60 秒内未收到录制结果。最后进度：{Progress}");
            }
            var error = (await stderr.ConfigureAwait(false)).Trim();
            if (process.ExitCode != 0 || !File.Exists(output))
            {
                var last = error.Split('\n', StringSplitOptions.RemoveEmptyEntries).LastOrDefault();
                throw new InvalidOperationException(last ?? "本地分析没有返回结果。");
            }
            cancellation.ThrowIfCancellationRequested();
            await using var stream = File.OpenRead(output);
            return await JsonSerializer.DeserializeAsync<T>(stream, Options).ConfigureAwait(false)
                ?? throw new InvalidOperationException("复盘数据为空。");
        }
        finally
        {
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

internal sealed class ReviewView : IDisposable
{
    private static readonly Color Gold = new("dfbd79"), Ink = new("e9e1cd"), Muted = new("b3ad9d"),
        Line = new("595046"), Panel = new("171a21"), Inner = new("20242d"), Mark = new("edd39c"),
        Red = new("f2a18d"), Green = new("a9cfac");
    private readonly SceneTree _tree;
    private readonly ReviewWorker _worker;
    private readonly ReplayCheckpointRecorder? _checkpoints;
    private readonly CanvasLayer _layer;
    private readonly Button _open;
    private readonly Control _overlay;
    private readonly Control _help;
    private readonly ItemList _runs;
    private readonly Button _analyze;
    private readonly Button _reanalyze;
    private readonly Button _refresh;
    private readonly Label _captureStatus;
    private readonly Label _mainStatus;
    private readonly Label _backgroundStatus;
    private readonly Label _headline;
    private readonly Label _chartCaption;
    private readonly Label _pointCount;
    private readonly Button _previousPoint;
    private readonly Button _nextPoint;
    private readonly Label _details;
    private readonly VBoxContainer _comparison;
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
    private Task<RunIndex>? _listTask;
    private Task<Report>? _reportTask;
    private RunChoice? _analysisRun;
    private Report? _analysisPreview;
    private RunChoice? _pendingAnalysis;
    private bool _pendingRefresh;
    private Task<Report?>? _readTask;
    private RunChoice? _readRun;
    private bool _readMayAnalyze;
    private bool _analysisBlocked;
    private readonly Dictionary<string, Report> _saved = new(StringComparer.OrdinalIgnoreCase);
    private string? _reviewedRun;
    private RunIndex _index = new();
    private Report? _report;
    private IReadOnlyList<Position> _points = Array.Empty<Position>();
    private readonly List<string?> _targets = new();
    private string? _positionId;
    private int _pointIndex = -1;
    private bool _previousF4;
    private bool _previousEscape;
    private bool _zoom;
    private int _selectedRun = -1;
    private Tab _tab;
    private enum Tab { Curve, Combat }
    private readonly record struct ListScroll(string? Anchor, double Offset, double Value);

    public ReviewView(SceneTree tree, ReviewWorker worker, ReplayCheckpointRecorder? checkpoints)
    {
        _tree = tree;
        _worker = worker;
        _checkpoints = checkpoints;
        _font = CreateFont();
        _layer = new CanvasLayer { Layer = 115, Name = "SpireReviewInGame" };
        _tree.Root.AddChild(_layer);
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
        // The CJK full-width mark has asymmetric side bearings in the game font.
        var help = Button("?");
        help.Alignment = HorizontalAlignment.Center;
        help.CustomMinimumSize = new Vector2(42, 34);
        help.TooltipText = "常见问题与分析说明";
        help.AddThemeFontSizeOverride("font_size", 19);
        header.AddChild(help);
        var close = Button("关闭  Esc");
        header.AddChild(close);
        close.Pressed += Toggle;

        var columns = Row(layout, 16);
        columns.SizeFlagsVertical = Control.SizeFlags.ExpandFill;
        var sidebar = Surface(columns, 292, expand: false);
        sidebar.SizeFlagsVertical = Control.SizeFlags.ExpandFill;
        var left = Vertical(sidebar, 9);
        var sidetop = Row(left, 8);
        var listTitle = Label("已结束对局", 22, Gold);
        listTitle.SizeFlagsHorizontal = Control.SizeFlags.ExpandFill;
        sidetop.AddChild(listTitle);
        _refresh = Button("刷新");
        sidetop.AddChild(_refresh);
        _refresh.Pressed += Refresh;
        _runs = ListWidget();
        _runs.SizeFlagsVertical = Control.SizeFlags.ExpandFill;
        left.AddChild(_runs);
        _runs.ItemSelected += id => { _selectedRun = (int)id; Browse(); };
        _runs.ItemActivated += id => { _selectedRun = (int)id; Browse(); };
        _captureStatus = Label("尚未读取对局。", 16, Muted, wrap: true);
        left.AddChild(_captureStatus);
        var reviewActions = Row(left, 8);
        _analyze = Button("打开这局");
        _reanalyze = Button("重新分析");
        _analyze.SizeFlagsHorizontal = _reanalyze.SizeFlagsHorizontal = Control.SizeFlags.ExpandFill;
        reviewActions.AddChild(_analyze);
        reviewActions.AddChild(_reanalyze);
        _analyze.Pressed += () => Analyze();
        _reanalyze.Pressed += () => Analyze(refresh: true);

        var main = Vertical(columns, 10);
        main.SizeFlagsHorizontal = Control.SizeFlags.ExpandFill;
        main.SizeFlagsVertical = Control.SizeFlags.ExpandFill;
        _headline = Label("选择一局开始复盘", 25, Gold);
        main.AddChild(_headline);
        _mainStatus = Label("", 16, Muted, wrap: true);
        main.AddChild(_mainStatus);
        _backgroundStatus = Label("", 16, Muted, wrap: true);
        main.AddChild(_backgroundStatus);
        _backgroundStatus.Visible = false;

        var tabs = Row(main, 8);
        foreach (var (label, tab) in new (string, Tab)[]
        {
            ("整局复盘", Tab.Curve), ("战斗逐手", Tab.Combat),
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
        var zoom = Button("放大曲线");
        zoom.ToggleMode = true;
        plotHeader.AddChild(zoom);
        _chart = new Control
        {
            CustomMinimumSize = new Vector2(100, 174), MouseFilter = Control.MouseFilterEnum.Stop,
        };
        chartArea.AddChild(_chart);
        zoom.Toggled += state => { _zoom = state; _chart.QueueRedraw(); };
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
            scopePopup.SetItemChecked(index, enabled);
            if (enabled)
                _scope.Add(category);
            else
                _scope.Remove(category);
            _scopeMenu.Text = _scope.Count == ScopeOptions.Length ? "范围 ▾" : $"范围 {_scope.Count}/{ScopeOptions.Length} ▾";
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
        detail.AddChild(Label("节点详情", 20, Gold));
        _detailScroll = new ScrollContainer { HorizontalScrollMode = ScrollContainer.ScrollMode.Disabled };
        _detailScroll.SizeFlagsVertical = Control.SizeFlags.ExpandFill;
        detail.AddChild(_detailScroll);
        var content = Vertical(_detailScroll, 6);
        content.SizeFlagsHorizontal = Control.SizeFlags.ExpandFill;
        _details = Label("点曲线或左侧一条记录查看。", 17, Ink, wrap: true);
        content.AddChild(_details);
        _comparison = Vertical(content, 6);

        _notes = Label("", 15, Muted, wrap: true);
        main.AddChild(_notes);
        _help = BuildHelp(help);
        _overlay.Hidden += _help.Hide;
        Switch(Tab.Curve);
        UpdateActions();
    }

    private Control BuildHelp(Button opener)
    {
        var shade = new ColorRect
        {
            Visible = false, Color = new Color(0.02f, 0.025f, 0.03f, .8f),
            MouseFilter = Control.MouseFilterEnum.Stop, MouseForcePassScrollEvents = false
        };
        _overlay.AddChild(shade);
        Fill(shade);
        var center = new CenterContainer();
        shade.AddChild(center);
        Fill(center);
        var panel = new PanelContainer();
        center.AddChild(panel);
        panel.AddThemeStyleboxOverride("panel", Box(Panel, Gold, 2, 20));
        void Resize() => panel.CustomMinimumSize = new Vector2(
            Math.Min(820, shade.Size.X * .92f), Math.Min(760, shade.Size.Y * .9f));
        shade.Resized += Resize;

        var layout = Vertical(panel, 12);
        var header = Row(layout, 8);
        var title = Label("复盘说明", 27, Gold);
        title.SizeFlagsHorizontal = Control.SizeFlags.ExpandFill;
        header.AddChild(title);
        var close = Button("关闭  Esc");
        header.AddChild(close);
        close.Pressed += shade.Hide;
        shade.Hidden += () => { if (opener.IsVisibleInTree()) opener.GrabFocus(); };

        var scroll = new ScrollContainer
        {
            HorizontalScrollMode = ScrollContainer.ScrollMode.Disabled,
            SizeFlagsVertical = Control.SizeFlags.ExpandFill, FollowFocus = true
        };
        layout.AddChild(scroll);
        var body = Vertical(scroll, 9);
        body.SizeFlagsHorizontal = Control.SizeFlags.ExpandFill;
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
        var items = new List<(Button Button, Label Answer)>();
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
        foreach (var (_, text) in ReviewHelp.Questions)
        {
            var index = items.Count;
            var question = Button("");
            question.Alignment = HorizontalAlignment.Left;
            question.AutowrapMode = TextServer.AutowrapMode.WordSmart;
            question.AddThemeFontSizeOverride("font_size", 17);
            body.AddChild(question);
            var answer = Label("A：" + text, 17, Ink, wrap: true);
            answer.AddThemeConstantOverride("line_spacing", 3);
            body.AddChild(answer);
            items.Add((question, answer));
            question.Pressed += () =>
            {
                Expand(answer.Visible ? -1 : index);
                if (answer.Visible)
                    Callable.From(() =>
                    {
                        if (answer.IsVisibleInTree()) scroll.EnsureControlVisible(answer);
                    }).CallDeferred();
            };
        }
        layout.AddChild(Label(ReviewHelp.Note, 15, Muted, wrap: true));
        // Keep keyboard focus in the dialog while background analysis continues.
        var controls = new[] { close }.Concat(items.Select(item => item.Button)).ToArray();
        for (var i = 0; i < controls.Length; i++)
        {
            var control = controls[i];
            control.FocusPrevious = control.FocusNeighborTop = control.GetPathTo(controls[(i + controls.Length - 1) % controls.Length]);
            control.FocusNext = control.FocusNeighborBottom = control.GetPathTo(controls[(i + 1) % controls.Length]);
            control.FocusNeighborLeft = control.FocusNeighborRight = control.GetPathTo(control);
        }
        opener.Pressed += () =>
        {
            Expand(0);
            Resize();
            shade.Show();
            scroll.ScrollVertical = 0;
            close.GrabFocus();
        };
        return shade;
    }

    public void Tick()
    {
        if (!GodotObject.IsInstanceValid(_overlay))
            return;
        var manager = RunManager.Instance;
        var canOpen = NRun.Instance is null || manager is null || manager.HasRunEnded ||
            NOverlayStack.Instance?.Peek() is NGameOverScreen;
        _open.Visible = canOpen && !_overlay.Visible;
        if (!canOpen)
            _overlay.Hide();
        var f4 = Input.IsPhysicalKeyPressed(Key.F4);
        var escape = Input.IsPhysicalKeyPressed(Key.Escape);
        if (canOpen && f4 && !_previousF4)
            Toggle();
        if (_overlay.Visible && escape && !_previousEscape)
        {
            if (_help.Visible) _help.Hide();
            else _overlay.Hide();
        }
        _previousF4 = f4;
        _previousEscape = escape;
        CompletePending();
        if (_listTask is not null)
            _mainStatus.Text = _worker.Progress;
        if (_analysisRun is { } active)
        {
            _backgroundStatus.Visible = true;
            _backgroundStatus.Text = _pendingAnalysis is { } next
                ? $"正在停止：{active.Date} {active.Title}；随后分析：{next.Date} {next.Title}"
                : $"正在分析：{active.Date} {active.Title} · {_worker.Progress}";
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
        Refresh();
    }

    private void Refresh()
    {
        if (_listTask is not null || _reportTask is not null)
            return;
        _listTask = _worker.GetRuns();
        UpdateActions();
    }

    private RunChoice? SelectedRun => _selectedRun >= 0 && _selectedRun < _index.Runs.Count
        ? _index.Runs[_selectedRun] : null;

    private void Browse()
    {
        if (SelectedRun is not { } run || _listTask is not null)
            return;
        if (_reviewedRun == run.Path && (_report is not null || _readTask is not null))
            return;
        _reviewedRun = run.Path;
        _readTask = null;
        _readRun = null;
        _report = null;
        _headline.Text = run.Title + "  ·  " + run.Result;
        _mainStatus.Text = "正在读取这局…";
        _mainStatus.TooltipText = "";
        _notes.Text = "";
        Switch(Tab.Curve);
        if (_analysisRun?.Path == run.Path && _analysisPreview is { } preview)
            Display(preview);
        else if (_saved.TryGetValue(run.Path, out var saved))
            Display(saved);
        else
        {
            _readRun = run;
            _readMayAnalyze = _reportTask is null && !_analysisBlocked;
            _readTask = ReviewWorker.ReadSaved(run.Path, _index.CacheFormat, run.ReplayAvailable ? _index.ReplayRevision : 0);
        }
        UpdateActions();
    }

    private void Analyze(bool refresh = false)
    {
        if (SelectedRun is not { } run || _listTask is not null || _pendingAnalysis is not null)
            return;
        if (!refresh && _report is not null && _reviewedRun == run.Path)
        {
            Browse();
            return;
        }
        if (_analysisBlocked)
            return;
        if (_analysisRun?.Path == run.Path)
            return;
        if (_reviewedRun != run.Path)
            Browse();
        _readTask = null;
        _readRun = null;
        if (_reportTask is not null)
        {
            _pendingAnalysis = run;
            _pendingRefresh = refresh;
            _worker.CancelAnalysis();
        }
        else
            StartAnalysis(run, refresh);
        UpdateActions();
    }

    private void StartAnalysis(RunChoice run, bool refresh)
    {
        _analysisRun = run;
        _analysisPreview = _saved.GetValueOrDefault(run.Path);
        _reportTask = _worker.Analyze(run.Path, refresh);
        if (_reviewedRun == run.Path && _report is null)
            _mainStatus.Text = "正在分析这局…";
        UpdateActions();
    }

    private void CompletePending()
    {
        if (_reportTask is not null && _worker.TakePreview() is { } preview)
        {
            _analysisPreview = preview;
            if (_reviewedRun == _analysisRun?.Path)
                Display(preview, preserveSelection: _report is not null);
        }
        if (_listTask is { IsCompleted: true } list)
        {
            _listTask = null;
            try
            {
                _index = list.GetAwaiter().GetResult();
                _runs.Clear();
                foreach (var run in _index.Runs)
                    _runs.AddItem(run.Date + "  " + run.Title + " · " + run.Result +
                        (run.Captured ? "  · 已录制" : ""));
                _selectedRun = _index.Runs.FindIndex(run => run.Path == _reviewedRun);
                if (_selectedRun < 0)
                    _selectedRun = _index.Runs.Count > 0 ? 0 : -1;
                if (_selectedRun >= 0)
                    _runs.Select(_selectedRun);
                var recording = _index.Recording ? "静默录制已开启。" : "静默录制未开启。";
                _captureStatus.Text = recording + "\n" + (_checkpoints?.Status ?? "房间存档录制启动失败。");
                if (_selectedRun < 0)
                    _mainStatus.Text = "没有找到已结束的对局。";
                else if (_report is not null)
                    Display(_report, preserveSelection: true);
                else
                    _mainStatus.Text = "选择一局开始复盘。";
            }
            catch (Exception error) { ShowError(error); }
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
                    _saved[run.Path] = saved;
                if (_reviewedRun == run.Path)
                {
                    // A newer live preview always wins over a slower disk read.
                    if (_analysisRun?.Path == run.Path && _analysisPreview is { } live)
                        Display(live, preserveSelection: _report is not null);
                    else if (saved is not null)
                        Display(saved);
                    else if (_reportTask is null && mayAnalyze)
                        StartAnalysis(run, false);
                    else if (_report is null)
                        _mainStatus.Text = _analysisRun?.Path == run.Path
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
            var refresh = _pendingRefresh;
            _reportTask = null;
            _analysisRun = null;
            _pendingAnalysis = null;
            _backgroundStatus.Visible = false;
            var cleanExit = false;
            try
            {
                var result = analysis.GetAwaiter().GetResult();
                _saved[finished.Path] = result;
                if (_reviewedRun == finished.Path)
                    Display(result, preserveSelection: _report is not null);
                cleanExit = true;
            }
            catch (OperationCanceledException)
            {
                cleanExit = true;
                if (_reviewedRun == finished.Path)
                    _mainStatus.Text = "分析已停止。";
            }
            catch (Exception error)
            {
                _analysisBlocked = next is not null;
                _backgroundStatus.Visible = true;
                _backgroundStatus.Text = $"{finished.Date} {finished.Title} 分析失败：{error.Message}" +
                    (next is null ? "" : "；未开始另一局，请重开游戏后再试。");
                GD.PushWarning("[SpireReview] " + error.Message);
            }
            _analysisPreview = null;
            if (cleanExit && next is not null)
                StartAnalysis(next, refresh);
            UpdateActions();
        }
    }

    private void ShowError(Exception error)
    {
        _mainStatus.Text = "打开失败：" + error.Message;
        GD.PushWarning("[SpireReview] " + error.Message);
    }

    private void UpdateActions()
    {
        var selected = SelectedRun;
        var reading = _readTask is not null;
        var waiting = _listTask is not null || selected is null || _pendingAnalysis is not null;
        var active = _reportTask is not null && selected?.Path == _analysisRun?.Path;
        var showing = _report is not null && selected?.Path == _reviewedRun;
        _refresh.Disabled = _listTask is not null || _reportTask is not null;
        _analyze.Text = active ? "分析中…" : reading ? "读取中…" : showing ? "打开这局" :
            _reportTask is not null ? "改为分析这局" : "分析这局";
        _analyze.Disabled = waiting || reading || active || (_analysisBlocked && !showing);
        _reanalyze.Text = _reportTask is not null && !active ? "改为分析这局" : "重新分析";
        _reanalyze.Disabled = waiting || reading || active || !showing || _analysisBlocked;
    }

    private void Display(Report report, bool preserveSelection = false)
    {
        _report = report;
        _headline.Text = report.Title + "  ·  " + report.Result;
        _mainStatus.Text = report.Date + "    " + report.Version + "    " + report.Decisions.Count + " 个决策画面";
        if (DateTimeOffset.TryParse(report.SavedAt, CultureInfo.InvariantCulture, DateTimeStyles.None, out var savedAt))
        {
            var stamp = savedAt.ToLocalTime().ToString("yyyy-MM-dd HH:mm", CultureInfo.InvariantCulture);
            _mainStatus.Text += report.FromCache ? $"    本地结果 · {stamp}" : $"    已保存 · {stamp}";
        }
        _mainStatus.TooltipText = report.Model.Count > 0 ? "模型  " + string.Join("、", report.Model) : "";
        _notes.Text = string.Join("  ", report.Warnings.Distinct().Take(2));
        if (!preserveSelection)
            _sort.Select(0);
        Switch(preserveSelection ? _tab : Tab.Curve, preserveSelection ? _positionId : null,
            preserveListScroll: preserveSelection);
    }

    private void Switch(Tab tab, string? selection = null, bool preserveListScroll = false)
    {
        var scroll = preserveListScroll ? CaptureListScroll() : default;
        _tab = tab;
        _positionId = selection;
        for (var i = 0; i < _tabs.Count; i++)
            _tabs[i].SetPressedNoSignal(i == (int)tab);
        _items.Clear();
        _targets.Clear();
        _scopeMenu.Visible = tab == Tab.Curve;
        _sort.Visible = tab == Tab.Curve;
        _points = Array.Empty<Position>();
        _pointIndex = -1;
        UpdatePointButtons();
        ClearComparison();
        _details.Text = "点曲线或左侧一条记录查看。";
        _itemsHeader.Text = tab == Tab.Curve ? "楼层操作" : "逐手跌幅";
        if (_report is not { } report)
        {
            _chartCaption.Text = "先打开一局。";
            _chart.QueueRedraw();
            return;
        }

        _points = tab == Tab.Curve ? report.Points : report.Decisions.Where(row => row.Combat).ToList();
        _chartCaption.Text = _points.Any(row => row.Pwin.HasValue)
            ? tab == Tab.Combat
                ? "虚线表示录制或估值不连续；竖线分隔不同战斗。"
                : "虚线表示录制或估值不连续。"
            : "这局没有可画胜率曲线的录制。";
        if (tab == Tab.Curve)
            FillReviewList(revealSelection: !preserveListScroll);
        else
        {
            foreach (var drop in report.CombatDrops.Take(35))
                AddItem($"第 {drop.Floor} 层 · {drop.Label}\n{Percent(drop.Before)} → {Percent(drop.Value)}   {Delta(-drop.Loss)}", drop.Id);
            if (report.CombatDrops.Count == 0)
                AddItem("没有可比较的胜率跌幅。", null, disabled: true);
            var current = _points.FirstOrDefault(row => row.Id == selection) ?? _points.FirstOrDefault();
            if (current is not null)
                SelectPosition(current, selection is null ? null : report.CombatDrops.FirstOrDefault(drop => drop.Id == selection));
        }
        if (preserveListScroll)
            RestoreListScroll(scroll);
        _chart.QueueRedraw();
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
        if (_report is not { } report || index < 0 || index >= _targets.Count)
            return;
        var i = (int)index;
        var id = _targets[i];
        var position = _points.FirstOrDefault(row => row.Id == id);
        if (position is not null)
            SelectPosition(position, _tab == Tab.Combat ? report.CombatDrops[i] : null, userSelected, revealSelection);
    }

    private void StepPoint(int direction)
    {
        if (_help.Visible)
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

    private void SelectPosition(Position pos, Drop? drop = null, bool userSelected = false, bool revealSelection = false)
    {
        if (userSelected && _reportTask is not null && _reviewedRun == _analysisRun?.Path && _pendingAnalysis is null)
            _worker.Prefer(pos.Floor, pos.ReviewSource.Length > 0 ? pos.ReviewSource : pos.Id);
        if (_positionId != pos.Id)
            _detailScroll.ScrollVertical = 0;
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
        if (_tab == Tab.Curve)
        {
            if (pos.IsChoice && pos.ChoiceResults.Count > 0)
                ShowComparison(pos);
            else
                _details.Text = string.Join("\n", ReviewDetails(pos));
            _chart.QueueRedraw();
            return;
        }
        _details.Text = string.Join("\n", CombatDetails(pos));
        _chart.QueueRedraw();
    }

    private void ClearComparison()
    {
        _comparison.Visible = false;
        _details.TooltipText = "";
        _details.MouseFilter = Control.MouseFilterEnum.Ignore;
        foreach (var child in _comparison.GetChildren())
        {
            _comparison.RemoveChild(child);
            child.QueueFree();
        }
    }

    private void ShowComparison(Position pos)
    {
        _comparison.Visible = true;
        _details.Text = $"第 {pos.Floor} 层 · {pos.Stage}";
        if (pos.Effects.Count > 0)
        {
            _details.TooltipText = string.Join("、", pos.Effects);
            _details.MouseFilter = Control.MouseFilterEnum.Pass;
        }
        _comparison.AddChild(Label(ComparisonSummary(pos), 17, Mark, wrap: true));
        if (pos.GoldBefore is { } start && pos.GoldAfter is { } end)
            _comparison.AddChild(Label($"金币  {start} → {end}", 15, Muted, wrap: true));
        if (pos.ReplayStatus.Length > 0)
            _comparison.AddChild(Label(pos.ReplayStatus, 15, Muted, wrap: true));

        void Divider() => _comparison.AddChild(new ColorRect {
            Color = Line, CustomMinimumSize = new Vector2(0, 1),
            MouseFilter = Control.MouseFilterEnum.Ignore
        });
        Divider();
        var header = Row(_comparison, 5);
        void Cell(HBoxContainer row, string text, int width, Color color, int size = 16, bool right = false)
        {
            var label = Label(text, size, color, wrap: true);
            if (width == 0)
                label.SizeFlagsHorizontal = Control.SizeFlags.ExpandFill;
            else
                label.CustomMinimumSize = new Vector2(width, 0);
            if (right)
                label.HorizontalAlignment = HorizontalAlignment.Right;
            row.AddChild(label);
        }
        Cell(header, "选项与结果", 0, Muted, 15);
        Cell(header, "胜率", 74, Muted, 15, true);
        Cell(header, "较实选预期", 82, Muted, 15, true);
        Divider();
        foreach (var entry in ComparisonRows(pos))
        {
            Node parent = _comparison;
            if (entry.Actual)
            {
                var background = new PanelContainer();
                background.AddThemeStyleboxOverride("panel", Box(new Color("282e38"), Line, 0, 0));
                _comparison.AddChild(background);
                parent = background;
            }
            var line = Row(parent, 5);
            var color = entry.Played ? Mark : Ink;
            Cell(line, entry.Role, 78, entry.Actual ? new Color("c7d7e5") : entry.Played ? Mark : Muted, 15);
            Cell(line, entry.Label, 0, color);
            Cell(line, WinRate(entry.Win), 74, color, right: true);
            Cell(line, entry.Delta, 82, color, right: true);
        }
        Divider();
        var samples = pos.ChoiceResults[0].ReplaySamples;
        var note = samples > 0 ? $"每项模拟 {samples} 次  ·  " : "";
        _comparison.AddChild(Label(note + "差值单位为百分点", 15, Muted, wrap: true));
    }

    private static IEnumerable<string> CombatDetails(Position pos)
    {
        static string Inventory(List<string>? items) => items is null ? "未记录"
            : items.Count == 0 ? "无" : string.Join("、", items);

        if (pos.Context?.Enemies is not { } enemies)
            yield return "敌人状态未记录";
        else if (enemies.Count == 0)
            yield return "无敌人";
        else foreach (var enemy in enemies)
        {
            var number = enemy.Number is { } index ? index <= 20 && index > 0
                ? char.ConvertFromUtf32(0x2460 + index - 1) : $"（{index}）" : "";
            yield return $"{enemy.Name}{number}  {enemy.Health}    格挡 {Number(enemy.Block)}" +
                (enemy.Alive ? "" : "（已击败）");
            yield return "Buff：" + Inventory(enemy.Buffs);
            yield return "意图：" + Inventory(enemy.Intents);
        }
        yield return "";
        yield return $"血量  {Number(pos.Hp)} / {Number(pos.MaxHp)}    格挡 {Number(pos.Context?.Block)}";
        yield return $"能量  {Number(pos.Context?.Energy)}    Buff：{Inventory(pos.Context?.Buffs)}";
        yield return "手牌  " + Inventory(pos.Context?.Hand);
        yield return "药水  " + Inventory(pos.Context?.Potions);
        yield return "";
        yield return "实选 / AI 推荐";
        foreach (var option in pos.Top)
            yield return option.Label +
                (option.Prob.HasValue ? $"  ·  权重 {Percent(option.Prob)}" : "") +
                (option.Played ? "  ·  实选" : "");
        if (!pos.Top.Any(option => option.Played))
            yield return pos.Chosen.Length > 0 ? pos.Chosen + "  ·  实选"
                : pos.Automatic ? "自动变化" : "实选未记录";
        yield return "";
        yield return $"胜率  {Percent(pos.Pwin)} → {Percent(pos.ActionAfterPwin)}";
    }

    private static string Delta(double change) => Math.Abs(change) is > 0 and < 0.0001
        ? (change > 0 ? "上升" : "下降") + "不足 0.01 个百分点"
        : $"{change * 100:+0.00;-0.00;0.00} 个百分点";

    private static string LossText(Position pos, double loss)
    {
        var text = loss is > 0 and < 0.0001 ? "不足 0.01 个百分点" : $"{loss * 100:0.00} 个百分点";
        return pos.Comparison == "conservative" ? text + "（保守）" : text;
    }

    private static string WinRate(double? value) => value is { } win ? $"{win * 100:0.00}%" : "—";

    private static IEnumerable<string> ReviewDetails(Position pos)
    {
        yield return $"第 {pos.Floor} 层 · {pos.Stage}";
        yield return "";
        if (pos.Battle is { } battle)
        {
            var potionUse = string.Join("、", battle.PotionsUsed.Select(name => $"{name}被使用"));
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
        var loss = pos.ChoiceLoss is { } gap ? LossText(pos, gap)
            : pos.Comparison == "uncertain" ? "暂无法确定优劣" : "暂无完整估值";
        return $"{WinMovement(pos)}\n选择损失  {loss}";
    }

    private readonly record struct ComparisonRow(string Role, string Label, double? Win, string Delta,
        bool Played = false, bool Actual = false);

    private static IEnumerable<ComparisonRow> ComparisonRows(Position pos)
    {
        var played = pos.ChoiceResults.FirstOrDefault(option => option.Played);
        string Gap(double? win)
        {
            if (win is null || played?.Win is null)
                return "—";
            var diff = (win.Value - played.Win.Value) * 100;
            return Math.Abs(diff) is > 0 and < .01 ? (diff < 0 ? "降幅<0.01" : "涨幅<0.01")
                : $"{diff:+0.00;-0.00;0.00}";
        }

        if (played != null)
        {
            yield return new("实选预期", played.DisplayLabel, played.Win, "—", Played: true);
            if (pos.ReviewKind == "choice" && pos.Pwin.HasValue &&
                (!played.Win.HasValue || WinRate(played.Win) != WinRate(pos.Pwin)))
            {
                var result = pos.RewardsLabel.Length > 0 ? pos.RewardsLabel : string.Join("、", pos.Effects);
                yield return new("└实际结果", result.Length > 0 ? result : "本局结算", pos.Pwin, Gap(pos.Pwin), Actual: true);
            }
        }
        foreach (var option in pos.ChoiceResults.Where(c => !c.Played).OrderByDescending(c => c.Win))
            yield return new("备选预期", option.DisplayLabel, option.Win, Gap(option.Win));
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
        if (!_zoom || values.Length == 0)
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
        if (!_chart.Visible || _points.Count == 0 || !_points.Any(row => row.Pwin.HasValue))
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
        Position? previousPoint = null;
        var previousX = 0f;
        var previousY = 0f;
        var previousPointX = 0f;
        var missed = false;
        for (var i = 0; i < _points.Count; i++)
        {
            var item = _points[i];
            var x = X(i);
            if (_tab == Tab.Combat && previousPoint is not null &&
                (previousPoint.Floor != item.Floor || previousPoint.Won != item.Won))
            {
                var boundary = (previousPointX + x) / 2f;
                // Same low-contrast family as the grid; the separator should be
                // readable without competing with the curve or the selection mark.
                _chart.DrawLine(new Vector2(boundary, 9), new Vector2(boundary, _chart.Size.Y - 28), Line, 1f);
            }
            if (item.Id == _positionId)
                _chart.DrawLine(new Vector2(x, 9), new Vector2(x, _chart.Size.Y - 28), Muted, 1);
            if (item.Pwin is not { } value)
            {
                previousPoint = item;
                previousPointX = x;
                missed = true;
                continue;
            }
            var y = Y(value);
            if (previous is not null && (_tab != Tab.Combat || previous.Floor == item.Floor && previous.Won == item.Won))
            {
                var from = new Vector2(previousX, previousY);
                var to = new Vector2(x, y);
                if (!missed && GapBetween(previous, item) is null)
                    _chart.DrawLine(from, to, Gold, 2.4f, true);
                else
                    _chart.DrawDashedLine(from, to, Muted, 1.6f, 4f, false, true);
            }
            if (item.Id == _positionId)
                _chart.DrawCircle(new Vector2(x, y), 5, Mark);
            previous = item;
            previousX = x;
            previousY = y;
            previousPoint = item;
            previousPointX = x;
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

    public void Dispose() => _worker.Dispose();
}

internal sealed class RunIndex
{
    [JsonPropertyName("cache_format")] public int CacheFormat { get; set; }
    [JsonPropertyName("replay_revision")] public int ReplayRevision { get; set; }
    public bool Recording { get; set; }
    public List<RunChoice> Runs { get; set; } = new();
}

internal sealed class RunChoice
{
    [JsonPropertyName("replay_available")] public bool ReplayAvailable { get; set; }
    public string Path { get; set; } = "";
    public string Title { get; set; } = "";
    public string Date { get; set; } = "";
    public string Result { get; set; } = "";
    public bool Captured { get; set; }
}

internal sealed class Report
{
    [JsonPropertyName("cache_format")] public int CacheFormat { get; set; }
    [JsonPropertyName("room_replay_revision")] public int ReplayRevision { get; set; }
    public string Title { get; set; } = "";
    public string Result { get; set; } = "";
    public string Date { get; set; } = "";
    public string Version { get; set; } = "";
    [JsonPropertyName("saved_at")] public string SavedAt { get; set; } = "";
    [JsonPropertyName("from_cache")] public bool FromCache { get; set; }
    public List<string> Model { get; set; } = new();
    public List<Position> Points { get; set; } = new();
    public List<Position> Decisions { get; set; } = new();
    public List<string> Warnings { get; set; } = new();
    [JsonPropertyName("combat_drops")] public List<Drop> CombatDrops { get; set; } = new();

}

internal enum ReviewOrder { Floor, Change, Loss }

internal sealed class Position
{
    public string Id { get; set; } = "";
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
    [JsonIgnore] public double? ChoiceLoss
    {
        get
        {
            if (!IsChoice || ReplayStatus.Length != 0 || ChoiceResults.Count < 2 ||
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
    public string Continuity { get; set; } = "";
    public string Model { get; set; } = "";
    public string Chosen { get; set; } = "";
    public int Floor { get; set; }
    public int Round { get; set; }
    public int Won { get; set; }
    public bool Combat { get; set; }
    public bool Automatic { get; set; }
    public bool Reloaded { get; set; }
    public double? Hp { get; set; }
    [JsonPropertyName("max_hp")] public double? MaxHp { get; set; }
    public double? Pwin { get; set; }
    [JsonPropertyName("action_after_pwin")] public double? ActionAfterPwin { get; set; }
    [JsonPropertyName("action_after_hp")] public double? ActionAfterHp { get; set; }
    public List<Choice> Top { get; set; } = new();
    [JsonPropertyName("choice_results")] public List<Choice> ChoiceResults { get; set; } = new();
    public HandContext? Context { get; set; }
}

internal sealed class HandContext
{
    public int? Block { get; set; }
    public int? Energy { get; set; }
    public List<string>? Buffs { get; set; }
    public List<EnemyState>? Enemies { get; set; }
    public List<string>? Hand { get; set; }
    public List<string>? Potions { get; set; }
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

internal sealed class Choice
{
    public string Label { get; set; } = "";
    public double? Prob { get; set; }
    public double? Win { get; set; }
    public bool Played { get; set; }
    [JsonPropertyName("replay_samples")] public int ReplaySamples { get; set; }
    [JsonPropertyName("gold_gain")] public int? GoldGain { get; set; }
    [JsonIgnore] public string DisplayLabel => GoldGain > 0 ? $"{Label}（+{GoldGain}金）" : Label;
}

internal sealed class Drop
{
    public string Id { get; set; } = "";
    public string Label { get; set; } = "";
    public string After { get; set; } = "";
    [JsonPropertyName("after_label")] public string? AfterLabel { get; set; }
    public int Floor { get; set; }
    public double Before { get; set; }
    public double Value { get; set; }
    public double Loss { get; set; }
}
