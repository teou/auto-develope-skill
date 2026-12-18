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
    value = path.read_text(encoding="utf-8-sig").strip()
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


def fingerprint(project, folder, history):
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
                 folder / "design.md", folder / "design-review.md", folder / "build.md"):
        read(path)
        add(digest, path.name, path.read_bytes())
    for path in history + [folder]:
        note = path / "reassessment.md"
        if note.exists():
            add(digest, path.name + "/reassessment.md", note.read_bytes())
    for old in history:
        for name in ("design.sha256", "candidate.txt", "review.sha256", "final.sha256", "block.md"):
            if (old / name).is_file():
                add(digest, old.name + "/" + name, (old / name).read_bytes())
        for path in retained(old, "review.md") + retained(old, "final.md"):
            add(digest, path.relative_to(folder.parent).as_posix(), path.read_bytes())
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


def ids(text, prefix, source):
    """Recognize numbered entries, including ordinary Markdown lists."""
    result = set()
    entry = re.compile(
        r"^\s*(?:(?:[-*+]|\d+[.)])\s+)?(?:\*\*|__|\x60)?(" + prefix + r"-[0-9]+)"
    )
    for lineno, line in enumerate(text.splitlines(), 1):
        match = entry.match(line)
        if not match:
            continue
        key = match[1]
        where = f"{source}:{lineno}"
        require(re.match(r"(?:\*\*|__|\x60)?[ \t]+\S", line[match.end():]),
                f"{where} {key} 后需要空格和说明")
        require(key not in result, f"{where} {key} 编号重复")
        result.add(key)
    return result


def evidence(value):
    return isinstance(value, str) and bool(value.strip())


def digest_files(root, paths):
    digest = hashlib.sha256()
    for path in paths:
        add(digest, path.relative_to(root).as_posix(), path.read_bytes())
    return digest.hexdigest()


def write_once(path, value):
    with path.open("x", encoding="utf-8") as stream:
        stream.write(value + "\n")


def decisions(ledger):
    if not ledger.exists():
        return {}
    entries = re.split(r"(?m)^## ", read(ledger))[1:]
    require(entries, "缺少重要决定记录")
    records = {}
    for entry in entries:
        header, *lines = entry.strip().splitlines()
        match = re.fullmatch(r"(A-[1-9][0-9]*) (已确认|待确认|已否决|已替代)", header)
        require(match, f"架构决定标题格式有误 {header}")
        key, status = match.groups()
        require(key not in records, f"架构决定重复 {key}")
        require(status != "待确认", f"{key} 尚待用户确认，不能实施")
        if status == "已确认":
            for field in ("方案", "适用范围", "取舍", "用户依据", "重开条件"):
                values = [line[len(field):].strip() for line in lines
                          if line.startswith(field + " ")]
                require(len(values) == 1 and values[0], f"{key} 需要一条明确的{field}")
        elif status == "已替代":
            require(any(line.startswith("变更依据 ") and line[5:].strip() for line in lines),
                    f"{key} 缺少用户同意替换的变更依据")
        records[key] = (status, lines)
    return records


def design_hash(folder):
    paths = [folder / "design.md", folder / "design-review.md"]
    ledger = folder / "architecture_decisions.md"
    if ledger.exists():
        paths.append(ledger)
    return digest_files(folder, paths)


