using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.Loader;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using MegaCrit.Sts2.Core.Entities.Cards;
using MegaCrit.Sts2.Core.Events.Custom.CrystalSphereEvent;
using MegaCrit.Sts2.Core.Models;
using MegaCrit.Sts2.Core.Rewards;
using MegaCrit.Sts2.Core.Runs;
using SpireHost.Driver;

namespace SpireHost.Search;

/// <summary>
/// Optional AIow 0.1.1 adapter. Only the isolated replay host loads the player's
/// mod. Its internal encoder and search are version-specific, not a public ABI.
/// </summary>
internal sealed class AiowCombat : IDisposable
{
    private const string DllHash = "748eb7293c704d5605e00510864dc043099d434498ec6b0de8f0fcfbb7d93d87";
    private const BindingFlags All = BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static | BindingFlags.Instance;
    private Assembly _assembly = null!;
    private IDisposable? _model, _search;
    private string? _identity, _character;
    private int _searchCap;
    private Func<byte[], int, bool, bool, float[], object> _infer = null!;
    private Greedy _greedy = null!;
    private readonly HashSet<Reward> _attempted = new(ReferenceEqualityComparer.Instance);

    // ReadOnlySpan arguments cannot be boxed for MethodInfo.Invoke. Bind typed
    // delegates once, including the mod's own value-type inference result.
    private delegate IDisposable Load(ReadOnlySpan<byte> model, ReadOnlySpan<byte> table, string calib);
    private delegate int Greedy(ReadOnlySpan<float> logits);
    private delegate T Infer<T>(ReadOnlySpan<byte> data, int floor, bool dread, bool macro, ReadOnlySpan<float> columns);

    private static Func<byte[], int, bool, bool, float[], object> Bind<T>(MethodInfo method, object model) where T : struct
    {
        var infer = method.CreateDelegate<Infer<T>>(model);
        return (data, floor, dread, macro, columns) => infer(data, floor, dread, macro, columns);
    }

    private Type TypeOf(string name) => _assembly.GetType(name, throwOnError: true)!;
    private static object? Get(object target, string name) => target.GetType().GetProperty(name, All)!.GetValue(target);
    private static void Set(object target, string name, object? value) => target.GetType().GetProperty(name, All)!.SetValue(target, value);
    private static T Read<T>(object target, string name) => (T)Get(target, name)!;

    // Reuse only the verified model and solver. No game state may survive a request.
    internal void Prepare(JsonElement spec)
    {
        string dir = spec.GetProperty("dir").GetString() ?? "";
        string character = spec.GetProperty("character").GetString() ?? "";
        if (!Path.IsPathFullyQualified(dir) ||
            character is not ("defect" or "fool" or "ironclad" or "necrobinder" or "regent" or "silent"))
            throw new InvalidDataException("AIow 路径或角色无效。");
        dir = Path.GetFullPath(dir);
        string modelName = $"models/{character}.safetensors", calibration = $"models/{character}.calib";
        string[] files = ["AIow.dll", modelName, calibration, "catalog/aliases.txt",
            "catalog/content_table.f16", "catalog/no_downside_relics.txt", "catalog/vocab.txt"];
        var hashes = spec.GetProperty("hashes").EnumerateObject().ToDictionary(x => x.Name, x => x.Value.GetString());
        if (hashes.Count != files.Length || files.Any(f => !hashes.TryGetValue(f, out string? hash) || hash?.Length != 64)
            || hashes["AIow.dll"] != DllHash)
            throw new InvalidDataException("AIow 版本或文件清单不受支持。请使用已验证的 0.1.1 版本。");
        string identity = string.Join(":", files.Select(f => hashes[f])) + ":" + character + ":" + dir;
        if (identity == _identity) return;

        byte[] Verified(string file)
        {
            byte[] bytes = File.ReadAllBytes(Path.Combine(dir, file));
            if (!Convert.ToHexStringLower(SHA256.HashData(bytes)).Equals(hashes[file], StringComparison.Ordinal))
                throw new InvalidDataException($"AIow 文件已更改，请重新分析（{file}）。");
            return bytes;
        }
        string Text(string file)
        {
            using var reader = new StreamReader(new MemoryStream(Verified(file)), Encoding.UTF8);
            return reader.ReadToEnd();
        }

        Dispose();
        // Load the exact bytes we hashed. No mod entry point, patches or live client.
        byte[] dll = Verified("AIow.dll");
        _assembly ??= AssemblyLoadContext.Default.LoadFromStream(new MemoryStream(dll));
        var vocab = TypeOf("Sts2Headless.Vocab");
        vocab.GetMethod("Load", All)!.Invoke(null, [Text("catalog/vocab.txt"), Text("catalog/aliases.txt")]);
        if ((int)vocab.GetProperty("Count", All)!.GetValue(null)! <= 2 ||
            TypeOf("Sts2LiveFrame.KitData").GetMethod("LoadNoDownside", All)!.Invoke(null, [Text("catalog/no_downside_relics.txt")]) is not true)
            throw new InvalidDataException("AIow 词表或遗物清单无效。");
        TypeOf("Sts2Headless.Observation").GetField("RouteSummary", All)!.SetValue(null, true);
        var network = TypeOf("Sts2Net.PolicyValueNet");
        var load = network.GetMethod("Load", All)!.CreateDelegate<Load>();
        _model = load(Verified(modelName), Verified("catalog/content_table.f16"), Text(calibration));
        _character = character.ToUpperInvariant();
        _searchCap = Read<int>(_model, "TacticalCalcCap");
        if (Read<string>(_model, "Character") != _character || Read<int>(_model, "ObsFormat") != 28 ||
            Read<int>(_model, "TacticalCalc") != 3 || _searchCap <= 0)
            throw new InvalidDataException("AIow 权重与角色或局面编码版本不符。");
        var method = network.GetMethods(All).Single(m => m.Name == "Infer" && m.GetParameters().Length == 5);
        _infer = (Func<byte[], int, bool, bool, float[], object>)typeof(AiowCombat).GetMethod(nameof(Bind), All)!
            .MakeGenericMethod(method.ReturnType).Invoke(null, [method, _model])!;
        _greedy = network.GetMethod("Greedy", All)!.CreateDelegate<Greedy>();
        _identity = identity;
    }

