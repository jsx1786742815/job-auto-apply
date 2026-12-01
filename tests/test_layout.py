import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


class LayoutTests(unittest.TestCase):
    def test_stale_entrypoints_are_not_in_scripts(self):
        self.assertFalse((SCRIPTS / "boss_auto_apply_cdp_v22_api.py").exists())
        self.assertFalse((SCRIPTS / "boss_auto_apply_cdp_v21_bak.py").exists())

    def test_skill_docs_do_not_reintroduce_cookie_login_checks(self):
        # 允许提及，但必须是"不要用"的警告语气，不能当作建议
        for relative in ("SKILL.md", "README.md", "AGENTS.md"):
            text = (ROOT / relative).read_text(encoding="utf-8")
            if "document.cookie" in text:
                self.assertIn("不要用", text,
                              f"{relative} 提到 document.cookie 时必须明确写『不要用』")
            self.assertNotIn("geek_zp_token", text)

    def test_troubleshooting_does_not_recommend_force_killing_chrome(self):
        guide = (ROOT / "references" / "cdp_troubleshooting.md").read_text(
            encoding="utf-8"
        )

        self.assertNotIn("taskkill", guide.lower())
        self.assertNotIn("Stop-Process -Name chrome -Force", guide)

    def test_config_json_is_valid_and_complete(self):
        """通用版核心：config.json 必须存在，且关键字段齐全。"""
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        for section in ("search", "salary", "score", "outsource", "run"):
            self.assertIn(section, cfg, f"config.json 缺少 {section} 段")
        self.assertTrue(cfg["search"]["keywords"], "search.keywords 不能为空")
        self.assertIn("strong", cfg["score"])
        self.assertIn("score_threshold", cfg["run"])
        self.assertIn("max_apply_per_run", cfg["run"])

    def test_score_tables_are_industry_swappable(self):
        """评分词表必须能从配置读取（换行业不改代码）。"""
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        code = (SCRIPTS / "boss_auto_apply_cdp.py").read_text(encoding="utf-8")
        self.assertIn("CFG['score']", code, "score_job 应读取 CFG['score']")
        self.assertIn("CFG['search']", code, "keywords/city 应读取 CFG['search']")
        self.assertIn("CFG.get('outsource')", code, "外包规则应读取 CFG")
        self.assertTrue(cfg["score"]["strong"], "score.strong 不能为空")

    def test_no_personal_absolute_paths(self):
        """分享版不能残留原机器的绝对路径。"""
        targets = list(SCRIPTS.glob("*.py")) + list((ROOT / "tools").glob("*.py"))
        for py in targets:
            text = py.read_text(encoding="utf-8")
            self.assertNotIn(r"C:\Users\17867", text, f"{py.name} 含本机绝对路径")


if __name__ == "__main__":
    unittest.main()
