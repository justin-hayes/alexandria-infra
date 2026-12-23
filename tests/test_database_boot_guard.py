from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

import jinja2
import yaml


ROOT = Path(__file__).parents[1]
PLAYBOOK = ROOT / "ansible/playbooks/database.yml"
GUARD = "/usr/local/sbin/alexandria-pgdata-check"
DEVICE = "/dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_drive-scsi1"


class DatabaseBootGuardTests(unittest.TestCase):
    """The kernel can swap /dev/sda and /dev/sdb between boots.

    The container harness uses loop devices, whose names never swap, so this
    checks the rendered guard directly.
    """

    def test_guard_keeps_the_stable_device_path(self) -> None:
        tasks = yaml.safe_load(PLAYBOOK.read_text())[0]["tasks"]
        guard = next(
            task["ansible.builtin.copy"]["content"]
            for task in tasks
            if task.get("ansible.builtin.copy", {}).get("dest") == GUARD
        )
        environment = jinja2.Environment(undefined=jinja2.StrictUndefined)
        environment.filters["to_json"] = json.dumps
        environment.filters["trim"] = str.strip
        rendered = environment.from_string(guard).render(
            postgresql_data_root="/srv/pgdata",
            postgresql_data_device=DEVICE,
            postgresql_data_device_resolved={"stdout": "/dev/sdb"},
            postgresql_data_device_uuid={"stdout": "cabd6825-91f9-47d0-b284-faa52e295c46"},
        )
        match = re.search(r"^EXPECTED_DEVICE = (.+)$", rendered, re.MULTILINE)
        self.assertIsNotNone(match)
        self.assertEqual(json.loads(match.group(1)), DEVICE)
        self.assertNotIn("/dev/sdb", rendered)


if __name__ == "__main__":
    unittest.main()