    internal void ObserveAccepted(Decision host, int row)
    {
        // The original mod remembers declined card offers, otherwise its
        // policy can alternate indefinitely between opening and skipping one.
        if (host.Context is CardRewardContext offer && host.Actions[row].Source.Kind == RefKind.CardRewardAlt)
            _attempted.Add(offer.Reward);
    }

    internal void EndEpisode()
    {
        _attempted.Clear();
        TypeOf("Sts2LiveFrame.LiveSession").GetMethod("Release", All)!.Invoke(null, null);
    }

    public void Dispose()
    {
        _identity = null;
        _infer = null!;
        _search?.Dispose();
        _search = null;
        _model?.Dispose();
        _model = null;
    }

    internal RunState CheckState(Decision host)
    {
        var run = host.Episode.Run;
        if (!ReferenceEquals(TypeOf("Sts2Headless.RunSession").GetProperty("State", All)!.GetValue(null), run) ||
            run.Players.Count != 1 || run.Players[0].Character.Id.Entry != _character)
            throw new InvalidOperationException("AIow 模型与重放角色不符。");
        return run;
    }

    private object Context(Decision host)
    {
        var type = TypeOf("Sts2LiveFrame.LiveContext");
        if (host.Kind == DecisionKind.Combat) return type.GetField("Combat", All)!.GetValue(null)!;
        var context = Activator.CreateInstance(type)!;
        var screen = TypeOf("Sts2LiveFrame.LiveScreen");
        void Screen(string name) => Set(context, "Screen", Enum.Parse(screen, name));
        switch (host.Kind, host.Context)
        {
            case (DecisionKind.Map, MapContext):
                Screen("Map");
                return context;
            case (DecisionKind.Reward, RewardContext reward):
                Screen("Rewards");
                Set(context, "RewardSet", reward.Set);
                Set(context, "RewardAttempted", reward.Set.Rewards.Where(_attempted.Contains));
                return context;
            case (DecisionKind.CardReward, CardRewardContext offer):
                Screen("CardReward");
                Set(context, "RewardCards", offer.Options.Select(x => x.Card).ToArray());
                Set(context, "RewardAlternatives", offer.Alternatives);
                // The original encoder also shows the other unclaimed rewards
                // behind an open card offer. Identify the set by the live reward.
                var stack = host.Episode.RunManager.RewardsSetSynchronizer._rewardStates[0].rewardsStack;
                if (stack.Count > 0 && stack[^1].set.Rewards.Any(r => ReferenceEquals(r, offer.Reward)))
                {
                    Set(context, "RewardSet", stack[^1].set);
                    Set(context, "ActiveReward", offer.Reward);
                    Set(context, "RewardAttempted", stack[^1].set.Rewards.Where(_attempted.Contains));
                }
                return context;
            case (DecisionKind.Rest, RestContext rest):
                Screen("Rest");
                Set(context, "RestOptions", rest.Options);
                Set(context, "RestChosen", rest.Successes > 0);
                return context;
            case (DecisionKind.Event, EventContext ev):
                Screen("Event");
                Set(context, "Event", ev.Event);
                return context;
            case (DecisionKind.Shop, ShopContext shop):
                Screen("Shop");
                if (!shop.FakeMerchant) Set(context, "Inventory", shop.Inventory);
                return context;
            case (DecisionKind.Treasure, TreasureContext treasure):
                Screen("Treasure");
                Set(context, "ChestOpened", host.SubKind == (int)TreasurePhase.Relic);
                Set(context, "Relics", treasure.Relics);
                return context;
            case (DecisionKind.Bundle, BundleContext bundle):
                Screen("Bundle");
                Set(context, "Bundles", bundle.Bundles);
                return context;
            case (DecisionKind.Crystal, CrystalContext crystal):
                Screen("CrystalSphere");
                Set(context, "Minigame", crystal.Minigame);
                return context;
        }
        if (host.Kind != DecisionKind.CardSelect || host.Context is not CardSelectContext sc ||
            sc.Entry == CardSelectEntry.None)
            throw new InvalidOperationException($"AIow 暂不支持该选择（{host.Kind}）。");
        Screen("CardSelect");
        Set(context, "SelectOutOfCombat", !sc.InCombat);
        // Deck and discard screens expose every copy. Use the actual visible
        // instances, never an unobserved in-combat draw pile ordering.
        if (sc.Merged)
        {
            if (sc.Pile != (sc.InCombat ? PileType.Discard : PileType.Deck) ||
                host.Source is not ICardSelectHostView view)
                throw new InvalidOperationException("AIow 暂不支持该合并选牌。");
            var cards = view.RawOptions;
            if (cards.Count != sc.InstanceCount || cards.Any(c => view.OrdinalOf(c) < 0))
                throw new InvalidOperationException("AIow 无法核对牌组选项。");
            var selected = sc.Picked.Select(c => Enumerable.Range(0, cards.Count).Single(i => ReferenceEquals(cards[i], c))).ToArray();
            Set(context, "SelectOptions", cards);
            Set(context, "SelectedIndices", selected);
        }
        else
        {
            Set(context, "SelectOptions", sc.Options);
            Set(context, "SelectedIndices", sc.PickedOrdinals);
        }
        Set(context, "SelectMin", sc.MinSelect);
        Set(context, "SelectMax", sc.MaxSelect);
        Set(context, "SelectCancelable", sc.Cancelable);
        Set(context, "SelectPromptTable", sc.PromptTable);
        Set(context, "SelectPromptKey", sc.PromptKey);
        Set(context, "SelectMethod", sc.Entry is CardSelectEntry.DeckForEnchantmentFiltered or
            CardSelectEntry.DeckForEnchantmentCards ? "FromDeckForEnchantment" : "From" + sc.Entry);
        Set(context, "SelectEnchantment", sc.Enchantment);
        Set(context, "SelectEnchantmentAmount", sc.EnchantmentAmount);
        Set(context, "SelectSource", sc.SourceModel);
        return context;
    }

