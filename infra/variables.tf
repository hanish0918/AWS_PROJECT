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
