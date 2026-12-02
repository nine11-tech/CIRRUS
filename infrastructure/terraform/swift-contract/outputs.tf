output "object_storage_contract" {
  description = "Inputs consumed later by the private-container implementation in S02-02."
  value = {
    cloud_name                = var.cloud_name
    photo_container_name      = var.photo_container_name
    reference_container_name  = var.reference_container_name
    default_retention_seconds = var.default_retention_seconds
    public_read               = false
  }
  sensitive = true
}
