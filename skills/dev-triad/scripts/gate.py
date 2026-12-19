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
from typing import NamedTuple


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


def source_hash(project):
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
    return digest.hexdigest()


def fingerprint(source, folder, history):
    digest = hashlib.sha256()
    add(digest, "source", source.encode())
    add(digest, "round", folder.name.encode())
    for path in (folder.parent / "decisions.md", folder / "early.md"):
        if path.exists():
            add(digest, path.name, path.read_bytes())
    for path in (folder.parent / "request.md", folder.parent / "charter.md",
                 folder / "design.md", folder / "design-review.md", folder / "build.md"):
        read(path)
        add(digest, path.name, path.read_bytes())
    add(digest, "design.sha256", (folder / "design.sha256").read_bytes())
    for old in history:
        for name in ("design.sha256", "candidate.txt", "review.sha256", "final.sha256",
                     "expect.sha256", "observe.sha256", "early.md", "block.md"):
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
    replacements = {}
    for entry in entries:
        header, *lines = entry.strip().splitlines()
        match = re.fullmatch(r"(A-[1-9][0-9]*) (已确认|待确认|已否决|已替代)", header)
        require(match, f"架构决定标题格式有误 {header}")
        key, status = match.groups()
        require(key not in records, f"架构决定重复 {key}")
        require(status != "待确认", f"{key} 尚待用户确认，不能实施")
        if status in ("已确认", "已替代"):
            for field in ("方案", "适用范围", "取舍", "用户依据", "重开条件"):
                values = [line[len(field):].strip() for line in lines
                          if line.startswith(field + " ")]
                require(len(values) == 1 and values[0], f"{key} 需要一条明确的{field}")
        if status == "已替代":
            changes = [line[5:].strip() for line in lines if line.startswith("变更依据 ")]
            require(len(changes) == 1 and changes[0], f"{key} 需要一条变更依据")
            targets = re.findall(r"A-[0-9]+", changes[0])
            require(len(targets) == 1 and changes[0] != targets[0],
                    f"{key} 变更依据应注明用户答复、原因和唯一的新编号")
            replacements[key] = targets[0]
        records[key] = (status, lines)
    for key in replacements:
        seen = set()
        target = key
        while target in replacements:
            require(target not in seen, f"{key} 替代关系循环")
            seen.add(target)
            target = replacements[target]
        require(target in records and records[target][0] == "已确认",
                f"{key} 替代决定 {target} 不存在或未经确认")
    return records


def design_hash(folder):
    paths = [folder / "design.md", folder / "design-review.md"]
    paths.extend(retained(folder, "design-review.md"))
    for name in ("architecture_decisions.md", "reassessment.md"):
        if (folder / name).exists():
            paths.append(folder / name)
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
    technical = ids(read(design), "T", design)
    require(technical == ids(read(review_path), "T", review_path),
            "技术设计调整 T 必须由设计评审人逐项复核")
    require(ids(read(design), "C", design), "设计缺少可验证的关键对照 C-数字")
    if history and read(history[-1] / "design.md") != read(design):
        require(read(history[-1] / review_path.name) != read(review_path),
                "设计已经变化，不能原样沿用旧设计评审")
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
                    original = [line for line in records[key][1] if not line.startswith("变更依据 ")]
                    require(record[1] == original, f"{key} 已替代也须保留原决定全文")
            break
    return design_hash(folder)


class Scope(NamedTuple):
    product: set
    acceptance: set
    delivery: set
    site: set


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
    else:
        require(stamp.exists() and read(stamp) == current,
                "未固定目标或需求、验收标准已变。请核对 freeze 记录和变更授权")
    return Scope(required | principles, ids(goals, "FA", charter),
                 ids(goals, "D", charter), ids(goals, "S", charter)), current


def section(text, label, path):
    require(any(line.startswith(label + " ") and line[len(label):].strip()
                for line in text.splitlines()), f"{path.name} 缺少 {label} 及依据")


def self_tests(folder, complete):
    design = folder / "design.md"
    build = folder / "build.md"
    text = read(build)
    cases = ids(read(design), "C", design)
    require(ids(text, "C", build) == cases, "自测与设计的关键对照 C 编号不一致")
    for key in cases:
        section(text, key + " PASS", build)
    if complete:
        section(text, "CHECKS PASS", build)
        if ids(read(design), "T", design) or read(design).splitlines()[0] != "ARCH NONE":
            section(text, "结构复核", build)


