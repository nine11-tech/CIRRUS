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
    student_photos = {
      name = "cirrus-student-photos"
    }
    attendance_photos = {
      name = "cirrus-attendance-photos"
    }
  }

  validation {
    condition = (
      length(var.containers) > 0 &&
      alltrue([
        for container in values(var.containers) :
        can(regex("^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$", container.name)) &&
        alltrue([
          for acl in [container.read_acl, container.write_acl] :
          length(acl) <= 512 &&
          (acl == "" ? true : alltrue([
            for entry in split(",", acl) :
            can(regex("^([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}:([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|\\*)|\\*:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[A-Za-z][A-Za-z0-9_-]{0,63})$", trimspace(entry)))
          ]))
        ])
      ])
    )
    error_message = "containers must have safe lowercase names and ACLs limited to Keystone project/user UUIDs or role names; public ACLs are forbidden."
  }
}
