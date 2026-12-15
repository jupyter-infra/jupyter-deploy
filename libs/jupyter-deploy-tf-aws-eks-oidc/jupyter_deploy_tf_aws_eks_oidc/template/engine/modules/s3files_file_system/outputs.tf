output "id" {
  value = aws_s3files_file_system.this.id
}

output "arn" {
  value = aws_s3files_file_system.this.arn
}

output "bucket_name" {
  value = module.bucket.bucket_name
}

output "bucket_arn" {
  value = module.bucket.bucket_arn
}
