import ast
import os
import shutil
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ginger_tracker.__main__ import main
from ginger_tracker.icon import DEFAULT_SIZES, build_ico_bytes
from ginger_tracker.paths import ENV_OVERRIDE, default_base_dir, resource_path

ROOT = Path(__file__).resolve().parent.parent


class FrozenPathsAndStreamSafetyTests(unittest.TestCase):
    def test_default_base_dir_never_points_into_program_files_when_frozen(self):
        fake_local = r"C:\Users\Mapper\AppData\Local"
        env = {"LOCALAPPDATA": fake_local}
        with patch.dict(os.environ, env, clear=False):
            os.environ.pop(ENV_OVERRIDE, None)
            with patch.object(sys, "frozen", True, create=True), patch.object(
                sys, "executable", r"C:\Program Files\GingerTracker\GingerTracker.exe"
            ):
                base = default_base_dir()
        self.assertEqual(base, Path(fake_local) / "GingerTracker")
        self.assertNotIn("Program Files", str(base))

    def test_win32_fallback_when_localappdata_env_missing(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(ENV_OVERRIDE, None)
            os.environ.pop("LOCALAPPDATA", None)
            base = default_base_dir()
        self.assertEqual(base.name, "GingerTracker")
        self.assertNotIn("Program Files", str(base))
        if sys.platform == "win32":
            self.assertTrue(
                "appdata" in str(base).casefold(),
                f"Expected AppData\\Local path, got {base}",
            )

    def test_resource_path_resolves_source_and_frozen_internal_dir(self):
        ico = resource_path("assets/ginger_tracker.ico")
        self.assertTrue(ico.exists(), f"Missing icon at {ico}")

        tmp = Path(tempfile.mkdtemp(prefix="gt_frozen_"))
        try:
            internal_asset = tmp / "_internal" / "assets" / "ginger_tracker.ico"
            internal_asset.parent.mkdir(parents=True, exist_ok=True)
            internal_asset.write_bytes(b"ico")
            with patch.object(sys, "frozen", True, create=True), patch.object(
                sys, "executable", str(tmp / "GingerTracker.exe")
            ):
                resolved = resource_path("assets/ginger_tracker.ico")
            self.assertEqual(resolved, internal_asset)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_windowed_exe_none_stdout_and_stderr_do_not_crash(self):
        tmp = tempfile.mkdtemp(prefix="gt_nostream_")
        orig_out, orig_err = sys.stdout, sys.stderr
        try:
            sys.stdout = None  # type: ignore[assignment]
            sys.stderr = None  # type: ignore[assignment]
            rc = main(["--data-dir", tmp, "--summary"])
            self.assertEqual(rc, 0)
        finally:
            sys.stdout, sys.stderr = orig_out, orig_err
            shutil.rmtree(tmp, ignore_errors=True)


class PackagingArtifactsTests(unittest.TestCase):
    def test_icon_header_and_png_frames(self):
        data = build_ico_bytes()
        reserved, ico_type, count = struct.unpack("<HHH", data[:6])
        self.assertEqual((reserved, ico_type, count), (0, 1, len(DEFAULT_SIZES)))
        for idx in range(count):
            entry = data[6 + idx * 16 : 6 + (idx + 1) * 16]
            _w, _h, _pal, _res, _planes, bpp, size, offset = struct.unpack("<BBBBHHII", entry)
            self.assertEqual(bpp, 32)
            self.assertEqual(data[offset : offset + 8], b"\x89PNG\r\n\x1a\n")
            self.assertGreater(size, 64)

    def test_pyinstaller_spec_and_inno_setup_script_contracts(self):
        spec_path = ROOT / "GingerTracker.spec"
        self.assertTrue(spec_path.exists())
        spec_text = spec_path.read_text(encoding="utf-8")
        ast.parse(spec_text, filename=str(spec_path))
        self.assertIn("COLLECT(", spec_text)
        self.assertIn('name="GingerTracker"', spec_text)
        self.assertIn("console=False", spec_text)

        build_ps1 = ROOT / "build.ps1"
        self.assertTrue(build_ps1.exists())
        ps1_text = build_ps1.read_text(encoding="utf-8")
        self.assertIn("dist\\GingerTracker\\GingerTracker.exe", ps1_text)
        self.assertIn("installer.iss", ps1_text)

        iss_path = ROOT / "installer.iss"
        self.assertTrue(iss_path.exists())
        iss_text = iss_path.read_text(encoding="utf-8")
        self.assertIn("OutputBaseFilename=GingerTrackerSetup", iss_text)
        self.assertIn("DefaultDirName={autopf}\\{#MyAppShortName}", iss_text)
        self.assertIn('Source: "dist\\GingerTracker\\*"', iss_text)
        self.assertIn('Name: "{group}\\{#MyAppName}"', iss_text)
        self.assertIn('Name: "{autodesktop}\\{#MyAppShortName}";', iss_text)
        # Desktop shortcut task must be enabled by default (not flagged unchecked)
        for line in iss_text.splitlines():
            if 'Name: "desktopicon"' in line:
                self.assertNotIn("unchecked", line.casefold())
        self.assertIn("{localappdata}\\GingerTracker", iss_text)

        # Publisher & Control Panel metadata under [Setup] (no duplicate keys)
        self.assertIn("AppPublisher=Ridowan Ahmed", iss_text)
        self.assertIn("VersionInfoCompany=Ridowan Ahmed", iss_text)
        self.assertIn("VersionInfoCopyright=Copyright (C) 2026 Ridowan Ahmed", iss_text)
        setup_app_pub_lines = [
            ln.strip()
            for ln in iss_text.splitlines()
            if ln.strip().startswith("AppPublisher=")
        ]
        self.assertEqual(setup_app_pub_lines, ["AppPublisher=Ridowan Ahmed"])
        self.assertEqual(
            len([ln for ln in iss_text.splitlines() if ln.strip().startswith("VersionInfoCompany=")]),
            1,
        )
        self.assertEqual(
            len([ln for ln in iss_text.splitlines() if ln.strip().startswith("VersionInfoCopyright=")]),
            1,
        )

        # Welcome and finish screen messages include "by Ridowan Ahmed"
        self.assertIn("[Messages]", iss_text)
        welcome_lines = [ln for ln in iss_text.splitlines() if ln.strip().startswith("WelcomeLabel2=")]
        finished_lines = [ln for ln in iss_text.splitlines() if ln.strip().startswith("FinishedLabel=")]
        self.assertEqual(len(welcome_lines), 1)
        self.assertEqual(len(finished_lines), 1)
        self.assertIn("by Ridowan Ahmed", welcome_lines[0])
        self.assertIn("by Ridowan Ahmed", finished_lines[0])

        # Strictly zero developer credit or author label inside GUI Python modules
        for py_file in (ROOT / "ginger_tracker").glob("*.py"):
            src = py_file.read_text(encoding="utf-8")
            self.assertNotIn("ridowan", src.casefold(), f"Author string leaked into {py_file.name}")


if __name__ == "__main__":
    unittest.main()
