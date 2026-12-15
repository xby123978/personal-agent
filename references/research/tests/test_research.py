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
        subprocess.run([sys.executable, "code/test.py"], cwd=self.task, check=True)
        self.cli("stamp", "results/test.json", "--script", "code/test.py", "--inputs", "data/raw/input", "--command", "python3 code/test.py")
        (self.task / "findings.md").write_text("| F | 发现 | test.rate | 假设 | 支持 | 统计 | 局限 |")
        line = " Rate {{r:test.rate|.1%}}."
        text = self.source.read_text()
        self.source.write_text(text + line if self.source.suffix == ".md" else text.replace(r"\end{document}", line + r"\end{document}"))

    def reviewed(self):
        text = (research.SKILL / "templates/review-report.md").read_text()
        for name, value in {"指纹": research.fingerprint(self.task), "领域包": "ai,ms,bigdata", "日期": "2026-12-15",
                            "审稿人": "测试用审稿记录", "结论": "通过"}.items():
            text = re.sub(rf"^{name}：.*", f"{name}：{value}", text, flags=re.M)
        general = [f"| G-{number:02} | 核对 | 通过 | 测试材料 | |" for number in range(1, 12)]
        domains = [f"| {prefix}-{number:02} | 重要 | 测试 | 不适用 | 样例理由 | |" for prefix, count in
                   [("AI", 16), ("MS", 16), ("BD", 14)] for number in range(1, count + 1)]
        for section, items in [(3, ["| 正文 | 论点 | 张三 | 是 | |"]), (4, ["| 张三 | 论点 | sources/test.txt | 是 | |"]),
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
        (self.task / "evidence/numbers-allow.jsonl").write_text('{"literal":"5","source":"parameter"}')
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
        self.assertEqual(self.cli("audit").count("[提醒]"), 5)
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
