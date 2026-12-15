#!/usr/bin/env python3
"""Bind an independent review to the candidate and its evidence. No release actions."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys


def require(test, message):
    if not test:
        raise ValueError(message)


def read(path):
    value = path.read_text(encoding="utf-8").strip()
    require(value, f"空文件 {path}")
    return value


def add(digest, key, value):
    for part in (os.fsencode(key), value):
        digest.update(len(part).to_bytes(8, "big"))
        digest.update(part)


def sources(project):
    require(project.is_dir(), "项目目录不存在")
    if (project / ".git").exists():
        listing = subprocess.check_output(
            ["git", "-C", str(project), "ls-files", "--cached", "--others",
             "--exclude-standard", "-z"])
        return sorted(set(os.fsdecode(x) for x in listing.split(b"\0") if x))
    require(not any((d / ".git").exists() for d in project.parents),
            "请指定版本库根目录，或使用独立候选副本")

    def fail(error):
        raise error

    items = []
    for parent, dirs, files in os.walk(project, onerror=fail):
        require(".git" not in dirs + files, "嵌套项目请分别核对")
        for name in dirs + files:
            path = Path(parent) / name
            if name in files or path.is_symlink():
                items.append(str(path.relative_to(project)))
    return sorted(items)


def fingerprint(project, folder):
    require(project != folder and project not in folder.parents,
            "交接材料应放在项目外")
    digest = hashlib.sha256()
    paths = sources(project)
    require(paths, "候选项目为空")
    for name in paths:
        path = project / name
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            add(digest, name, b"deleted")
            continue
        if stat.S_ISLNK(mode):
            content = os.fsencode(os.readlink(path))
        else:
            require(stat.S_ISREG(mode), f"需单独核对的子模块或特殊文件 {name}")
            file_hash = hashlib.sha256()
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    file_hash.update(chunk)
            content = file_hash.digest()
        add(digest, name, str(mode).encode() + b"/" + content)
    add(digest, "round", folder.name.encode())
    for path in (folder.parent / "request.md", folder.parent / "charter.md",
                 folder / "design.md", folder / "build.md"):
        read(path)
        add(digest, path.name, path.read_bytes())
    for old in earlier(folder):
        for name in ("candidate.txt", "review.md", "verdict.json"):
            if (old / name).is_file():
                add(digest, old.name + "/" + name, (old / name).read_bytes())
    return digest.hexdigest()


def number(path):
    require(re.fullmatch(r"r[0-9]+", path.name), "轮次目录名应为 r01、r02 等")
    return int(path.name[1:])


def earlier(folder):
    rounds = sorted((d for d in folder.parent.iterdir()
                     if d.is_dir() and re.fullmatch(r"r[0-9]+", d.name)), key=number)
    require(rounds and rounds[-1] == folder and
            [number(x) for x in rounds] == list(range(1, len(rounds) + 1)),
            "轮次不连续、重复或指定的不是最新轮")
    return rounds[:-1]


def unique(pairs):
    require(len(dict(pairs)) == len(pairs), "JSON 包含重复字段")
    return dict(pairs)


def ids(text, prefix):
    matches = re.findall(r"^" + prefix + r"-[0-9]+(?=[ \t])", text, re.M)
    require(len(matches) == len(set(matches)), f"{prefix} 编号重复")
    return set(matches)


def evidence(value):
    return isinstance(value, str) and bool(value.strip())


def review(folder, pending, required):
    data = json.loads(read(folder / "verdict.json"), object_pairs_hook=unique)
    require(isinstance(data, dict) and set(data) == {
        "candidate", "decision", "verified", "independent", "open", "closed",
        "gaps", "complete"}, "核对 verdict.json 字段")
    require(data["candidate"] == read(folder / "candidate.txt"), "评审版本不一致")
    report = read(folder / "review.md")
    for key in ("verified", "closed"):
        require(isinstance(data[key], dict) and all(map(evidence, data[key].values())),
                f"{key} 缺少证据")
    for key in ("open", "gaps"):
        require(isinstance(data[key], list) and all(map(evidence, data[key])),
                f"{key} 格式错误")
    active, closed = set(data["open"]), set(data["closed"])
    require(active == ids(report, "F") and len(active) == len(data["open"]),
            "未解决问题与报告行首编号不一致")
    require(closed <= pending and not (active & closed) and pending <= active | closed,
            "历史问题遗漏、重复关闭或缺复验依据")
    verified = set(data["verified"])
    require(verified <= required, "出现目标外的验收编号")
    require(type(data["complete"]) is bool and evidence(data["independent"]),
            "缺少检查完成情况或独立验证记录")
    decision = data["decision"]
    if active:
        require(decision == "CHANGES_REQUIRED", "存在未解决问题，必须退回架构师")
    elif data["gaps"] or not data["complete"] or verified != required:
        require(decision == "BLOCKED" and data["gaps"], "有验收或验证缺口，不得通过")
    else:
        require(decision == "PASS", "评审裁决与证据不符")
    return active, decision


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["seal", "check"])
    parser.add_argument("project", type=Path)
    parser.add_argument("round", type=Path)
    args = parser.parse_args()
    project, folder = args.project.resolve(), args.round.resolve()
    required = ids(read(folder.parent / "charter.md"), "AC")
    require(required, "目标文档需要行首 AC-数字 加空格")
    pending = set()
    for old in earlier(folder):
        if (old / "verdict.json").exists():
            pending, _ = review(old, pending, required)
        else:
            read(old / "block.md")
            require(not (old / "review.md").exists(), "存在未处理的历史评审")
    fingerprint_now = fingerprint(project, folder)
    seal = folder / "candidate.txt"
    if args.action == "seal":
        require(not any((folder / n).exists() for n in ("review.md", "verdict.json")),
                "评审已经开始，不能补签")
        with seal.open("x", encoding="utf-8") as stream:
            stream.write(fingerprint_now + "\n")
        print(fingerprint_now)
        return 0
    require(read(seal) == fingerprint_now, "候选内容或交接材料已变化，必须重验")
    _, decision = review(folder, pending, required)
    print(decision)
    return {"PASS": 0, "CHANGES_REQUIRED": 1, "BLOCKED": 2}[decision]


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, subprocess.CalledProcessError) as err:
        print("INVALID", err, file=sys.stderr)
        sys.exit(3)
