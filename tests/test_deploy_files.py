"""T5 部署檔案測試：單元範本欄位、README 文字，以及用假的 git/npm/sudo/systemctl/uv
實際執行 install.sh、uninstall.sh 的行為測試（不連網、不用真的 sudo）。"""
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UNIT = (ROOT / "deploy" / "mini-ai-nas.service.in").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")

FAKE_BASH = "#!/bin/bash\n"
FAKES = {
    # 只記錄參數；sudo 對 rm/install 真的執行（路徑都在暫存目錄），其他只記錄。
    "sudo": FAKE_BASH + 'echo "sudo $*" >> "$FAKE_LOG"\n'
            'case "$1" in rm|install) exec "$@";; esac\nexit 0\n',
    "systemctl": FAKE_BASH + 'echo "systemctl $*" >> "$FAKE_LOG"\nexit 0\n',
    "node": FAKE_BASH + "exit 0\n",
    "git": FAKE_BASH + 'echo "git $*" >> "$FAKE_LOG"\n'
           'case "$*" in *archive*) tar -c -C "$FAKE_ARCHIVE_SRC" . ;; esac\nexit 0\n',
    "npm": FAKE_BASH + 'echo "npm $*" >> "$FAKE_LOG"\n'
           'if [ "$1" = ci ] && [ -n "${FAKE_NPM_CI_FAIL:-}" ]; then exit 1; fi\n'
           'if [ "$1" = ci ]; then mkdir -p node_modules/pkg; fi\n'
           'if [ "$1" = run ] && [ -z "${FAKE_NO_DIST:-}" ]; then\n'
           '  mkdir -p dist/assets; echo \'<div id="root"></div>\' > dist/index.html\n'
           '  echo "x" > dist/assets/app.js\n'
           '  if [ -n "${FAKE_NO_INDEX:-}" ]; then rm dist/index.html; fi\n'
           '  if [ -n "${FAKE_NO_JS:-}" ]; then rm dist/assets/app.js; fi\nfi\nexit 0\n',
    "id": FAKE_BASH + 'if [ "$1" = -u ] && [ -n "${FAKE_ROOT:-}" ]; then echo 0; exit 0; fi\n'
          'exec /usr/bin/id "$@"\n',
}

# uv venv <dir> 會建立假的 <dir>/bin/python，它記錄參數和 fetch_model 會讀的環境變數。
FAKES["uv"] = FAKE_BASH + r"""echo "uv $*" >> "$FAKE_LOG"
if [ "$1" = venv ]; then
  mkdir -p "$2/bin"
  cat > "$2/bin/python" <<'PY'
#!/bin/bash
echo "python $*" >> "$FAKE_LOG"
echo "env NAS_DATA_DIR=${NAS_DATA_DIR-unset} NAS_MODEL_DIR=${NAS_MODEL_DIR-unset}" >> "$FAKE_LOG"
exit 0
PY
  chmod +x "$2/bin/python"
fi
exit 0
"""
FAKES["id"] = FAKE_BASH + r"""if [ "$1" = -u ] && [ -n "${FAKE_ROOT:-}" ]; then echo 0; exit 0; fi
if [ "$1" = -un ] && [ -n "${FAKE_USER:-}" ]; then echo "$FAKE_USER"; exit 0; fi
if [ "$1" = -gn ] && [ -n "${FAKE_USER:-}" ]; then echo "${FAKE_USER}grp"; exit 0; fi
exec /usr/bin/id "$@"
"""


