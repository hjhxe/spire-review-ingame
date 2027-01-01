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
worker = source[source.index("internal sealed class ReviewWorker"):source.index("internal sealed partial class ReviewView")]
models = source[source.index("internal sealed class RunIndex"):]
filters = (ROOT / "source/RunFilters.cs").read_text(encoding="utf-8")
models += filters.split("namespace SpireReviewInGame;", 1)[1]
for part in ("RunRating.cs", "RunLuck.cs"):
    models += (ROOT / "source" / part).read_text(encoding="utf-8").split("namespace SpireReviewInGame;", 1)[1]
view = source[source.index("    private readonly List<(string Path, bool Aiow)> _savedDuringListing"):source.index("    private void Switch(Tab tab,")]
view = view.replace("ReviewWorker.ReadSaved", "FakeWorker.ReadSaved")
view += source[source.index("    private void StartDeepAnalysis("):source.index("    private void ShowComparison(")]
session = (ROOT / "source/ReviewSession.cs").read_text(encoding="utf-8")
view += session[session.index("    private readonly Dictionary"):session.rindex("}")]
queue = (ROOT / "source/BattleOverview.cs").read_text(encoding="utf-8")
view += queue[queue.index("    private static Position[] Battles"):queue.index("    private void MountQueue")]
view += queue[queue.index("    private bool TickBattleJobs"):queue.index("    private enum SortBy")]
lab = (ROOT / "source/CombatLab.cs").read_text(encoding="utf-8")
view += lab[lab.index("    private void ReceiveCombat"):lab.index("    private void SwitchLab")]
view += lab[lab.index("    private JsonElement Result("):lab.index("    private static JsonElement Turn(")]
view += lab[lab.index("    private void RequestLab("):lab.index("    private void RenderLab(")]
engine = (ROOT / "source/BattleEngine.cs").read_text(encoding="utf-8")
view += engine[engine.index("    private void UpdateReportMenu"):engine.rindex("}")]
steps = (ROOT / "source/BattleModelStep.cs").read_text(encoding="utf-8")
view += steps[steps.index("    private static double? ModelWinChance"):steps.index("    private ModelStep? ReadModelStep")]
items = (ROOT / "source/BattleInventoryView.cs").read_text(encoding="utf-8")
view += items[items.index("    private static BattleInventory? StepInventory"):items.index("    private BattleInventory? AiInventory")]
rating = (ROOT / "source/RatingView.cs").read_text(encoding="utf-8")
view += rating[rating.index("    private enum RatingState"):rating.rindex("}")]
details = source[source.index("    private static string Delta("):source.index("    private static string? GapBetween(")]
details += source[source.index("    private static string Percent("):source.index("    private static Font CreateFont(")]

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
    public void Hide() => Visible=false;
    public void AddThemeColorOverride(string key, string color) { }
    public void Clear() { }
    public void AddItem(string value) { }
    public readonly string[] Entries = new string[2];
    public int Selected;
    public void SetItemText(int i, string text) => Entries[i] = text;
    public void Select(int value) => Selected = value;
}
class GD { public static void PushWarning(string text) { } }
class Recorder { public string Status = ""; }
static class RunJournal { public static string? Error { get; set; } }
class CombatWorker : IDisposable {
    public static int Reads;
    public static (string run, bool aiow, string? hash) Last;
    public CombatWorker(string python,string bridge,string path,bool aiow=false,string? modelHash=null) {
        Last = (path, aiow, modelHash);
    }
    public Task<JsonElement> Send(int floor,int start,int[] floors,Action<string> progress,CancellationToken cancel) {
        if(floor!=0 || start!=-1 || floors.Length==0)throw new Exception("passive simulation");
        Interlocked.Increment(ref Reads);
        return Task.FromResult(JsonSerializer.SerializeToElement(new {hits=new[]{new {floor=floors[0],mode="takeover"}}}));
    }
    public void Dispose() { }
}
class FakeWorker {
    public string PythonPath="", BridgePath="";
    public List<int> Limits = new();
    public TaskCompletionSource<RunIndex> ListJob = new();
    public Task<RunIndex> GetRuns(int limit) { Limits.Add(limit); ListJob = new(); return ListJob.Task; }
    public Report? Preview;
    public int Starts, Stops;
    public TaskCompletionSource<Report> Job = new();
    public static TaskCompletionSource<Report?> Read = new();
    public static (string run, bool aiow, string bucket) Reading;
    public static int ReadFormat;
    public static Task<Report?> ReadSaved(string path, int format, int revision, string bucket, bool aiow=false) {
        Reading = (path, aiow, bucket); ReadFormat = format;
        return Read.Task;
    }
    public Report? TakePreview() { var value = Preview; Preview = null; return value; }
    public void CancelAnalysis() { Stops++; }
    public (string run,bool aiow,bool refresh) Last;
    public string? Deep, ExpectedModel;
    public Task<Report> Analyze(string path, bool refresh, string? deepSource=null, bool aiow=false, string? expectedModel=null) {
        Deep=deepSource; ExpectedModel=expectedModel;
        Last = (path, aiow, refresh);
        Starts++; Job = new(); return Job.Task;
    }
}
class ViewTests {
    static class Colors { public const string White = "white"; }
    const string PlayerGold = "gold";
    readonly Widget _analysisStatus = new(), _scoreStatus = new();
    static class Time { public static ulong GetTicksMsec() => (ulong)Environment.TickCount64; }
    static string ReviewHome => System.Environment.GetCommandLineArgs()[1];
    object? _practiceOrigin;
    readonly Widget _overlay=new(){Visible=true}, _pause=new(), _autoInfo=new();
    const string AiTakeover="AI 托管";
    int _floor;
    int[] _jobs=Array.Empty<int>();
    bool _cacheScanned;
    string _scanError="";
    ulong _statusAt;
    CancellationTokenSource? _scanCancel;
    readonly List<int> _diffRequested=new();
    readonly Dictionary<(string path,int floor,int start),JsonElement> _resultsAB=new();
    readonly Dictionary<(string path,int floor,int start),string> _errorsAB=new();
    record RecordedFight;
    Dictionary<int,RecordedFight>? _recorded;
    static Dictionary<int,RecordedFight> RecordedFloors(string path,CancellationToken t)=>new(){{2,new()},{4,new()}};
    class CombatQueue {
        public string? ActiveRun;
        public int Start, Scans, Jobs;
        public bool Draining;
        public bool WaitingForMemory,ReadingCaches,ManualBusy;
        public bool AutomaticReplay=>ActiveRun!=null && Start==1;
        public bool AutomaticDiff=>ActiveRun!=null && Start==0;
        public bool Automatic=>Busy;
        public string LimitReason="",LimitDetail="",Progress="";
        public string? ParallelProgress=>null;
        public bool Busy=>ActiveRun!=null || Draining;
        public bool CanSchedule=>!Busy;
        public void DropOtherRun(string? path){if(ActiveRun!=path) ActiveRun=null;}
        public void StopAutomatic()=>ActiveRun=null;
        public bool Unassigned(int floor)=>true;
        public void ReadCaches(string path,int[] floors){Scans++;}
        public void CheckRecovery(bool ready) {}
        public bool TrySchedule(string path,int floor,int start){ActiveRun=path;Start=start;Jobs++;return true;}
        public bool Running(string path,int floor,int start)=>ActiveRun==path && Start==start;
        public bool IsAiow;
        public string? Hash;
        public void Request(string path,int floor,int start,bool automatic=false,bool legacy=false,bool aiow=false,string? modelHash=null){
            IsAiow=aiow;
            Hash=modelHash;
            TrySchedule(path,floor,start);
        }
        public void StopAiow(){ if(IsAiow) ActiveRun=null; }
        public bool Running(string path) => ActiveRun == path;
    }
    readonly CombatQueue _combatPanel = new();
    RunRating? _decisions, _aiDecisions, _combat, _luck;
    RatingState _ratingState;
    class RatingAxis {
        public void Show(double? player, double? ai, string playerHint, string aiHint) {}
    }
    readonly RatingAxis _decisionAxis = new(), _combatAxis = new(), _luckAxis = new();
    RunAchievements shown;
    void ShowAchievements(string path, RunAchievements earned) => shown = earned;
    void LayoutRating() {}
    string? _queueRun;
    Task<Dictionary<int,RecordedFight>>? _scan;
    bool _paused;
    FakeWorker _worker = new();
    Task<RunIndex>? _listTask;
    Task<Report>? _reportTask;
    Task<Report?>? _readTask;
    RunChoice? _analysisRun, _pendingAnalysis, _readRun;
    Report? _analysisPreview, _report;
    bool _pendingRefresh, _readMayAnalyze, _analysisBlocked, _deepAnalysis, _dirty;
    readonly Dictionary<string, string> _analysisIssues = new(StringComparer.OrdinalIgnoreCase);
    string? _reviewedRun;
    int _selectedRun, _pageStart, _pageSize=3;
    RunIndex _index = new();
    RunFilters _filters = new();
    RunProfile _profile = new(1, Path.Combine("steam", "123", "modded"));
    List<RunChoice> _visibleRuns = new();
    void LoadRunChoices() { }
    void ChangeFilters() => ApplyRunFilters();
    void ShowFilteredRuns() { _pageStart=0; UpdateActions(); }
    Dictionary<string, Report> _saved = new();
    Widget _headline = new(), _mainStatus = new(), _notes = new(), _emptyRuns = new(), _runCount = new(),
        _backgroundStatus = new(), _captureStatus = new(), _refresh = new(), _diagnose = new(),
        _analyze = new(), _reanalyze = new();
    Recorder? _checkpoints;
    enum Tab { Curve, Battles, Rating }
    Tab _tab;
    Widget _sort = new(), _lab = new(), _reportMenu = new(), _reportChooser = new();
    string? _positionId, _run;
    bool _queueDirty;
    bool InLab => _tab == Tab.Battles;
    int switches;
    void CloseInventory() {}
    string BattleProgress(int start) => "";
    static readonly JsonSerializerOptions InventoryJson = new() { PropertyNameCaseInsensitive=true };
    void Switch(Tab tab, string? selection = null, bool preserveListScroll = false) {
        switches++;
        _tab=tab; _run=_reviewedRun; _lab.Visible=InLab; _positionId=selection;
    }
    public static void Check(bool condition, string name) {
        if (!condition) throw new Exception(name);
        Console.WriteLine("PASS " + name);
    }
    static ViewTests Setup() {
        var view = new ViewTests();
        view._index.Runs.AddRange(new[] {
            new RunChoice { Path = "A", Title = "A", Character = "SILENT", Outcome = "won" },
            new RunChoice { Path = "B", Title = "B", Character = "IRONCLAD", Outcome = "lost" },
            new RunChoice { Path = "C", Title = "C", Character = "SILENT", Outcome = "abandoned" }
        });
        view.ApplyRunFilters();
        view._reviewedRun = "A";
        view.StartAnalysis(view._index.Runs[0], false);
        return view;
    }
    static void TestAiow() {
        var v=Setup();
        var row=v._visibleRuns[0];
        row.AnalysisEngine="0.15.0";
        row.Captured=true;
        var net = new Report { CacheFormat=24, Title="Net", SavedAt="date" };
        var hash = new string('a',64);
        var ai = new Report { CacheFormat=24, ReportEngine="aiow", ReportModelHash=hash, Title="AIow",
            SavedAt="date", Points=new(){ new Position { Floor=2, ReviewKind="fight", Id="point" } } };
        var aiKey=row.ForReport(true).Key;
        var sim=JsonSerializer.SerializeToElement(new {model="Net"});
        v._worker.Job.SetResult(net); v.CompletePending();
        v._resultsAB[("A",2,1)] = sim;
        v.Switch(Tab.Battles, "point"); v._floor=2;
        Check(v._reportChooser.Visible && v._reportMenu.Selected==0 &&
            v._reportMenu.Entries[0].Contains("已生成") && v._reportMenu.Entries[1].Contains("未生成"),
            "one global report picker offers both report slots for a single recording");
        FakeWorker.Read=new();
        v.ChooseReport(true);
        FakeWorker.Read.SetResult(null); v.CompletePending();
        Check(v._report==null && v._tab==Tab.Battles && !Valid(v.Result(1)) && v._worker.Starts==1 &&
            v._analyze.Text=="生成报告" && !v._analyze.Disabled && v._reportMenu.Selected==1,
            "switch to empty AIow slot is passive and cannot display Net results");
        v.Analyze();
        Check(v._worker.Last==("A",true,false) && v._analysisRun?.Key==aiKey,
            "generate AIow via the physical recording path");
        v._worker.Preview = new Report { ReportEngine="aiow", Points=ai.Points };
        v.CompletePending(); v.TickReplayQueue(); v.RequestLab(1);
        Check(v._combatPanel.Jobs==0 && v._queueRun==null && v._browseRead==null,
            "AIow preview never starts duplicate replay or manual work");
        v.ChooseReport(false);
        Check(v._report==net && v._worker.Stops==0 && v._analysisRun?.Key==aiKey &&
              v.Result(1).Equals(sim) && v._reportMenu.Entries[1].Contains("分析中"),
            "browse Net without cancelling AIow on the same recording");
        v._worker.Job.SetResult(ai); v.CompletePending(); v.TickReplayQueue();
        Check(v._saved[aiKey]==ai && v._saved["A"]==net && v._report==net && v.CanStart,
            "background AIow completion preserves the visible Net report");
        v.ChooseReport(true); v._browseRead!.Wait(); v.TickReplayQueue();
        Check(CombatWorker.Last==("A",true,hash) && v._report==ai && v._tab==Tab.Battles &&
            v._positionId=="point" && v._floor==2 && Valid(v.Result(1)) && !v.Result(1).Equals(sim) &&
            v._combatPanel.Jobs==0 && v._analyze.Disabled && !v._reanalyze.Disabled,
            "AIow opens with a cache-only read pinned to its model and preserves cursor");
        v.RequestLab(3);
        Check(v._combatPanel.ActiveRun=="A" && v._combatPanel.IsAiow && v._combatPanel.Hash==hash,
            "manual takeover uses the same hash and original path");
        v.ReceiveCombat("A",2,3,sim,"");
        v.ReceiveCombat("A",2,3,sim,"",true);
        Check(!Valid(v.Result(3)), "manual results require matching report engine and hash");
        var step=JsonSerializer.SerializeToElement(new {modelHash=hash});
        v.ReceiveCombat("A",2,3,step,"",true);
        v._combatPanel.ActiveRun=null; v.TickReplayQueue();
        Check(v.Result(3).Equals(step) && v.CanStart, "manual AIow job ends without triggering Net queue");
        foreach(var tab in new[]{ Tab.Rating, Tab.Curve, Tab.Battles }) {
            v.Switch(tab,"point");
            v.ChooseReport(false); v.ChooseReport(true);
            Check(v._tab==tab && v._positionId=="point" && v._worker.Starts==2 && v._report==ai &&
                v.Result(3).Equals(step) && v._resultsAB[("A",2,1)].Equals(sim),
                $"{tab} switches reports and keeps original selection without reanalysis");
        }
        v.Analyze(true);
        Check(v._worker.Last==("A",true,true) && v._saved["A"]==net &&
              !Valid(v.Result(3)) && v._resultsAB.ContainsKey(("A",2,1)),
            "regenerating AIow clears its battle memory only");
        v._worker.Preview = new Report { ReportEngine="aiow" }; v.CompletePending();
        v._worker.Job.SetException(new Exception("missing model")); v.CompletePending();
        Check(v._report==ai && v._saved[aiKey]==ai && v._saved["A"]==net && v.CanStart,
            "failed regeneration restores previous complete report");
        v._browseRead!.Wait(); v.TickReplayQueue();
        v.ChooseReport(false); v._saved.Remove(aiKey);
        row.AiowSavedFormat=24; row.AiowSavedBucket=RunChoice.AiowBucket;
        FakeWorker.Read=new(); v.ChooseReport(true);
        Check(FakeWorker.Reading==("A",true,RunChoice.AiowBucket),"separate AIow disk read");
        v.ChooseReport(false);
        FakeWorker.Read.SetResult(ai); v.CompletePending();
        Check(v._report==net && !v._saved.ContainsKey(aiKey),"late AIow disk read cannot replace Net");
        row.AnalysisEngine="0.14.3"; v.UpdateActions(); v.ChooseReport(true);
        Check(!v._reportChooser.Visible && !v._useAiow && v._report==net,"legacy recordings remain Net only");
    }
    static void TestReportIndex() {
        var v=Setup();
        var row=v._visibleRuns[0];
        row.AnalysisEngine="0.15.0"; row.Captured=true;
        var net=new Report { CacheFormat=24, SavedAt="saved", Title="Net" };
        var ai=new Report { CacheFormat=24, SavedAt="saved", Title="AIow", ReportEngine="aiow",
            ReportModelHash=new string('f',64) };
        v.TickReplayQueue();
        v.Refresh();
        v._worker.Job.SetResult(net); v.CompletePending();
        Check(row.SavedFormat==24 && row.SavedBucket=="journal-0150/24" && row.AiowSavedFormat==0,
            "Net completion updates only its own on-disk slot");
        FakeWorker.Read=new(); v.ChooseReport(true); FakeWorker.Read.SetResult(null); v.CompletePending();
        v.Analyze(); v._worker.Job.SetResult(ai); v.CompletePending();
        Check(row.AiowSavedFormat==24 && row.AiowSavedBucket==RunChoice.AiowBucket && row.SavedFormat==24,
            "AIow completion updates both the index and its visible row via the original path");
        v._overlay.Hide(); v.TickReplayQueue();
        Check(!v._saved.ContainsKey(row.Key),"closing panel releases the inactive Net report");
        var stale=new RunChoice { Path="A", AnalysisEngine="0.15.0", Captured=true };
        v._worker.ListJob.SetResult(new RunIndex { LoadedLimit=50, Runs=new(){ stale } }); v.CompletePending();
        Check(v._visibleRuns[0]==stale && stale.SavedFormat==24 && stale.AiowSavedFormat==24 &&
            v._savedDuringListing.Count==0, "late listing cannot erase reports saved while it was running");
        v._overlay.Visible=true; v.TickReplayQueue(); v.Refresh();
        FakeWorker.Read=new(); v.ChooseReport(false);
        Check(FakeWorker.Reading==("A",false,"journal-0150/24") && FakeWorker.ReadFormat==24,
            "Net can be read from disk before the reopened panel finishes refreshing");
        FakeWorker.Read.SetResult(net); v.CompletePending();
        v._overlay.Hide(); v.TickReplayQueue(); v._overlay.Visible=true; v.TickReplayQueue();
        FakeWorker.Read=new(); v.ChooseReport(true);
        Check(FakeWorker.Reading==("A",true,RunChoice.AiowBucket) && FakeWorker.ReadFormat==24,
            "AIow can also be read independently after closing and reopening");
        FakeWorker.Read.SetResult(ai); v.CompletePending();
        Check(v._worker.Starts==2 && v._report==ai && v._reportMenu.Entries.All(s=>s.Contains("已生成")),
            "reopening either report keeps both statuses and starts no reanalysis");

        v=new ViewTests();
        var old=new RunChoice { Path="A", AnalysisEngine="0.15.0", Captured=true, ReplayAvailable=true,
            SavedFormat=23, SavedBucket="journal-0150", AiowSavedBucket=RunChoice.AiowBucket, AiowSavedFormat=24 };
        v._index.Runs.Add(old); v._index.ReplayRevision=33; v.ApplyRunFilters();
        FakeWorker.Read=new(); v.Browse(); FakeWorker.Read.SetResult(null); v.CompletePending();
        Check(v._worker.Starts==0 && v._analyze.Disabled && !v._reanalyze.Disabled &&
            v._reanalyze.Text=="重新生成" && v._mainStatus.Text.Contains("单张") &&
            v._mainStatus.Text.Contains("重新生成") && v._reportMenu.Entries[0].Contains("待更新"),
            "replayable format 23 is explained with an explicit rebuild action");
        v.Analyze(true);
        Check(v._worker.Last==("A",false,true),"format 23 rebuild uses Net refresh");
        v._worker.Job.SetResult(new Report { CacheFormat=24 }); v.CompletePending();
        Check(old.SavedFormat==23 && old.SavedBucket=="journal-0150" &&
            v._reportMenu.Entries[0].Contains("未保存"),"unsaved report cannot replace disk metadata");
        v.Analyze(true); v._worker.Job.SetResult(net); v.CompletePending();
        Check(old.SavedFormat==24 && old.SavedBucket=="journal-0150/24" &&
            old.AiowSavedFormat==24 && old.AiowSavedBucket==RunChoice.AiowBucket,
            "rebuilding an old report leaves the AIow slot intact");
    }
    static void TestReportQueue() {
        var v=Setup();
        var row = v._visibleRuns[0];
        row.AnalysisEngine="0.15.0";
        var first = new Report { CacheFormat=24, SavedAt="date", Result="通关",
            Points=new(){ new Position { Floor=2, ReviewKind="fight", Id="fight", Pwin=.2 } } };
        var second = new Report { CacheFormat=24, SavedAt="date", ReportEngine="aiow",
            ReportModelHash=new string('f',64) };
        FakeWorker.Read=new();
        v.ChooseReport(true); FakeWorker.Read.SetResult(null); v.CompletePending();
        Check(v._analyze.Text=="接着生成","same-run second report offers a non-destructive queue");
        v.Analyze();
        Check(v._queuedReport?.Aiow==true && v._analyze.Text=="取消排队" && v._worker.Stops==0,
              "enqueue another report without stopping the first");
        v.Analyze();
        Check(v._queuedReport==null && v._worker.Starts==1 && v._worker.Stops==0,
              "cancel only the queued report");
        v._worker.Job.SetResult(first); v.CompletePending();
        void Step() { v.TickReplayQueue(); v._scan?.Wait(); v._queueDirty=true; v.TickReplayQueue(); }
        Step();
        Check(v._combatPanel.ActiveRun=="A" && v._analyze.Text=="接着生成",
              "second report can also be queued behind automatic battle jobs");
        v.Analyze();
        v.ChooseReport(false); v.ChooseReport(true);
        Check(v._queuedReport?.Aiow==true && v._readTask==null && v._worker.Starts==1,
              "browsing a queued slot cannot start a second generation");
        v.ChooseReport(false); v.Switch(Tab.Rating);
        foreach(int mode in new[]{1,0}) {
            Check(v._combatPanel.Start==mode && v._worker.Starts==1,
                  "queued report waits for remaining mode "+mode);
            v._combatPanel.ActiveRun=null;
            v.ReceiveCombat("A",2,mode,JsonSerializer.SerializeToElement(new {ok=true}),"");
            Step(); v.CompletePending();
        }
        Check(v._worker.Starts==2 && v._worker.Last==("A",true,false) && v._queuedReport==null && v._report==first,
              "second report starts once without changing the visible report");
        v._worker.Job.SetResult(second); v.CompletePending(); v.RenderRating();
        Check(v.shown.HasFlag(RunAchievements.Comeback), "Net achievement is visible on its own report");
        v.ChooseReport(true); v.RenderRating();
        Check(v.shown==RunAchievements.None && v._ratingState==RatingState.Final,
              "AIow does not inherit Net achievements or pending battle scores");
        foreach(var target in new[]{"shop","*"}) {
            v.StartDeepAnalysis(target);
            Check(v._worker.Last==("A",true,false) && v._worker.Deep==target && v._worker.ExpectedModel==second.ReportModelHash,
                "deep analysis pins the selected AIow report "+target);
            v._worker.Job.SetResult(second); v.CompletePending();
        }
        v.ChooseReport(false); v.RenderRating();
        Check(v._report==first && v.shown.HasFlag(RunAchievements.Comeback),
              "switching back restores the one Net achievement");
        v._saved[row.ForReport(true).Key] = new Report { OldReplay=true, SavedAt="date", ReportEngine="aiow",
            ReportModelHash=second.ReportModelHash, Points=first.Points };
        v.ChooseReport(true); v.RenderRating();
        Check(v._report!.OldReplay && v._browseRead==null && v._analysisRun==null && !v.CanRequestBattle &&
            v._combat?.Pending==0 && v._mainStatus.Text.Contains("旧版重放") && !v._reanalyze.Disabled,
            "outdated replay opens read-only with no silent simulation or pending score");
    }
    static void TestRatingStatus() {
        var v = Setup();
        const string active = "本局正在分析", idle = "本局尚未分析完成";
        void Expect(string? heading, string name) {
            v.ShowRatingStatus("A");
            Check(v._analysisStatus.Visible == (heading != null) && v._scoreStatus.Visible == (heading != null)
                  && (heading == null || v._analysisStatus.Text == heading), name);
        }
        Expect(active, "active before first report");
        v._worker.Preview = new Report(); v.CompletePending();
        Expect(active, "live preview is provisional");
        v._worker.Job.SetCanceled(); v.CompletePending();
        Expect(idle, "stopped preview is unfinished");
        v.StartAnalysis(v._index.Runs[1], false);
        Expect(idle, "another analysis does not mark this preview active");
        v._saved["A"] = v._report!;
        Expect(null, "completed in-memory report without a saved timestamp");
        v._combat = RunRating.Combat(new[] { new Position { Floor=1 } }, _ => default);
        v._queueRun = "A"; v._combatPanel.ActiveRun = "A"; v._paused = true;
        Expect(idle, "paused pending battle");
        v._paused = false;
        Expect(active, "automatic replay running");
        v._combatPanel.ActiveRun = "B";
        Expect(idle, "worker still on another run after switching");
        v._queueRun = "B";
        Expect(idle, "another battle queue does not change this rating");
        v._combat = null; v._luck = null;
        Expect(null, "hide both lines after scoring");
    }
    static void TestPreviewAchievements() {
        static Report WinningDecision() => new() {
            Points = new() { new Position {
                ReviewKind="route", Pwin=.7, ReviewBefore=.72,
                ChoiceResults = new() { new() { Played=true, Win=.7 }, new() { Ai=true, Win=.55 } }
            } }
        };
        foreach (bool cancel in new[] { false, true }) {
            var v = Setup();
            var partial = WinningDecision();
            partial.Points.Add(new Position { ReviewKind="route", ReviewBefore=.5 });
            v._worker.Preview = partial; v.CompletePending(); v.RenderRating();
            Check(v.shown == RunAchievements.None && v._decisions is { Count:1, Total:2 },
                  "a provisional lead is visible without an achievement");
            if (cancel) v._worker.Job.SetCanceled();
            else v._worker.Job.SetException(new Exception("analysis failed"));
            v.CompletePending(); v.RenderRating();
            Check(v._report == partial && v._ratingState == RatingState.Unfinished && v.shown == RunAchievements.None,
                  $"interrupted preview cannot earn a decision achievement, canceled={cancel}");
            v._saved["A"] = WinningDecision();
            v.RenderRating();
            Check(v.shown == RunAchievements.None, "another completed report for this path cannot certify a preview");
        }
        var completed = Setup();
        completed._worker.Job.SetResult(WinningDecision()); completed.CompletePending(); completed.RenderRating();
        Check(completed._ratingState == RatingState.Final && completed.shown == RunAchievements.Decisions,
              "a completed report without a saved timestamp can earn achievements");
        var saved = WinningDecision();
        saved.SavedAt = "2026-12-27";
        saved.Points.Add(new Position { ReviewKind="fight", Floor=2 });
        completed.Display(saved); completed.RenderRating();
        Check(completed._combat is { Pending:1 } && completed.shown == RunAchievements.Decisions,
              "pending battles do not hide an independent decision achievement on a saved report");
        completed._saved["A"] = saved;
        completed.StartAnalysis(completed._index.Runs[0], true); completed.RenderRating();
        Check(completed._ratingState == RatingState.Analyzing && completed.shown == RunAchievements.Decisions,
              "reanalysis keeps achievements from the displayed saved report");
    }
    static void TestRunOwnership() {
        static Report ReportWithBattle(int floor) => new() {
            SavedAt="2026-12-27", Points=new(){new Position{Floor=floor,ReviewKind="fight"}}
        };
        var v=Setup();
        var a=ReportWithBattle(2); var b=ReportWithBattle(4);
        var hit=JsonSerializer.SerializeToElement(new {ok=true});
        void Step() {
            v.TickReplayQueue();
            v._scan?.Wait();
            v._queueDirty=true;
            v.TickReplayQueue();
        }
        void FinishBattle(string path, int floor, int start) {
            v._combatPanel.ActiveRun=null;
            v.ReceiveCombat(path,floor,start,hit,"");
            Step();
        }
        // Report acquisition and combat discovery overlap. A blank floor
        // preview alone cannot dispatch a simulation.
        v._analysisRun!.ReplayAvailable=true;
        Step();
        Check(v._combatPanel.Scans==1 && v._combatPanel.Jobs==0 && v._reportTask!=null,
              "analyze A starts battle discovery alongside the whole report");
        v._worker.Preview=a;v.CompletePending();Step();
        Check(v._combatPanel.ActiveRun=="A" && v._combatPanel.Start==1,"A starts takeover on first usable preview");
        v._saved["B"]=b;
        v._selectedRun=1;v.Browse();
        v._browseRead!.Wait();Step();
        Check(v._analysisRun?.Path=="A" && v._queueRun=="A" && v._combatPanel.ActiveRun=="A" &&
              v._report==b && v._resultsAB.ContainsKey(("B",4,1)) && CombatWorker.Reads==1,
              "first visit to saved B reads only disk hits while both A jobs stay active");
        Check(v._analyze.Text=="改为分析这局" && !v._analyze.Disabled && v._reanalyze.Disabled,
              "saved B offers exactly one visible switch action");
        v._worker.Job.SetResult(a);v.CompletePending();Step();
        Check(v._reportTask==null && v._analysisRun?.Path=="A" && v._analyze.Text=="改为分析这局" &&
              v._report==b && v._combatPanel.ActiveRun=="A","switch action persists after A report finishes");
        FinishBattle("A",2,1);
        Check(v._combatPanel.ActiveRun=="A" && v._combatPanel.Start==0 && v._report==b &&
              v._resultsAB.ContainsKey(("A",2,1)) && v._analyze.Text=="改为分析这局",
              "offscreen A result is kept and its remaining comparisons keep ownership");
        FinishBattle("A",2,0);
        Check(v.CanStart && v._combatPanel.Jobs==2 && v._report==b && v._analyze.Text=="分析这局",
              "completing both A jobs never promotes the viewed B automatically");
        v.Analyze();Step();
        Check(v._combatPanel.ActiveRun=="B" && v._combatPanel.Start==0 && v._worker.Starts==1,
              "continuing B only schedules its missing comparison");
        int repaints=v.switches;
        v._selectedRun=0;v.Browse();
        Check(v._report==a && v.switches==repaints+1 && v._analysisRun?.Path=="B" &&
              v._resultsAB.ContainsKey(("A",2,1)) && v._resultsAB.ContainsKey(("A",2,0)) &&
              v._browseRead==null && v.RecordedFor("A")!=null,
              "A-B-A binds both A results immediately without an empty paint or second read");
        Step();
        Check(v._combatPanel.ActiveRun=="B" && v._queueRun=="B" && v._analyze.Text=="改为分析这局",
              "viewing complete A does not steal B's battle-only queue");
        FinishBattle("B",4,0);
        int scans=v._combatPanel.Scans;
        for(int n=0;n<4;n++){v._selectedRun=1;v.Browse();Step();v._selectedRun=0;v.Browse();Step();}
        Check(v.CanStart && v._combatPanel.Scans==scans && v._combatPanel.Jobs==3 && CombatWorker.Reads==1,
              "repeated warm switches start no scans and no workers");
        v.Analyze(true);
        Check(v._worker.Starts==2 && v._analysisRun?.Path=="A" && !v._resultsAB.ContainsKey(("A",2,1)) &&
              v._resultsAB.ContainsKey(("B",4,0)), "explicit reanalysis invalidates only A");
        v._overlay.Hide();v.TickReplayQueue();
        Check(v._resultsAB.Count==0 && v._inventories.Count==0,"closing the overlay releases session battle data");

        v=Setup();v._worker.Job.SetResult(a);v.CompletePending();Step();
        FakeWorker.Read=new();v._selectedRun=1;v.Browse();FakeWorker.Read.SetResult(null);v.CompletePending();Step();
        Check(v._worker.Starts==1 && v._analyze.Text=="改为分析这局" &&
              v._combatPanel.ActiveRun=="A","browsing unsaved B cannot preempt a battle-only task");
        v._combatPanel.Draining=true;v.Analyze();Step();
        Check(v._pendingAnalysis?.Path=="B" && v._worker.Starts==1 && v._worker.Stops==0 &&
              v._combatPanel.ActiveRun==null,"switch waits for battle-only cancellation");
        v.ReceiveCombat("A",2,1,hit,"");
        Check(!v._resultsAB.ContainsKey(("A",2,1)),"late reply after cancellation cannot leak");
        v._combatPanel.Draining=false;v.CompletePending();
        Check(v._analysisRun?.Path=="B" && v._worker.Starts==2 && v._pendingAnalysis==null,
              "start B after battle cleanup");
        v=Setup();v._worker.Preview=a;v.CompletePending();Step();
        v._saved["B"]=b;v._selectedRun=1;v.Browse();v._browseRead!.Wait();Step();
        v._combatPanel.Draining=true;v.Analyze();v._worker.Job.SetCanceled();v.CompletePending();
        Check(v._worker.Stops==1 && v._analysisRun?.Path=="A" && v._pendingAnalysis?.Path=="B",
              "report cancellation alone does not transfer ownership");
        v._combatPanel.Draining=false;v.CompletePending();Step();
        Check(v._analysisRun?.Path=="B" && v._combatPanel.ActiveRun=="B" && v._worker.Starts==1,
              "confirmed switch to saved B preserves its report and starts missing work");
    }
    static void TestRange() {
        var rows = Enumerable.Range(1, 61).Select(i => new RunChoice {
            Path = i.ToString(), Character = i%2==0 ? "SILENT" : "IRONCLAD",
            Outcome = i%3==0 ? "lost" : i%3==1 ? "won" : "abandoned"
        }).ToList();
        RunIndex Index(int n) => new() { Runs = rows.Take(n==0 ? rows.Count : n).ToList(), LoadedLimit = n };
        var v = new ViewTests();
        v.Refresh();
        Check(v._worker.Limits.SequenceEqual(new[]{50}), "first open requests 50");
        v.ChangeRunLimit(0);
        v._worker.ListJob.SetResult(Index(50)); v.CompletePending();
        Check(v._worker.Limits.SequenceEqual(new[]{50,0}), "widen during initial load automatically follows up");
        v._saved["1"] = new Report{Title="cached"};
        v._selectedRun = 0; v.Browse();
        Check(v._report?.Title=="cached", "previous list remains clickable during expansion");
        v._worker.ListJob.SetResult(Index(0)); v.CompletePending();
        Check(v._visibleRuns[50].Path=="51" && v._reviewedRun=="1", "51st run appears without closing or losing selection");
        v.StartAnalysis(rows[50], false);
        v._filters.Outcome="won"; v.ChangeRunLimit(20);
        Check(v._visibleRuns.SequenceEqual(rows.Take(20).Where(r=>r.Outcome=="won")) &&
            v._worker.Limits.Count==2, "limit before filters and reuse wider index");
        v._filters.Characters.Add("SILENT"); v.ChangeRunLimit(50);
        Check(v._visibleRuns.SequenceEqual(rows.Take(50).Where(r=>r.Outcome=="won" && r.Character=="SILENT")),
            "role and outcome cannot pull in an older run");
        v._filters.ClearSelection(); v.ApplyRunFilters();
        Check(v._filters.RunLimit==50 && v._visibleRuns.SequenceEqual(rows.Take(50)), "clear filters retains range");
        v.Refresh(); v.ChangeRunLimit(20);
        v._worker.ListJob.SetResult(Index(50)); v.CompletePending();
        Check(v._visibleRuns.Count==20 && v._analysisRun?.Path=="51" && v._worker.Stops==0 &&
            v._worker.Starts==1, "late wider response cannot widen selection or cancel an analysis");
        v._index=Index(0); v.Refresh(); v.ChangeRunLimit(0);
        v._worker.ListJob.SetResult(Index(20)); v.CompletePending();
        Check(v._visibleRuns.Count==61 && v._listTask==null, "late narrow response cannot hide cached older runs");
        v.ChangeRunLimit(20);
        var f=Path.Combine(Environment.GetCommandLineArgs()[1],"range.json");
        v._filters.Save(f);
        Check(RunFilters.Load(f).RunLimit==20,"range persists");
        File.WriteAllText(f, """{"Outcome":"won"}""");
        Check(RunFilters.Load(f) is {RunLimit:50,Outcome:"won"},"existing filters migrate to 50");
        File.WriteAllText(f, """{"Outcome":"won","RunLimit":-1}""");
        Check(RunFilters.Load(f) is {RunLimit:50,Outcome:"won"},"invalid range safely defaults");
    }
    public static void Run() {
        TestRange();
        TestRunOwnership();
        TestAiow();
        TestReportQueue();
        TestReportIndex();
        TestRatingStatus();
        TestPreviewAchievements();
        var v = Setup();
        Check(v.RecommendationProgress()=="正在计算推荐…", "first analysis computes recommendations");
        v._deepAnalysis=true;
        Check(v.RecommendationProgress()==null, "deep choice analysis does not compute combat recommendations");
        v._deepAnalysis=false;
        v.Browse();
        Check(v._readTask is null && v._worker.Starts == 1 && v._mainStatus.Text == "正在分析这局…",
            "double-clicking an active run does not reopen it before its first preview");
        v._tab=Tab.Battles;
        var b = new Report { Title = "B saved" };
        v._saved["B"] = b;
        v._selectedRun = 1; v.Browse();
        Check(v._tab==Tab.Battles,"browse from battle timeline preserves battle tab");
        Check(v._report == b && v._worker.Stops == 0 && v._worker.Starts == 1, "browse cached B while A continues");
        Check(v.RecommendationProgress()==null, "A cannot mark cached B as computing");
        var partial = new Report { Title = "A partial" };
        v._worker.Preview = partial; v.CompletePending();
        Check(v._report == b, "A preview cannot replace B");
        v._selectedRun = 0; v.Browse();
        Check(v._report == partial, "return to latest A preview");
        v._selectedRun = 1; v.Browse();
        var done = new Report { Title = "A finished" };
        v._worker.Job.SetResult(done); v.CompletePending();
        Check(v._report == b && v._saved["A"] == done, "A final result saved without replacing B");

        var floors = new Report { FloorPreview=true, Points = new() {
            new Position { Id="floor/7", ReviewKind="floor", Floor=7, Pwin=.91 }
        } };
        v = Setup();
        v._worker.Preview=floors; v.CompletePending();
        Check(v.FloorOverview==floors && v._report==null && !v._queueDirty && v._saved.Count==0 &&
            v._mainStatus.Text.Contains("楼层概览") && !v._mainStatus.Text.Contains("决策记录"),
            "early floors are interactive without a score, battle queue or saved report");
        v._saved["B"]=b; v._selectedRun=1; v.Browse();
        Check(v.FloorOverview==null && v._report==b,"hide active overview while viewing a saved run");
        v._selectedRun=0; v.Browse();
        Check(v.FloorOverview==floors && v._report==null,"return to live floor preview");
        v._positionId="floor/7";
        v._worker.Preview=partial; v.CompletePending();
        Check(v.FloorOverview==null && v._report==partial && v._queueDirty && v._positionId=="floor/7",
            "keep selection for handoff to verified actions");
        var mapped = new Report { Points = new() {
            new Position { Floor=2, Id="fight", ReviewLabel="战斗" },
            new Position { Floor=7, Id="anchor" },
            new Position { Floor=7, Id="shop", ReviewLabel="商店" },
            new Position { Floor=7, Id="route", ReviewLabel="路线" },
            new Position { Floor=8, Id="map" }
        } };
        Check(mapped.ResolveFloor("floor/7")=="shop" && mapped.ResolveFloor("floor/8")=="map" &&
              mapped.ResolveFloor("floor/9")=="shop" && mapped.ResolveFloor("fight")=="fight" &&
              mapped.ResolveFloor(null)==null, "map overview selection and scroll to a visible operation or chart anchor");
        foreach (bool cancel in new[]{false,true}) {
            v=Setup(); v._worker.Preview=floors; v.CompletePending();
            v._positionId="floor/7";
            if(cancel)v._worker.Job.SetCanceled();else v._worker.Job.SetException(new Exception("no recording"));
            v.CompletePending();
            Check(v._report==null && v._positionId==null && v.FloorOverview==null && v._saved.Count==0 &&
                !v._mainStatus.Text.Contains("楼层概览"),"retire temporary floors on stop or failure "+cancel);
        }

        foreach (var tab in new[] { Tab.Battles, Tab.Rating, Tab.Curve }) {
            v = Setup();
            v._worker.Preview = floors; v.CompletePending();
            v._saved["B"] = b; v._selectedRun = 1; v.Browse();
            v.Switch(tab, "B-selection");
            int before = v.switches;
            v._selectedRun = 0; v.Browse();
            Check(v._tab == tab && v._run == "A" && v._positionId == null &&
                  v.switches == before + 1 && v.FloorOverview == floors && v._report == null,
                  $"{tab} drops the previous run immediately on return to a floor preview");
            v._positionId = "floor/7";
            v._worker.Preview = floors; v.CompletePending();
            Check(v._positionId == "floor/7" && v.switches == before + (tab == Tab.Curve ? 2 : 1),
                  $"{tab} preserves the selected floor and only refreshes the curve for new estimates");
        }

        v = Setup();
        v.Switch(Tab.Battles);
        v._worker.Preview = partial; v.CompletePending();
        Check(v.switches == 2 && v._lab.Visible, "first report renders the waiting battle view");
        var mounted = v.switches;
        v._dirty = v._queueDirty = false;
        var more = new Report { Title = "A next preview" };
        v._worker.Preview = more; v.CompletePending();
        Check(v._report == more && v._queueDirty && v._dirty && v.switches == mounted,
            "live preview queues a battle redraw without replacing open dropdowns");
        v._dirty = v._queueDirty = false;
        v._worker.Job.SetResult(done); v.CompletePending();
        Check(v._report == done && v._saved["A"] == done && v._dirty && v._queueDirty && v.switches == mounted,
            "final report is saved immediately and uses the same deferred battle redraw");
        v._saved["B"] = b; v._selectedRun = 1; v.Browse();
        Check(v._report == b && v._run == "B" && v.switches > mounted, "changing runs still replaces the battle view");

        foreach (var tab in new[] { Tab.Curve, Tab.Rating }) {
            v = Setup();
            v._tab = tab;
            v._worker.Preview = partial; v.CompletePending();
            v._worker.Preview = more; v.CompletePending();
            Check(v.switches == 2 && v._report == more, $"{tab} still refreshes on each preview");
        }

        v = Setup(); FakeWorker.Read = new();
        v._selectedRun = 1; v.Browse();
        var stale = FakeWorker.Read;
        FakeWorker.Read = new(); v._selectedRun = 2; v.Browse();
        stale.SetResult(b); v.CompletePending();
        Check(v._report is null && v._reviewedRun == "C", "late B disk read cannot replace C");
        FakeWorker.Read.SetResult(null); v.CompletePending();
        Check(v._mainStatus.Text.Contains("没有分析结果") && v._worker.Starts == 1 && !v._analyze.Disabled,
            "uncached C stays idle with explicit switch button");
        Check(v.RecommendationProgress()==null, "browsing does not queue C");
        v.Analyze();
        Check(v.RecommendationProgress()=="等待计算…" && v._mainStatus.Text=="等待计算…", "C is now queued");
        Check(v._worker.Stops == 1 && v._worker.Starts == 1, "switch waits for old analysis cleanup");
        v._saved["B"] = b; v._selectedRun = 1; v.Browse();
        v._worker.Job.SetCanceled(); v.CompletePending();
        Check(v._worker.Starts == 2 && v._analysisRun?.Path == "C" && v._report == b,
            "queued C starts after stop while B stays visible");

        v = Setup(); v._selectedRun = 1; v.Analyze();
        v._worker.Job.SetException(new Exception("cleanup failed")); v.CompletePending();
        Check(v._worker.Starts == 1 && v._analysisBlocked && v._backgroundStatus.Text.Contains("未开始"),
            "failed shutdown blocks queued and manual analysis");
        Check(v.RecommendationProgress()==null && !v._mainStatus.Text.Contains("等待"), "discarded job loses waiting label");

        v = Setup();
        v._worker.Preview = partial; v.CompletePending();
        v._dirty = false;
        v._worker.Job.SetCanceled(); v.CompletePending();
        Check(v._dirty && v.RecommendationProgress()=="分析已停止", "cancellation retires the progress label");
        v.Analyze(true);
        Check(v.RecommendationProgress()=="正在计算推荐…", "retry clears stopped status");
        v._dirty = false;
        v._worker.Job.SetException(new Exception("model unavailable")); v.CompletePending();
        Check(v._dirty && v.RecommendationProgress()=="计算失败，请重试" &&
            v._backgroundStatus.Text.Contains("model unavailable") && v._diagnose.Visible,
            "failed analysis retains detail and offers diagnostics");
        v.Analyze(true);
        Check(v.RecommendationProgress()=="正在计算推荐…", "retry clears failure");
        v._worker.Job.SetResult(done); v.CompletePending();
        Check(v._report==done && v.RecommendationProgress()==null, "final result replaces progress in place");

        v = Setup(); FakeWorker.Read = new(); v._selectedRun = 0; v.Browse();
        v._worker.Preview = partial; v.CompletePending();
        FakeWorker.Read.SetResult(new Report { Title = "old saved A" }); v.CompletePending();
        Check(v._report == partial, "live preview wins over late disk cache");

        v = Setup();
        v._filters.Characters.Add("IRONCLAD");
        v.ApplyRunFilters();
        Check(v.SelectedRun?.Path=="B" && v._reviewedRun==null && v._worker.Starts==1 && v._worker.Stops==0,
            "filtering A leaves A running without opening the new first match");
        v._saved["B"]=b;
        v.Browse();
        v._worker.Job.SetResult(done); v.CompletePending();
        Check(v._report==b && v._reviewedRun=="B" && v._saved["A"]==done,"filtered row uses correct path on completion");
        v._filters.Characters.Add("SILENT"); v.ApplyRunFilters();
        Check(v._selectedRun==1 && v.SelectedRun?.Path=="B" && v._report==b, "multi-select reindexes by path");
        v._pageStart = 2; v.UpdateActions(); v.Analyze(true);
        Check(v._analyze.Disabled && v._reanalyze.Disabled && v._worker.Starts==1 && v._report==b,
            "paging away keeps the report but cannot run actions on a hidden selection");
        v._filters.Outcome="abandoned"; v.ApplyRunFilters();
        Check(v._visibleRuns.Single().Path=="C" && v._report==null,"abandoned is distinct from loss");
        FakeWorker.Read=new(); v.Browse();
        v._filters.Characters.Remove("SILENT"); v.ApplyRunFilters();
        FakeWorker.Read.SetResult(null); v.CompletePending();
        Check(v.SelectedRun==null && v._readTask==null && v._analyze.Disabled && v._reanalyze.Disabled
            && v._worker.Starts==1, "empty result detaches hidden read and never starts analysis");
        v._filters = new(); v.ApplyRunFilters();
        Check(v._visibleRuns.Count==3 && v.SelectedRun?.Path=="A","clearing filters restores full list");
        v._filters.Outcome="abandoned"; v.ApplyRunFilters();
        v._filters=new(); v.ApplyRunFilters();
        Check(v.SelectedRun?.Path=="A", "clearing returns to the newest run if no report was opened");
        TestProfiles();
    }
    static void TestProfiles() {
        var root=Path.Combine("steam","123","modded");
        var one=new RunProfile(1,root);
        var two=new RunProfile(2,root);
        RunChoice Row(string group, string profile, string file="a.run") =>
            new() {Path=Path.Combine(group,profile,"saves","history",file)};
        var records=new List<RunChoice>{Row(root,"profile1"),Row(root,"profile2"),Row(root,"profile10"),
            Row(Path.Combine("steam","123"),"profile1"),Row(Path.Combine("steam","456","modded"),"profile1"),
            new() {Path="unscoped.run"}};
        var f=new RunFilters {Profile=RunFilters.Current};
        Check(f.Match(records,one).Single()==records[0] && f.Match(records,two).Single()==records[1],
            "follow actual slot, account and modded namespace");
        Check(f.Match(records,default).Count==0,"unknown active profile never widens scope");
        f.Profile=1;
        Check(f.Match(records,two).Single()==records[0],"fixed profile survives a profile change");
        Check(one.Label(records[0].Path)=="档案 1" && one.Label(records[3].Path)=="原版档案 1" &&
            one.Label(records[5].Path)=="档案未知","profile labels are explicit");
        f.Characters.UnionWith(new[]{"SILENT","EXTRA"}); f.Outcome="won";
        var file=Path.Combine(Environment.GetCommandLineArgs()[1],"test-filters.json");
        f.Save(file);
        var saved=RunFilters.Load(file);
        Check(saved.Characters.SetEquals(f.Characters) && saved.Profile==1 && saved.Outcome=="won","filter preferences round trip");
        File.WriteAllText(file, "{\"Profile\":99}");
        try {RunFilters.Load(file); throw new Exception("invalid preference accepted");}
        catch(InvalidDataException){Check(true,"reject invalid preference");}
    }
__VIEW__
}

