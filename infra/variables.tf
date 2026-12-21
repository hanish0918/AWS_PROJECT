variable "aws_region" {
  type    = string
  default = "ap-south-1"
}

variable "name_prefix" {
  type    = string
  default = "em"
}

variable "alert_email" {
  type     = string
  nullable = false
  validation {
    condition     = trimspace(var.alert_email) != ""
    error_message = "Provide a non-empty email address for operations alerts."
  }
}

variable "enable_alarms" {
  type    = bool
  default = true
}

variable "deletion_protection" {
  type    = bool
  default = false
}

variable "enable_multi_ec2_demo" {
  type    = bool
  default = false
}

variable "vpc_id" {
  type    = string
  default = null
}

variable "subnet_id" {
  type    = string
  default = null
}

variable "ssh_cidr" {
  type    = string
  default = ""
}

variable "key_name" {
  type    = string
  default = ""
}
