# Terraform and provider versions.
#
# The AWS provider is pinned to a range rather than an exact version: this is a
# throwaway runner, and a lock file generated on the user's machine is the right
# place to freeze it. Commit the generated .terraform.lock.hcl if you care about
# byte-identical applies.

terraform {
  required_version = ">= 1.6.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.60, < 7.0"
    }
    random = {
      source  = "hashicorp/random"
      version = ">= 3.5"
    }
  }
}

provider "aws" {
  region = var.aws_region

  default_tags {
    tags = local.tags
  }
}
