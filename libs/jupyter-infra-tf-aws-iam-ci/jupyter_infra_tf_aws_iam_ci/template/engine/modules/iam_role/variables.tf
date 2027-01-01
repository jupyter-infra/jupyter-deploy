variable "role_name" {
  description = "Name of the IAM role."
  type        = string
}

variable "oidc_provider_arn" {
  description = "ARN of the GitHub Actions OIDC provider."
  type        = string
}

variable "oidc_provider_url" {
  description = "URL of the GitHub Actions OIDC provider (without https://)."
  type        = string
}

variable "github_org" {
  description = "GitHub organization name."
  type        = string
}

variable "github_org_id" {
  description = "Numeric id of the GitHub organization. Empty trusts the name-only subject of older repositories alone."
  type        = string
  default     = ""
}

variable "github_repo" {
  description = "GitHub repository name for single-repo trust. For multi-repo trust, use github_repos instead."
  type        = string
  default     = null
}

variable "github_repos" {
  description = "GitHub repository names for multi-repo trust. When non-empty, takes precedence over github_repo."
  type        = list(string)
  default     = []
}

variable "oidc_trust_subject" {
  description = <<-EOT
    The sub claim pattern for the OIDC trust policy.

    Examples:
    - "environment:e2e" — scoped to the e2e GH Actions environment
    - "ref:refs/heads/main" — scoped to the main branch

    Supports wildcards: "environment:*" or "*"
  EOT
  type        = string
}

variable "oidc_job_workflow_refs" {
  description = <<-EOT
    Workflow files allowed to assume the role, matched against the OIDC
    job_workflow_ref claim in addition to the subject. A job in a reusable
    workflow presents that workflow's file and ref, any other job its own
    workflow file. Empty leaves the subject as the only condition.

    Example: ["jupyter-infra/jupyter-deploy/.github/workflows/roborev-review-job.yml@refs/heads/main"]
  EOT
  type        = list(string)
  default     = []

  # AWS matches an entry with StringLike, which reads * and ? as wildcards, so
  # such an entry would let in workflow files or branches that it does not name.
  validation {
    condition     = alltrue([for ref in var.oidc_job_workflow_refs : length(regexall("[*?]", ref)) == 0])
    error_message = "A workflow ref must not contain * or ?. List each workflow file with its ref."
  }
}

variable "managed_policy_arns" {
  description = "List of AWS managed policy ARNs to attach to the role."
  type        = list(string)
  default     = []
}

variable "policy_arns" {
  description = "List of customer-managed IAM policy ARNs to attach to the role."
  type        = list(string)
  default     = []
}

variable "secrets_rw_arns" {
  description = "List of Secrets Manager secret ARNs the role should have read/write access to."
  type        = list(string)
  default     = []
}

variable "secrets_ro_arns" {
  description = "List of Secrets Manager secret ARNs the role should have read-only access to."
  type        = list(string)
  default     = []
}

variable "secrets_all_arns" {
  description = "List of all Secrets Manager secret ARNs — used for the deny-policy-edit statement."
  type        = list(string)
  default     = []
}

variable "ssm_parameter_ro_arns" {
  description = "List of SSM Parameter Store ARNs the role should have read-only access to."
  type        = list(string)
  default     = []
}

variable "tags" {
  description = "Tags to apply to the role."
  type        = map(string)
}
