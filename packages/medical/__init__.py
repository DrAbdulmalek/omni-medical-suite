"""وحدة المعالجة الطبية — واجهات OCR الطبية والوظائف الطبية المشتركة.

Heavy OCR dependencies are loaded only when AdvancedMedicalOCR is explicitly
requested. This keeps lightweight utilities (translation, dictionaries,
checkpointing) importable without installing OpenCV/Tesseract stacks.
"""
from importlib import import_module
from typing import Any

__all__ = ["AdvancedMedicalOCR"]


def __getattr__(name: str) -> Any:
    if name == "AdvancedMedicalOCR":
        module = import_module("packages.medical.medical_ocr_reviewer")
        value = module.AdvancedMedicalOCR
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