def retained(folder, name):
    return sorted((folder / "retained").glob("*/" + name))


def recover(files, known):
    for path in files:
        # An interrupted writer may only have created an empty draft.
        draft = path.read_text(encoding="utf-8-sig")
        for prefix in ("F", "G"):
            known.update(ids(draft, prefix, path))


def checkpoint(folder, step, create=False):
    """Preserve independent expectations before exposing more material."""
    path = folder / (step + ".md")
    stamp = path.with_suffix(".sha256")
    if step == "expect":
        prior = folder / "review.sha256"
        labels = ("预期",)
    else:
        checkpoint(folder, "expect")
        prior = folder / "expect.sha256"
        labels = ("风险", "结构")
    require(path.exists() and prior.exists(), f"请先完成 {step} 阶段")
    body = read(path)
    for label in labels:
        section(body, label, path)
    signature = digest_files(folder, [folder / "candidate.txt", prior, path])
    if create:
        require(not any((folder / n).exists() for n in ("final.md", "final.json", "final.sha256"))
                and (step != "expect" or not (folder / "observe.md").exists()),
                "后续材料已存在，不能倒补独立记录")
        write_once(stamp, signature)
    require(stamp.exists() and read(stamp) == signature, f"{step} 未核对或独立记录已变化")


def review(folder, known, scope, final, current):
    name = "final.md" if final else "review.md"
    report = folder / name
    verdict = folder / ("final.json" if final else "verdict.json")
    stamp = report.with_suffix(".sha256")
    drafts = retained(folder, name)
    required = scope.product
    if final:
        checkpoint(folder, "observe")
        section(read(report), "核对", report)
        required = required | scope.acceptance
    recover(drafts, known)
    data = json.loads(read(verdict), object_pairs_hook=unique)
    require(isinstance(data, dict) and set(data) == {
        "candidate", "decision", "verified", "independent", "open", "closed",
        "pending", "gaps", "complete"}, f"核对 {verdict.name} 字段")
    require(data["candidate"] == read(folder / "candidate.txt"), "评审版本不一致")
    for key in ("verified", "closed", "pending", "gaps"):
        require(isinstance(data[key], dict) and all(map(evidence, data[key].values())),
                f"{key} 缺少证据")
    require(isinstance(data["open"], dict), "open 必须按问题编号列明证据")
    for key, item in data["open"].items():
        require(isinstance(item, dict) and item.get("kind") in ("design", "implementation"),
                f"{key} 缺少修复分类")
        for field in ("rule", "trigger", "impact", "evidence", "cause", "retest"):
            require(evidence(item.get(field)), f"{key} 缺少 {field}")
    active, closed = set(data["open"]), set(data["closed"])
    pending, gaps = set(data["pending"]), set(data["gaps"])
    body = read(report)
    require(active == ids(body, "F", report), "待修问题与报告编号不一致")
    require(gaps == ids(body, "G", report), "必要验证缺口与报告编号不一致")
    require(pending <= known and all(key.startswith("F-") for key in pending),
            "pending 只能列历史问题 F 的待验证原因")
    require(not active & pending, "同一问题不能同时要求修改和等待验证")
    expected = known - active - pending - gaps
    require(closed == expected,
            f"历史问题或缺口遗漏、重复或关闭编号无效，核对 {sorted(closed ^ expected)}")
    verified = set(data["verified"])
    require(verified <= required, "verified 包含其他阶段或目标外的编号")
    require(type(data["complete"]) is bool and evidence(data["independent"]),
            "缺少检查完成情况或独立验证记录")
    decision = data["decision"]
    if active:
        require(decision == "CHANGES_REQUIRED", "存在未解决问题，按原因分派修复")
    elif pending or gaps:
        require(decision == "BLOCKED", "有待验证问题或必要缺口，先补证，不得通过")
    else:
        require(data["complete"] and verified == required, "检查未完成，须列明原因和必要验证缺口")
        require(decision == ("PASS" if final else "READY"), "普通评审只能 READY，最终验收才可 PASS")

    # Lock the actual review separately, since it does not exist at seal time.
    paths = [report, verdict] + drafts
    if final:
        paths.extend([folder / "review.sha256", folder / "observe.sha256"])
    signature = digest_files(folder, paths)
    if current and not stamp.exists():
        write_once(stamp, signature)
    require(stamp.exists() and read(stamp) == signature,
            f"{report.name} 未核对或已核对的评审材料发生变化")
    known.update(active | gaps)
    return decision, data["open"]


