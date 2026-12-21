resource "openstack_objectstorage_container_v1" "private" {
  for_each = var.containers

  name            = each.value.name
  container_read  = each.value.read_acl
  container_write = each.value.write_acl
  force_destroy   = false
}