class Program {
    static async Task Main(string[] args) {
        ViewTests.Run();
        DetailTests.Run();
        // In-game scheduling stays in recording order even if a benchmark set this variable.
        Environment.SetEnvironmentVariable("SPIRE_REVIEW_PRIORITY", "choices");
        using var worker = new ReviewWorker(args[0]);
        worker.ParallelFloors = true;
        var job = worker.Analyze("A", false);
        worker.ParallelFloors = false;
        bool refused = false;
        try { worker.Analyze("B", false); } catch (InvalidOperationException) { refused = true; }
        ViewTests.Check(refused, "real worker refuses overlapping analyses");
        for (int n = 0; n < 100 && worker.TakePreview() is null; n++) await Task.Delay(50);
        worker.Progress = "analysis";
        var listing = await worker.GetRuns(20).WaitAsync(TimeSpan.FromSeconds(10));
        ViewTests.Check(listing.LoadedLimit==20 && listing.Runs.Single().Path=="20" &&
            worker.Progress=="analysis", "list passes scope without overwriting analysis progress");
        worker.CancelAnalysis();
        try { await job.WaitAsync(TimeSpan.FromSeconds(10)); throw new Exception("expected cancellation"); }
        catch (OperationCanceledException) { }
        ViewTests.Check(File.Exists(Path.Combine(args[0], "bridge", "cleaned")), "worker cancellation waits for child cleanup");
        var result = await worker.Analyze("B", false).WaitAsync(TimeSpan.FromSeconds(10));
        ViewTests.Check(result.Title == "B", "real worker can start next analysis after cleanup");
        worker.ParallelFloors = true;
        var ai = await worker.Analyze("ai",false,aiow:true).WaitAsync(TimeSpan.FromSeconds(10));
        ViewTests.Check(ai.ReportEngine=="aiow" && ai.ReportModelHash.Length==64,
            "real worker sends AIow engine and runs a single report producer");

        var run = Path.Combine(args[0], "cache-test.run");
        File.WriteAllText(run, Guid.NewGuid().ToString());
        var hash = Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(run))).ToLowerInvariant();
        var cached = Path.Combine(args[0],
            "SpireReview", "reports", "battle-inventory", hash + ".json");
        Directory.CreateDirectory(Path.GetDirectoryName(cached)!);
        try {
            File.WriteAllText(cached, """{"cache_format":3,"room_replay_revision":17,"saved_at":"2026-12-10","title":"cached", "decisions":[{"pwin":0.5,"model":"test"}]}""");
            var read = await ReviewWorker.ReadSaved(run, 3, 17);
            ViewTests.Check(read?.Title == "cached" && read.FromCache, "read exact run cache independently");
            ViewTests.Check(await ReviewWorker.ReadSaved(run, 3, 18) is null, "reject outdated replay revision");
            ViewTests.Check(await ReviewWorker.ReadSaved(run, 4, 17) is null, "reject outdated cache format");
            var reports = Directory.GetParent(Path.GetDirectoryName(cached)!)!.FullName;
            foreach (var (bucket, format, original) in new[] {
                ("original", 12, true), ("original", 13, true), ("original", 17, true),
                ("battle-inventory", 22, false), ("legacy-0143", 22, false), ("journal-0150", 23, false),
                ("journal-0150/24", 24, false)
            })
            {
                var file = Path.Combine(reports, original ? "" : bucket, hash + ".json");
                Directory.CreateDirectory(Path.GetDirectoryName(file)!);
                File.WriteAllText(file, JsonSerializer.Serialize(new { cache_format=format, room_replay_revision=24,
                    saved_at="2026-12-10", decisions=new[]{new{pwin=.5,model="test"}} }));
                var stored = await ReviewWorker.ReadSaved(run, format, 0, bucket);
                ViewTests.Check(stored?.FromCache == true && stored.Original == original && stored.Legacy == (format < 23),
                    $"read {bucket} format {format}");
                if (format is 23 or 24)
                    ViewTests.Check((await ReviewWorker.ReadSaved(run, format, 24, bucket) != null) == (format == 24),
                        $"only reuse single-card weights when replay is available, format {format}");
            }
            var aiowPath=Path.Combine(reports,RunChoice.AiowBucket,hash+".json");
            Directory.CreateDirectory(Path.GetDirectoryName(aiowPath)!);
            foreach (var mode in new[] { "ok", "engine", "hash", "run", "mixed", "live" }) {
                var id=new string('b',64);
                File.WriteAllText(aiowPath,JsonSerializer.Serialize(new {
                    cache_format=24, analysis_engine="0.15.0", saved_at="date",
                    report_engine=mode=="engine"?"spirenet":"aiow", report_run_hash=mode=="run"?"wrong":hash,
                    report_model_hash=mode=="hash"?"bad":id,
                    decisions=new[]{new {pwin=.5,model=mode=="mixed"?"Net":"AIow 0.1.1",model_hash=id,live_result=mode=="live"}}
                }));
                var stored=await ReviewWorker.ReadSaved(run,24,0,RunChoice.AiowBucket,true);
                ViewTests.Check((stored!=null)==(mode=="ok") &&
                    (await ReviewWorker.ReadSaved(run,24,0,RunChoice.AiowBucket))==null &&
                    (await ReviewWorker.ReadSaved(run,24,0,"journal-0150/24",true))==null,
                    "AIow report validates run, hash, model and bucket "+mode);
            }
            ViewTests.Check((await ReviewWorker.ReadSaved(run,24,25,"journal-0150/24")) is { OldReplay:true },
                "single-card report can reopen read-only across replay revisions");
            ViewTests.Check(await ReviewWorker.ReadSaved(run, 22, 0, "../reports/legacy-0143") is null, "reject unknown cache folder");
            File.WriteAllText(cached, "broken json");
            ViewTests.Check(await ReviewWorker.ReadSaved(run, 3, 17) is null, "corrupt cache remains readable as missing");
        } finally { File.Delete(cached); }
    }
}
class DetailTests {
    // No background battle scan in this view-only harness.
    private IEnumerable<string>? ActualPotions(Position p) => p.Battle?.PotionsUsed;
    public static void Run() {
        CheckChoiceLoss();
        CheckRatings();
        CheckOutcomeLuck();
        CheckCampfireRatings();
        CheckComparisonRefresh();
        var opt = new JsonSerializerOptions { PropertyNameCaseInsensitive = true };
        var report = JsonSerializer.Deserialize<Report>("""{"character":"REGENT","decisions":[{"context":{"stars":3,"energy":0}},{"context":{"stars":0}},{"context":{}}]}""", opt)!;
        ViewTests.Check(report.Character=="REGENT" && report.Decisions[0].Context?.Stars==3 && report.Decisions[0].Context?.Energy==0,"independent resources");
        ViewTests.Check(report.Decisions[1].Context?.Stars==0 && report.Decisions[2].Context?.Stars is null,"zero and missing stars remain distinct");
    }

