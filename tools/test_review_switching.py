"""Run the production C# scheduling methods without launching Godot.

Only UI widgets and the view's worker are replaced. The real worker is also
tested against a tiny Python process that acknowledges cancellation after cleanup.
Usage: python test_review_switching.py PATH_TO_DOTNET_SDK_EXE
"""
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
source = (ROOT / "source/ReviewMod.cs").read_text(encoding="utf-8")
worker = source[source.index("internal sealed class ReviewWorker"):source.index("internal sealed class ReviewView")]
models = source[source.index("internal sealed class RunIndex"):]
view = source[source.index("    private RunChoice? SelectedRun"):source.index("    private void Display(Report report")]
view = view.replace("ReviewWorker.ReadSaved", "FakeWorker.ReadSaved")
details = source[source.index("    private static IEnumerable<string> CombatDetails("):source.index("    private static string Delta(")]
details += "\n".join(line for line in source.splitlines() if "private static string Percent(" in line or "private static string Number(" in line)

harness = r'''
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

class Widget {
    public string Text = "", TooltipText = "";
    public bool Visible, Disabled;
    public void Clear() { }
    public void AddItem(string value) { }
    public void Select(int value) { }
}
class GD { public static void PushWarning(string text) { } }
class Recorder { public string Status = ""; }
class FakeWorker {
    public Report? Preview;
    public int Starts, Stops;
    public TaskCompletionSource<Report> Job = new();
    public static TaskCompletionSource<Report?> Read = new();
    public static Task<Report?> ReadSaved(string path, int format, int revision) => Read.Task;
    public Report? TakePreview() { var value = Preview; Preview = null; return value; }
    public void CancelAnalysis() { Stops++; }
    public Task<Report> Analyze(string path, bool refresh) { Starts++; Job = new(); return Job.Task; }
}
class ViewTests {
    FakeWorker _worker = new();
    Task<RunIndex>? _listTask;
    Task<Report>? _reportTask;
    Task<Report?>? _readTask;
    RunChoice? _analysisRun, _pendingAnalysis, _readRun;
    Report? _analysisPreview, _report;
    bool _pendingRefresh, _readMayAnalyze, _analysisBlocked;
    string? _reviewedRun;
    int _selectedRun;
    RunIndex _index = new();
    Dictionary<string, Report> _saved = new();
    Widget _headline = new(), _mainStatus = new(), _notes = new(), _runs = new(),
        _backgroundStatus = new(), _captureStatus = new(), _refresh = new(),
        _analyze = new(), _reanalyze = new();
    Recorder? _checkpoints;
    enum Tab { Curve }
    void Switch(Tab tab) { }
    void Display(Report report, bool preserveSelection = false) { _report = report; }
    public static void Check(bool condition, string name) {
        if (!condition) throw new Exception(name);
        Console.WriteLine("PASS " + name);
    }
    static ViewTests Setup() {
        var view = new ViewTests();
        view._index.Runs.AddRange(new[] {
            new RunChoice { Path = "A", Title = "A" },
            new RunChoice { Path = "B", Title = "B" },
            new RunChoice { Path = "C", Title = "C" }
        });
        view._reviewedRun = "A";
        view.StartAnalysis(view._index.Runs[0], false);
        return view;
    }
    public static void Run() {
        var v = Setup();
        var b = new Report { Title = "B saved" };
        v._saved["B"] = b;
        v._selectedRun = 1; v.Browse();
        Check(v._report == b && v._worker.Stops == 0 && v._worker.Starts == 1, "browse cached B while A continues");
        var partial = new Report { Title = "A partial" };
        v._worker.Preview = partial; v.CompletePending();
        Check(v._report == b, "A preview cannot replace B");
        v._selectedRun = 0; v.Browse();
        Check(v._report == partial, "return to latest A preview");
        v._selectedRun = 1; v.Browse();
        var done = new Report { Title = "A finished" };
        v._worker.Job.SetResult(done); v.CompletePending();
        Check(v._report == b && v._saved["A"] == done, "A final result saved without replacing B");

        v = Setup(); FakeWorker.Read = new();
        v._selectedRun = 1; v.Browse();
        var stale = FakeWorker.Read;
        FakeWorker.Read = new(); v._selectedRun = 2; v.Browse();
        stale.SetResult(b); v.CompletePending();
        Check(v._report is null && v._reviewedRun == "C", "late B disk read cannot replace C");
        FakeWorker.Read.SetResult(null); v.CompletePending();
        Check(v._mainStatus.Text.Contains("没有分析结果") && v._worker.Starts == 1 && !v._analyze.Disabled,
            "uncached C stays idle with explicit switch button");
        v.Analyze();
        Check(v._worker.Stops == 1 && v._worker.Starts == 1, "switch waits for old analysis cleanup");
        v._saved["B"] = b; v._selectedRun = 1; v.Browse();
        v._worker.Job.SetCanceled(); v.CompletePending();
        Check(v._worker.Starts == 2 && v._analysisRun?.Path == "C" && v._report == b,
            "queued C starts after stop while B stays visible");

        v = Setup(); v._selectedRun = 1; v.Analyze();
        v._worker.Job.SetException(new Exception("cleanup failed")); v.CompletePending();
        Check(v._worker.Starts == 1 && v._analysisBlocked && v._backgroundStatus.Text.Contains("未开始"),
            "failed shutdown blocks queued and manual analysis");

        v = Setup(); FakeWorker.Read = new(); v._selectedRun = 0; v.Browse();
        v._worker.Preview = partial; v.CompletePending();
        FakeWorker.Read.SetResult(new Report { Title = "old saved A" }); v.CompletePending();
        Check(v._report == partial, "live preview wins over late disk cache");
    }
__VIEW__
}

class Program {
    static async Task Main(string[] args) {
        ViewTests.Run();
        DetailTests.Run();
        using var worker = new ReviewWorker(args[0]);
        var job = worker.Analyze("A", false);
        bool refused = false;
        try { worker.Analyze("B", false); } catch (InvalidOperationException) { refused = true; }
        ViewTests.Check(refused, "real worker refuses overlapping analyses");
        for (int n = 0; n < 100 && worker.TakePreview() is null; n++) await Task.Delay(50);
        worker.CancelAnalysis();
        try { await job.WaitAsync(TimeSpan.FromSeconds(10)); throw new Exception("expected cancellation"); }
        catch (OperationCanceledException) { }
        ViewTests.Check(File.Exists(Path.Combine(args[0], "bridge", "cleaned")), "worker cancellation waits for child cleanup");
        var result = await worker.Analyze("B", false).WaitAsync(TimeSpan.FromSeconds(10));
        ViewTests.Check(result.Title == "B", "real worker can start next analysis after cleanup");

        var run = Path.Combine(args[0], "cache-test.run");
        File.WriteAllText(run, Guid.NewGuid().ToString());
        var hash = Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(run))).ToLowerInvariant();
        var cached = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "SpireReview", "reports", hash + ".json");
        Directory.CreateDirectory(Path.GetDirectoryName(cached)!);
        try {
            File.WriteAllText(cached, """{"cache_format":3,"room_replay_revision":17,"saved_at":"2026-12-10","title":"cached", "decisions":[{"pwin":0.5,"model":"test"}]}""");
            var read = await ReviewWorker.ReadSaved(run, 3, 17);
            ViewTests.Check(read?.Title == "cached" && read.FromCache, "read exact run cache independently");
            ViewTests.Check(await ReviewWorker.ReadSaved(run, 3, 18) is null, "reject outdated replay revision");
            ViewTests.Check(await ReviewWorker.ReadSaved(run, 4, 17) is null, "reject outdated cache format");
            File.WriteAllText(cached, "broken json");
            ViewTests.Check(await ReviewWorker.ReadSaved(run, 3, 17) is null, "corrupt cache remains readable as missing");
        } finally { File.Delete(cached); }
    }
}
class DetailTests {
    public static void Run() {
        var pos = new Position { Hp = 45, MaxHp = 80, Chosen = "实选牌", Pwin = .35, ActionAfterPwin = .38,
            Context = new HandContext { Block = 12, Energy = 0, Buffs = new() { "虚弱 1" },
                Hand = new() { "打击" }, Potions = new() { "火焰药水" }, Enemies = new() {
                    new() { Name = "测试敌人", Number = 1, Health = "30 / 50", Block = 8, Alive = true,
                        Buffs = new() { "力量 2" }, Intents = new() { "攻击 8×2" } },
                    new() { Name = "测试敌人", Number = 2, Health = "20 / 50", Block = 0, Alive = true,
                        Buffs = new(), Intents = new() { "隐藏" } }
                } }
        };
        var text = string.Join("\n", CombatDetails(pos));
        ViewTests.Check(text.Contains("测试敌人①  30 / 50    格挡 8") &&
            text.Contains("测试敌人②  20 / 50    格挡 0"), "enemy health and block share a line; duplicate names numbered");
        ViewTests.Check(text.Contains("血量  45 / 80    格挡 12") && text.Contains("能量  0    Buff：虚弱 1"),
            "player block next to health and zero energy remains visible");
        ViewTests.Check(text.Contains("手牌  打击") && text.Contains("药水  火焰药水") &&
            text.Contains("实选牌  ·  实选") && text.Contains("35.0% → 38.0%"), "hand potions actual choice and win-rate arrow retained");
        ViewTests.Check(text.Contains("Buff：无") && text.Contains("意图：隐藏"), "empty buffs and hidden intent are distinct");
        pos.Context = null;
        text = string.Join("\n", CombatDetails(pos));
        ViewTests.Check(text.Contains("敌人状态未记录") && text.Contains("药水  未记录"), "missing combat data never claims empty inventory");
    }
__DETAILS__
}
__WORKER__
__MODELS__
'''.replace("__VIEW__", view).replace("__DETAILS__", details).replace("__WORKER__", worker).replace("__MODELS__", models)

