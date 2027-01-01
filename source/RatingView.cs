using System;
using System.Globalization;
using System.Linq;
using System.Text.Json;
using Godot;

namespace SpireReviewInGame;

internal sealed partial class ReviewView
{
    private VBoxContainer _ratingView = null!;
    private Control _radar = null!;
    private RatingAxis _decisionAxis = null!, _combatAxis = null!, _luckAxis = null!;
    private Label _playerKey = null!, _aiKey = null!;
    private Label _analysisStatus = null!, _scoreStatus = null!;
    private RunRating? _decisions, _aiDecisions, _combat, _luck;
    private RatingState _ratingState;

    private static string RatingNumber(double? score) =>
        score?.ToString("0.0", CultureInfo.InvariantCulture) ?? "—";

    private sealed record RatingAxis(Label Title, Label Player, Label Ai)
    {
        public void Show(double? player, double? ai, string playerHint, string aiHint)
        {
            Player.Text = RatingNumber(player);
            Ai.Text = RatingNumber(ai);
            Player.TooltipText = playerHint;
            Ai.TooltipText = aiHint;
        }
    }

    private void MountRating(VBoxContainer main)
    {
        _ratingView = Vertical(main, 8);
        _ratingView.SizeFlagsVertical = Grow;
        var row = Row(_ratingView, 10);
        row.SizeFlagsVertical = Grow;
        _radar = new Godot.Panel {
            SizeFlagsHorizontal = Grow, SizeFlagsVertical = Grow, SizeFlagsStretchRatio = .628f,
            CustomMinimumSize = new Vector2(0, 245),
            MouseFilter = Control.MouseFilterEnum.Pass
        };
        _radar.AddThemeStyleboxOverride("panel", Box(Inner, Line, 1, 0));
        row.AddChild(_radar);
        _playerKey = Caption("玩家", PlayerGold, "金色实线代表本局实际表现。");
        _aiKey = Caption("AI", AiPurple, "紫色虚线代表 AI 第一推荐、战斗基准和本局共享的运气。");
        _decisionAxis = Axis("决策");
        _combatAxis = Axis("战斗");
        _luckAxis = Axis("运气");
        _radar.Draw += DrawRatingRadar;

        MountAchievements(row);
        // Keep progress in the free corner outside the radar ring.
        var progress = Vertical(_radar, 4);
        progress.AnchorLeft = .69f;
        progress.AnchorRight = 1;
        progress.GrowHorizontal = Control.GrowDirection.Begin;
        progress.MouseFilter = Control.MouseFilterEnum.Ignore;
        _analysisStatus = Label("", 15, Colors.White);
        _analysisStatus.AddThemeFontOverride("font", new FontVariation { BaseFont = _font, VariationEmbolden = .45f });
        _scoreStatus = Label("评分尚未确定", 13, new Color("ff7676"));
        foreach (var status in new[] { _analysisStatus, _scoreStatus })
        {
            status.Visible = false;
            status.MouseFilter = Control.MouseFilterEnum.Pass;
            status.HorizontalAlignment = HorizontalAlignment.Center;
            status.ClipText = false;
            status.TextOverrunBehavior = TextServer.OverrunBehavior.NoTrimming;
            progress.AddChild(status);
        }
        _radar.Resized += () =>
        {
            float scale = RatingScale(_radar.Size.X / 518, _radar.Size.Y);
            int Px(int n) => Mathf.RoundToInt(n * scale);
            progress.OffsetRight = -Px(12);
            progress.OffsetTop = Px(10);
            // Keep progress close to the analysis text above the tabs on wide screens.
            int statusSize = Math.Min(Px(13), _backgroundStatus.GetThemeFontSize("font_size") + 1);
            _analysisStatus.AddThemeFontSizeOverride("font_size", statusSize + 2);
            _scoreStatus.AddThemeFontSizeOverride("font_size", statusSize);
            LayoutRating();
        };

        Label Caption(string text, Color color, string hint = "", bool interactive = true)
        {
            var label = Label(text, 16, color);
            label.HorizontalAlignment = HorizontalAlignment.Center;
            label.VerticalAlignment = VerticalAlignment.Center;
            label.ClipText = false;
            label.TextOverrunBehavior = TextServer.OverrunBehavior.NoTrimming;
            label.TooltipText = hint;
            label.MouseFilter = interactive ? Control.MouseFilterEnum.Stop : Control.MouseFilterEnum.Ignore;
            if (interactive) label.MouseDefaultCursorShape = Control.CursorShape.Help;
            _radar.AddChild(label);
            return label;
        }

        RatingAxis Axis(string name) =>
            new(Caption(name, Ink, interactive: false), Caption("—", PlayerGold), Caption("—", AiPurple));
    }

