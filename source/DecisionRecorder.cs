using System;
using System.Collections.Generic;
using System.IO;
using System.Runtime.CompilerServices;
using System.Security.Cryptography;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Channels;
using System.Threading.Tasks;
using Godot;
using HarmonyLib;
using SpireAdvisor.Net;

namespace SpireReviewInGame;

// Observe only the public request/reply boundary. A newer request can displace a
// pending one, so the latest frame is never a safe substitute for the reply id.
internal sealed class DecisionRecorder : IDisposable
{
    private sealed record Frame(string Session, long Serial, bool Peek, byte[] Payload);
    private sealed record Item(Frame Frame, JsonNode Reply);
    private const string PatchId = "SpireReview.DecisionResults";
    private readonly Harmony _hooks = new(PatchId);
    private static DecisionRecorder? _current;
    private readonly ConditionalWeakTable<AdvisorClient, Dictionary<long, Frame>> _frames = new();
    private readonly Channel<Item> _queue = Channel.CreateBounded<Item>(new BoundedChannelOptions(64)
    {
        SingleReader = true, AllowSynchronousContinuations = false, FullMode = BoundedChannelFullMode.Wait
    });
    private readonly string _directory;
    private readonly string[] _models;
    private readonly Task _writer;
    private readonly Dictionary<string, (DateTime Time, long Length, string Hash)> _modelsSeen = new();
    private int _reported;

    internal DecisionRecorder(string directory, params string[] models)
    {
        _directory = Path.Combine(directory, "decision-results");
        _models = models;
        if (Interlocked.CompareExchange(ref _current, this, null) != null)
            throw new InvalidOperationException("AI 结果录制已运行");
        _writer = Task.Run(Drain);
        try
        {
            _hooks.Patch(AccessTools.Method(typeof(AdvisorClient), nameof(AdvisorClient.Post)),
                prefix: new HarmonyMethod(typeof(DecisionRecorder), nameof(OnRequest)));
            _hooks.Patch(AccessTools.Method(typeof(AdvisorClient), nameof(AdvisorClient.TakeReply)),
                postfix: new HarmonyMethod(typeof(DecisionRecorder), nameof(OnReply)));
        }
        catch { Dispose(); throw; }
    }

    private static void OnRequest(AdvisorClient __instance, Request __0)
    {
        var owner = Volatile.Read(ref _current);
        if (owner == null) return;
        try
        {
            if ((string?)__0.Header["op"] != "infer" || __0.Frame.Length < 64) return;
            string session = (string?)__0.Header["game"] ?? "";
            // Harmony can run this prefix before the practice gate rewrites "game".
            // Never leave a matching frame for a practice reply arriving after exit.
            if (PracticeSandbox.IsIsolated || session.StartsWith("practice-", StringComparison.OrdinalIgnoreCase))
            {
                if (owner._frames.TryGetValue(__instance, out var pending))
                    lock (pending) pending.Remove(__0.Serial);
                return;
            }
            if (session.Length == 0 || session.Length > 100 ||
                !System.Text.RegularExpressions.Regex.IsMatch(session, @"\A[a-zA-Z0-9_-]+\z")) return;
            var frames = owner._frames.GetOrCreateValue(__instance);
            var frame = new Frame(session, __0.Serial, (bool?)__0.Header["peek"] == true, (byte[])__0.Frame.Clone());
            lock (frames)
            {
                if (frames.Count >= 32) frames.Clear();
                frames[frame.Serial] = frame;
            }
        }
        catch (Exception ex) { owner.Warn(ex.Message); }
    }

    private static void OnReply(AdvisorClient __instance, long __0, JsonObject? __result)
    {
        var owner = Volatile.Read(ref _current);
        if (__result == null || owner == null) return;
        try
        {
            if (!owner._frames.TryGetValue(__instance, out var frames)) return;
            Frame? frame;
            lock (frames)
            {
                if (!frames.Remove(__0, out frame)) return;
            }
            // Retire the request even when practice began while it was in flight.
            if (PracticeSandbox.IsIsolated || (bool?)__result["ok"] != true || (long?)__result["id"] != __0) return;
            if (!owner._queue.Writer.TryWrite(new Item(frame, __result.DeepClone())))
                owner.Warn("写入队列已满");
        }
        catch (Exception ex) { owner.Warn(ex.Message); }
    }

    private void Warn(string reason)
    {
        if (Interlocked.Exchange(ref _reported, 1) == 0)
            GD.PushWarning("[SpireReview] 部分 AI 结果未录制，复盘时将重新计算。" + reason);
    }

    // Hash once per weight file on the writer thread, never in the game loop.
    private string? WeightHash(string? name)
    {
        if (string.IsNullOrEmpty(name) || Path.GetFileName(name) != name ||
            !name.EndsWith(".pt", StringComparison.OrdinalIgnoreCase)) return null;
        // A reply gives only a basename. Different files with that name cannot
        // be distinguished here. Leave weights empty so Review recomputes it.
        string? digest = null;
        foreach (var directory in _models)
        {
            var file = new FileInfo(Path.Combine(directory, name));
            if (!file.Exists || file.Length == 0) continue;
            var time = file.LastWriteTimeUtc;
            long size = file.Length;
            if (_modelsSeen.TryGetValue(file.FullName, out var known))
            {
                if (known.Time != time || known.Length != size) return null;
            }
            else
            {
                using var input = file.OpenRead();
                var hash = Convert.ToHexString(SHA256.HashData(input));
                known = (time, size, hash);
                _modelsSeen[file.FullName] = known;
            }
            if (digest != null && digest != known.Hash) return null;
            digest = known.Hash;
        }
        return digest;
    }

    private async Task Drain()
    {
        await foreach (var item in _queue.Reader.ReadAllAsync().ConfigureAwait(false))
        {
            try
            {
                var frame = item.Frame;
                var line = JsonSerializer.Serialize(new {
                    schema = 1, session = frame.Session, serial = frame.Serial, peek = frame.Peek,
                    sha = Convert.ToHexString(SHA256.HashData(frame.Payload)),
                    weights = WeightHash((string?)item.Reply["model_file"]), result = item.Reply
                });
                Directory.CreateDirectory(_directory);
                var path = Path.Combine(_directory, frame.Session + ".jsonl");
                await File.AppendAllTextAsync(path, line + "\n").ConfigureAwait(false);
            }
            catch (Exception ex) { Warn(ex.Message); }
        }
    }

    public void Dispose()
    {
        if (Interlocked.CompareExchange(ref _current, null, this) != this) return;
        _queue.Writer.TryComplete();
        try { _hooks.UnpatchAll(PatchId); }
        finally { _writer.Wait(TimeSpan.FromSeconds(2)); }
    }
}
