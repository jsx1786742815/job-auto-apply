import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))


import start_cdp_v2


class StartCdpTests(unittest.TestCase):
    def test_default_args_do_not_request_restart(self):
        args = start_cdp_v2.parse_args([])

        self.assertFalse(args.restart)

    def test_restart_requires_explicit_flag(self):
        args = start_cdp_v2.parse_args(["--restart"])

        self.assertTrue(args.restart)

    def test_chrome_command_targets_isolated_profile_and_boss_page(self):
        cmd = start_cdp_v2.build_chrome_command(
            chrome="chrome.exe",
            user_data=r"C:\Temp\UserData-CDP",
            port=9223,
            start_url="https://www.zhipin.com/web/geek/jobs",
        )

        self.assertIn("--remote-debugging-port=9223", cmd)
        self.assertIn(r"--user-data-dir=C:\Temp\UserData-CDP", cmd)
        self.assertEqual("https://www.zhipin.com/web/geek/jobs", cmd[-1])

    def test_pid_output_parser_ignores_noise(self):
        pids = start_cdp_v2.parse_pid_output("123\n\nnot-a-pid\n456\n")

        self.assertEqual([123, 456], pids)

    def test_start_script_does_not_use_taskkill(self):
        source = (SCRIPTS / "start_cdp_v2.py").read_text(encoding="utf-8").lower()

        self.assertNotIn("taskkill", source)

    def test_user_data_path_per_platform(self):
        """三个平台的 profile 路径应落在各自标准位置。"""
        orig = (start_cdp_v2.IS_WIN, start_cdp_v2.IS_MAC)
        try:
            start_cdp_v2.IS_WIN, start_cdp_v2.IS_MAC = True, False
            win = start_cdp_v2._default_user_data()
            self.assertIn("UserData-CDP", win)
            self.assertNotIn(".config", win)

            start_cdp_v2.IS_WIN, start_cdp_v2.IS_MAC = False, True
            mac = start_cdp_v2._default_user_data()
            self.assertIn("Application Support/Google/Chrome", mac)
            self.assertTrue(mac.endswith("UserData-CDP"))

            start_cdp_v2.IS_WIN, start_cdp_v2.IS_MAC = False, False
            lin = start_cdp_v2._default_user_data()
            self.assertIn("google-chrome", lin)
        finally:
            start_cdp_v2.IS_WIN, start_cdp_v2.IS_MAC = orig

    def test_chrome_candidates_cover_all_platforms(self):
        """三个平台的 Chrome 探测路径都要有，并保留 PATH 兜底。"""
        source = (SCRIPTS / "start_cdp_v2.py").read_text(encoding="utf-8")
        self.assertIn("chrome.exe", source)           # Windows
        self.assertIn("Google Chrome.app", source)    # macOS
        self.assertIn("google-chrome", source)        # Linux
        self.assertIn("shutil.which", source)         # PATH 兜底

    def test_non_windows_process_detection_uses_ps(self):
        """非 Windows 平台不能依赖 PowerShell。"""
        source = (SCRIPTS / "start_cdp_v2.py").read_text(encoding="utf-8")
        self.assertIn('"ps", "-axo"', source)
        self.assertIn('"kill", "-9"', source)

    def test_start_url_comes_from_config(self):
        """起始搜索页不能硬编码，必须从 config.json 读取。"""
        src = (SCRIPTS / "start_cdp_v2.py").read_text(encoding="utf-8")
        self.assertIn("_load_search_params", src)
        self.assertNotIn('build_search_url("数据开发", "101010100")', src)


if __name__ == "__main__":
    unittest.main()
