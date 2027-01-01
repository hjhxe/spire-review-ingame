using Godot;

namespace SpireReviewInGame;

internal sealed partial class ReviewView
{
    private HBoxContainer _reportChooser = null!;
    private OptionButton _reportMenu = null!;

    // This selector belongs to the run, outside every tab. Selecting an empty
    // slot offers an explicit action rather than starting or cancelling a job.
    private void MountReportMenu(HBoxContainer header)
    {
        _reportChooser = Row(header, 7);
        header.MoveChild(_reportChooser, 3);
        var caption = TextCell(_reportChooser, "本局报告", 16, Gold, 68);
        _reportMenu = Menu(_reportChooser, new[] { "SpireNet 报告", "AIow 报告" }, 0,
            index => ChooseReport(index == 1), 210);
        _reportMenu.AccessibilityName = "切换本局报告";
        _reportMenu.TooltipText = "同一局可以分别生成两份报告。切换报告可查看对应的曲线、战斗和评价，不会打断正在进行的分析。";
        _reportChooser.Hide();

        // Keep the full report name even on smaller windows with the queue,
        // update notice and diagnostics button all visible. Only the redundant
        // caption, spacing and queue progress width need to shrink.
        void FitHeader()
        {
            var width = _tree.Root.GetVisibleRect().Size.X * .93f - 38;
            caption.Visible = width >= 1230;
            header.AddThemeConstantOverride("separation", width < 1230 ? 6 : 12);
            _autoInfo.CustomMinimumSize = new Vector2(width < 1050 ? 142 : width < 1230 ? 216 : 260, 0);
        }
        header.Resized += FitHeader;
        FitHeader();
    }

    private void UpdateReportMenu(RunChoice? selected)
    {
        _reportChooser.Visible = selected is { SupportsAiow: true } && selected.Key == _reviewedRun;
        if (!_reportChooser.Visible || selected == null) return;
        for (int i = 0; i < 2; ++i)
        {
            var entry = selected.ForReport(i == 1);
            string status = entry.Key == _pendingAnalysis?.Key || entry.Key == _queuedReport?.Key ? "等待中" :
                entry.Key == _analysisRun?.Key ? "分析中" :
                entry.Key == _readRun?.Key ? "读取中" :
                _saved.TryGetValue(entry.Key, out var saved) ? saved.OldReplay ? "只读" :
                    saved.SavedAt.Length == 0 ? "未保存" : "已生成" :
                entry.NeedsCardRebuild ? "待更新" :
                _analysisIssues.ContainsKey(entry.Key) ? "未完成" :
                entry.ReportFormat > 0 ? "已生成" : "未生成";
            _reportMenu.SetItemText(i, $"{entry.ReportName} · {status}");
        }
        _reportMenu.Select(selected.Aiow ? 1 : 0);
    }

    private bool _useAiow => RunChoice.IsAiow(_reviewedRun);
    private bool CanRequestBattle => !_combatPanel.ManualBusy && !ViewingOtherRun && !_analysisBlocked &&
        _browseRead == null && _run != null && _run == _reviewedRun && SelectedRun?.Key == _run &&
        _report is { OldReplay: false } && (!_useAiow || (_reportTask == null && _report.ReportModelHash is { Length: 64 }));

    private string AiowStatus(Position hand)
    {
        if (hand.CombatSequence == null) return "临时操作没有对应的 AIow 估值。";
        return RecommendationProgress() ?? (hand.ReplayStatus is "" or "正在核对实战操作"
            ? "本手没有可核对的 AIow 推荐。" : hand.ReplayStatus);
    }
}