    private void TickRating()
    {
        if (_tab != Tab.Rating || !_overlay.Visible || !_ratingView.Visible || _reviewedRun is not { } path) return;
        if (_dirty || _ratingState != RatingStateFor(path))
            RenderRating();
    }

    private enum RatingState { Final, Unfinished, Analyzing }

    // An interrupted preview may remain visible. A completed report can lack a
    // timestamp if saving failed, in which case only that exact instance counts.
    private bool HasCompletedReport(string path) =>
        _report is { } report && (report.SavedAt.Length > 0 ||
            (_saved.TryGetValue(path, out var saved) && ReferenceEquals(saved, report)));

    private RatingState RatingStateFor(string path)
    {
        bool pending = _combat is { Pending: > 0 } || _luck is { Pending: > 0 };
        bool analyzing = _analysisRun?.Key == path && _reportTask is { IsCompleted: false } && _pendingAnalysis == null;
        bool replaying = pending && _queueRun == path && !_paused &&
            (_scan is { IsCompleted: false } || _combatPanel.Running(path));
        if (analyzing || replaying || (pending && _browsePath == path)) return RatingState.Analyzing;

        return !HasCompletedReport(path) || pending || _pendingAnalysis?.Key == path || _queuedReport?.Key == path
            ? RatingState.Unfinished : RatingState.Final;
    }

    private void ShowRatingStatus(string path)
    {
        _ratingState = RatingStateFor(path);
        _analysisStatus.Visible = _scoreStatus.Visible = _ratingState != RatingState.Final;
        if (_ratingState == RatingState.Final) return;
        bool active = _ratingState == RatingState.Analyzing;
        _analysisStatus.Text = active ? "本局正在分析" : "本局尚未分析完成";
        _analysisStatus.AddThemeColorOverride("font_color", active ? PlayerGold : Colors.White);
        _analysisStatus.TooltipText = _scoreStatus.TooltipText =
            _combat is { Pending: > 0 } || _luck is { Pending: > 0 }
                ? $"等待 {_combat?.Pending} 场战斗结果，涉及 {_luck?.Pending} 个运气节点。" : "";
    }

    private void RenderRating()
    {
        _dirty = false;
        _decisions = _aiDecisions = _combat = _luck = null;
        if (_reviewedRun is not { } path) return;
        if (_report == null)
        {
            foreach (var axis in new[] { _decisionAxis, _combatAxis, _luckAxis })
                axis.Show(null, null, "", "");
            ShowAchievements(path, RunAchievements.None);
            ShowRatingStatus(path);
            LayoutRating();
            return;
        }
        _decisions = RunRating.Decisions(_report);
        _aiDecisions = RunRating.Decisions(_report, aiFirst: true);
        _combat = RunRating.Combat(Battles(_report), Lookup);
        _luck = RunRating.Luck(_report, Lookup);
        _decisionAxis.Show(_decisions.Score, _aiDecisions.Score,
            "玩家决策\n" + _decisions.Coverage("次"), "AI 一选\n" + _aiDecisions.Coverage("次"));
        _combatAxis.Show(_combat.Score, RunRating.CombatBaseline,
            "玩家战斗\n" + _combat.Coverage("场"), $"AI 战斗基准固定为 {RunRating.CombatBaseline} 分。");

        string luckHint = "双方共享运气  ·  50 分为中性\n" + _luck.Coverage("次");
        if (_luck.Count > 0)
            luckHint += "\n\n各项对运气分的贡献（限分前）\n" +
                string.Join("\n", _luck.LuckParts.Select(p => $"{p.Name}  ·  {p.Count} 次    " +
                    (p.Count == 0 ? "—" : p.Points.ToString("+0.0;-0.0;0.0", CultureInfo.InvariantCulture))));
        _luckAxis.Show(_luck.Score, _luck.Score, luckHint, luckHint);

        ShowRatingStatus(path);
        var earned = HasCompletedReport(path)
            ? RunRating.Earned(_report, _decisions, _aiDecisions, _combat, _luck)
            : RunAchievements.None;
        ShowAchievements(path, earned);
        LayoutRating();

        (JsonElement, string?) Lookup(int floor)
        {
            if (_report.OldReplay) return (default, "重放版本已变更，请重新生成报告");
            var key = (path, floor, 1);
            if (_errorsAB.ContainsKey(key)) return (default, "重放未核实");
            if (_resultsAB.TryGetValue(key, out var result)) return (result, null);
            if (InventoryError(path).Length > 0) return (default, "无法读取战斗录制");
            if (RecordedFor(path) is { } recorded && !recorded.ContainsKey(floor)) return (default, "缺少战斗录制");
            if (_useAiow && RecordedFor(path) != null) return (default, "缺少已核实的 AIow 战斗结果");
            return default;
        }
    }
}
