variable "cloud_name" {
  description = "Name of a clouds.yaml entry; authentication remains outside Terraform source."
  type        = string
  sensitive   = true
}

variable "photo_container_name" {
  description = "Private container for attendance photos."
  type        = string
  default     = "cirrus-photos"

  validation {
    condition     = can(regex("^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$", var.photo_container_name))
    error_message = "Photo container name must match the local Swift adapter contract."
  }
}

variable "reference_container_name" {
  description = "Private container for enrolled reference objects."
  type        = string
  default     = "cirrus-references"

  validation {
    condition     = can(regex("^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$", var.reference_container_name))
    error_message = "Reference container name must match the local Swift adapter contract."
  }

  validation {
    condition     = var.reference_container_name != var.photo_container_name
    error_message = "Photo and reference containers must be different."
  }
}

variable "default_retention_seconds" {
  description = "Synthetic-test default only; production value requires institutional approval."
  type        = number
  default     = 86400

  validation {
    condition = (
      var.default_retention_seconds > 0 &&
      floor(var.default_retention_seconds) == var.default_retention_seconds
    )
    error_message = "Retention must be a positive whole number of seconds."
  }
}
