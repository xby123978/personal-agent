#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""research skill 的检查工具（PDF 原文提取需要 pypdf 或 pdftotext）。

用法：python3 research.py <子命令> <任务目录> [选项]

  init         建任务目录骨架：--domain ai,ms,bigdata  [--format md|tex] [--outline 类型]
  doctor       检查当前解释器的 PDF 提取能力，无需任务目录
  source       登记原文：<引用键> sources/<文件> --version <阅读版本>
  stamp        登记结果 / 图的来源：<文件> --script <脚本> [--inputs 路径 ...] --command 命令 [--seed 种子]
  prov         检查 results/ 与 figures/ 的来源登记：脚本和输入在出结果后有没有变
  render       把 paper/paper.src.* 中的 {{r:文件.键|格式}} 换成结果值，生成 paper/paper.*
  audit        找出论文源文件里既不是占位符、也没登记来源的数字
  cite         检查元数据、预印本发表情况和每条摘录与本地原文的匹配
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
import re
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
    from .source_text import check_quote, extract_pages, pdf_environment
else:
    from source_text import check_quote, extract_pages, pdf_environment

SKILL = Path(__file__).resolve().parent.parent
DOMAINS = {"ai": "人工智能", "ms": "管理科学", "bigdata": "大数据"}
DOMAIN_FILES = {"ai": "ai", "ms": "management-science", "bigdata": "big-data"}
SCOPES = ("paper", "review", "design")
METHODS = ("quantitative", "qualitative", "theory")
UA = "research-skill-citecheck/1.0 (python-urllib)"
VERIFY_VERSION = 4
DIRS = ["lit", "sources", "evidence", "data/raw", "data/processed", "code",
        "results", "figures", "paper", "review"]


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


# ---------------------------------------------------------------- stamp / prov

