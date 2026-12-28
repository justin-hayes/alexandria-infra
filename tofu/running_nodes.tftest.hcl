mock_provider "proxmox" {
  # The provider checks the form of the image ID that the Talos VMs import and
  # the range of the VM ID that their firewall resources take.
  mock_resource "proxmox_virtual_environment_vm" {
    defaults = {
      vm_id = 100
    }
  }
  mock_resource "proxmox_download_file" {
    defaults = {
      id = "local:import/talos.qcow2"
    }
  }
}

variables {
  proxmox_endpoint = "https://pve.invalid:8006/"
  ssh_public_key   = "ssh-ed25519 test-only"
}

run "talos_is_the_default" {
  command = plan

  assert {
    condition     = alltrue([for vm in module.vm : !vm.planned.started && !vm.planned.on_boot])
    error_message = "The k3s VMs must be stopped and not started on boot."
  }
  assert {
    condition     = length(module.talos_vm) == 3 && alltrue([for vm in module.talos_vm : vm.planned.started && vm.planned.on_boot])
    error_message = "The Talos VMs must be declared, running and started on boot."
  }
  assert {
    condition = { for k, vm in module.vm : k => [vm.planned.name, vm.planned.clone_vm_id, vm.planned.disks] } == {
      node01 = ["node01", 9000, []]
      node02 = ["node02", 9000, []]
      node03 = ["node03", 9000, []]
    }
    error_message = "The k3s VMs' name, clone and disks must not change."
  }
  assert {
    condition = { for k, vm in module.talos_vm : k => [vm.planned.name, vm.planned.address, vm.planned.cores, vm.planned.memory, vm.planned.disk_size] } == {
      node01 = ["talos-node01", "192.168.0.10/24", 4, 8192, 64]
      node02 = ["talos-node02", "192.168.0.11/24", 4, 8192, 64]
      node03 = ["talos-node03", "192.168.0.12/24", 4, 8192, 64]
    }
    error_message = "The Talos VMs must have the Node addresses and sizes."
  }
  assert {
    condition = (
      proxmox_download_file.talos_image.url == "https://factory.talos.dev/image/376567988ad370138ad8b2698212367b8edcb69b5fd68c80be1f2ec7d603b4ba/v1.15.0/nocloud-amd64.qcow2" &&
      proxmox_download_file.talos_image.checksum == "20b23aedc2f89b16011c378bcc0fdb3841d588d18a6b5eda933023bc76a38482" &&
      proxmox_download_file.talos_image.checksum_algorithm == "sha256"
    )
    error_message = "The Talos image must be pinned by URL and checksum."
  }
  assert {
    condition = { for k, vm in module.standalone_vm : k => [vm.planned.name, vm.planned.started, vm.planned.on_boot, vm.planned.clone_vm_id, vm.planned.disks] } == {
      db01  = ["db01", true, true, 9000, [["scsi0", 32], ["scsi1", 50]]]
      obj01 = ["obj01", true, true, 9000, [["scsi0", 32], ["scsi1", 50]]]
    }
    error_message = "The Standalone VMs must not change."
  }
}

run "none_runs_neither_set" {
  command = plan

  variables {
    running_nodes = "none"
  }

  assert {
    condition     = alltrue([for vm in concat(values(module.vm), values(module.talos_vm)) : !vm.planned.started && !vm.planned.on_boot])
    error_message = "Neither set may run or start on boot."
  }
  assert {
    condition = { for k, vm in module.vm : k => [vm.planned.name, vm.planned.clone_vm_id, vm.planned.disks] } == {
      node01 = ["node01", 9000, []]
      node02 = ["node02", 9000, []]
      node03 = ["node03", 9000, []]
    }
    error_message = "The k3s VMs' name, clone and disks must not change."
  }
  assert {
    condition = { for k, vm in module.standalone_vm : k => [vm.planned.name, vm.planned.started, vm.planned.on_boot, vm.planned.clone_vm_id, vm.planned.disks] } == {
      db01  = ["db01", true, true, 9000, [["scsi0", 32], ["scsi1", 50]]]
      obj01 = ["obj01", true, true, 9000, [["scsi0", 32], ["scsi1", 50]]]
    }
    error_message = "The Standalone VMs must not change."
  }
}

run "k3s_runs_only_the_k3s_vms" {
  command = plan

  variables {
    running_nodes = "k3s"
  }

  assert {
    condition     = alltrue([for vm in module.vm : vm.planned.started && vm.planned.on_boot])
    error_message = "The k3s VMs must run and start on boot."
  }
  assert {
    condition     = alltrue([for vm in module.talos_vm : !vm.planned.started && !vm.planned.on_boot])
    error_message = "The Talos VMs must be stopped and not started on boot."
  }
  assert {
    condition = { for k, vm in module.vm : k => [vm.planned.name, vm.planned.clone_vm_id, vm.planned.disks] } == {
      node01 = ["node01", 9000, []]
      node02 = ["node02", 9000, []]
      node03 = ["node03", 9000, []]
    }
    error_message = "The k3s VMs' name, clone and disks must not change."
  }
  assert {
    condition = { for k, vm in module.standalone_vm : k => [vm.planned.name, vm.planned.started, vm.planned.on_boot, vm.planned.clone_vm_id, vm.planned.disks] } == {
      db01  = ["db01", true, true, 9000, [["scsi0", 32], ["scsi1", 50]]]
      obj01 = ["obj01", true, true, 9000, [["scsi0", 32], ["scsi1", 50]]]
    }
    error_message = "The Standalone VMs must not change."
  }
}

run "unknown_value_is_refused" {
  command = plan

  variables {
    running_nodes = "both"
  }

  expect_failures = [var.running_nodes]
}
