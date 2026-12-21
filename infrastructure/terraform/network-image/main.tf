resource "openstack_networking_network_v2" "cirrus" {
  name           = var.network_name
  admin_state_up = true
  shared         = false
  external       = false
}

resource "openstack_networking_subnet_v2" "cirrus" {
  name        = "${var.network_name}-subnet"
  network_id  = openstack_networking_network_v2.cirrus.id
  cidr        = var.subnet_cidr
  ip_version  = 4
  enable_dhcp = true
}

resource "openstack_networking_secgroup_v2" "ssh" {
  name                 = "cirrus-ssh"
  description          = "Restricted bootstrap SSH; workload rules are separate."
  delete_default_rules = true
  stateful             = true
}

resource "openstack_networking_secgroup_rule_v2" "ssh" {
  direction         = "ingress"
  ethertype         = "IPv4"
  protocol          = "tcp"
  port_range_min    = 22
  port_range_max    = 22
  remote_ip_prefix  = var.admin_cidr
  security_group_id = openstack_networking_secgroup_v2.ssh.id
}

resource "terraform_data" "verified_image" {
  input = {
    path   = var.image_path
    sha256 = var.image_sha256
  }

  lifecycle {
    precondition {
      condition     = fileexists(var.image_path) && try(filesha256(var.image_path), "") == var.image_sha256
      error_message = "The local image bytes do not match image_sha256."
    }
  }
}

resource "openstack_images_image_v2" "ubuntu" {
  name             = var.image_name
  local_file_path  = var.image_path
  image_cache_path = "${path.module}/.terraform/image_cache"
  container_format = "bare"
  disk_format      = "qcow2"
  visibility       = "private"
  protected        = true
  verify_checksum  = true

  properties = {
    os_distro  = "ubuntu"
    os_version = "24.04"
  }

  depends_on = [terraform_data.verified_image]
}
