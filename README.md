# 尖塔复盘 · Spire Review In-Game

**按自己的思路打完一局，再用 AI 复盘。** 尖塔复盘是《杀戮尖塔 2》的游戏内 Mod，让你保留自己探索、判断和做决定的乐趣，同时在打完后学习 AI 怎么处理同样的局面。

**当前版本 `v0.10.8`** · Windows x64 · 游戏 `v0.114.0` · SpireAdvisor `1.7.4`

## 为什么做这个 Mod

- **开着实时建议，容易被 AI 带着走。** 一看到推荐牌或推荐路线，自己的思路就容易被打断。很多时候，还没想清楚自己为什么要这么打，就已经照着建议选了。
- **靠自己打完一局，光凭回忆又很难找出问题。** 你可能记得最后死在哪一战，却很难判断真正拉开差距的是那场战斗，还是前面的某次选卡、选路或购物。
- **尖塔复盘把学习放到打完以后。** 对局中可以关掉 AI 建议，让工具在后台记录。结束后，再从自己做过的决定里挑出值得回看的几个，比较实选和其他选项。这样既能完整体验自己打牌的过程，也能把复盘学到的东西带到下一局。

## 支持的功能

- **查看整局胜率曲线。** 看预计通关率如何随对局推进而变化。
- **查看每次选择和战斗的胜率变化。** 逐个查看选牌、火堆、事件等选择，以及每场战斗前后的预计通关率。
- **查看局外恶手排行。** 按胜率降幅排序，找出掉胜率最多的几次选牌、选路、先古遗物或事件选择。
- **比较备选选项。** 看换一张牌、走另一条路、选另一个先古遗物或事件选项，预计通关率比实选高或低多少。
- **查看战斗内恶手（正在完善中）。** 回看哪一手出牌可能有更好的打法。逐手曲线用竖线分隔各场战斗。

## 安装与更新

首次使用可以让 AI 帮你安装，也可以按下面的步骤手动安装。已经能正常使用尖塔复盘的玩家，直接看「一键更新」。

### 让 AI 帮你安装

把下面整段复制给能操作你电脑的 AI 助手：

```text
请在我的 Windows 电脑上安装「尖塔复盘 v0.10.8」。先确认《杀戮尖塔 2》版本为 v0.114.0，再依次完成以下操作。已经装好且版本符合的组件直接沿用。

1. 安装 SpireAdvisor 1.7.4。下载安装包并解压，把 SpireAdvisor 文件夹放进游戏的 mods 目录。启动游戏，在设置中启用 Mod 和 SpireAdvisor。
   https://github.com/YuuLuo/spire-advisor/releases/tag/v1.7.4

2. 下载 SpireNet v2.2 六角色模型整包，把解压得到的 .pt 文件放进 %LOCALAPPDATA%\SpireAdvisor\models\。
   https://github.com/YuuLuo/spirenet/releases/tag/v2.2

3. 准备 Python 3.11 或更新版本，在同一个 Python 环境里安装 numpy 和 torch，并确认两者都能导入。

4. 完全退出游戏，下载并解压 SpireReview-InGame-v0.10.8.zip，运行 Install-InGame-Review.cmd。
   https://github.com/hjhxe/spire-review-ingame/releases/tag/v0.10.8

请直接完成下载和安装，最后从 Steam 启动游戏，在主菜单按 F4，确认能打开尖塔复盘。如果某一步需要我亲自操作，只告诉我当前要点哪里，等我完成后继续。
```

### 手动安装

1. **安装 SpireAdvisor。** 下载 `SpireAdvisor-v1.7.4-STS2-v0.114.0.zip`，解压后把 `SpireAdvisor` 文件夹放进游戏的 `mods` 目录。启动游戏，在设置中启用 Mod 和 SpireAdvisor。[下载 SpireAdvisor 1.7.4](https://github.com/YuuLuo/spire-advisor/releases/tag/v1.7.4)
2. **放入 SpireNet 模型。** 下载常玩角色的模型或六角色整包，把 `.pt` 文件放进 `%LOCALAPPDATA%\SpireAdvisor\models\`。也可以在 SpireAdvisor 界面点击「打开模型目录」。后台模拟使用的 SpireHost 已包含在尖塔复盘安装包中。[下载 SpireNet v2.2 模型](https://github.com/YuuLuo/spirenet/releases/tag/v2.2)
3. **准备 Python。** 使用 Python 3.11 或更新版本，并在同一个 Python 环境里安装 `numpy` 和 `torch`。如果电脑上有多个 Python 环境，可以用环境变量 `SPIRE_REVIEW_PYTHON` 指定要用的 `python.exe`。
4. **安装尖塔复盘。** 完全退出游戏，下载并解压 `SpireReview-InGame-v0.10.8.zip`，双击 `Install-InGame-Review.cmd`。安装器会从 Steam 查找游戏，也可以用环境变量 `SPIRE_REVIEW_GAME` 指定游戏目录。[下载尖塔复盘 v0.10.8](https://github.com/hjhxe/spire-review-ingame/releases/tag/v0.10.8)

### 一键更新（Windows）

如果你已经能正常使用尖塔复盘，完全退出游戏，按 `Win + R`，粘贴下面这行命令并回车。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://github.com/hjhxe/spire-review-ingame/releases/latest/download/install.ps1 | iex"
```

看到「安装完成」后，按回车关闭窗口，重新启动游戏。以后更新尖塔复盘也可以用同一条命令，它会下载并安装最新发布的版本。

### 打开复盘

从 Steam 启动游戏。打完一局后，在主菜单按 **F4** 或点击「尖塔复盘」，选中对局，再点「打开这局」。再次打开同一局时会直接读取已保存的结果，需要更新结果时点击「重新分析」。

## 本地数据

分析使用本地 SpireAdvisor。房间存档副本保存在 `%LOCALAPPDATA%\SpireReview\checkpoints`，复盘结果保存在 `%LOCALAPPDATA%\SpireReview\reports`。金币、遗物、药水和卡牌奖励的领取记录保存在 `%LOCALAPPDATA%\SpireReview\reward-actions.jsonl`，供复盘识别实际操作。升级时，旧 Mod 和配置会备份到游戏目录下的 `SpireReviewBackups`。

## 源码和更新

- `source/` 包含游戏内界面、录制和 SpireHost 扩展。
- `SpireReviewInGame/bridge/` 包含分析、备选估值和复盘保存逻辑。
- `tools/package_windows.py` 用于生成 Windows 安装 ZIP。
- [设计准则](DESIGN.md) 说明取舍：录制数据只是测试样本，能力优先做成通用机制。

项目在 `main` 分支维护。每个版本单独打标签并发布安装包，包内版本号从 Mod 清单读取。[构建说明](BUILDING.md) · [更新记录](CHANGELOG.md)

项目采用 MIT 许可证。离线房间模拟基于 SpireNet v2.2，随包的 SpireHost 更新了观测编码，以匹配 SpireAdvisor 1.7.4。相关 MIT 许可随源码和安装包分发。[项目许可证](LICENSE) · [SpireNet 许可证](third_party/SpireNet-LICENSE.txt) · [SpireAdvisor 许可证](third_party/SpireAdvisor-LICENSE.txt)
