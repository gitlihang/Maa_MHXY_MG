"""在临时目录运行两套桌面打包脚本，无需下载框架或 OCR 模型。"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from tools.ci.mirror_release import desktop_packages, verify_package


ROOT = Path(__file__).resolve().parents[2]
VERSION = "v4.0.9-beta.1"


class MirrorPackagingTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "tools").mkdir()
        for script in (ROOT / "tools").glob("*.py"):
            shutil.copy2(script, self.root / "tools")
        for name in ("interface.json", "README.md", "CONTACT", "LICENSE", "requirements.txt"):
            shutil.copy2(ROOT / name, self.root)
        for name in (
            "deps/bin/plugins", "deps/share/MaaAgentBinary", "MaaCommonAssets/OCR/ppocr_v6/small",
            "resource", "tasks", "docs", "agent",
        ):
            (self.root / name).mkdir(parents=True)

    def build(self, script, *args, **settings):
        env = os.environ.copy()
        for key in ("MIRROR_RID_MFAA", "MIRROR_RID_MXU"):
            env.pop(key, None)
        result = subprocess.run(
            [sys.executable, "-X", "utf8", f"tools/{script}", VERSION, *args],
            cwd=self.root, env={**env, **settings}, capture_output=True, encoding="utf-8",
        )
        # Android 仍会读取同一份源配置。
        self.assertEqual(
            (self.root / "interface.json").read_bytes(), (ROOT / "interface.json").read_bytes()
        )
        return result

    def check_packages(self, mfaa, mxu, **settings):
        for script, args, output, rid in (
            ("install.py", ["win-x64"], "install", mfaa),
            ("install_mxu.py", [], "install-mxu", mxu),
        ):
            with self.subTest(script=script):
                result = self.build(script, *args, **settings)
                self.assertEqual(result.returncode, 0, result.stderr)
                path = self.root / output / "interface.json"
                config = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(config["version"], VERSION)
                if rid:
                    self.assertEqual(config["mirrorchyan_rid"], rid)
                    self.assertIs(config["mirrorchyan_multiplatform"], True)
                else:
                    self.assertNotIn("mirrorchyan_rid", config)
                    self.assertNotIn("mirrorchyan_multiplatform", config)

    def test_mxu_does_not_inherit_mfaa_rid(self):
        self.check_packages("Maa_MHXY_MG", None)

    def test_only_mxu_configured(self):
        self.check_packages("Maa_MHXY_MG", "CustomMXU", MIRROR_RID_MXU="CustomMXU")

    def test_distinct_rids(self):
        self.check_packages(
            "CustomMFAA", "CustomMXU", MIRROR_RID_MFAA="CustomMFAA", MIRROR_RID_MXU="CustomMXU"
        )

    def test_reject_current_and_historical_mfaa_rids(self):
        for mxu in ("CustomMFAA", " custommfaa ", "Maa_MHXY_MG"):
            with self.subTest(mxu=mxu):
                result = self.build(
                    "install_mxu.py", MIRROR_RID_MFAA="CustomMFAA", MIRROR_RID_MXU=mxu
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("RID", (result.stdout + result.stderr).upper())


class MirrorUploadTest(unittest.TestCase):
    def test_plan_uses_only_this_tag_and_enabled_uis(self):
        mfaa = f"Maa_MHXY_MG-win-x86_64-{VERSION}-MFAA.zip"
        mxu = f"Maa_MHXY_MG-win-x86_64-{VERSION}-MXU.zip"
        filenames = [mfaa, mxu, mxu + ".sha256", mxu.replace(VERSION, "v4.0.8")]
        release = dict(tagName=VERSION, isDraft=False, assets=[dict(name=f) for f in filenames])
        with patch.dict(os.environ, MIRROR_RID_MFAA="", MIRROR_RID_MXU=""):
            self.assertEqual([p["filename"] for p in desktop_packages(release)], [mfaa])
            os.environ["MIRROR_RID_MXU"] = "CustomMXU"
            self.assertEqual(
                {p["filename"]: p["rid"] for p in desktop_packages(release)},
                {mfaa: "Maa_MHXY_MG", mxu: "CustomMXU"},
            )
            os.environ["MIRROR_RID_MXU"] = "Maa_MHXY_MG"
            with self.assertRaises(ValueError):
                desktop_packages(release)

    def test_verify_zip_and_tar_before_upload(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / "interface.json"
            config.write_text(json.dumps(dict(version=VERSION, mirrorchyan_rid="MXU1")))
            windows = root / f"Maa_MHXY_MG-win-x86_64-{VERSION}-MXU.zip"
            with zipfile.ZipFile(windows, "w") as archive:
                archive.write(config, "interface.json")
                archive.writestr("maafw/lib.dll", b"")
            linux = root / f"Maa_MHXY_MG-linux-x86_64-{VERSION}-MXU.tar.gz"
            with tarfile.open(linux, "w:gz") as archive:
                archive.add(config, "./interface.json")
                archive.addfile(tarfile.TarInfo("./maafw/lib.so"))
            for path in (windows, linux):
                verify_package(path, VERSION, "MXU1")
                with self.assertRaisesRegex(ValueError, "RID"):
                    verify_package(path, VERSION, "Maa_MHXY_MG")
                with self.assertRaises(ValueError):
                    verify_package(path, "v4.0.8", "MXU1")
                mislabeled = path.rename(root / path.name.replace("-MXU.", "-MFAA."))
                with self.assertRaisesRegex(ValueError, "GUI"):
                    verify_package(mislabeled, VERSION, "MXU1")


if __name__ == "__main__":
    unittest.main()
