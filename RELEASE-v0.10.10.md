# v0.10.10

Windows x64 ·《杀戮尖塔 2》v0.115.0 · SpireAdvisor 1.9.0

- 适配新版游戏和 Advisor，更新安装检查及复盘后台。
- 修复游戏启动时，将复盘数据文件误认成 Mod 配置而报错的问题。
- 同步新版 Advisor 的局面数据处理；遇到不支持的数据时，明确说明备选胜率无法计算的原因。

## 一键更新（Windows）

请先将游戏更新到 **v0.115.0**、SpireAdvisor 更新到 **1.9.0**。尖塔复盘 0.10.9 可直接一键升级，无需卸载。完全退出游戏，按 `Win + R`，粘贴下面这行命令并回车：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://github.com/hjhxe/spire-review-ingame/releases/latest/download/install.ps1 | iex"
```

看到「安装完成」后，重新启动游戏，在主菜单按 **F4** 打开复盘。首次使用的玩家请按 [README 安装指南](https://github.com/hjhxe/spire-review-ingame/blob/v0.10.10/README.md#安装与更新) 操作。
