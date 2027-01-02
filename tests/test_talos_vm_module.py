from __future__ import annotations

import re
import unittest
from pathlib import Path


ROOT = Path(__file__).parents[1]
MODULE = ROOT / "tofu/modules/talos-vm"
MODULE_MAIN = MODULE / "main.tf"
MODULE_VARIABLES = MODULE / "variables.tf"
MODULE_VERSIONS = MODULE / "versions.tf"
ROOT_MAIN = ROOT / "tofu/main.tf"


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


class TalosVmModuleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.module_main = without_comments(read(MODULE_MAIN))
        self.module_variables = without_comments(read(MODULE_VARIABLES))
        self.module_versions = without_comments(read(MODULE_VERSIONS))

    def vm_resource(self) -> str:
        return block(
            self.module_main,
            'resource "proxmox_virtual_environment_vm" "vm"',
        )

    def test_static_address_is_set_on_cloud_init(self) -> None:
        vm = self.vm_resource()
        initialization = block(vm, "initialization")
        dns = block(initialization, "dns")
        self.assertEqual(attribute(dns, "servers"), "[var.gateway]")
        ip_config = block(initialization, "ip_config")
        ipv4 = block(ip_config, "ipv4")
        self.assertEqual(attribute(ipv4, "address"), "var.address")
        self.assertEqual(attribute(ipv4, "gateway"), "var.gateway")
        self.assertIn("datastore_id = var.datastore_id", initialization)

    def test_disk_is_scsi0_imported_from_image(self) -> None:
        disk = block(self.vm_resource(), "disk")
        self.assertEqual(attribute(disk, "interface"), '"scsi0"')
        self.assertEqual(attribute(disk, "size"), "var.disk_size")
        self.assertEqual(attribute(disk, "datastore_id"), "var.datastore_id")
        self.assertEqual(attribute(disk, "import_from"), "var.image")

    def test_vm_has_pinned_talos_settings(self) -> None:
        vm = self.vm_resource()
        self.assertEqual(attribute(vm, "bios"), '"ovmf"')
        self.assertEqual(attribute(vm, "machine"), '"q35"')
        self.assertEqual(attribute(vm, "scsi_hardware"), '"virtio-scsi-pci"')
        self.assertEqual(attribute(vm, "started"), "var.started")
        self.assertEqual(attribute(vm, "on_boot"), "var.on_boot")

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
        self.assertEqual(attribute(network, "firewall"), "true")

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
        for file_text in (self.module_main, self.module_variables):
            self.assertNotIn("ssh", file_text.lower())
        self.assertNotIn("user_data", self.module_main)

    def test_provider_is_pinned(self) -> None:
        providers = block(self.module_versions, "required_providers")
        match = re.search(
            r"\bproxmox\s*=\s*\{(.*?)\}", providers, re.DOTALL
        )
        self.assertIsNotNone(match, "missing proxmox provider block")
        assert match is not None
        proxmox = match.group(1)
        self.assertEqual(attribute(proxmox, "source"), '"bpg/proxmox"')
        self.assertEqual(attribute(proxmox, "version"), '"= 0.112.0"')

    def test_vm_firewall_options_reference_vm_and_deny_other_ingress(
        self,
    ) -> None:
        options = block(
            self.module_main,
            'resource "proxmox_virtual_environment_firewall_options" "vm"',
        )
        self.assertEqual(
            attribute(options, "node_name"),
            "proxmox_virtual_environment_vm.vm.node_name",
        )
        self.assertEqual(
            attribute(options, "vm_id"),
            "proxmox_virtual_environment_vm.vm.vm_id",
        )
        self.assertEqual(attribute(options, "enabled"), "true")
        self.assertEqual(attribute(options, "input_policy"), '"DROP"')
        self.assertEqual(attribute(options, "output_policy"), '"ACCEPT"')

    def test_vm_firewall_rules_allow_only_configured_sources(self) -> None:
        rules = block(
            self.module_main,
            'resource "proxmox_virtual_environment_firewall_rules" '
            '"allowed_sources"',
        )
        self.assertEqual(
            attribute(rules, "node_name"),
            "proxmox_virtual_environment_vm.vm.node_name",
        )
        self.assertEqual(
            attribute(rules, "vm_id"),
            "proxmox_virtual_environment_vm.vm.vm_id",
        )
        dynamic = block(rules, 'dynamic "rule"')
        self.assertEqual(
            attribute(dynamic, "for_each"), "var.firewall_allowed_sources"
        )
        content = block(dynamic, "content")
        self.assertEqual(attribute(content, "type"), '"in"')
        self.assertEqual(attribute(content, "action"), '"ACCEPT"')
        self.assertEqual(attribute(content, "source"), "rule.value")
        self.assertEqual(attribute(content, "iface"), '"net0"')
        self.assertNotIn("0.0.0.0/0", self.module_main)
        self.assertNotIn("::/0", self.module_main)

    def test_root_passes_exactly_six_firewall_sources(self) -> None:
        root = without_comments(read(ROOT_MAIN))
        module = block(root, 'module "talos_vm"')
        self.assertEqual(
            attribute(module, "firewall_allowed_sources"),
            "local.talos_firewall_sources",
        )
        match = re.search(
            r"\btalos_firewall_sources\s*=\s*\[(.*?)\]", root, re.DOTALL
        )
        self.assertIsNotNone(match, "missing talos_firewall_sources")
        assert match is not None
        self.assertEqual(
            sorted(re.findall(r'"([^"]*)"', match.group(1))),
            sorted(
                [
                    "192.168.0.10/32",
                    "192.168.0.11/32",
                    "192.168.0.12/32",
                    "192.168.0.17/32",
                    "192.168.0.100/32",
                    "10.42.0.0/16",
                ]
            ),
        )

    def test_started_and_on_boot_default_true_and_module_inputs_exist(
        self,
    ) -> None:
        for name in ("started", "on_boot"):
            variable = block(self.module_variables, f'variable "{name}"')
            self.assertEqual(attribute(variable, "type"), "bool")
            self.assertEqual(attribute(variable, "default"), "true")
        for name in (
            "proxmox_node",
            "datastore_id",
            "name",
            "address",
            "gateway",
            "cores",
            "memory",
            "disk_size",
            "image",
            "started",
            "on_boot",
            "firewall_allowed_sources",
        ):
            self.assertIn(f'variable "{name}"', self.module_variables)
        sources = block(
            self.module_variables, 'variable "firewall_allowed_sources"'
        )
        self.assertEqual(attribute(sources, "type"), "list(string)")
        self.assertNotIn("default =", sources)


if __name__ == "__main__":
    unittest.main()
