output "container_names" {
  description = "Configured Swift container names, keyed by stable logical name."
  value       = { for key, container in openstack_objectstorage_container_v1.private : key => container.name }
}

output "container_ids" {
  description = "OpenStack IDs for the configured Swift containers."
  value       = { for key, container in openstack_objectstorage_container_v1.private : key => container.id }
}
