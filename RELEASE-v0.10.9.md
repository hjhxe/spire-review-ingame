# v0.10.9

Windows x64 ·《杀戮尖塔 2》v0.114.0 · SpireAdvisor 1.7.4

- 完善战斗逐手详情，显示敌人的血量、格挡、Buff 和意图，以及玩家的血量、格挡、Buff、能量、手牌和药水。
- 精简详情展示，合并实选与 AI 推荐，用箭头表示胜率变化，移除重复提示。
- 支持分析时查看其他对局，也可以停止当前分析，改为分析另一局。
- 修复部分卡牌奖励和商店购买选项无法计算备选通关率的问题。
- 修复商店内查看地图后，一次购物被拆成多次、购买列表不完整的问题。
- 修复读档后重新选择，前后两次选择混入复盘记录的问题。

## 一键更新（Windows）

如果你已经能正常使用尖塔复盘，完全退出游戏，按 `Win + R`，粘贴下面这行命令并回车：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://github.com/hjhxe/spire-review-ingame/releases/latest/download/install.ps1 | iex"
```

看到「安装完成」后，重新启动游戏，在主菜单按 **F4** 打开复盘。首次使用的玩家请按 [README 安装指南](https://github.com/hjhxe/spire-review-ingame/blob/v0.10.9/README.md#安装与更新) 操作。