    static void CheckRatings() {
        static RunRating Rate(params Position[] points) => RunRating.Decisions(new Report { Points = points.ToList() });
        static Position ChoiceAt(double chosen, double other) => new Position {
            ReviewKind = "route", Pwin = chosen, ReviewBefore = .7,
            ChoiceResults = new() { new() { Played=true, Ai=true, Win=chosen }, new() { Win=other } }
        };
        var best = ChoiceAt(.6, .4);
        var close = ChoiceAt(.3, .302);
        var loss = ChoiceAt(.3, .332);
        var unknown = ChoiceAt(.6, .4);
        unknown.Pwin = null;
        var empty = Rate(close, unknown, new Position { ReviewKind="fight" });
        ViewTests.Check(empty.Total == 2 && empty.Count == 0 && empty.Score == null &&
            empty.Coverage("次").Contains("0.2") && empty.Coverage("次").Contains("估值未核实"), "zero valid decisions, tolerance inclusive");
        ViewTests.Check(Near(Rate(best, loss).Score, 62.5), "two decisions weight 100 and 50 in a 1:3 ratio");
        var options = Enumerable.Repeat(best, 10).Append(loss).Append(close).ToArray();
        var decisions = Rate(options);
        double expected = 100 - 50.0 * 21 / 121;
        ViewTests.Check(decisions.Count == 11 && Near(decisions.Score, expected) &&
            Near(Rate(options.Skip(1).ToArray()).Score, 100 - 50.0 * 19 / 100),
            "one 50-point decision among ten or eleven valid choices, no decile cutoff");
        var worse = ChoiceAt(.3, .362);
        var mixed = new Report { Points = [loss, best, worse] };
        // The three scores are 50, 100, 25. Compare against all nine ordered pairs.
        double[] scores = [50, 100, 25];
        double pairMean = (from x in scores from y in scores select Math.Min(x, y)).Average();
        ViewTests.Check(Near(RunRating.Decisions(mixed).Score, pairMean) &&
            Near(RunRating.Decisions(mixed, aiFirst:true).Score, pairMean) &&
            Near(Rate(worse, loss, best, best, worse, loss).Score, pairMean) &&
            Near(Rate(loss, loss, loss).Score, 50),
            "same rule for actual and AI choices, independent of order and duplicated distributions");
        var extreme = ChoiceAt(.3, .572);
        double WithMistakes(Position mistake, int times) =>
            Rate(Enumerable.Repeat(best, 60 - times).Concat(Enumerable.Repeat(mistake, times)).ToArray()).Score!.Value;
        double singleExtreme = WithMistakes(extreme, 1);
        ViewTests.Check(singleExtreme > 100 - 200.0/60 && singleExtreme < WithMistakes(worse, 1) &&
            WithMistakes(worse, 3) < singleExtreme && WithMistakes(worse, 6) < WithMistakes(worse, 3) &&
            Near(extreme.ChoiceLoss, .272),
            "one outlier has bounded influence, repeated mistakes accumulate, review loss stays raw");
        var nested = ChoiceAt(.6, .6);
        var played = nested.ChoiceResults[0];
        played.TargetCount = 2;
        played.Targets.Add(new Choice { Played = true, Win = .568, ReplaySamples = 4 });
        ViewTests.Check(Rate(nested).Pending == 0 && Rate(nested).Score == null,
            "missing AI pick is excluded without waiting for a batch");
        played.Targets.Add(new Choice { Ai = true, Win = .6, ReplaySamples = 4 });
        played.TargetComparison = "stable";
        played.TargetLoss = .032;
        var deep = Rate(nested);
        ViewTests.Check(deep.Total == 1 && Math.Abs(deep.Score!.Value - 50) < 1e-9, "one decision includes target spread and target loss");
        played.Conditional = true;
        played.Targets[0].Win = .4;
        played.Targets[1].Win = .401;
        played.TargetLoss = .001;
        ViewTests.Check(Rate(nested).Score == null, "conditional targets compare only with each other");

        var pick = new Choice { Played=true, Ai=true, Win=.6, ReplaySamples=4, TargetCount=4,
            TargetComparison="uncompared", Targets=[new Choice { Played=true, Ai=true, Win=.6, ReplaySamples=4 }] };
        var menu = new Position { ReviewKind="choice", Pwin=.6, ReviewBefore=.7, Comparison="stable",
            ChoiceResults=[pick, new Choice { Win=.632, ReplaySamples=4 }] };
        var report = new Report { Points=[menu] };
        RunRating Compare(bool aiFirst=false) => RunRating.Decisions(report, aiFirst);
        ViewTests.Check(Compare().Pending==0 && Near(Compare().Score,50) && Near(Compare(true).Score,50),
            "a single shared card retains the operation loss without waiting");
        menu.ChoiceResults[1].Win=.6;
        ViewTests.Check(Compare().Count==0 && Compare().Pending==0,
            "one known card alone cannot create a spread");
        pick.Targets[0].Ai=false;
        pick.Targets.Add(new Choice { Ai=true, Win=.568, ReplaySamples=4 });
        pick.TargetComparison="stable";
        pick.TargetLoss=0;
        ViewTests.Check(menu.PartialTargets && Near(Compare().Score,100) && Near(Compare(true).Score,50),
            "actual card can be better than the AI pick before full expansion");
        pick.Targets.Add(new Choice { Win=.632, ReplaySamples=4 });
        pick.Win=.632;
        pick.TargetLoss=.032;
        ViewTests.Check(menu.PartialTargets && Near(Compare().Score,50) && Compare(true).Score < 50,
            "a third evaluated card sets the benchmark even while more cards are available");
        pick.Targets.Add(new Choice { Win=.664, ReplaySamples=4 });
        pick.Win=.664;
        pick.TargetLoss=.064;
        ViewTests.Check(!menu.PartialTargets && Near(Compare().Score,100*Math.Pow(2,-6.2/3)),
            "manual expansion uses the newly evaluated highest win rate");
        pick.TargetCount=5;
        pick.Targets[3].Win=null;
        ViewTests.Check(Compare().Score==null && Compare().Pending==0 && Compare(true).Score==null,
            "missing win rates are excluded without queuing another analysis");

        static Position Fight(int floor, double q=.4, int hp=10) => new Position {
            ReviewKind="fight", Floor=floor, Model="m", Hp=hp, Pwin=q, Kind=hp > 0 ? "REWARD" : "COMBAT",
            Battle=new Battle { Floor=floor, Actual=hp, ActualWin=q }
        };
        static JsonElement Replay(int floor, double player=.4, double ai=.3, int start=1,
                bool victory=false, int hp=10, int aiHp=10, string? modelHash=null) => JsonSerializer.SerializeToElement(new {
            modelHash,
            ok=true, mode="takeover", floor, model="m", fromTurn=start, maxTurns=0, modelEnded=true,
            playerWon=hp>0, modelWon=aiHp>0, playerFinalHp=hp, modelFinalHp=aiHp,
            postCombat=new {player, ai, victory, attempt="verified"}
        });
        var identified = Fight(1);
        identified.ModelHash = "first";
        ViewTests.Check(RunRating.Combat(new[] { identified }, f => (Replay(f, modelHash:"first"), null)).Count == 1 &&
            RunRating.Combat(new[] { identified }, f => (Replay(f, modelHash:"other"), null)).Count == 0 &&
            RunRating.Combat(new[] { identified }, f => (Replay(f), null)).Count == 0,
            "matching weights required even for identical model names");
        var fights = Enumerable.Range(1,11).Select(f => Fight(f)).ToArray();
        var combat = RunRating.Combat(fights, f => (Replay(f, ai:f==2 ? .432 : .4), null));
        ViewTests.Check(combat.Count == 11 && Math.Abs(combat.Score!.Value - (.8*1050/11 + .2*75)) < 1e-9,
            "combat converts each fight before weighting the lowest two of eleven");
        static double Single(double ai) =>
            RunRating.Combat(new[] { Fight(1) }, f => (Replay(f, ai:ai), null)).Score!.Value;
        ViewTests.Check(RunRating.CombatBaseline == 100 && Single(.4) == 100 &&
            Single(.398) == 100 && Single(.402) == 100, "AI baseline and both tolerance boundaries");
        ViewTests.Check(Math.Abs(Single(.368) - 150) < 1e-9 && Math.Abs(Single(.432) - 50) < 1e-9 &&
            Math.Abs(Single(.338) - 175) < 1e-9 && Math.Abs(Single(.462) - 25) < 1e-9,
            "advantages mirror deficits around 100 after tolerance");
        var ahead = RunRating.Combat(fights.Take(10), f => (Replay(f, ai:f==2 ? .368 : .4), null));
        ViewTests.Check(Math.Abs(ahead.Score!.Value - 104) < 1e-9,
            "one win and nine ties can take the whole run above the AI baseline");
        var allAhead = RunRating.Combat(fights, f => (Replay(f, ai:f==2 ? .368 : .338), null));
        ViewTests.Check(Math.Abs(allAhead.Score!.Value - (.8*1900/11 + .2*162.5)) < 1e-9,
            "lowest two are the smallest advantages when every fight beats AI");
        var death = Fight(8, 0, 0);
        var lost = RunRating.Combat(new[] { death }, f => (Replay(f, 0, 0, hp:0, aiHp:0), null));
        ViewTests.Check(lost.Score == null && lost.Coverage("场").Contains("均阵亡"), "both lost is excluded");
        ViewTests.Check(RunRating.Combat(new[] { death }, f => (Replay(f, 0, .032, hp:0), null)).Score == 50,
            "death with surviving AI counts");
        ViewTests.Check(RunRating.Combat(new[] { Fight(49,.999) }, f => (Replay(f, 1, 1, victory:true), null)).Score == 100,
            "verified final victory overrides legacy reward estimate");
        var soloWin = RunRating.Combat(new[] { Fight(49,.999) }, f => (Replay(f, 1, 0, victory:true, aiHp:0), null));
        ViewTests.Check(soloWin.Score is > 199.9 and < 200, "verified victory over a dead AI approaches 200");
        var missing = RunRating.Combat(fights, f => f switch {
            1 => (Replay(f, start:2), null), 2 => (Replay(f, .5), null), 3 => (Replay(2), null),
            4 => (default, "重放未核实"), 5 => (Replay(f, ai:1.2), null), _ => default
        });
        ViewTests.Check(missing.Score == null && missing.Total == 11 && missing.Pending == 6,
            "late, mismatched, failed or unverified takeover cannot inflate scores");

        static bool Near(double? a, double b) => a.HasValue && Math.Abs(a.Value - b) < 1e-9;
        static Position Step(string kind, int floor, double p, string id="") =>
            new() { Kind=kind, Floor=floor, Pwin=p, Id=id, Session="s", Model="m" };
        static Position Travel(int floor, double before, double reveal) {
            var map=Step("MAP",floor,before,"map"+floor);
            map.Verb="TRAVEL"; map.ActionAfterPwin=reveal;
            return map;
        }
        var map=Travel(7,.70,.51);
        var open=Step("COMBAT",8,.51,"start");
        var r=new Report {Decisions=[map,open], Points=[death]};
        death.ReviewSource=open.Id; death.Session=open.Session; death.ReviewBefore=open.Pwin;
        var result=Replay(8,0,0,hp:0,aiHp:0);
        RunRating Luck() => RunRating.Luck(r, _ => (result,null));
        ViewTests.Check(Near(Luck().Score,50-20/Math.Sqrt(4+.84*.84)),
            "confirmed double death counts for luck with loss capped at five points");
        var win=Fight(8);
        win.ReviewSource=open.Id; win.Session=open.Session; win.ReviewBefore=open.Pwin;
        r.Points=[win];
        result=Replay(8,ai:.49);
        var route=Step("MAP",7,.5);
        route.ReviewKind="route"; route.ReviewSource=map.Id;
        r.Points.Add(route);
        map.RouteOptions=[new Choice {Win=.7},new Choice {Played=true,Win=.5}];
        ViewTests.Check(Near(Luck().Score,50+4*.52/Math.Sqrt(5)),
            "battle luck starts at the chosen exit and ends at AI post-combat, excluding the player's fight");
        map.RouteOptions[0].Played=true;
        ViewTests.Check(Luck().Score==null,"ambiguous route rejected");
        map.RouteOptions[0].Played=false;
        route.Pwin=.52;
        ViewTests.Check(Luck().Score==null,"route point must agree with selected exit");
        route.Pwin=.5;
        open.CombatAttempt="wrong";
        ViewTests.Check(Luck().Score==null,"entry attempt mismatched");
        open.CombatAttempt="verified";
        result=Replay(8, start:2);
        ViewTests.Check(Luck().Score==null && Luck().Pending==0,"partial takeover cannot affect luck");
        result=default;
        ViewTests.Check(Luck().Score==null && Luck().Pending==1 && Luck().Total==1,
            "no AI outcome leaves luck pending without substituting player score or neutral");
        result=Replay(8,ai:.49);
        win.ReviewBefore=.62;
        ViewTests.Check(Luck().Score==null, "mismatched start frame cannot affect luck");
        var eventMap=Travel(1,.25,.26);
        var evt=Step("EVENT",2,.26);
        var shop=Step("CHOICE",3,.55); shop.ScreenKind="SHOP";
        var reward=Step("REWARD",4,.5);
        reward.Verb="CHOOSE_OPTION"; reward.ActionAfterPwin=.544;
        var offer=Step("CARDREWARD",4,.544);
        offer.CardOptions=[new Choice{Label="a"},new Choice{Label="b"}];
        var relic=new Position{Observation="relic_counter"};
        var ancient=Step("EVENT",5,.1); ancient.Ancient=true;
        r=new Report {Decisions=[eventMap,relic,evt,Travel(2,.5,.55),shop,reward,offer,reward,offer,Travel(4,.5,.1),ancient]};
        var combined=RunRating.Luck(r, _=>throw new Exception("noncombat luck must not request replays"));
        ViewTests.Check(combined.Count==3 && combined.Total==3 &&
            Near(combined.Score,50+4*(.55+3+1.9)/Math.Sqrt(4+.75*.75+2)) &&
            Near(combined.LuckParts.Sum(x=>x.Points),combined.Score!.Value-50),
            "event, shop and first card offer use weighted baselines and ignore relic observations, ancient and reopen");
        r.Decisions=[reward,offer];
        reward.ActionAfterPwin=offer.Pwin=.525;
        ViewTests.Check(Near(Luck().Score,50), "first card reveal is neutral at +2.5 points from 50 percent");
        reward.ActionAfterPwin=offer.Pwin=.544;
        r.Decisions=[Travel(2,.5,.52),Step("SHOP",3,.52)];
        ViewTests.Check(Near(Luck().Score,50), "shop entry is neutral at +2 points from 50 percent");
        r.Decisions=[Travel(2,.25,.265),Step("SHOP",3,.265)];
        ViewTests.Check(Near(Luck().Score,50), "shop entry baseline scales with the prior win probability");
        offer.CardOptions.Reverse();
        var changed=Step("CARDREWARD",4,.544);
        changed.CardOptions=[new Choice{Label="a"},new Choice{Label="b"}];
        r.Decisions=[reward,offer,reward,changed];
        ViewTests.Check(Luck().Count==2, "changed ordered offer is a new reveal");
        r.Decisions=[evt,offer,reward,offer];
        ViewTests.Check(Luck().Total==1 && Luck().Count==0, "a reopened offer cannot replace a missing initial reveal");
        r.Decisions=[offer,reward,offer];
        ViewTests.Check(Luck().Total==1 && Luck().Count==0, "a recording starting inside an offer cannot count its reopening");
        r.Decisions=[reward,offer];
        offer.CardOptions=null;
        ViewTests.Check(Luck().Total==1 && Luck().Count==0, "missing card identities cannot be used to infer a new offer");
        r.Decisions=[eventMap,evt];
        eventMap.Session="other";
        ViewTests.Check(Luck().Score==null, "cross-session reveal rejected");
        eventMap.Session="s"; evt.Model="other";
        ViewTests.Check(Luck().Score==null, "cross-model reveal rejected");
        evt.Model="m"; eventMap.ActionAfterPwin=.27;
        ViewTests.Check(Luck().Score==null, "unlinked estimates rejected");
        foreach(double after in new[] {0.0,1.0}) {
            r.Decisions=Enumerable.Range(0,40).SelectMany(i=>new[]{Travel(i,.5,after),Step("EVENT",i+1,after)}).ToList();
            ViewTests.Check(Luck().Score==100*after, "luck stays inside the score ring at "+after);
        }

        var chosenRoute = ChoiceAt(.6, .2);
        chosenRoute.ChoiceResults[0].Ai = false;
        chosenRoute.ChoiceResults[1].Ai = true;
        var comebackRun = new Report { Result="通关", Points=[chosenRoute, new Position { Pwin=.32 }] };
        var player = RunRating.Decisions(comebackRun);
        var ai = RunRating.Decisions(comebackRun, aiFirst:true);
        var tied = RunRating.Combat(fights, f => (Replay(f, ai:.4), null));
        r.Decisions = [Travel(1,1,.8),Step("EVENT",2,.8),Travel(2,1,.8),Step("EVENT",3,.8)];
        var threshold = Luck();
        ViewTests.Check(RunRating.Earned(comebackRun,player,player,tied,threshold)==RunAchievements.None,
            "a win at a minimum of 32 percent with an unplayed 20 percent alternative gives no comeback");
        comebackRun.Points.Add(new Position { Pwin=.30 });
        ViewTests.Check(threshold.Score==30 && RunRating.Earned(comebackRun,player,player,tied,threshold)==RunAchievements.None,
            "ties, exactly 30 luck and exactly 30 percent win probability give no award");
        ViewTests.Check(RunRating.Earned(comebackRun,player,ai,tied,threshold)==RunAchievements.Decisions,
            "winning a decision comparison uses the AI first choice");
        ViewTests.Check(RunRating.Earned(comebackRun,player,empty,ahead,empty)==RunAchievements.Combat,
            "combat above 100 earns its own award even without comparable decision or luck scores");
        comebackRun.Points.Add(new Position { Pwin=.2999 });
        ViewTests.Check(RunRating.Earned(comebackRun,player,player,tied,threshold)==RunAchievements.Comeback,
            "a win after dipping to 29.99 percent qualifies before display rounding");
        r.Decisions.AddRange([Travel(3,1,.8),Step("EVENT",4,.8)]);
        var unlucky = Luck();
        ViewTests.Check(unlucky.Score<30 && RunRating.Earned(comebackRun,player,ai,ahead,unlucky)==
            (RunAchievements.Decisions | RunAchievements.Combat | RunAchievements.BadLuck | RunAchievements.Comeback),
            "all four achievements can coexist");
        foreach (string resultText in new[]{"未通关","弃局",""}) {
            var notWon = new Report { Result=resultText, Points=comebackRun.Points };
            ViewTests.Check(RunRating.Earned(notWon,ai,player,combat,unlucky)==RunAchievements.BadLuck,
                "only a confirmed win qualifies for a comeback: "+resultText);
        }
        var noData = new Report { Result="通关", Points=[new(), new() { Pwin=-.1 }], Decisions=[death] };
        ViewTests.Check(RunRating.Earned(noData,empty,empty,empty,empty)==RunAchievements.None,
            "missing scores, invalid estimates and unrelated frames cannot earn achievements");
        var partial = ChoiceAt(.4,.6);
        partial.ChoiceResults[0].TargetCount=1;
        var available = Rate(best,partial);
        var fighting = RunRating.Combat(fights, f => f==1 ? (Replay(f),null) : default);
        r.Decisions.AddRange([Travel(7,.70,.51),open]);
        r.Points=[death];
        var rolling = RunRating.Luck(r, _=>default);
        ViewTests.Check(available.Count==1 && available.Pending==0 && fighting.Score>100 && rolling.Score<30 && rolling.Pending==1 &&
            RunRating.Earned(comebackRun,available,ai,fighting,rolling)==(RunAchievements.Decisions | RunAchievements.Comeback),
            "decision award uses verified choices while combat and luck still wait");
        ViewTests.Check(RunRating.Earned(comebackRun,player,Rate(partial),tied,threshold)==RunAchievements.Comeback,
            "an absent AI score cannot award a decision win");
    }

