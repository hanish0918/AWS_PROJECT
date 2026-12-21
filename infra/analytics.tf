variable "enable_analytics_consumer" {
  type    = bool
  default = false
}

locals {
  analytics_queues = var.enable_analytics_consumer ? { analytics = 3 } : {}
}