with tempfile.TemporaryDirectory(prefix="spire-switch-test-") as folder:
    root = Path(folder)
    (root / "Test.csproj").write_text('''<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup>
        <OutputType>Exe</OutputType><TargetFramework>net9.0</TargetFramework><Nullable>enable</Nullable>
        <NoWarn>CS0649;CS4014</NoWarn></PropertyGroup></Project>''')
    (root / "Program.cs").write_text(harness, encoding="utf-8")
    (root / "bridge").mkdir()
    (root / "bridge/python.path").write_text(sys.executable)
    (root / "bridge/bridge.py").write_text('''
import argparse, json, time
from pathlib import Path
p = argparse.ArgumentParser()
p.add_argument('command')
for name in ('output', 'run', 'preview', 'priority', 'cancel'): p.add_argument('--' + name)
for name in ('progressive', 'desktop-replay', 'refresh'): p.add_argument('--' + name, action='store_true')
a = p.parse_args()
if a.run == 'A':
    Path(a.preview).write_text(json.dumps({'title': 'A preview'}))
    until = time.monotonic() + 8
    while not Path(a.cancel).exists():
        if time.monotonic() > until: raise RuntimeError('cancel marker missing')
        time.sleep(.01)
    time.sleep(.15)
    Path('cleaned').touch()
Path(a.output).write_text(json.dumps({'title': a.run}))
''', encoding="utf-8")
    subprocess.run([sys.argv[1], "run", "--project", str(root / "Test.csproj"),
                    "-p:UseSharedCompilation=false", "--", str(root)], check=True)