    static void CheckOutcomeLuck() {
        static Position Frame(int index, string kind, double p) => new() {
            Id="s:"+index, Session="s", Continuity="s", Serial=index, Floor=1, Model="m", Kind=kind, Pwin=p
        };
        var start=Frame(1,"EVENT",.8740637302398682);
        var menu=Frame(2,"CARDSELECT",.9104227423667908);
        var end=Frame(3,"EVENT",.8901705145835876);
        start.Ancient=true; start.Verb="CHOOSE_OPTION"; start.ChoiceStatus="completed"; start.ChoiceResult=end.Id;
        menu.Verb="SELECT_CARD"; menu.Top=[new(){Played=true},new()];
        var point=Frame(3,"EVENT",end.Pwin!.Value);
        point.ReviewKind="choice"; point.ReviewCategory="ancient"; point.ReviewBefore=start.Pwin;
        point.ReviewSource=start.Id; point.Comparison="uncertain";
        var pick=new Choice {Label="沉重石板", Played=true, Win=.865066658705473, ReplaySamples=32};
        point.ChoiceResults=[new(){Ai=true,Win=.8816854357719421,ReplaySamples=32},pick];
        var r=new Report{Points=[point], Decisions=[start,menu,end]};
        RunRating Luck() => RunRating.Luck(r,_=>throw new Exception("unnecessary combat lookup"));
        bool Match(double expected,double delta) {
            var value=Luck();
            double w=4*expected*(1-expected);
            double contribution=4*delta/Math.Sqrt(4+w*w);
            var part=value.LuckParts.Single(t=>t.Name=="随机结果");
            return value.Count==1 && value.Total==1 && part.Count==1 &&
                Math.Abs(contribution-part.Points)<1e-9 && Math.Abs(value.Score!.Value-50-contribution)<1e-9;
        }
        ViewTests.Check(Match(.865066658705473,2.51038558781146) && point.ChoiceLoss==null,
            "ancient reward uses the played mean even if ranking is uncertain, without inventing a decision loss");
        menu.Top.Reverse();
        ViewTests.Check(Luck().Count==0 && Luck().Score==null,"different follow-up cannot become random luck");
        menu.Top.Clear();
        ViewTests.Check(Luck().Score==null,"unverified continuation is not assumed to match");
        menu.Top=[new(){Played=true}]; menu.Kind="CARDREWARD";
        ViewTests.Check(Luck().Score==null,"outer reward cannot duplicate a separately revealed card offer");
        menu.Kind="BUNDLE"; menu.ChoiceStatus="completed";
        ViewTests.Check(Luck().Score==null,"nested decision excluded from parent settlement");
        r.Decisions=[start,end];
        point.Comparison="stable"; start.Ancient=false; point.ReviewCategory="event";
        pick.Win=.5; end.Pwin=point.Pwin=.95;
        ViewTests.Check(Match(.5,5),"positive settlement capped before scaling");
        end.Pwin=point.Pwin=.3;
        ViewTests.Check(Match(.5,-5),"negative settlement capped before scaling");
        end.Pwin=point.Pwin=.5;
        ViewTests.Check(Luck().Count==0 && Luck().Total==0 && Luck().Score==null,
            "deterministic choices do not add a neutral sample");
        end.Pwin=point.Pwin=.49;
        var map=new Position{Kind="MAP",Verb="TRAVEL",Session="s",Model="m",Pwin=start.Pwin,ActionAfterPwin=start.Pwin};
        r.Decisions.Insert(0,map);
        var both=Luck();
        ViewTests.Check(both.Count==2 && both.LuckParts.Single(t=>t.Name=="事件").Count==1 &&
            both.LuckParts.Single(t=>t.Name=="随机结果").Count==1, "event entry and its random settlement are distinct");
        r.Decisions.RemoveAt(0);
        r.Points.Add(point);
        ViewTests.Check(Luck().Count==0, "ambiguous duplicate source cannot score twice");
        r.Points.RemoveAt(1);
        point.ReplayStatus="重放失败";
        ViewTests.Check(Luck().Score==null,"failed replay rejected even with a displayed estimate");
        point.ReplayStatus=""; pick.ReplaySamples=1;
        ViewTests.Check(Luck().Score==null,"a single observed result is not a simulated mean");
        pick.ReplaySamples=32; point.ChoiceResults[0].Played=true;
        ViewTests.Check(Luck().Score==null,"ambiguous actual option rejected");
        point.ChoiceResults[0].Played=false; end.Model="other";
        ViewTests.Check(Luck().Score==null,"cross-model settlement rejected");
        end.Model="m"; end.Session="another";
        ViewTests.Check(Luck().Score==null,"cross-session settlement rejected");
        end.Session="s"; end.RoomReloaded=true;
        ViewTests.Check(Luck().Score==null,"reload cannot supply a random result");
        end.RoomReloaded=false; start.RoomReloaded=true;
        ViewTests.Check(Match(.5,-1),"a fully recorded choice after re-entering a room remains eligible");
        start.RoomReloaded=false; start.ChoiceResult="missing";
        ViewTests.Check(Luck().Score==null,"unmatched settlement rejected");
        start.ChoiceResult=end.Id; menu.Kind="CARDSELECT"; menu.ChoiceStatus=null;
        menu.Observation="relic_counter";
        r.Decisions=[start,menu,end];
        ViewTests.Check(Match(.5,-1),"a relic observation between choice and result is not an extra action");
        menu.Observation=null;
        r.Decisions=[start,end,end];
        ViewTests.Check(Luck().Score==null,"two frames with the same result id cannot identify one settlement");
        r.Decisions=[start,menu,end];
        menu.Top=[new(),new(){Played=true}];
        pick.TargetCount=3;
        pick.Targets=[new(){Played=true,Win=.48,ReplaySamples=32},new(){Ai=true,Win=.5,ReplaySamples=32}];
        ViewTests.Check(Match(.48,1),"transform uses actual target even when it differs from the AI and others are pending");
        var confirm=Frame(3,"CARDSELECT",.48);
        confirm.Verb="CONFIRM_SELECTION"; end.Serial=point.Serial=4;
        confirm.Id="s:confirm"; r.Decisions.Insert(2,confirm);
        ViewTests.Check(Match(.48,1),"forced target confirmation does not add a second choice");
        pick.Conditional=true; pick.Targets[1].Win=.53;
        ViewTests.Check(Match(.5,4),"conditional menu credits the AI-policy branch and the actual pick residual once");
        pick.Targets[1].Win=.57; end.Pwin=point.Pwin=.44;
        ViewTests.Check(Match(.5,3),"opposite conditional residuals cancel before applying the cap");
        pick.Targets[0].Win=null;
        ViewTests.Check(Luck().Score==null,"missing actual target estimate cannot fall back to parent");
    }

