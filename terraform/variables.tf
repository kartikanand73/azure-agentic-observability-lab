variable "subscription_id" {
  description = "Azure subscription to deploy into."
  type        = string
  sensitive   = true
}

variable "name" {
  description = "Short name used in every resource name."
  type        = string
  default     = "claimslab"
  validation {
    condition     = can(regex("^[a-z][a-z0-9]{2,9}$", var.name))
    error_message = "Use 3 to 10 lowercase letters and digits, starting with a letter."
  }
}

variable "location" {
  description = "Region. It must offer Flex Consumption, Foundry hosted agents and the model."
  type        = string
  default     = "eastus2"
}

variable "workflow_mode" {
  description = "scheduled: timer, second queue and worker. durable: one orchestration per claim."
  type        = string
  default     = "scheduled"
  validation {
    condition     = contains(["scheduled", "durable"], var.workflow_mode)
    error_message = "Use scheduled or durable."
  }
}

variable "schedule_minutes" {
  description = "How often the dispatcher (scheduled) or reconciler (durable) runs. Use 1 for a demo."
  type        = number
  default     = 5
  validation {
    condition     = contains([1, 2, 3, 4, 5, 6, 10, 12, 15, 20, 30], var.schedule_minutes)
    error_message = "Use a divisor of 60 between 1 and 30."
  }
}

variable "review_limit" {
  description = "Claims above this total are flagged for review."
  type        = string
  default     = "5000.00"
}

variable "model" {
  description = "Model deployment used by the agent. Capacity is in thousands of tokens per minute."
  type = object({
    name     = string
    version  = string
    sku      = string
    capacity = number
  })
  default = {
    name     = "gpt-5.4-mini"
    version  = "2026-03-17"
    sku      = "GlobalStandard"
    capacity = 20
  }
}

variable "agent_name" {
  type    = string
  default = "claims-analysis-agent"
}

variable "fault_injection" {
  description = "Allow the deliberate failures under incoming/fault/. For demonstrations only."
  type        = bool
  default     = false
}

variable "retention_days" {
  description = "How long logs and traces are kept. 30 days is included in the ingestion price."
  type        = number
  default     = 30
}

variable "daily_log_cap_gb" {
  description = "Stops log ingestion for the day at this volume, so a bug can't run up a bill."
  type        = number
  default     = 1
}

variable "alerts_enabled" {
  type    = bool
  default = true
}

variable "alert_email" {
  description = "Who receives alerts. Set it in terraform.tfvars, which git ignores. Empty means nobody."
  type        = string
  default     = ""
  sensitive   = true
}

variable "alert_thresholds" {
  description = "Each alert fires when its value is above the number given here."
  type = object({
    dead_letters         = number
    stuck_jobs           = number
    failed_jobs          = number
    failed_jobs_minutes  = number
    stuck_after_minutes  = number
  })
  default = {
    dead_letters        = 0
    stuck_jobs          = 0
    failed_jobs         = 0
    failed_jobs_minutes = 15
    stuck_after_minutes = 20
  }
}

variable "operator_access" {
  description = "Give the person who deploys the data access that the scripts and live tests need."
  type        = bool
  default     = true
}

variable "runbook_url" {
  description = "Link shown in alerts."
  type        = string
  default     = ""
}