def outcome(folder, known, required, current):
    """Carry all prior findings, including drafts from interrupted reviews."""
    early = folder / "early.md"
    if early.exists():
        recover([early], known)
    started = any((folder / n).exists() for n in ("review.md", "verdict.json", "review.sha256"))
    final = any((folder / n).exists() for n in ("final.md", "final.json", "final.sha256"))
    if not (folder / "review.sha256").exists():
        require(not any((folder / n).exists() for n in ("expect.md", "observe.md")),
                "须在普通评审核对通过后才开始独立验收")
    decision, active = None, {}
    if started:
        if final:
            require((folder / "review.sha256").exists(), "最终验收前须先核对普通评审")
        decision, active = review(folder, known, required, False, current)
    else:
        recover(retained(folder, "review.md"), known)
    if final or retained(folder, "final.md") or (folder / "expect.sha256").exists():
        require(decision == "READY", "普通评审尚未通过，不能进行最终验收")
    if not final:
        for step in ("expect", "observe"):
            if (folder / (step + ".sha256")).exists():
                checkpoint(folder, step)
    if final:
        decision, active = review(folder, known, required, True, current)
    else:
        recover(retained(folder, "final.md"), known)
    if current:
        require(decision, "缺少评审记录")
    elif decision in (None, "READY"):
        read(folder / "block.md")
    return decision, active


def delivery(folder, scope):
    """Report outstanding user-requested actions without triggering them."""
    path = folder / "delivery.json"
    verified = {}
    if path.exists():
        record = json.loads(read(path), object_pairs_hook=unique)
        require(isinstance(record, dict) and set(record) == {"candidate", "verified"}
                and record["candidate"] == read(folder / "candidate.txt"),
                "交付回执字段或版本不一致")
        verified = record["verified"]
        require(isinstance(verified, dict) and all(map(evidence, verified.values()))
                and set(verified) <= scope.delivery | scope.site, "交付或现场证据编号、内容有误")
    missing = (scope.delivery | scope.site) - set(verified)
    if missing:
        print("BLOCKED 尚未完成", *sorted(missing))
        return 2
    print("DELIVERED")
    return 0


def normalized(value):
    return "".join(value.split()).casefold()


class Rework:
    """Count actual returns, never a pause for verification or a repeated check."""
    def __init__(self):
        self.count = 0
        self.seen = set()
        self.attempts = set()
        self.due = False

    def reject(self, reasons):
        self.count += 1
        if self.seen.intersection(reasons) or self.count >= 3:
            self.due = True
        self.seen.update(reasons)

    def record(self, folder, decision, active):
        if active:
            causes = {("cause", normalized(item["cause"])) for item in active.values()}
            self.reject(set(active) | causes)
        elif decision == "PASS":
            self.due = True  # Reopening a completed review needs new grounds.
        elif decision in (None, "READY"):
            reason = read(folder / "block.md")
            if reason.startswith("NEEDS_DESIGN"):
                self.reject({("developer", normalized(reason))})

    def before_build(self, folder):
        for path in retained(folder, "design-review.md"):
            text = read(path)
            if text.splitlines()[0] == "CHANGES_REQUIRED":
                self.reject({("design", normalized(text))})
        note = folder / "reassessment.md"
        require(not self.due or note.exists(),
                "问题复发、累计三次退回或重开验收，须先在 reassessment.md 复盘")
        if not note.exists():
            return
        lines = read(note).splitlines()
        fields = {}
        for label in ("进展", "新依据", "处理办法", "验证办法"):
            values = [normalized(line[len(label):]) for line in lines
                      if line.startswith(label + " ")]
            require(len(values) == 1 and values[0], f"reassessment.md 需要一条{label}")
            fields[label] = values[0]
        attempt = (fields["新依据"], fields["验证办法"])
        require(attempt not in self.attempts,
                "复盘重复了旧依据和验证办法，暂停相关工作，查明缺少的事实或决定")
        self.attempts.add(attempt)
        self.count = 0
        self.due = False


