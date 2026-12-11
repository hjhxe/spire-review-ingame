# v0.10.12

Windows x64 ·《杀戮尖塔 2》v0.115.0 · SpireAdvisor 1.9.0

- 修复火堆、商店和事件中，取消的操作仍被计入复盘的问题。例如，在火堆取消升级后改为休息，复盘只记录休息。
- 修复多次选牌或返回上一步重选时，胜率变化可能对应到错误操作的问题。已完成的购买和事件选择会保留。

## 一键更新（Windows）

更新前，请先确认游戏为 **v0.115.0**、SpireAdvisor 为 **1.9.0**。已安装过旧版尖塔复盘的玩家可直接一键更新，无需卸载。完全退出游戏，按 `Win + R`，粘贴下面这行命令并回车。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://github.com/hjhxe/spire-review-ingame/releases/latest/download/install.ps1 | iex"
```

看到「安装完成」后，重新启动游戏，在主菜单按 **F4** 打开复盘。首次使用的玩家请按 [README 安装指南](https://github.com/hjhxe/spire-review-ingame/blob/v0.10.12/README.md#安装与更新) 操作。
