variable "cloud_name" {
  description = "Protected clouds.yaml entry; no credentials belong in Terraform source."
  type        = string
  sensitive   = true
}

variable "network_name" {
  description = "Tenant network name."
  type        = string
  default     = "cirrus-private"
}

variable "subnet_cidr" {
  description = "Private IPv4 CIDR for Nova guests."
  type        = string
  default     = "10.20.0.0/24"

  validation {
    condition     = can(cidrnetmask(var.subnet_cidr)) && can(regex("/24$", var.subnet_cidr))
    error_message = "subnet_cidr must be a valid IPv4 /24 network."
  }
}

variable "admin_cidr" {
  description = "Narrow IPv4 source allowed to SSH; never default to the whole internet."
  type        = string

  validation {
    condition     = can(cidrnetmask(var.admin_cidr)) && var.admin_cidr != "0.0.0.0/0"
    error_message = "admin_cidr must be a valid restricted IPv4 CIDR."
  }
}

variable "image_name" {
  description = "Glance name for the pinned Ubuntu cloud image."
  type        = string
}

variable "image_path" {
  description = "Local path to the separately downloaded, dated qcow2 image."
  type        = string
}

variable "image_sha256" {
  description = "Expected lowercase SHA-256 from the signed upstream checksum manifest."
  type        = string

  validation {
    condition     = can(regex("^[0-9a-f]{64}$", var.image_sha256))
    error_message = "image_sha256 must be exactly 64 lowercase hexadecimal characters."
  }
}