def check_history(history, folder, required):
    known, rework = set(), Rework()
    for old in history:
        stamp = old / "design.sha256"
        require(stamp.exists() and read(stamp) == design_hash(old),
                f"{old.name} 缺少开发前核对，或历史设计、复盘、用户决定已变化")
        rework.before_build(old)
        decision, active = outcome(old, known, required, False)
        rework.record(old, decision, active)
    rework.before_build(folder)
    return known, rework


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["freeze", "snapshot", "seal", "check",
                                          "expect", "observe", "delivery"])
    parser.add_argument("project", type=Path)
    parser.add_argument("round", type=Path)
    args = parser.parse_args()
    project, folder = args.project.resolve(), args.round.resolve()
    require(project.is_dir() and project != folder and project not in folder.parents,
            "请指定存在的项目根目录，并将交接材料放在项目外")
    history = earlier(folder)
    design_hash = architecture(folder, history)
    preparing = args.action == "freeze"
    required, scope_hash = scope(folder, preparing and not history)
    known, rework = check_history(history, folder, required)
    design_stamp = folder / "design.sha256"
    if preparing:
        require(not (folder / "candidate.txt").exists(), "不能在评审后补做开发前核对")
        if not history:
            write_once(folder.parent / "scope.sha256", scope_hash)
        write_once(design_stamp, design_hash)
        print("FROZEN")
        return 0
    require(design_stamp.exists() and read(design_stamp) == design_hash,
            "未完成开发前核对或设计、评审、用户决定已变。请先核实并按轮次执行 freeze")
    seal = folder / "candidate.txt"
    snapshot = folder / "source.sha256"
    source = source_hash(project)
    if args.action == "snapshot":
        require(not seal.exists(), "评审已开始，不能补做快照")
        self_tests(folder, complete=False)
        write_once(snapshot, source)
        print(source)
        return 0
    if snapshot.exists():
        require(read(snapshot) == source, "提前核对的代码已变化，须保留原记录并重新验证")
    self_tests(folder, complete=True)
    fingerprint_now = fingerprint(source, folder, history)
    if args.action == "seal":
        require(not any((folder / n).exists() for n in (
            "review.md", "verdict.json", "review.sha256", "final.md", "final.json",
            "final.sha256", "expect.md", "observe.md", "expect.sha256", "observe.sha256",
            "delivery.json")) and not retained(folder, "review.md") and not retained(folder, "final.md"),
            "评审已经开始，不能补签")
        write_once(seal, fingerprint_now)
        print(fingerprint_now)
        return 0
    require(read(seal) == fingerprint_now, "候选内容或交接材料已变化，必须重验")
    if (folder / "delivery.json").exists():
        require((folder / "final.sha256").exists(), "最终验收前不能预填交付回执")
    if args.action != "check":
        require((folder / "review.sha256").exists(), "须先执行 check 核对普通评审")
        if args.action == "delivery":
            require((folder / "final.sha256").exists(), "交付前须取得最终 PASS")
        else:
            require(not any((folder / n).exists() for n in ("final.md", "final.json", "final.sha256")),
                    "不能在最终裁决后补做独立记录")
    decision, active = outcome(folder, known, required, True)
    if args.action in ("expect", "observe"):
        require(decision == "READY", "普通评审尚未通过")
        checkpoint(folder, args.action, create=True)
        print(args.action.upper())
        return 0
    if args.action == "delivery":
        require(decision == "PASS", "交付前须取得最终 PASS")
        return delivery(folder, required)
    if active:
        rework.record(folder, decision, active)
        if rework.due:
            print("先复盘再继续，下一轮需记录 reassessment.md", file=sys.stderr)
    print(decision)
    return {"PASS": 0, "CHANGES_REQUIRED": 1, "BLOCKED": 2, "READY": 4}[decision]


def cli():
    try:
        return main()
    except (OSError, ValueError, subprocess.CalledProcessError) as err:
        print("INVALID", err, file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(cli())
