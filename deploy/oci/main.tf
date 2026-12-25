# Resource Manager supplies credentials and prepopulates the three OCI identifiers.
terraform {
  required_version = ">= 1.5.0, < 2.0.0"
  required_providers {
    oci = {
      source  = "oracle/oci"
      version = "~> 7.0"
    }
  }
}

variable "tenancy_ocid" {
  type = string
}

variable "compartment_ocid" {
  type = string
}

variable "region" {
  type = string
  validation {
    condition     = var.region == "ap-hyderabad-1"
    error_message = "Quarry runs in Hyderabad (ap-hyderabad-1)."
  }
}

variable "ocpus" {
  type        = number
  default     = 2
  description = "Ampere A1 OCPUs. Check the tenancy's remaining allocation before applying."
  validation {
    condition     = contains([1, 2], var.ocpus)
    error_message = "Choose 1 or 2 OCPUs."
  }
}

variable "memory_in_gbs" {
  type        = number
  default     = 12
  description = "Ampere A1 memory in GB. Check remaining memory and host capacity before applying."
  validation {
    condition     = var.memory_in_gbs == floor(var.memory_in_gbs) && var.memory_in_gbs >= 2 && var.memory_in_gbs <= 12
    error_message = "Choose a whole number from 2 to 12 GB."
  }
}

provider "oci" {
  region = var.region
}

data "oci_identity_region_subscriptions" "tenancy" {
  tenancy_id = var.tenancy_ocid
  lifecycle {
    postcondition {
      condition     = anytrue([for r in self.region_subscriptions : r.region_name == var.region && r.is_home_region])
      error_message = "Always Free compute requires Hyderabad to be the home region."
    }
  }
}

data "oci_identity_availability_domain" "ad1" {
  compartment_id = var.tenancy_ocid
  ad_number      = 1
}

# Only look up the network. Both production VMs remain outside this stack.
data "oci_core_vcns" "quarry" {
  compartment_id = var.compartment_ocid
  display_name   = "quarry-vcn"
  state          = "AVAILABLE"
  lifecycle {
    postcondition {
      condition     = length(self.virtual_networks) == 1
      error_message = "Expected exactly one available quarry-vcn in the stack compartment."
    }
  }
}

data "oci_core_subnets" "quarry" {
  compartment_id = var.compartment_ocid
  vcn_id         = data.oci_core_vcns.quarry.virtual_networks[0].id
  display_name   = "quarry-public"
  state          = "AVAILABLE"
  lifecycle {
    postcondition {
      condition     = length(self.subnets) == 1 && try(!self.subnets[0].prohibit_public_ip_on_vnic, false)
      error_message = "Expected one available quarry-public subnet allowing public IPv4 in quarry-vcn."
    }
  }
}

data "oci_core_images" "compatible" {
  compartment_id = var.compartment_ocid
  shape          = local.shape
  state          = "AVAILABLE"
  sort_by        = "TIMECREATED"
  sort_order     = "DESC"
}

locals {
  shape         = "VM.Standard.A1.Flex"
  image_pattern = "^Canonical-Ubuntu-24[.]04-Minimal-aarch64-[0-9]{4}[.][0-9]{2}[.][0-9]{2}-[0-9]+$"
  ubuntu_images = [
    for image in data.oci_core_images.compatible.images : image.id
    if image.compartment_id != var.compartment_ocid && can(regex(local.image_pattern, image.display_name))
  ]
  admin_key = fileexists("${path.module}/admin.pub") ? trimspace(file("${path.module}/admin.pub")) : ""
}

resource "oci_core_instance" "quarry" {
  compartment_id      = var.compartment_ocid
  availability_domain = data.oci_identity_availability_domain.ad1.name
  display_name        = "quarry-a1"
  shape               = local.shape

  shape_config {
    ocpus         = var.ocpus
    memory_in_gbs = var.memory_in_gbs
  }

  create_vnic_details {
    subnet_id        = data.oci_core_subnets.quarry.subnets[0].id
    assign_public_ip = true
  }

  source_details {
    source_type             = "image"
    source_id               = try(local.ubuntu_images[0], null)
    boot_volume_size_in_gbs = 50
    boot_volume_vpus_per_gb = 10
  }

  instance_options {
    are_legacy_imds_endpoints_disabled = true
  }

  metadata = {
    ssh_authorized_keys = local.admin_key
    user_data           = filebase64("${path.module}/bootstrap.sh")
  }

  lifecycle {
    prevent_destroy = true
    # Keep the actual boot image when Oracle publishes a newer one.
    ignore_changes = [source_details[0].source_id]

    precondition {
      condition     = length(local.ubuntu_images) > 0
      error_message = "No compatible Ubuntu 24.04 Minimal aarch64 platform image was found in Hyderabad."
    }

    precondition {
      condition     = can(regex("^ssh-(ed25519|rsa) [A-Za-z0-9+/]+=*$", local.admin_key))
      error_message = "Use package.py to include one OpenSSH public key in admin.pub."
    }
  }
}

output "public_ip" {
  description = "SSH destination for the new instance. Check cloud-init before migrating."
  value       = oci_core_instance.quarry.public_ip
}
