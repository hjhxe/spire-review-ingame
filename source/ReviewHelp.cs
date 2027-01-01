namespace SpireReviewInGame;

// Bundled with the mod so the help always describes the installed analysis rules.
internal static class ReviewHelp
{
    public static readonly (string Term, string Definition)[] Concepts =
    {
        ("预计胜率", "AI 根据当前局面估算的通关概率。"),
        ("胜率变化", "本局实际发生的选择或战斗前后的胜率变化。"),
        ("选择损失", "最佳选项与玩家实际选择之间的预计胜率差距。"),
    };

    internal enum Illustration { None, AiWeight, ChoiceLoss, Legend }
    internal sealed record HelpItem(string Question, (string Text, string? Note)[] Sections,
        Illustration Example = Illustration.None)
    {
        public HelpItem(string question, string answer, Illustration example = Illustration.None)
            : this(question, [(answer, null)], example) { }
    }

    public static readonly HelpItem[] Questions =
    {
        new("如何查看同一局的两份报告？",
            "打开 0.15 录制的对局，在顶部「本局报告」选择 SpireNet 报告或 AIow 报告。已生成的报告可以直接查看，曲线、战斗和评价会一起切换。\n\n" +
            "选中未生成的报告后，点击左下角「生成报告」。同局另一份还在分析时，点「接着生成」即可排队，点「取消排队」只会取消等待中的报告。重新生成只更新当前这份。\n\n" +
            "AIow 报告需要本机有原版 AIow 0.1.1。已保存的报告可独立打开，缺少对应模型时无法追加战斗模拟和选牌分析。"),
        new("为什么选择了胜率最高的选项，胜率仍然下降？",
            "最佳选择也可能面临不利的局面或随机结果。\n\n" +
            "例如，选择前胜率为 85%，你选择了预计胜率最高的选项（83%），但随机获得的遗物并不理想，最终胜率为 78%。\n\n" +
            "此时胜率下降了 7 个百分点，选择损失为 0。"),
        new("存在二次选择时，如何计算选择损失？",
            "部分操作包含两层选择。\n" +
            "在火堆，先决定是否锻造，再决定锻造哪张牌。在商店，先决定是否删牌，再决定删除哪张牌。\n" +
            "复盘会分别计算这两次选择造成的损失。\n\n" +
            "以火堆为例，假设你选择了锻造 B，各项预计胜率如下。", Illustration.ChoiceLoss),
        new("为什么有些节点可以点击「分析全部选牌」？",
            "为缩短整局分析时间，涉及锻造、删牌等二次选择时，初版仅评估玩家实选与 AI 首选的卡牌。若两者相同，则仅评估一张。\n\n" +
            "整局分析完成后，点击「分析全部选牌」，即可逐一评估该节点下的所有可选卡牌，重新计算选择损失并更新恶手排行。"),
        new("节点详情中的颜色和菱形表示什么？",
            "下面用一组示例胜率说明这四种标记。", Illustration.Legend),
        new("为什么 AI 一选不一定是胜率最高的选项？",
            "AI 做出选择时，会根据当前局面直接判断，而不会提前模拟每个选项的结果，因此它的判断也可能存在偏差。",
            Illustration.AiWeight),
        new("战斗复盘页面的 AI 决策和 AI 托管有什么区别？",
            "「AI 决策」根据你在本回合开始时的实战状态和手牌，独立模拟这一回合的打法。\n\n" +
            "「AI 托管」从你指定的回合开始接管战斗，直到战斗结束。这里展示的是 AI 在当前回合的打法。\n\n" +
            "例如，在右侧选择「从 T1 起」重打，AI 就会接管整场战斗。查看第 3 回合时，「AI 决策」依据的是你打完前两回合后的局面，「AI 托管」依据的则是 AI 自己打完前两回合后的局面。"),
        new("运气、决策和战斗是怎么评分的？",
        [
            ("运气　50 分为中性。战斗、翻牌、事件和商店的胜率变化与各自基准比较。\n" +
             "随机结果按实际胜率与预期胜率的差值计分。",
             "这项评分是否能反映实际情况，我们还在测试中。"),
            ("决策　将你的选择与当前局面下预计胜率最高的选项比较。胜率损失越小，得分越高。",
             "得分高于 AI，表示按预计胜率衡量，你本局的选择整体优于 AI 一选，但不能 100% 证明你的决策水平更高，" +
             "因为我们发现过少量证据表明，有时预计胜率更高的选项，实际表现可能劣于预计胜率较低的 AI 一选。\n" +
             "即使决策分很低，也不代表你的选择一定很糟糕，因为 AI 可能会低估某些流派的胜率，比如静默猎手的小刀流。"),
            ("战斗　以 AI 战斗结果为 100 分基准，逐场比较双方的通关率损失。超过 100 分表示整体优于 AI。",
             "这项评分比较准确。"),
        ]),
        new("为什么有些选项模拟 4 次，有些模拟 32 次？",
            "每个选项首先模拟 4 次。如果各自的模拟过程和结果始终一致，就会提前结束。\n\n" +
            "如果出现波动，则根据选项之间的差距和波动程度，逐步增加模拟次数。\n\n" +
            "4 次 → 8 次 → 16 次 → 32 次\n\n" +
            "结果越稳定，越容易判断细微的胜率差距。结果波动越大，判断优劣所需的胜率差距也就越大。"),
        new("分析速度太慢怎么办？",
            "1. 加快分析速度\n" +
            "SpireNet 报告不开加速时，复盘一局约需 3～5 分钟，每项加速可将对应部分的分析时间缩短约 1 分钟。\n" +
            "点击右上角齿轮进入「设置」。「整局复盘加速」同时分析两个楼层，从下次分析起生效。" +
            "「战斗复盘加速」让 0.15 录制同时分析两场战斗。内存不足或 CPU 持续繁忙时，本次改为逐场分析。两项可以分别开启。AIow 报告逐项处理，不使用这两项加速。\n\n" +
            "2. 切换到其他对局\n" +
            "整局或战斗还在分析时，单击其他对局只查看已有结果。点击左下角的「改为分析这局」，才会停止原局的整局和战斗分析，继续计算所选对局缺少的结果。"),
        new("什么是「暂无法确定优劣」和「保守」？",
            "「暂无法确定优劣」\n不同选项的模拟胜率差距很小，小到不足以判断是否有更好的选择，因此不计入恶手排行。\n\n" +
            "「保守」\n能够确认存在更好的选择，但难以确定哪个选项最佳。扣除一定的模拟波动余量后，按保守计算的选择损失计入恶手排行。"),
    };

