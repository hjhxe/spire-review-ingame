"""Run the production battle queue + process transport with tiny isolated workers, without Godot."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "source"
PANEL = (SOURCE / "CombatReviewPanel.cs").read_text(encoding="utf8")
PANEL = (PANEL[:PANEL.index("    internal static string FormatPlayerAction")]
         + PANEL[PANEL.index("    private static string GetStr(JsonElement"):])
PANEL = PANEL.replace("using MegaCrit.Sts2.Core.Models;", "")
QUEUE = (SOURCE / "BattleOverview.cs").read_text(encoding="utf8")
SETTINGS = (QUEUE[QUEUE.index("    private static string ParallelBattlePath"):QUEUE.index("    private bool _paused")]
            + QUEUE[QUEUE.index("    private void SetBattleParallel("):QUEUE.index("    // Older reports")])
QUEUE = QUEUE[QUEUE.index("    private bool TickBattleJobs"):QUEUE.index("    private enum SortBy")]
SESSION = (SOURCE / "ReviewSession.cs").read_text(encoding="utf8")
QUEUE += SESSION[SESSION.index("    private void StopBattleWork"):SESSION.index("    private void TickReplayQueue")]

WORKER = r'''
import sys, os, json, time
from pathlib import Path
flag = Path(sys.argv[sys.argv.index("--cancel")+1])
path = sys.argv[sys.argv.index("--run")+1]
aiow = "--engine" in sys.argv and sys.argv[sys.argv.index("--engine")+1] == "aiow"
pin = sys.argv[sys.argv.index("--model-hash")+1] if "--model-hash" in sys.argv else None
def respond(**items):
    print("@result " + json.dumps(items,ensure_ascii=False),flush=True)
def data(f,start):
    result = dict(ok=True,floor=f,mode="takeover" if start else "diff",fromTurn=start,maxTurns=0,
                  pid=os.getpid(),run=path,fromCache=True,label="中文结果")
    if aiow and f != 74 or not aiow and f == 75:
        result.update(engine="aiow",modelHash="verified-model",attempt="attempt",playerSteps=[dict(seq=1)],pin=pin)
    return result
for line in sys.stdin:
    msg=json.loads(line)
    if "floors" in msg:
        if path.startswith("dual-"):
            with Path("scans").open("a") as fp: print(path,file=fp)
        if path in ("takeovers-only","complete"):
            respond(hits=[data(f,s) for f in msg["floors"] for s in (1,0)
                          if s==1 or path=="complete"])
            continue
        respond(hits=[data(2,1),data(2,0)])
        continue
    f=msg["floor"]
    hold=Path("hold-"+str(f))
    if hold.exists() and not aiow:
        print("@progress holding "+str(f),flush=True)
        while hold.exists() and not flag.exists():
            time.sleep(0.01)
        if flag.exists():
            respond(cancelled=True)
            continue
    if path=="dual-exit" and f==3 and not Path("exited").exists():
        Path("exited").touch()
        sys.exit(3)
    if path=="dual-reject" and f==3:
        respond(error="校验失败")
        continue
    if f==70:
        print("@progress waiting",flush=True)
        for i in range(500):
            if flag.exists():break
            time.sleep(0.01)
        respond(cancelled=True)
    elif f==71:respond(error="校验失败")
    elif f==72:respond(**data(99,1))
    elif f==73:sys.exit(3)
    else:respond(**data(f,msg["start"]))
'''

HARNESS = r'''
internal class View
{
    private static class Time { public static ulong GetTicksMsec() => (ulong)Environment.TickCount64; }
    private sealed class Label
    {
        public string Text = "", TooltipText = "";
        public bool Visible = true;
        public void Hide() => Visible = false;
    }
    private sealed class Report { public bool Legacy = false; public int LastFloor = 4; }
    private record Battle(int Floor);
    private static Battle[] Battles(Report report) =>
        Enumerable.Range(2,report.LastFloor-1).Select(f=>new Battle(f)).ToArray();
    private static Dictionary<int,int> RecordedFloors(string path,CancellationToken token) =>
        new(){{2,2},{3,3},{4,4},{5,5},{6,6}};
    private readonly Label _autoInfo=new(), _overlay=new(), _pause=new();
    private readonly Label _notes=new();
    private static string ReviewHome => Path.Combine(Environment.CurrentDirectory,"settings");
    // SETTINGS
    private string? _reviewedRun="a", _queueRun, _run="a";
    private readonly string AiTakeover="replay";
    private readonly Report _report=new();
    private Report _analysisPreview => _report;
    private readonly Dictionary<string,Dictionary<int,int>> _inventories = new();
    private readonly Dictionary<string,string> _inventoryErrors = new();
    // This fixture explicitly selects the analysis owner, independent of the UI.
    private void TickReplayQueue(bool pauseOnReturn = false) =>
        TickBattleJobs(_reviewedRun!, _report, _report.Legacy, pauseOnReturn);
    private int _floor=4;
    private bool _dirty,_queueDirty,_paused,_cacheScanned,InLab=true;
    private readonly List<int> _diffRequested=new();
    private readonly Dictionary<(string path,int floor,int start),JsonElement> _resultsAB=new();
    private readonly Dictionary<(string path,int floor,int start),string> _errorsAB=new();
    private Dictionary<int,int>? _recorded;
    private int[] _jobs=Array.Empty<int>();
    private CancellationTokenSource? _scanCancel;
    private Task<Dictionary<int,int>>? _scan;
    private string _scanError="";
    private ulong _statusAt;
    private object? _reportTask=new(),_pendingAnalysis=null;
    private readonly CombatScheduler _combatPanel;
    private readonly List<(int,int)> received=new();
    public View(CombatScheduler panel)
    {
        _combatPanel=panel;
        panel.Finished+=(path,f,t,data,e)=>{
            received.Add((f,t));
            if(e.Length==0) _resultsAB[(path,f,t)]=data;
            else _errorsAB[(path,f,t)]=e;
            _dirty=_queueDirty=true;
        };
    }
    // QUEUE

    private static void Check(bool ok,string label)
    {
        if (!ok) throw new Exception(label);
        Console.WriteLine("ok "+label);
    }
    private async Task Until(Func<bool> done,bool queue=false)
    {
        var clock=Stopwatch.StartNew();
        while(!done()){
            if(clock.ElapsedMilliseconds>20000)throw new TimeoutException("harness "+_combatPanel.Progress);
            _combatPanel.Tick();
            if(queue)TickReplayQueue();
            await Task.Delay(10);
        }
    }
    private async Task Cases()
    {
        var panel=_combatPanel;
        await Until(()=>received.Count==5,queue:true);
        Check(received.SequenceEqual(new[]{(2,1),(2,0),(4,0),(4,1),(3,1)}),
            "batch hits then visible diff, visible replay and background replay");
        var first=_resultsAB[("a",4,1)];
        int pid=first.GetProperty("pid").GetInt32();
        Check(_resultsAB.Values.All(d=>d.GetProperty("pid").GetInt32()==pid && d.GetProperty("label").GetString()=="中文结果"),
            "one worker per report and UTF-8 responses");
        Check(panel.Running("a",3,0) && _autoInfo.Text.Contains("2/3") && _pause.Visible,
            "unopened comparison starts after takeovers and counts toward progress");
        TickReplayQueue(pauseOnReturn:true);
        await Until(()=>!panel.Busy,queue:true);
        Check(_paused && !_resultsAB.ContainsKey(("a",3,0)) && _pause.Visible,
            "return from practice pauses unfinished background comparisons");
        InLab=false;
        _paused=false;
        _queueDirty=true;
        TickReplayQueue();
        Check(panel.Running("a",3,0) && _reportTask!=null,
            "after replays, a queued diff starts off screen while the report is busy");
        await Until(()=>!panel.Busy);
        Check(_resultsAB.ContainsKey(("a",3,0)), "resuming a queued diff returns its result");

        panel.Request("a",71,1,true);
        await Until(()=>!panel.Busy);
        Check(_errorsAB[("a",71,1)].Contains("校验失败"),"baseline errors visible");
        panel.Request("a",5,2);
        await Until(()=>!panel.Busy);
        Check(_resultsAB[("a",5,2)].GetProperty("pid").GetInt32()==pid,"middle turn after error uses same worker");
        panel.Request("a",70,1,true);
        await Until(()=>panel.Progress=="waiting");
        panel.Request("a",6,3);
        Check(panel.Waiting("a",6,3) && !panel.Waiting("a",6,1) && !panel.Waiting("b",6,3)
            && !panel.Running("a",6,3), "waiting refers only to the requested run, floor and start");
        await Until(()=>!panel.Busy);
        Check(!panel.Waiting("a",6,3), "manual priority clears after dispatch");
        Check(_resultsAB.ContainsKey(("a",6,3)) && !received.Contains((70,1)), "manual preemption suppresses cancelled results");

        panel.Request("a",70,2);
        await Until(()=>panel.Progress=="waiting");
        panel.Stop();
        await Until(()=>!panel.Busy);
        Check(_errorsAB[("a",70,2)]=="分析已停止" && !panel.Running("a",70,2), "manual stop is distinct from failure");

        panel.Request("a",72,1);
        await Until(()=>!panel.Busy);
        Check(_errorsAB.ContainsKey(("a",72,1)), "wrong response rejected");
        panel.Request("a",73,1);
        await Until(()=>!panel.Busy);
        Check(_errorsAB.ContainsKey(("a",73,1)),"worker exit reported");
        panel.Request("a",7,1);
        await Until(()=>!panel.Busy);
        int recovered=_resultsAB[("a",7,1)].GetProperty("pid").GetInt32();
        Check(recovered!=pid,"worker restarted after exit");

        panel.Request("a",70,1,true);
        await Until(()=>panel.Progress=="waiting");
        Check(panel.Running("a") && !panel.Running("b"),"rating activity belongs to the running battle's run");
        panel.DropOtherRun("b");
        Check(panel.Busy && !panel.Running("a") && !panel.Running("b"),"stopping a battle does not mark either run active");
        await Until(()=>!panel.Busy);
        panel.Request("b",7,1);
        await Until(()=>!panel.Busy);
        var other=_resultsAB[("b",7,1)];
        Check(!received.Contains((70,1)) && other.GetProperty("run").GetString()=="b"
              && other.GetProperty("pid").GetInt32()!=recovered,"no stale reply on report switch");
        panel.DropOtherRun(null);
    }

    private async Task AiowCases()
    {
        using var aiowPanel = new CombatScheduler(Environment.GetCommandLineArgs()[1], Environment.GetCommandLineArgs()[2]);
        var view = new View(aiowPanel);
        var replies = new List<(int floor,int start,JsonElement data,string error)>();
        aiowPanel.AiowFinished += (_,floor,start,data,error)=>replies.Add((floor,start,data,error));
        File.WriteAllText("hold-8","1");
        aiowPanel.Request("run",8,1,automatic:true);
        await view.Until(()=>aiowPanel.Progress=="holding 8");
        aiowPanel.Request("run",8,1,aiow:true,modelHash:"verified-model");
        Check(aiowPanel.Waiting("run",8,1,true) && !aiowPanel.Waiting("run",8,1),
            "AIow cannot adopt an in-flight Net job on the same battle");
        await view.Until(()=>!aiowPanel.Busy);
        File.Delete("hold-8");
        Check(replies.Count==1 && replies[0].error=="" && view.received.Count==0,
            "AIow result is routed only to its own handler");
        Check(replies[0].data.GetProperty("pin").GetString()=="verified-model",
            "queued AIow request forwards the report model hash");
        int pid=replies[0].data.GetProperty("pid").GetInt32();
        aiowPanel.Request("run",8,0,aiow:true,modelHash:"verified-model");
        await view.Until(()=>!aiowPanel.Busy);
        Check(replies[1].data.GetProperty("pid").GetInt32()==pid && replies[1].start==0,
            "AIow takeover and independent turns reuse one AIow process");
        aiowPanel.Request("run",8,1,automatic:true);
        await view.Until(()=>!aiowPanel.Busy);
        Check(view._resultsAB[("run",8,1)].GetProperty("pid").GetInt32()!=pid && replies.Count==2,
            "resuming the Net queue starts a separate process");
        aiowPanel.Request("run",8,1,aiow:true,modelHash:"wrong");
        await view.Until(()=>!aiowPanel.Busy);
        Check(replies[^1].error.Length>0, "manual AIow reply rejects another report hash");
        foreach (var hash in new[] { "verified-model", "wrong" }) {
            using var reader=new CombatWorker(Environment.GetCommandLineArgs()[2],
                Environment.GetCommandLineArgs()[1],"run",true,hash);
            try {
                var answer=await reader.Send(0,-1,new[]{2},_=>{},CancellationToken.None);
                Check(hash=="verified-model" && answer.GetProperty("hits")[0].GetProperty("pin").GetString()==hash,
                      "offline cache scan forwards model hash");
            } catch(InvalidDataException) {
                Check(hash=="wrong", "offline cache scan rejects another model hash");
            }
        }
        aiowPanel.Request("run",74,1,aiow:true);
        await view.Until(()=>!aiowPanel.Busy);
        Check(replies[^1].error.Length>0 && view.received.Count==1, "reject unmarked AIow replies");
        aiowPanel.Request("run",75,1);
        await view.Until(()=>!aiowPanel.Busy);
        Check(view._errorsAB.ContainsKey(("run",75,1)), "reject AIow data in Net results");
        aiowPanel.Request("run",70,1,aiow:true);
        await view.Until(()=>aiowPanel.Progress=="waiting");
        aiowPanel.StopAiow();
        await view.Until(()=>!aiowPanel.Busy);
        Check(replies[^1].error==CombatReviewPanel.Stopped && !view._errorsAB.ContainsKey(("run",70,1)),
            "AIow cancellation does not leave a Net error");
    }

    private async Task QueueCases()
    {
        var panel=_combatPanel;
        received.Clear();
        _reviewedRun=_run="queued";
        InLab=true;
        _floor=4;
        TickReplayQueue(pauseOnReturn:true);
        InLab=false;
        _paused=false;
        _queueDirty=true;
        await Until(()=>received.Count>=3,queue:true);
        Check(received[2]==(4,0) && _reportTask!=null,
            "leaving the battle tab keeps the requested diff ahead of background replays");
        await Until(()=>received.Count==6,queue:true);
        Check(received.Skip(3).SequenceEqual(new[]{(3,1),(4,1),(3,0)}),
            "automatic replays then unopened comparisons continue after an early comparison");

        received.Clear();
        _reviewedRun=_run="busy";
        await Until(()=>panel.Running("busy",3,1),queue:true);
        InLab=true;
        TickReplayQueue();
        Check(panel.Running("busy",3,1),"opening a fight does not cancel an active replay");
        await Until(()=>received.Count==6,queue:true);
        Check(received.Skip(2).SequenceEqual(new[]{(3,1),(4,0),(4,1),(3,0)}),
            "the focused diff runs at the next free slot");

        received.Clear();
        _reviewedRun=_run="focus";
        _floor=3;
        TickReplayQueue(pauseOnReturn:true);
        _floor=4;
        _paused=false;
        await Until(()=>received.Count==6,queue:true);
        Check(received.Skip(2).SequenceEqual(new[]{(4,0),(4,1),(3,0),(3,1)}),
            "the visible fight stays ahead of an older comparison without dropping it");

        Select("automatic");
        InLab=false;
        await Until(()=>received.Count==6,queue:true);
        Check(received.SequenceEqual(new[]{(2,1),(2,0),(3,1),(4,1),(3,0),(4,0)}) && _diffRequested.Count==0,
            "without opening any battle, cached hits precede every missing T1 and every missing comparison");
        Check(!panel.Busy && !_pause.Visible && _autoInfo.Text.Contains("3/3"),
            "the queue finishes after all independent turns, without later takeovers");
        Select("takeovers-only");
        InLab=false;
        await Until(()=>received.Count==6,queue:true);
        Check(received.Skip(3).SequenceEqual(new[]{(2,0),(3,0),(4,0)}) && !panel.Busy,
            "a saved report with only T1 results fills all missing comparisons");
        Select("complete");
        InLab=false;
        await Until(()=>received.Count==6,queue:true);
        Check(!panel.Busy && !_pause.Visible && received.Distinct().Count()==6,
            "a fully cached report starts no simulation");
        LegacyWithReplays("legacy-unopened");
        InLab=false;
        _reportTask=null;
        await Until(()=>_recorded!=null,queue:true);
        Check(!panel.Busy && !_pause.Visible && DecisionFloors.Count==0,
            "unopened legacy battles stay on demand");
        _reportTask=new();
        LegacyWithReplays("legacy");
        TickReplayQueue();
        await Until(()=>_recorded!=null,queue:true);
        Check(!panel.Busy && _autoInfo.Text.Contains("等待整局分析"),
            "legacy reports keep their original scheduling");
        panel.DropOtherRun(null);
    }

    private void LegacyWithReplays(string path)
    {
        Select(path);
        _report.Legacy=true;
        foreach (var battle in Battles(_report))
            _resultsAB[(path,battle.Floor,1)] = JsonSerializer.SerializeToElement(new {ok=true});
    }

    private int Pid(int f,int t) => _resultsAB[(_run!,f,t)].GetProperty("pid").GetInt32();
    private void Select(string name)
    {
        received.Clear();
        _reviewedRun=_run=name;
        _floor=4;
        InLab=true;
    }
    private static void Hold(int f) => File.WriteAllText("hold-"+f,"");
    private static void Release(int f) => File.Delete("hold-"+f);

    private async Task DualCases()
    {
        var panel=_combatPanel;
        Check(!panel.Parallel && !File.Exists(ParallelBattlePath),"battle parallelism defaults off");
        _paused=true;
        SetBattleParallel(true);
        Check(_paused && panel.Parallel && File.Exists(ParallelBattlePath),"saved toggle does not resume a paused queue");
        Select("dual-priority");
        Hold(3); Hold(4);
        await Until(()=>panel.Progress.Contains("holding 4") && panel.Progress.Contains("holding 3"),queue:true);
        Check(panel.Running(_run,4,0) && panel.Running(_run,3,1) && received.Count==2 &&
            File.ReadAllLines("scans").Length==1,"one cache scan then two different live battles");
        Check(!panel.TrySchedule(_run!,4,1) && !panel.TrySchedule(_run!,3,1),"no duplicate work on busy floors");
        Release(4);
        await Until(()=>received.Count==4,queue:true);
        _floor=3;
        TickReplayQueue();
        Check(!panel.Running(_run,3,0) && panel.Running(_run,3,1),"an idle worker cannot duplicate a busy battle");
        Release(3);
        await Until(()=>received.Count==6,queue:true);
        Check(Pid(3,0)==Pid(3,1) && Pid(4,0)==Pid(4,1) && Pid(3,0)!=Pid(4,0) &&
            received.Distinct().Count()==6,"distinct processes keep both modes on their own worker");

        Select("dual-background");
        InLab=false;
        Hold(3); Hold(4);
        await Until(()=>panel.Running(_run,3,1) && panel.Running(_run,4,1),queue:true);
        Release(4);
        await Until(()=>received.Contains((4,0)),queue:true);
        Check(panel.Running(_run,3,1) && !received.Contains((3,0)) && Pid(4,0)==Pid(4,1),
            "an idle worker processes an unopened comparison while the other finishes its T1");
        Release(3);
        await Until(()=>received.Count==6,queue:true);
        Check(Pid(3,0)==Pid(3,1) && Pid(3,0)!=Pid(4,0) && !panel.Busy && received.Distinct().Count()==6,
            "parallel background analysis completes both modes once per battle without opening any");

        Select("dual-stop");
        Hold(3); Hold(4);
        await Until(()=>panel.AutomaticDiff && panel.AutomaticReplay,queue:true);
        panel.StopAutomatic(1);
        Check(panel.Running(_run,4,0) && !panel.Running(_run,3,1),"stopping an automatic replay leaves comparisons running");
        Release(3); Release(4);
        await Until(()=>!panel.Busy);
        Check(received.Count==3 && received.Contains((4,0)),"cancelled replay does not publish");
        await Until(()=>received.Count==6,queue:true);
        Check(received.Contains((3,1)) && received.Contains((4,1)) && received.Contains((3,0)),
            "automatic queue resumes unfinished replays and comparisons");

        Select("dual-manual");
        Hold(3); Hold(4);
        await Until(()=>panel.AutomaticDiff && panel.AutomaticReplay,queue:true);
        panel.Request(_run!,3,2);
        Check(panel.ManualBusy && panel.Running(_run,4,0),"manual priority preempts only its own worker");
        Release(3);
        await Until(()=>!panel.ManualBusy,queue:true);
        Check(received.Contains((3,2)) && !received.Contains((3,1)) && panel.Running(_run,4,0),
            "manual result cannot overwrite turn-one replay");
        panel.StopAutomatic(0);
        Check(!panel.Running(_run,4,0),"stopping an automatic diff cancels just the comparison");
        Release(4);
        await Until(()=>!panel.Busy);

        Select("dual-pause");
        Hold(3); Hold(4);
        await Until(()=>panel.AutomaticDiff && panel.AutomaticReplay,queue:true);
        TickReplayQueue(pauseOnReturn:true);
        await Until(()=>!panel.Busy,queue:true);
        Check(received.Count==2 && _paused,"practice return pauses both workers");
        _paused=false; _queueDirty=true;
        await Until(()=>panel.AutomaticDiff && panel.AutomaticReplay,queue:true);
        Select("dual-switch");
        TickReplayQueue();
        Release(3); Release(4);
        await Until(()=>received.Count==6,queue:true);
        Check(!panel.Busy && !_resultsAB.ContainsKey(("dual-pause",4,0)) &&
            !_resultsAB.ContainsKey(("dual-pause",3,1)) && Pid(4,0)!=Pid(3,1),
            "switching drops both previous streams and starts a fresh pair");

        Select("dual-disable");
        Hold(3); Hold(4);
        await Until(()=>panel.AutomaticDiff && panel.AutomaticReplay,queue:true);
        SetBattleParallel(false);
        Check(!panel.Parallel && !File.Exists(ParallelBattlePath) && panel.Running(_run,3,1),
            "disabling parallelism drains existing work and clears the saved option");
        Release(3); Release(4);
        await Until(()=>received.Count==6,queue:true);
        Check(Pid(3,0)==Pid(4,0) && !panel.Busy,"new requests stay on the primary after switching off");
        SetBattleParallel(true);

        Select("dual-exit");
        Hold(4);
        await Until(()=>panel.LimitReason.Length>0,queue:true);
        Release(4);
        await Until(()=>received.Count==6,queue:true);
        Check(Pid(3,1)==Pid(4,0) && panel.LimitDetail.Length>0 && !panel.Busy && !panel.WaitingForMemory,
            "lost secondary retries unfinished jobs once on the primary");
        Select("dual-reject");
        await Until(()=>received.Count==6,queue:true);
        Check(_errorsAB[(_run!,3,1)].Contains("校验失败") && _errorsAB[(_run!,3,0)].Contains("校验失败")
            && panel.LimitReason.Length==0 && !panel.Busy && received.Distinct().Count()==6,
            "a rejected replay on the secondary is reported, never hidden by a retry");
    }

    private static async Task CapacityCases(string bridge, string python)
    {
        long ms=0, free=1800, idle=0;
        var capacity=new CombatCapacity(()=>new CombatCapacity.Sample(free,idle,ms),()=>ms);
        using var panel=new CombatScheduler(bridge,python,capacity){Parallel=true};
        var v=new View(panel);
        v.Select("dual-low-start");
        await v.Until(()=>v.received.Count==6,queue:true);
        Check(v.Pid(3,1)==v.Pid(4,0) && panel.LimitReason.Contains("内存") && panel.Parallel,
            "low memory at startup prevents a second worker without changing the setting");

        free=4096;v.Select("dual-low-running");
        Hold(3);Hold(4);
        await v.Until(()=>panel.AutomaticDiff && panel.AutomaticReplay,queue:true);
        free=1300;ms+=1000;idle+=500;
        panel.Tick();
        Check(panel.LimitReason.Length==0,"a running pair has a lower memory reserve than a new pair");
        free=900;ms+=1000;idle+=500;
        panel.Tick();
        Check(!panel.Running(v._run,3,1) && panel.Running(v._run,4,0) && panel.LimitReason.Contains("内存"),
            "memory pressure stops only the extra automatic job");
        Release(3);Release(4);
        await v.Until(()=>v.received.Count==6,queue:true);
        Check(v.Pid(3,1)==v.Pid(4,0) && !panel.Busy && v.received.Distinct().Count()==6,
            "interrupted work remains queued and completes once");

        free=4096;v.Select("dual-hot");
        Hold(3);Hold(4);
        await v.Until(()=>panel.AutomaticDiff && panel.AutomaticReplay,queue:true);
        for(int i=0;i<4;i++){ms+=1000;panel.Tick();}
        Check(panel.LimitReason.Length==0,"a brief CPU spike does not change parallelism");
        ms+=1000;idle+=500;panel.Tick();
        for(int i=0;i<5;i++){ms+=1000;idle+=40;panel.Tick();}
        Check(panel.LimitReason.Contains("CPU") && panel.Running(v._run,3,1) && !panel.WaitingForMemory,
            "sustained CPU load drains the extra job without interrupting it");
        Release(3);Release(4);
        await v.Until(()=>v.received.Count==6,queue:true);
        Check(v.Pid(3,0)==v.Pid(4,0) && v.Pid(3,1)!=v.Pid(4,0),"only the primary receives subsequent work");
        v.LegacyWithReplays("dual-legacy");
        v.TickReplayQueue();
        await v.Until(()=>v._recorded!=null,queue:true);
        Check(!panel.Busy && v._autoInfo.Text.Contains("等待整局分析"),"legacy still waits with parallelism enabled");
    }

    private static async Task RecoveryCases(string bridge, string python)
    {
        long ms=0, free=1800, idle=0;
        int reads=0;
        var capacity=new CombatCapacity(()=>{reads++;return new CombatCapacity.Sample(free,idle,ms);},()=>ms);
        using var panel=new CombatScheduler(bridge,python,capacity){Parallel=true};
        var v=new View(panel);
        void Poll(int seconds, int idleMs=500)
        {
            for(int i=0;i<seconds;i++){
                ms+=1000;idle+=idleMs;
                panel.Tick();
                v._queueDirty=true;
                v.TickReplayQueue();
            }
        }
        async Task Begin(string path,int last=6)
        {
            free=1800;
            v.Select(path);v.InLab=false;v._report.LastFloor=last;
            Hold(3);Hold(4);
            await v.Until(()=>panel.WaitingForMemory && panel.Progress.Contains("holding 3"),queue:true);
            free=2048;
        }
        async Task Finish(int last)
        {
            Release(3);Release(4);
            await v.Until(()=>v.received.Count==2*(last-1),queue:true);
            Check(v.received.Distinct().Count()==v.received.Count && !panel.Busy &&
                Enumerable.Range(3,last-2).All(f=>v.Pid(f,0)==v.Pid(f,1)),
                "one result per mode with both modes on the same process");
        }

        await Begin("dual-short",4);
        int before=reads;
        Poll(8);
        Check(panel.WaitingForMemory && reads==before,"one free battle skips recovery polling");
        await Finish(4);

        await Begin("dual-recovery");
        Poll(4);free=2047;Poll(1);free=2048;Poll(4);
        Check(panel.WaitingForMemory,"a brief memory dip resets the recovery window");
        Poll(7,50);
        Check(panel.WaitingForMemory,"CPU at 95 percent busy prevents recovery");
        free=-1;Poll(6);free=2048;Poll(4);
        Check(panel.WaitingForMemory,"unavailable readings never count as healthy seconds");
        ms+=5000;Poll(4);
        Check(panel.WaitingForMemory,"a gap in samples restarts the window");
        v._paused=true;Poll(6);v._paused=false;Poll(5);
        Check(panel.WaitingForMemory,"paused time does not count toward recovery");
        before=reads;
        for(int i=0;i<10;i++)panel.CheckRecovery(true);
        Check(reads==before,"polls at most once per second while waiting");
        Poll(1);
        Check(!panel.WaitingForMemory && panel.LimitReason=="" && panel.Running(v._run,3,1) &&
            panel.Running(v._run,4,1),"five stable seconds restore the pair during an ongoing battle");
        await Finish(6);
        Check(v.Pid(3,1)!=v.Pid(4,1),"recovery actually starts a separate process");

        await Begin("dual-second-dip");
        Poll(6);
        await v.Until(()=>panel.Progress.Contains("holding 4"),queue:true);
        free=900;Poll(1);
        Check(panel.LimitReason.Contains("内存") && !panel.WaitingForMemory &&
            panel.Running(v._run,3,1) && !panel.Running(v._run,4,1),
            "second dip stops only the extra job and exhausts the retry");
        await v.Until(()=>!panel.Progress.Contains("\n"),queue:true);
        free=4096;Poll(10);
        Check(panel.LimitReason.Contains("内存") && panel.Parallel,"no restart loop after a second dip");
        await Finish(6);
        Check(v.Pid(3,1)==v.Pid(4,1),"interrupted battle returns to the primary");

        await Begin("dual-new-run");
        Poll(3);panel.Request(v._run!,3,1);
        Poll(6);
        Check(panel.ManualBusy && panel.WaitingForMemory,"manual priority blocks automatic recovery");
        panel.Parallel=false;Poll(6);
        Check(panel.LimitReason=="" && !panel.WaitingForMemory && panel.ManualBusy,
            "disabling parallelism clears the pending retry without stopping manual work");
        await Finish(6);
        panel.Parallel=true;
        free=-1;v.Select("dual-unknown");Hold(3);Hold(4);
        await v.Until(()=>panel.LimitReason.Length>0,queue:true);
        free=4096;Poll(10);
        Check(!panel.WaitingForMemory && panel.LimitReason.Contains("无法"),
            "unknown initial capacity remains single until an explicit reset");
        await Finish(6);
    }

    public static async Task Main(string[] args)
    {
        using var panel=new CombatScheduler(args[0],args[1]);
        var view=new View(panel);
        await view.Cases();
        await view.AiowCases();
        await view.QueueCases();
        using var dual=new CombatScheduler(args[0],args[1],new CombatCapacity(
            ()=>new CombatCapacity.Sample(4096,0,0)));
        await new View(dual).DualCases();
        await CapacityCases(args[0],args[1]);
        await RecoveryCases(args[0],args[1]);
    }
}
'''

def write_harness(root, program=None):
    for name in ("CombatWorker.cs", "CombatScheduler.cs", "CombatCapacity.cs", "AdvisorModelPaths.cs"):
        shutil.copyfile(SOURCE / name, root / name)
    tests = HARNESS.replace("    // QUEUE", QUEUE).replace("    // SETTINGS", SETTINGS)
    (root / "Program.cs").write_text(PANEL + (program or tests), encoding="utf8")
    (root / "Queue.csproj").write_text("""<Project Sdk="Microsoft.NET.Sdk">
    <PropertyGroup><TargetFramework>net9.0</TargetFramework><OutputType>Exe</OutputType>
    <Nullable>enable</Nullable><ImplicitUsings>enable</ImplicitUsings>
    <UseSharedCompilation>false</UseSharedCompilation></PropertyGroup></Project>""", encoding="utf8")
    (root / "NuGet.Config").write_text("<configuration><packageSources><clear/></packageSources></configuration>")


def main():
    dotnet = Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory(prefix="spire-worker-") as temp:
        root = Path(temp)
        write_harness(root)
        (root / "combat_worker.py").write_text(WORKER, encoding="utf8")
        subprocess.run([dotnet, "run", "--project", root / "Queue.csproj", "--", root / "bridge.py", sys.executable],
                       check=True, cwd=root, env=dict(os.environ, DOTNET_ROOT=str(dotnet.parent)))


if __name__ == "__main__":
    main()
