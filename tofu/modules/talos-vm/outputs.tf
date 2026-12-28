# Planned settings, for tofu test, which cannot read a module's resources.
output "planned" {
  value = {
    name      = proxmox_virtual_environment_vm.vm.name
    started   = proxmox_virtual_environment_vm.vm.started
    on_boot   = proxmox_virtual_environment_vm.vm.on_boot
    address   = proxmox_virtual_environment_vm.vm.initialization[0].ip_config[0].ipv4[0].address
    cores     = proxmox_virtual_environment_vm.vm.cpu[0].cores
    memory    = proxmox_virtual_environment_vm.vm.memory[0].dedicated
    disk_size = proxmox_virtual_environment_vm.vm.disk[0].size
  }
}
