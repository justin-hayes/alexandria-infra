# PROTO TYPE — throwaway skeleton, not production
output "nodes" {
  value = {
    for k, v in module.node : k => {
      name = v.vm_name
      ip   = var.nodes[k].ipv4
    }
  }
}