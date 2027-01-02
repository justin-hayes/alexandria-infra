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
  proxmox_endpoint       = "https://pve.invalid:8006/"
  ssh_public_key         = "ssh-ed25519 test-only"
  control_ssh_public_key = "ssh-ed25519 control-only"
}

run "the_nodes_are_three_running_talos_vms" {
  command = plan

  assert {
    condition     = length(module.talos_vm) == 3 && alltrue([for vm in module.talos_vm : vm.planned.started && vm.planned.on_boot])
    error_message = "The Talos VMs must be declared, running and started on boot."
  }
  assert {
    condition = output.nodes == {
      node01 = { name = "talos-node01", ip = "192.168.0.10" }
      node02 = { name = "talos-node02", ip = "192.168.0.11" }
      node03 = { name = "talos-node03", ip = "192.168.0.12" }
    }
    error_message = "The Nodes must be the three Talos VMs."
  }
  assert {
    condition = { for k, vm in module.talos_vm : k => [vm.planned.name, vm.planned.address, vm.planned.cores, vm.planned.memory, vm.planned.disk_size] } == {
      node01 = ["talos-node01", "192.168.0.10/24", 4, 8192, 96]
      node02 = ["talos-node02", "192.168.0.11/24", 4, 8192, 96]
      node03 = ["talos-node03", "192.168.0.12/24", 4, 8192, 96]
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
      db01      = ["db01", true, true, 9000, [["scsi0", 32], ["scsi1", 50]]]
      obj01     = ["obj01", true, true, 9000, [["scsi0", 32], ["scsi1", 50]]]
      control01 = ["control01", true, true, 9000, [["scsi0", 32]]]
    }
    error_message = "The Standalone VMs must be db01, obj01 and control01 with their disks."
  }
  assert {
    condition = { for k, vm in module.standalone_vm : k => [vm.planned.cores, vm.planned.memory, vm.planned.protection] } == {
      db01      = [2, 4096, true]
      obj01     = [1, 2048, true]
      control01 = [2, 4096, true]
    }
    error_message = "The Standalone VMs must have their sizes and protection."
  }
  assert {
    condition = { for k, vm in module.standalone_vm : k => vm.planned.address } == {
      db01      = "192.168.0.15/24"
      obj01     = "192.168.0.16/24"
      control01 = "192.168.0.17/24"
    }
    error_message = "The Standalone VMs must take their addresses from cloud-init."
  }
  assert {
    condition = output.standalone_vms == {
      db01      = { name = "db01", ip = "192.168.0.15" }
      obj01     = { name = "obj01", ip = "192.168.0.16" }
      control01 = { name = "control01", ip = "192.168.0.17" }
    }
    error_message = "The Standalone VMs must have their addresses."
  }
  assert {
    condition = { for k, vm in module.standalone_vm : k => one(vm.planned.keys) } == {
      db01      = "ssh-ed25519 test-only"
      obj01     = "ssh-ed25519 test-only"
      control01 = "ssh-ed25519 control-only"
    }
    error_message = "control01 must be seeded with control_ssh_public_key and the others with ssh_public_key."
  }
}
