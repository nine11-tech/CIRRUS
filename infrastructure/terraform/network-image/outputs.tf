output "network_id" {
  value = openstack_networking_network_v2.cirrus.id
}

output "subnet_id" {
  value = openstack_networking_subnet_v2.cirrus.id
}

output "ssh_security_group_id" {
  value = openstack_networking_secgroup_v2.ssh.id
}

output "image" {
  value = {
    id     = openstack_images_image_v2.ubuntu.id
    name   = var.image_name
    sha256 = var.image_sha256
  }
}