    static void CheckCampfireRatings() {
        static Report Camp() {
            var report = JsonSerializer.Deserialize<Report>("""
                {"decisions":[
                  {"id":"r1","serial":1,"decision_verb":"CHOOSE_OPTION","choice_status":"completed","choice_result":"r2"},
                  {"id":"r2","serial":2,"decision_verb":"CHOOSE_OPTION","choice_status":"completed","choice_result":"r5"},
                  {"id":"r5","serial":5,"decision_verb":"PROCEED"}],
                 "points":[
                  {"review_source":"r1","serial":2,"choice_results":[
                    {"played":true,"win":0.368,"replay_samples":4},
                    {"ai":true,"win":0.4,"replay_samples":4}]},
                  {"review_source":"r2","serial":5,"choice_results":[
                    {"played":true,"ai":true,"win":0.6,"replay_samples":4,
                     "target_count":2,"target_comparison":"stable","target_loss":0.032,"targets":[
                      {"played":true,"win":0.568,"replay_samples":4},{"ai":true,"win":0.6,"replay_samples":4}]},
                    {"win":0.8,"replay_samples":4}]}]}
                """, new JsonSerializerOptions { PropertyNameCaseInsensitive=true })!;
            foreach(var row in report.Decisions.Concat(report.Points)) {
                row.Kind="REST"; row.Floor=39; row.Session="s"; row.Continuity="c";
            }
            foreach(var p in report.Points) {
                p.ReviewKind="choice"; p.ReviewCategory="rest"; p.ReviewBefore=.45; p.Pwin=.55; p.Comparison="stable";
            }
            return report;
        }
        static bool Near(double? score, double expected) => score.HasValue && Math.Abs(score.Value-expected)<1e-9;
        var r = Camp();
        var rated = RunRating.Decisions(r);
        var ai = RunRating.Decisions(r, aiFirst:true);
        ViewTests.Check(rated.Total==2 && rated.Count==1 && Near(rated.Score,50) && rated.Coverage("次").Contains("顺序不计分"),
            "linked actions exclude order from both the loss and the denominator");
        ViewTests.Check(ai.Count==1 && Near(ai.Score,100) && Near(r.Points[1].ChoiceLoss,.232),
            "same campfire rule for AI, original review keeps both losses");
        r.Points[0].ChoiceResults[1].TargetCount=3;
        ViewTests.Check(RunRating.Decisions(r).Pending==0 && Near(RunRating.Decisions(r).Score,50),
            "unplayed campfire target does not trigger a rating expansion");
        var pick = r.Points[1].PlayedOperation!;
        pick.TargetCount=3;
        ViewTests.Check(RunRating.Decisions(r).Pending==0 && Near(RunRating.Decisions(r).Score,50) &&
            Near(RunRating.Decisions(r,aiFirst:true).Score,100),
            "linked campfire scores use the available cards without an expansion");
        pick.TargetCount=2;
        pick.Targets[0].Win=.598; pick.TargetLoss=.002;
        ViewTests.Check(RunRating.Decisions(r).Score==null && RunRating.Decisions(r,aiFirst:true).Count==0,
            "large outer spread cannot make a negligible target spread count");
        pick.Targets[0].Win=.568; pick.TargetLoss=.032; pick.TargetComparison="uncertain";
        ViewTests.Check(RunRating.Decisions(r).Score==null, "uncertain target cannot fall back to the operation loss");
        pick.TargetComparison="stable"; pick.TargetLoss=.02;
        ViewTests.Check(RunRating.Decisions(r).Score==null, "unverified target loss is not scored");
        pick.TargetComparison="conservative";
        ViewTests.Check(Near(RunRating.Decisions(r).Score,100*Math.Pow(2,-.6)) && RunRating.Decisions(r,aiFirst:true).Count==0,
            "conservative loss belongs only to the verified card");
        r = Camp();
        r.Points[1].ChoiceResults[0].Ai=false;
        r.Points[1].ChoiceResults[1].Ai=true;
        ViewTests.Check(RunRating.Decisions(r,aiFirst:true).Count==0 && Near(RunRating.Decisions(r).Score,50),
            "AI choosing a different action cannot inherit a hypothetical target");
        r = Camp();
        r.Decisions[2].Verb="CHOOSE_OPTION"; r.Decisions[2].ChoiceStatus="completed"; r.Decisions[2].ChoiceResult="r6";
        r.Decisions.Add(new Position {Id="r6",Kind="REST",Session="s",Continuity="c",Serial=6,Floor=39,Verb="PROCEED"});
        var last = Camp().Points[0]; last.ReviewSource="r5"; last.Serial=6;
        r.Points.Add(last);
        ViewTests.Check(RunRating.Decisions(r).Count==1 && Near(RunRating.Decisions(r).Score,50),
            "three consecutive actions still score one real target");
        r = Camp();
        r.Points.RemoveAt(1);
        ViewTests.Check(Near(RunRating.Decisions(r).Score,50) && Near(RunRating.Decisions(r,aiFirst:true).Score,100),
            "single recorded campfire choice keeps its operation loss");
        static bool Separate(Action<Report> change) {
            var report = Camp();
            change(report);
            return RunRating.Decisions(report).Count==2;
        }
        ViewTests.Check(Separate(q=>q.Decisions[1].ChoiceStatus="cancelled") && Separate(q=>q.Decisions[1].ChoiceStatus="incomplete")
            && Separate(q=>q.Decisions[1].Verb="PROCEED"), "preview, incomplete step and exit do not prove multiple campfire actions");
        ViewTests.Check(Separate(q=>q.Decisions[1].RoomReloaded=true) && Separate(q=>q.Decisions[1].Session="other")
            && Separate(q=>q.Decisions[1].Continuity="other") && Separate(q=>q.Decisions[1].Floor++),
            "no joining across reloads, sessions, paths or floors");
        ViewTests.Check(Separate(q=>q.Decisions[0].ChoiceResult=null) && Separate(q=>q.Decisions.Add(q.Decisions[1]))
            && Separate(q=>q.Points[0].Serial=5) && Separate(q=>q.Points[1].ReviewCategory="shop"),
            "missing, duplicate, mismatched or non-campfire evidence keeps the prior rule");
    }

