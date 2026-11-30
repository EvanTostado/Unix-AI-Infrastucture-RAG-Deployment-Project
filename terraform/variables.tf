variable "vm_name" {
  description = "Name of the VM to create"
  type        = string
  default     = "linux-ai-test-vm"
}


variable "create_swarm_manager" {
  description = "Whether to provision an automated Docker Swarm manager"
  type        = bool
  default     = false
}
