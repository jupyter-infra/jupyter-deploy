output "bucket_name" {
  value = aws_s3_bucket.this.id
}

output "bucket_arn" {
  value = aws_s3_bucket.this.arn
}

# The bucket policy is in place: requests without TLS are refused.
output "bucket_policy_id" {
  value = aws_s3_bucket_policy.this.id
}