class DeployHarness(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        for name, body in FAKES.items():
            f = self.bin / name
            f.write_text(body, encoding="utf-8", newline="\n")
            f.chmod(f.stat().st_mode | stat.S_IEXEC)
        self.src = self.tmp / "archive"
        (self.src / "web").mkdir(parents=True)
        (self.src / "web" / "package.json").write_text("{}")
        (self.src / "nas").mkdir()
        (self.src / "nas" / "x.py").write_text("v = 'new'\n")
        self.log = self.tmp / "log.txt"
        self.log.write_text("")
        self.unit = self.tmp / "mini-ai-nas.service"
        self.default_root = self.home / ".local" / "lib" / "mini-ai-nas"

    def run_script(self, script, args=(), stdin="", **extra_env):
        env = {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "HOME": str(self.home),
            "FAKE_LOG": str(self.log),
            "FAKE_ARCHIVE_SRC": str(self.src),
            "NAS_UNIT_DST": str(self.unit),
        }
        env.update(extra_env)
        return subprocess.run(
            ["bash", str(ROOT / "scripts" / script), *args],
            input=stdin, capture_output=True, text=True, env=env, cwd=self.tmp,
        )

    def calls(self):
        return self.log.read_text().splitlines()

    def mark_old_app(self, root):
        (root / "app").mkdir(parents=True)
        (root / "app" / "marker").write_text("old")


class InstallTest(DeployHarness):
    def test_custom_root_deploys_without_systemd_or_config(self):
        root = self.tmp / "custom"
        # 就算單元檔存在，自訂根目錄也不能重啟服務
        self.unit.write_text("x")
        r = self.run_script("install.sh", ["--deploy-only"], "y\ny\ny\n",
                            NAS_APP_ROOT=str(root))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertTrue((root / "app" / "web" / "dist" / "index.html").is_file())
        self.assertFalse((root / "app" / "web" / "node_modules").exists())
        self.assertFalse((root / "app.new").exists())
        self.assertFalse(any(c.startswith(("sudo", "systemctl")) for c in self.calls()))
        self.assertFalse((self.home / ".config" / "mini-ai-nas" / "config.env").exists())
        self.assertIn(str(root), r.stdout)

    def test_missing_dist_fails_and_keeps_old_app(self):
        root = self.tmp / "custom"
        self.mark_old_app(root)
        r = self.run_script("install.sh", ["--deploy-only"], "y\n",
                            NAS_APP_ROOT=str(root), FAKE_NO_DIST="1")
        self.assertNotEqual(r.returncode, 0)
        self.assertTrue((root / "app" / "marker").is_file())
        self.assertFalse((root / "app.new").exists())

    def test_missing_index_html_alone_fails(self):
        root = self.tmp / "custom"
        self.mark_old_app(root)
        r = self.run_script("install.sh", ["--deploy-only"], "y\n",
                            NAS_APP_ROOT=str(root), FAKE_NO_INDEX="1")
        self.assertNotEqual(r.returncode, 0)
        self.assertTrue((root / "app" / "marker").is_file())
        self.assertFalse((root / "app.new").exists())

    def test_missing_js_assets_fails(self):
        root = self.tmp / "custom"
        self.mark_old_app(root)
        r = self.run_script("install.sh", ["--deploy-only"], "y\n",
                            NAS_APP_ROOT=str(root), FAKE_NO_JS="1")
        self.assertNotEqual(r.returncode, 0)
        self.assertTrue((root / "app" / "marker").is_file())
        self.assertFalse((root / "app.new").exists())

    def test_custom_root_full_install_only_deploys(self):
        root = self.tmp / "custom"
        self.unit.write_text("x")
        r = self.run_script("install.sh", [], "y\n" * 8, NAS_APP_ROOT=str(root))
        self.assertTrue((root / "app" / "web" / "dist" / "index.html").is_file(), r.stdout + r.stderr)
        self.assertFalse(any(c.startswith(("sudo", "systemctl", "uv")) for c in self.calls()))
        self.assertFalse((self.home / ".config" / "mini-ai-nas" / "config.env").exists())

    def full_run(self, stdin, **env):
        env.setdefault("FAKE_USER", "tester")
        return self.run_script("install.sh", [], stdin, **env)

    def test_full_install_all_yes(self):
        r = self.full_run("y\n" * 12)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        calls = self.calls()
        joined = "\n".join(calls)
        data = self.home / ".local" / "share" / "mini-ai-nas"
        model = data / "models" / "chinese-clip-vit-base-patch16"
        # 單元檔：User= 是目前使用者，不是 root
        unit = self.unit.read_text()
        self.assertIn("\nUser=tester\n", unit)
        self.assertNotIn("User=root", unit)
        self.assertIn("\nGroup=testergrp\n", unit)
        self.assertNotIn("@", unit)
        self.assertIn(f"ExecStart={self.default_root}/venv/bin/python -m nas", unit)
        self.assertIn(f"WorkingDirectory={self.default_root}/app", unit)
        # 範例圖庫：先 --plan 再 --yes，旗標名稱正確
        sample = [c for c in calls if c.startswith("python scripts/fetch_sample_photos.py")]
        meta = data / "openimages-meta"
        flags = (f"--photo-dir {self.home}/nas/photos --demo-dir {self.home}/nas/demo-photos "
                 f"--credits {self.home}/nas/credits.csv --meta-dir {meta}")
        self.assertEqual(sample, [
            f"python scripts/fetch_sample_photos.py --plan {flags}",
            f"python scripts/fetch_sample_photos.py --yes {flags}",
        ])
        # fetch_model：沒有參數，環境變數正確
        idx = calls.index("python -m nas.tools.fetch_model")
        self.assertEqual(calls[idx + 1], f"env NAS_DATA_DIR={data} NAS_MODEL_DIR={model}")
        self.assertEqual(sum(c.startswith("python -m nas.tools.fetch_model") for c in calls), 1)
        # 順序：模型在圖庫之前，圖庫在服務之前
        self.assertLess(idx, calls.index(sample[0]))
        # config.env 內容
        cfg = (self.home / ".config" / "mini-ai-nas" / "config.env").read_text().splitlines()
        self.assertEqual(sorted(cfg), sorted([
            f"NAS_PHOTO_DIR={self.home}/nas/photos",
            f"NAS_DATA_DIR={data}",
            f"NAS_CREDITS_FILE={self.home}/nas/credits.csv",
            f"NAS_MODEL_DIR={model}",
            "NAS_PORT=18650",
            "NAS_DEVICE=auto",
        ]))
        # systemd
        self.assertIn("sudo systemctl daemon-reload", joined)
        self.assertIn("sudo systemctl enable --now mini-ai-nas", joined)
        self.assertLess(calls.index("sudo systemctl daemon-reload"),
                        calls.index("sudo systemctl enable --now mini-ai-nas"))
        # 部署
        self.assertTrue((self.default_root / "app" / "web" / "dist" / "index.html").is_file())

    def test_full_install_service_step_declined_never_calls_sudo(self):
        # venv、套件、模型、圖庫計畫、圖庫下載、部署、config 都 y，服務 n
        r = self.full_run("y\n" * 7 + "n\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(any(c.startswith(("sudo", "systemctl")) for c in self.calls()))
        self.assertFalse(self.unit.exists())
        self.assertTrue((self.home / ".config" / "mini-ai-nas" / "config.env").is_file())
        self.assertTrue((self.default_root / "app" / "web" / "dist" / "index.html").is_file())

    def test_existing_config_env_not_overwritten(self):
        cfgdir = self.home / ".config" / "mini-ai-nas"
        cfgdir.mkdir(parents=True)
        (cfgdir / "config.env").write_text("NAS_PORT=9999\n")
        r = self.full_run("y\n" * 12)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((cfgdir / "config.env").read_text(), "NAS_PORT=9999\n")

    def test_trailing_slash_default_root_is_still_default(self):
        self.unit.write_text("x")
        r = self.run_script("install.sh", ["--deploy-only"], "y\ny\n",
                            NAS_APP_ROOT=str(self.default_root) + "/")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("systemctl restart mini-ai-nas", " ".join(self.calls()))

    def test_trailing_slash_custom_root_still_custom(self):
        self.unit.write_text("x")
        root = self.tmp / "custom"
        r = self.run_script("install.sh", ["--deploy-only"], "y\ny\n",
                            NAS_APP_ROOT=str(root) + "/")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue((root / "app" / "web" / "dist" / "index.html").is_file())
        self.assertFalse(any(c.startswith(("sudo", "systemctl")) for c in self.calls()))

    def test_npm_ci_failure_fails_and_keeps_old_app(self):
        root = self.tmp / "custom"
        self.mark_old_app(root)
        r = self.run_script("install.sh", ["--deploy-only"], "y\n",
                            NAS_APP_ROOT=str(root), FAKE_NPM_CI_FAIL="1")
        self.assertNotEqual(r.returncode, 0)
        self.assertTrue((root / "app" / "marker").is_file())
        self.assertFalse((root / "app.new").exists())
        self.assertFalse(any(c.startswith("npm run") for c in self.calls()))

    def test_default_root_with_unit_asks_and_restarts(self):
        self.unit.write_text("x")
        r = self.run_script("install.sh", ["--deploy-only"], "y\ny\n")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertTrue((self.default_root / "app" / "web" / "dist" / "index.html").is_file())
        self.assertIn("systemctl restart mini-ai-nas", " ".join(self.calls()))

    def test_default_root_restart_declined(self):
        self.unit.write_text("x")
        r = self.run_script("install.sh", ["--deploy-only"], "y\nn\n")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertNotIn("restart", " ".join(self.calls()))

    def test_default_root_without_unit_does_not_restart(self):
        r = self.run_script("install.sh", ["--deploy-only"], "y\ny\n")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertFalse(any(c.startswith(("sudo", "systemctl")) for c in self.calls()))

    def test_refuses_root(self):
        r = self.run_script("install.sh", ["--deploy-only"], "y\n", FAKE_ROOT="1")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("root", r.stderr)
        self.assertFalse(self.default_root.exists())
        self.assertEqual(self.calls(), [])

    def test_no_input_defaults_to_no(self):
        root = self.tmp / "custom"
        r = self.run_script("install.sh", ["--deploy-only"], "", NAS_APP_ROOT=str(root))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertFalse((root / "app").exists())
        self.assertEqual(self.calls(), [])

    def test_blank_enter_defaults_to_no(self):
        root = self.tmp / "custom"
        r = self.run_script("install.sh", ["--deploy-only"], "\n\n\n", NAS_APP_ROOT=str(root))
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertFalse((root / "app").exists())

    def test_unknown_argument_rejected(self):
        r = self.run_script("install.sh", ["--bogus"], "")
        self.assertNotEqual(r.returncode, 0)


class UninstallTest(DeployHarness):
    def populate(self):
        self.unit.write_text("x")
        paths = [
            self.default_root / "app",
            self.home / ".local" / "share" / "mini-ai-nas",
            self.home / ".config" / "mini-ai-nas",
            self.home / "nas" / "photos",
            self.home / "nas" / "demo-photos",
        ]
        for p in paths:
            p.mkdir(parents=True)
        (self.home / ".config" / "mini-ai-nas" / "config.env").write_text("A=1")
        (self.home / "nas" / "credits.csv").write_text("a")
        return paths

    def test_yes_removes_service_and_config(self):
        paths = self.populate()
        # 服務、程式、狀態、設定都 y；三項使用者資料都 n
        r = self.run_script("uninstall.sh", [], "y\ny\ny\ny\nn\nn\nn\n")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        joined = " ".join(self.calls())
        self.assertIn("disable --now mini-ai-nas", joined)
        self.assertIn("daemon-reload", joined)
        self.assertIn("reset-failed mini-ai-nas", joined)
        self.assertFalse(self.unit.exists())
        self.assertFalse((self.home / ".config" / "mini-ai-nas").exists())
        self.assertFalse(paths[0].exists())
        self.assertFalse(paths[1].exists())
        # 使用者資料保留
        self.assertTrue((self.home / "nas" / "photos").exists())
        self.assertTrue((self.home / "nas" / "demo-photos").exists())
        self.assertTrue((self.home / "nas" / "credits.csv").exists())

    def test_enter_deletes_nothing(self):
        paths = self.populate()
        r = self.run_script("uninstall.sh", [], "\n" * 10)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertTrue(self.unit.exists())
        for p in paths:
            self.assertTrue(p.exists(), p)
        self.assertTrue((self.home / "nas" / "credits.csv").exists())
        self.assertFalse(any(c.startswith("sudo") for c in self.calls()))

    def test_no_input_deletes_nothing(self):
        paths = self.populate()
        r = self.run_script("uninstall.sh", [], "")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertTrue(self.unit.exists())
        for p in paths:
            self.assertTrue(p.exists(), p)

    def test_user_data_removed_only_when_asked(self):
        self.populate()
        r = self.run_script("uninstall.sh", [], "n\nn\nn\nn\ny\nn\nn\n")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertFalse((self.home / "nas" / "photos").exists())
        self.assertTrue((self.home / "nas" / "demo-photos").exists())
        self.assertTrue((self.home / "nas" / "credits.csv").exists())


class UnitTemplateTest(unittest.TestCase):
    def test_runs_as_non_root_user(self):
        self.assertRegex(UNIT, r"(?m)^User=@USER@$")

    def test_blocks_outbound_network(self):
        self.assertRegex(UNIT, r"(?m)^IPAddressDeny=any$")
        self.assertRegex(UNIT, r"(?m)^IPAddressAllow=localhost$")

    def test_offline_environment(self):
        self.assertIn("HF_HUB_OFFLINE=1", UNIT)
        self.assertIn("TRANSFORMERS_OFFLINE=1", UNIT)

    def test_hardening(self):
        self.assertRegex(UNIT, r"(?m)^ProtectSystem=full$")
        self.assertRegex(UNIT, r"(?m)^NoNewPrivileges=yes$")

    def test_no_private_devices(self):
        self.assertNotIn("PrivateDevices", UNIT)

    def test_no_non_local_bind(self):
        self.assertNotIn("0.0.0.0", UNIT + README)

    def test_restart_limits(self):
        self.assertIn("Restart=on-failure", UNIT)
        self.assertIn("RestartSec=15", UNIT)

    def test_placeholders_substituted_by_install(self):
        install = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
        for ph in ("@USER@", "@GROUP@", "@HOME@", "@DATA@", "@APP@", "@VENV@"):
            self.assertIn(ph, UNIT)
            self.assertIn(ph, install)


class ScriptSyntaxTest(unittest.TestCase):
    def test_bash_syntax(self):
        for name in ("install.sh", "uninstall.sh"):
            r = subprocess.run(["bash", "-n", str(ROOT / "scripts" / name)],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)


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

    def test_measured_numbers_filled_in(self):
        self.assertNotIn("實測後填入", README)
        section = README.split("## 實測數字")[1].split("\n## ")[0]
        for row in ("從零建索引 300 張（GPU）", "從零建索引 300 張（CPU", "搜尋延遲"):
            line = next(l for l in section.splitlines() if l.startswith("| " + row))
            self.assertRegex(line.split("|")[2], r"\d")


if __name__ == "__main__":
    unittest.main()
