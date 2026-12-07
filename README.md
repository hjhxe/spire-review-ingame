# 尖塔复盘 · Spire Review In-Game

**按自己的思路打完一局，再用 AI 复盘。** 尖塔复盘是《杀戮尖塔 2》的游戏内 Mod，让你保留自己探索、判断和做决定的乐趣，同时在打完后学习 AI 怎么处理同样的局面。

**当前版本 `v0.10.7`** · Windows x64 · 游戏 `v0.114.0` · SpireAdvisor `1.7.4`

## 为什么做这个 Mod

- **开着实时建议，容易被 AI 带着走。** 一看到推荐牌或推荐路线，自己的思路就容易被打断。很多时候，还没想清楚自己为什么要这么打，就已经照着建议选了。
- **靠自己打完一局，光凭回忆又很难找出问题。** 你可能记得最后死在哪一战，却很难判断真正拉开差距的是那场战斗，还是前面的某次选卡、选路或购物。
- **尖塔复盘把学习放到打完以后。** 对局中可以关掉 AI 建议，让工具在后台记录。结束后，再从自己做过的决定里挑出值得回看的几个，比较实选和其他选项。这样既能完整体验自己打牌的过程，也能把复盘学到的东西带到下一局。

## 支持的功能

- **查看整局胜率曲线。** 看预计通关率如何随对局推进而变化。
- **查看每次选择和战斗的胜率变化。** 逐个查看选牌、火堆、事件等选择，以及每场战斗前后的预计通关率。
- **查看局外恶手排行。** 按胜率降幅排序，找出掉胜率最多的几次选牌、选路、先古遗物或事件选择。
- **比较备选选项。** 看换一张牌、走另一条路、选另一个先古遗物或事件选项，预计通关率比实选高或低多少。
- **查看战斗内恶手（正在完善中）。** 回看哪一手出牌可能有更好的打法。

## 安装

### 一键安装（Windows）

确认 SpireAdvisor 1.7.4、SpireNet v2.2 模型和带 `numpy`、`torch` 的 Python 3.11+ 已就绪，完全退出游戏，然后按 `Win+R`，粘贴下面这一行并回车。脚本会从 GitHub 下载最新安装包、校验并安装；结束前窗口会停住等你按回车。

```text
powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://github.com/hjhxe/spire-review-ingame/releases/latest/download/install.ps1 | iex"
```

以后新版本也用同一行命令：脚本总是安装最新发布的版本。

### 让 AI 帮你安装

把下面整段复制给能操作你电脑的 AI Agent。它会下载依赖、完成安装，并验证能否打开复盘。

```text
请在我的 Windows 电脑上安装「尖塔复盘 v0.10.7」。先确认《杀戮尖塔 2》版本是 v0.114.0，再按顺序完成以下步骤。

1. 下载 SpireAdvisor 1.7.4，把解压后的 SpireAdvisor 文件夹放进游戏的 mods 目录，在游戏内启用它。
   https://github.com/YuuLuo/spire-advisor/releases/tag/v1.7.4
2. 下载 SpireNet v2.2 的六角色模型整包，把解压出的 .pt 文件放入 %LOCALAPPDATA%\SpireAdvisor\models\。
   https://github.com/YuuLuo/spirenet/releases/tag/v2.2
3. 准备带 numpy 和 torch 的 Python 3.11 或更新版本。完全退出游戏，下载并解压尖塔复盘安装包，运行 Install-InGame-Review.cmd。
   https://github.com/hjhxe/spire-review-ingame/releases/tag/v0.10.7

请直接完成下载和安装，最后启动游戏，按 F4 验证复盘能打开。需要我亲自确认时，只告诉我当前要点哪里，等我完成后继续。
```

### 手动安装

1. **安装 SpireAdvisor。** 下载 `SpireAdvisor-v1.7.4-STS2-v0.114.0.zip`，解压后把 `SpireAdvisor` 文件夹放进游戏目录下的 `mods`。启动游戏，在设置中启用 Mod 和 SpireAdvisor。[SpireAdvisor 1.7.4 下载页](https://github.com/YuuLuo/spire-advisor/releases/tag/v1.7.4)
2. **放入 SpireNet 模型。** 下载常玩的角色对应的 `.pt` 文件，也可以下载六角色整包。把解压得到的 `.pt` 文件放进 `%LOCALAPPDATA%\SpireAdvisor\models\`。在 SpireAdvisor 界面点「打开模型目录」也能找到它。后台模拟用的 SpireHost 已随尖塔复盘安装包提供。[SpireNet v2.2 下载页](https://github.com/YuuLuo/spirenet/releases/tag/v2.2)
3. **准备 Python。** 使用 Python 3.11 或更新版本，并在同一个环境里安装 `numpy` 和 `torch`。有多个 Python 环境时，可以用 `SPIRE_REVIEW_PYTHON` 指定要用的 `python.exe`。
4. **安装尖塔复盘。** 完全退出游戏，下载并解压 `SpireReview-InGame-v0.10.7.zip`，双击 `Install-InGame-Review.cmd`。安装器会从 Steam 查找游戏，也可以用 `SPIRE_REVIEW_GAME` 指定游戏目录。[尖塔复盘 v0.10.7 下载页](https://github.com/hjhxe/spire-review-ingame/releases/tag/v0.10.7)

### 打开复盘

从 Steam 启动游戏。打完一局后，在主菜单按 **F4** 或点击「尖塔复盘」，选中对局，再点「打开这局」。再次打开同一局会读取已保存的分析。点「重新分析」可以更新结果。

## 本地数据

分析使用本地 SpireAdvisor。房间存档副本保存在 `%LOCALAPPDATA%\SpireReview\checkpoints`，复盘结果保存在 `%LOCALAPPDATA%\SpireReview\reports`。升级时，旧 Mod 和配置会备份到游戏目录下的 `SpireReviewBackups`。

## 源码和更新

- `source/` 包含游戏内界面、录制和 SpireHost 扩展。
- `SpireReviewInGame/bridge/` 包含分析、备选估值和复盘保存逻辑。
- `tools/package_windows.py` 用于生成 Windows 安装 ZIP。
- [设计准则](DESIGN.md) 说明取舍：录制数据只是测试样本，能力优先做成通用机制。

项目在 `main` 分支维护。每个版本单独打标签并发布安装包，包内版本号从 Mod 清单读取。[构建说明](BUILDING.md) · [更新记录](CHANGELOG.md)

项目采用 MIT 许可证。离线房间模拟基于 SpireNet v2.2，上游 MIT 许可随源码和安装包分发。[项目许可证](LICENSE) · [SpireNet 许可证](third_party/SpireNet-LICENSE.txt)