    static void CheckComparisonRefresh() {
        var options = new JsonSerializerOptions { PropertyNameCaseInsensitive = true };
        var preview = JsonSerializer.Deserialize<Position>("""
            {"id":"6/rest","review_kind":"choice","review_category":"rest","review_source":"fire",
             "review_label":"睡觉","review_before":0.92,"pwin":0.9261,"preview_choices":[
               {"action":3,"label":"锻造","win":null},{"action":2,"label":"休息","played":true,"ai":true,"win":null}]}
            """, options)!;
        var early = ComparisonRows(preview).ToList();
        ViewTests.Check(preview.HasMenuPreview && early.Count==2 && early[0] is { Label:"休息", Played:true, Ai:true }
            && early[1].Label=="锻造" && early.All(r=>r.Win==null && r.Delta=="—" && !r.Peak),
            "preview labels mark actual and AI without predicted values or best option");
        var report = new Report { Points = new(){preview} };
        ViewTests.Check(preview.ChoiceResults.Count==0 && preview.ChoiceLoss==null &&
            !Position.OrderChoices(report.Points, ReviewOrder.Loss).Any() &&
            RunRating.Decisions(report).Count==0 && RunRating.Luck(report,_=>default).Total==0,
            "display-only choices cannot affect losses, ranking, decisions or luck");
        preview.ChoiceResults.AddRange(new[]{ new Choice{Label="休息",Played=true,Win=.9261},
            new Choice{Label="锻造",Win=.9132} });
        ViewTests.Check(!preview.HasMenuPreview && ComparisonRows(preview).First() is { Win:.9261, Peak:true },
            "computed values replace the menu as soon as this node completes");
        var pos = JsonSerializer.Deserialize<Position>("""
            {"id":"12/rest","review_kind":"choice","choice_results":[
             {"action":2,"label":"休息","played":true,"win":0.9517},
             {"action":3,"label":"锻造","win":0.8896,"targets":[{"label":"电击","ai":true}]}]}
            """, options)!;
        var state = new ComparisonState(pos.Id, pos.ChoiceResults[1].Action, -1, false, false);
        ViewTests.Check(ComparisonState.Resolve(pos, null).Expanded == null,
            "rest initially leaves the smith alternative closed");
        for (int n = 0; n < 7; n++) {
            pos = JsonSerializer.Deserialize<Position>(JsonSerializer.Serialize(pos))!;
            pos.ChoiceResults.Reverse();
            var opened = ComparisonState.Resolve(pos, state).Expanded;
            ViewTests.Check(opened?.Targets.Single().Label == "电击" && opened.Action == 3,
                "new preview preserves the smith alternative " + n);
        }
        var smith = pos.ChoiceResults.Single(c => c.Action == 3);
        pos.PlayedOperation!.Played = false;
        smith.Played = true;
        ViewTests.Check(ComparisonState.Resolve(pos, null).Expanded == smith &&
            ComparisonState.Resolve(pos, state with { Action = null }).Expanded == null,
            "explicit collapse remains distinct from default expansion");
        for (int n = 0; n < 10; n++) smith.Targets.Add(new Choice());
        var paging = state with { Page = 1, MoreOptions = true };
        var refreshed = ComparisonState.Resolve(pos, paging);
        ViewTests.Check(refreshed.Expanded == smith && refreshed.Page == 1 && refreshed.MoreOptions,
            "pagination and more options survive preview refreshes");
        var other = ComparisonState.Resolve(pos, paging with { Node = "16/rest" });
        ViewTests.Check(other.Page == -1 && !other.MoreOptions, "do not carry state to another node");
        pos.Initial = new Position { ChoiceResults = new() { new Choice { Action = 3,
            Targets = new() { new Choice { Label = "电击" } } } } };
        var initial = ComparisonState.Resolve(pos, paging with { UseInitial = true });
        ViewTests.Check(initial.UseInitial && initial.Expanded?.Targets.Count == 1 && initial.Page == -1,
            "initial comparison resolves fresh targets and clamps stale pages");
    }

