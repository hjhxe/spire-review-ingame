# 尖塔复盘 · Spire Review In-Game

《杀戮尖塔 2》的游戏内 AI 复盘 Mod。查看整局预计通关率、逐手战斗记录，以及选卡、路线、商店、火堆、事件和先古节点的备选分析。

**当前版本 v0.10.6** · Windows x64 · 游戏 v0.114.0 · SpireAdvisor 1.7.4

## 安装

1. 在游戏里启用 Mod 和 SpireAdvisor，完全退出游戏。
2. 从 [GitHub Releases](https://github.com/hjhxe/spire-review-ingame/releases) 下载 `SpireReview-InGame-v0.10.6.zip` 并解压。
3. 双击 **Install-InGame-Review.cmd**。安装完成后从 Steam 启动游戏，在主菜单按 **F4** 或点击「尖塔复盘」。
4. 选择对局，点击「打开这局」。再次打开同一局会读取已保存的分析。点击「重新分析」可以更新结果。

安装和分析需要 Python 3.11 或更新版本，且同一个 Python 环境中已安装 `numpy` 和 `torch`。可以用环境变量 `SPIRE_REVIEW_PYTHON` 指定该环境的 `python.exe`。安装器从 Steam 查找游戏，也支持用 `SPIRE_REVIEW_GAME` 指定游戏目录。

## 复盘内容

- **整局复盘**包含通关率曲线、操作列表和节点详情。可以按楼层或胜率变化排列，并同时筛选多个节点类别。
- **战斗逐手**可以查看每手实战，战斗节点会汇总血量和药水变化。读档重打采用最后一次尝试。
- **备选分析**对可核对的房间选择执行离线模拟，给出预计通关率、后续选牌及资源变化。缺少所需记录的旧局仍可看已有分析。备选胜率是模型对当时状态的估计。

分析使用本地 SpireAdvisor。房间存档副本在 `%LOCALAPPDATA%\SpireReview\checkpoints`，复盘结果在 `%LOCALAPPDATA%\SpireReview\reports`。升级时，旧 Mod 和配置备份在游戏目录的 `SpireReviewBackups`。

## 源码和更新

- `source/` 包含游戏内界面、录制和 SpireHost 扩展。
- `SpireReviewInGame/bridge/` 包含分析、备选估值和复盘保存逻辑。
- `tools/package_windows.py` 负责生成 Windows 安装 ZIP。

长期维护使用 `main` 分支。每个版本用 `v主版本.次版本.修订版本` 标签发布，安装包版本从 Mod 清单读取。见 [构建说明](BUILDING.md) 和 [更新记录](CHANGELOG.md)。

项目采用 [MIT 许可证](LICENSE)。离线房间模拟基于 [SpireNet v2.2](https://github.com/YuuLuo/spirenet/releases/tag/v2.2)，[上游 MIT 许可](third_party/SpireNet-LICENSE.txt)随源码和安装包分发。安装使用本机的游戏文件、SpireAdvisor 和模型。