    // A card ID is not unique. Preserve the exact instance and target even for
    // identical cards and enemies. The two encoders order their actions differently.
    private static int Map(Decision host, object handle)
    {
        string? kind = Get(handle, "Kind")?.ToString();
        object? source = Get(handle, "A"), target = Get(handle, "B");
        int slot = Read<int>(handle, "Slot");
        bool CardMatches(GameRef card)
        {
            if (host.Context is not CardSelectContext { Merged: true })
                return ReferenceEquals(source, card.Object) && slot == card.Index;
            return host.Source is ICardSelectHostView view && source is CardModel picked &&
                (uint)slot < view.RawOptions.Count && ReferenceEquals(picked, view.RawOptions[slot]) &&
                view.OrdinalOf(picked) == card.Index;
        }
        bool Matches(LegalAction action) => action.Verb switch
        {
            Verb.SelectCard => kind == "SelectCard" && CardMatches(action.Source),
            Verb.ConfirmSelection => kind == "ConfirmSelection",
            Verb.Skip => host.Kind == DecisionKind.Treasure ? kind == "SkipRelic" : kind == "ConfirmSelection",
            Verb.Cancel => kind == "Leave",
            Verb.EndTurn => kind == "EndTurn",
            Verb.DiscardPotion => kind == "DiscardPotion" && slot == action.Source.Index &&
                ReferenceEquals(source, action.Source.PotionOwner.PotionSlots[slot]),
            Verb.Travel => kind == "MapMove" && ReferenceEquals(source, action.Source.Object),
            Verb.Proceed => kind == "Leave",
            Verb.PickOfferCard => kind == "PickCardReward" && slot == action.Source.Index &&
                ReferenceEquals(source, action.Source.Object),
            Verb.ChooseOption => action.Source.Kind switch
            {
                RefKind.EventOption => kind == "EventOption" && ReferenceEquals(source, action.Source.Object) && slot == action.Source.Index,
                RefKind.RestOption => kind == "RestOption" && ReferenceEquals(source, action.Source.Object) && slot == action.Source.Index,
                RefKind.Reward => kind == "TakeReward" && ReferenceEquals(source, action.Source.Object),
                RefKind.ShopEntry => kind == "Buy" && ReferenceEquals(Get(handle, "Ref"), action.Source.Object),
                RefKind.CardRewardAlt => kind == "CardRewardAlt" && host.Context is CardRewardContext offer &&
                    slot == offer.Options.Count + action.Source.Index &&
                    ReferenceEquals(offer.Alternatives[action.Source.Index], action.Source.Object),
                RefKind.TreasureRelic => kind == "PickRelic" && ReferenceEquals(source, action.Source.Object) && slot == action.Source.Index,
                RefKind.Bundle => kind == "PickBundle" && slot == action.Source.Index && host.Context is BundleContext bundle &&
                    ReferenceEquals(bundle.Bundles[slot], action.Source.Object),
                _ => false
            },
            Verb.CrystalClick => kind == "MinigameCell" && ReferenceEquals(Get(handle, "Ref"), action.Source.Object) &&
                action.Aux == (int)(Read<float>(handle, "F2") == 0f
                    ? CrystalSphereMinigame.CrystalSphereToolType.Small : CrystalSphereMinigame.CrystalSphereToolType.Big),
            Verb.PlayCard => kind == "PlayCard" && ReferenceEquals(source, action.Source.Object)
                && ReferenceEquals(target, action.Target.Object),
            Verb.UsePotion => kind == "UsePotion" && ReferenceEquals(source, action.Source.PotionOwner.PotionSlots[action.Source.Index])
                && ReferenceEquals(target, action.Target.Object),
            _ => false
        };
        int index = host.Actions.FindIndex(Matches);
        if (index < 0 || host.Actions.FindIndex(index + 1, Matches) >= 0)
            throw new InvalidOperationException($"AIow 的 {kind} 无法唯一对应到当前操作。");
        return index;
    }

