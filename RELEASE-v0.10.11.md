# v0.10.11

Windows x64 ·《杀戮尖塔 2》v0.115.0 · SpireAdvisor 1.9.0

- 备选胜率计算与官方 Advisor 保持一致：遇到未知字段时继续计算并显示结果，不再额外拦截或标注。

## 一键更新（Windows）

请先将游戏更新到 **v0.115.0**、SpireAdvisor 更新到 **1.9.0**。尖塔复盘 0.10.9 或 0.10.10 可直接一键升级，无需卸载。完全退出游戏，按 `Win + R`，粘贴下面这行命令并回车：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://github.com/hjhxe/spire-review-ingame/releases/latest/download/install.ps1 | iex"
```

看到「安装完成」后，重新启动游戏，在主菜单按 **F4** 打开复盘。首次使用的玩家请按 [README 安装指南](https://github.com/hjhxe/spire-review-ingame/blob/v0.10.11/README.md#安装与更新) 操作。
