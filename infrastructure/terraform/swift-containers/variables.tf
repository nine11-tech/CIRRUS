variable "cloud_name" {
  description = "Protected clouds.yaml entry; no credentials belong in Terraform source."
  type        = string
  sensitive   = true
}

variable "containers" {
  description = "Swift containers. Empty ACLs keep access restricted to the owning project."
  type = map(object({
    name      = string
    read_acl  = optional(string, "")
    write_acl = optional(string, "")
  }))
  default = {
    photos = {
      name = "cirrus-photos"
    }
    references = {
      name = "cirrus-references"
    }
  }

  validation {
    condition = (
      contains(keys(var.containers), "photos") &&
      contains(keys(var.containers), "references") &&
      length(distinct([for container in values(var.containers) : container.name])) == length(var.containers) &&
      alltrue([
        for container in values(var.containers) :
        can(regex("^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$", container.name)) &&
        alltrue([
          for acl in [container.read_acl, container.write_acl] :
          length(acl) <= 512 &&
          (acl == "" ? true : alltrue([
            for entry in split(",", acl) :
            can(regex("^([0-9a-f]{32}:([0-9a-f]{32}|\\*)|\\*:[0-9a-f]{32}|[A-Za-z][A-Za-z0-9_-]{0,63})$", trimspace(entry)))
          ]))
        ])
      ])
    )
    error_message = "containers must include photos and references with distinct safe names; ACLs allow only compact Keystone IDs or role names, never public ACLs."
  }
}

variable "default_retention_seconds" {
  description = "Shared S01-10 object-retention default; Terraform exposes it but does not configure per-object expiry."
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
