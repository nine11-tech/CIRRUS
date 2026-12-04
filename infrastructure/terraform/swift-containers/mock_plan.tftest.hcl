mock_provider "openstack" {}

run "private_defaults" {
  command = plan

  variables {
    cloud_name = "cirrus-synthetic"
  }

  assert {
    condition     = openstack_objectstorage_container_v1.private["photos"].container_read == ""
    error_message = "photos must not have a read ACL by default"
  }

  assert {
    condition     = openstack_objectstorage_container_v1.private["photos"].container_write == ""
    error_message = "photos must not have a write ACL by default"
  }

  assert {
    condition     = openstack_objectstorage_container_v1.private["references"].force_destroy == false
    error_message = "Terraform must not delete container contents during destroy"
  }

  assert {
    condition = alltrue([
      for container in values(openstack_objectstorage_container_v1.private) :
      container.container_read == "" && container.container_write == "" && container.force_destroy == false
    ])
    error_message = "Every default container must have empty ACLs and refuse destructive content removal"
  }

  assert {
    condition     = output.object_storage_contract.photo_container_name == "cirrus-photos"
    error_message = "S01-10 photo container name must be preserved"
  }

  assert {
    condition     = output.object_storage_contract.reference_container_name == "cirrus-references"
    error_message = "S01-10 reference container name must be preserved"
  }

  assert {
    condition     = output.object_storage_contract.default_retention_seconds == 86400
    error_message = "S01-10 object retention default must be preserved"
  }
}

run "scoped_project_acl" {
  command = plan

  variables {
    cloud_name = "cirrus-synthetic"
    containers = {
      photos = {
        name      = "cirrus-photos"
        read_acl  = "77b8f82565f14814bece56e50c4c240f:*"
        write_acl = "member"
      }
      references = {
        name = "cirrus-references"
      }
    }
  }

  assert {
    condition     = openstack_objectstorage_container_v1.private["photos"].container_read == "77b8f82565f14814bece56e50c4c240f:*"
    error_message = "explicit project-scoped read ACL must be preserved"
  }

  assert {
    condition     = openstack_objectstorage_container_v1.private["photos"].container_write == "member"
    error_message = "explicit role-scoped write ACL must be preserved"
  }
}

run "reject_public_acl" {
  command         = plan
  expect_failures = [var.containers]

  variables {
    cloud_name = "cirrus-synthetic"
    containers = {
      photos = {
        name     = "cirrus-photos"
        read_acl = ".r:*,.rlistings"
      }
      references = {
        name = "cirrus-references"
      }
    }
  }
}

run "reject_referrer_acl" {
  command         = plan
  expect_failures = [var.containers]

  variables {
    cloud_name = "cirrus-synthetic"
    containers = {
      photos = {
        name     = "cirrus-photos"
        read_acl = ".r:example.org"
      }
      references = {
        name = "cirrus-references"
      }
    }
  }
}

run "reject_unscoped_wildcard_acl" {
  command         = plan
  expect_failures = [var.containers]

  variables {
    cloud_name = "cirrus-synthetic"
    containers = {
      photos = {
        name     = "cirrus-photos"
        read_acl = "*:*"
      }
      references = {
        name = "cirrus-references"
      }
    }
  }
}

run "reject_overlong_acl" {
  command         = plan
  expect_failures = [var.containers]

  variables {
    cloud_name = "cirrus-synthetic"
    containers = {
      photos = {
        name     = "cirrus-photos"
        read_acl = "${join(",", [for i in range(86) : "member"])}"
      }
      references = {
        name = "cirrus-references"
      }
    }
  }
}

run "reject_hyphenated_keystone_id" {
  command         = plan
  expect_failures = [var.containers]

  variables {
    cloud_name = "cirrus-synthetic"
    containers = {
      photos = {
        name     = "cirrus-photos"
        read_acl = "12345678-1234-1234-1234-123456789abc:*"
      }
      references = {
        name = "cirrus-references"
      }
    }
  }
}

run "reject_duplicate_container_names" {
  command         = plan
  expect_failures = [var.containers]

  variables {
    cloud_name = "cirrus-synthetic"
    containers = {
      photos = {
        name = "cirrus-shared"
      }
      references = {
        name     = "cirrus-shared"
        read_acl = "member"
      }
    }
  }
}

run "reject_invalid_container_name" {
  command         = plan
  expect_failures = [var.containers]

  variables {
    cloud_name = "cirrus-synthetic"
    containers = {
      photos = {
        name = "Not-Lowercase"
      }
      references = {
        name = "cirrus-references"
      }
    }
  }
}

run "reject_invalid_retention" {
  command         = plan
  expect_failures = [var.default_retention_seconds]

  variables {
    cloud_name                = "cirrus-synthetic"
    default_retention_seconds = 0
  }
}
