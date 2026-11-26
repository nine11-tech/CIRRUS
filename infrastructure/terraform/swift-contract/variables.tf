variable "cloud_name" {
  description = "Name of a clouds.yaml entry; authentication remains outside Terraform source."
  type        = string
  sensitive   = true
}

variable "photo_container_name" {
  description = "Private container for attendance photos."
  type        = string
  default     = "cirrus-photos"
}

variable "reference_container_name" {
  description = "Private container for enrolled reference objects."
  type        = string
  default     = "cirrus-references"
}

variable "default_retention_seconds" {
  description = "Synthetic-test default only; production value requires institutional approval."
  type        = number
  default     = 86400

  validation {
    condition     = var.default_retention_seconds > 0
    error_message = "Retention must be positive."
  }
}
