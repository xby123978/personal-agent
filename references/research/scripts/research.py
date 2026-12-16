#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""research skill 的检查工具（PDF 原文提取需要 pypdf 或 pdftotext）。

用法：python3 research.py <子命令> <任务目录> [选项]

  init         建任务目录骨架：--domain ai,ms,bigdata  [--format md|tex] [--outline 类型]
  doctor       检查当前解释器的 PDF 提取能力，无需任务目录
  source       登记原文：<引用键> sources/<文件> --version <阅读版本>
  run          执行实验：--script <脚本> [--inputs ...] [--outputs ...] -- <命令>，只登记本次生成的文件
  stamp        登记外部运行结果：<文件> --script <脚本> --command 命令 --note 说明 --log 日志
  prov         检查结果、图和上游数据的运行记录：脚本和输入在出结果后有没有变
  render       把 paper/paper.src.* 中的 {{r:文件.键|格式}} 换成结果值，生成 paper/paper.*
  audit        找出论文源文件里既不是占位符、也没登记来源的数字
  cite         检查元数据、预印本发表情况和每条摘录与本地原文的匹配
  excerpt      显示某引用键每条摘录在原文中的前后文，供核对是否断章取义
  search       在已登记原文中按关键词定位段落，不必整篇读入
  checklist    按计划领域生成审稿报告第 4、5 节的检查表
  status       各阶段进度、计划实验的产出、最近日志和下一步（next 只显示下一步）
  fingerprint  打印论文 + 证据的当前指纹（审稿报告必须写这个值）
  seal         记录已由用户确认的计划版本，不代替用户确认
  gate         按 plan.md 中的交付类型检查材料

