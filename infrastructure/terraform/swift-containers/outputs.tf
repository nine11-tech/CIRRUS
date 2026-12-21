output "container_names" {
  description = "Configured Swift container names, keyed by stable logical name."
  value       = { for key, container in openstack_objectstorage_container_v1.private : key => container.name }
}

output "container_ids" {
  description = "OpenStack IDs for the configured Swift containers."
  value       = { for key, container in openstack_objectstorage_container_v1.private : key => container.id }
}
output "object_storage_contract" {
  description = "Provisioned private container names and the shared S01-10 object-retention default."
  value = {
    photo_container_name      = var.containers["photos"].name
    reference_container_name  = var.containers["references"].name
    default_retention_seconds = var.default_retention_seconds
    public_read               = false
  }
}
