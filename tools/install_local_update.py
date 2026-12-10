"""Install a checked local build over an existing Spire Review installation."""
from __future__ import annotations

import argparse
import ast
from datetime import datetime
import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import tempfile


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def game_closed():
    result = subprocess.run(
        ["tasklist.exe", "/FI", "IMAGENAME eq SlayTheSpire2.exe", "/NH"],
        capture_output=True, text=True, errors="replace", check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if any(line.lower().startswith("slaythespire2.exe ") for line in result.stdout.splitlines()):
        raise RuntimeError("请先正常退出《杀戮尖塔 2》，再运行这个安装脚本。")


def safe_child(root, name):
    relative = PurePosixPath(name)
    if relative.is_absolute() or ".." in relative.parts or "\\" in name or ":" in name:
        raise RuntimeError("安装清单包含非法路径。")
    path = (root / name).resolve()
    if not path.is_relative_to(root.resolve()) or path == root.resolve():
        raise RuntimeError("安装路径越界。")
    return path


def replace_file(source, destination):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".spire-update-", delete=False) as stream:
            temporary = Path(stream.name)
            with source.open("rb") as original:
                shutil.copyfileobj(original, stream)
        temporary.replace(destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def apply_update(payload, target, backup, files):
    backup.mkdir(parents=True, exist_ok=False)
    for name, expected in files.items():
        original = safe_child(target, name)
        if not original.is_file():
            raise RuntimeError(f"现有安装缺少文件：{name}")
        saved = safe_child(backup, name)
        saved.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(original, saved)
        if sha(saved) != sha(original):
            raise RuntimeError("备份校验失败，尚未替换任何文件。")
    changed = []
    try:
        for name, expected in files.items():
            destination = safe_child(target, name)
            replace_file(safe_child(payload, name), destination)
            changed.append(name)
            if sha(destination) != expected:
                raise RuntimeError(f"安装校验失败：{name}")
    except Exception as error:
        failures = []
        for name in reversed(changed):
            try:
                replace_file(safe_child(backup, name), safe_child(target, name))
                if sha(safe_child(backup, name)) != sha(safe_child(target, name)):
                    raise RuntimeError("恢复校验失败")
            except Exception:
                failures.append(name)
        if failures:
            raise RuntimeError(f"更新失败，部分文件未能恢复：{failures}。备份位置：{backup}") from error
        raise RuntimeError(f"更新失败，已恢复刚才替换的文件：{error}") from error


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", required=True, type=Path)
    parser.add_argument("--check", action="store_true", help="Validate only; do not install.")
    args = parser.parse_args()
    package = args.package.resolve()
    manifest = read_json(package / "manifest.json")
    game = Path(manifest["game"]).resolve()
    target = game / "mods/SpireReviewInGame"
    payload = package / "payload"
    game_closed()
    if read_json(game / "release_info.json").get("version") != "v0.114.0":
        raise RuntimeError("此本地更新要求游戏 v0.114.0。")
    if read_json(game / "mods/SpireAdvisor/SpireAdvisor.json").get("version") != "1.7.4":
        raise RuntimeError("此本地更新要求 SpireAdvisor 1.7.4。")
    if read_json(payload / "SpireReviewInGame.json").get("version") != "0.10.9":
        raise RuntimeError("本地更新版本不正确。")
    for name, expected in manifest["engine"].items():
        if sha(safe_child(target, name)) != expected:
            raise RuntimeError("现有重放程序与本次验证的版本不一致，未安装。")
    for name, expected in manifest["files"].items():
        source = safe_child(payload, name)
        if sha(source) != expected:
            raise RuntimeError(f"更新文件校验失败：{name}")
        if source.suffix == ".py":
            ast.parse(source.read_text(encoding="utf-8-sig"), filename=name)
        if not safe_child(target, name).is_file():
            raise RuntimeError(f"现有安装缺少文件：{name}")
    print(f"已验证 {len(manifest['files'])} 个更新文件。", flush=True)
    if args.check:
        print("检查通过，未改动游戏文件。")
        return
    game_closed()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup = game / "SpireReviewBackups" / "local-v0.10.9" / stamp
    print("正在备份并安装…", flush=True)
    apply_update(payload, target, backup, manifest["files"])
    print(f"安装完成：尖塔复盘 0.10.9 本地测试版。\n备份：{backup}")
    print("启动游戏，按 F4 打开复盘。首次打开对局会重新分析，请等分析完成。")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"安装未完成：{error}", flush=True)
        raise SystemExit(1)
