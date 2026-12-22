locals {
  # Single-repo callers pass github_repo; multi-repo callers pass github_repos.
  trust_repos = length(var.github_repos) > 0 ? var.github_repos : [var.github_repo]

  # GitHub issues the subject as repo:ORG/REPO:... for repositories created
  # before 2026-07-15 and as repo:ORG@ORG_ID/REPO@REPO_ID:... for later, renamed
  # or transferred ones. The second form is trusted only with the organization
  # id set, so that no wildcard stands in for the owner.
  trust_subjects = concat(
    [for repo in local.trust_repos : "repo:${var.github_org}/${repo}:${var.oidc_trust_subject}"],
    [
      for repo in local.trust_repos :
      "repo:${var.github_org}@${var.github_org_id}/${repo}@*:${var.oidc_trust_subject}"
      if var.github_org_id != ""
    ],
  )

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Principal = {
          Federated = var.oidc_provider_arn
        }
        Action = "sts:AssumeRoleWithWebIdentity"
        Condition = {
          # An organization name can be released and claimed by someone else;
          # its id cannot.
          StringEquals = merge(
            { "${var.oidc_provider_url}:aud" = "sts.amazonaws.com" },
            { for id in [var.github_org_id] : "${var.oidc_provider_url}:repository_owner_id" => id if id != "" },
          )
          StringLike = merge(
            { "${var.oidc_provider_url}:sub" = local.trust_subjects },
            # A job in a reusable workflow presents that workflow's file and
            # ref, any other job its own workflow file.
            {
              for refs in [var.oidc_job_workflow_refs] :
              "${var.oidc_provider_url}:job_workflow_ref" => refs if length(refs) > 0
            },
          )
        }
      }
    ]
  })
}

output "trust_subjects" {
  description = "OIDC subjects the role trusts."
  value       = local.trust_subjects

  # Without a workflow pin, a wildcard would let any workflow in any matching
  # repository assume the role.
  precondition {
    condition = (
      alltrue([for repo in local.trust_repos : length(regexall("[*?]", repo)) == 0])
      || length(var.oidc_job_workflow_refs) > 0
    )
    error_message = "A repository name with a wildcard requires oidc_job_workflow_refs."
  }
}
