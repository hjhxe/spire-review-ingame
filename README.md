# 尖塔复盘 · Spire Review In-Game

**按自己的思路打完一局，再用 AI 复盘。** 尖塔复盘是《杀戮尖塔 2》的游戏内 Mod，让你保留自己探索、判断和做决定的乐趣，同时在打完后学习 AI 怎么处理同样的局面。

**当前版本 `v0.15.2`** · Windows x64 · 游戏 `v0.115.0` · SpireAdvisor `1.9.0`

**开发测试版：** 希望提前体验新功能或参与测试的用户，可以前往 [dev 分支](https://github.com/hjhxe/spire-review-ingame/tree/dev) 下载源码并自行构建。开发版本很可能存在尚未修复的问题，普通用户建议使用正式版。

[下载正式版](https://github.com/hjhxe/spire-review-ingame/releases/tag/v0.15.2) · [安装与更新](#安装与更新) · [打开复盘](#打开复盘)

## 为什么做这个 Mod

- **开着实时建议，容易被 AI 带着走。** 一看到推荐牌或推荐路线，自己的思路就容易被打断。很多时候，还没想清楚自己为什么要这么打，就已经照着建议选了。
- **靠自己打完一局，光凭回忆又很难找出问题。** 你可能记得最后死在哪一战，却很难判断真正拉开差距的是那场战斗，还是前面的某次选卡、选路或购物。
- **尖塔复盘把学习放到打完以后。** 对局中可以关掉 AI 建议，让工具在后台记录。结束后，再从自己做过的决定里挑出值得回看的几个，比较实选和其他选项。这样既能完整体验自己打牌的过程，也能把复盘学到的东西带到下一局。

## 支持的功能

### 整局复盘

- **查看整局胜率曲线。** 看预计通关率如何随对局推进而变化。
- **查看每次选择和战斗的胜率变化。** 逐个查看选牌、火堆、事件等选择，以及每场战斗前后的预计通关率。
- **查看局外恶手排行。** 按选择损失排序，找出选牌、选路、购物或事件中最值得回看的几次决定。
- **比较备选选项。** 看换一张牌、走另一条路、选另一个先古遗物或事件选项，预计通关率比实选高或低多少。
- **回档重选。** 回到之前的房间，重新选牌、购物或做出其他选择。

### 战斗复盘

- **逐手回看战斗。** 查看每一手操作前的敌我状态、敌人意图、手牌、药水、遗物和牌堆，以及实选和 AI 推荐。
- **比较每回合的打法。** 看同样的局面、同样的手牌，AI 会怎么打，和自己的打法有什么不同。
- **让 AI 托管战斗。** 让 AI 从指定回合打到战斗结束，比较自己和 AI 最后剩多少血。
- **回档重打。** 回到任意一个已记录的回合或某一手操作前，亲自尝试不同的打法。

### 评价

- **查看本局评分。** 通过雷达图查看决策、战斗和运气三项评分，比较自己和 AI 的表现。

## 安装与更新

首次使用可以让 AI 帮你安装，也可以按下面的步骤手动安装。已经能正常使用尖塔复盘的玩家，直接看「一键更新」。

### 让 AI 帮你安装

把下面整段复制给能操作你电脑的 AI 助手：

```text
请在我的 Windows 电脑上安装「尖塔复盘 v0.15.2」。先确认《杀戮尖塔 2》版本为 v0.115.0，再依次完成以下操作。已经装好且版本符合的组件直接沿用。

1. 安装 SpireAdvisor 1.9.0。下载安装包并解压，把 SpireAdvisor 文件夹放进游戏的 mods 目录。启动游戏，在设置中启用 Mod 和 SpireAdvisor。
   https://github.com/YuuLuo/spire-advisor/releases/tag/v1.9.0

2. 下载 SpireNet v2.2 六角色模型整包，把解压得到的 .pt 文件放进 %LOCALAPPDATA%\SpireAdvisor\models\。
   https://github.com/YuuLuo/spirenet/releases/tag/v2.2

3. 准备 Python 3.11 或更新版本，在同一个 Python 环境里安装 numpy 和 torch，并确认两者都能导入。

4. 完全退出游戏，下载并解压 SpireReview-InGame-v0.15.2.zip，运行 Install-InGame-Review.cmd。
   https://github.com/hjhxe/spire-review-ingame/releases/tag/v0.15.2

请直接完成下载和安装，最后从 Steam 启动游戏，在主菜单按 F4，确认能打开尖塔复盘。如果某一步需要我亲自操作，只告诉我当前要点哪里，等我完成后继续。
```

### 手动安装

1. **安装 SpireAdvisor。** 下载 `SpireAdvisor-v1.9.0-STS2-v0.115.0.zip`，解压后把 `SpireAdvisor` 文件夹放进游戏的 `mods` 目录。启动游戏，在设置中启用 Mod 和 SpireAdvisor。[下载 SpireAdvisor 1.9.0](https://github.com/YuuLuo/spire-advisor/releases/tag/v1.9.0)
2. **放入 SpireNet 模型。** 下载常玩角色的模型或六角色整包，把 `.pt` 文件放进 `%LOCALAPPDATA%\SpireAdvisor\models\`。也可以在 SpireAdvisor 界面点击「打开模型目录」。后台模拟使用的 SpireHost 已包含在尖塔复盘安装包中。[下载 SpireNet v2.2 模型](https://github.com/YuuLuo/spirenet/releases/tag/v2.2)
3. **准备 Python。** 使用 Python 3.11 或更新版本，并在同一个 Python 环境里安装 `numpy` 和 `torch`。如果电脑上有多个 Python 环境，可以用环境变量 `SPIRE_REVIEW_PYTHON` 指定要用的 `python.exe`。
4. **安装尖塔复盘。** 完全退出游戏，下载并解压 `SpireReview-InGame-v0.15.2.zip`，双击 `Install-InGame-Review.cmd`。安装器会从 Steam 查找游戏，也可以用环境变量 `SPIRE_REVIEW_GAME` 指定游戏目录。[下载尖塔复盘 v0.15.2](https://github.com/hjhxe/spire-review-ingame/releases/tag/v0.15.2)

### 一键更新（Windows）

更新前，请先确认游戏为 **v0.115.0**、SpireAdvisor 为 **1.9.0**。已安装过旧版尖塔复盘的玩家可直接一键更新，无需卸载。完全退出游戏，按 `Win + R`，粘贴下面这行命令并回车。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://github.com/hjhxe/spire-review-ingame/releases/latest/download/install.ps1 | iex"
```

看到「安装完成」后，按回车关闭窗口，重新启动游戏。以后更新尖塔复盘也可以用同一条命令，它会下载并安装最新发布的版本。

也可以直接下载 [v0.15.2 安装包](https://github.com/hjhxe/spire-review-ingame/releases/download/v0.15.2/SpireReview-InGame-v0.15.2.zip)，解压后双击 `Install-InGame-Review.cmd`。

### 打开复盘

从 Steam 启动游戏。打完一局后，在主菜单按 **F4** 或点击「尖塔复盘」，单击左侧的一局即可打开。已有结果会直接显示；没有结果且后台空闲时，会开始分析。需要重算当前查看的对局时，点击「重新分析」。

分析时可以继续点击其他对局。已有结果的对局可以直接查看；没有结果的对局会显示提示，同时保留原任务的分析进度。点击「改为分析这局」后，程序会先停止原任务，再开始所选对局。切回正在分析的对局，可以看到最新结果。同一时间只分析一局，各局结果分别显示。

## 本地数据

复盘使用本机的 SpireAdvisor。主要数据保存在 `%LOCALAPPDATA%\SpireReview` 下。

| 目录或文件 | 内容 |
| --- | --- |
| `recordings`、`run-journal.jsonl` | 每局的录制标记、实际操作和存读档记录 |
| `observations`、`checkpoints` | 模型使用的局面数据和房间存档副本 |
| `reports`、`decision-results`、`combat-cache` | 复盘报告、实战 AI 结果和战斗重放缓存 |
| `practice` | 独立的练习存档 |
| `run-filters.json`、`updates.json` | 对局筛选、更新检查记录和提醒偏好 |
| `diagnostics` | 安装、启动及战斗重放的诊断记录 |

升级时，旧 Mod 和配置会备份到游戏目录下的 `SpireReviewBackups`。

## 源码和更新

- `source/` 包含游戏内界面、录制和 SpireHost 扩展。
- `SpireReviewInGame/bridge/` 包含分析、备选估值和复盘保存逻辑。
- `tools/package_windows.py` 用于生成 Windows 安装 ZIP。
- [设计准则](DESIGN.md) 介绍了项目如何使用录制样本验证通用的复盘规则。

正式版在 [main 分支](https://github.com/hjhxe/spire-review-ingame/tree/main) 发布。想提前体验新功能，可以使用 [dev 分支](https://github.com/hjhxe/spire-review-ingame/tree/dev) 的源码自行构建开发测试版。[构建说明](BUILDING.md) · [更新记录](CHANGELOG.md)

项目采用 MIT 许可证。离线房间模拟基于 SpireNet v2.2，随包的 SpireHost 更新了观测编码，以匹配 SpireAdvisor 1.9.0。相关 MIT 许可随源码和安装包分发。[项目许可证](LICENSE) · [SpireNet 许可证](third_party/SpireNet-LICENSE.txt) · [SpireAdvisor 许可证](third_party/SpireAdvisor-LICENSE.txt)
