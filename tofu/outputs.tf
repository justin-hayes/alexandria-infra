output "nodes" {
  value = {
    for k, v in local.talos_nodes : k => {
      name = v.name
      ip   = split("/", v.address)[0]
    }
  }
}

output "standalone_vms" {
  value = {
    for k, v in module.standalone_vm : k => {
      name = v.vm_name
      ip   = var.standalone_vms[k].ipv4
    }
  }
}