    private byte[]? SearchRequest(object frame)
    {
        if (!Read<bool>(frame, "NeedsTurnSearch")) return null;
        var request = TypeOf("Sts2LiveFrame.FrameKit").GetMethod("TurnRequest", All)!.Invoke(null, [frame, null]);
        if (request is not byte[] { Length: > 0 }) throw new InvalidOperationException("AIow 缺少回合搜索输入。");
        return (byte[])request;
    }

    private float[] Search(byte[]? request)
    {
        if (request is null) return [];
        _search ??= (IDisposable)Activator.CreateInstance(TypeOf("Sts2AiMod.TurnSearch"), true)!;
        object?[] args = [request, _searchCap, null];
        var answer = _search.GetType().GetMethod("Solve", All)!.Invoke(_search, args)
            ?? throw new InvalidOperationException("AIow 回合搜索失败。" + args[2]);
        var columns = (float[])answer.GetType().GetMethod("Scaled", All)!.Invoke(answer, null)!;
        if (columns.Length == 0 || !columns.All(float.IsFinite)) throw new InvalidDataException("AIow 回合搜索结果无效。");
        return columns;
    }

    private static float Win(object result)
    {
        var win = Read<float>(result, "WinProbCalibrated");
        return float.IsFinite(win) && win is >= 0 and <= 1 ? win : throw new InvalidDataException("AIow 预计通关率无效。");
    }

    internal sealed record Candidate(int row, double prob);
    internal sealed record Prediction(int action, float pwin, Candidate[] actions);
    internal sealed record Route(int row, float pwin);
    internal sealed record RoomPrediction(int? action, float pwin, Candidate[] actions, Route[]? routes, string? routeError,
        string? policyError = null);

