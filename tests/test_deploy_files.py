import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UNIT = (ROOT / "deploy" / "mini-ai-nas.service.in").read_text(encoding="utf-8")
INSTALL = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
UNINSTALL = (ROOT / "scripts" / "uninstall.sh").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")


class UnitTemplateTest(unittest.TestCase):
    def test_runs_as_non_root_user(self):
        self.assertRegex(UNIT, r"(?m)^User=@USER@$")

    def test_blocks_outbound_network(self):
        self.assertRegex(UNIT, r"(?m)^IPAddressDeny=any$")
        self.assertRegex(UNIT, r"(?m)^IPAddressAllow=localhost$")

    def test_offline_environment(self):
        self.assertIn("HF_HUB_OFFLINE=1", UNIT)
        self.assertIn("TRANSFORMERS_OFFLINE=1", UNIT)

    def test_no_private_devices(self):
        self.assertNotIn("PrivateDevices", UNIT)

    def test_no_non_local_bind(self):
        self.assertNotIn("0.0.0.0", UNIT + INSTALL + README)

    def test_restart_limits(self):
        self.assertIn("Restart=on-failure", UNIT)
        self.assertIn("RestartSec=15", UNIT)


class ScriptTest(unittest.TestCase):
    def test_bash_syntax(self):
        for name in ("install.sh", "uninstall.sh"):
            r = subprocess.run(["bash", "-n", str(ROOT / "scripts" / name)],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_install_deploy_checks_dist(self):
        self.assertIn("web/dist/index.html", INSTALL)
        self.assertIn("NAS_APP_ROOT", INSTALL)
        self.assertIn("--deploy-only", INSTALL)
        self.assertIn("git -C \"$REPO\" archive HEAD", INSTALL)

    def test_install_asks_before_every_step(self):
        steps = re.findall(r"(?m)^step_\w+\(\)", INSTALL)
        self.assertGreaterEqual(len(steps), 7)
        self.assertGreaterEqual(len(re.findall(r"\bask \"", INSTALL)), len(steps))

    def test_install_skips_systemd_for_custom_root(self):
        self.assertIn('"$NAS_APP_ROOT" != "$DEFAULT_ROOT"', INSTALL)

    def test_uninstall_cleans_unit_and_config(self):
        self.assertIn("daemon-reload", UNINSTALL)
        self.assertIn("reset-failed", UNINSTALL)
        self.assertIn(".config/mini-ai-nas", UNINSTALL)
        self.assertIn("/etc/systemd/system/mini-ai-nas.service", UNINSTALL)

    def test_uninstall_user_data_default_no(self):
        for p in ("nas/photos", "nas/demo-photos", "nas/credits.csv"):
            self.assertIn(p, UNINSTALL)
        self.assertRegex(UNINSTALL, r'\[使用者資料\][^\n]*" n; then')


class ReadmeTest(unittest.TestCase):
    def test_wsl_window_notice(self):
        self.assertIn("保持一個 WSL 視窗開著", README)
        self.assertIn("20 秒", README)

    def test_model_license_is_honest(self):
        self.assertIn("HF 模型卡未標授權，依官方 GitHub repo 推定為 MIT", README)

    def test_cc_by_attribution(self):
        self.assertIn("CC BY 2.0", README)

    def test_dev_section_copies_check_verify_command(self):
        verify = (ROOT / "scripts" / "verify.sh").read_text(encoding="utf-8")
        cmd = next(l[1:].strip() for l in verify.splitlines()
                   if "check-verify.sh" in l and "wsl.exe" in l)
        self.assertIn(cmd, README)

    def test_placeholders_marked(self):
        self.assertIn("T6 實測後填入", README)


if __name__ == "__main__":
    unittest.main()
