from __future__ import annotations

import re
import unittest
from pathlib import Path


ROOT = Path(__file__).parents[1]
TRIAL = ROOT / "tofu/trial"
MODULE = ROOT / "tofu/modules/talos-vm"
TRIAL_MAIN = TRIAL / "main.tf"
TRIAL_VERSIONS = TRIAL / "versions.tofu"
MODULE_MAIN = MODULE / "main.tf"
MODULE_VARIABLES = MODULE / "variables.tf"

IMAGE_URL = (
    "https://factory.talos.dev/image/"
    "376567988ad370138ad8b2698212367b8edcb69b5fd68c80be1f2ec7d603b4ba/"
    "v1.15.0/nocloud-amd64.qcow2"
)
IMAGE_SHA256 = (
    "20b23aedc2f89b16011c378bcc0fdb3841d588d18a6b5eda933023bc76a38482"
)
TRIAL_ADDRESSES = ("192.168.0.17/24", "192.168.0.18/24")


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def without_comments(text: str) -> str:
    lines = []
    for line in text.splitlines():
        lines.append(line.split("#", 1)[0])
    return "\n".join(lines)


def block(text: str, header: str) -> str:
    match = re.search(rf"(?m)^[ \t]*{header}\s*\{{", text)
    if match is None:
        raise AssertionError(f"missing block: {header}")
    depth = 1
    index = match.end()
    while index < len(text) and depth:
        if text[index] == "{":
            depth += 1
        elif text[index] == "}":
            depth -= 1
        index += 1
    if depth:
        raise AssertionError(f"unclosed block: {header}")
    return text[match.end() : index - 1]


def attribute(block_text: str, name: str) -> str:
    match = re.search(
        rf"(?m)^\s*{re.escape(name)}\s*=\s*(.+?)\s*$", block_text
    )
    if match is None:
        raise AssertionError(f"missing attribute: {name}")
    return match.group(1)


