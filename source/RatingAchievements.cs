using System.Collections.Generic;
using Godot;

namespace SpireReviewInGame;

internal sealed partial class ReviewView
{
    private sealed record AchievementRow(RunAchievements Id, VBoxContainer Section, Button Title,
        MarginContainer ConditionInset, Label Condition, MarginContainer Details, Label Description)
    {
        public void SetExpanded(bool open)
        {
            Title.SetPressedNoSignal(open);
            ConditionInset.Visible = Details.Visible = open;
        }
    }

    private readonly List<AchievementRow> _achievements = new();
    private ScrollContainer _achievementScroll = null!;
    private string? _achievementRun;

    private void MountAchievements(HBoxContainer row)
    {
        const int titleSize = 15, titleHeight = 38;
        // Keep this column in the layout even when the entire list is hidden.
        var column = new Control {
            SizeFlagsHorizontal = Grow, SizeFlagsStretchRatio = .372f,
            MouseFilter = Control.MouseFilterEnum.Ignore
        };
        row.AddChild(column);
        _achievementScroll = new ScrollContainer {
            HorizontalScrollMode = ScrollContainer.ScrollMode.Disabled, FollowFocus = true, Visible = false
        };
        _achievementScroll.AddThemeStyleboxOverride("panel", new StyleBoxEmpty());
        column.AddChild(_achievementScroll);
        Fill(_achievementScroll);
        var margin = new MarginContainer { SizeFlagsHorizontal = Grow };
        _achievementScroll.AddChild(margin);
        var list = Vertical(margin, 0);

        Add(RunAchievements.Decisions, "推荐已更新", "决策评分超过 AI", "我现在也推荐这个选项。\n请忽略修改时间。");
        Add(RunAchievements.Combat, "优质训练样本", "战斗评分超过 AI", "刚才那一手，能再演示一遍吗？");
        Add(RunAchievements.BadLuck, "一切正常", "运气评分低于 30", "随机数生成器已通过全部检测。\n坦白说，我也希望它坏了。");
        Add(RunAchievements.Comeback, "严谨的措辞", $"胜率曾低于 {RunRating.ComebackThresholdPercent}%，最终通关", "我一直认为你有机会。");

        _achievementScroll.Resized += () =>
        {
            var size = _achievementScroll.Size;
            float scale = RatingScale(size.X / 307, size.Y);
            int Px(int n) => Mathf.RoundToInt(n * scale);
            void FontSize(Control c, int n) => c.AddThemeFontSizeOverride("font_size", Px(n));
            bool narrow = size.X < Px(285);
            int padding = Px(narrow ? 8 : 12);
            margin.AddThemeConstantOverride("margin_left", padding);
            margin.AddThemeConstantOverride("margin_right", padding);
            foreach (var entry in _achievements)
            {
                entry.Title.CustomMinimumSize = new Vector2(0, Px(titleHeight));
                FontSize(entry.Title, titleSize);
                FontSize(entry.Condition, 12);
                FontSize(entry.Description, 14);
                int nameWidth = Mathf.CeilToInt(_font.GetStringSize(entry.Title.Text, fontSize: Px(titleSize)).X);
                entry.ConditionInset.AddThemeConstantOverride("margin_left", nameWidth + Px(narrow ? 6 : 8));
                entry.ConditionInset.AddThemeConstantOverride("margin_right", Px(narrow ? 16 : 21));
                entry.Details.AddThemeConstantOverride("margin_top", Px(3));
                entry.Details.AddThemeConstantOverride("margin_bottom", Px(12));
            }
        };

        void Add(RunAchievements id, string name, string condition, string description)
        {
            var section = Vertical(list, 0);
            // The button spans the row. The condition can wrap between the name and chevron.
            var summary = new MarginContainer();
            section.AddChild(summary);
            var title = Button(name);
            title.Alignment = HorizontalAlignment.Left;
            title.ToggleMode = true;
            title.MouseDefaultCursorShape = Control.CursorShape.PointingHand;
            foreach (string state in new[] { "normal", "hover", "pressed", "hover_pressed" })
                title.AddThemeStyleboxOverride(state, new StyleBoxEmpty());
            title.AddThemeColorOverride("font_color", Gold);
            title.AddThemeColorOverride("font_hover_color", PlayerGold);
            title.AddThemeColorOverride("font_pressed_color", PlayerGold);
            title.AddThemeColorOverride("font_hover_pressed_color", PlayerGold);
            // Keep the keyboard focus outline, but don't leave it around a clicked title.
            title.GuiInput += input =>
            {
                if (input is InputEventMouseButton { ButtonIndex: MouseButton.Left, Pressed: false })
                    title.CallDeferred(Control.MethodName.ReleaseFocus);
            };
            title.Draw += () =>
            {
                float s = title.CustomMinimumSize.Y / titleHeight;
                var at = new Vector2(title.Size.X - 6 * s, title.Size.Y / 2).Round();
                bool open = title.ButtonPressed;
                var edge = (open ? Vector2.Right : Vector2.Down) * (4 * s);
                var tip = (open ? Vector2.Down : Vector2.Right) * (2 * s);
                title.DrawPolyline([at - tip - edge, at + tip, at - tip + edge], open ? PlayerGold : Muted, 1.4f * s, true);
            };
            summary.AddChild(title);
            var inset = new MarginContainer { MouseFilter = Control.MouseFilterEnum.Ignore };
            summary.AddChild(inset);
            var rule = Label(condition, 12, Muted, wrap: true);
            rule.HorizontalAlignment = HorizontalAlignment.Right;
            rule.VerticalAlignment = VerticalAlignment.Center;
            inset.AddChild(rule);
            var details = new MarginContainer();
            section.AddChild(details);
            var flavor = Label(description, 14, Ink, wrap: true);
            details.AddChild(flavor);
            var entry = new AchievementRow(id, section, title, inset, rule, details, flavor);
            entry.SetExpanded(false);
            _achievements.Add(entry);
            title.Pressed += () =>
            {
                foreach (var other in _achievements)
                    other.SetExpanded(other.Title == title && title.ButtonPressed);
                if (title.ButtonPressed)
                    _achievementScroll.CallDeferred(ScrollContainer.MethodName.EnsureControlVisible, section);
            };
        }
    }

    private void ShowAchievements(string path, RunAchievements earned)
    {
        bool changed = _achievementRun != path;
        _achievementRun = path;
        if (changed) _achievementScroll.ScrollVertical = 0;
        foreach (var entry in _achievements)
        {
            bool visible = earned.HasFlag(entry.Id);
            entry.Section.Visible = visible;
            if (changed || !visible) entry.SetExpanded(false);
        }
        _achievementScroll.Visible = earned != RunAchievements.None;
    }
}
