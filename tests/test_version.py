"""One version string: voyagertools.__version__ must match module.yaml's version field.

Regression for T20261029-160334-7: the package said 0.1.0 while module.yaml
said 0.5.0. This pins the two together so they cannot drift apart silently
again.
"""
import sys
import unittest
from pathlib import Path

import yaml

CLONE = Path(__file__).resolve().parent.parent
if str(CLONE) not in sys.path:
    sys.path.insert(0, str(CLONE))

import voyagertools  # noqa: E402

MODULE_YAML = CLONE / "module.yaml"


class VersionMatchesModuleYaml(unittest.TestCase):
    """Happy path: the package version and module.yaml agree."""

    def test_package_version_matches_module_yaml(self):
        data = yaml.safe_load(MODULE_YAML.read_text(encoding="utf-8"))
        module_yaml_version = data["version"]
        self.assertEqual(
            voyagertools.__version__,
            module_yaml_version,
            f"voyagertools.__version__ ({voyagertools.__version__!r}) must match "
            f"module.yaml's version ({module_yaml_version!r}); update voyagertools/__init__.py.",
        )


class VersionStringIsWellFormed(unittest.TestCase):
    """Adversarial edge: the pinned string itself must be a real MAJOR.MINOR.PATCH, not a placeholder."""

    def test_version_has_three_numeric_segments(self):
        segments = voyagertools.__version__.split(".")
        self.assertEqual(
            len(segments), 3,
            f"expected MAJOR.MINOR.PATCH, got {voyagertools.__version__!r}",
        )
        for segment in segments:
            self.assertTrue(segment.isdigit(), f"version segment {segment!r} is not numeric")


if __name__ == "__main__":
    unittest.main()