class TalosTrialTofuTests(unittest.TestCase):
    def setUp(self) -> None:
        self.trial_main = without_comments(read(TRIAL_MAIN))
        self.trial_versions = without_comments(read(TRIAL_VERSIONS))
        self.module_main = without_comments(read(MODULE_MAIN))
        self.module_variables = without_comments(read(MODULE_VARIABLES))
        self.trial_variables = without_comments(read(TRIAL / "variables.tf"))

    def module_call(self) -> str:
        return block(self.trial_main, 'module "talos_vm"')

    def vm_resource(self) -> str:
        return block(
            self.module_main,
            'resource "proxmox_virtual_environment_vm" "vm"',
        )

    def test_talos_image_is_downloaded_with_pinned_sha256(self) -> None:
        download = block(
            self.trial_main,
            'resource "proxmox_download_file" "talos_image"',
        )
        self.assertEqual(attribute(download, "content_type"), '"import"')
        self.assertEqual(attribute(download, "url"), "local.talos_image_url")
        self.assertEqual(attribute(download, "checksum"), "local.talos_image_checksum")
        self.assertEqual(attribute(download, "checksum_algorithm"), '"sha256"')
        self.assertIn(f'"{IMAGE_URL}"', self.trial_main)
        self.assertIn(f'"{IMAGE_SHA256}"', self.trial_main)
        self.assertEqual(
            attribute(self.module_call(), "image"),
            "proxmox_download_file.talos_image.id",
        )
        self.assertEqual(attribute(download, "datastore_id"), "var.image_datastore_id")
        self.assertEqual(
            attribute(
                block(
                    self.trial_variables,
                    'variable "image_datastore_id"',
                ),
                "default",
            ),
            '"local"',
        )

    def test_both_trial_addresses_are_static_on_cloud_init(self) -> None:
        self.assertIn('trial01 = {', self.trial_main)
        self.assertIn('trial02 = {', self.trial_main)
        for address in TRIAL_ADDRESSES:
            self.assertIn(f'address = "{address}"', self.trial_main)
        self.assertEqual(attribute(self.module_call(), "address"), "each.value.address")
        vm = self.vm_resource()
        initialization = block(vm, "initialization")
        dns = block(initialization, "dns")
        self.assertEqual(attribute(dns, "servers"), "[var.gateway]")
        ip_config = block(initialization, "ip_config")
        ipv4 = block(ip_config, "ipv4")
        self.assertEqual(attribute(ipv4, "address"), "var.address")
        self.assertEqual(attribute(ipv4, "gateway"), "var.gateway")
        self.assertIn("datastore_id = var.datastore_id", initialization)

    def test_trial_vms_have_pinned_sizes_and_datastores(self) -> None:
        call = self.module_call()
        self.assertEqual(attribute(call, "cores"), "2")
        self.assertEqual(attribute(call, "memory"), "3072")
        self.assertEqual(attribute(call, "disk_size"), "32")
        self.assertEqual(attribute(call, "datastore_id"), "var.vm_datastore_id")
        self.assertEqual(
            attribute(block(self.trial_variables, 'variable "vm_datastore_id"'), "default"),
            '"local-lvm"',
        )
        vm = self.vm_resource()
        disk = block(vm, "disk")
        self.assertEqual(attribute(disk, "interface"), '"scsi0"')
        self.assertEqual(attribute(disk, "size"), "var.disk_size")
        self.assertEqual(attribute(disk, "datastore_id"), "var.datastore_id")
        self.assertEqual(attribute(disk, "import_from"), "var.image")

    def test_trial_vms_have_pinned_talos_settings(self) -> None:
        vm = self.vm_resource()
        self.assertEqual(attribute(vm, "bios"), '"ovmf"')
        self.assertEqual(attribute(vm, "machine"), '"q35"')
        self.assertEqual(attribute(vm, "scsi_hardware"), '"virtio-scsi-pci"')
        self.assertEqual(attribute(vm, "started"), "var.started")

        cpu = block(vm, "cpu")
        self.assertEqual(attribute(cpu, "cores"), "var.cores")
        self.assertEqual(attribute(cpu, "type"), '"host"')

        memory = block(vm, "memory")
        self.assertEqual(attribute(memory, "dedicated"), "var.memory")
        self.assertEqual(attribute(memory, "floating"), "0")

        efi = block(vm, "efi_disk")
        self.assertEqual(attribute(efi, "type"), '"4m"')
        self.assertEqual(attribute(efi, "pre_enrolled_keys"), "false")
        self.assertEqual(attribute(efi, "datastore_id"), "var.datastore_id")

        disk = block(vm, "disk")
        self.assertEqual(attribute(disk, "cache"), '"writethrough"')

        network = block(vm, "network_device")
        self.assertEqual(attribute(network, "bridge"), '"vmbr0"')
        self.assertEqual(attribute(network, "model"), '"virtio"')

        serial = block(vm, "serial_device")
        self.assertEqual(attribute(serial, "device"), '"socket"')

        agent = block(vm, "agent")
        self.assertEqual(attribute(agent, "enabled"), "false")

    def test_no_user_data_or_ssh_key_is_set(self) -> None:
        initialization = block(self.vm_resource(), "initialization")
        for forbidden in (
            "user_account",
            "user_data_file_id",
            "vendor_data_file_id",
            "meta_data_file_id",
            "network_data_file_id",
            "keys",
            "password",
            "username",
        ):
            self.assertNotIn(forbidden, initialization)
        for file_text in (self.trial_main, self.module_main, self.module_variables, self.trial_variables):
            self.assertNotIn("ssh", file_text.lower())
        self.assertNotIn("user_data", self.trial_main)

    def test_started_defaults_true_and_module_inputs_exist(self) -> None:
        started = block(self.trial_variables, 'variable "started"')
        self.assertEqual(attribute(started, "type"), "bool")
        self.assertEqual(attribute(started, "default"), "true")
        self.assertEqual(attribute(self.module_call(), "started"), "var.started")
        module_started = block(self.module_variables, 'variable "started"')
        self.assertEqual(attribute(module_started, "type"), "bool")
        self.assertEqual(attribute(module_started, "default"), "true")
        for name in ("name", "address", "cores", "memory", "disk_size", "image"):
            self.assertIn(f'variable "{name}"', self.module_variables)
        call = self.module_call()
        expected = {
            "name": "each.value.name",
            "address": "each.value.address",
            "cores": "2",
            "memory": "3072",
            "disk_size": "32",
            "image": "proxmox_download_file.talos_image.id",
        }
        for name, value in expected.items():
            self.assertEqual(attribute(call, name), value)

    def test_root_copies_provider_pin_and_required_version(self) -> None:
        terraform = block(self.trial_versions, "terraform")
        self.assertRegex(terraform, r'required_version\s*=\s*"1\.13\.13"')
        self.assertRegex(terraform, r'source\s*=\s*"bpg/proxmox"')
        self.assertRegex(terraform, r'version\s*=\s*"=\s*0\.112\.0"')
        self.assertRegex(
            self.trial_versions,
            r'endpoint\s*=\s*var\.proxmox_endpoint',
        )

    def test_ignore_rules_are_copied_from_live_root(self) -> None:
        self.assertEqual(
            read(TRIAL / ".gitignore"),
            read(ROOT / "tofu/.gitignore"),
        )


if __name__ == "__main__":
    unittest.main()