    // Capture only owned, pre-action data. No live card, run or decision object
    // may be consulted by the model after the player's replay has advanced.
    internal sealed record CombatInput(byte[] Bytes, int Floor, bool Dread, int[] Rows, bool Merged, byte[]? Search);

    internal CombatInput Capture(Decision host)
    {
        var run = CheckState(host);
        bool dread = RunManager.Instance.IsDread();
        if (host.Context is CardSelectContext { InCombat: true } sc &&
            sc.Picked.Count > 0 && sc.Picked.Count >= sc.MaxSelect &&
            sc.Picked.Count < sc.InstanceCount && host.Actions.Count == 1 &&
            host.Actions[0].Verb == Verb.ConfirmSelection)
        {
            // AIow's live UI would continue here. Its headless rule still
            // offers every unpicked card. Encode only the legal confirmation.
            var (bytes, _) = EncodeChoice(host, confirmOnly: true);
            return new(bytes, run.TotalFloor, dread, [0], false, null);
        }
        var frame = TypeOf("Sts2LiveFrame.FrameKit").GetMethod("Capture", All)!.Invoke(null, [Context(host), 28, 3, null])
            ?? throw new InvalidOperationException("AIow 未生成战斗局面。");
        if (Get(frame, "Auto") is not null || Read<bool>(frame, "IsMacro"))
            throw new InvalidOperationException("AIow 未对该战斗选择提供模型结果。");
        var rows = Read<Array>(frame, "Handles").Cast<object>().Select(handle => Map(host, handle)).ToArray();
        return new(Read<byte[]>(frame, "Bytes"), run.TotalFloor, dread, rows,
            host.Context is CardSelectContext { Merged: true }, SearchRequest(frame));
    }

    internal Prediction Predict(CombatInput input) => Policy(input.Rows,
        _infer(input.Bytes, input.Floor, input.Dread, false, Search(input.Search)), input.Merged);

    internal Prediction Predict(Decision host) => Predict(Capture(host));

    private Prediction Policy(int[] rows, object result, bool merged = false)
    {
        if (rows.Length == 0 || (!merged && rows.Distinct().Count() != rows.Length))
            throw new InvalidOperationException("AIow 的候选操作缺失或重复。");
        int top = Read<int>(result, "TopActionIndex");
        float[] logits = Read<float[]>(result, "PolicyLogits");
        // AIow uses -infinity to mask duplicate actions. Keep the mod's own
        // tie-breaking and only normalise the candidates it actually scored.
        if (logits.Length != rows.Length || (uint)top >= (uint)rows.Length || !float.IsFinite(logits[top]) ||
            logits.Any(v => float.IsNaN(v) || float.IsPositiveInfinity(v)) || top != _greedy(logits))
            throw new InvalidDataException("AIow 无法给出有效推荐。");
        var distinct = Enumerable.Range(0, rows.Length).Where(i => float.IsFinite(logits[i])).ToArray();
        // Keep the best score for each selectable class. Giving duplicate
        // copies extra votes can change AIow's top deck choice.
        if (merged) distinct = distinct.OrderByDescending(i => logits[i]).DistinctBy(i => rows[i]).ToArray();
        double sum = distinct.Sum(i => Math.Exp(logits[i] - logits[top]));
        var actions = distinct.OrderByDescending(i => logits[i])
            .Select(i => new Candidate(rows[i], Math.Exp(logits[i] - logits[top]) / sum)).ToArray();
        return new(rows[top], Win(result), actions);
    }