退出码：0 通过；1 检查未通过；2 用法或目录错误。
"""
import argparse
import difflib
import functools
import hashlib
import html
import json
import math
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

if __package__:
    from .source_text import check_quote, extract_pages, locate, normalize, pdf_environment, use_text, window
else:
    from source_text import check_quote, extract_pages, locate, normalize, pdf_environment, use_text, window

SKILL = Path(__file__).resolve().parent.parent
DOMAINS = {"ai": "人工智能", "ms": "管理科学", "bigdata": "大数据"}
DOMAIN_FILES = {"ai": "ai", "ms": "management-science", "bigdata": "big-data"}
SCOPES = ("paper", "review", "design")
METHODS = ("quantitative", "qualitative", "theory")
UA = "research-skill-citecheck/1.0 (python-urllib)"
VERIFY_VERSION = 4
DIRS = ["lit", "sources", "evidence", "data/raw", "data/processed", "code",
        "results", "figures", "paper", "review", "runs"]


# ---------------------------------------------------------------- 通用

def fail(msg):
    print(msg, file=sys.stderr)
    sys.exit(2)


def now():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def hash_path(p: Path) -> str:
    if p.is_dir():
        h = hashlib.sha256()
        for f in sorted(x for x in p.rglob("*") if x.is_file() and "__pycache__" not in x.parts and x.name != ".DS_Store"):
            h.update(str(f.relative_to(p)).encode())
            h.update(hash_path(f).encode())
        return "dir:" + h.hexdigest()
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_task(path) -> Path:
    t = Path(path).expanduser().resolve()
    if not (t / "plan.md").is_file():
        fail(f"{t} 不是研究任务目录（缺 plan.md），先运行 init")
    return t


def resolve(t: Path, rel: str) -> Path:
    p = Path(rel).expanduser()
    return p if p.is_absolute() else t / p


def paper_src(t: Path):
    for ext in ("md", "tex"):
        p = t / "paper" / f"paper.src.{ext}"
        if p.is_file():
            return p
    return None


def field(text, name):
    values = re.findall(rf"^{re.escape(name)}[:：](.*)$", text, re.M)
    return values[0].strip() if len(values) == 1 else ""


def plan_domains(t: Path):
    names = field((t / "plan.md").read_text(encoding="utf-8"), "领域")
    return [name for name in re.split(r"[,，\s]+", names) if name]


def rows(text):
    for line in text.splitlines():
        if line.strip().startswith("|"):
            cells = [cell.strip() for cell in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
            if cells[0] and not re.fullmatch(r"[:\- ]+", cells[0]):
                yield cells


def blank(s):
    return re.sub(r"[^\n]", " ", s)


def mask(text, pattern, flags=0):
    return re.sub(pattern, lambda m: blank(m.group(0)), text, flags=flags)


def line_of(text, pos):
    return text.count("\n", 0, pos) + 1


def report(title, ok, lines):
    print(f"{'✅' if ok else '❌'} {title}")
    for x in lines:
        print(f"    {x}")


# ---------------------------------------------------------------- init

def outline_for(args, domains):
    if args.scope == "review":
        if args.outline and args.outline != "review":
            fail("纯综述请选择 review 提纲")
        return "review"
    if args.outline:
        return args.outline
    if args.method != "quantitative":
        return args.method
    if len(domains) == 1:
        return {"ai": "ai-method", "ms": "management", "bigdata": "bigdata"}[domains[0]]
    return "empirical"


def manuscript_sections(outline, fmt):
    for number, (chinese, english) in enumerate(OUTLINES[outline], 1):
        yield f"# {number} {chinese}" if fmt == "md" else rf"\section{{{english}}}"


OUTLINES = json.loads((SKILL / "templates/outlines.json").read_text(encoding="utf-8"))


def cmd_init(a):
    t = Path(a.task).expanduser().resolve()
    domains = [d for d in re.split(r"[,，\s]+", a.domain) if d]
    bad = [d for d in domains if d not in DOMAINS]
    if not domains or bad:
        fail(f"--domain 只能是 {', '.join(DOMAINS)} 的组合，收到：{a.domain}")
    outline = outline_for(a, domains)
    for d in DIRS:
        (t / d).mkdir(parents=True, exist_ok=True)
    tpl = SKILL / "templates"
    files = {
        "plan.md": "plan.md", "log.md": "log.md", "findings.md": "findings.md",
        "lit/search-log.md": "search-log.md", "lit/matrix.md": "matrix.md",
        "refs.bib": None, "evidence/cite-claims.jsonl": None, "evidence/numbers-allow.jsonl": None,
    }
    if paper_src(t) is None:
        files[f"paper/paper.src.{a.format}"] = f"paper.src.{a.format}"
    made = []
    for rel, src in files.items():
        p = t / rel
        if p.exists():
            continue
        text = (tpl / src).read_text(encoding="utf-8") if src else ""
        text = text.replace("<领域代码>", ", ".join(domains)).replace("<创建时间>", now())
        text = text.replace("<交付类型>", a.scope).replace("<研究方法>", a.method)
        text = text.replace("<写作提纲>", outline).replace("<章节列表>", "\n\n".join(manuscript_sections(outline, a.format)))
        p.write_text(text, encoding="utf-8")
        made.append(rel)
    print(json.dumps({"task": str(t), "domains": domains, "created": made}, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------- run / stamp / prov

OUTPUT_AREAS = ("results", "figures", "data/processed")
JUNK = {"无", "暂无", "待定", "待补", "略", "-", "—", "tbd", "todo", "n/a", "na", "同上", "见上", "同前", "不适用"}


def filled(value, minimum=1):
    """非空、非占位；“不适用”须带理由。"""
    text = re.sub(r"\s+", " ", str(value or "")).strip().strip("。.;；")
    if text.casefold() in JUNK or re.fullmatch(r"<[^<>]*>", text):
        return False
    if text.startswith("不适用"):
        return len(re.sub(r"^不适用\s*[:：（(]?\s*", "", text)) >= max(minimum, 4)
    return len(text) >= minimum


def task_rel(t, path):
    try:
        return Path(path).resolve().relative_to(t.resolve()).as_posix()
    except ValueError:
        return None


def is_result_file(rel):
    parts = (rel or "").split("/")
    return len(parts) == 2 and parts[0] == "results" and parts[1].endswith(".json")


def result_digest(data):
    payload = {key: value for key, value in data.items() if key != "_meta"}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def output_state(t):
    state = {}
    for area in OUTPUT_AREAS:
        root = t / area
        if not root.is_dir():
            continue
        for f in root.rglob("*"):
            if f.is_file() and f.name != ".DS_Store" and "__pycache__" not in f.parts and not f.name.endswith(".meta.json"):
                info = f.stat()
                state[f.relative_to(t).as_posix()] = (info.st_mtime_ns, info.st_size)
    return state


def script_path(t, script):
    path = resolve(t, script)
    if not path.is_file() or (t / "code").resolve() not in path.resolve().parents:
        fail(f"生成脚本必须位于 code/ 下：{path}")
    return path


def input_records(t, inputs):
    records = []
    for item in inputs or []:
        path = resolve(t, item)
        if not path.exists():
            fail(f"找不到输入：{path}")
        records.append({"path": item, "sha256": hash_path(path)})
    return records


def write_result_meta(path, meta):
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("结果 JSON 顶层必须是对象")
    data.pop("_meta", None)
    data["_meta"] = dict(meta, output_sha256=result_digest(data))
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return data["_meta"]["output_sha256"]


def write_figure_meta(path, meta):
    digest = hash_path(path)
    path.with_name(path.name + ".meta.json").write_text(
        json.dumps({"_meta": meta, "output_sha256": digest}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return digest


def hardcoded(script, data, label):
    """结果中的小数原样出现在脚本里时提醒，config 不计。"""
    try:
        code = script.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    found = []

    def walk(value, path):
        if isinstance(value, dict):
            for key, item in value.items():
                if path or key not in ("config", "_meta"):
                    walk(item, path + [str(key)])
        elif isinstance(value, list):
            for index, item in enumerate(value):
                walk(item, path + [str(index)])
        elif isinstance(value, float) and math.isfinite(value) and not value.is_integer():
            for text in dict.fromkeys((repr(value), f"{value:g}")):
                if re.search(rf"(?<![\w.]){re.escape(text)}(?![\w.])", code):
                    found.append(f"{label} 的 {'.'.join(path)} = {text} 原样出现在脚本 {script.name} 中，请确认不是写死的结果")
                    break

    walk(data, [])
    return found


def registered_digests(t):
    """各输出文件上次登记时的内容摘要，用来识别只改了修改时间、内容没变的文件。"""
    found = {}
    for f in (t / "results").glob("*.json") if (t / "results").is_dir() else []:
        try:
            meta = json.loads(f.read_text(encoding="utf-8")).get("_meta")
        except (ValueError, AttributeError):
            continue
        if isinstance(meta, dict) and meta.get("output_sha256"):
            found[f"results/{f.name}"] = meta["output_sha256"]
    for side in (t / "figures").rglob("*.meta.json") if (t / "figures").is_dir() else []:
        try:
            digest = json.loads(side.read_text(encoding="utf-8")).get("output_sha256")
        except (ValueError, AttributeError):
            continue
        if digest:
            found[side.with_name(side.name[:-len(".meta.json")]).relative_to(t).as_posix()] = digest
    for rel, digest in producers(t):
        if rel and rel.startswith("data/processed/"):
            found[rel] = digest
    return found


def plan_sealed(t):
    """运行时计划是否已锁定且未改动；锁定前的运行只能算探索。"""
    seal = t / "evidence/plan.sha256"
    return seal.is_file() and seal.read_text().strip() == hash_path(t / "plan.md")


def cmd_run(a):
    t = load_task(a.task)
    argv = list(a.argv or [])
    if len(argv) == 1 and " " in argv[0]:
        argv = shlex.split(argv[0])
    if not argv:
        fail("请在 -- 之后写实际执行的命令，例如：-- python3 code/train.py")
    script = script_path(t, a.script)
    if not any(resolve(t, token).resolve() == script.resolve() for token in argv if not token.startswith("-")):
        fail(f"命令中没有调用登记的脚本 {a.script}")
    inputs = input_records(t, a.inputs)
    wanted = set()
    for item in a.outputs or []:
        rel = task_rel(t, resolve(t, item))
        if not rel or not rel.startswith(tuple(f"{area}/" for area in OUTPUT_AREAS)):
            fail("--outputs 只能是 results/、figures/ 或 data/processed/ 下的文件")
        wanted.add(rel)
    runs = t / "runs"
    runs.mkdir(exist_ok=True)
    run_id = datetime.now().strftime("%Y%m%dT%H%M%S%f")[:-3] + "-" + os.urandom(3).hex()
    log = runs / f"{run_id}.log"
    record = {"id": run_id, "script": task_rel(t, script), "script_sha256": hash_path(script), "inputs": inputs,
              "argv": argv, "command": shlex.join(argv), "seed": a.seed, "plan_sha256": hash_path(t / "plan.md"),
              "sealed": plan_sealed(t), "python": sys.version.split()[0], "platform": platform.platform(), "started": now()}
    if (t / "code/ENV.md").is_file():
        record["env_sha256"] = hash_path(t / "code/ENV.md")
    registered = registered_digests(t)
    aside = runs / f"{run_id}.prev"
    for rel in sorted(wanted):
        if (t / rel).is_file():
            (aside / rel).parent.mkdir(parents=True, exist_ok=True)
            (t / rel).rename(aside / rel)
    before, clock = output_state(t), time.monotonic()
    with open(log, "wb") as handle:
        try:
            code = subprocess.run(argv, cwd=t, stdout=handle, stderr=subprocess.STDOUT, timeout=a.timeout).returncode
        except OSError as error:
            handle.write(f"\n[research run] 无法启动命令：{error}\n".encode())
            code = 127
        except subprocess.TimeoutExpired:
            handle.write(f"\n[research run] 超过 {a.timeout} 秒，已终止\n".encode())
            code = "timeout"
    after = output_state(t)
    changed, same = [], []
    for rel in sorted(rel for rel, state in after.items() if before.get(rel) != state):
        (same if rel not in wanted and rel in before and registered.get(rel) == file_digest(t, rel) else changed).append(rel)
    record.update(finished=now(), seconds=round(time.monotonic() - clock, 3), exit_code=code,
                  removed=sorted(set(before) - set(after)), outputs=[], warnings=[])
    problems = []
    if code != 0:
        problems.append(f"命令退出码 {code}")
    elif not changed:
        problems.append("本次运行没有生成或更新 results/、figures/ 或 data/processed/ 下的任何文件")
    elif wanted - set(changed):
        problems.append("指定输出没有由本次运行生成：" + ", ".join(sorted(wanted - set(changed))))
    parsed = {}
    for rel in changed if not problems else []:
        if is_result_file(rel):
            try:
                parsed[rel] = json.loads((t / rel).read_text(encoding="utf-8"))
                if not isinstance(parsed[rel], dict):
                    raise ValueError("顶层不是对象")
            except ValueError as error:
                problems.append(f"{rel} 不是合法的结果 JSON（{error}）")
    if same:
        record["unchanged"] = same
    if problems:
        record.update(status="failed", problems=problems, touched=changed)
        for rel in sorted(wanted):
            if (aside / rel).is_file():
                (aside / rel).replace(t / rel)
    else:
        meta = {key: record[key] for key in ("script", "script_sha256", "inputs", "command", "seed")}
        meta.update(run=run_id, created=record["finished"])
        for rel in changed:
            if is_result_file(rel):
                kind, digest = "result", write_result_meta(t / rel, meta)
                record["warnings"] += hardcoded(script, parsed[rel], rel)
            elif rel.startswith("figures/"):
                kind, digest = "figure", write_figure_meta(t / rel, meta)
            else:
                kind, digest = "data", hash_path(t / rel)
            record["outputs"].append({"path": rel, "kind": kind, "sha256": digest})
        record["status"] = "ok"
    if aside.is_dir():
        shutil.rmtree(aside)
    record.update(log=f"runs/{log.name}", log_sha256=hash_path(log))
    (runs / f"{run_id}.json").write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if problems:
        tail = log.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]
        report(f"运行 {run_id} 失败，没有登记任何输出", False,
               problems + [f"内容与上次登记相同、只改了修改时间，未登记：{', '.join(same)}。确为重新计算的，加 --outputs 声明后重跑"
                           for _ in [0] if same] + (["日志末尾："] + tail if tail else []) +
               [f"运行记录保留在 runs/{run_id}.json，请在 log.md 记录这次失败"])
        sys.exit(1)
    report(f"运行 {run_id} 成功，登记 {len(record['outputs'])} 个输出", True,
           [f"{o['kind']}：{o['path']}" for o in record["outputs"]] + [f"[提醒] {w}" for w in record["warnings"]] +
           [f"[提醒] 内容与上次登记相同、只改了修改时间，未登记：{', '.join(same)}" for _ in [0] if same] +
           ([] if inputs else ["[提醒] 未登记任何输入，数据或配置变化将无法追踪"]))


def cmd_stamp(a):
    t = load_task(a.task)
    f = resolve(t, a.file).resolve()
    if not f.is_file():
        fail(f"找不到输出文件：{f}")
    rel = task_rel(t, f)
    if not (is_result_file(rel) or (rel or "").startswith("figures/")):
        fail("只能登记 results/ 顶层 JSON 或 figures/ 下的文件")
    script = script_path(t, a.script)
    if not filled(a.command, 2) or not filled(a.note, 8):
        fail("外部运行须用 --command 写实际命令，用 --note 写运行位置、作业号和时间（至少 8 个字）")
    log = resolve(t, a.log).resolve()
    if not task_rel(t, log) or not log.is_file() or not log.stat().st_size:
        fail("--log 须是任务目录内非空的运行日志，例如 runs/external/<作业号>.log")
    meta = {"mode": "external", "script": task_rel(t, script), "script_sha256": hash_path(script),
            "inputs": input_records(t, a.inputs), "command": a.command, "seed": a.seed, "note": a.note.strip(), "sealed": plan_sealed(t),
            "log": task_rel(t, log), "log_sha256": hash_path(log), "created": now()}
    try:
        write_result_meta(f, meta) if is_result_file(rel) else write_figure_meta(f, meta)
    except ValueError as error:
        fail(f"{rel}：{error}")
    print(f"已登记外部运行结果 {rel}。它不是本地执行的结果，gate 会单列，审稿报告须逐个核对运行日志")


def check_meta(t, meta, label):
    if not isinstance(meta, dict):
        return [f"{label}：_meta 格式不对"]
    errs = []
    s = resolve(t, meta.get("script") or "")
    if not meta.get("script") or not s.is_file():
        errs.append(f"{label}：生成脚本不存在（{meta.get('script')}）")
    elif (t / "code").resolve() not in s.resolve().parents:
        errs.append(f"{label}：生成脚本不在 code/ 下")
    elif hash_path(s) != meta.get("script_sha256"):
        errs.append(f"{label}：脚本 {meta['script']} 在出结果后被改过，需用 run 重跑")
    if not isinstance(meta.get("command"), str) or not meta["command"].strip():
        errs.append(f"{label}：未登记执行命令")
    if not isinstance(meta.get("inputs"), list):
        return errs + [f"{label}：缺少输入清单或格式错误"]
    for i in meta["inputs"]:
        if not isinstance(i, dict) or not i.get("path"):
            errs.append(f"{label}：输入记录无效")
            continue
        p = resolve(t, i.get("path", ""))
        if not p.exists():
            errs.append(f"{label}：输入 {i.get('path')} 不存在")
        elif hash_path(p) != i.get("sha256"):
            errs.append(f"{label}：输入 {i['path']} 在出结果后变了，需用 run 重跑")
    return errs


def load_run(t, run_id):
    if not isinstance(run_id, str) or not re.fullmatch(r"[\w\-]+", run_id):
        return None
    try:
        record = json.loads((t / "runs" / f"{run_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def producers(t):
    found = {}
    for path in sorted((t / "runs").glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if isinstance(record, dict) and record.get("status") == "ok" and record.get("exit_code") == 0:
            for output in record.get("outputs") or []:
                if isinstance(output, dict):
                    found[(output.get("path"), output.get("sha256"))] = record
    return found


def check_log(t, meta, label):
    log = resolve(t, str(meta.get("log") or ""))
    if not meta.get("log") or not log.is_file() or hash_path(log) != meta.get("log_sha256"):
        return [f"{label}：运行日志 {meta.get('log')} 缺失或在登记后被修改"]
    return []


def file_digest(t, rel):
    path = t / rel
    if not is_result_file(rel):
        return hash_path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return None
    return result_digest(data) if isinstance(data, dict) else None


def lineage(t, inputs, label, made, seen):
    """沿运行记录追到原始数据：results/ 和 data/processed/ 下的输入必须由成功的 run 生成。"""
    errs = []
    for item in inputs if isinstance(inputs, list) else []:
        if not isinstance(item, dict):
            continue
        path = resolve(t, str(item.get("path") or ""))
        files = sorted(x for x in path.rglob("*") if x.is_file()) if path.is_dir() else [path]
        for file in files:
            rel = task_rel(t, file)
            if (not rel or not rel.startswith(("data/processed/", "results/")) or not file.is_file()
                    or file.name.endswith(".meta.json") or file.name == ".DS_Store" or "__pycache__" in file.parts):
                continue
            digest = file_digest(t, rel)
            if (rel, digest) in seen:
                continue
            seen.add((rel, digest))
            record = made.get((rel, digest))
            if record is None:
                try:
                    meta = json.loads(file.read_text(encoding="utf-8")).get("_meta") if is_result_file(rel) else None
                except (ValueError, AttributeError):
                    meta = None
                if isinstance(meta, dict) and meta.get("mode") == "external":
                    continue
                errs.append(f"{label}：上游输入 {rel} 没有对应的 run 生成记录，或生成后被改动，请用 run 从原始数据重新生成")
                continue
            upstream = f"{label} ← {rel}（运行 {record.get('id')}）"
            errs += check_meta(t, record, upstream) + check_log(t, record, upstream)
            errs += lineage(t, record.get("inputs"), upstream, made, seen)
    return errs


def reused(log_text, rel):
    """log.md 中类型为“沿用旧结果”、内容列出该文件且写了原因的行。"""
    return any(len(row) > 3 and row[1] == "沿用旧结果" and rel in split_ids(row[2], slash=False) and filled(row[3], 4)
               for row in rows(log_text))


def check_output(t, meta, rel, digest, context, warnings, data=None):
    made, sealed, log_text = context
    if not isinstance(meta, dict):
        return [f"{rel}：_meta 格式不对"]
    if meta.get("mode") == "external":
        errs = check_meta(t, meta, rel) + check_log(t, meta, rel) + lineage(t, meta.get("inputs"), rel, made, set())
        if not filled(meta.get("note"), 8):
            errs.append(f"{rel}：外部运行缺少运行位置和作业说明")
        if warnings is not None:
            warnings.append(f"[外部运行] {rel}：{meta.get('note')}。未在本地执行，审稿须核对日志 {meta.get('log')}")
        return errs
    if not meta.get("run"):
        return [f"{rel}：旧版登记，没有运行记录。用 run 重新生成；只能在外部运行的用 stamp --note --log 登记"]
    record = load_run(t, meta["run"])
    if record is None:
        return [f"{rel}：运行记录 runs/{meta['run']}.json 缺失或损坏"]
    if record.get("status") != "ok" or record.get("exit_code") != 0:
        return [f"{rel}：运行 {meta['run']} 未成功，结果不能使用"]
    if not any(isinstance(o, dict) and o.get("path") == rel and o.get("sha256") == digest for o in record.get("outputs") or []):
        return [f"{rel}：内容与运行 {meta['run']} 的输出记录不符，可能在运行后被修改，请用 run 重跑"]
    errs = check_meta(t, record, rel) + check_log(t, record, rel) + lineage(t, record.get("inputs"), rel, made, set())
    if sealed and record.get("plan_sha256") != sealed and not reused(log_text, rel):
        errs.append(f"{rel}：运行时的计划版本与当前锁定版本不同。按新计划重跑；确可沿用时在 log.md 加一行，类型写“沿用旧结果”，内容写 {rel}，并写明理由")
    if warnings is not None and data is not None:
        warnings.extend("[提醒] " + w for w in hardcoded(resolve(t, str(record.get("script"))), data, rel))
    return errs


def check_prov(t, warnings=None):
    errs, n = [], 0
    seal = t / "evidence/plan.sha256"
    log = t / "log.md"
    context = (producers(t), seal.read_text().strip() if seal.is_file() else None,
               log.read_text(encoding="utf-8") if log.is_file() else "")
    for f in sorted((t / "results").glob("*.json")):
        n += 1
        rel = f"results/{f.name}"
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except ValueError as e:
            errs.append(f"{rel}：不是合法 JSON（{e}）")
            continue
        if not isinstance(data, dict) or "_meta" not in data:
            errs.append(f"{rel}：没有来源登记（用 run 生成）")
            continue
        if not isinstance(data["_meta"], dict) or data["_meta"].get("output_sha256") != result_digest(data):
            errs.append(f"{rel}：缺少结果摘要或内容已变，请用 run 重跑")
            continue
        errs += check_output(t, data["_meta"], rel, result_digest(data), context, warnings, data)
    if (t / "figures").is_dir():
        for f in sorted((t / "figures").rglob("*")):
            if not f.is_file() or f.name.startswith(".") or f.name.endswith(".meta.json"):
                continue
            n += 1
            rel = f.relative_to(t).as_posix()
            side = f.with_name(f.name + ".meta.json")
            if not side.is_file():
                errs.append(f"{rel}：没有来源登记（用 run 生成）")
                continue
            try:
                sm = json.loads(side.read_text(encoding="utf-8"))
                if not isinstance(sm, dict):
                    raise ValueError("应为对象")
            except ValueError as error:
                errs.append(f"{side.name}：登记文件损坏（{error}）")
                continue
            if hash_path(f) != sm.get("output_sha256"):
                errs.append(f"{rel}：图在登记后被替换或修改，需用 run 重新生成")
                continue
            errs += check_output(t, sm.get("_meta"), rel, hash_path(f), context, warnings)
    return errs, n


def external_outputs(t):
    found = []
    for f in sorted((t / "results").glob("*.json")):
        try:
            meta = json.loads(f.read_text(encoding="utf-8")).get("_meta")
        except (ValueError, AttributeError):
            continue
        if isinstance(meta, dict) and meta.get("mode") == "external":
            found.append(f"results/{f.name}")
    for side in sorted((t / "figures").rglob("*.meta.json")) if (t / "figures").is_dir() else []:
        try:
            meta = json.loads(side.read_text(encoding="utf-8")).get("_meta")
        except (ValueError, AttributeError):
            continue
        if isinstance(meta, dict) and meta.get("mode") == "external":
            found.append(side.with_name(side.name[:-len(".meta.json")]).relative_to(t).as_posix())
    return found


def cmd_prov(a):
    t = load_task(a.task)
    warnings = []
    errs, n = check_prov(t, warnings)
    report(f"来源登记（{n} 个结果 / 图）", not errs, errs + warnings)
    sys.exit(1 if errs else 0)


# ---------------------------------------------------------------- render

PH = re.compile(r"\{\{r:([A-Za-z0-9_\-]+)((?:\.[^.|{}\s]+)*)(?:\|([^{}]*))?\}\}")
PH_LOOSE = re.compile(r"\{\{\s*r\s*:[^{}]*\}\}")


def tex_body(text):
    return re.sub(PH_LOOSE.pattern + r"|(?<!\\)%[^\n]*",
                  lambda match: blank(match[0]) if match[0].startswith("%") else match[0], text)


def render_text(t, text, ext="md"):
    cache, errs = {}, []

    def load(stem):
        if stem not in cache:
            p = t / "results" / f"{stem}.json"
            try:
                cache[stem] = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None
            except ValueError:
                cache[stem] = None
        return cache[stem]

    def sub(m):
        stem, path, spec = m.group(1), m.group(2), m.group(3)
        where = f"第 {line_of(text, m.start())} 行 {m.group(0)}"
        d = load(stem)
        if d is None:
            errs.append(f"{where}：results/{stem}.json 不存在或不是合法 JSON")
            return m.group(0)
        if not isinstance(d, dict) or "_meta" not in d:
            errs.append(f"{where}：results/{stem}.json 没有来源登记，不能引用")
            return m.group(0)
        if not isinstance(d["_meta"], dict) or d["_meta"].get("output_sha256") != result_digest(d):
            errs.append(f"{where}：结果摘要不匹配或缺失，请重跑后登记")
            return m.group(0)
        cur = d
        for k in [x for x in path.split(".") if x]:
            if k == "_meta":
                errs.append(f"{where}：不能引用 _meta")
                return m.group(0)
            if isinstance(cur, dict) and k in cur:
                cur = cur[k]
            elif isinstance(cur, list) and re.fullmatch(r"-?\d+", k) and -len(cur) <= int(k) < len(cur):
                cur = cur[int(k)]
            else:
                errs.append(f"{where}：找不到键 {k}")
                return m.group(0)
        if cur is None or isinstance(cur, (dict, list)):
            errs.append(f"{where}：值不是标量")
            return m.group(0)
        if isinstance(cur, float) and not math.isfinite(cur):
            errs.append(f"{where}：值为 {cur}，不是有限数值，请检查计算过程")
            return m.group(0)
        try:
            value = format(cur, spec) if spec else str(cur)
            return re.sub(r"(?<!\\)%", r"\\%", value) if ext == "tex" else value
        except (ValueError, TypeError) as e:
            errs.append(f"{where}：格式 {spec} 不适用（{e}）")
            return m.group(0)

    for m in PH_LOOSE.finditer(text):
        if not PH.fullmatch(m.group(0)):
            errs.append(f"第 {line_of(text, m.start())} 行 {m.group(0)}：占位符格式不对")
    out = PH.sub(sub, text)
    return out, errs, len(PH.findall(text))


def check_render(t, write=True):
    src = paper_src(t)
    if src is None:
        return ["缺 paper/paper.src.md 或 paper/paper.src.tex"], 0
    out, errs, n = render_text(t, src.read_text(encoding="utf-8"), src.suffix[1:])
    if not errs and write:
        src.with_name(src.name.replace(".src", "")).write_text(out, encoding="utf-8")
    return errs, n


def cmd_render(a):
    t = load_task(a.task)
    errs, n = check_render(t)
    src = paper_src(t)
    title = f"渲染论文（{n} 个占位符）" + ("" if errs or not src else f" → {src.with_name(src.name.replace('.src', '')).relative_to(t)}")
    report(title, not errs, errs)
    sys.exit(1 if errs else 0)


# ---------------------------------------------------------------- audit

HAN_DIGITS = "零〇一二两三四五六七八九十百千万亿壹贰叁肆伍陆柒捌玖拾佰仟萬億"
HAN_VALUE = rf"[{HAN_DIGITS}]+(?:点[{HAN_DIGITS}]+)?"
HAN_UNIT = r"(?:个百分点|百分比|倍|成[零一二三四五六七八九]?|名|人(?!为|性)|位|家|户|例|条|次|份|项|组|笔|篇|台|秒|分钟|小时|天|周|个月|年(?!级)|元|美元|(?:个)?(?:样本|用户|数据集|观测|对象|企业|城市|类别|模型|百分点|实验|患者|受访者|记录))"
NUM = re.compile(
    rf"(?:约|近|超过|不足|大约)?一半|翻(?:了)?[{HAN_DIGITS}]+番|"
    rf"(?<![第{HAN_DIGITS}])(?!一次性|一成不变|一位数)(?:约|近|超过|不足|大约)?[正负]?(?:{HAN_VALUE}分之(?:{HAN_VALUE}|\d+(?:\.\d+)?)|"
    rf"{HAN_VALUE}(?:余|多|来)?(?:{HAN_UNIT}|[%％])|[{HAN_DIGITS}]+点[{HAN_DIGITS}]+|数(?:十|百|千|万|亿){HAN_UNIT})"
    r"|(?<![A-Za-z0-9_.\\])[-+−]?(?:\d+(?:[.,]\d+)*|\.\d+)(?:[eE][-+]?\d+)?(?:\s?\\?[%％])?")
ADVISORY_COUNT = re.compile(
    rf"(?<![第{HAN_DIGITS}约近])(?:一(?:个(?:模型|框架|方法|例子|问题)|项(?:研究|工作|调查|任务)|"
    r"组(?:实验|测试|对照|分析)|篇(?:文献|文章|论文))|再一次|[一两二]位(?:审稿人|评审人|审稿专家))")
REFS = re.compile(
    r"(?:Figures?|Figs?\.|Tables?|Tabs?\.|Sections?|Secs?\.|§|Eqs?\.|Equations?|Appendix|Algorithms?|Alg\.|"
    r"Chapters?|Lines?|Lemmas?|Theorems?|Propositions?|Corollar(?:y|ies)|Definitions?|Hypothes[ie]s|Steps?|"
    r"图|表|式|公式|附录|算法|定理|引理|命题|推论|定义|假设|步骤|第)"
    r"\s*~?\(?\s*[A-Z]?\d+(?:[.\-–]\d+)*[a-z]?\)?(?:\s*[章节条部分步行])?", re.I)
YEARS = [
    r"\b(?:19|20)\d{2}\s*(?:[–—-]{1,3}|to)\s*(?:19|20)\d{2}\b(?=\s*(?:$|[.,;:)]|年)|\s+(?:period|years?)\b)",
    r"(?:19|20)\d{2}\s*年",
    r"[一二][零〇一二三四五六七八九]{3}年",
    r"\b(?:in|since|until|by|from|to|during|before|after|early|late|mid)\s+(?:19|20)\d{2}\b(?=\s*(?:$|[.,;:)](?!\d))|\s+(?:and|or|was|were|to|through|when|onwards?)\b)",
    r"\(\s*(?:19|20)\d{2}[a-z]?\s*\)",
    r",\s*(?:19|20)\d{2}[a-z]?\s*[);]",
]
TEX_ALL = ["ref", "eqref", "autoref", "cref", "Cref", "pageref", "label", "[a-zA-Z]*cite[a-zA-Z]*",
           "includegraphics", "input", "include", "usepackage", "documentclass", "bibliography",
           "bibliographystyle", "url", "begin", "end", "hspace", "vspace", "setlength", "addtolength",
           "setcounter", "cmidrule", "cline", "graphicspath", "linespread"]
TEX_N = {"multicolumn": 2, "multirow": 2, "resizebox": 2, "fontsize": 2, "href": 1, "scalebox": 1}


def audit_mask(text, ext, warnings=None):
    text = mask(text, PH_LOOSE.pattern)
    if ext == "md":
        text = mask(text, r"```.*?```|~~~.*?~~~", re.S)
        text = mask(text, r"<!--.*?-->", re.S)
        text = mask(text, r"\]\([^)]*\)|\{#[^}]*\}")
        text = mask(text, r"(?<![A-Za-z0-9_.])@[\w:./#-]+")
        text = mask(text, r"(?m)^\s*#{1,6}\s*[\d.]+|^\s*\d+[.)](?=\s)")
    else:
        text = mask(text, r"(?<!\\)%[^\n]*")
    if ext == "tex":
        opt = r"(?:\s*\[[^\]]*\]|\s*\([^)]*\))*"
        text = mask(text, r"\\(?:" + "|".join(TEX_ALL) + r")\*?" + opt + r"(?:\s*\{[^{}]*\})*")
        for name, n in TEX_N.items():
            text = mask(text, r"\\" + name + r"\*?" + opt + r"(?:\s*\{[^{}]*\}){" + str(n) + "}")
        text = mask(text, r"\\\\\s*\[[^\]]*\]")
    text = mask(text, r"https?://\S+|\b[\w.+-]+@[\w-]+\.[\w.]+")
    # 含数字的标识符：GPT-4、ResNet-50、H100、F1、v2.1、Llama-3-8B 等
    text = re.sub(r"(?<![A-Za-z0-9_])[A-Za-z][A-Za-z0-9]*(?:[-_./][A-Za-z0-9]+)*",
                  lambda m: blank(m.group(0)) if re.search(r"\d", m.group(0)) else m.group(0), text)
    text = mask(text, REFS.pattern, re.I)
    for year_pattern in YEARS:
        text = mask(text, year_pattern, re.I | re.M)

    found = []

    def advisory(match):
        found.append(f"第 {line_of(text, match.start())} 行「{match[0]}」")
        return blank(match[0])

    text = ADVISORY_COUNT.sub(advisory, text)
    if found and warnings is not None:
        warnings.append("[提醒] 以下叙述若指实际数量，请核对来源：" + "、".join(found))
    return text


def norm_num(s):
    return s.replace("−", "-").replace(" ", "").replace(r"\%", "%")


def load_allow(t):
    p = t / "evidence" / "numbers-allow.jsonl"
    allow, errs = [], []
    if p.is_file():
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                e = json.loads(line)
            except ValueError:
                errs.append(f"numbers-allow.jsonl 第 {i} 行不是合法 JSON")
                continue
            if not isinstance(e, dict) or e.get("literal") is None or not str(e["literal"]).strip() or not str(e.get("source") or "").strip():
                errs.append(f"numbers-allow.jsonl 第 {i} 行缺 literal 或 source")
                continue
            if "line" in e and (type(e["line"]) is not int or e["line"] < 1):
                errs.append(f"numbers-allow.jsonl 第 {i} 行 line 须是从 1 开始的行号")
                continue
            if "line" not in e and not str(e.get("context") or "").strip():
                errs.append(f"numbers-allow.jsonl 第 {i} 行须用 line 或 context 限定位置，不能对全文放行")
                continue
            context = norm_num(str(e.get("context") or ""))
            literal = norm_num(str(e["literal"]))
            if context and (literal not in context or len(context.replace(literal, "", 1).strip()) < 2):
                errs.append(f"numbers-allow.jsonl 第 {i} 行 context 须是包含该数字的原文片段，并带上至少两个字的上下文")
                continue
            e["_row"] = i
            allow.append(e)
    return allow, errs


def allowed(entry, literal, number, raw_line, span, repeats):
    """例外只覆盖指定位置：context 须包住这个数字；只写 line 时该行不能有同值数字。"""
    if norm_num(str(entry["literal"])) != literal or entry.get("line", number) != number:
        return False
    context = str(entry.get("context") or "")
    if context:
        return any(start <= span[0] and start + len(context) >= span[1]
                   for start in (m.start() for m in re.finditer(re.escape(context), raw_line)))
    return repeats == 1


def check_audit(t, warnings=None):
    src = paper_src(t)
    if src is None:
        return ["缺 paper/paper.src.md 或 paper/paper.src.tex"], 0
    raw = src.read_text(encoding="utf-8")
    masked = audit_mask(raw, src.suffix[1:], warnings)
    allow, errs = load_allow(t)
    raw_lines = raw.splitlines()
    usable = []
    for e in allow:
        context = str(e.get("context") or "")
        if context:
            scope = raw_lines[e["line"] - 1] if "line" in e and e["line"] <= len(raw_lines) else raw
            count = scope.count(context)
            if count > 1:
                where = f"第 {e['line']} 行" if "line" in e else "正文"
                errs.append(f"numbers-allow.jsonl 第 {e['_row']} 行 context 在{where}出现 {count} 次，须扩展到只匹配一处，或加 line")
                continue
        usable.append(e)
    allow = usable
    found = 0
    for ln, line in enumerate(masked.splitlines(), 1):
        matches = list(NUM.finditer(line))
        for m in matches:
            lit = norm_num(m.group(0))
            found += 1
            ctx = raw_lines[ln - 1] if ln - 1 < len(raw_lines) else ""
            repeats = sum(norm_num(other.group(0)) == lit for other in matches)
            ok = any(allowed(e, lit, ln, ctx, m.span(), repeats) for e in allow)
            if not ok:
                snippet = ctx.strip()
                snippet = snippet if len(snippet) <= 90 else snippet[:87] + "…"
                errs.append(f"第 {ln} 行「{m.group(0).strip()}」：{snippet}")
    return errs, found


def cmd_audit(a):
    t = load_task(a.task)
    warnings = []
    errs, n = check_audit(t, warnings)
    report(f"数字来源审计（源文件中 {n} 个字面数字）", not errs,
           errs + warnings + (["→ 结果数字改成 {{r:文件.键|格式}}；确属参数 / 常数 / 文献数字的，登记到 evidence/numbers-allow.jsonl，"
                               "写来源，并用包含该数字的原文片段 context 或 line 限定位置"] if errs else []))
    sys.exit(1 if errs else 0)


# ---------------------------------------------------------------- bib

def parse_bib(text):
    entries, i, n = {}, 0, len(text)
    head = re.compile(r"@\s*(\w+)\s*([{(])")
    while True:
        m = head.search(text, i)
        if not m:
            break
        typ, j, depth = m.group(1).lower(), m.end(), 1
        close = "}" if m.group(2) == "{" else ")"
        while j < n and depth:
            c = text[j]
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
            elif c == ")" and close == ")" and depth == 1:
                depth = 0
            j += 1
        body, i = text[m.end():j - 1], j
        if typ in ("comment", "preamble", "string"):
            continue
        key, _, rest = body.partition(",")
        fields = parse_fields(rest)
        fields["_type"] = typ
        entries[key.strip()] = fields
    return entries


def parse_fields(s):
    fields, i, n = {}, 0, len(s)
    name_re = re.compile(r"\s*,?\s*([\w\-:]+)\s*=\s*")
    while i < n:
        m = name_re.match(s, i)
        if not m:
            break
        name, i, parts = m.group(1).lower(), m.end(), []
        while i < n:
            if s[i] == "{":
                depth, j = 1, i + 1
                while j < n and depth:
                    depth += {"{": 1, "}": -1}.get(s[j], 0)
                    j += 1
                parts.append(s[i + 1:j - 1])
                i = j
            elif s[i] == '"':
                j, depth = i + 1, 0
                while j < n and not (s[j] == '"' and depth == 0 and s[j - 1] != "\\"):
                    depth += {"{": 1, "}": -1}.get(s[j], 0)
                    j += 1
                parts.append(s[i + 1:j])
                i = j + 1
            else:
                m2 = re.match(r"[^,#}\s]+", s[i:])
                parts.append(m2.group(0) if m2 else "")
                i += len(m2.group(0)) if m2 else 1
            k = i
            while k < n and s[k].isspace():
                k += 1
            if k < n and s[k] == "#":
                i = k + 1
                while i < n and s[i].isspace():
                    i += 1
                continue
            break
        fields[name] = " ".join("".join(parts).split())
    return fields


def detex(s):
    s = re.sub(r"\\[`'^\"~=.uvHtcdbk]\s*\{?([A-Za-z])\}?", r"\1", s or "")
    s = re.sub(r"\\[a-zA-Z]+\*?", " ", s)
    return s.replace("{", "").replace("}", "").replace("~", " ")


def norm(s):
    s = unicodedata.normalize("NFKD", detex(s))
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"<[^>]+>", " ", s)
    s = re.sub(r"[^\w\s]", " ", s.lower())
    return " ".join(s.split())


def title_sim(a, b):
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    r = difflib.SequenceMatcher(None, a, b).ratio()
    short, long_ = sorted((a, b), key=len)
    if len(short) >= 20 and long_.startswith(short):
        r = max(r, 0.95)
    return r


def bib_year(f):
    m = re.search(r"(1[5-9]|20)\d{2}", f.get("year", "") or f.get("date", ""))
    return int(m.group(0)) if m else None


def bib_first_family(author):
    if not author:
        return ""
    first = re.split(r"\s+and\s+", detex(author).strip(), maxsplit=1)[0].strip()
    if "," in first:
        fam = first.split(",")[0]
    else:
        fam = first.split()[-1] if first.split() else ""
    return norm(fam)


last_arxiv_request = None


def http_get(url, accept="application/json"):
    global last_arxiv_request
    last = None
    for attempt in range(3):
        if urllib.parse.urlsplit(url).hostname == "export.arxiv.org":
            if last_arxiv_request is not None:
                time.sleep(max(0, 3.0 - (time.monotonic() - last_arxiv_request)))
            last_arxiv_request = time.monotonic()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
            with urllib.request.urlopen(req, timeout=25) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return 404, b""
            if e.code in (429, 500, 502, 503, 504):
                last = e
                time.sleep(2 * (attempt + 1))
                continue
            return e.code, b""
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = e
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"网络错误：{last}")


def cr_record(msg):
    titles = list(msg.get("title") or [])
    subs = msg.get("subtitle") or []
    years = set()
    for k in ("issued", "published-print", "published-online", "published"):
        dp = (msg.get(k) or {}).get("date-parts") or [[None]]
        if dp and dp[0] and dp[0][0]:
            years.add(int(dp[0][0]))
    return {"titles": titles + [f"{x}: {s}" for x in titles for s in subs], "years": years,
            "type": msg.get("type"), "venues": msg.get("container-title") or [],
            "preprint": msg.get("type") == "posted-content" and msg.get("subtype", "preprint") == "preprint",
            "publication": [link.get("id") for link in (msg.get("relation") or {}).get("is-preprint-of", [])],
            "fams": [norm(a.get("family") or a.get("name") or "") for a in msg.get("author") or []],
            "id": "doi:" + (msg.get("DOI") or "")}


def crossref_doi(doi):
    st, body = http_get("https://api.crossref.org/works/" + urllib.parse.quote(doi, safe="/:()"))
    if st == 404:
        return None
    if st != 200:
        raise RuntimeError(f"Crossref 返回 HTTP {st}")
    return cr_record(json.loads(body)["message"])


def datacite_doi(doi):
    st, body = http_get("https://api.datacite.org/dois/" + urllib.parse.quote(doi, safe=""))
    if st == 404:
        return None
    if st != 200:
        raise RuntimeError(f"DataCite 返回 HTTP {st}")
    at = json.loads(body)["data"]["attributes"]
    return {"titles": [x.get("title", "") for x in at.get("titles") or []],
            "preprint": (at.get("types") or {}).get("resourceTypeGeneral") == "Preprint",
            "publication": [link.get("relatedIdentifier") for link in at.get("relatedIdentifiers") or []
                            if link.get("relationType") == "IsPreprintOf"],
            "years": {int(at["publicationYear"])} if at.get("publicationYear") else set(),
            "fams": [norm(c.get("familyName") or (c.get("name") or "").split(",")[0]) for c in at.get("creators") or []],
            "id": "doi:" + doi}


def arxiv_id(f):
    m = re.match(r"(?:https?://(?:dx\.)?doi\.org/|doi:\s*)?10\.48550/arxiv\.(.+)", f.get("doi", ""), re.I)
    if m:
        return m.group(1)
    idpat = r"((?:\d{4}\.\d{4,5}|[a-z\-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?)"
    ep = f.get("eprint", "").strip()
    if ep and (f.get("archiveprefix", "").lower() == "arxiv" or re.fullmatch(idpat, ep, re.I)):
        m = re.search(idpat, ep, re.I)
        if m:
            return m.group(1)
    for k in ("journal", "url", "note", "howpublished", "booktitle"):
        m = re.search(r"arxiv[^0-9a-z]*(?:org/(?:abs|pdf)/)?" + idpat, f.get(k, ""), re.I)
        if m:
            return m.group(1)
    return None


def arxiv_record(aid):
    st, body = http_get("https://export.arxiv.org/api/query?max_results=1&id_list=" + urllib.parse.quote(aid),
                        "application/atom+xml")
    if st != 200:
        raise RuntimeError(f"arXiv 返回 HTTP {st}")
    ns = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
    e = ET.fromstring(body).find("a:entry", ns)
    if e is None:
        return None
    title = " ".join((e.findtext("a:title", "", ns) or "").split())
    if not title or title.lower() == "error":
        return None
    first = e.findtext("a:published", "", ns)[:4]
    updated = e.findtext("a:updated", "", ns)[:4]
    returned = e.findtext("a:id", "", ns).split("/abs/")[-1]
    if not first.isdigit() or not re.fullmatch(re.escape(aid) + ("" if re.search(r"v\d+$", aid) else r"(?:v\d+)?"), returned, re.I):
        raise ValueError("arXiv 返回的标识、版本或首发年无法确认")
    fams = [norm((a.findtext("a:name", "", ns) or "").split()[-1]) for a in e.findall("a:author", ns)
            if (a.findtext("a:name", "", ns) or "").split()]
    return {"titles": [title], "years": {int(first)}, "fams": fams, "id": f"arXiv:{aid}",
            "publication": [e.findtext(tag, "", ns).strip() for tag in ("arxiv:doi", "arxiv:journal_ref")],
            "category": [item.get("term", "") for item in e.findall("a:category", ns)],
            "first_year": first, "revision_year": updated}


@functools.lru_cache(maxsize=4)
def neurips_index(year):
    root = "https://proceedings.neurips.cc"
    status, body = http_get(f"{root}/paper_files/paper/{year}", "text/html")
    if status != 200:
        raise RuntimeError(f"NeurIPS HTTP {status}")
    papers = {}
    for url, title, authors in re.findall(r'<a [^>]*href="([^"]+-Abstract[^"/]*)"[^>]*>(.*?)</a>\s*'
                                          r'<span class="paper-authors">([^<]*)</span>', body.decode(), re.S):
        first = html.unescape(authors).split(",")[0]
        key = norm(html.unescape(title)), bib_first_family(first)
        papers[key] = urllib.parse.urljoin(root, url) if key not in papers else None
    if not papers:
        raise RuntimeError("未能读取 NeurIPS 论文列表")
    return papers


def publication_candidates(record):
    candidates = [item for item in record.get("publication", []) if item]
    issues = []
    if candidates:
        return candidates, issues
    title, family = record["titles"][0], record["fams"][0]
    year = record.get("first_year")
    if year and year.isdigit() and any(code.startswith(("cs.", "stat.ML")) for code in record.get("category", [])):
        try:
            link = neurips_index(year).get((norm(title), family))
            if link:
                return [f"NeurIPS {year} {link}"], issues
        except (RuntimeError, ValueError) as error:
            issues.append(str(error))
    try:
        query = urllib.parse.urlencode({"query.bibliographic": f"{title} {family}", "rows": 10,
                                        "filter": "type:journal-article,type:proceedings-article"})
        status, body = http_get("https://api.crossref.org/works?" + query)
        if status != 200:
            raise RuntimeError(f"Crossref HTTP {status}")
        for item in json.loads(body)["message"]["items"]:
            candidate = cr_record(item)
            if (item.get("type") in {"journal-article", "proceedings-article"} and candidate["fams"][:1] == [family]
                    and any(title_sim(title, other) >= 0.95 for other in candidate["titles"])):
                candidates.append(f"{candidate['id']} {sorted(candidate['years'])}")
    except (RuntimeError, ValueError, KeyError) as error:
        issues.append(str(error))
    return candidates, issues


def compare(f, rec):
    probs = []
    sim = max((title_sim(f.get("title", ""), x) for x in rec["titles"]), default=0.0)
    if sim < 0.9:
        probs.append(f"标题不符（相似度 {sim:.2f}，实际：{rec['titles'][0] if rec['titles'] else '无'}）")
    y = bib_year(f)
    if not y:
        probs.append("bib 缺年份")
    elif y not in rec["years"]:
        probs.append(f"年份不符（bib {y}，实际 {sorted(rec['years'])}）")
    fam = bib_first_family(f.get("author", ""))
    first = rec["fams"][0] if rec["fams"] else ""
    if not fam:
        probs.append("bib 缺作者")
    elif not first or fam != first:
        probs.append(f"第一作者不符（bib {fam}，实际 {first}）")
    return sim, probs


def venue_name(name):
    name = norm(name)
    for venue, pattern in (("NeurIPS", r"neurips|nips|advances in neural information processing systems"),
                           ("ICML", r"icml|international conference on machine learning"),
                           ("ICLR", r"iclr|international conference on learning representations")):
        if re.search(rf"\b(?:{pattern})\b", name) and not re.search(r"\b(?:workshops?|tutorials?)\b", name):
            return venue
    return name


class ProceedingsMetadata(HTMLParser):
    def __init__(self):
        super().__init__()
        self.fields = {}

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "meta" and values.get("content"):
            self.fields.setdefault(values.get("name"), []).append(values["content"])


def official_proceedings(entry):
    venue = venue_name(entry.get("booktitle", ""))
    year = bib_year(entry)
    title = norm(entry["title"])
    author = bib_first_family(entry.get("author", ""))
    url = entry.get("url", "").strip().replace(r"\_", "_")
    if not (venue and year and title and author):
        return None
    if venue == "NeurIPS":
        link = neurips_index(str(year)).get((title, author))
        if not link:
            return {"status": "unverified", "detail": f"NeurIPS {year} 索引无唯一匹配，请核对正式版或提供凭证"}
        if url:
            path = urllib.parse.urlsplit(url)
            if path.hostname not in ("proceedings.neurips.cc", "papers.nips.cc", "papers.neurips.cc") or not re.search(
                    rf"/{year}/(?:hash|file)/{re.escape(link.split('/')[-1].split('-')[0])}-(?:Abstract|Paper)[^/]*$", path.path):
                return {"status": "mismatch", "detail": f"URL 与 NeurIPS 索引不符，请核对 {link}"}
        return {"status": "verified", "detail": f"NeurIPS {year} {link}"}
    pmlr = re.fullmatch(r"https?://proceedings\.mlr\.press/(v\d+/[\w-]+\.html)", url)
    forum = re.fullmatch(r"https?://openreview\.net/forum\?id=([\w-]+)", url)
    if pmlr:
        link = "https://proceedings.mlr.press/" + pmlr[1]
        status, body = http_get(link, "text/html")
        if status != 200:
            raise RuntimeError(f"PMLR HTTP {status}")
        parser = ProceedingsMetadata()
        parser.feed(body.decode())
        fields = parser.fields
        actual_title = fields["citation_title"][0]
        actual_author = fields["citation_author"][0]
        actual_year = fields["citation_publication_date"][0][:4]
        actual_venue = venue_name(fields["citation_conference_title"][0])
    elif forum and venue == "ICLR":
        link = url
        status, body = http_get("https://api2.openreview.net/notes?id=" + forum[1])
        if status != 200:
            raise RuntimeError(f"OpenReview HTTP {status}，请核对会议录用记录并提供凭证")
        note, = json.loads(body)["notes"]
        content = note["content"]
        if (note["id"] != forum[1] or content["venueid"]["value"] != f"ICLR.cc/{year}/Conference"
                or not re.fullmatch(rf"ICLR {year}(?: (?:poster|oral|spotlight))?", content["venue"]["value"], re.I)):
            return {"status": "unverified", "detail": "OpenReview 未确认该年度 ICLR 主会录用"}
        actual_title = content["title"]["value"]
        actual_author = content["authors"]["value"][0]
        actual_year, actual_venue = str(year), venue
    else:
        return None
    if (norm(actual_title), bib_first_family(actual_author), actual_year, actual_venue) != (title, author, str(year), venue):
        return {"status": "mismatch", "detail": f"标题、首作者、年份或会议名与 {link} 不符"}
    return {"status": "verified", "detail": f"{venue} {year} {link}"}


def crossref_search(f):
    q = " ".join(x for x in (detex(f.get("title", "")), bib_first_family(f.get("author", "")),
                             str(bib_year(f) or "")) if x.strip())
    url = ("https://api.crossref.org/works?rows=5&select=DOI,title,subtitle,author,issued,published-print,"
           "published-online,type,container-title&query.bibliographic=" + urllib.parse.quote(q))
    st, body = http_get(url)
    if st != 200:
        raise RuntimeError(f"Crossref 检索返回 HTTP {st}")
    matches = {}
    venue = f.get("booktitle") or f.get("journal")
    expected = "proceedings-article" if f.get("booktitle") or f.get("_type") == "inproceedings" else "journal-article"
    for it in json.loads(body)["message"].get("items", []):
        rec = cr_record(it)
        sim, probs = compare(f, rec)
        if (probs or sim != 1 or not it.get("DOI") or rec["type"] != expected or
                (venue and venue_name(venue) not in map(venue_name, rec["venues"]))):
            continue
        matches[rec["id"].casefold()] = rec
    return next(iter(matches.values())) if len(matches) == 1 else None


def verify_entry(t, f):
    if not f.get("title"):
        return {"status": "mismatch", "detail": "bib 缺 title"}
    doi = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:\s*)", "", f.get("doi", "").strip(), flags=re.I)
    aid = arxiv_id(f)
    preprint = False
    if doi and not doi.lower().startswith("10.48550/"):
        rec = crossref_doi(doi) or datacite_doi(doi)
        if rec is None:
            return {"status": "not_found", "detail": f"Crossref 和 DataCite 未查到 {doi}，请核对 DOI 解析、注册机构或出版方"}
    elif aid:
        rec = arxiv_record(aid)
        preprint = True
        if rec is None:
            return {"status": "not_found", "detail": f"arXiv 上没有 {aid}"}
        if f.get("booktitle"):
            return {"status": "mismatch", "detail": "正式会议版请移除 arXiv 标识，按正式版单独核验"}
        if rec.get("first_year"):
            allowed = {int(rec["first_year"])}
            if re.search(r"v\d+$", aid, re.I) and rec.get("revision_year", "").isdigit():
                allowed.add(int(rec["revision_year"]))
            if bib_year(f) not in allowed:
                return {"status": "mismatch", "detail": f"arXiv 首发年 {rec['first_year']}，引用修订年须明确 vN 并匹配该版日期"}
            rec = dict(rec, years=allowed)
    else:
        official = official_proceedings(f)
        if official:
            return official
        candidate = crossref_search(f)
        detail = "没有 DOI / arXiv 号，未找到唯一可信匹配，请核对正式出版页面或提供凭证"
        if candidate:
            detail = f"候选 {candidate['id']}，须对照出版方记录核实后再使用"
        return {"status": "unverified", "detail": detail}
    sim, probs = compare(f, rec)
    if f.get("booktitle") and rec.get("type") and (rec["type"] != "proceedings-article" or
            venue_name(f["booktitle"]) not in map(venue_name, rec["venues"])):
        probs.append("DOI 的出版类型或会议名称不符，请核对正式版")
    if probs:
        return {"status": "mismatch", "detail": f"{rec['id']}：" + "；".join(probs)}
    if preprint or rec.get("preprint"):
        candidates, issues = publication_candidates(rec)
        return {"status": "preprint", "detail": rec["id"], "candidates": candidates, "issues": issues}
    return {"status": "verified", "detail": rec["id"]}


def cited_keys(text, ext):
    keys = {}
    if ext == "md":
        t2 = mask(text, r"```.*?```|~~~.*?~~~|<!--.*?-->", re.S)
        t2 = mask(t2, r"`[^`\n]*`|https?://\S+")
        for m in re.finditer(r"(?<![A-Za-z0-9_.@])-?@(\w(?:[\w:.#$%&+?<>~/-]*\w)?)", t2):
            k = m.group(1)
            if re.match(r"(fig|tbl|sec|eq|lst):", k):
                continue
            keys.setdefault(k, []).append(line_of(t2, m.start()))
    else:
        t2 = tex_body(text)
        group = r"(?:\s*\[[^\]]*\]){0,2}\s*\{([^{}]*)\}"
        for match in re.finditer(r"\\[a-z]*cite[a-z]*\*?", t2, re.I):
            pos = match.end()
            while True:
                part = re.compile(group).match(t2, pos)
                if not part:
                    break
                for key in part.group(1).split(","):
                    if key.strip():
                        keys.setdefault(key.strip(), []).append(line_of(t2, part.start(1)))
                pos = part.end()
                if not match.group().rstrip("*").lower().endswith("cites"):
                    break
    return keys


def entry_fp(f):
    return hashlib.sha256(("v3:" + json.dumps(f, sort_keys=True, ensure_ascii=False)).encode()).hexdigest()


def source_records(task):
    path = task / "evidence/sources.json"
    if not path.is_file():
        return {}
    try:
        records = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        fail("evidence/sources.json 格式错误，请修复后重试")
    if not isinstance(records, dict):
        fail("evidence/sources.json 应为对象")
    return records


def source_file(task, name):
    if isinstance(name, str) and name.startswith("sources/"):
        path = (task / name).resolve()
        if (task / "sources").resolve() in path.parents and path.is_file() and path.stat().st_size:
            return path
    return None


def verification_cache(task):
    path = task / "evidence/cite-verify.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except ValueError:
        return {}
    return {key: item for key, item in data.items() if isinstance(item, dict) and
            item.get("verify_version") == VERIFY_VERSION} if isinstance(data, dict) else {}


def cmd_source(args):
    task = load_task(args.task)
    entry = parse_bib((task / "refs.bib").read_text(encoding="utf-8")).get(args.key)
    path = source_file(task, args.file)
    if not entry or not path or not args.version.strip():
        fail("请指定 refs.bib 中已有的键、sources/ 内非空原文和阅读版本")
    records = source_records(task)
    updated = {"file": args.file, "sha256": hash_path(path), "bib": entry_fp(entry),
               "version": args.version.strip(), "publication_check": args.publication_check.strip(),
               "preprint_reason": args.preprint_reason.strip()}
    cached = verification_cache(task).get(args.key, {})
    if cached.get("fp") == updated["bib"] and cached.get("status") == "preprint":
        updated["publication_candidates"] = sorted(cached["candidates"])
    if args.key in records and updated != records[args.key] and not args.replace:
        fail("原文、版本或条目已登记。逐条复核摘录后用 --replace 更新，需同时引用两版时使用不同键")
    records[args.key] = updated
    (task / "evidence/sources.json").write_text(json.dumps(records, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已登记 {args.key} 的阅读版本 {args.version}，执行 cite 核对摘录")


def check_sources(task, records, keys, bib, claims):
    errors, warnings = [], []
    matched = manual_count = 0
    for key in keys:
        if key not in bib or key not in claims:
            continue
        record = records.get(key)
        if not isinstance(record, dict) or not isinstance(record.get("version"), str) or not record["version"].strip():
            errors.append(f"{key}：未登记阅读版本和原文，请先运行 source")
            continue
        path = source_file(task, record.get("file"))
        if not path or hash_path(path) != record.get("sha256") or entry_fp(bib[key]) != record.get("bib"):
            errors.append(f"{key}：原文缺失、内容或引用版本发生变化，需重新核对摘录并登记")
            continue
        try:
            pages = extract_pages(path)
        except Exception as error:
            errors.append(f"{key}：原文提取失败，请检查文件或依赖（{error}）")
            continue
        for claim in claims[key]:
            label = f"{key} 第 {use_text(claim)} 次引用（{record['version']}，{claim['where']}）"
            if (path.suffix.lower() == '.pdf' or len(pages) > 1) and 'page' not in claim:
                errors.append(f"{label}：需填写物理页码 page，从 1 开始")
                continue
            error, manual = check_quote(claim, pages, record)
            if error:
                errors.append(f"{label}：{error}")
            elif manual:
                manual_count += 1
                warnings.append(f"{label}：仅人工核对摘录，审稿须逐条复核 page={claim['page']} token={claim['manual_quote']['token']}")
            else:
                matched += 1
    warnings.insert(0, f"原文摘录自动匹配 {matched} 条，人工记录 {manual_count} 条")
    return errors, warnings


def matrix_keys(t):
    matrix = t / "lit/matrix.md"
    if not matrix.is_file():
        return set()
    return {row[0] for row in rows(matrix.read_text(encoding="utf-8")) if row[0] != "引用键"}


def check_cite(t, offline=False, refresh=False, scope="paper"):
    errs, warns, oks = [], [], []
    src = paper_src(t)
    keys = {}
    if scope != "literature":
        if src is None:
            return ["缺 paper/paper.src.md 或 paper/paper.src.tex"], [], []
        text = src.read_text(encoding="utf-8")
        if src.suffix == ".tex" and re.search(r"\\(?:input|include|subfile)\b", tex_body(text)):
            errs.append("无法审计外部 TeX 章节，请合并正文后再核验")
        keys = cited_keys(text, src.suffix[1:])
        if not keys:
            errs.append("正文未识别到引用，文献阶段请使用 --literature")
    if scope != "paper":
        included = matrix_keys(t)
        if not included:
            errs.append("lit/matrix.md 没有纳入文献")
        for key in sorted(included):
            keys.setdefault(key, [])
    bibp = t / "refs.bib"
    bib = parse_bib(bibp.read_text(encoding="utf-8")) if bibp.is_file() else {}
    for k, locations in keys.items():
        if k not in bib:
            where = f"第 {locations[0]} 行" if locations else "文献矩阵"
            errs.append(f"{k}：{where}引用了它，refs.bib 里没有")
    grouped = {"outside": [k for k in bib if k not in keys], "abstract": [], "stray": [], "manual": []}

    claims = {}
    cp = t / "evidence" / "cite-claims.jsonl"
    if cp.is_file():
        for i, line in enumerate(cp.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                c = json.loads(line)
            except ValueError:
                errs.append(f"cite-claims.jsonl 第 {i} 行不是合法 JSON")
                continue
            if not isinstance(c, dict):
                errs.append(f"cite-claims.jsonl 第 {i} 行不是对象")
                continue
            miss = [x for x in ("key", "claim", "support", "where", "read") if not isinstance(c.get(x), str) or not c[x].strip()]
            if miss:
                errs.append(f"cite-claims.jsonl 第 {i} 行缺 {', '.join(miss)}")
                continue
            if c["read"] not in ("fulltext", "abstract"):
                errs.append(f"cite-claims.jsonl 第 {i} 行 read 只能是 fulltext 或 abstract")
                continue
            if "use" in c and not valid_use(c["use"]):
                errs.append(f"cite-claims.jsonl 第 {i} 行 use 必须是从 1 开始的引用序号，或不重复的序号列表")
                continue
            if not isinstance(c.get("core", False), bool):
                errs.append(f"{c['key']}：core 必须是布尔值")
                continue
            if c.get("core") and c["read"] != "fulltext":
                errs.append(f"{c['key']}：核心论点需要全文证据")
            claims.setdefault(c["key"], []).append(c)
    for k in keys:
        uses = set().union(*(uses_of(claim) for claim in claims.get(k, [])))
        for number, location in enumerate(keys[k], 1):
            if number not in uses:
                errs.append(f"{k}：第 {location} 行第 {number} 次引用缺少对应证据（use={number}）")
        if k in bib and k not in claims:
            errs.append(f"{k}：cite-claims.jsonl 没有出处摘录（论文用它支撑什么、原文怎么说、在哪）")
        elif k in claims and all(c["read"] == "abstract" for c in claims[k]):
            grouped["abstract"].append(k)
    grouped["stray"] = [k for k in claims if k not in keys]

    records = source_records(t)
    source_errors, source_warnings = check_sources(t, records, keys, bib, claims)
    errs.extend(source_errors)
    warns.extend(source_warnings)
    cache_p = t / "evidence" / "cite-verify.json"
    cache = verification_cache(t)
    manual_count = 0
    for k in keys:
        if k not in bib:
            continue
        f, fp, c = bib[k], entry_fp(bib[k]), cache.get(k)
        manual = f.get("x-verified", "").strip()
        record = records.get(k) or {}
        if not isinstance(record, dict):
            errs.append(f"{k}：阅读版本记录格式错误")
            continue
        preprint_checked = all(isinstance(record.get(name), str) and record[name].strip()
                               for name in ("publication_check", "preprint_reason"))
        aid = arxiv_id(f)
        version = re.search(r"v\d+$", aid or "", re.I)
        if version and not re.search(rf"{version[0]}(?!\d)", str(record.get("version", "")), re.I):
            errs.append(f"{k}：阅读版本须明确标注对应的 arXiv {version[0]}")
        if manual:
            proof = resolve(t, manual).resolve()
            if (t / "sources").resolve() not in proof.parents or not proof.is_file() or not proof.stat().st_size:
                errs.append(f"{k}：人工凭证缺失、为空或不在 sources/ 下")
            else:
                manual_count += 1
                grouped["manual"].append(k)
            if arxiv_id(f) and not preprint_checked:
                errs.append(f"{k}：人工凭证含 arXiv 标识，需记录正式版核查和保留预印本的理由，正式版请移除冲突的预印本标识")
            continue
        reuse = c and c.get("fp") == fp and not refresh and c.get("status") in ("verified", "preprint")
        if reuse:
            r = c
        elif offline:
            r = {"status": "unchecked", "detail": "离线模式下没有该条目当前版本的核验记录"}
        else:
            try:
                r = verify_entry(t, f)
            except Exception as e:  # 网络或解析错误都算未核验
                r = {"status": "error", "detail": f"核验出错：{e}"}
            r = {**r, "fp": fp, "checked": now(), "verify_version": VERIFY_VERSION}
            cache[k] = r
            time.sleep(0.2)
        if r["status"] == "verified":
            oks.append(f"{k}：{r['detail']}")
        elif r["status"] == "preprint":
            candidates = "；".join(r["candidates"]) or "自动检索未找到正式版，仍需核对出版方"
            message = f"{k}：{r['detail']}，正式发表候选：{candidates}"
            if r["issues"]:
                message += "。部分来源不可用：" + "；".join(r["issues"])
            if not preprint_checked:
                errs.append(message + "。优先引用正式版，保留预印本需登记 --publication-check 和 --preprint-reason")
            elif set(r["candidates"]) - set(record.get("publication_candidates", [])):
                errs.append(message + "。新增发表候选，需比对版本后用 source --replace 更新核查记录")
            else:
                warns.append(message + f"。核查记录：{record['publication_check']}。保留理由：{record['preprint_reason']}")
                oks.append(f"{k}：仅预印本元数据匹配")
        else:
            errs.append(f"{k}：[{r['status']}] {r['detail']}")
    if not offline:
        cache_p.parent.mkdir(parents=True, exist_ok=True)
        cache_p.write_text(json.dumps(cache, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary = f"应查 {len(keys)} 个键，元数据匹配 {len(oks)}，人工凭证 {manual_count}，未核实 {len(keys)-len(oks)-manual_count}"
    labels = {"abstract": "只读过摘要，若支撑方法细节、具体数字或核心论点必须读全文",
              "manual": "人工凭证，审稿须逐条复核", "outside": "在 refs.bib 里但不在本次核验范围",
              "stray": "有摘录但不在本次核验范围"}
    warns[:0] = [summary] + [f"{labels[name]}（{len(found)} 个）：{', '.join(found)}"
                             for name, found in grouped.items() if found]
    return errs, warns, oks


def valid_use(use):
    if type(use) is int:
        return use >= 1
    return (isinstance(use, list) and bool(use) and all(type(item) is int and item >= 1 for item in use)
            and len(set(use)) == len(use))


def uses_of(claim):
    use = claim.get("use", 1)
    return set(use) if isinstance(use, list) else {use}


def use_set(cell):
    return {item for item in re.split(r"[\s,，、;；]+", cell or "") if item} or {"1"}


def cmd_cite(a):
    t = load_task(a.task)
    errs, warns, oks = check_cite(t, a.offline, a.refresh, "literature" if a.literature else "paper")
    report(f"引用核验（元数据匹配 {len(oks)} 条）", not errs,
           errs + [f"[提醒] {w}" for w in warns] + ([f"[通过] {o}" for o in oks] if a.verbose else []))
    sys.exit(1 if errs else 0)


# ---------------------------------------------------------------- fingerprint / gate

def fingerprint(t):
    files = []
    src = paper_src(t)
    if src:
        files.append(src)
    files += [t / "refs.bib", t / "evidence" / "cite-claims.jsonl", t / "evidence" / "numbers-allow.jsonl"]
    files += [t / name for name in ("plan.md", "evidence/plan.sha256", "evidence/sources.json", "log.md", "findings.md",
                                   "lit", "sources", "code", "results", "figures", "runs")]
    h = hashlib.sha256()
    for f in files:
        if f.exists():
            h.update(f"{f.relative_to(t)}\0{hash_path(f)}\n".encode())
    return h.hexdigest()[:16]


def cmd_fingerprint(a):
    print(fingerprint(load_task(a.task)))


# ---------------------------------------------------------------- plan

HYPOTHESIS_ID = r"[A-Za-z]{1,3}\d{1,3}[a-z]?"
PLAN_ITEMS = {
    "quantitative": ["研究对象", "比较对象", "主分析", "稳健性检验", "多重比较", "样本量或算力依据", "数据清洗与排除规则", "什么结果算"],
    "qualitative": ["研究对象", "主分析", "数据清洗与排除规则"],
    "theory": ["主分析", "什么结果算"],
}
PLAN_TABLES = {"quantitative": (3, 5, 6, 8), "qualitative": (3, 5, 8), "theory": (3,)}
TABLE_NAMES = {3: "理论与假设", 5: "数据", 6: "变量与指标", 8: "效度威胁"}


def section(text, number):
    match = re.search(rf"^## {number}\.[^\n]*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    return match[1] if match else ""


def table_rows(text):
    return list(rows(text))[1:]


def split_ids(cell, slash=True):
    return [item for item in re.split(r"[\s,，、/;；]+" if slash else r"[\s,，、;；]+", cell or "") if item]


def plan_item(text, prefix):
    """读取“- 前缀……：内容”，包括紧随其后的缩进续行。"""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        match = re.match(rf"- {re.escape(prefix)}[^\n:：]*[:：](.*)$", line)
        if match:
            parts = [match[1].strip()]
            for follow in lines[index + 1:]:
                if not follow.strip() or follow.startswith(("- ", "#", "|", ">")):
                    break
                parts.append(follow.strip())
            return " ".join(part for part in parts if part)
    return None


def hypothesis_ids(plan):
    return [row[0] for row in table_rows(section(plan, 3))]


EXPERIMENT_ID = r"E\d{1,3}"


def experiment_rows(plan):
    return [row for row in table_rows(section(plan, 7)) if len(row) >= 5]


def check_experiments(plan, ids):
    """定量研究：每个假设至少对应一项实验，实验写明预期产出和判定标准。"""
    data, errors, seen, covered = table_rows(section(plan, 7)), [], set(), set()
    if not data:
        return ["计划第 7 节实验清单至少需要一行：编号、内容、检验的假设、预期产出和判定标准"]
    for row in data:
        label = f"实验 {row[0]}"
        if len(row) < 5 or not all(filled(cell, 2) for cell in row[1:5]):
            errors.append(f"{label}：内容、检验的假设、预期产出和判定标准都要填写")
            continue
        if not re.fullmatch(EXPERIMENT_ID, row[0]):
            errors.append(f"{label}：编号须写成 E1、E2")
        if row[0] in seen:
            errors.append(f"{label}：编号重复")
        seen.add(row[0])
        unknown = [item for item in split_ids(row[2]) if item not in ids]
        if unknown:
            errors.append(f"{label}：检验的假设 {', '.join(unknown)} 不在第 3 节")
        covered.update(split_ids(row[2]))
        if any(not item.startswith(("results/", "figures/")) for item in split_ids(row[3], slash=False)):
            errors.append(f"{label}：预期产出写 results/ 或 figures/ 下的文件路径")
    missing = [item for item in ids if item not in covered]
    if missing:
        errors.append("第 3 节以下假设在第 7 节没有对应实验：" + ", ".join(missing))
    return errors


def check_plan_content(plan, method):
    errors = []
    for prefix in dict.fromkeys(["方法及选择理由", "主分析", "领域包设计项", "正式预注册", "目标产物与范围",
                                 *PLAN_ITEMS.get(method, [])]):
        value = plan_item(plan, prefix)
        if value is None:
            errors.append(f"计划缺少“{prefix}”一项，请保留模板字段")
        elif not filled(value, 2):
            errors.append(f"计划未填写{prefix}（确实不适用时写“不适用：理由”）")
    for number in PLAN_TABLES.get(method, ()):
        data = table_rows(section(plan, number))
        if not data:
            errors.append(f"计划第 {number} 节{TABLE_NAMES[number]}表至少需要一行")
        for row in data:
            if not all(filled(cell) for cell in row):
                errors.append(f"计划第 {number} 节“{row[0]}”行有空格或占位内容")
    ids = hypothesis_ids(plan)
    if [item for item in ids if not re.fullmatch(HYPOTHESIS_ID, item)]:
        errors.append("第 3 节编号须写成 H1、P1、Q1 这类形式，供发现清单和导师要求引用")
    if len(set(ids)) != len(ids):
        errors.append("第 3 节编号有重复")
    if method == "quantitative":
        errors += check_experiments(plan, ids)
    return errors


def check_handoff(plan, ids):
    """导师定题：原题逐字保留，每条要求对应到可检验的假设。"""
    if "导师" not in field(plan, "任务来源"):
        return []
    part, errors = section(plan, 0), []
    if not filled(plan_item(part, "原始题目"), 2):
        errors.append("导师定题须在第 0 节逐字记录原始题目")
    data = table_rows(part)
    if not data:
        errors.append("导师定题须在第 0 节逐条列出导师要求")
    for row in data:
        if len(row) < 6 or not all(filled(cell) for cell in row[:6]):
            errors.append(f"导师要求 {row[0]}：原话、执行者理解、对应假设、预定检验和验收条件都要填写")
            continue
        if not re.fullmatch(r"R\d{1,3}", row[0]):
            errors.append(f"导师要求 {row[0]}：编号须写成 R1、R2")
        if not row[3].startswith("不适用"):
            unknown = [item for item in split_ids(row[3]) if item not in ids]
            if unknown:
                errors.append(f"导师要求 {row[0]}：对应假设 {', '.join(unknown)} 不在第 3 节")
    return errors


def check_plan(t, sealing=False):
    plan = (t / "plan.md").read_text(encoding="utf-8")
    scope, method = field(plan, "交付类型"), field(plan, "研究方法")
    errors = []
    if scope not in SCOPES or method not in METHODS:
        errors.append("请填写交付类型（paper/review/design）和研究方法（quantitative/qualitative/theory）")
    domains = plan_domains(t)
    if not domains or set(domains) - DOMAINS.keys():
        errors.append("领域必须选自 ai、ms、bigdata")
    if "<题目>" in plan or not re.search(r"^- 主问题（RQ）[:：][ \t]*\S", plan, re.M):
        errors.append("请填写题目和主问题（RQ）")
    if scope != "review":
        if field(plan, "状态") != "已确认" or not field(plan, "确认记录") or "用户确认后填写" in field(plan, "确认记录"):
            errors.append("缺确认状态或确认记录（版本、日期、用户原话）")
        errors += check_plan_content(plan, method) + check_handoff(plan, hypothesis_ids(plan))
        seal = t / "evidence/plan.sha256"
        if not sealing and (not seal.is_file() or seal.read_text().strip() != hash_path(t / "plan.md")):
            errors.append("计划未锁定或已变更，需用户确认当前版本后运行 seal")
    return errors


def cmd_seal(a):
    task = load_task(a.task)
    if field((task / "plan.md").read_text(encoding="utf-8"), "交付类型") == "review":
        fail("纯综述无须锁定实验计划")
    errors = check_plan(task, sealing=True)
    if errors:
        fail("\n".join(errors))
    (task / "evidence").mkdir(exist_ok=True)
    (task / "evidence/plan.sha256").write_text(hash_path(task / "plan.md") + "\n")
    print("已记录计划版本。用户确认的真实性须由执行者核实。")


# ---------------------------------------------------------------- manuscript / trace

SUPPORT = ("支持", "部分支持", "不支持", "不确定")


def referenced_files(text, ext):
    if ext == "md":
        body = mask(text, r"```.*?```|~~~.*?~~~|<!--.*?-->", re.S)
        found = re.findall(r"!\[[^\]]*\]\(\s*<?([^)\s>]+)", body)
        found += re.findall(r"<img\b[^>]*\bsrc=[\"']([^\"']+)", body, re.I)
    else:
        found = re.findall(r"\\includegraphics\*?(?:\s*\[[^\]]*\])?\s*\{([^{}]+)\}", tex_body(text))
    return [item.strip() for item in found if not re.match(r"[a-z][a-z0-9+.-]*:", item.strip(), re.I)]


def check_manuscript(t, require_results, notes=None):
    source = paper_src(t)
    if not source:
        return ["缺论文源文件"]
    errors = []
    text = source.read_text(encoding="utf-8")
    if source.suffix == ".md":
        body = re.sub(r"\A---\n.*?\n(?:---|\.\.\.)\n|<!--.*?-->|```.*?```|~~~.*?~~~", "", text, flags=re.S)
        body = re.sub(r"^\s*#.*$|\[[^\]]*@[^\]]*\]", "", body, flags=re.M)
    else:
        body = tex_body(text)
        body = body.split(r"\begin{document}")[-1].split(r"\end{document}")[0]
        body = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])*(?:\{[^{}]*\})?", "", body)
    if "<论文题目>" in text or not re.search(r"[^\W\d_]", PH_LOOSE.sub("", body)):
        errors.append("论文仍是模板或缺少正文")
    for target in referenced_files(text, source.suffix[1:]):
        candidates = [source.parent / target]
        if source.suffix == ".tex" and not Path(target).suffix:
            candidates += [source.parent / (target + ext) for ext in (".pdf", ".png", ".jpg", ".jpeg", ".eps")]
        path = next((item for item in candidates if item.is_file()), None)
        rel = task_rel(t, path) if path else None
        if path is None:
            errors.append(f"正文引用的文件 {target} 不存在")
        elif rel is None:
            errors.append(f"正文引用的文件 {target} 不在任务目录内")
        elif not rel.startswith("figures/") and notes is not None:
            notes.append(f"[提醒] {target} 不在 figures/，没有来源登记；展示数据的图须由 run 生成并放在 figures/")
    if require_results:
        if not any(match[2] and not match[2].startswith(".config.") for match in PH.finditer(body)):
            errors.append("定量论文正文缺少结果占位符")
        if not findings_rows(t):
            errors.append("findings.md 缺有结果依据的发现")
    return errors


def findings_rows(t):
    path = t / "findings.md"
    if not path.is_file():
        return []
    return [row for row in rows(path.read_text(encoding="utf-8")) if row[0] != "编号"]


def result_key(t, token):
    """结果键或图路径 → (文件名, 键路径)；无法解析时返回错误文本。"""
    if token.startswith("figures/"):
        return ("", ()) if (t / token).is_file() else f"图 {token} 不存在"
    if token.startswith("results/"):
        stem, keys = Path(token).stem, []
    else:
        stem, *keys = token.split(".")
    try:
        current = json.loads((t / "results" / f"{stem}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return f"结果文件 results/{stem}.json 不存在或无法读取"
    for key in keys:
        if key == "_meta":
            return "不能引用 _meta"
        if isinstance(current, dict) and key in current:
            current = current[key]
        elif isinstance(current, list) and re.fullmatch(r"-?\d+", key) and -len(current) <= int(key) < len(current):
            current = current[int(key)]
        else:
            return f"results/{stem}.json 中没有键 {'.'.join(keys)}"
    return stem, tuple(keys)


EXECUTION = ("完成", "部分完成")
FINDING_COLUMNS = "实验、发现、结果键、对应假设、执行状态、支持程度、统计依据、其他可能解释和不能得出的结论"


def skipped_rows(t):
    log = t / "log.md"
    return [" ".join(row) for row in rows(log.read_text(encoding="utf-8"))
            if len(row) > 1 and "未执行" in row[1]] if log.is_file() else []


def mentions(item, lines):
    return any(re.search(rf"(?<![A-Za-z0-9]){re.escape(item)}(?![A-Za-z0-9])", line) for line in lines)


def visible_text(text, ext):
    """去掉读者看不到的部分：注释、代码块、TeX 条件编译与 comment 环境。"""
    if ext == "md":
        return mask(text, r"<!--.*?-->|```.*?```|~~~.*?~~~", re.S)
    text = mask(tex_body(text), r"\\iffalse\b.*?\\fi\b|\\begin\{comment\}.*?\\end\{comment\}", re.S)
    return text


def output_record(t, token):
    """结果键或图 → 生成它的运行记录；外部运行返回登记信息本身。"""
    try:
        if token.startswith("figures/"):
            meta = json.loads((t / (token + ".meta.json")).read_text(encoding="utf-8")).get("_meta")
        else:
            stem = Path(token).stem if token.startswith("results/") else token.split(".")[0]
            meta = json.loads((t / "results" / f"{stem}.json").read_text(encoding="utf-8")).get("_meta")
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(meta, dict):
        return None
    return meta if meta.get("mode") == "external" else load_run(t, meta.get("run"))


def check_trace(t, paper=True):
    """计划假设与实验 → 发现清单 → 结果文件 → 正文，双向逐项对上。"""
    plan = (t / "plan.md").read_text(encoding="utf-8")
    ids = hypothesis_ids(plan)
    experiments = {row[0]: split_ids(row[2]) for row in experiment_rows(plan)}
    produces = {row[0]: split_ids(row[3], slash=False) for row in experiment_rows(plan)}
    formal = field(plan, "交付类型") == "paper"
    errors, info, targets, support, done = [], [], {}, {}, {}
    for row in findings_rows(t):
        label = f"发现 {row[0]}"
        if len(row) < 10 or not all(filled(cell) for cell in row[:10]):
            errors.append(f"{label}：{FINDING_COLUMNS}都要填写（按 findings.md 模板的十列）")
            continue
        targets[row[0]] = []
        for token in split_ids(row[3], slash=False):
            target = result_key(t, token)
            if isinstance(target, str):
                errors.append(f"{label}：{target}")
                continue
            targets[row[0]].append((token, target))
            record = output_record(t, token)
            if formal and record is not None and record.get("sealed") is not True:
                errors.append(f"{label}：{token} 由计划锁定前的运行生成，只能算探索。锁定后用 run 重跑")
        if row[5] not in EXECUTION:
            errors.append(f"{label}：执行状态只能是 {' / '.join(EXECUTION)}；没做的在 log.md 记为“未执行”")
        elif row[5] == "部分完成":
            info.append(f"[提醒] {label} 部分完成，论文和交付报告须说明缺了哪部分、对结论有何影响")
        if row[6] not in SUPPORT:
            errors.append(f"{label}：支持程度只能是 {' / '.join(SUPPORT)}")
        hypotheses = split_ids(row[4])
        for item in split_ids(row[1]):
            if item in experiments:
                files = [token if token.startswith(("figures/", "results/")) else f"results/{token.split('.')[0]}.json"
                         for token, _ in targets[row[0]]]
                if not files or any(name not in produces[item] for name in files):
                    errors.append(f"{label}：实验 {item} 的结果须来自计划中的预期产出 {', '.join(produces[item])}")
                    continue
                done.setdefault(item, []).append(f"{row[5]}（{row[0]}）")
                extra = [h for h in hypotheses if h in ids and h not in experiments[item]]
                if extra:
                    errors.append(f"{label}：实验 {item} 在计划中不检验 {', '.join(extra)}")
            elif "探索" not in item:
                errors.append(f"{label}：实验 {item} 不在计划第 7 节（计划外分析写“探索性”）")
        for token in hypotheses:
            if token in ids:
                support.setdefault(token, []).append(f"{row[6]}（{row[0]}）")
            elif "探索" not in token:
                errors.append(f"{label}：对应假设 {token} 不在计划第 3 节（计划外分析写“探索性”）")
    skipped = skipped_rows(t)
    for item in experiments:
        if item not in done:
            if mentions(item, skipped):
                done[item] = ["未执行"]
            else:
                errors.append(f"实验 {item}：计划中的实验在 findings.md 没有结果，也没有在 log.md 以“未执行”类型记录原因")
    for item in ids:
        if item not in support:
            if mentions(item, skipped):
                support[item] = ["未执行（见 log.md）"]
                info.append(f"[提醒] {item} 未执行，论文和交付报告须说明原因及其对结论的影响")
            else:
                errors.append(f"{item}：计划中的假设在 findings.md 没有结论，也没有在 log.md 以“未执行”类型记录原因")
    status = {}
    for item in ids:
        planned = [e for e, hyps in experiments.items() if item in hyps]
        states = {e: "、".join(done.get(e, ["无结果"])) for e in planned}
        status[item] = "、".join(support.get(item, ["无结论"])) + ("，实验 " + "；".join(f"{e} {v}" for e, v in states.items())
                                                                  if states else "")
        weak = [e for e, v in states.items() if "完成（" not in v or "部分完成" in v]
        if any(x.startswith("支持") for x in support.get(item, [])) and weak:
            info.append(f"[提醒] {item} 判为支持，但实验 {', '.join(weak)} 未完成，须说明证据不完整或调整结论")
    source = paper_src(t) if paper else None
    if source:
        text = source.read_text(encoding="utf-8")
        used = [(m[1], tuple(k for k in m[2].split(".") if k), m[0]) for m in PH.finditer(text)]
        visible = visible_text(text, source.suffix[1:])
        seen = [(m[1], tuple(k for k in m[2].split(".") if k)) for m in PH.finditer(visible)]
        shown = {(source.parent / item).resolve() for item in referenced_files(visible, source.suffix[1:])}
        shown |= {path.with_suffix("") for path in shown}
        everything = [target for pairs in targets.values() for _, target in pairs]
        for stem, keys, raw in used:
            if keys[:1] != ("config",) and not any(s_ == stem and keys[:len(k_)] == k_ for s_, k_ in everything if s_):
                errors.append(f"正文结果 {raw} 不在 findings.md 的结果键中，写作只能使用已列出的发现")
        for row in findings_rows(t):
            pairs = targets.get(row[0])
            if not pairs:
                continue
            if not any((token.startswith("figures/") and ((t / token).resolve() in shown or (t / token).resolve().with_suffix("") in shown))
                       or (target[0] and any(stem == target[0] and keys[:len(target[1])] == target[1] for stem, keys in seen))
                       for token, target in pairs):
                errors.append(f"发现 {row[0]}（{row[6]}）没有写进正文：结果键未被正文中可见的占位符引用，图也未被引用"
                              "（注释、代码块和条件编译中的不算）。不支持或不确定的结果同样要报告")
    if "导师" in field(plan, "任务来源"):
        for row in table_rows(section(plan, 0)):
            if len(row) >= 4:
                line = "；".join(f"{item}：{status[item]}" for item in split_ids(row[3]) if item in ids)
                info.append(f"导师要求 {row[0]} → {line or row[3]}")
    return errors, info


# ---------------------------------------------------------------- review

ALWAYS_APPLICABLE = {"G-01", "G-02", "G-07", "G-10"}
# 领域项与主干项（或另一领域项）查的是同一件事：结论相同时证据写“见 G-04”，不再重复论证
OVERLAP = {"AI-03": "G-04", "AI-07": "G-04", "AI-08": "G-04", "BD-03": "G-04", "BD-09": "G-04",
           "MS-01": "G-05", "BD-04": "G-05", "AI-10": "G-05", "BD-08": "G-05",
           "MS-05": "G-08", "BD-12": "G-08", "BD-01": "G-09", "BD-05": "G-09", "MS-04": "AI-16"}
EVIDENCE_PATH = re.compile(r"(?<![\w/.])((?:sources|results|figures|code|data|paper|lit|evidence|runs|review)/"
                           r"[^\s，。；;,|)）、`]+)")


LOCATION = re.compile(EVIDENCE_PATH.pattern + r"|[A-Za-z_][\w\-]*\.[A-Za-z_][\w.\-]*|第\s*[\d一二三四五六七八九十]+\s*[节章页段行条]"
                      r"|§\s*\d|\d+(?:\.\d+)*\s*节|(?:表|图|式|Table|Fig|Figure|Eq)\.?\s*\(?[\dA-Z]")


def domain_levels(t):
    levels = {}
    for domain in plan_domains(t):
        if domain in DOMAIN_FILES:
            document = SKILL / "references/domains" / (DOMAIN_FILES[domain] + ".md")
            levels.update(re.findall(r"^\| ([A-Z]+-\d+) \| (阻断|重要|建议) \|", document.read_text(encoding="utf-8"), re.M))
    return levels


def check_review(t, fp):
    p = t / "review" / "report.md"
    if not p.is_file():
        return ["缺 review/report.md（审稿阶段产出）"]
    text, errs = p.read_text(encoding="utf-8"), []
    plan = (t / "plan.md").read_text(encoding="utf-8")
    numeric = field(plan, "交付类型") == "paper" and field(plan, "研究方法") == "quantitative"
    if field(text, "结论") != "通过":
        errs.append("审稿结论不是“通过”")
    if field(text, "指纹") != fp:
        errs.append(f"审稿指纹与当前版本 {fp} 不符，需重审受影响部分")
    if not field(text, "审稿人") or "<" in field(text, "审稿人"):
        errs.append("缺审稿人或独立任务标识")
    try:
        date.fromisoformat(field(text, "日期"))
    except ValueError:
        errs.append("缺有效审稿日期 YYYY-MM-DD")
    if set(re.split(r"[,，\s]+", field(text, "领域包"))) != set(plan_domains(t)):
        errs.append("审稿报告的领域包与计划不符")
    levels = domain_levels(t)
    required = {f"G-{number:02}" for number in range(1, 12)} | set(levels)
    seen, checked = set(), set()
    sections = dict(re.findall(r"^## (\d+)\.[^\n]*\n(.*?)(?=^## |\Z)", text, re.M | re.S))
    if set("123456") - sections.keys():
        errs.append("审稿报告须保留模板的六个编号章节")
    entries = []
    for number, index in (("4", 2), ("5", 3)):
        for row in rows(sections.get(number, "")):
            if row[0] != "编号":
                entries.append((row[0], row[index] if len(row) > index else "", row[index + 1] if len(row) > index + 1 else ""))
    outcome = {code: result for code, result, _ in entries}
    for code, result, evidence in entries:
        reference = re.match(r"见\s*([A-Z]+-\d+)", evidence)
        if code in seen or result not in ("通过", "不适用"):
            errs.append(f"{code}：检查未通过、重复或缺结果")
        elif reference:
            if OVERLAP.get(code) != reference[1]:
                errs.append(f"{code}：只有与其他项重复的检查可写“见 …”" +
                            (f"，本项只能引用 {OVERLAP[code]}" if code in OVERLAP else "，本项须单独写证据"))
            elif result != "通过" or outcome.get(reference[1]) != "通过":
                errs.append(f"{code}：引用 {reference[1]} 时两项都须为“通过”，否则单独写证据或理由")
        elif result == "不适用":
            blocking = levels.get(code) == "阻断"
            if code in ALWAYS_APPLICABLE:
                errs.append(f"{code}：该项对所有论文和综述都适用，不能填“不适用”")
            elif not filled(evidence, 8 if blocking else 4):
                errs.append(f"{code}：“不适用”须写具体理由" + ("，阻断项至少 8 个字" if blocking else ""))
        elif not filled(evidence, 2) or not LOCATION.search(evidence):
            errs.append(f"{code}：“通过”须写具体证据位置（文件路径、章节、表图编号或结果键），不能只写结论")
        seen.add(code)
    if required - seen:
        errs.append("未覆盖检查项：" + ", ".join(sorted(required - seen)))
    for item in sorted(set(EVIDENCE_PATH.findall("\n".join(sections.get(x, "") for x in "2345")))):
        if not (t / re.sub(r"[#:].*$", "", item).rstrip(".")).exists():
            errs.append(f"审稿证据指向不存在的文件：{item}")
    claims = [row for row in rows(sections.get("2", "")) if row[0] != "论文位置"]
    if not claims or any(len(row) < 4 or not all(filled(cell) for cell in row[:3]) or row[3] != "是" for row in claims):
        errs.append("缺主张与证据核对记录、证据写成“同上”等占位，或存在不一致")
    if numeric:
        for row in findings_rows(t):
            for token in split_ids(row[3], slash=False) if len(row) > 3 else []:
                if token not in sections.get("2", ""):
                    errs.append(f"主张—证据核对缺发现 {row[0]} 的证据 {token}")
    for rel in external_outputs(t):
        if rel not in text:
            errs.append(f"外部运行结果 {rel} 须在审稿报告中逐个核对运行日志")
    reviewed_quotes, reviewed_uses = set(), set()
    for row in rows(sections.get("3", "")):
        if row[0] == "引用键":
            continue
        if len(row) >= 4 and all(filled(cell) for cell in row[:3]) and row[3] == "是":
            checked.add(row[0])
            uses = use_set(row[5] if len(row) > 5 else "")
            reviewed_uses.update((row[0], use) for use in uses)
            if any(row[6:8]):
                if len(row) != 8 or not all(row[5:8]):
                    errs.append(f"{row[0]}：人工摘录复核缺 use、page 或 token")
                else:
                    reviewed_quotes.add((row[0], ",".join(sorted(uses, key=lambda x: (len(x), x))), *row[6:8]))
        else:
            errs.append(f"{row[0]}：引用复核未通过或缺凭证")
    if not checked:
        errs.append("缺引用复核记录")
    for row in rows(sections.get("6", "")):
        if row[0] != "问题" and (len(row) < 4 or (row[1] in ("阻断", "重要") and row[3] != "已解决" and not
                                (row[1] == "重要" and re.fullmatch(r"保留：\S.*", row[3])))):
            errs.append(f"返工未完成：{row[0]}")
    bib = parse_bib((t / "refs.bib").read_text(encoding="utf-8")) if (t / "refs.bib").is_file() else {}
    source = paper_src(t)
    if source:
        cited = set(cited_keys(source.read_text(encoding="utf-8"), source.suffix[1:]))
        included = cited | matrix_keys(t)
        manual = {key for key in included if bib.get(key, {}).get("x-verified")}
        if manual - checked:
            errs.append("缺人工凭证复核：" + ", ".join(sorted(manual - checked)))
        core, core_uses = set(), set()
        evidence = t / "evidence/cite-claims.jsonl"
        if evidence.is_file():
            for line in evidence.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    try:
                        claim = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(claim, dict) or not isinstance(claim.get("key"), str) or claim["key"] not in included:
                        continue
                    if claim.get("core"):
                        core.add(claim["key"])
                        if claim["key"] in cited:
                            core_uses.update((claim["key"], str(use)) for use in uses_of(claim))
                    exception = claim.get("manual_quote")
                    if isinstance(exception, dict):
                        key, page = claim["key"], str(claim.get("page"))
                        use = ",".join(sorted(map(str, uses_of(claim)), key=lambda x: (len(x), x)))
                        if (key, use, page, str(exception.get("token"))) not in reviewed_quotes:
                            errs.append(f"{key}：缺人工摘录复核 use={use} page={page}，请在报告第 3 节逐条记录")
                        if str(exception.get("checked_by", "")).strip().casefold() == field(text, "审稿人").casefold():
                            errs.append(f"{key}：人工摘录初核人与审稿人须不同")
        if (core & cited) - checked:
            errs.append("缺核心引用复核：" + ", ".join(sorted((core & cited) - checked)))
        for key, use in sorted(core_uses - reviewed_uses):
            errs.append(f"{key}：核心引用须逐次复核，第 3 节缺 use={use} 一行")
        if len(checked & (cited - core)) * 10 < len(cited - core) * 3:
            errs.append("非核心引用抽查不足 30%")
    return errs


def cmd_gate(a):
    t = load_task(a.task)
    allok = True

    def step(title, errs, extra=()):
        nonlocal allok
        allok &= not errs
        report(title, not errs, list(errs) + list(extra))

    plan = (t / "plan.md").read_text(encoding="utf-8")
    scope = field(plan, "交付类型")
    step(f"计划材料与版本（{scope}）", check_plan(t))
    if scope != "design":
        numeric = scope == "paper" and field(plan, "研究方法") == "quantitative"
        notes = []
        step("正文与发现", check_manuscript(t, numeric, notes), notes)
        notes = []
        errs, n = check_prov(t, notes)
        if numeric and not any((t / "results").glob("*.json")):
            errs.append("定量论文缺结果文件")
        step(f"来源登记与运行记录（{n} 个）", errs, notes)
        errs, n = check_render(t, write=not errs)
        step(f"论文渲染（{n} 个占位符）", errs)
        if numeric:
            errs, info = check_trace(t)
            step("计划、发现与正文对应", errs, info)
        reminders = []
        errs, n = check_audit(t, reminders)
        step(f"数字来源审计（{n} 个字面数字）", errs, reminders)
    errs, warns, oks = check_cite(t, offline=a.offline, scope="literature" if scope == "design" else "all")
    step("文献元数据与摘录记录", errs, warns)
    if scope != "design" and not a.draft:
        fp = fingerprint(t)
        step("审稿报告结构与版本", check_review(t, fp))
        print(f"\n当前指纹：{fp}")
    passed = "审稿前检查通过（未检查审稿报告）" if a.draft and scope != "design" else "自动检查通过"
    print("结论：" + (passed if allok else "未通过，按上面的问题退回对应阶段"))
    print("脚本不证明确认或审稿身份、论据真实性、代码实际运行或可复现性，需另行核实。")
    sys.exit(0 if allok else 1)


# ---------------------------------------------------------------- excerpt / search / checklist

def claim_records(t):
    path = t / "evidence/cite-claims.jsonl"
    found = []
    for line in path.read_text(encoding="utf-8").splitlines() if path.is_file() else []:
        try:
            claim = json.loads(line)
        except ValueError:
            continue
        if isinstance(claim, dict):
            found.append(claim)
    return found


def source_pages(t, target):
    if target.startswith("sources/"):
        path = source_file(t, target)
    else:
        record = source_records(t).get(target)
        if not isinstance(record, dict):
            fail(f"{target} 还没有用 source 登记原文；也可以直接写 sources/ 下的文件路径")
        path = source_file(t, record.get("file"))
    if not path:
        fail(f"{target} 的原文不存在或为空")
    try:
        return extract_pages(path)
    except Exception as error:
        fail(f"原文提取失败：{error}")


def cmd_excerpt(a):
    t = load_task(a.task)
    pages = source_pages(t, a.key)
    claims = [claim for claim in claim_records(t) if claim.get("key") == a.key and (a.use is None or a.use in uses_of(claim))]
    if not claims:
        fail(f"cite-claims.jsonl 中没有 {a.key}" + (f" 第 {a.use} 次引用" if a.use else "") + " 的摘录")
    missing = 0
    for claim in claims:
        print(f"== {a.key} use={use_text(claim)} page={claim.get('page', 1)} {claim.get('where', '')} "
              f"read={claim.get('read', '')}{' core' if claim.get('core') else ''}")
        print(f"论文说法：{claim.get('claim', '')}")
        hit = locate(claim, pages)
        if hit:
            print(window(*hit, a.chars))
        else:
            missing += 1
            print("登记页中找不到这段摘录：先运行 cite 查看原因；人工摘录须打开 PDF 原页核对")
    sys.exit(1 if missing else 0)


def cmd_search(a):
    t = load_task(a.task)
    pages = source_pages(t, a.key)
    terms = [normalize(term, True) for term in a.terms if term.strip()]
    if not terms:
        fail("请给出至少一个关键词")
    hits = 0
    for number, page in enumerate(pages, 1):
        text, last = normalize(page, True), -1
        for match in re.finditer(re.escape(terms[0]), text, re.I):
            if match.start() <= last:
                continue
            left, right = max(0, match.start() - a.chars), min(len(text), match.end() + a.chars)
            if all(re.search(re.escape(term), text[left:right], re.I) for term in terms[1:]):
                print(f"-- 第 {number} 页")
                print(window(text, match.start(), match.end(), a.chars))
                hits, last = hits + 1, right
                if hits >= a.limit:
                    print(f"（只显示前 {a.limit} 处，可增加关键词缩小范围或调大 --limit）")
                    return
    if not hits:
        print("没有找到同时包含这些关键词的段落")
        sys.exit(1)


def cmd_checklist(a):
    t = load_task(a.task)
    general = re.findall(r"^\s*\| (G-\d\d) \| (.+?) \|$", (SKILL / "references/stages/review.md").read_text(encoding="utf-8"), re.M)
    print("## 4. 主干检查\n> G-01、G-02、G-07、G-10 不能填“不适用”。")
    print("| 编号 | 检查项 | 结果 | 证据位置 | 问题与修改要求 |\n|---|---|---|---|---|")
    for code, item in general:
        print(f"| {code} | {item} |  |  |  |")
    print("\n## 5. 领域包检查\n> 阻断项填“不适用”须写至少 8 个字的理由。标注重复的项结论相同时，证据写“见 编号”。")
    print("| 编号 | 级别 | 检查项 | 结果 | 证据位置 | 问题与修改要求 |\n|---|---|---|---|---|---|")
    for domain in plan_domains(t):
        if domain in DOMAIN_FILES:
            document = (SKILL / "references/domains" / (DOMAIN_FILES[domain] + ".md")).read_text(encoding="utf-8")
            for code, level, item in re.findall(r"^\| ([A-Z]+-\d+) \| (阻断|重要|建议) \| (.+?) \|$", document, re.M):
                note = f"（与 {OVERLAP[code]} 重复）" if code in OVERLAP else ""
                print(f"| {code} | {level} | {item}{note} |  |  |  |")


# ---------------------------------------------------------------- status / next

STAGES = {1: ("问题", "question.md", "问题可回答，假设可证伪"),
          2: ("文献", "literature.md", "cite --literature 通过"),
          3: ("设计", "design.md", "用户明确确认计划后运行 seal"),
          4: ("执行", "execute.md", "prov 通过，计划中的实验都有产出或在 log.md 记为未执行"),
          5: ("分析", "analysis.md", "findings.md 覆盖每个假设和实验，偏离已记录"),
          6: ("写作", "writing.md", "gate --draft 通过"),
          7: ("审稿", "review.md", "独立审稿后 gate 全部通过")}
SCOPE_STAGES = {"paper": (1, 2, 3, 4, 5, 6, 7), "review": (1, 2, 6, 7), "design": (1, 2, 3)}


def experiment_progress(t, plan):
    """计划第 7 节每项实验的产出是否已由 run 登记。"""
    problems = {error.split("：")[0].split(" ")[0] for error in check_prov(t)[0]}
    skipped, lines = skipped_rows(t), []
    for row in experiment_rows(plan):
        outputs = split_ids(row[3], slash=False)
        missing = [item for item in outputs if not (t / item).is_file()]
        stale = [item for item in outputs if item in problems]
        if mentions(row[0], skipped):
            lines.append(("–", row[0], row[1], "未执行（见 log.md）"))
        elif missing:
            lines.append(("✗", row[0], row[1], "缺 " + ", ".join(missing)))
        elif stale:
            lines.append(("✗", row[0], row[1], "来源登记有问题：" + ", ".join(stale)))
        else:
            lines.append(("✓", row[0], row[1], ", ".join(outputs)))
    return lines


def stage_errors(t, number, plan, scope, numeric):
    """返回该阶段推进条件未满足的问题；None 表示脚本不检查。"""
    if number == 1:
        errs = [] if "<题目>" not in plan and re.search(r"^- 主问题（RQ）[:：][ \t]*\S", plan, re.M) else ["请填写题目和主问题（RQ）"]
        if scope != "review":
            ids = hypothesis_ids(plan)
            errs += ([] if ids else ["第 3 节还没有假设或待检验命题"]) + check_handoff(plan, ids)
        return errs
    if number == 2:
        return check_cite(t, offline=True, scope="literature")[0]
    if number == 3:
        return check_plan(t)
    if number == 4:
        errs, n = check_prov(t)
        if numeric:
            errs += [f"实验 {e}：{note}" for mark, e, _, note in experiment_progress(t, plan) if mark == "✗"]
            if not n:
                errs.append("还没有用 run 生成的结果")
        return errs if numeric or n else None
    if number == 5:
        if not numeric:
            return None
        return (["findings.md 还没有发现"] if not findings_rows(t) else []) + check_trace(t, paper=False)[0]
    if number == 6:
        errs = check_manuscript(t, numeric) + check_render(t, write=False)[0] + check_audit(t)[0]
        errs += check_cite(t, offline=True, scope="all")[0]
        return errs + (check_trace(t)[0] if numeric else [])
    return check_review(t, fingerprint(t))


def cmd_status(a, only_next=False):
    t = load_task(a.task)
    plan = (t / "plan.md").read_text(encoding="utf-8")
    scope, method = field(plan, "交付类型"), field(plan, "研究方法")
    if scope not in SCOPE_STAGES:
        fail("plan.md 顶部缺交付类型（paper/review/design），先按模板填写")
    numeric = scope == "paper" and method == "quantitative"
    found = {number: stage_errors(t, number, plan, scope, numeric) for number in SCOPE_STAGES[scope]}
    current = next((number for number, errs in found.items() if errs), None)
    if not only_next:
        print(f"任务：{t}（{scope} / {method}，{field(plan, '任务来源') or '自主选题'}）")
        for number, errs in found.items():
            mark = "—" if errs is None else "✓" if not errs else "→" if number == current else "✗"
            note = "（脚本不检查，按阶段文件自查）" if errs is None else f"（{len(errs)} 个问题）" if errs else ""
            print(f"  {mark} {number} {STAGES[number][0]}{note}")
        progress = experiment_progress(t, plan) if numeric else []
        if progress:
            print("实验（计划第 7 节）")
            for mark, e, name, note in progress:
                print(f"  {mark} {e} {name}：{note}")
        log = t / "log.md"
        recent = [row for row in rows(log.read_text(encoding="utf-8")) if row[0] != "日期"][-3:] if log.is_file() else []
        if recent:
            print("最近日志")
            for row in recent:
                print("  " + " | ".join(row[:3]))
    if current is None:
        print("下一步：自动检查全部通过。运行 gate 并按 SKILL.md 的“交付”一节向用户报告")
        return
    name, document, condition = STAGES[current]
    errs = found[current]
    print(f"下一步：阶段 {current} {name}，先读 references/stages/{document}")
    for item in errs[:8]:
        print(f"  - {item}")
    if len(errs) > 8:
        print(f"  - …另有 {len(errs) - 8} 条")
    print(f"  推进条件：{condition}")


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("doctor")
    p = sp.add_parser("init")
    p.add_argument("task")
    p.add_argument("--domain", required=True)
    p.add_argument("--format", choices=["md", "tex"], default="md")
    p.add_argument("--outline", choices=sorted(OUTLINES), help="仅决定新稿章节，已有源稿不覆盖")
    p.add_argument("--scope", choices=SCOPES, default="paper")
    p.add_argument("--method", choices=METHODS, default="quantitative")
    p = sp.add_parser("run", help="执行命令，只登记本次运行生成或更新的结果、图和中间数据")
    p.add_argument("task")
    p.add_argument("--script", required=True, help="code/ 下被命令调用的脚本")
    p.add_argument("--inputs", nargs="*", default=[], help="数据、配置等输入")
    p.add_argument("--outputs", nargs="*", default=[], help="必须由本次运行生成的文件")
    p.add_argument("--seed")
    p.add_argument("--timeout", type=float, help="超时秒数")
    p = sp.add_parser("stamp", help="登记无法在本机运行的外部结果，gate 会单列")
    p.add_argument("task")
    p.add_argument("file")
    p.add_argument("--script", required=True)
    p.add_argument("--inputs", nargs="*")
    p.add_argument("--command", required=True)
    p.add_argument("--note", required=True, help="运行位置、作业号和时间")
    p.add_argument("--log", required=True, help="任务目录内的运行日志")
    p.add_argument("--seed")
    for name in ("prov", "render", "audit", "fingerprint", "seal"):
        sp.add_parser(name).add_argument("task")
    p = sp.add_parser("source", help="登记被引文献的阅读版本和本地原文")
    p.add_argument("task")
    p.add_argument("key")
    p.add_argument("file")
    p.add_argument("--version", required=True)
    p.add_argument("--publication-check", default="")
    p.add_argument("--preprint-reason", default="")
    p.add_argument("--replace", action="store_true")
    p = sp.add_parser("cite")
    p.add_argument("task")
    p.add_argument("--literature", action="store_true", help="按 lit/matrix.md 核验纳入文献")
    p.add_argument("--offline", action="store_true", help="只用已有核验记录，不联网")
    p.add_argument("--refresh", action="store_true", help="忽略缓存，全部重新核验")
    p.add_argument("-v", "--verbose", action="store_true", help="同时列出通过的条目")
    p = sp.add_parser("gate")
    p.add_argument("task")
    p.add_argument("--offline", action="store_true")
    p.add_argument("--draft", action="store_true", help="写作阶段使用：跳过审稿报告检查")
    p = sp.add_parser("excerpt", help="显示摘录在原文中的前后文")
    p.add_argument("task")
    p.add_argument("key")
    p.add_argument("--use", type=int, help="只看第几次引用")
    p.add_argument("--chars", type=int, default=600, help="摘录前后各显示的字符数")
    p = sp.add_parser("search", help="在已登记原文中按关键词定位段落")
    p.add_argument("task")
    p.add_argument("key", help="引用键，或 sources/ 下的文件路径")
    p.add_argument("terms", nargs="+", help="关键词；多个词须出现在同一段附近")
    p.add_argument("--chars", type=int, default=300)
    p.add_argument("--limit", type=int, default=8)
    sp.add_parser("checklist", help="生成审稿报告第 4、5 节检查表").add_argument("task")
    sp.add_parser("status", help="各阶段进度、实验进度、最近日志和下一步").add_argument("task")
    sp.add_parser("next", help="只显示下一步要做什么").add_argument("task")
    args, command = sys.argv[1:], []
    if args[:1] == ["run"] and "--" in args:
        split = args.index("--")
        args, command = args[:split], args[split + 1:]
    a = ap.parse_args(args)
    a.argv = command
    if a.cmd == "doctor":
        ready, detail = pdf_environment()
        print(f"Python {sys.executable}\n{detail}")
        sys.exit(0 if ready else 1)
    {"init": cmd_init, "source": cmd_source, "seal": cmd_seal, "run": cmd_run, "stamp": cmd_stamp, "prov": cmd_prov,
     "render": cmd_render, "audit": cmd_audit, "excerpt": cmd_excerpt, "search": cmd_search, "checklist": cmd_checklist,
     "status": cmd_status, "next": lambda a: cmd_status(a, only_next=True),
     "cite": cmd_cite, "fingerprint": cmd_fingerprint, "gate": cmd_gate}[a.cmd](a)


if __name__ == "__main__":
    main()
