from __future__ import annotations

import subprocess
import sys


def test_medical_submodules_import_without_loading_optional_cv2():
    code = r"""
import builtins
import sys

original_import = builtins.__import__
def guarded_import(name, *args, **kwargs):
    if name == "cv2" or name.startswith("cv2."):
        raise AssertionError("lightweight medical import attempted to load cv2")
    return original_import(name, *args, **kwargs)

builtins.__import__ = guarded_import
import packages.medical.tbl_interop
import packages.medical.tbl_job_checkpoint
import packages.medical.tbl_book_workflow
assert "packages.medical.medical_ocr_reviewer" not in sys.modules
assert "cv2" not in sys.modules
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_advanced_medical_ocr_remains_a_lazy_public_export():
    import packages.medical

    assert "AdvancedMedicalOCR" in packages.medical.__all__
    assert "AdvancedMedicalOCR" in dir(packages.medical)