    // Disable automatic claims exactly as for the combat reward estimate.
    // Using AIow's own decision objects preserves its catalogue and legal ordering.
    private (byte[] bytes, object decision) EncodeChoice(Decision host, bool confirmOnly)
    {
        var run = CheckState(host);
        var builder = TypeOf("Sts2Headless.Observation");
        builder.GetField("FormatOverride", All)!.SetValue(null, 28);
        builder.GetField("TacticalVersion", All)!.SetValue(null, 3);
        var live = TypeOf("Sts2LiveFrame.LiveSession");
        var session = live.GetMethod("For", All)!.Invoke(null, [run])!;
        var options = Activator.CreateInstance(TypeOf("Sts2LiveFrame.KitOptions"), [false, false, false]);
        var plan = live.GetMethod("Decide", All)!.Invoke(session, [Context(host), run, run.Players[0], options])!;
        var decision = plan.GetType().GetField("Decision", All)!.GetValue(plan)
            ?? throw new InvalidOperationException($"AIow 未对该局面生成可估值的选择（{host.Kind}）。");
        if (confirmOnly)
        {
            var choices = Read<IList>(decision, "Choices");
            for (int i = choices.Count - 1; i >= 0; --i)
                if (Get(choices[i]!, "Kind")?.ToString() == "SelectCard") choices.RemoveAt(i);
            if (choices.Count != 1 || Map(host, choices[0]!) != 0)
                throw new InvalidOperationException("AIow 无法核对唯一的选牌确认。");
        }
        var state = live.GetField("Run", All)!.GetValue(session)!;
        try
        {
            live.GetMethod("ApplySeams", All)!.Invoke(session, [plan]);
            var observation = builder.GetMethod("Build", All)!.Invoke(null, [state, decision, false])!;
            var type = observation.GetType();
            var header = (int[])type.GetField("Header", All)!.GetValue(observation)!;
            if ((header[11] != 0) != confirmOnly || Read<bool>(observation, "NeedsTurnSearch"))
                throw new InvalidOperationException("AIow 选择画面与重放阶段不符。");
            byte[] bytes = (byte[])type.GetMethod("Serialize", All)!.Invoke(observation, null)!;
            return (bytes, decision);
        }
        finally
        {
            live.GetMethod("ClearSeams", All)!.Invoke(null, null);
        }
    }

    private (object result, object decision) Macro(Decision host)
    {
        var (bytes, decision) = EncodeChoice(host, confirmOnly: false);
        return (_infer(bytes, host.Episode.Run.TotalFloor, RunManager.Instance.IsDread(), true, []), decision);
    }

    internal float Reward(Decision host) => Win(Macro(host).result);

    internal RoomPrediction Room(Decision host)
    {
        if (host.Kind == DecisionKind.Combat || host.Context is CardSelectContext { InCombat: true })
        {
            var combat = Predict(host);
            return new(combat.action, combat.pwin, combat.actions, null, null);
        }
        var (result, decision) = Macro(host);
        int[] rows;
        Prediction policy;
        try
        {
            rows = Read<IList>(decision, "Choices").Cast<object>().Select(choice => Map(host, choice)).ToArray();
            policy = Policy(rows, result, host.Context is CardSelectContext { Merged: true });
        }
        catch (Exception ex)
        {
            // Never choose a substitute row. A valid calibrated value can
            // still be displayed when no executable recommendation exists.
            return new(null, Win(result), [], null, null, ex.GetBaseException().Message);
        }
        Route[]? routes = null;
        string? routeError = null;
        if (host.Kind == DecisionKind.Map)
        {
            var moves = rows.Where(i => host.Actions[i].Verb == Verb.Travel).ToArray();
            try
            {
                if (moves.Length != host.Actions.Count(a => a.Verb == Verb.Travel))
                    throw new InvalidOperationException("AIow 地图出口与重放不一致。");
                if (moves.Length > 1)
                    routes = moves.Select(row => new Route(row, RouteValue(host, row))).ToArray();
            }
            catch (Exception ex) { routeError = ex.GetBaseException().Message; }
        }
        return new(policy.action, policy.pwin, policy.actions, routes, routeError);
    }

    // Constrain only the public map exit before travel. Never inspect the next
    // room, advance RNG, or use a later observation for a route estimate.
    private float RouteValue(Decision host, int row)
    {
        var run = CheckState(host);
        var constraint = Activator.CreateInstance(TypeOf("Sts2Headless.WhatIfState"), true)!;
        Set(constraint, "ForcedMapPoint", host.Actions[row].Source.MapPoint);
        var frame = TypeOf("Sts2LiveFrame.FrameKit").GetMethod("Capture", All)!.Invoke(null, [Context(host), 28, 3, constraint])
            ?? throw new InvalidOperationException("AIow 未生成路线局面。");
        var moves = Read<Array>(frame, "Handles").Cast<object>().Where(handle => Get(handle, "Kind")?.ToString() == "MapMove");
        if (!Read<bool>(frame, "IsMacro") || Read<bool>(frame, "NeedsTurnSearch") || Map(host, moves.Single()) != row)
            throw new InvalidOperationException("AIow 未确认所选出口。");
        return Win(_infer(Read<byte[]>(frame, "Bytes"), run.TotalFloor, RunManager.Instance.IsDread(), true, []));
    }
}
