"""
Module: voyagertools.health
Purpose: Build the body of the health route: status, module id, version,
         short commit, contract number and lock state, read from module.yaml
         and the clone's .git folder without running git, opening a card or
         touching a data folder.
Inputs:  the module folder (module.yaml, .git/HEAD) and the lock state the
         caller already knows.
Outputs: a dict with the keys status, module, version, commit, contract, locked.
         A file whose bytes are not UTF-8 text never stops the answer: the
         values it would have given are reported as not known (module and
         version say "unknown", commit and contract are null).
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

MODULE_DIR = Path(__file__).resolve().parent.parent
MODULE_YAML_NAME = "module.yaml"
SHORT_COMMIT_CHARS = 7
FULL_COMMIT = re.compile(r"^[0-9a-f]{40}$")
REF_PREFIX = "ref: "
UNKNOWN_CONTRACT = 1  # a module.yaml with no contract key predates contract 2
UNKNOWN = "unknown"  # what health says for a text value it cannot read


class HealthError(RuntimeError):
    """module.yaml cannot be read, so the module cannot say what version it is."""


def read_contract(module_dir: Path = MODULE_DIR) -> dict | None:
    """Read module.yaml as a mapping.

    Parameters:
        module_dir: the folder that holds module.yaml.
    Returns:
        The parsed mapping, or None when the file's bytes are not UTF-8 text,
        so nothing in it can be known.
    Raises:
        HealthError: the file is missing, unreadable, not YAML or not a mapping.
    """
    path = module_dir / MODULE_YAML_NAME
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return None
    except OSError as exc:
        raise HealthError(f"cannot read {path}: {exc}") from exc
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise HealthError(f"cannot read {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise HealthError(f"{path} does not hold a mapping")
    return data


def read_commit(module_dir: Path = MODULE_DIR) -> str | None:
    """The short commit of the checked-out code, read from .git without running git.

    Returns:
        The first 7 characters of the commit, or None when .git is not a
        folder (a linked working copy, an export), or HEAD, its branch file
        or packed-refs cannot be read or is not UTF-8 text.
    """
    git_dir = module_dir / ".git"
    if not git_dir.is_dir():
        return None
    try:
        head = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
        if head.startswith(REF_PREFIX):
            head = _resolve_ref(git_dir, head[len(REF_PREFIX):].strip())
    except (OSError, UnicodeDecodeError):
        return None
    return head[:SHORT_COMMIT_CHARS] if head and FULL_COMMIT.match(head) else None


def _resolve_ref(git_dir: Path, ref: str) -> str:
    """The full commit a branch ref names: the loose ref file first, then packed-refs; '' when neither has it."""
    loose = git_dir / ref
    if loose.is_file() and git_dir in loose.resolve().parents:
        return loose.read_text(encoding="utf-8").strip()
    packed = git_dir / "packed-refs"
    if packed.is_file():
        for line in packed.read_text(encoding="utf-8").splitlines():
            parts = line.split(" ", 1)
            if len(parts) == 2 and parts[1].strip() == ref:
                return parts[0].strip()
    return ""


def build_health(locked: bool, module_dir: Path = MODULE_DIR) -> dict:
    """The health body.

    Parameters:
        locked: whether the module lock is set.
        module_dir: the folder that holds module.yaml and .git.
    Returns:
        The six keys. When module.yaml is not UTF-8 text, module and version
        are "unknown" and contract is None; the commit and the lock state are
        still reported.
    Raises:
        HealthError: module.yaml is missing, unreadable, not YAML, not a
            mapping, or lacks name or version.
    """
    data = read_contract(module_dir)
    if data is None:
        return {"status": "ok", "module": UNKNOWN, "version": UNKNOWN,
                "commit": read_commit(module_dir), "contract": None, "locked": bool(locked)}
    if not data.get("name") or not data.get("version"):
        raise HealthError(f"{module_dir / MODULE_YAML_NAME} lacks name or version")
    contract = data.get("contract", UNKNOWN_CONTRACT)
    return {"status": "ok", "module": str(data["name"]), "version": str(data["version"]),
            "commit": read_commit(module_dir), "contract": contract, "locked": bool(locked)}