def result_digest(data):
    payload = {key: value for key, value in data.items() if key != "_meta"}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def cmd_stamp(a):
    t = load_task(a.task)
    f = resolve(t, a.file).resolve()
    if not f.is_file():
        fail(f"找不到输出文件：{f}")
    try:
        area = f.relative_to(t).parts[0]
    except ValueError:
        area = ""
    if area not in ("results", "figures"):
        fail("只能登记任务目录 results/ 或 figures/ 下的文件")
    script = resolve(t, a.script)
    if not script.is_file() or (t / "code").resolve() not in script.resolve().parents:
        fail(f"生成脚本必须位于 code/ 下：{script}")
    if not a.command.strip():
        fail("请用 --command 登记实际运行命令")
    inputs = []
    for i in a.inputs or []:
        p = resolve(t, i)
        if not p.exists():
            fail(f"找不到输入：{p}")
        inputs.append({"path": i, "sha256": hash_path(p)})
    meta = {"script": a.script, "script_sha256": hash_path(script), "inputs": inputs,
            "command": a.command or "", "seed": a.seed, "created": now()}
    rel = f.relative_to(t)
    if area == "results":
        if f.suffix != ".json" or f.parent != t / "results":
            fail("results/ 顶层只登记 JSON 结果文件")
        data = json.loads(f.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            fail("结果 JSON 顶层必须是对象")
        meta["output_sha256"] = result_digest(data)
        data["_meta"] = meta
        f.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    else:
        side = f.with_name(f.name + ".meta.json")
        side.write_text(json.dumps({"_meta": meta, "output_sha256": hash_path(f)},
                                   ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已登记 {rel}（脚本 {a.script}，输入 {len(inputs)} 个）")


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
        errs.append(f"{label}：脚本 {meta['script']} 在出结果后被改过，需重跑并重新 stamp")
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
            errs.append(f"{label}：输入 {i['path']} 在出结果后变了，需重跑并重新 stamp")
    return errs


def check_prov(t):
    errs, n = [], 0
    for f in sorted((t / "results").glob("*.json")):
        n += 1
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except ValueError as e:
            errs.append(f"results/{f.name}：不是合法 JSON（{e}）")
            continue
        if not isinstance(data, dict) or "_meta" not in data:
            errs.append(f"results/{f.name}：没有来源登记（用 stamp 登记）")
            continue
        errs += check_meta(t, data["_meta"], f"results/{f.name}")
        if isinstance(data["_meta"], dict) and data["_meta"].get("output_sha256") != result_digest(data):
            errs.append(f"results/{f.name}：缺少结果摘要或内容已变，请重跑后重新 stamp")
    if (t / "figures").is_dir():
        for f in sorted((t / "figures").rglob("*")):
            if not f.is_file() or f.name.startswith(".") or f.name.endswith(".meta.json"):
                continue
            n += 1
            rel = f.relative_to(t)
            side = f.with_name(f.name + ".meta.json")
            if not side.is_file():
                errs.append(f"{rel}：没有来源登记（用 stamp 登记）")
                continue
            try:
                sm = json.loads(side.read_text(encoding="utf-8"))
                if not isinstance(sm, dict):
                    raise ValueError("应为对象")
            except ValueError as error:
                errs.append(f"{side.name}：登记文件损坏（{error}）")
                continue
            if hash_path(f) != sm.get("output_sha256"):
                errs.append(f"{rel}：图在登记后被替换或修改，需用脚本重新生成并 stamp")
            errs += check_meta(t, sm.get("_meta"), str(rel))
    return errs, n


def cmd_prov(a):
    t = load_task(a.task)
    errs, n = check_prov(t)
    report(f"来源登记（{n} 个结果 / 图）", not errs, errs)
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

    def advisory(match):
        if warnings is not None:
            number = line_of(text, match.start())
            warnings.append(f"[提醒] 第 {number} 行「{match[0]}」若为实际数量，请核对来源")
        return blank(match[0])

    return ADVISORY_COUNT.sub(advisory, text)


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
            allow.append(e)
    return allow, errs


def check_audit(t, warnings=None):
    src = paper_src(t)
    if src is None:
        return ["缺 paper/paper.src.md 或 paper/paper.src.tex"], 0
    raw = src.read_text(encoding="utf-8")
    masked = audit_mask(raw, src.suffix[1:], warnings)
    allow, errs = load_allow(t)
    raw_lines = raw.splitlines()
    found = 0
    for ln, line in enumerate(masked.splitlines(), 1):
        for m in NUM.finditer(line):
            lit = norm_num(m.group(0))
            found += 1
            ctx = raw_lines[ln - 1] if ln - 1 < len(raw_lines) else ""
            ok = any(norm_num(str(e["literal"])) == lit and e.get("line", ln) == ln
                     and (not e.get("context") or e["context"] in ctx) for e in allow)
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
           errs + warnings + (["→ 结果数字改成 {{r:文件.键|格式}}；确属参数 / 常数 / 文献数字的，登记到 evidence/numbers-allow.jsonl 并写来源"] if errs else []))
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
            label = f"{key} 第 {claim.get('use', 1)} 次引用（{record['version']}，{claim['where']}）"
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
    for k in bib:
        if k not in keys:
            warns.append(f"{k}：在 refs.bib 里但不在本次核验范围")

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
            if "use" in c and (type(c["use"]) is not int or c["use"] < 1):
                errs.append(f"cite-claims.jsonl 第 {i} 行 use 必须是从 1 开始的引用序号")
                continue
            if not isinstance(c.get("core", False), bool):
                errs.append(f"{c['key']}：core 必须是布尔值")
                continue
            if c.get("core") and c["read"] != "fulltext":
                errs.append(f"{c['key']}：核心论点需要全文证据")
            claims.setdefault(c["key"], []).append(c)
    for k in keys:
        uses = {claim.get("use", 1) for claim in claims.get(k, [])}
        for number, location in enumerate(keys[k], 1):
            if number not in uses:
                errs.append(f"{k}：第 {location} 行第 {number} 次引用缺少对应证据（use={number}）")
        if k in bib and k not in claims:
            errs.append(f"{k}：cite-claims.jsonl 没有出处摘录（论文用它支撑什么、原文怎么说、在哪）")
        elif k in claims and all(c["read"] == "abstract" for c in claims[k]):
            warns.append(f"{k}：只读过摘要；若支撑方法细节、具体数字或核心论点，必须读全文")
    for k in claims:
        if k not in keys:
            warns.append(f"{k}：摘录不在本次核验范围")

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
                warns.append(f"{k}：人工凭证 {manual}，需要逐条复核")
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
    warns.insert(0, summary)
    return errs, warns, oks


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
                                   "lit", "sources", "code", "results", "figures")]
    h = hashlib.sha256()
    for f in files:
        if f.exists():
            h.update(f"{f.relative_to(t)}\0{hash_path(f)}\n".encode())
    return h.hexdigest()[:16]


def cmd_fingerprint(a):
    print(fingerprint(load_task(a.task)))


def check_plan(t, sealing=False):
    plan = (t / "plan.md").read_text(encoding="utf-8")
    scope = field(plan, "交付类型")
    errors = []
    if scope not in SCOPES or field(plan, "研究方法") not in METHODS:
        errors.append("请填写交付类型（paper/review/design）和研究方法（quantitative/qualitative/theory）")
    domains = plan_domains(t)
    if not domains or set(domains) - DOMAINS.keys():
        errors.append("领域必须选自 ai、ms、bigdata")
    if "<题目>" in plan or not re.search(r"^- 主问题（RQ）[:：][ \t]*\S", plan, re.M):
        errors.append("请填写题目和主问题（RQ）")
    if scope != "review":
        if field(plan, "状态") != "已确认" or not field(plan, "确认记录") or "用户确认后填写" in field(plan, "确认记录"):
            errors.append("缺确认状态或确认记录（版本、日期、用户原话）")
        for item in ("方法及选择理由", "主分析"):
            if not re.search(rf"^- {item}[:：][ \t]*\S", plan, re.M):
                errors.append(f"计划未填写{item}")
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