    static void CheckChoiceLoss() {
        static Position ChoicePoint(string label, double before, double actual, double? other) => new() {
            ReviewKind = "choice", ReviewLabel = label, ReviewBefore = before, Pwin = actual,
            Comparison = "stable",
            ChoiceResults = new() { new() { Label = label, Win = actual, Played = true, ReplaySamples = 4 },
                                     new() { Label = "备选", Win = other, ReplaySamples = 4 } }
        };
        var rest = ChoicePoint("休息", .6609, .6329, .3112);
        var lethal = ChoicePoint("实选", .1267, .126, 0);
        lethal.Pwin = .1657;
        var alt = lethal.ChoiceResults[1];
        ViewTests.Check(ComparisonRows(lethal).Last().Label == "备选", "model zero is not a death");
        alt.DeathSamples = 4;
        ViewTests.Check(ComparisonRows(lethal).Last() is {Label:"备选（死亡）", Win:0, Delta:"-12.60"} &&
            ComparisonRows(lethal).First().Peak && lethal.ChoiceLoss == 0, "death is a comparable outcome");
        alt.DeathSamples = 2;
        alt.Win = .06;
        ViewTests.Check(ComparisonRows(lethal).Last().Label == "备选（2/4 次死亡）",
            "partial deaths keep the mean");
        var card = ChoicePoint("双重打击", .8277, .8305, .8455);
        var skip = ChoicePoint("跳过", .7666, .6933, .7486);
        var route = ChoicePoint("右路", .70, .67, .70);
        route.ReviewKind = "route";
        var tie = ChoicePoint("并列", .7, .6, .6);
        var fire = ChoicePoint("锻造", .9536, .9489, .9528);
        var smith = fire.ChoiceResults[0];
        smith.Win = .9511;
        smith.TargetCount = 8;
        smith.TargetComparison = "stable";
        smith.TargetLoss = .0022;
        smith.Targets.Add(new Choice { Label="防御", Win=.9511, Ai=true, ReplaySamples=4 });
        smith.Targets.Add(new Choice { Label="内核加速", Win=.9489, Played=true, ReplaySamples=4 });
        ViewTests.Check(Math.Abs(fire.OperationLoss!.Value-.0017)<1e-10 &&
            Math.Abs(fire.ChoiceLoss!.Value-.0039)<1e-10 && fire.PartialTargets &&
            Position.OrderChoices(new[]{fire},ReviewOrder.Loss).Count()==1,
            "operation and target gaps counted once on one point");
        ViewTests.Check(ComparisonSummary(fire).EndsWith("选择损失  0.39 个百分点\n操作 0.17　·　选牌 0.22") &&
            LossText(fire, fire.ChoiceLoss!.Value) == "0.39 个百分点",
            "partial card coverage keeps the measured loss without a suffix");
        ViewTests.Check(ComparisonRows(fire).Count()==2 && ComparisonRows(fire).Last().Peak &&
            !ComparisonRows(fire).First().Peak && TargetRows(smith).Last().Delta=="+0.22" &&
            !TargetRows(smith).Any(c => c.Peak) && ComparisonRows(fire).Last().Delta=="+0.17",
            "different baselines, partial targets have no diamond");
        var shopEntry = ChoicePoint("充电", .9091, .9087, .9101);
        shopEntry.ChoiceResults[0].Ai = true;
        var removal = new Choice { Label="移除卡牌", Win=.9016, TargetCount=2, TargetComparison="stable",
            Targets=new(){new Choice{Label="双重释放",Win=.9016,Ai=true,ReplaySamples=4},
                          new Choice{Label="打击",Win=.8991,ReplaySamples=4}} };
        shopEntry.ChoiceResults.Add(removal);
        var entryRows = ComparisonRows(shopEntry).ToList();
        ViewTests.Check(entryRows.Single(r=>r.Ai).Played && !entryRows.Single(r=>r.Peak).Ai &&
            !entryRows.Last().Ai && !TargetRows(removal).Any(t=>t.Ai) &&
            TargetRows(removal).First() is {Peak:true, Role:"备选", Label:"双重释放"},
            "a different shop operation keeps its card peak without showing a second recommendation");
        shopEntry.ChoiceResults[0].Ai = false;
        removal.Ai = true;
        ViewTests.Check(TargetRows(removal).Single(t=>t.Ai) is {Peak:true, Played:false, Label:"双重释放"},
            "the recommended operation can pass its marker to its unique preferred card");
        removal.Targets[1].Ai = true;
        ViewTests.Check(!TargetRows(removal).Any(t=>t.Ai), "ambiguous targets cannot take the operation marker");
        removal.Targets[1].Ai = false;
        removal.Played = removal.Targets[0].Played = true;
        removal.Targets[1].Win = .9016;
        ViewTests.Check(TargetRows(removal).First() is {Ai:true, Played:true, Peak:false, Role:"实选", Label:"双重释放"},
            "played policy target retains its role and a tie has no diamond");
        removal.Ai = false;
        removal.Played = removal.Targets[0].Played = false;
        shopEntry.ChoiceResults.Add(new Choice { Label="低胜率推荐", Win=.5, Ai=true });
        shopEntry.ChoiceResults.Add(new Choice { Label="其他", Win=.4 });
        shopEntry.Pwin = .85;
        var folded = ComparisonRows(shopEntry).ToList();
        ViewTests.Check(!folded.Single(r=>r.Actual).Ai && FoldedAlternatives(folded).Single().Label=="其他" &&
            folded.Single(r=>r.Ai).Label=="低胜率推荐", "keep a lower-ranked AI pick visible without marking outcomes");
        rest.ChoiceResults[0].Ai = true;
        ViewTests.Check(ComparisonRows(rest).First() is { Played:true, Ai:true, Peak:true },
            "played choice, policy and highest estimate can coincide");
        ViewTests.Check(!ComparisonRows(tie).Any(c => c.Peak) &&
            !ComparisonRows(ChoicePoint("近似",.8,.60611,.60612)).Any(c=>c.Peak),
            "ties and indistinguishable displayed rates get no unique mark");
        fire.Pwin = .86;
        ViewTests.Check(ComparisonRows(fire).Single(r=>r.Actual).Delta=="-8.89" &&
            Math.Abs(fire.ChoiceLoss!.Value-.0039)<1e-10, "random outcomes never inflate staged loss");
        smith.TargetLoss = .12;
        ViewTests.Check(fire.ChoiceLoss is null, "reject inflated target loss");
        smith.TargetComparison = "uncompared";
        smith.TargetLoss = null;
        smith.Targets.RemoveAt(1);
        smith.Targets[0].Played = true;
        ViewTests.Check(fire.ChoiceLoss == fire.OperationLoss && smith.VerifiedTargetLoss == 0 &&
            ComparisonSummary(fire).EndsWith("选择损失  0.17 个百分点\n操作 0.17　·　选牌 0.00") &&
            LossText(fire, fire.ChoiceLoss!.Value) == "0.17 个百分点" && smith.TargetLoss is null,
            "one evaluated card gives a zero card gap without overwriting the report");
        fire.ChoiceResults[1].Win = .9;
        ViewTests.Check(fire.ChoiceLoss == 0 && fire.PartialTargets &&
            ComparisonSummary(fire).EndsWith("选择损失  0.00 个百分点\n操作 0.00　·　选牌 0.00") &&
            !Position.OrderChoices(new[]{fire},ReviewOrder.Loss).Any(),
            "zero within one evaluated card stays out of the mistake ranking");
        smith.Targets[0].Ai = false;
        ViewTests.Check(fire.ChoiceLoss is null && ComparisonSummary(fire).Contains("暂无完整估值"),
            "missing AI pick cannot become a zero loss");
        smith.Targets[0].Ai = true;
        smith.Targets[0].ReplaySamples = 8;
        ViewTests.Check(fire.ChoiceLoss is null, "mismatched single-target samples stay invalid");
        smith.Targets[0].ReplaySamples = 4;
        smith.Targets[0].Win = .7;
        ViewTests.Check(fire.ChoiceLoss is null, "mismatched single-target estimate stays invalid");
        smith.Conditional = true;
        ViewTests.Check(fire.ChoiceLoss == 0, "a revealed menu compares only the evaluated cards in that branch");
        smith.Conditional = false;
        smith.Targets[0].Win = smith.Win;
        smith.Targets.Add(new Choice { Label="另一张牌", Win=.9509, ReplaySamples=4 });
        ViewTests.Check(fire.ChoiceLoss is null, "uncompared status must describe a single evaluated card");
        smith.TargetComparison = "uncertain";
        ViewTests.Check(fire.ChoiceLoss is null && ComparisonSummary(fire).Contains("选择损失  暂无法确定优劣"),
            "uncertain comparison cannot become a zero card gap");
        fire.ChoiceResults[1].Win = .9528;
        ViewTests.Check(fire.ChoiceLoss == fire.OperationLoss &&
            ComparisonSummary(fire).EndsWith("操作 0.17　·　选牌 暂无法确定优劣"),
            "retain proven operation loss when card comparison is uncertain");
        smith.Targets.RemoveAt(1);
        smith.TargetComparison = "uncompared";
        var shop = ChoicePoint("购买遗物", .93, .8288, .9481);
        shop.ChoiceResults.Add(new Choice {Label="删牌",Win=.91,TargetCount=21, ReplaySamples=4,
            Targets=new(){new Choice{Win=.91, Ai=true, ReplaySamples=4}}});
        ViewTests.Check(shop.PartialTargets && ComparisonSummary(shop).EndsWith("选择损失  11.93 个百分点") &&
            LossText(shop, shop.ChoiceLoss!.Value)=="11.93 个百分点",
            "unselected partial removal does not add a qualifier to purchase loss");
        fire.Initial = new Position { ChoiceResults = tie.ChoiceResults, Comparison = "stable" };
        ViewTests.Check(fire.InitialView().ChoiceLoss==0 && fire.ChoiceLoss>0,
            "looking at the initial comparison never resets ranking");
        var incomplete = ChoicePoint("部分估值", .82, .75, .79);
        incomplete.ChoiceResults.Add(new Choice { Label = "未完成" });
        var fight = ChoicePoint("战斗", .85, .4, .8);
        fight.ReviewKind = "fight";
        var shopExit = ChoicePoint("离开商店", .6, .4, .8);
        shopExit.ReviewKind = "shop";
        var rows = new[] { rest, card, skip, tie, incomplete, fight, route, shopExit };
        ViewTests.Check(rest.Change < 0 && rest.ChoiceLoss == 0 && tie.ChoiceLoss == 0,
            "best and tied choices have zero loss even after a drop");
        ViewTests.Check(card.Change > 0 && Math.Abs(card.ChoiceLoss!.Value - .015) < 1e-9,
            "a rising curve can still miss a better option");
        ViewTests.Check(incomplete.ChoiceLoss is null && fight.ChoiceLoss is null && shopExit.ChoiceLoss is null,
            "partial estimates, fights and shop summaries are unranked");
        ViewTests.Check(Position.OrderChoices(rows, ReviewOrder.Loss).SequenceEqual(new[] { skip, route, card }),
            "rank only positive gaps, in descending order, including routes");
        ViewTests.Check(Position.OrderChoices(rows, ReviewOrder.Change).First() == fight &&
            Position.OrderChoices(rows, ReviewOrder.Floor).SequenceEqual(rows),
            "change sorting and timeline retain non-choice points");
        var broken = ChoicePoint("实选不唯一", .6, .5, .7);
        broken.ChoiceResults[1].Played = true;
        ViewTests.Check(broken.ChoiceLoss is null, "duplicate actual choices have no loss estimate");
        broken.ChoiceResults.ForEach(option => option.Played = false);
        ViewTests.Check(broken.ChoiceLoss is null, "missing actual choice has no loss estimate");
        var random = JsonSerializer.Deserialize<Position>("""
            {"review_kind":"choice","review_label":"给他共生病毒","review_before":0.85296666,
             "pwin":0.80806762,"comparison":"stable","effects":["获得遗物「双截棍」","获得遗物「小血瓶」"],
             "choice_results":[{"label":"给他100金币","win":0.792882,"replay_samples":64},
               {"label":"给他共生病毒","played":true,"win":0.828217,"replay_samples":64},
               {"label":"给他能力药水","win":0.810266,"replay_samples":64}]}
            """, new JsonSerializerOptions { PropertyNameCaseInsensitive = true })!;
        var display = ComparisonRows(random).ToList();
        ViewTests.Check(ComparisonSummary(random) == "胜率变化  85.30% → 80.81%  ·  -4.49 个百分点\n选择损失  0.00 个百分点",
            "actual before and after rates share one line, loss starts a new line");
        var reward = ChoicePoint("跳过", .7332, .5905, .7825);
        reward.ChoiceResults[1].Label = "光束射线+";
        reward.ChoiceResults[1].GoldGain = 15;
        ViewTests.Check(ComparisonRows(reward).Select(item => item.Label).SequenceEqual(
            new[] {"跳过", "光束射线+（+15金）"}), "only a gold-earning alternative is annotated");
        reward.ChoiceResults[0].GoldGain = 15;
        ViewTests.Check(ComparisonRows(reward).First().Label == "跳过（+15金）",
            "gold annotations apply to played choices as well");
        shopExit.GoldBefore = 514;
        shopExit.GoldAfter = 225;
        ViewTests.Check(new DetailTests().ReviewDetails(shopExit).Contains("本次购物金币  514 → 225"),
            "shop summary describes whole-visit gold");
        ViewTests.Check(random.ChoiceLoss == 0 && ComparisonSummary(random).Contains("-4.49 个百分点") &&
            ComparisonSummary(random).Contains("选择损失  0.00 个百分点"),
            "lower realized win rate leaves the best expected choice at zero loss");
        ViewTests.Check(display.Count == 4 && display[0].Played && display[0].Win == .828217 &&
            display[1].Actual && display[1].Win == random.Pwin && display[1].Label.Contains("双截棍") &&
            display[1].Delta == "-2.01", "played expectation first and recorded outcome directly beneath");
        ViewTests.Check(display[2].Label == "给他能力药水" && display[2].Delta == "-1.80" &&
            display[3].Delta == "-3.53", "alternatives sorted by expected value with common baseline");
        ViewTests.Check(ComparisonRows(skip).Count() == 2 && ComparisonRows(route).Count() == 2,
            "identical results and routes have no extra outcome row");
        ViewTests.Check(!ComparisonSummary(skip).Contains("估计") && !ComparisonSummary(random).Contains("最高"),
            "no redundant verdict after choice loss");
        card.Pwin = .99;
        ViewTests.Check(Math.Abs(card.ChoiceLoss!.Value - .015) < 1e-9 && ComparisonRows(card).ElementAt(1).Actual,
            "a lucky outcome never reduces the loss");
        card.Comparison = "uncertain";
        ViewTests.Check(card.ChoiceLoss is null && !Position.OrderChoices(new[] {card}, ReviewOrder.Loss).Any()
            && ComparisonSummary(card).Contains("暂无法确定优劣"), "no ranking for ambiguous comparisons");
        var conservative = JsonSerializer.Deserialize<Position>("""
            {"review_kind":"choice","review_label":"A","review_before":0.87,"pwin":0.84,
             "comparison":"conservative","conservative_loss":0.0335,
             "choice_results":[{"label":"A","played":true,"win":0.84,"replay_samples":32},
               {"label":"B","win":0.875,"replay_samples":32},
               {"label":"C","win":0.874,"replay_samples":32}]}
            """, new JsonSerializerOptions { PropertyNameCaseInsensitive = true })!;
        ViewTests.Check(ComparisonSummary(conservative).Contains("3.35 个百分点（保守）") &&
            Position.OrderChoices(new[]{route, conservative, skip}, ReviewOrder.Loss)
                .SequenceEqual(new[]{skip, conservative, route}), "rank and show discounted loss only");
        conservative.ConservativeLoss = .04;
        ViewTests.Check(conservative.ChoiceLoss is null, "discounted loss cannot exceed observed gap");
        conservative.ConservativeLoss = null;
        ViewTests.Check(conservative.ChoiceLoss is null, "no fallback to mean for missing discount");
        random.ChoiceResults[0].ReplaySamples--;
        ViewTests.Check(random.ChoiceLoss is null, "mismatched sample counts are unrankable");
        random.ChoiceResults[0].ReplaySamples++;
        random.ReplayStatus = "未完成";
        ViewTests.Check(random.ChoiceLoss is null, "failed simulations cannot enter ranking");
        route.Pwin = .99;
        ViewTests.Check(route.ChoiceLoss is null, "route must use the constrained route result");
    }
__DETAILS__
}
__WORKER__
__MODELS__
'''.replace("__VIEW__", view).replace("__DETAILS__", details).replace("__WORKER__", worker).replace("__MODELS__", models)

def main():
    with tempfile.TemporaryDirectory(prefix="spire-switch-test-") as folder:
        root = Path(folder)
        (root / "Test.csproj").write_text('''<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup>
            <OutputType>Exe</OutputType><TargetFramework>net9.0</TargetFramework><Nullable>enable</Nullable>
            <NoWarn>CS0649;CS4014</NoWarn></PropertyGroup></Project>''')
        # Keep all file-backed checks under the temporary harness directory.
        isolated = harness.replace("System.Environment.GetFolderPath(\n                System.Environment.SpecialFolder.LocalApplicationData)",
                                   "System.Environment.GetCommandLineArgs()[1]")
        (root / "Program.cs").write_text(isolated, encoding="utf-8")
        diagnostics = (ROOT / "source/ReviewDiagnostics.cs").read_text(encoding="utf-8")
        (root / "ReviewDiagnostics.cs").write_text(diagnostics.replace("namespace SpireReviewInGame;", ""), encoding="utf-8")
        model_paths = (ROOT / "source/AdvisorModelPaths.cs").read_text(encoding="utf-8")
        (root / "AdvisorModelPaths.cs").write_text(model_paths.replace("namespace SpireReviewInGame;", ""), encoding="utf-8")
        (root / "bridge").mkdir()
        (root / "bridge/python.path").write_text(sys.executable)
        (root / "bridge/bridge.py").write_text('''
import argparse, json, os, time
from pathlib import Path
p = argparse.ArgumentParser()
p.add_argument('command')
for name in ('output', 'run', 'preview', 'priority', 'cancel', 'run-limit', 'engine'): p.add_argument('--' + name)
for name in ('progressive', 'floor-preview', 'desktop-replay', 'refresh'): p.add_argument('--' + name, action='store_true')
a = p.parse_args()
if a.command == 'list':
    print("list")
    Path(a.output).write_text(json.dumps({"runs":[{"path":a.run_limit}]}))
    raise SystemExit
assert a.floor_preview
assert os.environ["SPIRE_REVIEW_WORKERS"] == ("2" if a.run == "A" else "1")
assert os.environ["SPIRE_REVIEW_PRIORITY"] == "normal"
if a.run == 'ai':
    assert a.engine == 'aiow'
    Path(a.output).write_text(json.dumps({'report_engine':'aiow','report_model_hash':'b'*64,
        'analysis_engine':'0.15.0','cache_format':24}))
    raise SystemExit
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


if __name__ == "__main__":
    main()
