"""Where files are saved until the user picks a folder: images in *Pictures*, everything else in
*Documents* – never in the program's own folder or the folder it was started from."""
from __future__ import annotations

import os

from PySide6 import QtCore

__all__ = ["pictures_dir", "documents_dir"]


def _standard(env: str, where) -> str:
    return (os.environ.get(env) or QtCore.QStandardPaths.writableLocation(where)
            or os.path.expanduser("~"))


def pictures_dir() -> str:
    """The user's Pictures folder (``EASYEBL_PICTURES_DIR`` overrides it, for the tests)."""
    return os.path.normpath(_standard("EASYEBL_PICTURES_DIR", QtCore.QStandardPaths.PicturesLocation))


def documents_dir() -> str:
    """The user's Documents folder (``EASYEBL_DOCUMENTS_DIR`` overrides it, for the tests)."""
    return os.path.normpath(_standard("EASYEBL_DOCUMENTS_DIR", QtCore.QStandardPaths.DocumentsLocation))
