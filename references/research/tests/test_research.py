import contextlib
import importlib.util
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import research
import source_text

PLAN_FILL = {
    "研究对象": "公开测试数据集", "比较对象": "简单基线", "领域包设计项": "逐条落实领域包要求", "正式预注册": "未注册",
    "稳健性检验": "替换样本", "多重比较": "Holm 校正", "样本量或算力依据": "算力预算", "数据清洗与排除规则": "去除重复记录",
    "什么结果算": "差异区间包含零", "目标产物与范围": "完整论文",
}
PLAN_ROWS = {3: "| H1 | 测试假设 | 文献依据 | 差异区间包含零 |", 5: "| 测试数据 | 公开下载 | 开放许可 | 一百条 | 近一年 | 未知 |",
             6: "| 比率 | 正例占比 | 评价指标 | 文献 |", 7: "| E1 | 主实验 | H1 | results/test.json | 区间不含零算支持 |",
             8: "| 数据泄漏 | 内部 | 按实体切分 | 较低 |"}
FINDING = "| F1 | E1 | 发现 | test.rate | H1 | 完成 | 支持 | 统计 | 其他解释 | 局限 |"


def add_row(plan, number, row):
    start = plan.index(f"## {number}.")
    end = plan.index("\n", plan.index("|---", start))
    return plan[:end + 1] + row + "\n" + plan[end + 1:]


def complete_plan(plan):
    for prefix, value in PLAN_FILL.items():
        plan = re.sub(rf"^(- {re.escape(prefix)}[^\n:：]*[:：])[ \t]*$", lambda match: match[1] + value, plan, count=1, flags=re.M)
    for number, row in PLAN_ROWS.items():
        plan = add_row(plan, number, row)
    return plan


class ResearchTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.task = Path(directory.name)
        self.source = self.task / "paper/paper.src.md"
        self.plan = self.task / "plan.md"
        self.report = self.task / "review/report.md"
        self.output = self.task / "results/test.json"
        self.claims = self.task / "evidence/cite-claims.jsonl"
        self.block = patch.object(research.urllib.request, "urlopen", side_effect=AssertionError("unexpected network"))
        self.block.start()
        self.addCleanup(self.block.stop)

    def cli(self, command, *args, expected=0):
        output = io.StringIO()
        task_args = [] if command == "doctor" else [str(self.task)]
        with patch.object(sys, "argv", ["research.py", command, *task_args, *args]), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            try:
                research.main()
                status = 0
            except SystemExit as exit_status:
                status = exit_status.code
        self.assertEqual(status, expected, output.getvalue())
        return output.getvalue()

    def init(self, scope="paper", method="quantitative", fmt="md"):
        self.cli("init", "--domain", "ai,ms,bigdata", "--scope", scope, "--method", method, "--format", fmt)
        self.source = self.source.with_suffix("." + fmt)

    def prepare(self, scope="paper", method="quantitative", fmt="md"):
        self.init(scope, method, fmt)
        plan = self.plan.read_text().replace("<题目>", "测试").replace("主问题（RQ）：", "主问题（RQ）：样例问题")
        if scope != "review":
            plan = plan.replace("状态：草稿", "状态：已确认").replace("主分析：", "主分析：比较")
            plan = plan.replace("方法及选择理由：", "方法及选择理由：测试方法")
            plan = re.sub(r"确认记录：.*", "确认记录：v1 2026-12-15 测试用确认", plan)
            plan = complete_plan(plan)
        self.plan.write_text(plan)
        if scope != "review":
            self.cli("seal")
        (self.task / "sources/test.txt").write_text("fixture in this edition")
        (self.task / "refs.bib").write_text("@article{张三, title={Fixture}, x-verified={sources/test.txt}}")
        self.cli("source", "张三", "sources/test.txt", "--version", "测试版")
        matrix = self.task / "lit/matrix.md"
        matrix.write_text(matrix.read_text() + "\n| 张三 | 问题 | 样例 | 数据 | 发现 | 局限 | 相关 | 全文 |\n")
        self.claims.write_text(json.dumps(dict(key="张三", claim="测试论点", support="fixture in this edition", where="摘要", read="fulltext")) + "\n")
        if scope != "design":
            self.source.write_text("研究发现 [@张三]。" if fmt == "md" else r"\begin{document}Evidence \cite{张三}.\end{document}")

    def results(self):
        (self.task / "data/raw/input").write_text("0.6")
        (self.task / "code/test.py").write_text('from pathlib import Path\nimport json\nPath("results/test.json").write_text(json.dumps({"rate": float(Path("data/raw/input").read_text())}))')
        self.run_script("code/test.py", "data/raw/input")
        (self.task / "findings.md").write_text(FINDING)
        line = " Rate {{r:test.rate|.1%}}."
        text = self.source.read_text()
        self.source.write_text(text + line if self.source.suffix == ".md" else text.replace(r"\end{document}", line + r"\end{document}"))

    def run_script(self, script, *inputs, expected=0):
        return self.cli("run", "--script", script, "--inputs", *inputs, "--", sys.executable, script, expected=expected)

    def write_script(self, name, body):
        path = self.task / "code" / name
        path.write_text("from pathlib import Path\nimport json\n" + body)
        return f"code/{name}"

    def gate_fails(self, *messages):
        output = self.cli("gate", "--offline", expected=1)
        for message in messages:
            self.assertIn(message, output)
        return output

    def refingerprint(self):
        self.report.write_text(re.sub(r"^指纹：.*", "指纹：" + research.fingerprint(self.task), self.report.read_text(), flags=re.M))

    def reviewed(self):
        text = (research.SKILL / "templates/review-report.md").read_text()
        for name, value in {"指纹": research.fingerprint(self.task), "领域包": "ai,ms,bigdata", "日期": "2026-12-15",
                            "审稿人": "测试用审稿记录", "结论": "通过"}.items():
            text = re.sub(rf"^{name}：.*", f"{name}：{value}", text, flags=re.M)
        general = [f"| G-{number:02} | 核对 | 通过 | plan.md 第 3 节 | |" for number in range(1, 12)]
        domains = [f"| {prefix}-{number:02} | 重要 | 测试 | 不适用 | 测试任务未涉及该类设计 | |" for prefix, count in
                   [("AI", 16), ("MS", 16), ("BD", 14)] for number in range(1, count + 1)]
        for section, items in [(3, ["| 正文 | 论点 | 张三 | 是 | |", "| 结果 | 比率 | test.rate | 是 | |"]), (4, ["| 张三 | 论点 | sources/test.txt | 是 | |"]),
                               (5, general), (6, domains)]:
            text = text.replace(f"## {section}.", "\n".join(items) + f"\n\n## {section}.")
        self.report.write_text(text)

    def test_template_three_line_report(self):
        self.init()
        self.plan.write_text(self.plan.read_text().replace("状态：草稿", "状态：已确认"))
        self.report.write_text(f"指纹：{research.fingerprint(self.task)}\n领域包：ai,ms,bigdata\n结论：通过")
        output = self.cli("gate", "--offline", expected=1)
        for msg in ("模板", "确认记录", "未覆盖检查项", "缺结果文件", "没有纳入文献"):
            self.assertIn(msg, output)

    def test_paper(self):
        self.prepare()
        self.results()
        self.reviewed()
        self.cli("gate", "--offline")
        self.assertIn("60.0%", (self.task / "paper/paper.md").read_text())
        self.report.write_text(self.report.read_text() + "\n| 待处理 | 阻断 | 执行 | 未解决 |")
        self.assertIn("返工未完成", self.cli("gate", "--offline", expected=1))

    def test_design_and_plan_change(self):
        self.prepare("design")
        self.source.unlink()
        self.cli("gate", "--offline")
        self.plan.write_text(self.plan.read_text().replace("主分析：比较", "主分析：改变"))
        self.assertIn("已变更", self.cli("gate", "--offline", expected=1))

    def test_review_without_experiment(self):
        self.prepare("review")
        self.reviewed()
        self.cli("gate", "--offline")
        (self.task / "sources/test.txt").unlink()
        output = self.cli("gate", "--offline", expected=1)
        self.assertIn("人工凭证缺失", output)
        self.assertIn("指纹", output)

    def test_theory(self):
        self.prepare(method="theory")
        self.reviewed()
        self.cli("gate", "--offline")

    def test_results_changed(self):
        self.prepare()
        self.results()
        self.cli("prov")
        self.output.write_text(json.dumps(dict(json.loads(self.output.read_text()), rate=0.99)))
        self.assertIn("内容已变", self.cli("prov", expected=1))
        self.cli("render", expected=1)

    def test_inputs_changed(self):
        self.prepare()
        self.results()
        (self.task / "data/raw/input").write_text("0.7")
        self.assertIn("输入", self.cli("prov", expected=1))

    def test_legacy_result(self):
        self.prepare()
        self.results()
        legacy = json.loads(self.output.read_text())
        del legacy["_meta"]["output_sha256"]
        self.output.write_text(json.dumps(legacy))
        self.assertIn("缺少结果摘要", self.cli("prov", expected=1))
        self.cli("render", expected=1)

    def test_core_review_coverage(self):
        self.prepare("review")
        self.claims.write_text(json.dumps(dict(json.loads(self.claims.read_text()), core=True)))
        self.reviewed()
        self.cli("gate", "--offline")
        self.report.write_text(self.report.read_text().replace("| 张三 | 论点 |", "| 李四 | 论点 |"))
        self.assertIn("缺核心引用复核", self.cli("gate", "--offline", expected=1))
        self.claims.write_text(json.dumps(dict(json.loads(self.claims.read_text()), read="abstract")))
        self.assertIn("需要全文", self.cli("cite", "--offline", expected=1))

    def test_fingerprint(self):
        self.prepare()
        for filename in ("plan.md", "log.md", "findings.md", "sources/test.txt", "code/ENV.md", "lit/matrix.md"):
            old = research.fingerprint(self.task)
            location = self.task / filename
            location.write_text("changed")
            self.assertNotEqual(old, research.fingerprint(self.task), filename)

    def test_citation_scope(self):
        self.init()
        (self.task / "refs.bib").write_text("@article{bad,title={Test}}")
        self.cli("cite", "--offline", expected=1)
        self.cli("cite", "--literature", "--offline", expected=1)
        (self.task / "lit/matrix.md").write_text("| bad | 检索 |")
        self.assertIn("未核实 1", self.cli("cite", "--literature", "--offline", expected=1))

    def test_occurrences(self):
        self.prepare("review")
        self.source.write_text("A [@张三] B [@张三]")
        self.assertIn("use=2", self.cli("cite", "--offline", expected=1))
        self.claims.write_text(self.claims.read_text() + json.dumps(dict(json.loads(self.claims.read_text()), use=2)))
        self.cli("cite", "--offline")
        self.assertEqual(research.cited_keys(r"\parencites{a}[p. 8]{b}", "tex"), {"a": [1], "b": [1]})

    def test_numeric_audit(self):
        self.init()
        (self.task / "evidence/numbers-allow.jsonl").write_text('{"literal":"5","context":"参数为 5","source":"parameter"}')
        for text in ("p = .032", "p = 0.032", "$n=180$", "`91.5%`", "---\nabstract: 91.5%\n---", "-5", "5%"):
            self.source.write_text(text)
            self.cli("audit", expected=1)
        self.source.write_text("参数为 5")
        self.cli("audit")

    def test_han_and_years(self):
        self.init()
        for text in ("百分之九十", "增长三倍", "一千二百人", "两成", "三分之二", "负零点五", "近两百名用户",
                     "data from 1998 users", "by 2019 participants", "from 1998,000 samples"):
            self.source.write_text(text)
            self.cli("audit", expected=1)
        for text in ("一方面，进一步研究一种方法。", "第一次和第十二组", "一九九八年", "2017 年", "in 2019.", "from 2017 to 2020"):
            self.source.write_text(text)
            self.cli("audit")
        self.source.write_text("九成五，百万用户")
        output = self.cli("audit", expected=1)
        self.assertIn("「九成五」", output)
        self.assertIn("「百万用户」", output)
        (self.task / "evidence/numbers-allow.jsonl").write_text('{"literal":"三倍","source":"文献","line":1}')
        self.source.write_text("增长三倍")
        self.cli("audit")

    def test_quantity_reminders(self):
        self.prepare("review")
        self.source.write_text("我们提出一个模型，一项研究，再一次验证，一组实验，两位审稿人 [@张三]。")
        output = self.cli("audit")
        self.assertEqual(output.count("[提醒]"), 1)
        for phrase in ("「一个模型」", "「一项研究」", "「再一次」", "「一组实验」", "「两位审稿人」"):
            self.assertIn(phrase, output)
        self.reviewed()
        self.assertIn("[提醒]", self.cli("gate", "--offline"))
        for text in ("近一半的用户", "销量翻了一番", "成本翻两番", "十二位审稿人", "一组实验包含一百人", "一项研究提升三倍"):
            self.source.write_text(text)
            self.cli("audit", expected=1)

    def test_minimum_quote_and_context(self):
        text = "The original learning data contain 120 records. 样本涵盖全部实验组数据。"
        for word in ("data", "learning", "数据", "120", "“data”"):
            error, manual = research.check_quote(dict(support=word), [text], {"file": "x.pdf"})
            self.assertIn("过短", error)
            self.assertFalse(manual)
        for context in ("The original learning data", "120 records only in another study", "120"):
            error, _ = research.check_quote(dict(support="120", context=context), [text], {"file": "x.txt"})
            self.assertTrue(error)
        self.assertEqual(research.check_quote(dict(support="120", context="data contain 120 records"), [text],
                                              {"file": "x.txt"}), ("", False))

    def test_typographic_equivalence(self):
        text = 'We use “learning” — the model’s input. 研究覆盖所有实验组数据。 The reported value is −12.'
        for quote in ['“We use “learning””', 'We use "learning" – the model\'s input.', '「研究覆盖所有实验组数据。」']:
            self.assertEqual(research.check_quote(dict(support=quote), [text], {"file": "x.txt"}), ("", False))
        for quote in ("The reported value is –12.", "The reported value is 12.", "We use different learning"):
            self.assertIn("未匹配", research.check_quote(dict(support=quote), [text], {"file": "x.txt"})[0])

    def test_quote_and_version_binding(self):
        self.prepare("review")
        (self.task / "evidence/sources.json").unlink()
        self.assertIn("未登记阅读版本", self.cli("cite", "--offline", expected=1))
        self.cli("source", "张三", "sources/test.txt", "--version", "初版")
        original = self.claims.read_text()
        self.claims.write_text(original.replace("fixture", "fabricated quotation"))
        self.reviewed()
        self.assertIn("摘录未匹配", self.cli("gate", "--offline", expected=1))
        self.claims.write_text(original)
        (self.task / "sources/test.txt").write_text("new fixture in this edition")
        self.assertIn("版本发生变化", self.cli("cite", "--literature", "--offline", expected=1))
        self.cli("source", "张三", "sources/test.txt", "--version", "再版", expected=2)
        self.cli("source", "张三", "sources/test.txt", "--version", "再版", "--replace")
        self.cli("cite", "--offline")
        bib = self.task / "refs.bib"
        bib.write_text(bib.read_text().replace("@article", "@inproceedings"))
        self.assertIn("版本发生变化", self.cli("cite", "--offline", expected=1))

    def test_html_quote(self):
        self.prepare("review")
        (self.task / "sources/paper.html").write_text("<head><title>title</title></head><script>secret</script><p>ﬁne&nbsp;inter-\nvention　中\n文</p>")
        self.cli("source", "张三", "sources/paper.html", "--version", "网页", "--replace")
        claim = json.loads(self.claims.read_text())
        self.claims.write_text(json.dumps(dict(claim, support="fine intervention 中文")))
        self.cli("cite", "--offline")
        for quote in ("secret", "title", "fine interventions 中文"):
            self.claims.write_text(json.dumps(dict(claim, support=quote)))
            output = self.cli("cite", "--offline", expected=1)
        self.assertIn("仅供定位", output)

    def test_quote_page(self):
        self.prepare("review")
        (self.task / "sources/test.txt").write_text("first\ffixture in this edition")
        self.cli("source", "张三", "sources/test.txt", "--version", "分页", "--replace")
        claim = json.loads(self.claims.read_text())
        self.assertIn("页码", self.cli("cite", "--offline", expected=1))
        for page in (1, 3, 0):
            self.claims.write_text(json.dumps(dict(claim, page=page)))
            self.cli("cite", "--offline", expected=1)
        self.claims.write_text(json.dumps(dict(claim, page=2)))
        self.cli("cite", "--offline")

    def test_pdf_doctor(self):
        with patch.dict(sys.modules, {"pypdf": None}), patch.object(shutil, "which", return_value=None):
            self.assertIn("缺少 PDF", self.cli("doctor", expected=1))
        with patch.dict(sys.modules, {"pypdf": None}), patch.object(shutil, "which", return_value="pdftotext"):
            self.assertIn("pdftotext", self.cli("doctor"))
            with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, b"first\fsecond\f")):
                self.assertEqual(source_text.extract_pages(Path("test.pdf")), ["first", "second"])

    @unittest.skipUnless((importlib.util.find_spec("pypdf") or shutil.which("pdftotext")) and
                         importlib.util.find_spec("reportlab"), "需要 PDF 测试依赖")
    def test_pdf_extraction(self):
        from reportlab.pdfgen.canvas import Canvas

        self.prepare("review")
        pdf = Canvas(str(self.task / "sources/article.pdf"))
        pdf.drawString(100, 650, "Methods")
        pdf.showPage()
        pdf.drawString(100, 650, "New fixture in this edition.")
        pdf.save()
        self.cli("source", "张三", "sources/article.pdf", "--version", "test-v2", "--replace")
        claim = json.loads(self.claims.read_text())
        self.claims.write_text(json.dumps(dict(claim, page=1)))
        self.assertIn("摘录未匹配", self.cli("cite", "--offline", expected=1))
        self.claims.write_text(json.dumps(dict(claim, page=2)))
        self.assertIn("自动匹配 1 条", self.cli("cite", "--offline"))

    def test_scanned_manual_evidence(self):
        self.prepare("review")
        (self.task / "sources/test.pdf").write_bytes(b"test-scan")
        self.cli("source", "张三", "sources/test.pdf", "--version", "扫描", "--replace")
        claim = dict(json.loads(self.claims.read_text()), page=1)
        self.claims.write_text(json.dumps(claim))
        with patch.object(research, "extract_pages", return_value=[""]):
            output = self.cli("cite", "--offline", expected=1)
            token = re.search(r"token=([a-f0-9]{64})", output)[1]
            claim["manual_quote"] = dict(token=token, reason="扫描页无文本层", checked_by="test")
            self.claims.write_text(json.dumps(claim))
            self.assertIn("仅人工核对摘录", self.cli("cite", "--offline"))
            self.claims.write_text(json.dumps(dict(claim, support="changed quote in another edition")))
            self.cli("cite", "--offline", expected=1)

    def test_manual_quote_must_be_reviewed_per_use(self):
        self.prepare("review")
        bib = self.task / "refs.bib"
        bib.write_text(bib.read_text() + "\n@article{other,title={Second Paper}}")
        self.source.write_text("A [@张三] B [@other] C [@other]")
        (self.task / "sources/other.pdf").write_bytes(b"scan")
        self.cli("source", "other", "sources/other.pdf", "--version", "印刷版")
        original = self.claims.read_text()
        claims = [dict(key="other", claim="论点", support="The quoted text in a scanned document", where="表格",
                       page=1, use=use, read="fulltext") for use in (1, 2)]
        self.claims.write_text(original + "\n".join(map(json.dumps, claims)))
        with patch.object(research, "extract_pages", side_effect=lambda path: [""] if path.suffix == ".pdf" else [path.read_text()]), \
                patch.object(research, "verify_entry", return_value=dict(status="verified", detail="test")):
            output = self.cli("cite", expected=1)
            tokens = re.findall(r"token=([a-f0-9]{64})", output)
            self.assertEqual(len(set(tokens)), 2)
            for claim, token in zip(claims, tokens):
                claim["manual_quote"] = dict(token=token, reason="扫描页", checked_by="作者")
            self.claims.write_text(original + "\n".join(map(json.dumps, claims)))
            self.reviewed()
            self.assertEqual(self.cli("gate", "--offline", expected=1).count("缺人工摘录复核"), 2)
            for use, token in enumerate(tokens, 1):
                row = f"| other | 论点 | 原页表格 | 是 | | {use} | 1 | {token} |\n"
                self.report.write_text(self.report.read_text().replace("## 4.", row + "## 4."))
                if use == 1:
                    self.assertIn("use=2", self.cli("gate", "--offline", expected=1))
            self.cli("gate", "--offline")
            original_report = self.report.read_text()
            self.report.write_text(original_report.replace("测试用审稿记录", "作者"))
            self.assertIn("须不同", self.cli("gate", "--offline", expected=1))
            self.report.write_text(original_report.replace(tokens[1], tokens[0]))
            self.assertIn("缺人工摘录复核", self.cli("gate", "--offline", expected=1))

    def test_neurips_official_index(self):
        entry = dict(title="Attention Is All You Need", author="Vaswani, Ashish", year="2017",
                     booktitle="Advances in Neural Information Processing Systems")
        link = "https://proceedings.neurips.cc/paper_files/paper/2017/hash/123-Abstract.html"
        with patch.object(research, "neurips_index", return_value={("attention is all you need", "vaswani"): link}):
            result = research.verify_entry(self.task, entry)
            self.assertEqual(result["status"], "verified")
            self.assertIn(link, result["detail"])
            self.assertEqual(research.verify_entry(self.task, dict(entry, url=link.replace("123", "456")))["status"], "mismatch")
            self.assertEqual(research.verify_entry(self.task, dict(entry, author="Other"))["status"], "unverified")

    def test_pmlr_official_page(self):
        entry = dict(title="Test Paper", author="First Author", year="2017", booktitle="ICML",
                     url="https://proceedings.mlr.press/v70/test17a.html")
        fields = dict(title="Test Paper", author="First Author", publication_date="2017/07/17",
                      conference_title="International Conference on Machine Learning")
        page = ''.join(f'<meta content="{value}" name="citation_{key}">' for key, value in fields.items())
        with patch.object(research, "http_get", return_value=(200, page.encode())):
            self.assertEqual(research.verify_entry(self.task, entry)["status"], "verified")
            for change in (dict(title="Different"), dict(year="2016"), dict(author="Other"), dict(booktitle="ICLR")):
                self.assertEqual(research.verify_entry(self.task, dict(entry, **change))["status"], "mismatch")

    def test_openreview_acceptance_required(self):
        entry = dict(title="Example", author="First Author", year="2024", booktitle="ICLR",
                     url="https://openreview.net/forum?id=test")
        for label, expected in [("ICLR 2024 poster", "verified"), ("Submitted to ICLR 2024", "unverified"),
                                ("ICLR 2024 Withdrawn Submission", "unverified")]:
            fields = dict(title="Example", authors=["First Author"], venueid="ICLR.cc/2024/Conference", venue=label)
            note = dict(id="test", content={key: {"value": value} for key, value in fields.items()})
            with patch.object(research, "http_get", return_value=(200, json.dumps(dict(notes=[note])))):
                self.assertEqual(research.verify_entry(self.task, entry)["status"], expected)

    def test_crossref_rejects_misleading_suggestions(self):
        entry = dict(title="Example Paper", author="First Author", year="2017", booktitle="Conference")
        item = {"type": "proceedings-article", "container-title": ["Conference"], "title": [entry["title"]],
                "author": [{"family": "Author"}], "issued": {"date-parts": [[2017]]}, "DOI": "10.0000/test"}
        bad = [dict(item, type="posted-content"), dict(item, author=[{"family": "Other"}]),
               dict(item, issued={"date-parts": [[2025]]}), dict(item, **{"container-title": ["Other"]})]
        ambiguous = [item, dict(item, DOI="10.0000/other")]
        for items, suggest in [(bad, False), (bad + [item], True), (ambiguous, False)]:
            with patch.object(research, "http_get", return_value=(200, json.dumps({"message": {"items": items}}))):
                result = research.verify_entry(self.task, entry)
                self.assertEqual(result["status"], "unverified")
                self.assertEqual(item["DOI"] in result["detail"], suggest)

    def test_arxiv_year_requires_matching_revision(self):
        entry = dict(title="Example", author="First Author", year="2023", eprint="1706.03762")
        feed = b'''<feed xmlns="http://www.w3.org/2005/Atom"><entry>
        <id>https://arxiv.org/abs/1706.03762v7</id><title>Example</title><author><name>First Author</name></author>
        <published>2017-06-12</published><updated>2023-08-02</updated></entry></feed>'''
        with patch.object(research, "http_get", return_value=(200, feed)), \
                patch.object(research, "publication_candidates", return_value=([], [])):
            self.assertEqual(research.verify_entry(self.task, entry)["status"], "mismatch")
            self.assertEqual(research.verify_entry(self.task, dict(entry, year="2017"))["status"], "preprint")
            self.assertEqual(research.verify_entry(self.task, dict(entry, eprint="1706.03762v7"))["status"], "preprint")
            with self.assertRaisesRegex(ValueError, "版本"):
                research.arxiv_record("1706.03762v6")

    def test_old_metadata_cache_requires_recheck(self):
        self.prepare("review")
        (self.task / "refs.bib").write_text("@article{张三, title={Fixture}}")
        self.cli("source", "张三", "sources/test.txt", "--version", "测试版", "--replace")
        record = dict(fp=research.source_records(self.task)["张三"]["bib"], status="verified", detail="old")
        (self.task / "evidence/cite-verify.json").write_text(json.dumps({"张三": record}))
        self.assertIn("离线模式", self.cli("cite", "--offline", expected=1))

    def test_crossref_preprint(self):
        entry = dict(title="Example", author="First Author", year="2022", doi="10.0000/preprint")
        record = research.cr_record({"DOI": entry["doi"], "type": "posted-content", "subtype": "preprint",
                                     "title": ["Example"], "author": [{"family": "Author"}],
                                     "issued": {"date-parts": [[2022]]}, "relation": {"is-preprint-of": [{"id": "10.0000/final"}]}})
        with patch.object(research, "crossref_doi", return_value=record):
            result = research.verify_entry(self.task, entry)
        self.assertEqual(result["status"], "preprint")
        self.assertEqual(result["candidates"], ["10.0000/final"])

    def test_preprint_is_not_a_publication(self):
        self.prepare("review")
        (self.task / "refs.bib").write_text("@misc{张三,title={Paper},author={First Author},year={2023},eprint={1706.03762v7},archivePrefix={arXiv}}")
        self.cli("source", "张三", "sources/test.txt", "--version", "v7", "--replace")
        record = dict(titles=["Paper"], fams=["author"], years={2017, 2023}, id="arXiv:1706.03762v7",
                      first_year="2017", revision_year="2023", category=["cs.CL"])
        with patch.object(research, "arxiv_record", return_value=record) as lookup, \
                patch.object(research, "neurips_index", return_value={("paper", "author"): "test-url"}):
            self.assertIn("NeurIPS 2017", self.cli("cite", expected=1))
            lookup.assert_called_once_with("1706.03762v7")
        self.cli("cite", "--offline", expected=1)
        self.cli("source", "张三", "sources/test.txt", "--version", "v7", "--replace", "--publication-check", "核对会议版", "--preprint-reason", "引用修订版特有数据")
        self.assertIn("保留理由", self.cli("cite", "--offline"))
        self.cli("source", "张三", "sources/test.txt", "--version", "v6", "--replace", "--publication-check", "核对会议版", "--preprint-reason", "引用修订版特有数据")
        self.assertIn("阅读版本须明确", self.cli("cite", "--offline", expected=1))
        self.cli("source", "张三", "sources/test.txt", "--version", "v7", "--replace", "--publication-check", "核对会议版", "--preprint-reason", "引用修订版特有数据")
        with patch.object(research, "arxiv_record", return_value=dict(record, publication=["10.0000/new"])):
            self.assertIn("新增发表候选", self.cli("cite", "--refresh", expected=1))
        self.assertIn("新增发表候选", self.cli("cite", "--offline", expected=1))

    def test_crossref_fallback(self):
        record = dict(titles=["Paper"], fams=["author"], years={2023})
        article = {"type": "journal-article", "title": ["Paper"], "author": [{"family": "Author"}],
                   "issued": {"date-parts": [[2024]]}, "DOI": "10.0000/match"}
        items = [dict(article, type="posted-content"), dict(article, author=[{"family": "Other"}]), article]
        with patch.object(research, "http_get", return_value=(200, json.dumps({"message": {"items": items}}))):
            candidates, issues = research.publication_candidates(record)
        self.assertEqual(candidates, ["doi:10.0000/match [2024]"])
        self.assertEqual(issues, [])

    def test_outlines(self):
        for outline in research.OUTLINES:
            for fmt in ("md", "tex"):
                with self.subTest(outline=outline, fmt=fmt):
                    self.cli("init", "--domain", "ai", "--outline", outline, "--format", fmt,
                             "--scope", "review" if outline == "review" else "paper")
                    paper = self.source.with_suffix("." + fmt)
                    text = paper.read_text()
                    self.assertNotIn("<章节列表>", text)
                    self.assertIn(research.OUTLINES[outline][1][int(fmt == "tex")], text)
                    paper.unlink()
        self.cli("init", "--domain", "ai", "--format", "tex")
        source = self.source.with_suffix(".tex")
        self.assertIn(r"\section{Method}", source.read_text())
        self.assertIn(r"\section{Experiments}", source.read_text())
        self.cli("init", "--domain", "ms")
        self.assertIn(r"\section{Method}", source.read_text())

    def test_tex(self):
        self.prepare(fmt="tex")
        self.results()
        self.reviewed()
        self.cli("gate", "--offline")
        self.assertIn(r"60.0\%", (self.task / "paper/paper.tex").read_text())
        self.assertEqual(research.cited_keys(r"{{r:test.rate|.1%}} \cite{after} % \cite{comment}", "tex"), {"after": [1]})
        self.source.write_text(r"\input{chapters}\cite{张三}")
        self.assertIn("外部", self.cli("cite", "--offline", expected=1))

    def test_metadata(self):
        entry = dict(title="Fixture", year="2021", author="Li, First", doi="10.0000/test")
        record = dict(titles=["Fixture"], years={2020}, fams=["liu"], id="doi:10.0000/test")
        self.assertEqual(len(research.compare(entry, record)[1]), 2)
        with patch.object(research, "crossref_doi", return_value=None), patch.object(research, "datacite_doi", return_value=None):
            self.assertNotIn("不存在", research.verify_entry(self.task, entry)["detail"])

    def test_arxiv_interval(self):
        with patch.object(research, "last_arxiv_request", 10), patch.object(research.time, "monotonic", return_value=11), \
                patch.object(research.time, "sleep") as wait, patch.object(research.urllib.request, "urlopen") as request:
            request.return_value.__enter__.return_value.status = 200
            research.http_get("https://export.arxiv.org/api/query")
            wait.assert_called_once_with(2)

    # ------------------------------------------------ run 与运行记录（场景 A、D）

    def test_run_registers_only_this_run(self):
        self.prepare()
        (self.task / "results/manual.json").write_text('{"rate": 0.5}')
        self.results()
        record = json.loads(next((self.task / "runs").glob("*.json")).read_text())
        self.assertEqual((record["status"], record["exit_code"]), ("ok", 0))
        self.assertEqual([item["path"] for item in record["outputs"]], ["results/test.json"])
        self.assertTrue((self.task / record["log"]).is_file())
        self.assertIn("results/manual.json：没有来源登记", self.cli("prov", expected=1))

    def test_scenario_a_fake_result(self):
        self.prepare()
        self.output.write_text('{"rate": 0.99}')
        script = self.write_script("fake.py", "pass\n")
        self.assertIn("没有生成或更新", self.run_script(script, expected=1))
        failed = [json.loads(path.read_text()) for path in (self.task / "runs").glob("*.json")]
        self.assertEqual([item["status"] for item in failed], ["failed"])
        self.assertIn("没有来源登记", self.cli("prov", expected=1))
        self.cli("stamp", "results/test.json", "--script", script, "--command", "python3 code/fake.py", expected=2)
        script = self.write_script("hardcoded.py", 'Path("results/test.json").write_text(json.dumps({"rate": 0.99}))\n')
        self.assertIn("原样出现在脚本", self.run_script(script))
        self.assertIn("原样出现在脚本", self.cli("prov"))
        meta = json.loads(self.output.read_text())["_meta"]
        self.output.write_text(json.dumps({"rate": 0.42, "_meta": dict(meta, output_sha256=research.result_digest({"rate": 0.42}))}))
        self.assertIn("输出记录不符", self.cli("prov", expected=1))

    def test_run_failure_is_kept_but_not_registered(self):
        self.prepare()
        script = self.write_script("broken.py", 'Path("results/test.json").write_text("{}")\nraise SystemExit(3)\n')
        self.assertIn("退出码 3", self.run_script(script, expected=1))
        self.assertIn("没有来源登记", self.cli("prov", expected=1))
        script = self.write_script("other.py", 'Path("results/x.json").write_text("{}")\n')
        self.assertIn("指定输出", self.cli("run", "--script", script, "--outputs", "results/y.json", "--",
                                         sys.executable, script, expected=1))
        self.cli("run", "--script", script, "--", sys.executable, "code/test.py", expected=2)

    def test_scenario_d_external_stamp_is_disclosed(self):
        self.prepare()
        self.results()
        self.reviewed()
        (self.task / "data/raw/input").write_text("0.1")
        self.assertIn("输入 data/raw/input 在出结果后变了", self.cli("prov", expected=1))
        log = self.task / "runs/external/job-1.log"
        log.parent.mkdir(parents=True)
        log.write_text("cluster job 1 finished")
        self.cli("stamp", "results/test.json", "--script", "code/test.py", "--inputs", "data/raw/input",
                 "--command", "python3 code/test.py", "--note", "集群作业 1，2026-12-16 运行", "--log", "runs/external/job-1.log")
        self.refingerprint()
        output = self.gate_fails("外部运行结果 results/test.json 须在审稿报告中逐个核对运行日志")
        self.assertIn("[外部运行] results/test.json", output)
        row = "| 外部结果 | 比率 | results/test.json 与 runs/external/job-1.log | 是 | |\n"
        self.report.write_text(self.report.read_text().replace("## 3.", row + "## 3."))
        self.cli("gate", "--offline")

    # ------------------------------------------------ 数据依赖与计划版本（场景 C、报告 03）

    def test_scenario_c_lineage_to_raw_data(self):
        self.prepare()
        (self.task / "data/raw/input").write_text("0.6")
        clean = self.write_script("clean.py", 'Path("data/processed/clean").write_text(Path("data/raw/input").read_text())\n')
        self.run_script(clean, "data/raw/input")
        self.write_script("test.py", 'Path("results/test.json").write_text(json.dumps({"rate": float(Path("data/processed/clean").read_text())}))\n')
        self.run_script("code/test.py", "data/processed/clean")
        self.cli("prov")
        (self.task / "data/raw/input").write_text("0.2")
        output = self.cli("prov", expected=1)
        self.assertIn("← data/processed/clean", output)
        self.assertIn("输入 data/raw/input 在出结果后变了", output)
        self.run_script(clean, "data/raw/input")
        self.assertIn("输入 data/processed/clean 在出结果后变了", self.cli("prov", expected=1))
        self.run_script("code/test.py", "data/processed/clean")
        self.cli("prov")
        (self.task / "data/processed/clean").write_text("0.9")
        self.run_script("code/test.py", "data/processed/clean")
        self.assertIn("没有对应的 run 生成记录", self.cli("prov", expected=1))

    def test_results_from_old_plan_need_rerun_or_reason(self):
        self.prepare()
        self.results()
        self.plan.write_text(self.plan.read_text().replace("主分析：比较", "主分析：改用延迟作主指标"))
        self.cli("seal")
        self.assertIn("计划版本", self.cli("prov", expected=1))
        log = self.task / "log.md"
        log.write_text(log.read_text() + "| 2026-12-16 | 偏离计划 | results/test.json 沿用 | 指标定义未变 | 无 | 方法节说明 |\n")
        self.assertIn("沿用旧结果", self.cli("prov", expected=1))
        log.write_text(log.read_text() + "| 2026-12-16 | 沿用旧结果 | results/test.json | 指标定义未变 | 无 | 方法节说明 |\n")
        self.cli("prov")

    # ------------------------------------------------ 计划完整性与导师交接（场景 B、报告 01）

    def test_scenario_b_incomplete_plan_cannot_be_sealed(self):
        self.init("design")
        plan = self.plan.read_text().replace("<题目>", "测试").replace("主问题（RQ）：", "主问题（RQ）：样例")
        plan = plan.replace("状态：草稿", "状态：已确认").replace("主分析：", "主分析：比较").replace("方法及选择理由：", "方法及选择理由：测试")
        plan = re.sub(r"确认记录：.*", "确认记录：v1 测试", plan)
        self.plan.write_text(plan)
        output = self.cli("seal", expected=2)
        for message in ("研究对象", "比较对象", "稳健性检验", "第 3 节理论与假设表", "第 6 节变量与指标表"):
            self.assertIn(message, output)
        plan = complete_plan(plan).replace("稳健性检验：替换样本", "稳健性检验：不适用")
        self.plan.write_text(plan)
        self.assertIn("不适用：理由", self.cli("seal", expected=2))
        self.plan.write_text(plan.replace("稳健性检验：不适用", "稳健性检验：不适用：单一预设分析，无替代设定"))
        self.cli("seal")
        self.plan.write_text(add_row(self.plan.read_text(), 3, "| 假设二 | 第二个假设 | 文献 | 无差异 |"))
        self.assertIn("H1、P1", self.cli("seal", expected=2))

    def test_teacher_handoff(self):
        self.prepare()
        plan = self.plan.read_text().replace("任务来源：自主选题", "任务来源：导师定题")
        self.plan.write_text(plan)
        output = self.cli("seal", expected=2)
        self.assertIn("原始题目", output)
        self.assertIn("逐条列出导师要求", output)
        plan = plan.replace("- 原始题目（逐字）：", "- 原始题目（逐字）：模块 A 改善跨机构泛化")
        self.plan.write_text(add_row(plan, 0, "| R1 | 验证模块 A 有效 | 同协议消融 | H9 | 消融实验 | 移除 A 后差异区间不含零 |"))
        self.assertIn("对应假设 H9 不在第 3 节", self.cli("seal", expected=2))
        self.plan.write_text(add_row(plan, 0, "| R1 | 验证模块 A 有效 | 同协议消融 | H1 | 消融实验 | 移除 A 后差异区间不含零 |"))
        self.cli("seal")
        self.results()
        self.reviewed()
        self.assertIn("导师要求 R1 → H1：支持（F1）", self.cli("gate", "--offline"))

    # ------------------------------------------------ 假设、发现与正文对应（场景 F、L）

    def test_scenario_f_findings_must_resolve(self):
        self.prepare()
        self.results()
        self.reviewed()
        (self.task / "findings.md").write_text("| F1 | E1 | 发现 | test.rate nosuch.metric | H1 H404 | 完成 | 支持 | 统计 | 其他 | 局限 |")
        self.refingerprint()
        self.gate_fails("results/nosuch.json 不存在", "对应假设 H404 不在计划第 3 节")
        (self.task / "findings.md").write_text("| F1 | E1 | 发现 | test.missing | H1 | 完成 | 很支持 | 统计 | 其他 | 局限 |")
        self.refingerprint()
        self.gate_fails("没有键 missing", "支持程度只能是")

    def test_scenario_l_every_hypothesis_is_answered(self):
        self.prepare()
        plan = add_row(self.plan.read_text(), 3, "| H2 | 消融有效 | 文献 | 移除后无差异 |")
        self.plan.write_text(plan)
        self.assertIn("第 7 节没有对应实验：H2", self.cli("seal", expected=2))
        self.plan.write_text(add_row(plan, 7, "| E2 | 消融 | H2 | results/ablation.json | 移除后区间不含零算支持 |"))
        self.cli("seal")
        self.results()
        self.reviewed()
        self.gate_fails("H2：计划中的假设在 findings.md 没有结论", "实验 E2：计划中的实验在 findings.md 没有结果")
        log = self.task / "log.md"
        log.write_text(log.read_text() + "| 2026-12-16 | 未执行 | H2/E2 消融未做 | 算力不足，用户同意 | 不能做组件归因 | 局限节说明 |\n")
        self.refingerprint()
        self.assertIn("H2 未执行", self.cli("gate", "--offline"))

    def test_paper_results_must_come_from_findings(self):
        self.prepare()
        self.results()
        self.reviewed()
        (self.task / "findings.md").write_text("| F1 | 探索性 | 发现 | figures/none.png | 探索性 | 完成 | 不确定 | 统计 | 其他 | 局限 |")
        self.refingerprint()
        self.gate_fails("图 figures/none.png 不存在", "正文结果 {{r:test.rate|.1%}} 不在 findings.md")

    # ------------------------------------------------ 数字例外与引用文件（场景 I、K）

    def test_scenario_i_number_exception_is_local(self):
        self.init()
        allow = self.task / "evidence/numbers-allow.jsonl"
        self.source.write_text("采用 95% 置信区间。准确率达到 95%。")
        allow.write_text('{"literal":"95%","source":"置信水平"}')
        self.assertIn("须用 line 或 context", self.cli("audit", expected=1))
        allow.write_text('{"literal":"95%","source":"置信水平","line":1}')
        self.assertEqual(self.cli("audit", expected=1).count("「95%」"), 2)
        allow.write_text('{"literal":"95%","source":"置信水平","context":"置信"}')
        self.assertEqual(self.cli("audit", expected=1).count("「95%」"), 2)
        allow.write_text('{"literal":"95%","source":"置信水平","context":"95% 置信区间"}')
        output = self.cli("audit", expected=1)
        self.assertEqual(output.count("「95%」"), 1)
        self.source.write_text("采用 95% 置信区间。")
        self.cli("audit")

    def test_scenario_k_referenced_files_exist(self):
        self.prepare()
        self.results()
        self.reviewed()
        self.source.write_text(self.source.read_text() + "\n\n![结果](../figures/missing.png)\n\n<img src=\"../paper/arch.png\">")
        self.refingerprint()
        self.gate_fails("正文引用的文件 ../figures/missing.png 不存在", "../paper/arch.png 不存在")
        (self.task / "paper/arch.png").write_bytes(b"diagram")
        self.source.write_text(self.source.read_text().replace("![结果](../figures/missing.png)", ""))
        self.refingerprint()
        self.assertIn("不在 figures/", self.cli("gate", "--offline"))
        self.assertEqual(research.referenced_files(r"\includegraphics[width=1\linewidth]{../figures/a} % \includegraphics{x}", "tex"),
                         ["../figures/a"])

    # ------------------------------------------------ 审稿报告的实质要求（场景 G、H、J）

    def test_scenario_g_review_cannot_be_blank(self):
        self.prepare()
        self.results()
        self.reviewed()
        report = self.report.read_text()
        self.report.write_text(re.sub(r"\| (G-0[3-6]) \| 核对 \| 通过 \| plan\.md 第 3 节 \|", r"| \1 | 核对 | 不适用 | 无 |", report))
        self.gate_fails("G-03：“不适用”须写具体理由")
        self.report.write_text(report.replace("| G-07 | 核对 | 通过 |", "| G-07 | 核对 | 不适用 |"))
        self.gate_fails("G-07：该项对所有论文和综述都适用")
        self.report.write_text(report.replace("| AI-01 | 重要 | 测试 | 不适用 | 测试任务未涉及该类设计 |", "| AI-01 | 重要 | 测试 | 不适用 | 无实验 |"))
        self.gate_fails("阻断项至少 8 个字")
        self.report.write_text(report.replace("| 结果 | 比率 | test.rate | 是 |", "| 结果 | 比率 | 同上 | 是 |"))
        self.gate_fails("主张—证据核对缺发现 F1 的证据 test.rate")

    def test_scenario_h_review_evidence_paths_exist(self):
        self.prepare()
        self.results()
        self.reviewed()
        self.report.write_text(self.report.read_text().replace("| 张三 | 论点 | sources/test.txt |", "| 张三 | 论点 | sources/不存在.pdf |"))
        self.gate_fails("审稿证据指向不存在的文件：sources/不存在.pdf")

    def test_scenario_j_core_citation_reviewed_per_use(self):
        self.prepare()
        self.results()
        self.source.write_text(self.source.read_text() + " 另见 [@张三]。")
        claim = json.loads(self.claims.read_text())
        self.claims.write_text("\n".join(json.dumps(dict(claim, core=True, use=use)) for use in (1, 2)) + "\n")
        self.reviewed()
        self.gate_fails("核心引用须逐次复核，第 3 节缺 use=2")
        row = "| 张三 | 因果论点 | sources/test.txt 第 2 段 | 是 | | 2 | | |\n"
        self.report.write_text(self.report.read_text().replace("## 4.", row + "## 4."))
        self.cli("gate", "--offline")

    # ------------------------------------------------ 省 token：摘录前后文、原文检索、合并提醒、审稿前检查

    def test_excerpt_shows_context_not_whole_source(self):
        self.prepare("review")
        body = "Intro paragraph. " * 200 + "Before the claim. fixture in this edition. After the claim. " + "Tail text. " * 200
        (self.task / "sources/test.txt").write_text(body)
        self.cli("source", "张三", "sources/test.txt", "--version", "长文", "--replace")
        output = self.cli("excerpt", "张三", "--chars", "40")
        self.assertIn("论文说法：测试论点", output)
        self.assertIn("Before the claim. 【fixture in this edition】. After the claim.", output)
        self.assertLess(len(output), 400)
        self.cli("excerpt", "张三", "--use", "2", expected=2)
        self.cli("excerpt", "未知键", expected=2)
        self.claims.write_text(self.claims.read_text().replace("fixture in this edition", "text that is not there at all"))
        self.assertIn("找不到这段摘录", self.cli("excerpt", "张三", expected=1))

    def test_search_locates_passages(self):
        self.prepare("review")
        (self.task / "sources/test.txt").write_text("Methods use ten seeds.\fResults: accuracy improves with ten seeds. Other text.")
        self.cli("source", "张三", "sources/test.txt", "--version", "分页", "--replace")
        output = self.cli("search", "张三", "ten seeds", "accuracy", "--chars", "30")
        self.assertIn("第 2 页", output)
        self.assertNotIn("第 1 页", output)
        self.assertIn("第 1 页", self.cli("search", "sources/test.txt", "Methods"))
        self.cli("search", "张三", "absent phrase", expected=1)
        self.assertEqual(self.cli("search", "张三", "seeds", "--limit", "1").count("-- 第"), 1)

    def test_reminders_are_grouped(self):
        self.prepare("review")
        bib, claims, cites = [], [], []
        for i in range(30):
            (self.task / f"sources/r{i}.txt").write_text(f"source sentence number {i} for testing")
            bib.append(f"@article{{r{i}, title={{T{i}}}, x-verified={{sources/r{i}.txt}}}}")
            claims.append(json.dumps(dict(key=f"r{i}", claim="c", support=f"source sentence number {i} for", where="摘要", read="abstract")))
            cites.append(f"[@r{i}]")
        (self.task / "refs.bib").write_text((self.task / "refs.bib").read_text() + "\n" + "\n".join(bib) + "\n@article{extra, title={E}}")
        self.claims.write_text(self.claims.read_text() + "\n".join(claims) + "\n")
        self.source.write_text(self.source.read_text() + " ".join(cites))
        for i in range(30):
            self.cli("source", f"r{i}", f"sources/r{i}.txt", "--version", "v")
        output = self.cli("gate", "--offline", "--draft")
        self.assertIn("只读过摘要，若支撑方法细节、具体数字或核心论点必须读全文（30 个）", output)
        self.assertIn("人工凭证，审稿须逐条复核（31 个）", output)
        self.assertIn("在 refs.bib 里但不在本次核验范围（1 个）：extra", output)
        self.assertLess(len(output.splitlines()), 25)

    def test_gate_draft_skips_review_report(self):
        self.prepare()
        self.results()
        output = self.cli("gate", "--offline", "--draft")
        self.assertIn("审稿前检查通过", output)
        self.assertNotIn("审稿报告结构与版本", output)
        self.gate_fails("缺 review/report.md")
        self.source.write_text(self.source.read_text() + " 准确率 95%。")
        self.cli("gate", "--offline", "--draft", expected=1)

    # ------------------------------------------------ 审稿检查表与重复项引用

    def test_checklist_and_overlap_reference(self):
        self.prepare()
        self.results()
        table = self.cli("checklist")
        self.assertIn("| G-11 |", table)
        self.assertIn("| AI-03 | 阻断 |", table)
        self.assertIn("（与 G-04 重复）", table)
        self.assertIn("| BD-14 |", table)
        self.reviewed()
        report = self.report.read_text()
        self.report.write_text(report.replace("| AI-03 | 重要 | 测试 | 不适用 | 测试任务未涉及该类设计 |", "| AI-03 | 重要 | 测试 | 通过 | 见 G-04 |"))
        self.cli("gate", "--offline")
        self.report.write_text(report.replace("| AI-03 | 重要 | 测试 | 不适用 | 测试任务未涉及该类设计 |", "| AI-03 | 重要 | 测试 | 通过 | 见 G-01 |"))
        self.gate_fails("AI-03：只有与其他项重复的检查可写“见 …”，本项只能引用 G-04")
        self.report.write_text(report.replace("| AI-01 | 重要 | 测试 | 不适用 | 测试任务未涉及该类设计 |", "| AI-01 | 重要 | 测试 | 通过 | 见 G-04 |"))
        self.gate_fails("AI-01：只有与其他项重复的检查可写“见 …”，本项须单独写证据")
        changed = report.replace("| G-04 | 核对 | 通过 | plan.md 第 3 节 |", "| G-04 | 核对 | 不适用 | 纯理论推导无统计量 |")
        self.report.write_text(changed.replace("| AI-03 | 重要 | 测试 | 不适用 | 测试任务未涉及该类设计 |", "| AI-03 | 重要 | 测试 | 通过 | 见 G-04 |"))
        self.gate_fails("AI-03：引用 G-04 时两项都须为“通过”")

    # ------------------------------------------------ 一条证据覆盖多次相同引用

    def test_use_list_covers_repeated_citations(self):
        self.prepare()
        self.results()
        self.source.write_text(self.source.read_text() + " 同上 [@张三]，再次 [@张三]。")
        claim = json.loads(self.claims.read_text())
        self.claims.write_text(json.dumps(dict(claim, use=[1, 2])) + "\n")
        self.assertIn("use=3", self.cli("cite", "--offline", expected=1))
        for bad in ([], [1, 1], [0], "1"):
            self.claims.write_text(json.dumps(dict(claim, use=bad)) + "\n")
            self.assertIn("序号列表", self.cli("cite", "--offline", expected=1))
        self.claims.write_text(json.dumps(dict(claim, use=[1, 2, 3], core=True)) + "\n")
        self.cli("cite", "--offline")
        self.reviewed()
        self.gate_fails("缺 use=2", "缺 use=3")
        row = "| 张三 | 同一论点 | sources/test.txt 第 1 段 | 是 | | 1,2、3 | | |\n"
        self.report.write_text(self.report.read_text().replace("## 4.", row + "## 4."))
        self.cli("gate", "--offline")
        self.assertEqual(research.use_text(dict(use=[1, 3])), "1,3")
        self.assertEqual(research.use_text(dict(use=2)), "2")

    # ------------------------------------------------ 验收漏洞修复

    def test_non_finite_values_cannot_render(self):
        self.prepare()
        self.results()
        script = self.write_script("nan.py", 'Path("results/test.json").write_text(json.dumps({"rate": float("nan")}))')
        self.run_script(script, "data/raw/input")
        self.assertIn("不是有限数值", self.cli("render", expected=1))

    def test_negative_finding_must_appear_in_paper(self):
        self.prepare()
        self.results()
        self.reviewed()
        script = self.write_script("other.py", 'Path("results/other.json").write_text(json.dumps({"gap": -0.02}))')
        self.run_script(script, "data/raw/input")
        findings = self.task / "findings.md"
        findings.write_text(FINDING + "\n| F2 | 探索性 | 子集上无提升 | other.gap | 探索性 | 完成 | 不支持 | 区间含零 | 样本少 | 不能推广 |")
        self.refingerprint()
        self.gate_fails("发现 F2（不支持）没有写进正文")
        self.source.write_text(self.source.read_text() + " 子集差值 {{r:other.gap|.2f}}。")
        self.assertNotIn("没有写进正文", self.cli("gate", "--offline", expected=1))

    def test_number_exception_context_must_be_unique(self):
        self.init()
        allow = self.task / "evidence/numbers-allow.jsonl"
        self.source.write_text("参数为 5。另一组参数为 5。")
        allow.write_text('{"literal":"5","context":"参数为 5","source":"预设"}')
        self.assertIn("出现 2 次", self.cli("audit", expected=1))
        allow.write_text('{"literal":"5","context":"5","source":"预设"}')
        self.assertIn("至少两个字", self.cli("audit", expected=1))
        allow.write_text('{"literal":"5","context":"参数为 5","source":"预设","line":1}')
        self.assertIn("第 1 行出现 2 次", self.cli("audit", expected=1))
        self.source.write_text("参数为 5。备选值取 5。")
        allow.write_text('{"literal":"5","context":"参数为 5","source":"预设"}\n{"literal":"5","context":"备选值取 5","source":"预设"}')
        self.cli("audit")

    def test_results_before_seal_are_exploratory(self):
        self.prepare()
        (self.task / "evidence/plan.sha256").unlink()
        self.results()
        self.cli("seal")
        self.reviewed()
        self.gate_fails("由计划锁定前的运行生成，只能算探索")
        self.assertIn("只改了修改时间", self.run_script("code/test.py", "data/raw/input", expected=1))
        self.cli("run", "--script", "code/test.py", "--inputs", "data/raw/input", "--outputs", "results/test.json",
                 "--", sys.executable, "code/test.py")
        self.refingerprint()
        self.cli("gate", "--offline")

    def test_review_evidence_needs_location(self):
        self.prepare()
        self.results()
        self.reviewed()
        report = self.report.read_text()
        self.report.write_text(report.replace("| G-01 | 核对 | 通过 | plan.md 第 3 节 |", "| G-01 | 核对 | 通过 | 已核对，没有问题 |"))
        self.gate_fails("G-01：“通过”须写具体证据位置")
        for location in ("第 2 节引言", "表 3", "results/test.json", "test.rate", "§4"):
            self.report.write_text(report.replace("| G-01 | 核对 | 通过 | plan.md 第 3 节 |", f"| G-01 | 核对 | 通过 | {location} |"))
            self.cli("gate", "--offline")

    # ------------------------------------------------ 实验清单与执行状态

    def test_experiment_plan_and_status(self):
        self.prepare()
        plan = self.plan.read_text()
        self.plan.write_text(plan.replace(PLAN_ROWS[7] + "\n", ""))
        self.assertIn("第 7 节实验清单至少需要一行", self.cli("seal", expected=2))
        self.plan.write_text(add_row(plan, 7, "| E2 | 消融 | H1 | ablation.json | 移除后区间不含零 |"))
        self.assertIn("预期产出写 results/ 或 figures/", self.cli("seal", expected=2))
        self.plan.write_text(add_row(plan, 7, "| E2 | 消融 | H1 | results/ablation.json | 移除后区间不含零 |"))
        self.cli("seal")
        self.results()
        self.reviewed()
        output = self.gate_fails("实验 E2：计划中的实验在 findings.md 没有结果")
        findings = self.task / "findings.md"
        script = self.write_script("ablation.py", 'Path("results/ablation.json").write_text(json.dumps({"gap": 0.01}))')
        self.run_script(script, "data/raw/input")
        findings.write_text(FINDING + "\n| F2 | E2 | 消融 | ablation.gap | H1 | 部分完成 | 不确定 | 只跑一个种子 | 随机波动 | 不能归因 |")
        self.source.write_text(self.source.read_text() + " 消融差值 {{r:ablation.gap|.2f}}。")
        self.report.write_text(self.report.read_text().replace("## 3.", "| 结果 | 消融 | ablation.gap | 是 | |\n\n## 3.", 1))
        self.refingerprint()
        output = self.cli("gate", "--offline")
        self.assertIn("F2 部分完成", output)
        self.assertIn("H1 判为支持，但实验 E2 未完成", output)
        findings.write_text(FINDING.replace("| 完成 |", "| 做完了 |"))
        self.refingerprint()
        self.gate_fails("执行状态只能是 完成 / 部分完成")
        findings.write_text(FINDING.replace("| E1 |", "| E9 |"))
        self.refingerprint()
        self.gate_fails("实验 E9 不在计划第 7 节")
        findings.write_text("| F1 | E1 | 发现 | test.rate | H1 | 支持 | 统计 | 局限 |")
        self.refingerprint()
        self.gate_fails("按 findings.md 模板的十列")

    def test_status_and_next(self):
        self.prepare()
        self.plan.write_text(add_row(self.plan.read_text(), 7, "| E2 | 消融 | H1 | results/ablation.json | 移除后区间不含零 |"))
        self.cli("seal")
        output = self.cli("status")
        self.assertIn("✓ 3 设计", output)
        self.assertIn("→ 4 执行", output)
        self.assertIn("✗ E1 主实验：缺 results/test.json", output)
        self.assertIn("下一步：阶段 4 执行，先读 references/stages/execute.md", output)
        self.results()
        log = self.task / "log.md"
        log.write_text(log.read_text() + "| 2026-12-16 | 未执行 | E2 消融未做 | 算力不足 | 不能归因 | 局限节说明 |\n")
        output = self.cli("status")
        self.assertIn("✓ E1 主实验", output)
        self.assertIn("– E2 消融：未执行", output)
        self.assertIn("最近日志", output)
        self.assertIn("→ 7 审稿", output)
        nxt = self.cli("next")
        self.assertTrue(nxt.startswith("下一步：阶段 7 审稿"))
        self.reviewed()
        self.assertIn("自动检查全部通过", self.cli("next"))
        self.plan.write_text(self.plan.read_text().replace("主分析：比较", "主分析：改了"))
        self.assertIn("下一步：阶段 3 设计", self.cli("next"))

    # ------------------------------------------------ 第二轮复测问题

    def test_experiment_results_must_come_from_its_outputs(self):
        self.prepare()
        self.plan.write_text(add_row(self.plan.read_text(), 7, "| E2 | 消融 | H1 | results/ablation.json | 移除后区间不含零 |"))
        self.cli("seal")
        self.results()
        self.reviewed()
        (self.task / "findings.md").write_text(FINDING + "\n| F2 | E2 | 消融 | test.rate | H1 | 完成 | 支持 | 统计 | 其他 | 局限 |")
        self.refingerprint()
        self.gate_fails("发现 F2：实验 E2 的结果须来自计划中的预期产出 results/ablation.json")

    def test_touched_old_result_is_not_reregistered(self):
        self.prepare()
        self.results()
        (self.task / "data/raw/input").write_text("0.9")
        script = self.write_script("touch.py", 'import os\nos.utime("results/test.json")\nPath("data/raw/input").read_text()')
        self.assertIn("没有生成或更新", self.run_script(script, "data/raw/input", expected=1))
        self.assertIn("输入", self.cli("prov", expected=1))
        self.cli("run", "--script", script, "--inputs", "data/raw/input", "--outputs", "results/test.json",
                 "--", sys.executable, script, expected=1)
        self.assertTrue(self.output.is_file())
        self.assertIn("输入", self.cli("prov", expected=1))
        script = self.write_script("same.py", 'Path("results/test.json").write_text(Path("results/test.json").read_text())')
        self.cli("run", "--script", script, "--outputs", "results/test.json", "--", sys.executable, script, expected=1)
        self.assertTrue(self.output.is_file())
        self.run_script("code/test.py", "data/raw/input")
        self.cli("prov")

    def test_log_must_explicitly_allow_reuse(self):
        self.prepare()
        self.results()
        self.plan.write_text(self.plan.read_text().replace("主分析：比较", "主分析：改进后的比较"))
        self.cli("seal")
        log = self.task / "log.md"
        base = log.read_text()
        log.write_text(base + "| 2026-12-16 | 决定 | results/test.json 已失效，禁止沿用 | 计划变了 | 需重跑 | 无 |\n")
        self.assertIn("计划版本与当前锁定版本不同", self.cli("prov", expected=1))
        log.write_text(base + "| 2026-12-16 | 沿用旧结果 | results/test.json | 只改了措辞，主分析不变 | 无 | 方法节说明 |\n")
        self.cli("prov")

    def test_hidden_placeholder_does_not_count(self):
        self.prepare()
        self.results()
        self.reviewed()
        script = self.write_script("other.py", 'Path("results/other.json").write_text(json.dumps({"gap": 0.02}))')
        self.run_script(script, "data/raw/input")
        (self.task / "findings.md").write_text(FINDING + "\n| F2 | 探索性 | 子集 | other.gap | 探索性 | 完成 | 不确定 | 区间 | 样本少 | 不能推广 |")
        text = self.source.read_text() + " 子集差值 {{r:other.gap|.2f}}。"
        self.source.write_text(text.replace(" Rate {{r:test.rate|.1%}}.", " <!-- Rate {{r:test.rate|.1%}} -->"))
        self.refingerprint()
        self.gate_fails("发现 F1（支持）没有写进正文")
        self.source.write_text(text.replace(" Rate {{r:test.rate|.1%}}.", "\n```\nRate {{r:test.rate|.1%}}\n```\n"))
        self.gate_fails("发现 F1（支持）没有写进正文")
        self.source.write_text(text)
        self.assertNotIn("没有写进正文", self.cli("gate", "--offline", expected=1))