def architecture(folder, history):
    """Match the two independent declarations against the user's recorded choices."""
    design = folder / "design.md"
    review_path = folder / "design-review.md"
    proposal = read(design).splitlines()
    approval = read(review_path).splitlines()
    require(approval[0] == "DESIGN_OK" and evidence(" ".join(approval[2:])),
            "需要已通过的独立设计评审和依据")
    require(evidence(" ".join(proposal[1:])) and
            re.fullmatch(r"ARCH (?:NONE|A-[1-9][0-9]*(?: A-[1-9][0-9]*)*)", proposal[0]),
            "设计首行须声明 ARCH NONE 或 ARCH A-1 等重要决定")
    require(approval[1] == proposal[0], "架构师和设计评审人的重要决定清单不一致")
    keys = [] if proposal[0] == "ARCH NONE" else proposal[0].split()[1:]
    require(len(keys) == len(set(keys)), "重要决定编号重复")
    ledger = folder / "architecture_decisions.md"
    records = decisions(ledger)
    confirmed = {key for key, (status, _) in records.items() if status == "已确认"}
    require(confirmed == set(keys), "方案与用户已确认的重要决定不一致")
    for old in reversed(history):
        if (old / "design.sha256").exists():
            previous = decisions(old / ledger.name)
            for key, record in previous.items():
                require(key in records, f"遗漏历史架构决定 {key}")
                if records[key] != record:
                    require(record[0] == "已确认" and records[key][0] == "已替代",
                            f"{key} 不能沿用原编号改写选择，请保留原决定并记录新编号")
            break
    return design_hash(folder)


def scope(folder, freeze):
    root = folder.parent
    charter = root / "charter.md"
    request = root / "request.md"
    read(request)
    goals = read(charter)
    required = ids(goals, "AC", charter)
    principles = ids(goals, "P", charter)
    require(required and principles, "目标文档需要验收标准 AC-数字 和设计原则 P-数字")
    stamp = root / "scope.sha256"
    current = digest_files(root, [request, charter])
    if freeze:
        require(number(folder) == 1 and not (folder / "candidate.txt").exists(),
                "只能在第一轮开发前固定目标")
        write_once(stamp, current)
    require(stamp.exists() and read(stamp) == current,
            "未固定目标或需求、验收标准已变。请核对 freeze 记录和变更授权")
    return required | principles


def retained(folder, name):
    return sorted((folder / "retained").glob("*/" + name))


def recover(files, known):
    for path in files:
        # An interrupted writer may only have created an empty draft.
        known.update(ids(path.read_text(encoding="utf-8-sig"), "F", path))


def review(folder, known, required, final, current):
    name = "final.md" if final else "review.md"
    report = folder / name
    verdict = folder / ("final.json" if final else "verdict.json")
    stamp = report.with_suffix(".sha256")
    drafts = retained(folder, name)
    recover(drafts, known)
    data = json.loads(read(verdict), object_pairs_hook=unique)
    require(isinstance(data, dict) and set(data) == {
        "candidate", "decision", "verified", "independent", "open", "closed",
        "gaps", "complete"}, f"核对 {verdict.name} 字段")
    require(data["candidate"] == read(folder / "candidate.txt"), "评审版本不一致")
    for key in ("verified", "closed"):
        require(isinstance(data[key], dict) and all(map(evidence, data[key].values())),
                f"{key} 缺少证据")
    require(isinstance(data["gaps"], list) and all(map(evidence, data["gaps"])),
            "gaps 格式错误")
    require(isinstance(data["open"], dict), "open 必须按问题编号列明证据")
    for key, item in data["open"].items():
        require(isinstance(item, dict) and item.get("kind") in ("design", "implementation"),
                f"{key} 缺少修复分类")
        for field in ("rule", "trigger", "impact", "evidence", "cause", "retest"):
            require(evidence(item.get(field)), f"{key} 缺少 {field}")
    active, closed = set(data["open"]), set(data["closed"])
    require(active == ids(read(report), "F", report), "未解决问题与报告编号不一致")
    require(closed == known - active,
            f"历史问题遗漏或关闭编号无效，核对 {sorted(closed ^ (known - active))}")
    verified = set(data["verified"])
    require(verified <= required, "出现目标外的验收或原则编号")
    require(type(data["complete"]) is bool and evidence(data["independent"]),
            "缺少检查完成情况或独立验证记录")
    decision = data["decision"]
    if active:
        require(decision == "CHANGES_REQUIRED", "存在未解决问题，按原因分派修复")
    elif data["gaps"] or not data["complete"] or verified != required:
        require(decision == "BLOCKED" and data["gaps"], "有验收或验证缺口，不得通过")
    else:
        require(decision == ("PASS" if final else "READY"), "普通评审只能 READY，最终验收才可 PASS")

    # Lock the actual review separately, since it does not exist at seal time.
    paths = [report, verdict] + drafts
    if final:
        paths.append(folder / "review.sha256")
    signature = digest_files(folder, paths)
    if current and not stamp.exists():
        write_once(stamp, signature)
    require(stamp.exists() and read(stamp) == signature,
            f"{report.name} 未核对或已核对的评审材料发生变化")
    known.update(active)
    return decision, active


