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
  ssh_public_key         = "ssh-ed25519 shared-first"
  control_ssh_public_key = "ssh-ed25519 control-first"
}

run "apply_with_one_shared_key" {
  command = apply

  assert {
    condition = { for k, vm in module.standalone_vm : k => one(vm.planned.keys) } == {
      db01      = "ssh-ed25519 shared-first"
      obj01     = "ssh-ed25519 shared-first"
      control01 = "ssh-ed25519 control-first"
    }
    error_message = "The first apply must seed db01 and obj01 with the shared key and control01 with its own key."
  }
}

run "plan_with_another_key_leaves_seeded_keys" {
  command = plan

  variables {
    ssh_public_key         = "ssh-ed25519 shared-second"
    control_ssh_public_key = "ssh-ed25519 control-second"
  }

  assert {
    condition = { for k, vm in module.standalone_vm : k => one(vm.planned.keys) } == {
      db01      = "ssh-ed25519 shared-first"
      obj01     = "ssh-ed25519 shared-first"
      control01 = "ssh-ed25519 control-first"
    }
    error_message = "Changing the keys must not change the keys of db01, obj01 or control01."
  }
}
