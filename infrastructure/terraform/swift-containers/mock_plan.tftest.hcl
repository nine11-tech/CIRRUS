mock_provider "openstack" {}

run "private_defaults" {
  command = plan

  variables {
    cloud_name = "cirrus-synthetic"
  }

  assert {
    condition     = openstack_objectstorage_container_v1.private["student_photos"].container_read == ""
    error_message = "student photos must not have a read ACL by default"
  }

  assert {
    condition     = openstack_objectstorage_container_v1.private["student_photos"].container_write == ""
    error_message = "student photos must not have a write ACL by default"
  }

  assert {
    condition     = openstack_objectstorage_container_v1.private["attendance_photos"].force_destroy == false
    error_message = "Terraform must not delete container contents during destroy"
  }
}

run "scoped_project_acl" {
  command = plan

  variables {
    cloud_name = "cirrus-synthetic"
    containers = {
      restricted = {
        name      = "cirrus-restricted"
        read_acl  = "12345678-1234-1234-1234-123456789abc:*"
        write_acl = "member"
      }
    }
  }

  assert {
    condition     = openstack_objectstorage_container_v1.private["restricted"].container_read == "12345678-1234-1234-1234-123456789abc:*"
    error_message = "explicit project-scoped read ACL must be preserved"
  }

  assert {
    condition     = openstack_objectstorage_container_v1.private["restricted"].container_write == "member"
    error_message = "explicit role-scoped write ACL must be preserved"
  }
}

run "reject_public_acl" {
  command         = plan
  expect_failures = [var.containers]

  variables {
    cloud_name = "cirrus-synthetic"
    containers = {
      public = {
        name     = "cirrus-public"
        read_acl = ".r:*,.rlistings"
      }
    }
  }
}
