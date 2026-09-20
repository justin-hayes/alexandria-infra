output "nodes" {
  value = {
    for k, v in module.vm : k => {
      name = v.vm_name
      ip   = var.nodes[k].ipv4
    }
  }
}
