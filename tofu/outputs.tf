output "nodes" {
  value = {
    for k, v in module.vm : k => {
      name = v.vm_name
      ip   = var.nodes[k].ipv4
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