    public const string WeightExample = "以火堆锻造为例。";
    public const string WeightComparison = "AI 更倾向于锻造 A，但分别模拟两种选择后，发现锻造 B 的预计胜率更高。";
    public const string WeightConclusion = "因此，如果你选择了锻造 A，即使与 AI 首选一致，仍然会产生 3 个百分点的选牌损失。";

    public const string LossSteps =
        "第一次选择　是否应该锻造？即使锻造最好的牌，预计胜率也只有 78%，比休息低 2 个百分点。\n" +
        "第二次选择　应该锻造哪张牌？你选择了锻造 B，比锻造 A 又损失了 3 个百分点。";
    public const string LossTotal = "最终选择损失 = 2 + 3 = 5 个百分点。";
    public const string LossNote = "两次选择的损失合并计算，在恶手排行中只计入一次。";

    public static readonly (string Role, double Win, string Meaning) Played =
        ("实选预期", .80, "金色标出你选的操作。这里显示它的模拟平均胜率。");
    public static readonly (string Role, double Win, string Meaning) Actual =
        ("└实际结果", .76, "蓝色显示本局实际结算后的预计胜率。");
    public static readonly (string Role, double Win, string Meaning) Best =
        ("备选预期", .83, "菱形标出已比较操作中预计胜率最高的一项。");
    public static readonly (string Role, double Win, string Meaning) Recommended =
        ("购买充电", .81, "紫色「AI 一选」标出首选操作，展开该操作后改为标出首选卡牌。");
    public static string LegendNote(string actual) =>
        $"即使「{actual}」显示的胜率最高，绿色菱形也不会标在这一行。" +
        "因为复盘采用 NoSL（不读档重来）的视角，只比较做决定时各选项的预计胜率。\n\n" +
        "例如，你选择了「随机获得一件遗物」，这次恰好拿到一件很适合当前牌组的遗物，胜率大幅上升。" +
        "但同一个选项也可能给你一件几乎派不上用场的遗物。综合各种可能的结果，这个选项的平均胜率未必最高。";
    public const string Note = "AI 估值仅供复盘参考，不能完全反映决策的实际价值。";
}
