variable "bucket_name_prefix" {
  description = "Prefix Terraform completes into a unique bucket name; ignored when bucket_name is set."
  type        = string
  default     = null

  validation {
    condition     = var.bucket_name_prefix == null || can(regex("^[a-z0-9][a-z0-9-]*$", var.bucket_name_prefix))
    error_message = "bucket_name_prefix must be lowercase alphanumeric with hyphens, cannot start with a hyphen."
  }

  validation {
    # Terraform evaluates both sides of ||, so a null prefix reads as a valid one here.
    condition     = length(coalesce(var.bucket_name_prefix, "xxx")) >= 3 && length(coalesce(var.bucket_name_prefix, "xxx")) <= 36
    error_message = "bucket_name_prefix must be between 3 and 36 characters."
  }
}

variable "bucket_name" {
  description = "Exact bucket name, instead of a prefix."
  type        = string
  default     = null

  validation {
    condition     = var.bucket_name == null || can(regex("^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$", var.bucket_name))
    error_message = "bucket_name must be 3 to 63 lowercase letters, digits and -, starting and ending with a letter or digit."
  }
}

variable "noncurrent_version_days" {
  description = "Days the bucket keeps an object version after a newer one, or a delete, replaces it."
  type        = number
  default     = 30
}

variable "combined_tags" {
  type = map(string)
}