def check_manuscript(t, require_results):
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
    if require_results:
        if not any(match[2] and not match[2].startswith(".config.") for match in PH.finditer(body)):
            errors.append("定量论文正文缺少结果占位符")
        findings = t / "findings.md"
        if not findings.is_file() or not any(len(row) >= 3 and row[0] != "编号" and row[1] and row[2]
                                              for row in rows(findings.read_text(encoding="utf-8"))):
            errors.append("findings.md 缺有结果依据的发现")
    return errors


def check_review(t, fp):
    p = t / "review" / "report.md"
    if not p.is_file():
        return ["缺 review/report.md（审稿阶段产出）"]
    text, errs = p.read_text(encoding="utf-8"), []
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
    required = {f"G-{number:02}" for number in range(1, 12)}
    for domain in plan_domains(t):
        if domain in DOMAIN_FILES:
            document = SKILL / "references/domains" / (DOMAIN_FILES[domain] + ".md")
            required.update(re.findall(r"^\| ([A-Z]+-\d+) \|", document.read_text(encoding="utf-8"), re.M))
    seen, checked = set(), set()
    sections = dict(re.findall(r"^## (\d+)\.[^\n]*\n(.*?)(?=^## |\Z)", text, re.M | re.S))
    if set("123456") - sections.keys():
        errs.append("审稿报告须保留模板的六个编号章节")
    for section, index in (("4", 2), ("5", 3)):
        for row in rows(sections.get(section, "")):
            if row[0] == "编号":
                continue
            if row[0] in seen or len(row) <= index + 1 or row[index] not in ("通过", "不适用") or not row[index + 1]:
                errs.append(f"{row[0]}：检查未通过、重复或缺依据")
            seen.add(row[0])
    if required - seen:
        errs.append("未覆盖检查项：" + ", ".join(sorted(required - seen)))
    claims = [row for row in rows(sections.get("2", "")) if row[0] != "论文位置"]
    if not claims or any(len(row) < 4 or not all(row[:3]) or row[3] != "是" for row in claims):
        errs.append("缺主张与证据核对记录或存在不一致")
    reviewed_quotes = set()
    for row in rows(sections.get("3", "")):
        if row[0] == "引用键":
            continue
        if len(row) >= 4 and all(row[:3]) and row[3] == "是":
            checked.add(row[0])
            if any(row[5:]):
                if len(row) != 8 or not all(row[5:]):
                    errs.append(f"{row[0]}：人工摘录复核缺 use、page 或 token")
                else:
                    reviewed_quotes.add((row[0], *row[5:]))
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
        core = set()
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
                    exception = claim.get("manual_quote")
                    if isinstance(exception, dict):
                        key, use, page = claim["key"], str(claim.get("use", 1)), str(claim.get("page"))
                        if (key, use, page, str(exception.get("token"))) not in reviewed_quotes:
                            errs.append(f"{key}：缺人工摘录复核 use={use} page={page}，请在报告第 3 节逐条记录")
                        if str(exception.get("checked_by", "")).strip().casefold() == field(text, "审稿人").casefold():
                            errs.append(f"{key}：人工摘录初核人与审稿人须不同")
        if (core & cited) - checked:
            errs.append("缺核心引用复核：" + ", ".join(sorted((core & cited) - checked)))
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
        step("正文与发现", check_manuscript(t, numeric))
        errs, n = check_prov(t)
        if numeric and not any((t / "results").glob("*.json")):
            errs.append("定量论文缺结果文件")
        step(f"来源登记（{n} 个）", errs)
        errs, n = check_render(t, write=not errs)
        step(f"论文渲染（{n} 个占位符）", errs)
        reminders = []
        errs, n = check_audit(t, reminders)
        step(f"数字来源审计（{n} 个字面数字）", errs, reminders)
    errs, warns, oks = check_cite(t, offline=a.offline, scope="literature" if scope == "design" else "all")
    step("文献元数据与摘录记录", errs, warns)
    if scope != "design":
        fp = fingerprint(t)
        step("审稿报告结构与版本", check_review(t, fp))
        print(f"\n当前指纹：{fp}")
    print("结论：" + ("自动检查通过" if allok else "未通过，按上面的问题退回对应阶段"))
    print("脚本不证明确认或审稿身份、论据真实性、代码实际运行或可复现性，需另行核实。")
    sys.exit(0 if allok else 1)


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
    p = sp.add_parser("stamp")
    p.add_argument("task")
    p.add_argument("file")
    p.add_argument("--script", required=True)
    p.add_argument("--inputs", nargs="*")
    p.add_argument("--command", required=True)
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
    a = ap.parse_args()
    if a.cmd == "doctor":
        ready, detail = pdf_environment()
        print(f"Python {sys.executable}\n{detail}")
        sys.exit(0 if ready else 1)
    {"init": cmd_init, "source": cmd_source, "seal": cmd_seal, "stamp": cmd_stamp, "prov": cmd_prov, "render": cmd_render, "audit": cmd_audit,
     "cite": cmd_cite, "fingerprint": cmd_fingerprint, "gate": cmd_gate}[a.cmd](a)


if __name__ == "__main__":
    main()