def outcome(folder, known, required, current):
    """Carry all prior findings, including drafts from interrupted reviews."""
    started = any((folder / n).exists() for n in ("review.md", "verdict.json", "review.sha256"))
    final = any((folder / n).exists() for n in ("final.md", "final.json", "final.sha256"))
    decision, active = None, set()
    if started:
        if final:
            require((folder / "review.sha256").exists(), "最终验收前须先核对普通评审")
        decision, active = review(folder, known, required, False, current)
    else:
        recover(retained(folder, "review.md"), known)
    if final or retained(folder, "final.md"):
        require(decision == "READY", "普通评审尚未通过，不能进行最终验收")
    if final:
        decision, active = review(folder, known, required, True, current)
    else:
        recover(retained(folder, "final.md"), known)
    if current:
        require(decision, "缺少评审记录")
    elif decision in (None, "READY"):
        read(folder / "block.md")
    return decision, active


def check_history(history, folder, required):
    known, rejected = set(), set()
    rounds = 0
    rethink = False
    for old in history:
        stamp = old / "design.sha256"
        if stamp.exists():
            require(read(stamp) == design_hash(old), f"{old.name} 历史设计或用户决定已变化")
        if (old / "reassessment.md").exists():
            read(old / "reassessment.md")
            rounds, rethink = 0, False
        decision, active = outcome(old, known, required, False)
        if decision == "CHANGES_REQUIRED":
            rounds += 1
            if active & rejected or rounds >= 3:
                rethink = True
            rejected.update(active)
        elif decision == "PASS":
            rounds = 0
    if rethink:
        note = folder / "reassessment.md"
        require(note.exists(), "问题复发或连续三轮退回，先在 reassessment.md 记录原因和新验证办法")
        read(note)
    return known, rejected, rounds


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["freeze", "seal", "check"])
    parser.add_argument("project", type=Path)
    parser.add_argument("round", type=Path)
    args = parser.parse_args()
    project, folder = args.project.resolve(), args.round.resolve()
    require(project.is_dir() and project != folder and project not in folder.parents,
            "请指定存在的项目根目录，并将交接材料放在项目外")
    history = earlier(folder)
    design_hash = architecture(folder, history)
    preparing = args.action == "freeze"
    required = scope(folder, preparing and not history)
    known, rejected, rounds = check_history(history, folder, required)
    design_stamp = folder / "design.sha256"
    if preparing:
        require(not (folder / "candidate.txt").exists(), "不能在评审后补做开发前核对")
        write_once(design_stamp, design_hash)
        print("FROZEN")
        return 0
    require(design_stamp.exists() and read(design_stamp) == design_hash,
            "未完成开发前核对或设计、评审、用户决定已变。请先核实并按轮次执行 freeze")
    fingerprint_now = fingerprint(project, folder, history)
    seal = folder / "candidate.txt"
    if args.action == "seal":
        require(not any((folder / n).exists() for n in (
            "review.md", "verdict.json", "review.sha256", "final.md", "final.json",
            "final.sha256", "retained")), "评审已经开始，不能补签")
        write_once(seal, fingerprint_now)
        print(fingerprint_now)
        return 0
    require(read(seal) == fingerprint_now, "候选内容或交接材料已变化，必须重验")
    decision, active = outcome(folder, known, required, True)
    if active & rejected or (active and rounds >= 2 and not (folder / "reassessment.md").exists()):
        print("先复盘再继续，下一轮需记录 reassessment.md", file=sys.stderr)
    print(decision)
    return {"PASS": 0, "CHANGES_REQUIRED": 1, "BLOCKED": 2, "READY": 4}[decision]


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, subprocess.CalledProcessError) as err:
        print("INVALID", err, file=sys.stderr)
        sys.exit(3)
