"""FORBIDDEN_PORTS matches the rules file's Ports bullet; the host never binds a live port.

Regression for T20261029-160334-7: the list lacked ports other VICARIUS
windows use or reserve. This pins every port named in the Ports bullet of
/mnt/rip/vicarius_drive/CLAUDE.md against standalone_app.FORBIDDEN_PORTS, and
confirms the host's own default port is never forbidden (it is this host's
own slot, not another service's) and that every forbidden port is in fact
refused.
"""
import sys
import unittest
from pathlib import Path

CLONE = Path(__file__).resolve().parent.parent
if str(CLONE) not in sys.path:
    sys.path.insert(0, str(CLONE))

import standalone_app  # noqa: E402

# Every port named in the rules file's Ports bullet, mirrored here because
# that file is prose the module does not parse at runtime. Update this set
# (and standalone_app.FORBIDDEN_PORTS) together when the bullet changes.
RULES_FILE_PORTS = frozenset({
    5050, 5055, 5065, 5066, 5070, 5075, 5077, 5078, 5079,
    5080, 5081, 5082, 5083, 5084, 5085, 5086, 5087, 5088, 5089,
    5090, 5092, 5093, 5094, 5095, 5096, 5097, 5098,
    5100, 5101, 5102, 5103, 5104, 5199,
    8765, 8766, 11434,
})


class ForbiddenPortsMatchRulesFile(unittest.TestCase):
    """Happy path: the published port list is fully covered."""

    def test_every_rules_file_port_is_forbidden(self):
        missing = RULES_FILE_PORTS - standalone_app.FORBIDDEN_PORTS
        self.assertFalse(
            missing,
            f"FORBIDDEN_PORTS is missing {sorted(missing)} from the rules file's Ports bullet",
        )

    def test_validate_port_rejects_every_forbidden_port(self):
        for port in standalone_app.FORBIDDEN_PORTS:
            with self.assertRaises(ValueError):
                standalone_app.validate_port(port)


class DefaultPortIsNotForbidden(unittest.TestCase):
    """Adversarial edge: the host's own default must stay usable, not swept up by the list it refuses."""

    def test_default_port_is_not_in_forbidden_set(self):
        self.assertNotIn(standalone_app.DEFAULT_PORT, standalone_app.FORBIDDEN_PORTS)

    def test_default_port_validates(self):
        self.assertEqual(standalone_app.validate_port(standalone_app.DEFAULT_PORT), standalone_app.DEFAULT_PORT)


if __name__ == "__main__":
    unittest.main()
